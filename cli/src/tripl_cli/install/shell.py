"""The one seam between this CLI and the local machine.

Everything that runs a subprocess goes through ``Runner``, and nothing else in
the package imports ``subprocess`` at all: ``install`` and ``upgrade`` run
docker through it, and ``tripl check --new-from-rev`` runs git through it
(``check/changes.py``). That is what lets the whole of ``install``/``upgrade``
be tested without a Docker daemon — the test suite injects a ``FakeRunner``
that records every ``Command`` and answers with scripted ``CommandResult``s, so
CI never starts a container — and the git gate without a repository.

THE OUTPUT RULE, which the rest of the package depends on:

    PROBE commands are CAPTURED. They are short, we parse them, and their stderr
    is echoed verbatim when they fail — "Cannot connect to the Docker daemon at
    unix:///var/run/docker.sock" is already the best sentence anyone will write
    about that failure and paraphrasing it loses the socket path.

    LONG-RUNNING commands (``pull``, ``up -d``) are INHERITED: ``stdout=None``,
    ``stderr=None``, straight to the operator's terminal, never captured. A
    wrapper that swallows compose's layer-pull progress and then reprints a
    summary is worse than useless — it turns a five-minute pull into an
    apparent hang and hides the one line that names the failing service.

The cost of that second rule is that compose's output cannot appear in the
``--json`` document. The document carries the ``argv``, the ``cwd`` and the
``returncode`` instead, and the docs say so.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tripl_cli.streams import finish_stderr, reader_gone


@dataclass(frozen=True)
class Command:
    """One invocation, described rather than performed.

    ``env`` is an OVERLAY on the current environment, not a replacement: docker
    needs ``PATH``, ``HOME`` and ``DOCKER_HOST`` to work at all. It exists for
    exactly one thing — handing ``TRIPL_VERSION`` to ``docker compose pull``
    during an upgrade, where the shell environment beats the ``.env`` file that
    still holds the old pin — and for the git gate's own settings (no prompt,
    no lazy fetch, no optional locks, the C locale).

    ``timeout`` (seconds) ends a command that runs longer; the result then says
    ``timed_out``. ``encoding`` decodes captured output with that codec,
    replacing what does not decode and translating no line end, where the
    default is the locale's codec, strict, with universal newlines: git prints
    file contents, which may be in any encoding and end lines in CRLF.
    """

    argv: tuple[str, ...]
    cwd: Path | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    timeout: float | None = None
    encoding: str | None = None


@dataclass(frozen=True)
class CommandResult:
    """What came back. ``stdout``/``stderr`` are empty unless the call was captured.

    A command its ``timeout`` ended has ``timed_out`` set, ``returncode`` -1.
    """

    argv: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0


# The bool is ``capture``. A positional parameter rather than a keyword so the
# type is writable in one line and a fake is trivially conformant.
Runner = Callable[[Command, bool], CommandResult]


def describe(command: Command) -> str:
    """The paste-able form of a command, as printed before it runs.

    ``+ cd /home/op/tripl && docker compose pull``

    ``shlex.quote`` on every word including the directory: an install path with
    a space in it would otherwise print an invocation that does something else
    when pasted, which is the exact promise this line exists to make.
    """
    rendered = " ".join(shlex.quote(word) for word in command.argv)
    if command.env:
        # INSIDE the `cd`, never before it: `VAR=x cd /dir && cmd` sets the
        # variable for `cd` and not for `cmd`, so a line printed that way would
        # not do what it says when pasted. This one does — a shell prefix is
        # exactly the one-process env overlay `subprocess_runner` performs.
        assignments = " ".join(
            f"{name}={shlex.quote(value)}" for name, value in sorted(command.env.items())
        )
        rendered = f"{assignments} {rendered}"
    if command.cwd is not None:
        rendered = f"cd {shlex.quote(str(command.cwd))} && {rendered}"
    return f"+ {rendered}"


def subprocess_runner(command: Command, capture: bool) -> CommandResult:
    """The real runner. The only ``subprocess`` call in the package."""
    environment = {**os.environ, **command.env} if command.env else None
    if capture:
        stdout: int | None = subprocess.PIPE
        stderr: int | None = subprocess.PIPE
    else:
        stdout, stderr = _inherited_streams()
    try:
        completed = subprocess.run(  # noqa: S603 - argv is a fixed tuple, never a shell string
            list(command.argv),
            cwd=str(command.cwd) if command.cwd is not None else None,
            env=environment,
            # PIPE captures; None INHERITS the parent's streams, which is what
            # keeps compose's progress live.
            stdout=stdout,
            stderr=stderr,
            # With an encoding the bytes are decoded below instead, so text
            # mode's newline translation never turns a CRLF line into LF.
            text=command.encoding is None,
            timeout=command.timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # subprocess.run has already killed the child and reaped it.
        return CommandResult(argv=command.argv, returncode=-1, timed_out=True)
    return CommandResult(
        argv=command.argv,
        returncode=completed.returncode,
        stdout=_decoded(completed.stdout, command.encoding) if capture else "",
        stderr=_decoded(completed.stderr, command.encoding) if capture else "",
    )


def _inherited_streams() -> tuple[int | None, int | None]:
    """What an inherited child writes to: the parent's streams, unless nobody reads them.

    What the parent printed goes out first, so the echoed command line comes
    before the child's own output in a log file. A reader that has already
    left (``tripl install | head -1``) gets the child the null device instead
    of a widowed pipe: on its first write the child would die of SIGPIPE, and
    a failed ``docker compose up`` stops the deployment. A reader that leaves
    while the child runs is not covered: catching that would mean passing the
    child's output through this process, at the cost of compose's live
    progress on a terminal.
    """
    if sys.stdout is not None:
        # Inside a command run this is the guarded stdout: a reader that left
        # silences descriptor 1 here, a full disk raises as it would on the
        # command's next print. ValueError: closed by the command itself.
        with contextlib.suppress(ValueError):
            sys.stdout.flush()
    finish_stderr()
    return (
        subprocess.DEVNULL if reader_gone(1) else None,
        subprocess.DEVNULL if reader_gone(2) else None,
    )


def _decoded(output: str | bytes | None, encoding: str | None) -> str:
    if output is None:
        return ""
    if isinstance(output, bytes):
        return output.decode(encoding or "utf-8", errors="replace")
    return output
