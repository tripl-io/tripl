"""What happens when an output stream cannot be written.

Python block-buffers a stdout that is not a terminal, so a write that fails
(a full disk, a reader that closed the pipe) often surfaces only when the
buffer is flushed. Left to the interpreter, that flush happens at exit, after
``main`` has returned: it prints "Exception ignored ... flushing sys.stdout"
and replaces the exit code with 120, whatever the command decided.

So the flush is done here, while the outcome can still be reported properly:
a reader that left is not a failure, anything else is one line on stderr and
exit 1. Either way the stream's descriptor is then pointed at the null device,
so whatever is still buffered, and the interpreter's own last flush, land
harmlessly.

stderr gets the same treatment (``2>/dev/full``, or ``> log 2>&1`` on a full
disk): what cannot be said there is dropped, and the exit code stays the one
the command decided.
"""

from __future__ import annotations

import contextlib
import os
import select
import sys
from collections.abc import Iterable, Iterator
from typing import Any, TextIO, cast


def silence(stream: TextIO) -> None:
    """Point ``stream``'s descriptor at the null device: later writes and flushes succeed."""
    try:
        descriptor = stream.fileno()
    except (OSError, ValueError):
        return  # not backed by a file (a test's stream), so no flush at exit reaches one
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, descriptor)
    finally:
        os.close(devnull)


def reader_gone(descriptor: int) -> bool:
    """True when ``descriptor`` is a pipe whose reader has already closed it.

    A child process that inherits such a descriptor dies of SIGPIPE on its
    first write, so whoever starts one hands it the null device instead. False
    for anything that is not a widowed pipe, and wherever ``poll`` is missing.
    """
    poll = getattr(select, "poll", None)
    if poll is None:
        return False
    poller = poll()
    try:
        poller.register(descriptor, select.POLLOUT)
        ready = poller.poll(0)
    except (OSError, ValueError):
        return False
    return any(events & select.POLLERR for _, events in ready)


def write_failure(exc: OSError) -> str:
    """The one-line message for a stdout that could not be written."""
    return f"cannot write to stdout: {exc.strerror or exc}"


def say(line: str = "") -> None:
    """Print ``line`` to stderr; if stderr cannot be written, silence it.

    stderr is line-buffered, so a failing write raises right here. What did
    not get out stays in the buffer and would fail again at the interpreter's
    last flush (exit 120), so the stream is pointed at the null device and the
    exit code is all that is left to report the outcome.
    """
    stream = sys.stderr
    if stream is None:
        return  # `2>&-`
    try:
        print(line, file=stream)
    except ValueError:
        pass  # closed: the interpreter skips it at exit too
    except OSError:
        silence(stream)


def finish_stderr() -> None:
    """Flush stderr now; if that fails, silence it so the exit code stands.

    Covers what was written to stderr without ``say``: argparse's usage
    message, for one, swallows its own write error and leaves the text in the
    buffer.
    """
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.flush()
    except ValueError:
        pass
    except OSError:
        silence(stream)


def finish_stdout() -> str | None:
    """Flush stdout now; return a message when what was printed did not get out.

    None means there is nothing to report: the flush worked, there is no stdout
    (``>&-``), it was already closed, or the reader went away, which ends the
    output and not the run. Any other failure silences the stream and returns
    the message for the caller to print and turn into an exit code.
    """
    stream = sys.stdout
    if stream is None:
        return None
    try:
        stream.flush()
    except BrokenPipeError:
        silence(stream)
        return None
    except OSError as exc:
        silence(stream)
        return write_failure(exc)
    except ValueError:
        return None  # closed by the command itself: the interpreter skips it at exit too
    return None


class StdoutWriteError(OSError):
    """stdout could not be written, for a reason other than the reader leaving.

    An ``OSError`` still, so code that already handles a failed write (``tripl
    check``'s own output) keeps doing so; anywhere else it reaches ``main``,
    which turns it into one line on stderr and exit 1.
    """


class _GuardedStdout:
    """stdout as a command writes to it: a reader that left, or a full disk, never a traceback.

    A command prints with plain ``print`` and ``json.dump``, and once its output
    outgrows the buffer (or it flushes) a write can fail in the middle of the
    run. A reader that closed the pipe (``| head -1``) ends the output, not the
    run: the stream is silenced and the command carries on to its own exit
    code, so the work it was asked to do still happens. Any other failure is a
    ``StdoutWriteError``.

    ``reader_left_ends_run`` is for ``tripl watch``, which runs until told to
    stop: there the broken pipe is passed on, after silencing, as the signal
    that nobody is reading any more.

    Everything but writing and flushing goes to the wrapped stream.
    """

    def __init__(self, stream: TextIO, *, reader_left_ends_run: bool) -> None:
        self._stream = stream
        self._reader_left_ends_run = reader_left_ends_run

    def write(self, text: str) -> int:
        with self._guard():
            return self._stream.write(text)
        return len(text)

    def writelines(self, lines: Iterable[str]) -> None:
        with self._guard():
            self._stream.writelines(lines)

    def flush(self) -> None:
        with self._guard():
            self._stream.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)

    @contextlib.contextmanager
    def _guard(self) -> Iterator[None]:
        try:
            yield
        except BrokenPipeError:
            silence(self._stream)
            if self._reader_left_ends_run:
                raise
        except OSError as exc:
            # Silenced so what is still buffered cannot fail again at exit.
            silence(self._stream)
            raise StdoutWriteError(exc.errno, exc.strerror) from exc


@contextlib.contextmanager
def guarded_stdout(*, reader_left_ends_run: bool = False) -> Iterator[None]:
    """Run the block with ``sys.stdout`` guarded as ``_GuardedStdout`` describes."""
    stream = sys.stdout
    if stream is None:
        yield  # `>&-`: print() writes nothing, so there is nothing to guard
        return
    guarded = cast(TextIO, _GuardedStdout(stream, reader_left_ends_run=reader_left_ends_run))
    sys.stdout = guarded
    try:
        yield
    finally:
        if sys.stdout is guarded:
            sys.stdout = stream
