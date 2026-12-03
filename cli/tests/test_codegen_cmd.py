"""``tripl codegen`` and ``tripl export`` end to end: config, the export read, files, exit codes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest

from tripl_cli.cli import main
from tripl_cli.commands.export import safe_name, schema_files

from .conftest import API_BASE, FakeInstance, make_branch

FIXTURES = Path(__file__).parent / "codegen"
EXPORT_URL = f"{API_BASE}/projects/demo/plan/export"
MODEL = json.loads((FIXTURES / "model.json").read_text(encoding="utf-8"))
REVISION = MODEL["revision"]
PLAN_HASH = MODEL["plan_hash"]

BUNDLE = {
    "format": "jsonschema",
    "revision": REVISION,
    "branch": "main",
    "schemas": {
        "se/home:open:card": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["category"],
            "properties": {"category": {"const": "home"}},
        },
        "sd/iglu:com.example/checkout_started/jsonschema/1-0-0": {"type": "object"},
        "legacy/../../escape": {"type": "object"},
        "legacy/..//escape": {"type": "object"},
    },
}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / ".tripl").mkdir(parents=True)
    (root / ".git").mkdir()
    shutil.copy(FIXTURES / "check.yml", root / ".tripl" / "check.yml")
    (root / "model.json").write_text(json.dumps(MODEL), encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def _exporter(tripl_api: FakeInstance) -> Any:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("format") == "jsonschema":
            return httpx.Response(200, json=BUNDLE)
        # The route names the branch it read, "main" for main.
        branch = "checkout-redesign" if "branch" in request.url.params else "main"
        return httpx.Response(200, json=dict(MODEL, branch=branch))

    return tripl_api.handler(EXPORT_URL, respond)


# --- codegen: offline, from a saved model ----------------------------------------------
def test_codegen_writes_every_file_then_check_is_clean(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["codegen", "--model", "model.json"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("tripl codegen - offline (from --model)\n")
    assert f"15 files from the plan (revision {REVISION} of main): 15 created" in out
    assert "  created    generated/swift/AppEvents.swift" in out
    golden = FIXTURES / "golden" / "ts" / "legacyTracking.ts"
    assert (repo / "generated/ts/legacyTracking.ts").read_bytes() == golden.read_bytes()

    assert main(["codegen", "--model", "model.json", "--check"]) == 0
    assert "15 generated files are in sync with the plan" in capsys.readouterr().out


def test_check_exits_1_on_a_changed_a_missing_and_a_stale_file_and_writes_nothing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["codegen", "--model", "model.json"]) == 0
    generated = repo / "generated"
    edited = generated / "ts" / "appEvents.ts"
    edited.write_text(edited.read_text(encoding="utf-8") + "// hand edit\n", encoding="utf-8")
    (generated / "kotlin" / "AppEvents.kt").unlink()
    stale = generated / "swift" / "OldTracking.swift"
    shutil.copy(generated / "swift" / "AppEvents.swift", stale)
    helper = generated / "swift" / "Helpers.swift"
    helper.write_text("// written by hand\n", encoding="utf-8")
    capsys.readouterr()

    assert main(["codegen", "--model", "model.json", "--check", "--json"]) == 1
    captured = capsys.readouterr()
    document = json.loads(captured.out)
    assert document["command"] == "codegen"
    assert document["check"] is True and document["exit_code"] == 1
    assert document["revision"] == REVISION
    drift = {
        row["path"]: row["status"] for row in document["files"] if row["status"] != "unchanged"
    }
    assert drift == {
        "generated/ts/appEvents.ts": "changed",
        "generated/kotlin/AppEvents.kt": "created",
        "generated/swift/OldTracking.swift": "stale",
    }
    assert "3 of 16 generated files are out of date" in captured.err
    # --check wrote nothing and removed nothing.
    assert "// hand edit" in edited.read_text(encoding="utf-8")
    assert stale.exists() and not (generated / "kotlin" / "AppEvents.kt").exists()

    assert main(["codegen", "--model", "model.json"]) == 0
    assert not stale.exists(), "a stale generated file is removed on a write"
    assert helper.exists(), "a file without the generated header is never touched"
    assert main(["codegen", "--model", "model.json", "--check"]) == 0


def test_stale_removal_spares_other_projects_and_languages_the_run_skips(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["codegen", "--model", "model.json"]) == 0
    generated = repo / "generated"
    # Another project's generated file sharing the output directory.
    other = generated / "swift" / "OtherTracking.swift"
    other.write_text(
        (generated / "swift" / "AppEvents.swift")
        .read_text(encoding="utf-8")
        .replace("// Plan: project demo, ", "// Plan: project other, ", 1),
        encoding="utf-8",
    )
    # A generated file of this project, of a language this run writes elsewhere.
    kotlin_in_swift = generated / "swift" / "Stray.kt"
    shutil.copy(generated / "kotlin" / "AppEvents.kt", kotlin_in_swift)
    # A generated file of this project that this run no longer produces: stale.
    stale = generated / "swift" / "OldTracking.swift"
    shutil.copy(generated / "swift" / "AppEvents.swift", stale)
    capsys.readouterr()

    assert main(["codegen", "--model", "model.json"]) == 0
    assert not stale.exists()
    assert other.exists(), "another project's generated file is never removed"
    assert kotlin_in_swift.exists(), "only the languages written into a directory are swept"


def test_a_new_revision_with_the_same_content_is_not_drift(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["codegen", "--model", "model.json"]) == 0
    moved = dict(MODEL, revision="00000000-0000-4000-8000-000000000001")
    (repo / "model.json").write_text(json.dumps(moved), encoding="utf-8")
    assert main(["codegen", "--model", "model.json", "--check"]) == 0
    # ...while a new content hash is.
    changed = dict(moved, plan_hash="ffffffffffff")
    (repo / "model.json").write_text(json.dumps(changed), encoding="utf-8")
    assert main(["codegen", "--model", "model.json", "--check"]) == 1


def test_lang_limits_the_run_to_one_language(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # One language: --out is the directory itself, as in `--lang swift --out App/Generated`.
    assert main(["codegen", "--model", "model.json", "--lang", "ts", "--out", "web"]) == 0
    written = sorted(path.relative_to(repo).as_posix() for path in (repo / "web").rglob("*"))
    assert written == [
        "web/appEvents.ts",
        "web/legacyTracking.ts",
        "web/screenTracking.ts",
        "web/sdTracking.ts",
        "web/triplTransport.ts",
    ]
    check = ["codegen", "--model", "model.json", "--lang", "ts", "--out", "web", "--check"]
    assert main(check) == 0
    # Several languages: one directory per language under --out.
    assert main(["codegen", "--model", "model.json", "--out", "all"]) == 0
    assert sorted(path.name for path in (repo / "all").iterdir()) == ["kotlin", "swift", "ts"]


def test_codegen_without_a_check_config_is_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    assert main(["codegen", "--model", "x.json"]) == 2
    assert "no check config found" in capsys.readouterr().err


def test_a_model_file_that_is_not_an_export_is_exit_2(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "bundle.json").write_text(json.dumps(BUNDLE), encoding="utf-8")
    assert main(["codegen", "--model", "bundle.json"]) == 2
    assert "is not a codegen_model export" in capsys.readouterr().err


def test_an_event_type_the_plan_lacks_is_exit_1(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = dict(MODEL, event_types=[t for t in MODEL["event_types"] if t["name"] != "sd"])
    (repo / "model.json").write_text(json.dumps(model), encoding="utf-8")
    assert main(["codegen", "--model", "model.json"]) == 1
    assert "the plan has no event type named 'sd'" in capsys.readouterr().err


def test_without_a_plan_hash_a_part_or_another_branch_checks_clean(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The fallback hash is the plan's: not the run's languages, nor its branch."""
    unhashed = {key: value for key, value in MODEL.items() if key != "plan_hash"}
    (repo / "main.json").write_text(json.dumps(dict(unhashed, branch="main")), "utf-8")
    (repo / "feature.json").write_text(json.dumps(dict(unhashed, branch="feature-x")), "utf-8")
    assert main(["codegen", "--model", "main.json"]) == 0
    assert main(["codegen", "--model", "main.json", "--check"]) == 0
    assert main(["codegen", "--model", "main.json", "--lang", "swift", "--check"]) == 0
    assert main(["codegen", "--model", "feature.json"]) == 0
    capsys.readouterr()
    assert main(["codegen", "--model", "main.json", "--check"]) == 0, capsys.readouterr().out
    changed = dict(unhashed, branch="main", revision="other")
    (repo / "revised.json").write_text(json.dumps(changed), "utf-8")
    assert main(["codegen", "--model", "revised.json", "--check"]) == 0


# --- codegen: from the instance --------------------------------------------------------
def test_codegen_reads_the_codegen_model_export(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    route = _exporter(tripl_api)
    assert main(["codegen", "--check"]) == 1  # nothing generated yet: all 15 are missing
    request = route.calls.last.request
    assert request.url.params["format"] == "codegen_model"
    assert "branch" not in request.url.params
    assert capsys.readouterr().out.startswith("tripl codegen - http://tripl.test")


@pytest.mark.parametrize("command", [["codegen", "--check"], ["export", "--format", "jsonschema"]])
def test_an_unavailable_instance_is_exit_4_not_drift(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    tripl_api.handler(EXPORT_URL, lambda request: httpx.Response(503, json={"detail": "busy"}))
    assert main(command) == 4
    assert "nothing was checked (exit 4)" in capsys.readouterr().err


@pytest.mark.parametrize("command", [["codegen", "--check"], ["export", "--format", "jsonschema"]])
def test_a_redirect_loop_is_exit_1_because_a_retry_will_not_fix_it(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    # A read follows redirects; a proxy that sends it back where it came from
    # is a configuration to fix, not an outage to let pass.
    tripl_api.handler(
        EXPORT_URL, lambda request: httpx.Response(302, headers={"Location": str(request.url)})
    )
    assert main(command) == 1
    assert "TooManyRedirects" in capsys.readouterr().err


def test_codegen_resolves_a_branch_and_names_it_in_the_header(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api)
    assert main(["codegen", "--branch", "checkout-redesign"]) == 0
    assert route.calls.last.request.url.params["branch"] == "b-9f21"
    header = (repo / "generated/swift/AppEvents.swift").read_text(encoding="utf-8")
    assert f"// Plan: project demo, branch checkout-redesign, plan {PLAN_HASH}." in header


def test_model_and_branch_together_are_refused(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["codegen", "--model", "model.json", "--branch", "x"]) == 2
    assert "drop --branch" in capsys.readouterr().err


def test_codegen_branch_if_exists_uses_an_open_branch(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api)
    assert main(["codegen", "--branch-if-exists", "checkout-redesign", "--json"]) == 0
    assert route.calls.last.request.url.params["branch"] == "b-9f21"
    captured = capsys.readouterr()
    plan_branch = json.loads(captured.out)["plan_branch"]
    # This fake instance predates `merge_with_main` (test_codegen_merged.py).
    assert plan_branch.pop("merged_with_main")["unavailable"] == "server_too_old"
    assert plan_branch == {
        "requested": "checkout-redesign",
        "status": "draft",
        "used": "branch",
    }
    assert "Plan branch" not in captured.err


@pytest.mark.parametrize(
    ("rows", "note"),
    [
        ([], "Plan branch checkout-redesign not found: used the main plan."),
        (
            [make_branch(status="merged")],
            "Plan branch checkout-redesign is merged: used the main plan.",
        ),
    ],
)
def test_codegen_branch_if_exists_reads_main_and_says_so(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    rows: list[dict[str, Any]],
    note: str,
) -> None:
    tripl_api.branches("demo", rows)
    route = _exporter(tripl_api)
    # The environment variable means the flag, for codegen as for check.
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "checkout-redesign")
    assert main(["codegen", "--json"]) == 0
    assert "branch" not in route.calls.last.request.url.params
    captured = capsys.readouterr()
    assert note in captured.err
    document = json.loads(captured.out)
    assert document["branch"] is None
    assert document["plan_branch"]["used"] == "main"
    header = (repo / "generated/swift/AppEvents.swift").read_text(encoding="utf-8")
    assert "branch main" in header


def test_codegen_branch_on_a_merged_branch_warns(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch(status="merged")])
    route = _exporter(tripl_api)
    assert main(["codegen", "--branch", "checkout-redesign"]) == 0
    assert route.calls.last.request.url.params["branch"] == "b-9f21"
    assert "Warning: plan branch checkout-redesign is merged" in capsys.readouterr().out


def test_codegen_refuses_both_branch_flags(
    repo: Path, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["codegen", "--branch", "a", "--branch-if-exists", "b"]) == 2
    assert "both name the plan branch" in capsys.readouterr().err


def test_model_refuses_the_flag_and_ignores_the_environment(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["codegen", "--model", "model.json", "--branch-if-exists", "x"]) == 2
    assert "drop --branch-if-exists" in capsys.readouterr().err
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "checkout-redesign")
    assert main(["codegen", "--model", "model.json"]) == 0
    assert "Plan branch" not in capsys.readouterr().out


def test_export_honours_the_config_key_but_not_the_environment(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listing = tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api)
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "checkout-redesign")
    assert main(["export", "--format", "codegen_model"]) == 0
    assert not listing.called
    capsys.readouterr()
    monkeypatch.delenv("TRIPL_PLAN_BRANCH")
    config = repo / ".tripl" / "check.yml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nbranch_if_exists: feature/login\n",
        encoding="utf-8",
    )
    assert main(["export", "--format", "codegen_model"]) == 0
    assert "branch" not in route.calls.last.request.url.params
    captured = capsys.readouterr()
    assert "Plan branch feature/login not found: used the main plan." in captured.err
    assert json.loads(captured.out)["revision"] == REVISION


def test_check_stays_clean_when_the_plan_branch_merges(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Files generated while the plan branch was open name it in their header.
    # Once it merges the same run reads main: same plan content, another branch
    # name, and that alone must not turn `--check` red.
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "checkout-redesign")
    tripl_api.branches("demo", [make_branch()])
    _exporter(tripl_api)
    assert main(["codegen"]) == 0
    generated = repo / "generated/swift/AppEvents.swift"
    before = generated.read_bytes()
    assert b"branch checkout-redesign, plan" in before

    tripl_api.branches("demo", [make_branch(status="merged")])
    capsys.readouterr()
    assert main(["codegen", "--check"]) == 0
    out = capsys.readouterr().out
    assert "15 generated files are in sync with the plan" in out
    assert "Plan branch checkout-redesign is merged: used the main plan." in out
    # A write changes nothing either: the files are current.
    assert main(["codegen"]) == 0
    assert "0 created, 0 changed, 15 unchanged" in capsys.readouterr().out
    assert generated.read_bytes() == before


def test_another_branch_name_does_not_hide_a_change_of_content(
    repo: Path, tripl_api: FakeInstance, configured_env: None
) -> None:
    tripl_api.branches("demo", [make_branch()])
    _exporter(tripl_api)
    assert main(["codegen", "--branch", "checkout-redesign"]) == 0
    generated = repo / "generated/swift/AppEvents.swift"
    text = generated.read_text(encoding="utf-8")
    # The plan hash differs: the file is of another plan, whatever the branch.
    generated.write_text(text.replace(PLAN_HASH, "0" * len(PLAN_HASH), 1), encoding="utf-8")
    assert main(["codegen", "--check"]) == 1
    # So does the body.
    generated.write_text(text + "// hand edit\n", encoding="utf-8")
    assert main(["codegen", "--check"]) == 1


def test_an_empty_branch_if_exists_names_no_branch(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # What `--branch-if-exists "$VARIABLE"` passes when the pipeline has no such variable.
    listing = tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api)
    assert main(["codegen", "--branch-if-exists", "", "--json"]) == 0
    assert not listing.called
    assert "branch" not in route.calls.last.request.url.params
    captured = capsys.readouterr()
    assert "Plan branch" not in captured.err
    assert json.loads(captured.out)["plan_branch"] is None


def test_the_environment_says_when_it_replaces_the_config_branch(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api)
    config = repo / ".tripl" / "check.yml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nbranch: checkout-redesign\n", encoding="utf-8"
    )
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "feature/x")
    assert main(["codegen", "--check"]) == 1
    assert "branch" not in route.calls.last.request.url.params
    captured = capsys.readouterr()
    assert (
        "TRIPL_PLAN_BRANCH names plan branch feature/x, so `branch` in the check config "
        "(checkout-redesign) is not used." in captured.err
    )
    # The same name from both places is nothing to report.
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "checkout-redesign")
    assert main(["codegen"]) == 0
    assert "is not used" not in capsys.readouterr().err


def test_export_on_a_merged_branch_warns_without_naming_a_flag_it_lacks(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch(status="merged")])
    _exporter(tripl_api)
    assert main(["export", "--format", "codegen_model", "--branch", "checkout-redesign"]) == 0
    err = capsys.readouterr().err
    assert (
        "Warning: plan branch checkout-redesign is merged, so this run read its frozen copy, "
        "not the main plan. Name no branch to read main, or set `branch_if_exists` in the "
        "check config.\n" in err
    )
    assert "--branch-if-exists" not in err
    with pytest.raises(SystemExit):
        main(["export", "--format", "codegen_model", "--branch-if-exists", "x"])


# --- export ------------------------------------------------------------------------------
def test_safe_names_never_leave_the_output_directory() -> None:
    assert safe_name("home:open:card") == "home_open_card"
    assert safe_name("../../escape") == "escape"
    assert safe_name("..") == "_"
    assert safe_name("") == "_"
    files = schema_files(BUNDLE, Path("out"))
    names = sorted(path.as_posix() for path in files)
    assert names == [
        "out/legacy/escape-2.schema.json",
        "out/legacy/escape.schema.json",
        "out/sd/iglu_com.example_checkout_started_jsonschema_1-0-0.schema.json",
        "out/se/home_open_card.schema.json",
    ]


def test_an_event_type_with_a_slash_in_its_name_keeps_its_own_folder() -> None:
    """The schema's ``x-tripl.event_type`` says where the type ends in its key."""
    web_app = {"x-tripl": {"event_type": "web/app", "identity": "open"}}
    web = {"x-tripl": {"event_type": "web", "identity": "app_open"}}
    nested = {"x-tripl": {"event_type": "se", "identity": "a/b"}}
    plain = {"type": "object"}
    bundle = {
        "schemas": {"web/app/open": web_app, "web/app_open": web, "se/a/b": nested, "old/x": plain}
    }
    files = {path.as_posix(): schema for path, schema in schema_files(bundle, Path("p")).items()}
    assert files == {
        "p/web_app/open.schema.json": web_app,
        "p/web/app_open.schema.json": web,
        "p/se/a_b.schema.json": nested,
        "p/old/x.schema.json": plain,
    }


def test_export_writes_the_bundle_and_one_schema_per_event(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    route = _exporter(tripl_api)
    assert main(["export", "--format", "jsonschema", "--out", "schemas", "--json"]) == 0
    assert route.calls.last.request.url.params["format"] == "jsonschema"
    document = json.loads(capsys.readouterr().out)
    assert document["command"] == "export"
    assert document["format"] == "jsonschema"
    assert document["schemas"] == 4
    assert document["files"][0] == "schemas/bundle.json"
    bundle = json.loads((repo / "schemas/bundle.json").read_text(encoding="utf-8"))
    assert bundle == BUNDLE
    schema = json.loads((repo / "schemas/se/home_open_card.schema.json").read_text("utf-8"))
    assert schema["required"] == ["category"]
    assert not (repo.parent / "escape.schema.json").exists()


def test_export_removes_the_schemas_of_events_that_left_the_plan(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    served = {"schemas": {"se/a": {"a": 1}, "se/b": {"b": 1}, "old/x": {"x": 1}}}

    def respond(request: httpx.Request) -> httpx.Response:
        bundle = {"format": "jsonschema", "revision": REVISION, "branch": "main", **served}
        return httpx.Response(200, json=bundle)

    tripl_api.handler(EXPORT_URL, respond)
    assert main(["export", "--format", "jsonschema", "--out", "plan"]) == 0
    (repo / "plan/se/notes.md").write_text("mine\n", encoding="utf-8")
    served["schemas"] = {"se/a": {"a": 2}}
    capsys.readouterr()
    assert main(["export", "--format", "jsonschema", "--out", "plan"]) == 0
    assert "Removed 2 schema file(s)" in capsys.readouterr().out
    left = sorted(path.relative_to(repo / "plan").as_posix() for path in (repo / "plan").rglob("*"))
    # The event type with no schema left goes; a file no export wrote stays.
    assert left == ["bundle.json", "se", "se/a.schema.json", "se/notes.md"]


def test_export_into_another_branchs_export_removes_none_of_its_schemas(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Another project's or branch's ``bundle.json`` in DIR: its schemas are not this export's."""
    branch_id = "00000000-0000-0000-0000-00000000000a"
    other = {"branch": "main", "branch_id": "00000000-0000-0000-0000-00000000000b"}
    (repo / "plan/page").mkdir(parents=True)
    (repo / "plan/bundle.json").write_text(
        json.dumps({**other, "format": "jsonschema", "schemas": {"page/home": {"h": 1}}}),
        encoding="utf-8",
    )
    (repo / "plan/page/home.schema.json").write_text('{"h": 1}\n', encoding="utf-8")

    def respond(request: httpx.Request) -> httpx.Response:
        bundle = {"format": "jsonschema", "revision": REVISION, "branch": "main"}
        return httpx.Response(
            200, json={**bundle, "branch_id": branch_id, "schemas": {"screen/open": {"o": 1}}}
        )

    tripl_api.handler(EXPORT_URL, respond)
    assert main(["export", "--format", "jsonschema", "--out", "plan"]) == 0
    assert "Removed" not in capsys.readouterr().out
    left = sorted(path.relative_to(repo / "plan").as_posix() for path in (repo / "plan").rglob("*"))
    assert left == [
        "bundle.json",
        "page",
        "page/home.schema.json",
        "screen",
        "screen/open.schema.json",
    ]


def test_export_removes_the_file_an_older_export_placed_by_the_first_slash(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``web/app/signup`` of event type ``web/app`` once went to ``web/app_signup``.

    Exported again into that DIR, it moves to ``web_app/signup``: the older
    file goes, or the event's schema would be there twice.
    """
    schema = {"x-tripl": {"event_type": "web/app", "identity": "signup"}}
    bundle = {"format": "jsonschema", "revision": REVISION, "branch": "main"}
    served = {**bundle, "schemas": {"web/app/signup": schema}}
    (repo / "plan/web").mkdir(parents=True)
    (repo / "plan/bundle.json").write_text(json.dumps(served), encoding="utf-8")
    (repo / "plan/web/app_signup.schema.json").write_text(json.dumps(schema), encoding="utf-8")
    tripl_api.handler(EXPORT_URL, lambda request: httpx.Response(200, json=served))
    assert main(["export", "--format", "jsonschema", "--out", "plan"]) == 0
    capsys.readouterr()
    left = sorted(path.relative_to(repo / "plan").as_posix() for path in (repo / "plan").rglob("*"))
    assert left == ["bundle.json", "web_app", "web_app/signup.schema.json"]


def test_export_prints_to_stdout_without_out(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _exporter(tripl_api)
    assert main(["export", "--format", "codegen_model"]) == 0
    assert json.loads(capsys.readouterr().out) == MODEL


def test_export_json_needs_an_output_directory(
    repo: Path, configured_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["export", "--format", "jsonschema", "--json"]) == 2
    assert "add --out DIR" in capsys.readouterr().err


def test_a_saved_codegen_model_export_feeds_codegen(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _exporter(tripl_api)
    assert main(["export", "--format", "codegen_model", "--out", "saved"]) == 0
    capsys.readouterr()
    assert main(["codegen", "--model", "saved/codegen_model.json"]) == 0
    assert (repo / "generated/kotlin/SdTracking.kt").exists()


def test_codegen_reads_the_plan_branch_pattern_from_the_environment(
    repo: Path,
    tripl_api: FakeInstance,
    configured_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tripl_api.branches("demo", [make_branch()])
    route = _exporter(tripl_api)
    monkeypatch.setenv("TRIPL_PLAN_BRANCH", "feature/checkout-redesign_v2")
    monkeypatch.setenv("TRIPL_PLAN_BRANCH_PATTERN", "^feature/([a-z-]+)_")
    assert main(["codegen", "--json"]) == 0
    assert route.calls.last.request.url.params["branch"] == "b-9f21"
    assert json.loads(capsys.readouterr().out)["plan_branch"]["pattern"] == {
        "pattern": "^feature/([a-z-]+)_",
        "name": "feature/checkout-redesign_v2",
        "match": "checkout-redesign",
    }
