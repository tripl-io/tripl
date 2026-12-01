"""Argument parsing and the ``tripl`` entry point."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from tripl_cli import __version__
from tripl_cli.commands import Abandon, Handler, Offline, register_all
from tripl_cli.config import ENV_API_KEY, ENV_BASE_URL, Config, resolve, unresolved
from tripl_cli.errors import EXIT_FAILURE, EXIT_OK, EXIT_USAGE, TriplError
from tripl_cli.streams import (
    StdoutWriteError,
    finish_stderr,
    finish_stdout,
    guarded_stdout,
    say,
    write_failure,
)

# 128 + SIGINT, the shell convention for "killed by Ctrl-C".
EXIT_INTERRUPTED = 130


# Both spellings of the instance-URL flag. `tripl annotate` takes only the second:
# its own `--url` is the link a chart annotation opens (see build_global_parser).
INSTANCE_URL_FLAGS: tuple[str, ...] = ("--url", "--base-url")


def build_global_parser(
    *, instance_url_flags: Sequence[str] = INSTANCE_URL_FLAGS
) -> argparse.ArgumentParser:
    """The connection flags, as a parent shared by the root and every command.

    Every option here uses ``default=argparse.SUPPRESS``, and that is not style:
    ``_SubParsersAction.__call__`` parses the subcommand into a FRESH namespace
    and then copies every key back over the parent's, so an ordinary
    ``default=None`` on the subparser silently erases a value given BEFORE the
    subcommand name (``tripl --url X doctor``). With SUPPRESS the attribute is
    simply absent when unset and nothing gets clobbered — hence the
    ``getattr(args, ..., None)`` reads in ``main``.

    ``instance_url_flags`` exists for ``tripl annotate`` alone, whose ``--url``
    is the release link the annotation carries — the name the API field, the
    issue and every CI example use. That command builds its own parent with
    ``--base-url`` only, rather than passing ``conflict_handler="resolve"``:
    argparse shares action OBJECTS between a parent and its children, and
    resolving the conflict removes ``--url`` from that shared action — from every
    other command at once. ``tripl --url X annotate`` still works, because the
    root parser keeps both spellings.
    """
    parser = argparse.ArgumentParser(add_help=False)
    connection = parser.add_argument_group("connection")
    connection.add_argument(
        *instance_url_flags,
        dest="url",
        metavar="URL",
        default=argparse.SUPPRESS,
        # Two spellings, one dest, one help entry: --base-url is accepted
        # because the env var and every doc say BASE_URL, so users type it by
        # analogy. One option with an alias rather than two options, so there is
        # nothing to drift.
        help=f"tripl instance URL, e.g. https://tripl.example.com (env: {ENV_BASE_URL})",
    )
    connection.add_argument(
        "--api-key",
        dest="api_key",
        metavar="KEY",
        default=argparse.SUPPRESS,
        help=(
            f"tripl API key. Prefer {ENV_API_KEY} or the config file: a key on the "
            "command line is visible to other users via ps(1) and lands in shell history"
        ),
    )
    connection.add_argument(
        "--config",
        dest="config",
        metavar="PATH",
        type=Path,
        default=argparse.SUPPRESS,
        help="config file to read instead of the default location",
    )
    return parser


def build_parser() -> argparse.ArgumentParser:
    globals_parser = build_global_parser()
    parser = argparse.ArgumentParser(
        prog="tripl",
        description=f"tripl {__version__} — operator CLI for a running tripl instance",
        parents=[globals_parser],
    )
    # Top level only: `tripl doctor --version` would be a confusing thing to
    # answer. Reads the installed distribution's metadata, so the number can
    # never disagree with the packaged one.
    parser.add_argument("--version", action="version", version=f"tripl {__version__}")
    # NOT required=True: with no commands registered yet that produces an
    # incomprehensible argparse error. main() handles the empty case instead.
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    register_all(subparsers, globals_parser)
    return parser


def _settings(args: argparse.Namespace) -> Config:
    """The connection settings for this run, resolved unless it talks to no instance.

    Resolved for every other run, and safe to be: resolution touches the
    filesystem but never the network, and never fails on merely ABSENT values —
    only on a malformed file, a bad URL or a --config that does not exist. Each
    command asks for what it needs with require_base_url / require_api_key.

    A run that says it is offline (``tripl check --list``, ``tripl reproduce``,
    ``tripl journey-capture``) is the exception. It would never use the
    settings, so they are not read: a malformed ``TRIPL_BASE_URL`` exported for
    another job, or a ``--config`` path that is not there, must not fail a run
    that sends nothing.
    """
    offline: Offline | None = getattr(args, "offline", None)
    if offline is not None and offline(args):
        return unresolved()
    try:
        return resolve(
            base_url=getattr(args, "url", None),
            api_key=getattr(args, "api_key", None),
            config_path=getattr(args, "config", None),
        )
    except BaseException:
        # The handler never starts, so a command that must not leave an
        # earlier run's files standing is told here instead.
        abandon: Abandon | None = getattr(args, "abandon", None)
        if abandon is not None:
            abandon(args)
        raise


def main(argv: Sequence[str] | None = None) -> int:
    """Parse, resolve configuration, dispatch. Returns the process exit code.

    Whatever the command decided, stdout is flushed here before the code is
    final. Left to the interpreter's exit, a flush that fails prints "Exception
    ignored" and makes the exit code 120, replacing a 0, a 1 and a 130 alike.
    A stdout that cannot be written (``> /dev/full``) is one line on stderr,
    and turns a 0 into 1; a command that already failed keeps its own code. A
    reader that closed the pipe is not a failure.

    The same holds when the write fails while the command runs, once its
    output outgrows the buffer: a reader that left is silenced and the command
    finishes with its own code, and any other failure stops it with that one
    line and exit 1.

    The parser's own exits (``--help``, ``--version``, a usage error) still
    leave as ``SystemExit``, with the same rule applied on the way out.

    stderr is flushed last. When it cannot be written either (``2>/dev/full``,
    or ``> log 2>&1`` on a full disk), what it could not take is dropped and
    the exit code alone reports the outcome, rather than becoming 120.
    """
    try:
        try:
            code = _dispatch(argv)
        except SystemExit as exc:
            if _stdout_was_lost() and exc.code in (None, EXIT_OK):
                raise SystemExit(EXIT_FAILURE) from None
            raise
        if _stdout_was_lost() and code == EXIT_OK:
            return EXIT_FAILURE
        return code
    finally:
        finish_stderr()


def _stdout_was_lost() -> bool:
    """Flush stdout; say so on stderr, and return True, when it could not be written."""
    problem = finish_stdout()
    if problem is None:
        return False
    say(f"tripl: {problem}")
    return True


def _dispatch(argv: Sequence[str] | None) -> int:
    parser = build_parser()
    try:
        # Inside the try, because an option that prints and exits while the
        # arguments are parsed (`check --print-preset`) can fail to write.
        args = parser.parse_args(argv)
        # getattr rather than args.handler: the attribute only exists once a
        # subcommand's set_defaults has run, and it is Any off a Namespace, so the
        # annotation is what keeps `return handler(...)` honest under mypy strict.
        handler: Handler | None = getattr(args, "handler", None)
        if handler is None:
            # Bare `tripl`. Help to STDERR and a usage exit code, not 0: a script
            # that invokes the CLI with no subcommand has a bug, and exiting 0 would
            # let it look successful.
            parser.print_help(sys.stderr)
            return EXIT_USAGE
        # A reader that leaves mid-output ends the output, not the run; see
        # guarded_stdout. `tripl watch` runs until stopped, so for it the
        # broken pipe is what ends the run.
        with guarded_stdout(reader_left_ends_run=getattr(args, "reader_left_ends_run", False)):
            return handler(args, _settings(args))
    except StdoutWriteError as exc:
        # A full disk in the middle of the output: what was asked for did not get out.
        say(f"tripl: {write_failure(exc)}")
        return EXIT_FAILURE
    except TriplError as exc:
        # Every expected failure is a message, never a traceback. A future
        # --debug that re-raises for the traceback goes here.
        say(f"tripl: {exc}")
        return exc.exit_code
    except KeyboardInterrupt:
        # Reached without a real SIGINT by `tripl watch`, whose loop catches the
        # interrupt only long enough to print its footer and then RE-RAISES so
        # this stays the only place 130 is decided.
        say()
        return EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover - exercised via __main__.py
    sys.exit(main())
