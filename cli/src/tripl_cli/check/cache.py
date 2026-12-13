"""What one scan learned about each file, kept for the next run and for the gate's base scan.

``tripl check`` tokenizes every file it reads, twice for one that is both an
enum file and a source, and the gate (``--new-from-rev``) scans the whole tree
a second time as it was before the change. Most of that work depends on one
file's text alone, so a ``ScanCache`` keeps it by content:

* what indexing the file adds to the symbol index (``symbols.SymbolRecorder``),
  so a file read before is never tokenized just to be indexed;
* whether any call in it matches the config's call specs, so a file with no
  matched call and no ``tripl-check-ignore`` marker is not tokenized at all by
  ``scan()`` or the gate's base scan: it adds nothing to either;
* the tokens of the files that are tokenized, while the run lasts, so the base
  scan does not tokenize a file the change left alone a second time;
* the ``--list`` output of a whole run, keyed by every input it is made of.

Everything that needs the whole tree (the symbol index itself, the values each
matched call sends, the lint) is still worked out on every run, from these.

A key holds everything a value is made of: the text's own hash and its
language, the code of this package (``code_digest``) and, for whether a call
matches, the config's event types (``config_digest``). A file that changed, a
new tripl or another config is a new key, never a stale value.

On disk the values live in one SQLite file under the user's cache directory
(``default_directory``), JSON inside, never pickle: a value is checked as it
is read and one that is not what this code writes is not used. Any problem
with the file (none can be created, it is locked, corrupt, read-only) leaves
the run without the disk cache: the cache can make a run faster, never fail
it or change what it finds. Rows not used for longest are dropped once the
file passes ``MAX_BYTES``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import time
import zlib
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from tripl_cli.check.lexer import Token, tokenize
from tripl_cli.check.symbols import OP_ADD, OP_CASE, OP_FUNCTION, SymbolOp, SymbolRecorder

# Bumped when what a row holds changes shape; also the file's name, so an
# older tripl and a newer one never read each other's rows.
SCHEMA = 1
FILE_NAME = f"check-v{SCHEMA}.sqlite"

ENV_DIR = "TRIPL_CACHE_DIR"
ENV_DISABLE = "TRIPL_NO_CACHE"
# Set (to anything but 0/false/no/off/empty), every cached result is computed
# again without the cache and compared: a test-suite and debugging aid.
ENV_VERIFY = "TRIPL_CHECK_CACHE_VERIFY"

# Past this the rows used longest ago go, down to `_PRUNE_TO` of it.
MAX_BYTES = 256 * 1024 * 1024
_PRUNE_TO = 0.75
# How long a writer waits for another run holding the file, in seconds.
_BUSY_SECONDS = 5.0
# Primary result codes that mean the file is not a usable database: it is replaced.
_CORRUPT = frozenset({sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT})
# SQLite's own limit on parameters in one statement is 999 in old builds.
_CHUNK = 500

_KIND_OPS = b"ops"
_KIND_HIT = b"hit"
_KIND_LIST = b"list"

Read = Callable[[Path], tuple[str | None, str | None]]
Key = tuple[bytes, str]  # (text digest, language)

_FALSE = frozenset({"", "0", "false", "no", "off"})


def flag(name: str) -> bool:
    """Whether the environment variable ``name`` is set to something other than off."""
    return os.environ.get(name, "").strip().lower() not in _FALSE


def default_directory() -> Path:
    """Where the cache lives when neither ``--cache-dir`` nor ``TRIPL_CACHE_DIR`` says.

    ``$XDG_CACHE_HOME/tripl`` when that is set (and absolute, as the XDG spec
    asks); on Windows ``%LOCALAPPDATA%\\tripl\\Cache``; else ``~/.cache/tripl``,
    macOS included, as the config file sits under ``~/.config`` there too.
    """
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg and Path(xdg).is_absolute():
        return Path(xdg) / "tripl"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local) / "tripl" / "Cache"
    return Path.home() / ".cache" / "tripl"


def directory_from(flag_value: str | Path | None) -> Path:
    """The cache directory: the flag's, else ``TRIPL_CACHE_DIR``, else ``default_directory``."""
    if flag_value is not None and str(flag_value).strip():
        return Path(flag_value).expanduser()
    configured = os.environ.get(ENV_DIR, "").strip()
    if configured:
        return Path(configured).expanduser()
    return default_directory()


def untrusted_reason(directory: Path) -> str | None:
    """Why an existing cache ``directory`` (or its database file) must not be used, else None.

    A directory chosen with ``--cache-dir`` / ``TRIPL_CACHE_DIR`` may be shared
    or pre-created by another local user, who could plant rows that hide
    findings. So what exists must belong to the current user and be writable by
    nobody else. Only checked where POSIX ownership exists; a path not there
    yet is made by us, with mode 0700.
    """
    if not hasattr(os, "getuid"):
        return None
    uid = os.getuid()
    # SQLite also reads the WAL, shared-memory and journal files beside the
    # database, so a file planted under one of those names is as hostile as a
    # planted database.
    members = [directory / f"{FILE_NAME}{suffix}" for suffix in ("", "-wal", "-shm", "-journal")]
    for path, follow in ((directory, True), *((member, False) for member in members)):
        try:
            info = path.stat() if follow else path.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            return f"{path} cannot be inspected ({error.strerror or error})"
        if not follow and not stat.S_ISREG(info.st_mode):
            return f"{path} is not a regular file"
        if info.st_uid != uid:
            return f"{path} is owned by another user"
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return f"{path} is writable by group or others"
    return None


# --- digests ------------------------------------------------------------------------
def text_digest(text: str) -> bytes:
    """The hash a file's text is known by: of exactly the text the scan tokenizes."""
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=20).digest()


_CODE_DIGEST: bytes | None = None


def code_digest() -> bytes:
    """A hash of the code a cached value came from: tripl's version and its scan sources.

    The sources themselves rather than the version alone, so a build run from
    a checkout (whose version does not move with every edit) never reads what
    another build wrote. With the Python and the schema, since a value's
    shape is theirs too.
    """
    global _CODE_DIGEST
    if _CODE_DIGEST is None:
        from tripl_cli import __version__

        package = Path(__file__).resolve().parent
        digest = hashlib.blake2b(digest_size=20)
        for part in (f"schema {SCHEMA}", __version__, sys.version):
            digest.update(part.encode("utf-8") + b"\0")
        sources = sorted(package.glob("*.py")) + [
            package.parent / name for name in ("report.py", "render.py", "model.py")
        ]
        for source in sources:
            digest.update(source.name.encode("utf-8") + b"\0")
            digest.update(source.read_bytes())
        _CODE_DIGEST = digest.digest()
    return _CODE_DIGEST


def canonical(value: Any) -> Any:
    """``value`` as plain JSON-able data that is the same for an equal value in every run.

    For hashing a config: dataclasses by their fields, mappings in order, sets
    sorted (their own order changes between runs), patterns by source and
    flags. Anything else raises ``TypeError``, and nothing is cached by it.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return ["path", str(value)]
    if isinstance(value, re.Pattern):
        return ["re", value.pattern, value.flags]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return [
            "dc",
            type(value).__qualname__,
            [
                [item.name, canonical(getattr(value, item.name))]
                for item in dataclasses.fields(value)
            ],
        ]
    if isinstance(value, Mapping):
        return ["map", [[canonical(key), canonical(item)] for key, item in value.items()]]
    if isinstance(value, (tuple, list)):
        return ["seq", [canonical(item) for item in value]]
    if isinstance(value, (set, frozenset)):
        items = [canonical(item) for item in value]
        return ["set", sorted(items, key=lambda item: json.dumps(item, sort_keys=True))]
    raise TypeError(f"no canonical form for {type(value).__name__}")


def digest_of(value: Any) -> bytes | None:
    """A hash of ``canonical(value)``; None when it has no canonical form."""
    try:
        encoded = json.dumps(canonical(value), separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError):
        return None
    return hashlib.blake2b(encoded.encode("utf-8"), digest_size=20).digest()


def _key(kind: bytes, *parts: bytes | str) -> bytes:
    digest = hashlib.blake2b(kind + b"\0" + code_digest(), digest_size=20)
    for part in parts:
        digest.update(b"\0")
        digest.update(part.encode("utf-8") if isinstance(part, str) else part)
    return digest.digest()


# --- values as stored ----------------------------------------------------------------
def _encode(value: Any) -> bytes:
    return zlib.compress(json.dumps(value, separators=(",", ":")).encode("utf-8"), 1)


def _decode(blob: bytes) -> Any:
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _strings(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("not a list of strings")
    return tuple(value)


def _ops_from(value: Any) -> tuple[SymbolOp, ...]:
    """Stored ops back as ``SymbolRecorder`` made them; ``ValueError`` for anything else."""
    if not isinstance(value, list):
        raise ValueError("not a list")
    ops: list[SymbolOp] = []
    for op in value:
        if not isinstance(op, list) or not op:
            raise ValueError("not an op")
        if op[0] == OP_ADD and len(op) == 4:
            if not isinstance(op[2], str) or not isinstance(op[3], bool):
                raise ValueError("not an add")
            ops.append((OP_ADD, _strings(op[1]), op[2], op[3]))
        elif op[0] == OP_CASE and len(op) == 2:
            ops.append((OP_CASE, _strings(op[1])))
        elif op[0] == OP_FUNCTION and len(op) == 4:
            if not isinstance(op[1], str) or not isinstance(op[3], str):
                raise ValueError("not a function")
            ops.append((OP_FUNCTION, op[1], None if op[2] is None else _strings(op[2]), op[3]))
        else:
            raise ValueError("unknown op")
    return tuple(ops)


def _ops_to(ops: Iterable[SymbolOp]) -> list[Any]:
    return [list(op) for op in ops]


# --- the store -------------------------------------------------------------------------
class _Store:
    """The SQLite file: one table of ``key -> value``, with the day each row was last used."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._db: sqlite3.Connection | None = None
        self._today = int(time.time() // 86400)

    def connect(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                self._db = self._open()
            except sqlite3.DatabaseError as error:
                # Busy, locked, read-only: the file is someone's live cache, so this
                # run goes uncached. Only a file that is not a database is replaced.
                if error.sqlite_errorcode & 0xFF not in _CORRUPT:
                    raise
                self._remove()
                self._db = self._open()
        return self._db

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=_BUSY_SECONDS, isolation_level=None)
        try:
            # Opening a cache that exists only reads it: setting these pragmas or
            # creating the table takes the write lock, so behind another run's write
            # it would wait, and a reader in WAL mode never has to.
            [(pages,)] = db.execute("PRAGMA page_count").fetchall()
            if pages == 0:
                # Before the table exists: deleted rows give their pages back.
                db.execute("PRAGMA auto_vacuum = FULL")
            [(mode,)] = db.execute("PRAGMA journal_mode").fetchall()
            if str(mode).lower() != "wal":
                db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = NORMAL")
            if not db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'entries'"
            ).fetchall():
                db.execute(
                    "CREATE TABLE IF NOT EXISTS entries ("
                    "key BLOB PRIMARY KEY, value BLOB NOT NULL, used INTEGER NOT NULL"
                    ") WITHOUT ROWID"
                )
            db.execute("SELECT count(*) FROM entries LIMIT 1").fetchall()
        except BaseException:
            db.close()
            raise
        return db

    def _remove(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            with contextlib.suppress(OSError):
                Path(f"{self.path}{suffix}").unlink()

    def get(self, keys: Iterable[bytes]) -> dict[bytes, tuple[bytes, int]]:
        db = self.connect()
        wanted = list(dict.fromkeys(keys))
        found: dict[bytes, tuple[bytes, int]] = {}
        for start in range(0, len(wanted), _CHUNK):
            chunk = wanted[start : start + _CHUNK]
            marks = ",".join("?" * len(chunk))
            for key, value, used in db.execute(
                f"SELECT key, value, used FROM entries WHERE key IN ({marks})",  # noqa: S608
                chunk,
            ):
                found[bytes(key)] = (bytes(value), int(used))
        return found

    def put(self, rows: Mapping[bytes, bytes], touched: Iterable[bytes]) -> None:
        db = self.connect()
        stale = list(touched)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.executemany(
                "INSERT OR REPLACE INTO entries (key, value, used) VALUES (?, ?, ?)",
                [(key, value, self._today) for key, value in rows.items()],
            )
            for start in range(0, len(stale), _CHUNK):
                chunk = stale[start : start + _CHUNK]
                marks = ",".join("?" * len(chunk))
                db.execute(
                    f"UPDATE entries SET used = ? WHERE key IN ({marks})",  # noqa: S608
                    [self._today, *chunk],
                )
            self._prune(db)
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise

    def _prune(self, db: sqlite3.Connection) -> None:
        [(total,)] = db.execute("SELECT coalesce(sum(length(value)), 0) FROM entries").fetchall()
        if total <= MAX_BYTES:
            return
        excess = total - int(MAX_BYTES * _PRUNE_TO)
        doomed: list[bytes] = []
        for key, size in db.execute("SELECT key, length(value) FROM entries ORDER BY used, key"):
            if excess <= 0:
                break
            doomed.append(key)
            excess -= size
        for start in range(0, len(doomed), _CHUNK):
            chunk = doomed[start : start + _CHUNK]
            marks = ",".join("?" * len(chunk))
            db.execute(f"DELETE FROM entries WHERE key IN ({marks})", chunk)  # noqa: S608

    def close(self) -> None:
        if self._db is not None:
            with contextlib.suppress(sqlite3.Error):
                self._db.close()
            self._db = None

    @property
    def today(self) -> int:
        return self._today


# --- the cache -------------------------------------------------------------------------
class ScanCache:
    """One run's memory of per-file scan work, backed by the on-disk store when there is one.

    Made with ``ScanCache.open(directory)`` (or ``ScanCache.memory()``) and
    passed to ``scan``, ``base_items``, ``inventory`` and ``gate.mark``;
    ``close()`` writes what the run learned. Any failure of the store turns it
    off for the rest of the run, and is never raised.
    """

    def __init__(self, store: _Store | None = None) -> None:
        self._store = store
        self._ops: dict[Key, tuple[SymbolOp, ...]] = {}
        self._hits: dict[tuple[bytes, bytes, str], bool] = {}
        self._tokens: dict[Key, list[Token]] = {}
        self._texts: dict[Path, tuple[str | None, str | None]] = {}
        # Keys asked of the store already, found or not, and rows to write or touch.
        self._asked: set[bytes] = set()
        self._found: dict[bytes, Any] = {}
        self._new: dict[bytes, bytes] = {}
        self._touch: set[bytes] = set()
        self._config_digests: dict[int, tuple[Any, bytes | None]] = {}
        # Walks of the tree, by (root, exclude): the filesystem is read once a run.
        self.listings: dict[tuple[str, tuple[str, ...]], list[tuple[str, str, list[str]]]] = {}

    @classmethod
    def memory(cls) -> ScanCache:
        """A cache for this run alone: the gate's base scan reuses the scan's work."""
        return cls()

    @classmethod
    def open(cls, directory: Path, warn: Callable[[str], None] | None = None) -> ScanCache:
        """A cache backed by ``directory``; one for this run alone when that cannot be used.

        A directory that fails ``untrusted_reason`` is not used, and ``warn``
        (when given) is told why, once.
        """
        try:
            # Created first, so a directory someone else makes in between fails the check.
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            return cls()
        reason = untrusted_reason(directory)
        if reason is not None:
            if warn is not None:
                warn(
                    f"scan cache not used: {reason}; "
                    "fix its owner and mode or pick another --cache-dir"
                )
            return cls()
        try:
            store = _Store(directory / FILE_NAME)
            store.connect()
            code_digest()
        except Exception:  # noqa: BLE001 - a cache that cannot open is no cache, never an error
            return cls()
        return cls(store)

    @property
    def persistent(self) -> bool:
        return self._store is not None

    # --- the store, failing quietly -----------------------------------------
    def _disable(self) -> None:
        if self._store is not None:
            self._store.close()
        self._store = None

    def _prefetch(self, keys: Iterable[bytes]) -> None:
        if self._store is None:
            return
        wanted = [key for key in keys if key not in self._asked]
        if not wanted:
            return
        self._asked.update(wanted)
        try:
            rows = self._store.get(wanted)
        except Exception:  # noqa: BLE001
            self._disable()
            return
        today = self._store.today
        for key, (blob, used) in rows.items():
            try:
                self._found[key] = _decode(blob)
            except (ValueError, zlib.error, UnicodeDecodeError):
                continue  # read as missing, and written again
            if used < today:
                self._touch.add(key)

    def _stored(self, key: bytes) -> Any:
        self._prefetch((key,))
        return self._found.pop(key, None)

    def _remember(self, key: bytes, value: Any) -> None:
        if self._store is not None:
            self._new[key] = _encode(value)

    def close(self) -> None:
        """Write the rows this run made, and mark the ones it used; then let the file go."""
        store = self._store
        if store is None:
            return
        try:
            if self._new or self._touch:
                store.put(self._new, self._touch - self._new.keys())
        except Exception:  # noqa: BLE001, S110 - a cache that cannot be written is only slower
            pass
        finally:
            self._new.clear()
            self._touch.clear()
            self._disable()

    # --- per-file work ---------------------------------------------------------
    def read(self, read: Read) -> Read:
        """``read``, each path read once a run (the tree does not change under one)."""

        def once(path: Path) -> tuple[str | None, str | None]:
            found = self._texts.get(path)
            if found is None:
                found = self._texts[path] = read(path)
            return found

        return once

    def config_digest(self, value: Any) -> bytes | None:
        """``digest_of(value)``, worked out once a run for one config object."""
        held = self._config_digests.get(id(value))
        if held is None or held[0] is not value:
            held = self._config_digests[id(value)] = (value, digest_of(value))
        return held[1]

    def prefetch(self, files: Iterable[Key], *, matching: bytes | None = None) -> None:
        """Ask the store for every file's ops (and match flag, for ``matching``) at once."""
        if self._store is None:
            return
        keys: list[bytes] = []
        for digest, language in files:
            if (digest, language) not in self._ops:
                keys.append(_key(_KIND_OPS, digest, language))
            if matching is not None and (matching, digest, language) not in self._hits:
                keys.append(_key(_KIND_HIT, matching, digest, language))
        self._prefetch(keys)

    def tokens(self, digest: bytes, language: str, text: str) -> list[Token]:
        """The tokens of ``text``, tokenized at most once a run."""
        found = self._tokens.get((digest, language))
        if found is None:
            found = self._tokens[(digest, language)] = tokenize(text, language)
        return found

    def forget_tokens(self, digest: bytes, language: str) -> None:
        """No scan this run needs these tokens again."""
        self._tokens.pop((digest, language), None)

    def symbol_ops(
        self, digest: bytes, language: str, text: str, *, keep: bool
    ) -> tuple[SymbolOp, ...]:
        """What indexing ``text`` as ``language`` adds to a symbol index.

        ``keep`` holds on to the tokens when ``text`` had to be tokenized, for
        a pass that needs them next.
        """
        held = self._ops.get((digest, language))
        if held is not None:
            return held
        key = _key(_KIND_OPS, digest, language)
        stored = self._stored(key)
        if stored is not None:
            try:
                held = _ops_from(stored)
            except ValueError:
                held = None
        if held is None:
            if keep:
                tokens = self.tokens(digest, language, text)
            else:
                tokens = self._tokens.get((digest, language)) or tokenize(text, language)
            recorder = SymbolRecorder()
            recorder.index_tokens(tokens, language)
            held = tuple(recorder.ops)
            self._remember(key, _ops_to(held))
        self._ops[(digest, language)] = held
        return held

    def matched(self, matching: bytes, digest: bytes, language: str) -> bool | None:
        """Whether a call in the file matched a call spec, as last worked out; None if never."""
        held = self._hits.get((matching, digest, language))
        if held is None:
            stored = self._stored(_key(_KIND_HIT, matching, digest, language))
            if isinstance(stored, bool):
                held = self._hits[(matching, digest, language)] = stored
        return held

    def set_matched(self, matching: bytes, digest: bytes, language: str, matched: bool) -> None:
        if self._hits.get((matching, digest, language)) is matched:
            return
        self._hits[(matching, digest, language)] = matched
        self._remember(_key(_KIND_HIT, matching, digest, language), matched)

    # --- a whole --list run --------------------------------------------------------
    def listing(self, key: bytes) -> dict[str, Any] | None:
        """The ``--list`` output stored under ``key`` (``store_listing``), if any."""
        stored = self._stored(_key(_KIND_LIST, key))
        if not isinstance(stored, dict):
            return None
        text, document = stored.get("text"), stored.get("document")
        if not isinstance(text, str) or not (document is None or isinstance(document, dict)):
            return None
        return {"text": text, "document": document}

    def store_listing(self, key: bytes, text: str, document: dict[str, Any] | None) -> None:
        self._remember(_key(_KIND_LIST, key), {"text": text, "document": document})


def run_digest(parts: Iterable[Any]) -> bytes:
    """A hash of ``parts`` (canonical data): the key of a whole run's output."""
    digest = hashlib.blake2b(digest_size=20)
    for part in parts:
        digest.update(json.dumps(part, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        digest.update(b"\0")
    return digest.digest()
