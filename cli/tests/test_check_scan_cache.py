"""The scan cache (``check/cache.py``): faster runs that find exactly what an uncached run does.

Every fixture is SYNTHETIC. The equivalence tests scan one tree in every
language the scanner reads three ways (no cache, a cold cache, a warm one)
and compare everything a run reports: items, markers, skipped files, the
``--list`` inventory and its text, and the gate's base scan. The rest pin
what makes a cached value invalid (the text, the config, the code), what a
broken cache file does (nothing but cost a run), and the CLI's flags.
"""

from __future__ import annotations

import json
import os
import sqlite3
import textwrap
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from tripl_cli.check import cache as cache_mod
from tripl_cli.check import scan as scan_mod
from tripl_cli.check import yamlish
from tripl_cli.check.cache import ScanCache
from tripl_cli.check.config import CheckConfig, parse
from tripl_cli.check.inventory import inventory
from tripl_cli.check.lexer import tokenize
from tripl_cli.check.listing import render_listing
from tripl_cli.check.scan import Snapshot, base_items, scan
from tripl_cli.cli import main

CONFIG = """
project: demo
enums:
  - file: "Tracking/*.swift"
    languages: [swift]
  - "Feature/Events.swift"
  - file: "shared/Names.kt"
sources: ["Feature/**", "android/**", "web/**", "legacy/**", "shared/**"]
event_types:
  se:
    calls:
      - function: "Analytics.shared.log"
        args: {category: category, action: action, label: label, properties: properties}
      - objc_selector: "trackWithCategory:action:label:"
  legacy:
    calls:
      - {function: "Tracker.logEvent", name_arg: 0}
      - {function: "track", name_arg: 0, languages: [ts]}
  segment: {preset: segment_track}
lint:
"""

SOURCES = {
    "Tracking/AppEvents.swift": """
        enum AppEvents {
            enum Category: String { case home = "home"; case map = "map_screen" }
            enum Action: String { case open, closed }
        }
    """,
    # An enum file that is a source too: indexed once, scanned for calls.
    "Feature/Events.swift": """
        enum Screen: String { case paywall = "paywall_screen" }
        func openPaywall() {
            Analytics.shared.log(category: .paywall, action: .open, label: nil)
        }
    """,
    "Feature/HomeView.swift": """
        struct HomeView {
            let cardId: String
            func onAppear() {
                Analytics.shared.log(
                    category: .home,
                    action: .open,
                    label: "card",
                    properties: ["source": "feed", "position": index]
                )
                // tripl-check-ignore[unknown_event] -- staged rollout
                Analytics.shared.log(category: .map, action: .closed, label: cardId)
            }
            // Its own declaration matches the spec's name and is not a call.
            func log(category: String) {}
        }
    """,
    "Feature/Quiet.swift": """
        struct Quiet { func f() { print("nothing tracked") } }
    """,
    "Feature/SettingsController.m": """
        #import "Analytics.h"
        static NSString *const kCategorySettings = @"settings";

        @implementation SettingsController
        - (void)viewDidAppear:(BOOL)animated {
            [[Analytics shared] trackWithCategory:kCategorySettings
                                         action:@"open"
                                          label:[self labelText]];
        }
        @end
    """,
    "shared/Names.kt": """
        object Names {
            const val SIGNUP = "signup_done"
        }
        fun screenName(): String = "kotlin_screen"
    """,
    "android/Signup.kt": """
        class Signup {
            fun done() {
                Tracker.logEvent(Names.SIGNUP)
                Tracker.logEvent(screenName())
                Tracker.logEvent("Bad Name!")
                logAnalytics("signup_clicked", mapOf("step" to 2))
            }
        }
    """,
    "android/Legacy.java": """
        class Legacy {
            void send(String kind) {
                Tracker.logEvent("java_" + kind);
                Tracker.logEvent("java_open");
            }
        }
    """,
    "web/src/checkout.ts": """
        import { analytics } from "./segment";
        const Events = { started: "checkout_started" } as const;
        export function onCheckout(total: number) {
          analytics.track("Checkout Started", { total, currency: "EUR" });
          track(Events.started);
          // tripl-check-ignore[no_verdict] -- cannot be waived
          track(eventFor(total));
          logEvent("looks_like_tracking", { total });
        }
    """,
    "legacy/old.js": """
        // tripl-check-ignore -- a marker on no call
        export const x = 1;
    """,
}


def _repo(root: Path, files: dict[str, str] = SOURCES) -> Path:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return root


def _config(root: Path, text: str = CONFIG) -> CheckConfig:
    return parse(yamlish.loads(textwrap.dedent(text)), path=None, base=root)


def _everything(config: CheckConfig, cache: ScanCache | None) -> dict[str, Any]:
    """All a run reports, from the scan, ``--list`` and the gate's base scan."""
    outcome = scan(config, cache=cache)
    found = inventory(config, cache=cache)
    changed = config.root / "android/Signup.kt"
    snapshot = Snapshot(
        {
            changed: 'class Signup { fun done() { Tracker.logEvent("base_only") } }\n',
            config.root / "web/src/checkout.ts": None,
        }
    )
    return {
        "scan": outcome,
        "inventory": found,
        "listing": render_listing(found, config="check.yml"),
        "base": base_items(config, snapshot, cache=cache),
    }


@pytest.fixture
def tokenized(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each language the cache tokenized a text in, one entry per tokenizing."""
    seen: list[str] = []

    def counting(text: str, language: str) -> Any:
        seen.append(language)
        return tokenize(text, language)

    monkeypatch.setattr(cache_mod, "tokenize", counting)
    return seen


# --- equivalence ---------------------------------------------------------------------
def test_a_cold_and_a_warm_cache_report_what_no_cache_does(tmp_path: Path) -> None:
    config = _config(_repo(tmp_path / "repo"))
    plain = _everything(config, None)
    assert plain["scan"].items and plain["scan"].markers and plain["base"]
    assert plain["inventory"].unmatched  # the tree has calls that look like tracking

    cold_cache = ScanCache.open(tmp_path / "cache")
    assert cold_cache.persistent
    cold = _everything(config, cold_cache)
    cold_cache.close()
    warm_cache = ScanCache.open(tmp_path / "cache")
    warm = _everything(config, warm_cache)
    warm_cache.close()

    assert cold == plain
    assert warm == plain
    assert cold["listing"] == warm["listing"] == plain["listing"]


def test_a_cache_for_one_run_alone_reports_what_no_cache_does(tmp_path: Path) -> None:
    config = _config(_repo(tmp_path))
    assert _everything(config, ScanCache.memory()) == _everything(config, None)


def test_a_file_too_large_to_read_is_skipped_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(_repo(tmp_path / "repo"))
    monkeypatch.setattr(scan_mod, "MAX_FILE_BYTES", 200)
    plain = scan(config)
    assert plain.skipped
    first = ScanCache.open(tmp_path / "cache")
    assert scan(config, cache=first) == plain
    first.close()
    assert scan(config, cache=ScanCache.open(tmp_path / "cache")) == plain


def test_a_warm_run_tokenizes_only_the_files_with_a_matched_call_or_a_marker(
    tmp_path: Path, tokenized: list[str]
) -> None:
    config = _config(_repo(tmp_path / "repo"))
    first = ScanCache.open(tmp_path / "cache")
    scan(config, cache=first)
    first.close()
    # Cold: each file once in each language it is read in, the shared enum file too.
    assert len(tokenized) == len(SOURCES)
    tokenized.clear()
    scan(config, cache=ScanCache.open(tmp_path / "cache"))
    # Quiet.swift, Tracking/AppEvents.swift and shared/Names.kt are not tokenized
    # again; legacy/old.js is, for its marker.
    assert len(tokenized) == len(SOURCES) - 3


def test_the_gates_base_scan_tokenizes_only_what_the_change_touched(
    tmp_path: Path, tokenized: list[str]
) -> None:
    config = _config(_repo(tmp_path))
    cache = ScanCache.memory()
    scan(config, cache=cache)
    tokenized.clear()
    changed = tmp_path / "android/Signup.kt"
    snapshot = Snapshot({changed: 'class Signup { fun f() { Tracker.logEvent("x") } }\n'})
    assert base_items(config, snapshot, cache=cache) == base_items(config, snapshot)
    assert tokenized == ["kotlin"]


# --- what invalidates a cached value -----------------------------------------------------
def test_an_edited_file_is_scanned_as_it_is_now(tmp_path: Path) -> None:
    root = _repo(tmp_path / "repo")
    config = _config(root)
    first = ScanCache.open(tmp_path / "cache")
    scan(config, cache=first)
    first.close()
    (root / "Feature/Quiet.swift").write_text(
        'func f() { Analytics.shared.log(category: "new", action: "tap") }\n', encoding="utf-8"
    )
    (root / "Tracking/AppEvents.swift").write_text(
        'enum Category: String { case home = "home_renamed" }\n', encoding="utf-8"
    )
    warm = scan(config, cache=ScanCache.open(tmp_path / "cache"))
    assert warm == scan(config)
    assert {item.fields.get("category") for item in warm.items} >= {"new", "home_renamed"}


def test_a_changed_config_matches_calls_it_did_not_match_before(tmp_path: Path) -> None:
    root = _repo(tmp_path / "repo")
    first = ScanCache.open(tmp_path / "cache")
    scan(_config(root), cache=first)
    first.close()
    wider = CONFIG.replace(
        '      - {function: "track", name_arg: 0, languages: [ts]}',
        '      - {function: "track", name_arg: 0, languages: [ts]}\n'
        '      - {function: "print", name_arg: 0}',
    )
    config = _config(root, wider)
    warm = scan(config, cache=ScanCache.open(tmp_path / "cache"))
    assert warm == scan(config)
    assert "nothing tracked" in {item.name for item in warm.items}


def test_a_new_tripl_reads_nothing_an_older_one_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tokenized: list[str]
) -> None:
    config = _config(_repo(tmp_path / "repo"))
    first = ScanCache.open(tmp_path / "cache")
    scan(config, cache=first)
    first.close()
    before = cache_mod.code_digest()
    monkeypatch.setattr(cache_mod, "_CODE_DIGEST", None)
    monkeypatch.setattr("tripl_cli.__version__", "99.0.0")
    assert cache_mod.code_digest() != before
    tokenized.clear()
    assert scan(config, cache=ScanCache.open(tmp_path / "cache")) == scan(config)
    assert len(tokenized) == len(SOURCES)


def test_the_config_digest_ignores_set_order_and_follows_every_value() -> None:
    first = cache_mod.digest_of(frozenset({"swift", "kotlin", "ts"}))
    assert first == cache_mod.digest_of(frozenset({"ts", "kotlin", "swift"}))
    assert first != cache_mod.digest_of(frozenset({"ts", "kotlin"}))
    assert cache_mod.digest_of(object()) is None


# --- a broken cache costs a run, nothing more -----------------------------------------------
def test_a_corrupt_cache_file_is_replaced_and_the_run_is_unchanged(tmp_path: Path) -> None:
    config = _config(_repo(tmp_path / "repo"))
    directory = tmp_path / "cache"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    (directory / cache_mod.FILE_NAME).write_bytes(b"not a database at all" * 100)
    (directory / cache_mod.FILE_NAME).chmod(0o600)
    cache = ScanCache.open(directory)
    assert cache.persistent
    assert scan(config, cache=cache) == scan(config)
    cache.close()
    with sqlite3.connect(directory / cache_mod.FILE_NAME) as db:
        assert db.execute("SELECT count(*) FROM entries").fetchone()[0] > 0


def test_a_cache_another_run_is_writing_is_opened_without_waiting_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(_repo(tmp_path / "repo"))
    directory = tmp_path / "cache"
    first = ScanCache.open(directory)
    scan(config, cache=first)
    first.close()
    path = directory / cache_mod.FILE_NAME
    inode = path.stat().st_ino
    # Another run, mid-write: it holds the write lock until it commits.
    monkeypatch.setattr(cache_mod, "_BUSY_SECONDS", 0.2)
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("INSERT INTO entries (key, value, used) VALUES (x'00ff', x'00', 0)")
    try:
        cache = ScanCache.open(directory)
        assert cache.persistent
        assert path.stat().st_ino == inode  # not taken for corrupt and replaced
        assert scan(config, cache=cache) == scan(config)
    finally:
        holder.execute("COMMIT")
        holder.close()
    cache.close()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM entries WHERE key = x'00ff'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM entries").fetchone()[0] > 1


def test_a_locked_cache_is_never_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / cache_mod.FILE_NAME
    store = cache_mod._Store(path)
    store.put({b"k": b"v"}, [])
    store.close()

    def busy(self: cache_mod._Store) -> sqlite3.Connection:
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY  # type: ignore[attr-defined]
        raise error

    monkeypatch.setattr(cache_mod._Store, "_open", busy)
    assert not ScanCache.open(tmp_path).persistent
    monkeypatch.undo()
    assert cache_mod._Store(path).get([b"k"]) == {b"k": (b"v", store.today)}


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes a read-only file regardless")
def test_a_read_only_cache_file_is_kept_and_the_run_is_unchanged(tmp_path: Path) -> None:
    config = _config(_repo(tmp_path / "repo"))
    directory = tmp_path / "cache"
    first = ScanCache.open(directory)
    scan(config, cache=first)
    first.close()
    path = directory / cache_mod.FILE_NAME
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT count(*) FROM entries").fetchone()[0]
    inode = path.stat().st_ino
    path.chmod(0o444)
    try:
        cache = ScanCache.open(directory)
        edited = tmp_path / "repo" / "Feature/Quiet.swift"
        edited.write_text('func f() { Tracker.logEvent("ro") }\n', encoding="utf-8")
        assert scan(config, cache=cache) == scan(config)
        cache.close()  # the new rows cannot be written: quietly dropped
        assert path.stat().st_ino == inode
        assert path.stat().st_mode & 0o777 == 0o444
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
            assert db.execute("SELECT count(*) FROM entries").fetchone()[0] == rows
    finally:
        path.chmod(0o644)


def test_rows_that_are_not_what_tripl_writes_are_not_used(tmp_path: Path) -> None:
    config = _config(_repo(tmp_path / "repo"))
    first = ScanCache.open(tmp_path / "cache")
    scan(config, cache=first)
    first.close()
    garbage = [b"\x00\x01", cache_mod._encode({"op": "nope"}), cache_mod._encode([["a", 1]])]
    with sqlite3.connect(tmp_path / "cache" / cache_mod.FILE_NAME) as db:
        keys = [row[0] for row in db.execute("SELECT key FROM entries")]
        db.executemany(
            "UPDATE entries SET value = ? WHERE key = ?",
            [(garbage[number % len(garbage)], key) for number, key in enumerate(keys)],
        )
    assert scan(config, cache=ScanCache.open(tmp_path / "cache")) == scan(config)


def test_a_cache_directory_that_cannot_be_made_leaves_the_run_uncached(tmp_path: Path) -> None:
    config = _config(_repo(tmp_path / "repo"))
    blocker = tmp_path / "file"
    blocker.write_text("in the way", encoding="utf-8")
    cache = ScanCache.open(blocker / "cache")
    assert not cache.persistent
    assert scan(config, cache=cache) == scan(config)
    cache.close()


def test_two_runs_writing_at_once_both_land(tmp_path: Path) -> None:
    one = _config(_repo(tmp_path / "one"))
    two = _config(_repo(tmp_path / "two", {"Feature/A.swift": 'Tracker.logEvent("a")\n'}))
    start = threading.Barrier(2)
    failures: list[BaseException] = []

    def run(config: CheckConfig) -> None:
        try:
            cache = ScanCache.open(tmp_path / "cache")
            assert cache.persistent
            scan(config, cache=cache)
            start.wait()
            cache.close()
        except BaseException as exc:  # pragma: no cover - the failure being tested for
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(config,)) for config in (one, two)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures
    for config in (one, two):
        warm = ScanCache.open(tmp_path / "cache")
        assert scan(config, cache=warm) == scan(config)
        assert not warm._new  # every row was already there


def test_the_rows_used_longest_ago_go_once_the_file_is_too_big(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(_repo(tmp_path / "repo"))
    old = ScanCache.open(tmp_path / "cache")
    old._new = {bytes([number]) * 20: b"x" * 1000 for number in range(50)}
    old._store._today -= 30  # type: ignore[union-attr]
    old.close()
    monkeypatch.setattr(cache_mod, "MAX_BYTES", 20_000)
    cache = ScanCache.open(tmp_path / "cache")
    scan(config, cache=cache)
    cache.close()
    with sqlite3.connect(tmp_path / "cache" / cache_mod.FILE_NAME) as db:
        total, old_rows = db.execute(
            "SELECT sum(length(value)), sum(length(key) = 20 AND value = ?) FROM entries",
            (b"x" * 1000,),
        ).fetchone()
    assert total <= 20_000
    assert old_rows < 50
    assert scan(config, cache=ScanCache.open(tmp_path / "cache")) == scan(config)


def test_the_cache_directory_follows_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_default = cache_mod.directory_from(None)
    assert home_default == Path.home() / ".cache" / "tripl"
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/ignored")
    assert cache_mod.directory_from(None) == home_default
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert cache_mod.directory_from(None) == tmp_path / "xdg" / "tripl"
    monkeypatch.setenv(cache_mod.ENV_DIR, str(tmp_path / "env"))
    assert cache_mod.directory_from(None) == tmp_path / "env"
    assert cache_mod.directory_from(tmp_path / "flag") == tmp_path / "flag"


# --- the CLI ---------------------------------------------------------------------------------
@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = _repo(tmp_path / "repo", {**SOURCES, ".tripl/check.yml": CONFIG})
    (root / ".git").mkdir()
    monkeypatch.chdir(root)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("tripl check --list sent a request")

    monkeypatch.setattr(httpx.AsyncClient, "send", refuse)
    return root


def _default_cache() -> Path:
    return Path.home() / ".cache" / "tripl" / cache_mod.FILE_NAME


def _listed(capsys: pytest.CaptureFixture[str], *flags: str) -> tuple[str, dict[str, Any]]:
    assert main(["check", "--list", "--format", "json", *flags]) == 0
    captured = capsys.readouterr()
    document = json.loads(captured.out)
    for volatile in ("generated_at", "duration_ms"):
        assert volatile in document
        document[volatile] = None
    return captured.err, document


def test_list_prints_the_same_from_the_cache_and_follows_an_edit(
    checkout: Path, capsys: pytest.CaptureFixture[str], tokenized: list[str]
) -> None:
    first = _listed(capsys)
    assert _default_cache().is_file()
    tokenized.clear()
    assert _listed(capsys) == first
    # The whole output came from the cache: nothing was tokenized, nor verified
    # (TRIPL_CHECK_CACHE_VERIFY tokenizes outside the cache module).
    assert tokenized == []
    (checkout / "Feature/Quiet.swift").write_text(
        'func f() { Analytics.shared.log(category: "fresh") }\n', encoding="utf-8"
    )
    edited = _listed(capsys)
    assert edited != first
    assert edited == _listed(capsys, "--no-cache")
    assert main(["check", "--list"]) == 0
    text = capsys.readouterr().out
    assert main(["check", "--list", "--no-cache"]) == 0
    assert capsys.readouterr().out == text


def test_no_cache_and_its_variable_write_nothing(
    checkout: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _listed(capsys, "--no-cache")
    monkeypatch.setenv(cache_mod.ENV_DISABLE, "1")
    _listed(capsys)
    assert not _default_cache().exists()
    monkeypatch.setenv(cache_mod.ENV_DISABLE, "0")
    _listed(capsys)
    assert _default_cache().is_file()


def test_cache_dir_and_its_variable_name_the_directory(
    checkout: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _listed(capsys, "--cache-dir", str(tmp_path / "flag"))
    assert (tmp_path / "flag" / cache_mod.FILE_NAME).is_file()
    monkeypatch.setenv(cache_mod.ENV_DIR, str(tmp_path / "env"))
    _listed(capsys)
    assert (tmp_path / "env" / cache_mod.FILE_NAME).is_file()
    assert not _default_cache().exists()


def test_the_two_cache_flags_are_one_choice(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["check", "--list", "--no-cache", "--cache-dir", "x"])
    assert exited.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


@pytest.mark.usefixtures("configured_env")
@pytest.mark.parametrize("flags", [["--no-cache"], ["--cache-dir", "x"]])
def test_a_cache_flag_is_refused_beside_payloads(
    checkout: Path, capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    (checkout / "events.ndjson").write_text('{"event": "x"}\n', encoding="utf-8")
    assert main(["check", "--payloads", "events.ndjson", *flags]) == 2
    assert f"{flags[0]} is about the cache of the source scan" in capsys.readouterr().err


# --- a directory another user could have planted rows in is not used --------------------------
@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership only")
def test_an_own_private_cache_directory_is_used_without_a_warning(tmp_path: Path) -> None:
    directory = tmp_path / "cache"
    directory.mkdir()
    directory.chmod(0o700)
    warnings: list[str] = []
    assert ScanCache.open(directory, warn=warnings.append).persistent
    assert warnings == []


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership only")
@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777])
def test_a_group_or_world_writable_cache_directory_is_not_used(tmp_path: Path, mode: int) -> None:
    directory = tmp_path / "cache"
    directory.mkdir()
    directory.chmod(mode)
    warnings: list[str] = []
    cache = ScanCache.open(directory, warn=warnings.append)
    assert not cache.persistent
    assert len(warnings) == 1
    assert "is writable by group or others" in warnings[0]
    assert not (directory / cache_mod.FILE_NAME).exists()


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership only")
def test_a_world_writable_cache_file_is_not_used(tmp_path: Path) -> None:
    directory = tmp_path / "cache"
    first = ScanCache.open(directory)
    scan(_config(_repo(tmp_path / "repo")), cache=first)
    first.close()
    (directory / cache_mod.FILE_NAME).chmod(0o666)
    warnings: list[str] = []
    assert not ScanCache.open(directory, warn=warnings.append).persistent
    assert len(warnings) == 1


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership only")
@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_a_writable_sidecar_file_makes_the_cache_unused(tmp_path: Path, suffix: str) -> None:
    directory = tmp_path / "cache"
    directory.mkdir()
    directory.chmod(0o700)
    sidecar = directory / f"{cache_mod.FILE_NAME}{suffix}"
    sidecar.write_bytes(b"planted")
    sidecar.chmod(0o666)
    reason = cache_mod.untrusted_reason(directory)
    assert reason is not None
    assert reason.endswith("is writable by group or others")
    assert suffix in reason


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership only")
def test_a_cache_directory_owned_by_another_user_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "cache"
    directory.mkdir()
    directory.chmod(0o700)
    monkeypatch.setattr(os, "getuid", lambda: directory.stat().st_uid + 1)
    warnings: list[str] = []
    assert not ScanCache.open(directory, warn=warnings.append).persistent
    assert len(warnings) == 1
    assert "owned by another user" in warnings[0]


def test_ownership_is_not_checked_where_the_platform_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "cache"
    directory.mkdir()
    directory.chmod(0o777)
    monkeypatch.delattr(os, "getuid", raising=False)
    assert cache_mod.untrusted_reason(directory) is None
