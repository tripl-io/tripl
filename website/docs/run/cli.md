---
title: Operator CLI
sidebar_position: 5
---

# Operator CLI

`tripl` is a small command-line client for a tripl instance. Most of it talks to
a **running instance** over HTTP; two commands instead act on a **directory and
the local Docker daemon**, and those are the ones that bring an instance into
existence in the first place.

Four commands ask a question about the instance as a whole and change nothing:

- **`tripl doctor`** — runs six diagnostic checks and tells you what is broken,
  why, and what to do about it. Exits non-zero when something is wrong.
- **`tripl status`** — a quick live view of every project: events, scan configs,
  open signals, firing monitors, reconciliation coverage. Always exits 0.
- **`tripl watch`** — follow mode. Prints what changes while you watch: replay
  chunk progress, jobs starting and finishing, signals opening, alert deliveries
  failing. Runs until you stop it. Never reports a verdict.
- **`tripl whoami`** — which account the configured key acts as, the
  organization it is bound to, and its scope. See [`tripl whoami`](#tripl-whoami).

Two more act on a **class of objects** and are spelled `<plural-noun> <verb>`:

- **`tripl scans`** — `list` the scan configurations, print one's `jobs`, `run`
  one now, `cancel` an active job.
- **`tripl drifts`** — `list` schema drifts, `dismiss` one, `reopen` one.

One more records a single fact about a project and is one word:

- **`tripl annotate`** — post a deploy or release marker onto every monitoring
  (Volume tab) chart in a project, from a CI step. See [`tripl annotate`](#tripl-annotate).

The commands listed in [Write safety](#write-safety) — `scans run`,
`scans cancel`, `drifts dismiss`, `drifts reopen`, `annotate` and `docs push` —
are the CLI's **only mutating commands**. Read that section before you use one.
Every other command that talks to an instance is read-only, and a `tk_r_` key is
enough for all of them.

Two more are read-only in full, and answer questions about the **content**
rather than the machinery:

- **`tripl events`** — `list` the catalog with the API's own filters, `show` one
  event with its field values resolved to field names.
- **`tripl plan`** — the shape events are declared to have: `types`, one type's
  `fields`, the documented `properties`, the plan `branches`, the stored
  `revisions`, and `search` across all of it.

Both read one project at a time, so both need `--project SLUG` exactly once, and
every verb but `plan branches` and `plan revisions` takes `--branch` to read a
plan branch instead of the live main plan.

One more reads how a **release** is doing, and needs `--project SLUG` once:

- **`tripl release`** — `scorecard <version>` says, for the events the branches
  shipping that app version added or changed, whether each one arrived, and can
  act as a release gate. See [`tripl release scorecard`](#tripl-release-scorecard).

One more checks **your code** against the plan, and is one word:

- **`tripl check`** — scans source files for tracking calls, or reads a file of
  captured events, and reports unknown events, unknown fields, missing required
  fields and values the plan does not allow. Built for a CI step, with GitLab
  Code Quality, JUnit and SARIF reports. See [`tripl check`](#tripl-check).

It sends a `POST`, but only to carry the calls it found to the validator: it
changes nothing, and a `tk_r_` key is enough.

Two more turn the plan **into files** in your repository. Both only read the
instance; the files they write are local:

- **`tripl codegen`** — generates typed Swift, Kotlin and TypeScript tracking
  code from the plan, on top of your own tracking wrapper, with a `--check` mode
  for CI. See [`tripl codegen`](#tripl-codegen).
- **`tripl export`** — writes the plan as a JSON Schema bundle, one schema per
  event, or as the model `tripl codegen --model` reads. See
  [`tripl export`](#tripl-export).

One more keeps the team's **notes**, the project's and the organization's
Markdown docs catalog:

- **`tripl docs`** — `ls` the notes, `cat` one, `pull` a scope into a local
  folder and `push` a folder back as one import. `push` is a write: it needs a
  `tk_w_` key and asks first. See [`tripl docs`](#tripl-docs).

Two act on a **host**, not on an instance — no URL, no API key, no HTTP except a
`/health` poll at the end:

- **`tripl install`** — writes `compose.yaml`, `infra/rabbitmq/rabbitmq.conf` and
  a generated `0600` `.env` into a directory, runs `docker compose pull` and
  `docker compose up -d` in it, and waits until the instance answers. This is the
  executable form of [Self-hosting & Deployment](./deployment.md).
- **`tripl upgrade`** — moves an installed stack to a new image tag: pull, move
  the `TRIPL_VERSION` pin, restart, wait.

Everything that talks to an instance is a pure HTTP client of the
[`/api/v1`](../integrate/agent-api-guide.md) surface, exactly like the
[MCP server](../integrate/mcp-server.md) — it imports no backend code and never
touches the database. Since the two tools now
[share one request layer](#one-request-layer-shared-with-the-mcp-server), a path
or a response projection is defined in exactly one place for both. They also
read **the same two environment variables**, so a shell configured for one is
configured for the other. `install` and `upgrade` are the exception in both
directions: they run a subprocess (`docker`), and they read neither variable.

:::note What this page is for
`tripl doctor` exists because of a four-day incident in which a scan config had
been failing behind a generic *"Scan failed due to an internal error"*, events'
`last_seen_at` had frozen with no visible cause, an accepted schema drift had
silently deleted a field definition, and the scheduler's retry backoff looked
like a hung worker. Every one of those was visible through read-only REST calls.
This is the one invocation that surfaces them.
:::

## Install

The only runtime dependency is `httpx`. **Python 3.12 or newer is required for
the `pip` path only** — every `uv`-driven form below (`uvx`, and the
`uv run --project` checkout form) provisions a suitable interpreter itself, so a
host carrying `uv` and no Python at all still runs the CLI.

**From PyPI.** `tripl` is published, so this is the ordinary path:

```bash
uvx tripl doctor      # run it without installing anything permanently
pip install tripl     # or put it on PATH for good
```

**In a container.** `ghcr.io/tripl-io/tripl-cli` is the CLI on Python, with a
shell and no entrypoint, for CI jobs that run in an image. It is tagged with
each release (`X.Y.Z`, `X.Y` and `latest`), for `linux/amd64` and
`linux/arm64`, from the release after v0.3.2, and its working directory is
`/src`:

```bash
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/src" \
  ghcr.io/tripl-io/tripl-cli:X.Y.Z tripl check --list
```

`--user` keeps the reports a command writes yours: the image runs as root, like
the `python` images CI jobs use, so that a job can write into the workspace its
runner gives it.

**From a checkout.** The form to use when you are working on the CLI itself:

```bash
git clone https://github.com/tripl-io/tripl.git
uv run --project tripl/cli tripl --version
```

**From git, without a checkout.** How you get a revision that is not released
yet. Both forms below resolve, but neither is exercised by CI:

```bash
uvx --from 'git+https://github.com/tripl-io/tripl.git#subdirectory=cli' tripl doctor

pip install 'git+https://github.com/tripl-io/tripl.git#subdirectory=cli'
```

:::note "Install the CLI" and "`tripl install`" are different things
This section is about getting the `tripl` **command** onto your machine.
[`tripl install`](#tripl-install) is a *subcommand* of it that provisions a
**tripl server** on a host. You need the first before you can run the second —
`uvx tripl install ...` on the deploy host does both in one step.
:::

:::tip Distribution name vs import name
The distribution and the console script are both `tripl`; the *import* package
is `tripl_cli`. That is deliberate — the service's own source package is
`backend/src/tripl/`, so a distribution installing an importable `tripl` would
shadow it in any environment holding both.

The service is packaged as a *separate* distribution, `tripl-server`, and is
never published to an index — it ships as a container image. So `tripl` on PyPI
means this CLI and only this CLI.
:::

## Configuration

Two values are needed: the instance URL and an API key. Each is resolved
**independently**, through three layers, highest precedence first:

| # | Layer | Instance URL | API key |
|---|-------|--------------|---------|
| 1 | Command-line flag | `--url` (alias `--base-url`) | `--api-key` |
| 2 | Environment | `TRIPL_BASE_URL` | `TRIPL_API_KEY` |
| 3 | Config file | `base_url` | `api_key` |

Per field, not per source: `tripl --url https://staging.example.com doctor` with
the key still coming from the config file works exactly as you would expect. An
empty string counts as *absent* at every layer, so a Compose-materialised
`TRIPL_BASE_URL=""` falls through to the file instead of shadowing it with
nothing.

```bash
export TRIPL_BASE_URL=https://tripl.example.com
export TRIPL_API_KEY=tk_r_...
tripl doctor
```

One more variable is read, by [`tripl check`](#tripl-check) and
[`tripl codegen`](#tripl-codegen) only: `TRIPL_PLAN_BRANCH` names a plan branch
the way `--branch-if-exists` does, so a pipeline can export its git branch name
once. `--branch` and `--branch-if-exists` win over it, and it wins over `branch`
and `branch_if_exists` in the check configuration; when it replaces another
branch named there, a line on stderr says so. Empty counts as absent. Where
the flag would be refused the variable is ignored instead: by `tripl check --list`
and `tripl codegen --model` silently, and by a run pinned to a plan revision with
a line on stderr.

`TRIPL_PLAN_BRANCH_PATTERN`, read by the same two commands, is
`--plan-branch-pattern` given by the environment: a regular expression that
finds the plan branch name inside the name `TRIPL_PLAN_BRANCH`,
`--branch-if-exists` or `branch_if_exists` gives (`[A-Z]+-[0-9]+` finds
`ABC-123` in `feature/ABC-123_new-paywall`). The flag wins over it, and it wins
over `plan_branch_pattern` in the check configuration. Empty counts as absent.
See [Plan branches named after the tracker task](../integrate/tripl-check.md#plan-branch-pattern).

`tripl check` also reads two variables of its [scan cache](../integrate/tripl-check.md#cache):
`TRIPL_CACHE_DIR` is `--cache-dir` given by the environment (the flag wins), and
`TRIPL_NO_CACHE=1` is `--no-cache`. Empty, `0`, `false`, `no` and `off` count as
absent.

:::note There is no `TRIPL_URL`
Only `TRIPL_BASE_URL` is read — the same variable the
[MCP server](../integrate/mcp-server.md#configuration) uses. `TRIPL_URL` is
*detected* purely so that, when it is set and `TRIPL_BASE_URL` is not, the error
names the right variable instead of shrugging.
:::

A URL pasted from the browser with `/api/v1` already on the end is trimmed
rather than doubled, and a bare host with no scheme gets a corrected suggestion
in the error.

Use the final address, usually `https://`. Reads follow redirects, but a write
(`scans run`, `drifts dismiss`, `annotate`, `docs push`, …) that gets a redirect
fails and names where it was sent, because following it would re-send the write
as a `GET`.

### Config file

| Platform | Path |
|----------|------|
| Linux / BSD / macOS | `$XDG_CONFIG_HOME/tripl/config.toml`, else `~/.config/tripl/config.toml` |
| Windows | `%APPDATA%\tripl\config.toml`, else the `~/.config` fallback |

`XDG_CONFIG_HOME` is honoured on every platform, but only when it is an absolute
path. macOS uses `~/.config` rather than `~/Library/Application Support` because
this is a file an operator opens in `$EDITOR`, the same choice `git`, `gh`,
`aws`, `kubectl` and `docker` make.

```toml
# ~/.config/tripl/config.toml
base_url = "https://tripl.example.com"
api_key  = "tk_r_2f9c..."
```

Unknown keys and unknown tables are **ignored**, so an older CLI keeps working
against a file written by a newer one. `--config PATH` overrides discovery
entirely: a missing *default* file is fine, a missing `--config` path is an
error.

Three runs read none of this: [`tripl check --list`](#tripl-check-list),
[`tripl reproduce`](#tripl-reproduce) and
[`tripl journey-capture`](#tripl-journey-capture) talk to no instance, so they
do not look at the flags, the environment variables or the config file. A
malformed URL, a config file that is not valid TOML or a `--config` path that
does not exist is exit 2 for a command that resolves the settings, and does not
stop these three. Neither does it stop a flag that acts as soon as it is parsed
and runs no command: `--help`, `--version` and `tripl check --print-preset`.

:::warning Permissions on a file holding a key
On POSIX, a config file that contains an `api_key` and is readable by other
users produces one warning on stderr. Fix it with `chmod 600
~/.config/tripl/config.toml`. Passing `--api-key` on the command line is worse
still — it is visible to every user on the box through `ps(1)` and lands in your
shell history. Prefer the environment variable or the config file.
:::

### Which key to use

**A read-only `tk_r_` key is enough for `doctor`, `status`, `watch`, `scans
list`, `scans jobs` and `drifts list`, and it should be your default.** Those
six issue nothing but `GET`, so a write key buys them nothing and risks
everything.
A read key is also enough for the `events` and `plan` verbs, for
`tripl check`, which posts to a validator that changes nothing, and for
`tripl codegen` and `tripl export`, which only read the plan.

Six verbs mutate the instance and need a **`tk_w_` key backed by a user with
the editor or owner role**: `scans run`, `scans cancel`, `drifts dismiss`,
`drifts reopen`, `annotate` and `docs push`. The other `docs` verbs (`ls`, `cat`
and `pull`) only read.
Give them a key of their own rather than promoting the one in your cron job —
see [Write safety](#write-safety).

**`tripl install` and `tripl upgrade` need no key and no URL at all.** They act
on a directory and the local Docker daemon, so passing `--url` or `--api-key`
*explicitly* is **exit 2** rather than a silently ignored flag. An ambient
`TRIPL_BASE_URL` exported for `tripl doctor` does not trip that — only a flag you
typed does.

Create keys in the app at **Settings → API keys** (see
[API keys & governance](../administer/admin-guide.md#api-keys--governance)). The
role behind the key still matters for two things:

- **Owner role** — `data_source.last_test_message` is redacted for anyone below
  owner, so the *text* of a failed connection probe is only visible to an
  owner's key. doctor says so explicitly rather than reporting "no message".
- **Project-bound keys** — a key fenced to one project cannot list projects at
  all. Pass `--project <slug>`; see [below](#project-scoped-keys).

## `tripl doctor`

```
usage: tripl doctor [-h] [--url URL] [--api-key KEY] [--config PATH]
                    [--project SLUG] [--include-demo] [--json] [--strict]
                    [--timeout SECONDS] [--support-report PATH]
                    [--max-event-types N]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | Check only this project. Repeatable. Required for a project-scoped key. |
| `--include-demo` | Also check demo projects, which are excluded by default. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--strict` | Exit 3 on warnings too — never on skipped checks. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |
| `--support-report PATH` | Also write a privacy-safe JSON report to share with support. See [Support report](#support-report). |
| `--max-event-types N` | Event-type budget for the drift scan, default `200`, range 1–10000. |

A healthy instance:

```text
tripl doctor - https://tripl.example.com (from $TRIPL_BASE_URL)

PASS  connectivity  Reached https://tripl.example.com (from $TRIPL_BASE_URL); the API and its database are up.
PASS  auth          The API key authenticates as an instance-wide key (role: owner).
PASS  projects      1 project selected.
PASS  data_sources  1 data source(s) referenced by the selected scan configs; none reports a failed probe.
PASS  scans         1 scheduled scan configs are collecting on time.
PASS  drifts        1 event type(s) examined; no untriaged schema drift.

6 checks: 6 pass. No problems found.
```

An instance with the incident on it:

```text
tripl doctor - https://tripl.example.com (from $TRIPL_BASE_URL)

PASS  connectivity  Reached https://tripl.example.com (from $TRIPL_BASE_URL); the API and its database are up.
PASS  auth          The API key authenticates as an instance-wide key (role: owner).
PASS  projects      1 project selected.
FAIL  data_sources  1 referenced data source(s); see below.
      - fail: data_source_probe_failed 'warehouse-prod'
        Data source 'warehouse-prod' (used by scan config 'prod events', 'checkout funnel') last failed its connection test at 2026-07-29T19:08:09Z: 'FATAL: password authentication failed for user "tripl"'.
FAIL  scans         1 of 2 scheduled scan configs is not collecting.
      - fail: scan_config_failing [prod] 'prod events'
        Scan config 'prod events' (1h) has failed 5 consecutive scheduled runs since 2026-07-31T14:08:09Z. Last error: 'Scan failed due to an internal error.' - that is the backend's generic fallback, not the real cause, so the cause is in the worker log for job job-0.
      - warn: scan_backoff_active [prod] 'prod events'
        The scheduler has deliberately deferred the next attempt to not before 2026-07-31T22:08:09Z (about 4h after the last failure): 3 or more consecutive failures trigger a backoff, so the worker is not stuck.
WARN  drifts        1 event type(s) examined; see below.
      - warn: schema_field_deleted_by_accept [prod] 'app.screen_view'
        Field 'user_id' was deleted from event type 'app.screen_view' on 2026-07-26T19:08:09Z when a missing_field drift was accepted (by user uid-7).
      - warn: schema_drift_open [prod]
        Project 'prod' has 1 untriaged schema drifts (oldest detected 2026-07-28T19:08:09Z): app.screen_view.cart_value (type_changed)

6 checks: 3 pass, 1 warn, 2 fail. Exit 3.
Re-run with --json for the machine-readable form of every finding.
```

Output is **ASCII only and byte-identical whether stdout is a terminal or a
pipe** — no colour, no spinners, no cursor control. `tripl doctor | tee
incident.log` and what you saw on screen are the same artifact, and the log you
paste into a ticket carries no escape codes.

The six checks always run **in this order and exactly once each**; per-project
results are *findings inside* a check, never repeated checks. `SKIP` means "I
could not look", which is never the same thing as a pass — a run where nothing
reached a verdict is reported as `fail`, not as "0 failures".

### Support report

`tripl doctor --support-report PATH` runs the same checks and also writes a
JSON file you can attach to a support request or a public issue without
reviewing it line by line:

```bash
tripl doctor --support-report ./tripl-support.json
```

It is built from an **allowlist**: client and server versions, the API key's
scope (`instance`, `project` or `unknown`), each check's id and status, whether
it could run, and how many findings of each code it produced. It never contains
the instance URL, project slugs, object ids or names, finding messages or
evidence, headers, credentials, SQL, event payloads, raw exception text or
logs.

The file is written only to the path you give, is never uploaded, and is never
overwritten: an existing file or a missing directory is a usage error (exit
`2`), refused before any request is made. It is still written when the instance
is unreachable — `connectivity` then reports `instance_unreachable`, the other
checks are listed under `checks_not_run`, and the server version is `null`.
The server version comes from the `/health` probe; an instance older than the
CLI's server answers without it, so it is `null` there too.

A sample, for an instance with a failing scan config:

```json
{
  "api_key_scope": "instance",
  "checks": [
    {"could_run": true, "error_categories": [], "id": "connectivity", "status": "pass"},
    {"could_run": true, "error_categories": [], "id": "auth", "status": "pass"},
    {"could_run": true, "error_categories": [], "id": "projects", "status": "pass"},
    {"could_run": true, "error_categories": [], "id": "data_sources", "status": "pass"},
    {
      "could_run": true,
      "error_categories": [
        {"code": "scan_backoff_active", "count": 1},
        {"code": "scan_config_failing", "count": 1}
      ],
      "id": "scans",
      "status": "fail"
    },
    {"could_run": true, "error_categories": [], "id": "drifts", "status": "pass"}
  ],
  "checks_not_run": [],
  "client": {"os": "Linux", "python": "3.12.8", "tool": "tripl", "version": "0.3.3"},
  "exit_code": 3,
  "generated_at": "2026-11-25T09:30:00Z",
  "kind": "tripl-support-report",
  "server": {"version": "0.3.3"},
  "status": "fail",
  "summary": {"fail": 1, "pass": 5, "skip": 0, "warn": 0},
  "support_report_version": 1
}
```

`support_report_version` changes only when a key is removed or changes
meaning; new keys may be added within a version.

### 1. `connectivity` — instance reachability

Unauthenticated `GET /health` at the instance root (not under `/api/v1`). This
is the only probe that carries no `Authorization` header, deliberately: it
separates *"is the instance up and is its database reachable"* from *"is your
key good"*, two questions a 401 on an authenticated probe cannot tell apart.

If this check fails, **every other check is skipped** and the run ends. That is
what bounds a dead-host run to roughly one timeout instead of one per endpoint.

| Finding | What it means | What to do |
|---------|---------------|------------|
| `instance_unreachable` | DNS, TLS, connection refused or timeout. | Check the URL the header printed and where it came from — `base_url_source` names `--url`, `$TRIPL_BASE_URL` or the config file path. Then check the app container and whatever proxy fronts it: [Runbook → Health checks](./runbook.md#health-checks). |
| `instance_database_unreachable` | `/health` answered **503** `{"status":"error","component":"database"}`. The API is up; PostgreSQL is not. | This is a stack problem, not a tripl problem. See [Troubleshooting → PostgreSQL](../use/troubleshooting.md#postgresql-application-database). Almost every API request will fail until it is back. |
| `instance_not_tripl` | Something answered, but not the way a tripl instance does. | The URL points at a proxy, a load-balancer error page, or the wrong host. Compare with `curl -fsS "$TRIPL_BASE_URL/health"`. |

### 2. `auth` — API key

`GET /auth/me`. A 200 means the key is instance-wide and reports the backing
user's role; a **403 is a pass**, because a project-scoped key is refused on
every route without a `{slug}` path parameter *by design*. Only the role is
printed — never an email, never a key prefix — because doctor output gets pasted
into tickets.

| Finding | What it means | What to do |
|---------|---------------|------------|
| `api_key_invalid` | 401. The key is wrong, revoked, or expired. | The message names where the key came from. Mint a new `tk_r_` key at **Settings → API keys**; note that keys can carry an expiry. |
| `auth_unexpected_status` | Any other non-200. | Usually a proxy in front of the API rewriting the response. Inspect with `curl -i -H "Authorization: Bearer $TRIPL_API_KEY" "$TRIPL_BASE_URL/api/v1/auth/me"`. |

### 3. `projects` — project selection and provisioning

Resolves *which* projects the rest of the run judges. Without `--project`, the
instance listing is used and **demo projects are excluded** — their runtime
ticks and collection cooldown are noise in exactly the checks that matter. The
exclusion is always printed, never silent.

| Finding | What it means | What to do |
|---------|---------------|------------|
| `project_selector_required` (fail) | The key is project-scoped, so doctor cannot discover the slug. | Re-run with `--project <slug>`. See [below](#project-scoped-keys). |
| `project_list_forbidden` (fail) | `GET /projects` returned 403 for a key that is *not* project-scoped. | The backing user's role is insufficient. Use a key owned by a user with access, or name the project with `--project`. |
| `project_not_found` (fail) | A slug passed to `--project` does not exist. | Check the spelling — it is the URL slug, not the display name. |
| `project_not_authorized` (fail) | The key is fenced to a *different* project. | Use the right key, or the right slug. |
| `no_projects_selected` (warn) | The instance has no non-demo projects. | Nothing is broken. Add `--include-demo` to check the demo project, or `--project`. |
| `project_generation_failed` (fail) | Provisioning of a project did not finish. `generation_error` carries the reason. | The project's data is incomplete and every downstream check about it is unreliable. Re-create it, or see [Demo project](../use/demo-workspace.md) if it is a demo. |
| `project_generating` (warn) | Provisioning is still in progress. | Wait and re-run. Counts reported for it are partial. |

### 4. `data_sources` — warehouse connection probes

Judges only the data sources that a selected project's scan configs actually
*reference*; an unused source failing its probe is not this run's business.

:::warning A green connection probe is not evidence of health
`last_test_at` is written **only** on an explicit connection test or on a
create/update — nothing refreshes it in the background. A source that last
tested OK a month ago and has been rejecting the worker's credentials since
Tuesday still reports `success`. That is what `data_source_probe_stale` exists
to say.
:::

| Finding | What it means | What to do |
|---------|---------------|------------|
| `data_source_probe_failed` (fail) | The last connection test on a referenced source failed. | Start here — it explains the scan failures below it. `evidence.last_test_message` carries the warehouse's own error. If `message_redacted` is `true`, re-run with an **owner**-role key to see the text. Then see [Troubleshooting → A scan run fails](../use/troubleshooting.md#a-scan-run-fails--a-data-source-connection-test-fails). |
| `data_source_probe_stale` (warn) | The source last tested **OK**, but that test predates the moment its scan config started failing. | Do not trust the green. Press **Re-test connection** on that data source in the app and read the fresh result. `evidence.streak_started_at` is when the failures began. |

### 5. `scans` — scheduled metrics collection

The centre of gravity of the whole command, and the check the incident needed.
For every scan config that has a collection interval, doctor reads the newest
**200** jobs — the API's maximum — and counts the run of consecutive **failed
dispatcher jobs** at the head of the history.

That is deliberately *not* the 40-row window the dispatcher itself walks. The
scheduler only needs the backoff delay, which stops growing at six consecutive
failures, so 40 rows are ample for it. doctor answers a different question —
*how long has this been broken* — and at 40 rows a 15m config failing for four
days would report 40 failures since this morning instead of 384 since Monday.
When every job in the window is a failure the run started even earlier, so the
finding says "at least N, at least since T" and sets
`evidence.consecutive_failures_truncated`.

Dispatcher jobs are identified *positively*, by `result_summary.mode ==
"metrics_collection"`. Manual catalog scans, metrics replays (a demo build's
history among them) and event-group applies share the same job table and are
neither counted as failures nor treated as the success that ends a streak — so
pressing **Run now** in the app can neither trigger the backoff nor clear it.

| Finding | What it means | What to do |
|---------|---------------|------------|
| `scan_config_not_dispatchable` (fail) | The config has an interval but **no time column**, so the scheduler's query never selects it. It is not failing; it is invisible. The app shows the same config with a **Needs a time column** badge on its row in **Data**. | Open the scan's configuration in the app and set a time column. Nothing will ever collect until you do. |
| `scan_config_failing` (fail) | *N* consecutive scheduled runs failed. | See the walkthrough below. |
| `scan_backoff_active` (warn) | The scheduler has **deliberately** deferred the next attempt. | Nothing. This is expected behaviour — see [The retry backoff is not a hang](#the-retry-backoff-is-not-a-hang). |
| `scan_watermark_stale` (warn) | Collection is *succeeding*, but the last run only wrote data through `evidence.time_to`, more than three intervals behind now. Not raised for a demo project, whose watermark freezes while the demo is paused. | The query works and the source table is producing no rows in the scan window. Check the upstream pipeline that fills that table, and the scan's filters. This is the shape of "events frozen with no error". |
| `scan_history_window_full` (warn) | Every job in the fetched history window is a manual run, a replay or (on a server older than demo recipe 5) a demo tick, so whether scheduled collection runs at all could not be determined. | Not a fault by itself. Check the config's job history in the app, or trigger a scheduled collection and re-run. |
| `scan_never_collected` (fail) | The config is older than two intervals and **no** scheduled job has ever run for it. Not raised for a demo project, for the same reason as `scan_not_dispatched`. | The beat scheduler is probably not running: `docker compose logs --tail=50 celery-beat`. See [Runbook → Health checks](./runbook.md#health-checks). |
| `scan_not_dispatched` (fail) | Not failing, but nothing has been dispatched in over three intervals. Never raised for a **demo** project: the scheduler throttles demos and stops collecting a demo entirely while nobody opens it, so its silence is expected. | Same suspects as above — beat, the broker, or a worker that never picks the task up. See [Troubleshooting → RabbitMQ](../use/troubleshooting.md#rabbitmq-the-celery-broker). |
| `scan_interval_unknown` (warn) | The backend reports an interval this CLI does not know. | Upgrade the CLI. Staleness and backoff for that config could not be judged, and doctor says so rather than judging with a wrong denominator. Whether it is *failing* needs no interval, so that is still reported alongside. |

Suppression is intentional: a failing config is trivially also "not recently
dispatched", so `scan_not_dispatched` is not raised alongside
`scan_config_failing`. One root cause, one finding.

#### What to do about `scan_config_failing`

The evidence is designed to be worked top to bottom:

1. **`last_error_is_generic: true`** — the message is the backend's own
   catch-all, `"Scan failed due to an internal error."`, which is what any
   uncurated exception collapses to. **Do not quote it as the cause**; that is
   the wall the original incident hit for four days. The real traceback is in
   the worker log for the job named by `last_failed_job_id`:

   ```bash
   docker compose logs celery-worker | grep -F '<last_failed_job_id>'
   ```

   When `last_error_is_generic` is `false`, the text *is* the curated cause and
   can be read at face value.

2. **`data_source_id`** — cross-reference the `data_sources` check above. A
   `data_source_probe_failed` finding on the same id is your answer, and the
   scan failure is a symptom.

3. **`last_success_at` and `consecutive_failures`** — when it last worked, and
   how long it has been broken. If `last_success_at` is `null`, it never worked
   and the config itself is probably wrong.

4. Only after those: open the scan in the app and re-run it manually. A manual
   run neither counts toward the streak nor clears it, so it is a safe probe.

### 6. `drifts` — schema drift

One request per event type, bounded by `--max-event-types` (default 200). The
budget is spread evenly across the selected projects rather than spent in project
order, so no project is starved to zero reads by a larger one. What the budget
could not reach is **reported**, never silently omitted — and reported **per
project**, so "nothing found here" and "this project was barely looked at" never
print the same.

| Finding | What it means | What to do |
|---------|---------------|------------|
| `schema_field_deleted_by_accept` (warn) | A `missing_field` drift was **accepted**, and accepting one *deletes the field definition* from the event type. | Verify this was intended. The deletion is invisible in every other surface and is the mechanism by which a field silently vanished from a tracking plan. `resolved_at` and `resolved_by` (a user id) say when and by whom. Re-add the field if it was a mistake. |
| `schema_drift_open` (warn) | Untriaged drifts — status `open`, or `snoozed` past its snooze. | Triage them in the app. `evidence.examples` names up to three; `untriaged_count` is the real total. |
| `drift_scan_truncated` (warn) | This project has more event types than the budget reached. One finding **per affected project**; `evidence.examined` and `evidence.total` are that project's own counts, and a project examined in full raises no finding at all. | Raise `--max-event-types`, or narrow the run with `--project`. Until then, treat the named project's drift result as partial. |

### `endpoint_unexpected_status`

This code can appear in `projects`, `scans` and `drifts`, and it
always means the same thing: **a read did not return 200, so the state it
reports is unknown — not empty.** doctor never treats a non-200 as an empty
list. A 404 read as "no drifts" is exactly the class of mistake this command
exists to eliminate. `evidence.path` and `evidence.status_code` name the call.

The `data_sources` check is the one exception, and deliberately: a non-200
there becomes a **`skip`** with a `skip_reason`, because a read key that
cannot list data sources is a normal, unfixable fact about that key rather
than an instance fault. A skip never counts as a pass, so a run in which
every check skipped still exits non-zero.

### Project-scoped keys

A key bound to a single project is refused on every instance-level route by
design. doctor detects that *positively and first*, off `/auth/me`, so it can
tell you the right thing instead of inferring it from some later 403:

```bash
tripl doctor --project prod
```

```text
tripl doctor - https://tripl.example.com (from $TRIPL_BASE_URL)

PASS  connectivity  Reached https://tripl.example.com (from $TRIPL_BASE_URL); the API and its database are up.
PASS  auth          The API key authenticates and is scoped to a single project, so instance-wide endpoints are refused by design.
PASS  projects      1 project selected.
SKIP  data_sources  GET /data-sources is instance-level and returns 403 for a project-scoped key by design; re-run with an instance-scoped key to see data-source probe results
PASS  scans         1 scheduled scan configs are collecting on time.
PASS  drifts        1 event type(s) examined; no untriaged schema drift.

6 checks: 5 pass, 1 skip. Exit 0.
```

`--strict` deliberately does **not** promote skips: a project-scoped key would
otherwise fail every strict run forever, for a reason the operator cannot fix.

`tripl status`, `tripl watch`, `tripl scans list` and `tripl drifts list` also
need `--project` with such a key. None of them has a verdict contract, so they
simply fail with the API's own 403 message — extended with the hint *"If this
key is scoped to a single project, that 403 is expected"* and the flag to type.
Pass `--project`.

The commands that act on **one** object — `scans jobs`, `scans run`,
`scans cancel`, `drifts dismiss`, `drifts reopen` — require `--project` exactly once from
everybody, project-scoped key or not, so they never reach the instance listing
and never produce that 403.

### Request cost

A healthy one-project instance costs **8 requests**: `/health`, `/auth/me`,
`/projects`, `/data-sources`, then per project `/scans` and `/event-types`, then
one `/jobs` call per dispatchable scan config and one `/drifts` call per event
type. At most **6 requests are in flight at once** — a diagnostic that saturates
the instance it is diagnosing reports on the load it created.

## The retry backoff is not a hang

This deserves its own section because mistaking it for a stuck worker cost a
real investigation.

After **3** consecutive failed scheduled runs, the dispatcher stops retrying at
the config's normal cadence and starts backing off exponentially: the delay is
`interval × 2^(streak − 3)`, floored at one interval and capped by the smaller
of **8 intervals** and **24 hours**. From the outside this looks exactly like a
worker that has stopped — no new jobs appear for hours — which is why doctor
reports it as a distinct, `warn`-level finding that says so in words:

```text
      - warn: scan_backoff_active [prod] 'prod events'
        The scheduler has deliberately deferred the next attempt to not before 2026-07-31T22:08:09Z (about 4h after the last failure): 3 or more consecutive failures trigger a backoff, so the worker is not stuck.
```

How long the deferral is, by interval and streak length:

| Consecutive failures | 15m | 1h | 6h | 1d | 1w |
|---|---|---|---|---|---|
| 1–2 | *no wait* | *no wait* | *no wait* | *no wait* | *no wait* |
| 3 | 15m | 1h | 6h | 24h | 7d |
| 4 | 30m | 2h | 12h | 24h | 7d |
| 5 | 1h | 4h | 24h | 24h | 7d |
| 6 and beyond | 2h | 8h | 24h | 24h | 7d |

A `1d` or `1w` config therefore never backs off past its own cadence — the floor
and the ceiling meet.

:::note These numbers are an estimate, and the field says so
The CLI carries its own copy of the scheduler's constants, so the JSON key is
`deferred_by_seconds_estimate` and the printed sentence says "about". The rule
that produced the number ships alongside it as `evidence.backoff_after`, so a
reader can always see the arithmetic. Do not build an alert threshold on the
exact value.
:::

**What to do:** nothing about the backoff itself. Fix the cause named by
`scan_config_failing`; the first successful run clears the streak and the
config returns to its normal cadence immediately.

## `tripl status`

```
usage: tripl status [-h] [--url URL] [--api-key KEY] [--config PATH]
                    [--project SLUG] [--include-demo] [--json] [--days N]
                    [--timeout SECONDS]
```

A snapshot, not a verdict. **It always exits 0 when it completed**, however bad
the numbers are — a daily digest that returns non-zero is a cron job somebody
disables. Use `tripl doctor` when you want an exit contract.

```text
tripl status - https://tripl.example.com (from $TRIPL_BASE_URL)

prod (Prod)
  events     412 total, 388 active, 17 event types
  scans      4 configured, 0 failing
  signals    0 significant open
  monitors   0 firing
  coverage   91.4% over 7 days (388/425 matched)

mobile (Mobile)
  events     98 total, 95 active, 6 event types
  scans      2 configured, 1 failing
  signals    3 significant open
  monitors   1 firing
  coverage   91.4% over 7 days (388/425 matched)
```

`--days N` (default 7, max 180) sets the reconciliation coverage window. Demo
projects are excluded unless `--include-demo` is given, exactly as in doctor.

:::tip These numbers are the app's numbers
Every count comes from the project summary the **backend** computes, not from a
second calculation in the CLI. `signals` is the same significant-open-signal
count as the app's badge and `monitors` the same firing count — they agree by
construction, not by coincidence. This matters: the "significant" threshold is
already defined in two places in this repository, and a third copy in the CLI
would be a drift waiting to happen.
:::

Cost is one request for the project listing plus one coverage request per
project — **2 requests** for a single-project instance, 3 for the two shown
above. With `--project`, the listing is replaced by one read per named slug.

:::note `status` and `doctor` count failing scans differently
`status` prints the server-side rollup `failing_scan_config_count`; `doctor`
derives its own count by walking each config's job history. They normally agree.
If they ever disagree in the field, `doctor`'s number is the one with the
evidence attached — read the `scans` findings.
:::

## `tripl whoami`

```
usage: tripl whoami [-h] [--url URL] [--api-key KEY] [--config PATH] [--json]
                    [--timeout SECONDS]
```

Answers "whose key is this, and where does it act?" with one read of
`GET /api/v1/auth/me`. Nothing is written.

```text
tripl whoami - https://tripl.example.com (from $TRIPL_BASE_URL)

user:  Deploy bot <deploy@example.com>
key:   write, reaches the whole organization
org:   acme (role: admin)
```

- **user** is the account that minted the key. A key acts as that account, with
  its role, in one organization.
- **key** is the key's access (`read` or `write`) and its reach: the whole
  organization, or one project for a project-bound key.
- **org** is the organization the key is bound to, and the account's role
  there. A key reaches only that organization, whichever others its account
  belongs to.

A **project-bound key** cannot read `/auth/me` at all (every route without a
project slug refuses it with 403). `whoami` reports that as the answer rather
than as a failure, and exits 0:

```text
key:   read, bound to one project
user:  unknown (a project-bound key cannot read /auth/me)
```

Against an instance older than organizations the access is read off the key's
`tk_r_` / `tk_w_` prefix and `org` is `unknown`. A rejected key (401) exits 1.

`--json` prints one document with `reach` (`instance` or `project`), `access`,
`user` (`id`, `email`, `name`, or `null`), `org`, `role`, `is_platform_admin`
and `orgs` (the slugs of every organization the account belongs to). Cost: **1
request**.

## `tripl verdicts`

```
usage: tripl verdicts summary --project SLUG [--days N] [--json] [--timeout SECONDS]
       tripl verdicts export  --project SLUG [--from TS] [--to TS] [--verdict KIND]
                              [--format csv|json] [--max-rows N] [--json]
                              [--timeout SECONDS]
```

Two reads of the verdicts people gave on a project's signals (`expected`,
`tracking_bug`, `false_positive`, `real_issue`). Both take exactly one
`--project`, need only a `tk_r_` key, and write nothing. They count the verdict
rows stored on signals; a verdict that exists only on an incident (a status set in
the inbox, with no row on the signal) is not counted.

### `tripl verdicts summary`

Counts the verdicts on signals whose bucket falls in the last `--days` days
(1 to 365, default 30), the detector's precision, and the same per scope, worst
first. Precision is `real_issue / (real_issue + false_positive)`, and `n/a` when
neither was given.

```text
Last 30 days: 12 verdicts - 8 real, 3 false positive, 1 expected, 0 tracking bug; precision 73%

SCOPE                NAME            REAL  FP  EXPECTED  TRACKING  PRECISION
event:3f2a...        Landing Viewed  2     3   0         0         40%
```

`--json` prints one document with `project`, `since`, `until`, `days`, `total`,
`counts`, `precision` (a 0 to 1 ratio, or `null`), `scopes` and `scopes_total`.
`scopes` is cut to the 50 worst; `scopes_total` is the full count. Cost: **1
request**.

### `tripl verdicts export`

One row per verdict, oldest signal first, for calibrating the detector on
labelled data: scope type, ref and name, bucket, direction, actual and expected
value, z-score, verdict, reason and when it was decided. The detector's own row
for a bucket is replaced on every re-score and may be gone; its columns are then
empty (`null` in JSON).

- `--from` / `--to` keep signals whose bucket is in that RFC-3339 window.
- `--verdict` keeps one kind, and can be repeated.
- `--format csv` (the default) writes CSV on stdout; `--format json` or `--json`
  writes one document with `project`, `total`, `truncated` and `items`.
  Every human line goes to stderr.
- `--max-rows N` (default 10000) stops the walk after N rows. The export follows
  the route's pages, 200 rows each, to the end. A walk cut short by `--max-rows`
  says `INCOMPLETE` on stderr, still writes the rows it has, and **exits 1**, so a
  shorter file never passes for the whole set.

Cost: one request per 200 rows.

## `tripl watch`

```
usage: tripl watch [-h] [--url URL] [--api-key KEY] [--config PATH]
                   [--project SLUG] [--include-demo] [--scan NAME_OR_ID]
                   [--interval SECONDS] [--duration SECONDS]
                   [--stall-after SECONDS] [--json] [--timeout SECONDS]
```

`doctor` answers **"what is broken"** at one instant and then exits. `watch`
answers **"what is happening right now"**: it stays attached and prints one line
every time something moves — a replay advancing from chunk 4 to chunk 5, a job
finishing, a signal opening, an alert delivery failing to page anyone. It is the
command for the half hour *after* the page, when the question is no longer "is
something wrong" but *"is this scan hung, or just slow?"* — the exact question an
operator answered by hand over ssh for four days during the 2026-07-28..31
incident.

It reaches **no verdict**. Whatever it observes, a completed run exits 0 and it
never exits 3. A green `watch` run proves strictly *less* than a green `doctor`
run — watch only ever saw what fell inside its polls — so building a CI gate on
it would be a slower, flakier `doctor --strict`. Use `doctor` when you want an
exit contract.

:::note It polls. There is no daemon and no subscription.
tripl does have a Server-Sent Events stream, and `watch` deliberately does not
use it. The replay chunk counter — this command's headline — is written straight
into the scan job's `result_summary` by the worker's progress heartbeat, with no
realtime event published alongside it, so it is **invisible on that bus**. The
bus also degrades to silence when Redis is absent while the socket still looks
healthy. Polling the REST API is more transport for strictly more information.
:::

| Flag | Meaning |
|------|---------|
| `--project SLUG` | Follow only this project. Repeatable. Required for a project-scoped key. |
| `--include-demo` | Also follow demo projects, which are excluded by default. |
| `--scan NAME_OR_ID` | Follow only these scan configs, matched **exactly** on name and then on id. Repeatable. Narrows the **job** lines only. |
| `--interval SECONDS` | Seconds between polls, default `10`, range 2–3600. |
| `--duration SECONDS` | Stop after this many seconds and exit 0, range 1–86400. Default: run until `Ctrl-C`. |
| `--stall-after SECONDS` | Report a running job whose progress has not moved for this long, default `120`, range 10–86400. |
| `--json` | JSON Lines on stdout, one object per event; every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

`--scan` never filters signals or deliveries. A `metric`-scope signal carries no
scan config at all, so filtering the whole feed by scan config would make exactly
the anomalies an incident is built from disappear.

A session: a replay is already running when you attach, it advances, a signal
opens, an alert delivery fails, the replay finishes, and you press `Ctrl-C`.

```text
tripl watch - https://tripl.example.com (from $TRIPL_BASE_URL)

Following 1 project, 1 scan config. Polling every 10s; signals,
deliveries and the scan listing at most every 30s. 1 request per tick,
4 per slow tick. Ctrl-C to stop.

prod (Prod)
  running    'nightly replay' job job-91c2 (metrics_replay) chunk 3 of 18 (16.7%) collecting, started 2m ago
  pending    none
  signals    0 open across all scopes (baseline); the project summary counts 0 as significant
  deliveries 0 failed in the newest 20 (baseline)

2026-07-31T19:10:41Z  watch.started    1 project, 1 scan config, poll 10s.
2026-07-31T19:10:51Z  job.progress     [prod] 'nightly replay' job job-91c2 chunk 4 of 18 (22.2%) collecting 2026-07-05T00:00:00Z..2026-07-06T00:00:00Z, 2m elapsed.
2026-07-31T19:11:01Z  job.progress     [prod] 'nightly replay' job job-91c2 chunk 5 of 18 (27.8%) collecting 2026-07-06T00:00:00Z..2026-07-07T00:00:00Z, 2m elapsed.
2026-07-31T19:11:11Z  job.progress     [prod] 'nightly replay' job job-91c2 chunk 6 of 18 (33.3%) collecting 2026-07-07T00:00:00Z..2026-07-08T00:00:00Z, 2m elapsed.
2026-07-31T19:11:11Z  signal.opened    [prod] 'nightly replay' project_total drop at 2026-07-31T19:00:00Z: actual 412 vs expected 1180 (z=-6.1).
2026-07-31T19:11:11Z  delivery.failed  [prod] 'Checkout drop' -> slack 'oncall' failed: 'channel_not_found'. Nobody was paged; delivery del-4f21.
2026-07-31T19:11:21Z  job.finished     [prod] 'nightly replay' job job-91c2 completed after 3m (18 of 18 chunks).
2026-07-31T19:11:21Z  watch.stopped    stopped (interrupted) after 40s, 5 ticks, 12 requests.
```

The layout is fixed: RFC 3339 timestamp, event token, `[project]`, message, with
the message always starting at column 39. Like `doctor`, output is **ASCII only
and byte-identical whether stdout is a terminal or a pipe** — no colour, no
spinner, no redraw, no cursor control. That is not decoration for a follow mode;
it is the point. `tripl watch | tee incident.log` has to produce the artifact you
actually saw, and a live-updating dashboard would produce neither. The preamble
holds one more invariant worth knowing: **no preamble line starts with a
timestamp and every stream line does**, so

```bash
tripl watch | grep -E '^[0-9]{4}-'
```

is the event stream on its own.

### The first screen

A follow mode that only reported transitions it personally observed would tell
an operator who started it thirty seconds late that nothing is happening. So the
first successful read of every stream **seeds** the state — and then the preamble
prints what that seed found, before a single event line:

- the **cadence and the request budget**, so the load this command adds to an
  already-unwell instance is stated rather than guessed at;
- every **running** and **pending** job, with its mode and, for a replay, its
  current chunk, percentage, phase and age. This is the "is it hung?" answer at
  attach time;
- the **open signal count across all scopes**, marked `(baseline)`, printed
  beside the project summary's own significance-filtered count. Two different
  populations, both labelled — never one silently standing in for the other;
- the count of **failed deliveries in the newest 20**, also `(baseline)`.

Signals are **counted, not listed**. A 200-signal incident would bury the stream
before it began; `tripl status` is the command for the list.

Everything in the preamble is therefore *already known* and is never re-emitted
as an event. Subsequent silence means "no new ones", not "nothing wrong".

### What counts as new

Each tick builds a fresh snapshot and diffs it against the previous one. There is
no growing "everything I have printed" set, so memory is flat over an eight-hour
run.

| Stream | Identity | Reported when |
|--------|----------|---------------|
| Jobs | The job id, within the newest **10** jobs of each followed scan config | `status`, `replay_progress_phase`, `replay_chunks_completed` or `replay_current_chunk_index` changed |
| Signals | `(scan_config_id, scope_type, scope_ref)` — the backend's own key | The identity is new, or its `bucket`, `direction` or `state` changed |
| Deliveries | The delivery id, within the newest 20 **failed** deliveries | The row is `failed` and was not already reported as failed |

Three consequences are worth stating outright:

- **`updated_at` is deliberately not part of a job's identity of change.** The
  worker's progress heartbeat bumps it even on the ticks where no counter moves.
  Including it would print a line every heartbeat and, far worse, would make
  `job.stalled` unreachable — a heartbeating-but-wedged job would look alive,
  which is precisely backwards. `updated_at` still ships in the JSON `data`.
- **A signal's bucket is not part of its identity.** If it were, a signal
  advancing to a later bucket would produce a `signal.cleared` followed by a
  `signal.opened` — a fabricated resolution in the middle of a live incident.
- **A job disappearing is not an event.** The job list is a window ordered newest
  first, so a row leaving it is an artifact of the window, not a thing that
  happened. A *signal* disappearing **is** reported, because the signals endpoint
  returns the complete active set with no window.

A scan config created mid-run is discovered on the slow clock and then seeds
silently, exactly like the ones present at startup. A **project** created mid-run
is not picked up — restart `watch` for that.

### Event tokens

`event` is a stability contract; the message beside it is prose and may be
reworded in any release.

| Token | Stream | Emitted when |
|-------|--------|--------------|
| `watch.started` | `meta` | Once, right after the first screen. Carries the resolved options and the baseline counts. |
| `watch.stopped` | `meta` | Once, last. `data.reason` is `interrupted`, `duration_elapsed` or `authentication_failed`. |
| `job.queued` | `event` | A job is `pending` — newly seen, or moved back into it. |
| `job.started` | `event` | A job is `running`. Also fires for a job first seen already running. |
| `job.progress` | `event` | A **running `metrics_replay`** job's chunk counter or phase moved. The line the incident needed. |
| `job.stalled` | `event` | A **`metrics_replay`** job's published progress has not moved for `--stall-after` seconds. |
| `job.unchanged` | `event` | A job with **no progress channel** has not changed status for `--stall-after` seconds — a `pending` job no worker has picked up, or a long-running `metrics_collection`. |
| `job.finished` | `event` | `completed`. For a replay, the message carries the final chunk count. |
| `job.failed` | `event` | `failed`. Carries `error_message`, or says there was none. |
| `job.cancelled` | `event` | `cancelled`. |
| `signal.opened` | `event` | A signal identity that was not in the previous active set. |
| `signal.updated` | `event` | An already-open signal whose bucket, direction or state moved. |
| `signal.cleared` | `event` | A signal left the active set. |
| `delivery.failed` | `event` | An alert delivery is in status `failed`. Nobody was paged. |
| `poll.degraded` | `diagnostic` | A read did not return 200, or a full window may have hidden rows. |
| `poll.recovered` | `diagnostic` | A stream that had been failing answered again. |

A scheduled collection job — `result_summary.mode == "metrics_collection"` — has
no chunk counters, so it produces `job.queued` / `job.started` / `job.finished` /
`job.failed` and never `job.progress`. That is not a gap in `watch`: the backend
publishes no progress for those jobs, and `watch` does not invent progress it was
not given. `job.progress` is a **`metrics_replay` line**.

:::tip `signal.cleared` says "cleared", not "resolved"
A signal leaving the active set may only mean its freshness window closed. The
line claims exactly what was observed and nothing more, and it prints how many
signals are still open in that project so a disappearance never reads as an
all-clear.
:::

#### `job.stalled` is a statement about observation

It says *watch has seen no progress since T* — never *this job is broken*. A
replay chunk over a large window legitimately takes minutes.

Which is also why there are **two** tokens rather than one. Only a
`metrics_replay` job publishes a progress counter; a scheduled
`metrics_collection` job and a job still sitting in `pending` publish nothing
that *could* move short of their status. Reporting those as `job.stalled` would
claim an observation watch was never in a position to make — and, because such a
job's state cannot change while it runs, it would fire on *every* long
collection, which is a false alarm with a schedule. So they get
`job.unchanged`, whose message says what was actually seen: *still in status
`pending` after 4m of watching (no worker has picked it up)*. That sentence is
the one you want when the queue is not draining, which is the most common way a
scan appears to hang.

Both tokens carry the same `unchanged_since` and `unchanged_seconds` evidence
and share the re-report schedule described next.

The threshold is counted in **seconds, not polls**, so `--interval 60` does not
silently turn a 120-second threshold into a two-hour one. A condition that
persists re-reports on a **power-of-two schedule** — at 1x, 2x, 4x, 8x the
threshold — which is roughly a dozen lines over four hours instead of one every
tick, while still telling you it is still going. Any observed progress restarts
the clock, so there is no "unstalled" line to keep track of.

The schedule is easiest to see at a threshold far below the default, which is
what produced the three lines below — 30s, then 60s, then 2m, at 1x, 2x and 4x:

```bash
tripl watch --stall-after 30
```

```text
2026-07-31T19:11:11Z  job.stalled      [prod] 'nightly replay' job job-91c2 unchanged for 30s at chunk 5 of 18 (27.8%) collecting; watch has seen no progress since 2026-07-31T19:10:41Z.
2026-07-31T19:11:41Z  job.stalled      [prod] 'nightly replay' job job-91c2 unchanged for 60s at chunk 5 of 18 (27.8%) collecting; watch has seen no progress since 2026-07-31T19:10:41Z.
2026-07-31T19:12:41Z  job.stalled      [prod] 'nightly replay' job job-91c2 unchanged for 2m at chunk 5 of 18 (27.8%) collecting; watch has seen no progress since 2026-07-31T19:10:41Z.
```

### When a poll fails

**The run continues.** A follow tool that exits when the thing it follows goes
down is exactly backwards — an operator watching an instance through a rolling
restart wants `watch` still there when it comes back, and exiting would truncate
a `| tee incident.log` capture at the worst possible moment.

A failed read **does not update its stream's snapshot**. Diffing against an empty
list would print `signal.cleared` for every open signal and then reprint them all
as `signal.opened` on recovery — lying twice, during the incident. Holding the
last good snapshot turns an outage into a reporting **delay**: the next good poll
fires every transition that happened while `watch` was blind, late but complete.

```text
2026-07-31T19:11:11Z  poll.degraded    [prod] signals read failed: HTTP 500 on /projects/{slug}/anomalies/signals. Signal lines are suspended until it recovers - no signal lines does NOT mean no signals.
2026-07-31T19:11:21Z  poll.degraded    [prod] signals read failed: HTTP 500 on /projects/{slug}/anomalies/signals. Signal lines are suspended until it recovers - no signal lines does NOT mean no signals.
2026-07-31T19:11:41Z  poll.recovered   [prod] signals read recovered after 30s (3 failed polls); 1 events reported from the gap.
```

Note the arithmetic: three polls failed, two lines were printed. `poll.degraded`
follows the same power-of-two schedule as `job.stalled` — the 1st, 2nd, 4th, 8th
consecutive failure of a stream gets a line and the rest are quiet.
`poll.recovered` is never throttled, and it carries the number that matters:
**how many events came out of the gap**, which is how you learn that a quiet
stretch was `watch` being blind rather than the instance being calm.

Two more shapes of degradation:

- **A 403 is only ever a line.** It is legitimately per-project and per-role, and
  the other projects are still reporting usefully. If every project 403s you get
  a wall of lines naming the 403, and you can stop the run.
- **A full window in which every row is new** also raises `poll.degraded`, with
  `window_full: true`. It means older rows may have been pushed out between
  polls; lower `--interval` or narrow the run. Merely hitting the limit is *not*
  reported — a healthy config with ten jobs of history does that every poll and
  it means nothing.

**A 401 is the one failure that ends the run.** The key is gone and waiting
cannot fix it, and continuing would hammer an auth path that is logged and rate
limited. `watch` prints the `poll.degraded` line, then `watch.stopped` with
`reason: "authentication_failed"`, then the usual `tripl: ...` error, and exits
1.

The run can also be **refused before it prints anything**: `watch` needs the scan
listing to know what to follow, so if `GET /projects/{slug}/scans` fails during
startup the command fails there rather than half way through a feed.

:::warning A degraded slow stream is retried at the fast interval
Signals, deliveries and the scan listing are normally polled at most every 30
seconds. That clock only advances on a **successful** read, so while one of them
is failing it is retried on every tick — three times the usual rate against an
instance that is, by assumption, already unwell. Raise `--interval` if you are
watching an instance through a sustained outage.
:::

### Request cost

Per tick: **one request per followed scan config**, asking for the newest
**10** jobs. That window is deliberately far smaller than `doctor`'s 200 —
`doctor` asks *how long has this been broken* and needs history, `watch` asks
*what appeared since the last poll* and needs recency, and 20x the payload on a
loop that repeats every ten seconds is a load problem this repository has already
paid for once.

On a **slow tick** — at most once every 30 seconds per project — three more
requests are added per project: the scan listing, the open signals
(`expanded=true`, so event-scope anomalies are not dropped), and the newest 20
**failed** alert deliveries. The 30 seconds is not invented: the backend caches
the unfiltered active-signals query for exactly that long, so polling faster is
provably wasted work.

At most **6 requests are in flight at once**, and only one tick is ever in
flight: the interval is measured *after* the previous tick finished, never on a
fixed wall clock and never with catch-up. An instance that answers slowly is
therefore automatically polled less, and a 40-second stall can never be followed
by a burst of queued ticks.

`watch` **refuses to start** above **24** selected scan configs rather than
truncating, and says so with the flags to narrow it. A one-shot command can
report what its budget could not reach; a command that repeats would have to
reprint that warning every tick, or print it once at the top where it scrolls
away and leaves you reading a feed silently missing the config the incident is
in.

:::note A config deleted mid-run keeps being polled
It produces `poll.degraded` lines with a 404, on the power-of-two schedule, until
you restart. This is deliberate: silently dropping a target is the exact failure
mode `watch` exists to avoid.
:::

## Write safety

`doctor`, `status` and `watch` only ever read. **Six verbs do not**, and this
is the one table to read before you run any of them:

| Command | What it changes on the instance | Key | Backing role | Asks first |
|---------|---------------------------------|-----|--------------|------------|
| `tripl scans run` | Queues a scan job, which executes the config's stored SQL against your warehouse. | `tk_w_` | editor or owner | **No** |
| `tripl scans cancel` | Stops a `pending` or `running` job. A running job is not killed: it stops at its next checkpoint — a metrics run at the next chunk boundary, keeping the metrics it already wrote; a catalog run or an event-group apply immediately before its write commits, so stopped there it writes nothing at all. Stopped after that commit, the work it had already made durable stays. Either way a stopped job stays `cancelled`. | `tk_w_` | editor or owner | **Yes** |
| `tripl drifts dismiss` | Moves one schema drift to `false_positive` or `snoozed`, which takes it out of `doctor`'s untriaged count. | `tk_w_` | editor or owner | **Yes** |
| `tripl drifts reopen` | Moves one schema drift back to `open`, and **discards** its resolution note and resolver. | `tk_w_` | editor or owner | **Yes** |
| `tripl annotate` | Adds one chart annotation with source `api`. The same label posted again with source `api` within 24 hours is **de-duplicated**: nothing new is created. | `tk_w_` | editor or owner | **No** |
| `tripl docs push` | Imports a folder of `.md` files into one scope of the docs catalog: creates and updates notes, and with `--mirror` **deletes** every note of the scope the folder does not carry. On a terminal it posts a `dry_run=true` preview first, which changes nothing. | `tk_w_` | editor or owner; `organization` needs a key not bound to one project, and `--mirror` on `organization` is refused to every key | **Yes** |

Everything else on this page — `doctor`, `status`, `watch`, `scans list`,
`scans jobs`, `drifts list`, `docs ls`, `docs cat`, `docs pull`, `verdicts summary`, `verdicts export` — is `GET`-only
and needs nothing but `tk_r_`.

### The CLI does not judge your key

There is **no local `tk_r_` / `tk_w_` check**. The prefix is derived server-side
from the scope's first letter and says nothing at all about the backing user's
role, so a client-side gate would be a fourth copy of a backend rule *and* still
wrong for a `tk_w_` key held by a viewer. The request goes out and the API's own
403 is printed, naming all three possibilities at once:

```text
tripl: Forbidden (403): the API key lacks the required scope (tk_r_ keys cannot write), is scoped to a different project, or the backing user role is insufficient. API detail: API key has read-only scope
```

Read `API detail:` — it is the server's own sentence and it says which of the
three actually applied.

### `--dry-run` is on all six

It resolves everything a real invocation would resolve — including turning a
`<scan>` name into a config id, which is where a typo becomes exit 2 — prints
the exact request, and **sends nothing**:

```bash
tripl scans run 'prod events' --project prod --dry-run
```

```text
tripl scans run - https://tripl.example.com (from $TRIPL_BASE_URL)

dry run: would send POST /projects/prod/scans/scan-1/run with body None
Nothing was sent.
```

The printed request is **method, path, params and body, and nothing else** — no
headers, no `Authorization`, no API key. A credential that can be printed
eventually is, so it is excluded at the one place the request is projected for
printing. `--dry-run` also short-circuits the confirmation prompt, because there
is nothing to confirm.

:::warning The dry-run body is Python's spelling, not JSON
`with body {'action': 'false_positive'}` and `with body None` are the *repr* of
the body, so quotes are single and null is `None`. Do not paste that into
`curl`. The `--json` document carries the same body as real JSON — use
`tripl drifts dismiss ... --dry-run --json | jq .request` if you want something
a machine can consume.
:::

### The confirmation rule

`scans cancel`, `drifts dismiss`, `drifts reopen` and `docs push` prompt. `scans run` and
`annotate` do not, and neither has a `--yes` at all — passing one is exit 2,
because a flag that does nothing here is a flag a script author will assume does
something on the next command too. The reasoning is that `run` executes SQL an
owner already authored, on a schedule that already runs it, and `annotate` adds
a marker that is cheap to delete from a pipeline that has nobody to ask;
`cancel` throws away work in flight, `dismiss` hides a finding from `doctor`,
`reopen` destroys the note that says why the finding was hidden, and `docs push`
overwrites notes, or deletes them under `--mirror`.

```bash
tripl scans cancel 'prod events' job-91c2 --project prod
```

```text
Cancel job job-91c2 of prod 'prod events'? It stops at the next chunk boundary; metrics already written are kept. [y/N] y
tripl scans cancel - https://tripl.example.com (from $TRIPL_BASE_URL)

prod 'prod events' (scan-1): job job-91c2 is now cancelled.
```

The question goes to **stderr**, not stdout — `input()` would have put prose
inside the one document `--json` promises. Anything but `y` or `yes` — including
an empty line and end-of-file — aborts with `tripl: aborted. Nothing was sent.`
and **exit 1**, never 0: a script must never be able to read "the operator said
no" as "the mutation happened".

:::warning In a pipeline, `--yes` is mandatory, not optional
When stdin is not a terminal and `--yes` was not given, `scans cancel`,
`drifts dismiss`, `drifts reopen` and `docs push` **refuse**: they print the question, name
`--yes`, exit **2** and send nothing.

```text
tripl: Mark drift drift-1 of prod as false_positive? It stops appearing in `tripl doctor`'s untriaged count. Refusing to prompt because stdin is not a terminal. Re-run with --yes to confirm non-interactively. Nothing was sent.
```

Both halves of that rule are deliberate. Prompting would hang the cron job that
invoked it, forever; proceeding silently would make a piped invocation more
dangerous than a typed one, and would make `--yes` meaningless.
:::

### A `201` is not proof the scan started

`scans run` reads the job it gets back. The backend catches a broker failure
inside the trigger and still answers `201`, with the job already in status
`failed` and an `error_message` on it — so a script that checked only the status
code would report a scan that never started as started. The CLI prints the
message and exits **1**:

```text
tripl: the job was created but is already failed: broker unavailable
```

### What is deliberately not here

Two operations exist in the REST API and will not be added to this CLI.

- **A bounded metrics replay.** `POST /projects/{slug}/scans/{scan_id}/metrics/replay`
  is guarded by `get_owner_user`, which rejects **any** request carrying an API
  key scope — read or write, editor or owner. It is owner-*session*-only, so a
  Bearer-token client cannot reach it at all and a `tripl scans replay` would
  `403` every time. `scans cancel` ships in its place. Whether an owner-role
  `tk_w_` key should be let through is an open backend question.
- **Accepting a schema drift.** On a `missing_field` drift, accepting *deletes
  the field definition* from the event type — the exact damage doctor's
  `schema_field_deleted_by_accept` finding exists to report. The tool that
  reports that damage must not be the easiest way to cause it, so accepting
  stays in the tripl app. `dismiss` sends `false_positive` or `snooze`,
  [`reopen`](#tripl-drifts-reopen) sends `reopen`, and no flag on either reaches
  `accept`.

  The API refuses one slice of that damage on its own: accepting a
  `missing_field` drift for a column a scan config's **event name format** builds
  event names from answers `409`, because the delete would fail every subsequent
  collection. It carries a `force` override for the case where that guard
  over-fires, and `force` has no flag here either — it is reachable only from a
  request body you write yourself, which is the point. See
  [Schema drift](../use/feature-reference.md#schema-drift).

## `tripl scans`

`doctor` tells you a scan config is failing and `watch` follows one while it
runs. `tripl scans` is what you type **in between**: which configs exist and
would the scheduler ever pick them up, what has this one been doing, start it
now, stop the one that is stuck.

```
usage: tripl scans [-h] [--url URL] [--api-key KEY] [--config PATH] <verb> ...
```

Four verbs: `list`, `jobs`, `run`, `cancel`. A bare `tripl scans` with no verb
prints this group's help **on stderr** and exits **2** — the same rule a bare
`tripl` follows, for the same reason: a script that invoked a group with no verb
has a bug, and exiting 0 would let it look successful.

:::note Why `scans list` and not `list-scans`
A command acting on the instance as a whole is one word (`doctor`, `status`,
`watch`); a command acting on a class of objects is `<plural-noun> <verb>`. The
flat spelling was rejected because it adds a top-level entry per verb and has no
answer for the sixth.
:::

### `tripl scans list`

```
usage: tripl scans list [-h] [--url URL] [--api-key KEY] [--config PATH]
                        [--project SLUG] [--include-demo] [--json]
                        [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | List only this project. Repeatable. Required for a project-scoped key. |
| `--include-demo` | Also list demo projects, which are excluded by default. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

```text
tripl scans list - https://tripl.example.com (from $TRIPL_BASE_URL)

prod (Prod)
  scan-1  prod events       1h   event_time  scheduled
  scan-2  checkout funnel   15m  event_time  scheduled
  scan-3  ad-hoc backfill   -    event_time  not scheduled (no interval)
  scan-4  legacy pageviews  1d   -           not scheduled (no time column)

4 scan configs in 1 project.
```

The columns are id, name, collection interval, time column, and **why the
dispatcher would or would not select this config**. That last one is the reason
the command is worth having: the scheduler's query needs an interval *and* a
time column, both set, so `not scheduled (no time column)` names a config that
is not failing — it is invisible, and nothing will ever collect for it. That is
the same condition doctor reports as `scan_config_not_dispatchable`, evaluated
by the predicate doctor itself uses to decide whose job history is even worth
reading — and the same one the web UI badges as **Needs a time column**.

`base_query` and roughly twenty tuning knobs are **omitted**. Free-text SQL runs
to kilobytes and answers no operational question; read the full configuration in
the app.

:::warning A project whose listing failed still counts in the footer
A failed read is a printed `unavailable` line, an `errors[]` entry in the JSON,
and **exit 1** — never a shorter table at exit 0.

```text
mobile (Mobile)
  /projects/mobile/scans: unavailable (Forbidden (403): the API key lacks the required scope (tk_r_ keys cannot write), is scoped to a different project, or the backing user role is insufficient. API detail: Not authorized for project)

4 scan configs in 2 projects.
1 read failed; the list above is incomplete.
```

Note what the footer says: *4 configs in 2 projects*, because the project that
403'd is still one of the two selected. The count is of what arrived, the
denominator is of what was asked for, and the line underneath is the one that
tells you they are not the same number — and it **counts** the failures, so one
403 out of six projects reads differently from six. It is the same sentence
`drifts list` prints for the same condition, deliberately: one grep over an
incident log finds both.
:::

**Cost:** one request for the project listing (or one per named `--project`
slug), plus one per project.

### `tripl scans jobs`

```
usage: tripl scans jobs [-h] [--url URL] [--api-key KEY] [--config PATH]
                        [--project SLUG] [--limit N] [--json]
                        [--timeout SECONDS]
                        <scan>
```

| Flag | Meaning |
|------|---------|
| `<scan>` | Scan config **name or id**, matched exactly — name first, then id. |
| `--project SLUG` | **Required**, exactly once. |
| `--limit N` | How many jobs to ask for, `1`–`200`, default `50`. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

This is the command that hands you a job id for `tripl scans cancel`.

```bash
tripl scans jobs 'prod events' --project prod --limit 3
```

```text
tripl scans jobs - https://tripl.example.com (from $TRIPL_BASE_URL)

prod 'prod events' (scan-1), newest 3 jobs requested:
  job-91c2  running    created 2026-07-31T19:08:41Z  finished -
  job-70ab  failed     created 2026-07-31T18:08:41Z  finished 2026-07-31T18:09:02Z  Scan failed due to an internal error.
  job-4d19  completed  created 2026-07-31T17:08:41Z  finished 2026-07-31T17:08:58Z

3 jobs.
```

The header says *requested*, not *returned*: the footer counts what came back,
and the two differ whenever the config has less history than you asked for.

The default of **50** is the API's own default, deliberately not doctor's 200.
`scans jobs` answers *what has this config been doing lately*, which a screenful
covers; doctor asks *how long has this been broken* and needs the maximum. It is
one flag away — `--limit 200`.

**Cost:** two requests — the project's scan listing, to resolve `<scan>`, then
the job history.

:::note `<scan>` is matched exactly, and refuses to guess
Exact on the name first, then on the id. Never a substring, never
case-insensitive: a `scans run` that triggered the wrong SQL because two names
share a prefix is worse than one that refuses to start. A selector matching
nothing exits 2 and lists the candidates; a name shared by two configs exits 2
and names both ids so you can pass one. It is literally `watch`'s `--scan`
matcher, so `tripl scans run 'prod events'` and
`tripl watch --scan 'prod events'` cannot mean different configs.
:::

### `tripl scans run`

```
usage: tripl scans run [-h] [--url URL] [--api-key KEY] [--config PATH]
                       [--project SLUG] [--dry-run] [--json]
                       [--timeout SECONDS]
                       <scan>
```

| Flag | Meaning |
|------|---------|
| `<scan>` | Scan config name or id, matched exactly. |
| `--project SLUG` | **Required**, exactly once. |
| `--dry-run` | Resolve everything, print the request, send nothing. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**Write. Needs a `tk_w_` key backed by an editor or owner. Does not prompt, and
has no `--yes`.**

```bash
tripl scans run 'prod events' --project prod
```

```text
tripl scans run - https://tripl.example.com (from $TRIPL_BASE_URL)

prod 'prod events' (scan-1): started job job-91c2 (pending).
Follow it with: tripl watch --project prod --scan 'prod events'
```

The second line is the point of the pairing: `run` starts the job and returns
immediately, and `watch` is the command that tells you whether it is progressing
or wedged.

This is the same route the app's **Run now** button posts to, so the rule
described under [`scans`](#5-scans--scheduled-metrics-collection) applies
unchanged: doctor identifies dispatcher jobs positively, so a manual run neither
counts toward the consecutive-failure streak nor clears it. It is a safe probe
while you are debugging a failing config.

**Cost:** two requests, or one with `--dry-run`.

### `tripl scans cancel`

```
usage: tripl scans cancel [-h] [--url URL] [--api-key KEY] [--config PATH]
                          [--project SLUG] [--dry-run] [--yes] [--json]
                          [--timeout SECONDS]
                          <scan> <job-id>
```

| Flag | Meaning |
|------|---------|
| `<scan>` `<job-id>` | The config (name or id) and the job to cancel. |
| `--project SLUG` | **Required**, exactly once. |
| `--dry-run` | Resolve everything, print the request, send nothing. Never prompts. |
| `--yes` | Skip the confirmation. **Required when stdin is not a terminal.** |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**Write. Needs a `tk_w_` key backed by an editor or owner. Prompts.** See
[the confirmation rule](#the-confirmation-rule).

```text
tripl scans cancel - https://tripl.example.com (from $TRIPL_BASE_URL)

prod 'prod events' (scan-1): job job-91c2 is now cancelled.
```

A job that is neither `pending` nor `running` answers **409**, which surfaces as
exit 1 with the API's own sentence:

```text
tripl: tripl API rejected the request (409): Scan job is not active (status: completed)
```

**Cost:** two requests, or one with `--dry-run`.

## `tripl drifts`

Schema drift is the gap between the tracking plan and what the warehouse
actually carries. doctor reports it as a count and up to three examples;
`tripl drifts list` is the full list, and `tripl drifts dismiss` is how you take
one row out of the untriaged pile without opening the app.

```
usage: tripl drifts [-h] [--url URL] [--api-key KEY] [--config PATH] <verb> ...
```

Three verbs: `list`, `dismiss` and `reopen`. A bare `tripl drifts` prints this
group's help on stderr and exits 2.

### `tripl drifts list`

```
usage: tripl drifts list [-h] [--url URL] [--api-key KEY] [--config PATH]
                         [--project SLUG] [--include-demo] [--status STATUS]
                         [--max-event-types N] [--json] [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | List only this project. Repeatable. Required for a project-scoped key. |
| `--include-demo` | Also list demo projects, which are excluded by default. |
| `--status STATUS` | `open`, `accepted`, `snoozed`, `false_positive`, `untriaged` or `all`. Default `untriaged`. |
| `--max-event-types N` | Read budget for the fan-out, default `200`, range 1–10000. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

```text
tripl drifts list - https://tripl.example.com (from $TRIPL_BASE_URL)

prod (Prod)
  drift-1  app.screen_view.cart_value  type_changed  open  detected 2026-07-28T04:10:00Z
  drift-3  app.purchase.coupon_code    new_field     open  detected 2026-07-30T22:41:00Z

mobile (Mobile)
  (no drifts)

2 drifts in 2 projects, 2 untriaged.
```

The columns are the drift id, `<event type>.<field>`, the drift type, the
status, and the timestamp that matters for *that* status — when a snooze
**lapses** for a `snoozed` row, when it was **detected** for everything else.
The date an operator acts on is the one that gets printed.

:::warning There is no project-level drift endpoint
The API answers drifts **per event type**, so "this project's drifts" is a
fan-out — one request each — which is why there is a budget at all, and why
"could not read one event type" is a case that has to exist. It is reported as a
line, an `errors[]` entry and **exit 1**, never as a shorter list at exit 0:

```text
prod (Prod)
  /projects/prod/event-types: unavailable (Forbidden (403): the API key lacks the required scope)

0 drifts in 1 project, 0 untriaged.
1 read failed; the list above is incomplete.
```

`0 drifts` and `1 read failed` on the same screen is the whole design. Never
read the first line without the second.
:::

`--max-event-types` is spent **round-robin across the selected projects**, not
in project order, so one large project cannot consume the whole budget and leave
another at zero reads with nothing said about it. What the budget did not reach
is reported per project:

```text
  183 of 240 event types examined; raise --max-event-types to look at the rest.
```

This is the same planner doctor's `drifts` check uses, from the same function —
two implementations of a budgeted fan-out is how *"we did not look there"* starts
printing as *"nothing there"*.

:::note `--status` is filtered by this CLI, not by the API
The drifts endpoint has no status parameter, so every status is fetched and the
filter is applied locally. Two consequences. The request cost does not change
with `--status`. And `untriaged` is a **rule, not a status**: `open`, or
`snoozed` with a `snoozed_until` that has already passed. A snooze that has
lapsed is untriaged again, which is exactly what makes a snooze safe.

The footer's `N untriaged` counts the rows **on screen**. Under the default it
therefore always equals the drift count; under `--status false_positive` it is
always 0. It tells you something only under `--status all`.
:::

**Cost:** one request for the project listing (or one per named `--project`
slug), one per project for its event types, then one per event type actually
examined.

### `tripl drifts dismiss`

```
usage: tripl drifts dismiss [-h] [--url URL] [--api-key KEY] [--config PATH]
                            [--project SLUG] [--snooze-until TS] [--note TEXT]
                            [--dry-run] [--yes] [--json] [--timeout SECONDS]
                            <drift-id>
```

| Flag | Meaning |
|------|---------|
| `<drift-id>` | The drift to dismiss. Take it from the first column of `drifts list`. |
| `--project SLUG` | **Required**, exactly once — the action route carries a slug that a drift id cannot supply. |
| `--snooze-until TS` | RFC 3339. Its **presence selects `snooze`**; its absence selects `false_positive`. |
| `--note TEXT` | Resolution note stored with the drift. The server caps it at 2000 characters. **Replaces** the stored note; omitting it leaves the stored note untouched — see below. |
| `--dry-run` | Resolve everything, print the request, send nothing. Never prompts. |
| `--yes` | Skip the confirmation. **Required when stdin is not a terminal.** |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**Write. Needs a `tk_w_` key backed by an editor or owner. Prompts.**

```bash
tripl drifts dismiss drift-1 --project prod --yes
```

```text
tripl drifts dismiss - https://tripl.example.com (from $TRIPL_BASE_URL)

prod: drift drift-1 (cart_value, type_changed) is now false_positive.
```

```bash
tripl drifts dismiss drift-1 --project prod \
  --snooze-until 2026-08-04T00:00:00Z \
  --note 'waiting on the mobile release' --yes
```

```text
tripl drifts dismiss - https://tripl.example.com (from $TRIPL_BASE_URL)

prod: drift drift-1 (cart_value, type_changed) is now snoozed.
```

There is **no `--action` flag**, and that is the safety design rather than an
omission: the only two actions reachable are `false_positive` and `snooze`, and
which one you get is decided by whether you passed a timestamp. This command
never sends `accept` — see
[what is deliberately not here](#what-is-deliberately-not-here). Undoing a
dismissal is [`tripl drifts reopen`](#tripl-drifts-reopen), a verb of its own,
because it moves the drift the other way and destroys something on the way.

:::note `--note` overwrites; omitting it keeps the note already on the drift
The action route writes `resolution_note` **only when the request carries a
note**, so a drift dismissed last week with
`--note 'waiting on the mobile release'` and snoozed again today without
`--note` keeps last week's sentence. This has not always been true: the route
used to assign the note on every call, so an action without one erased the
reason. A runbook that tells you to re-pass `--note` on every dismiss to avoid
losing it is describing the old defect and no longer buys anything.

What remains true is that `--note TEXT` **replaces** whatever was stored — there
is no append, and the drift keeps exactly one note. Read the current one out of
`tripl drifts list --json` before you overwrite a note you did not write;
`resolution_note` is carried there verbatim. The only way to blank a note from
here is `--note ''`, which stores an **empty** note rather than removing it.

This CLI omits `note` from the request body entirely rather than sending `null`
— `--dry-run` prints the exact body — so the paragraph above holds however a raw
client's explicit `null` is read. The one action that clears a note
unconditionally is `reopen`, and it is not reachable from this command — it is
[a verb of its own](#tripl-drifts-reopen), which is why it takes no `--note`.
:::

:::warning A naive `--snooze-until` is read as **UTC**, not as your local time
`--snooze-until '2026-08-04T00:00:00'` means midnight UTC. A snooze silently
shifted by your machine's offset is a drift that reappears at the wrong hour, so
the CLI picks the unambiguous reading and the API stores an aware datetime
either way. Pass the offset explicitly (`...T00:00:00Z`, `...+02:00`) if you
care. A value that is not RFC 3339 fails at parse time, exit 2, before a socket
opens.

A `--snooze-until` in the **past** is accepted by the server and the CLI will
report `is now snoozed` — but a lapsed snooze counts as untriaged, so the drift
is back in `drifts list` and in doctor's count immediately. Check the timestamp.
:::

**Cost:** one request, or zero with `--dry-run` — the drift id and the slug come
straight from your arguments, so there is nothing to resolve first. The
corollary is that a wrong `<drift-id>` is discovered by the server, as a 404 and
exit 1, not by the CLI.

### `tripl drifts reopen`

```
usage: tripl drifts reopen [-h] [--url URL] [--api-key KEY] [--config PATH]
                           [--project SLUG] [--dry-run] [--yes] [--json]
                           [--timeout SECONDS]
                           <drift-id>
```

| Flag | Meaning |
|------|---------|
| `<drift-id>` | The drift to reopen. Take it from the first column of `drifts list`. |
| `--project SLUG` | **Required**, exactly once — the action route carries a slug that a drift id cannot supply. |
| `--dry-run` | Resolve everything, print the request, send nothing. Never prompts. |
| `--yes` | Skip the confirmation. **Required when stdin is not a terminal.** |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**Write. Needs a `tk_w_` key backed by an editor or owner. Prompts.**

The undo for a dismissal that turned out to be wrong: the drift goes back to
`open`, its snooze is cleared, and it counts as untriaged in `tripl doctor`
again.

```bash
tripl drifts reopen drift-1 --project prod --yes
```

```text
tripl drifts reopen - https://tripl.example.com (from $TRIPL_BASE_URL)

prod: drift drift-1 (cart_value, type_changed) is now open.
```

:::warning Reopening **destroys** the resolution note and the resolver
This is not the harmless direction. The action route clears `resolution_note`,
`resolved_by` and `resolved_at` for `reopen` — so *who* dismissed this drift and
*why* are gone the moment the request lands, and dismissing it again does not
bring them back. Nothing in the API restores them.

If the sentence matters, read it out of `tripl drifts list --json` first;
`resolution_note` is carried there verbatim. That is also why there is **no
`--note`** here: the route clears the note before it looks at the request's, so a
flag would take a sentence, report success, and store nothing.
:::

There is no `--snooze-until` either — reopening clears the snooze rather than
setting one. To move a snooze, `dismiss` again with the new timestamp; that is
one request instead of two and never blanks the note in between.

**Cost:** one request, or zero with `--dry-run`.

## `tripl events`

`doctor`, `status`, `scans` and `drifts` all answer questions about the
*machinery*. `tripl events` and [`tripl plan`](#tripl-plan) answer questions
about the **content**: what is in the catalog, what shape is it declared to
have, and what changed on a branch.

```
usage: tripl events [-h] [--url URL] [--api-key KEY] [--config PATH] <verb> ...
```

Two verbs: `list` and `show`. A bare `tripl events` prints this group's help on
stderr and exits 2.

Both take **exactly one `--project`**. Every route here is per project and there
is no instance-wide form, so a repeated `--project` would be a fan-out this
command does not do — unlike `scans list` and `drifts list`, where repeating it
widens a real fan-out.

:::warning Read only, and staying that way
`POST /projects/{slug}/events` and `PATCH /projects/{slug}/events/{event_id}`
exist, and the shared request layer builds both — the MCP server's `create_event`
and `update_event` tools use them. There is no `tripl events create`.

A catalog write has to land on a **plan branch**: the MCP makes `branch_id`
required on both write tools precisely so an agent's draft never lands on the
live main plan by accident. Reproducing that gate from a shell means resolving a
branch, refusing main, prompting, and then reading the server's
canonical-name warnings back to you — because when a scan naming rule governs
the event type, the server derives the name from field values and may ignore the
one you sent. That is a command surface of its own. Shipping the easy half first
would leave the CLI with a write that is easier to get wrong than the agent's.

Until then: edit in the tripl app, or through the
[MCP server](../integrate/mcp-server.md).
:::

### `tripl events list`

```
usage: tripl events list [-h] [--url URL] [--api-key KEY] [--config PATH]
                         [--project SLUG] [--branch REF] [--search TEXT]
                         [--status STATUS] [--tag TAG] [--field-value TEXT]
                         [--meta-value TEXT] [--event-type ID]
                         [--property NAME_OR_ID] [--silent-since-days N]
                         [--reviewed | --unreviewed]
                         [--open-questions | --no-open-questions]
                         [--offset N] [--limit N] [--order-by ORDER] [--json]
                         [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | **Required**, exactly once. |
| `--branch REF` | Read a plan branch instead of the live main plan. Name or id, matched exactly. |
| `--search TEXT` | Substring match over name and description. |
| `--status STATUS` | Lifecycle state. Repeatable, and the API keeps an event matching **any** of them. |
| `--tag TAG` | Exact tag match. |
| `--field-value TEXT` | Substring match on any field value — a screen name, typically. Case-insensitive. |
| `--meta-value TEXT` | Substring match on any meta value — a ticket key, typically. Case-insensitive, so `--meta-value TRIPL-4` also keeps `TRIPL-412`. |
| `--event-type ID` | Only events of this event type id, from `tripl plan types`. |
| `--property NAME_OR_ID` | Only events whose property list carries this property, by name or id. |
| `--silent-since-days N` | Only events the warehouse has not carried for N days, `0`–`3650`. |
| `--reviewed` / `--unreviewed` | Only events already marked reviewed, or only those not. Mutually exclusive; omitting both asks for either. Reviewing is a separate axis from lifecycle status, so `--reviewed` and `--status in_review` can both match the same event. |
| `--open-questions` / `--no-open-questions` | Only events whose discussion has an unanswered thread, or only those with nothing left open. Mutually exclusive; omitting both asks for either. |
| `--offset N` | Skip N events, to read the next page. Default `0`. |
| `--limit N` | How many events to ask for, `1`–`10000`, default `200`. |
| `--order-by ORDER` | Order the page: `catalog`, the authored catalog order, or `volume`, busiest-first by ingested volume over the last 24h, or `health`, least healthy first by the [health score](../use/health-score.md) (main plan only). Unlike `--limit` this flag has **no** client-side default — omitting it leaves the parameter off the wire so the API's own default (`catalog`) applies. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

The lifecycle states are `draft`, `in_review`, `ready_for_dev`, `implemented`,
`live`, `deprecated` and `archived` — the API's own `EventStatus` enum, checked
against `backend/openapi.json` by a contract test rather than transcribed and
hoped over.

```bash
tripl events list --project prod --limit 2
```

```text
tripl events list - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  evt-1  app.screen_view.viewed  live   seen 2026-07-31T19:00:00Z  2 drifts
  evt-2  app.purchase.completed  draft  never seen

2 of 412 events shown; raise --limit or pass --offset to read the rest.
```

The columns are the event id, its name, its lifecycle state, **when the
warehouse last carried it**, and an open-drift count when there is one.
`never seen` is the row worth scanning for: an event that is declared,
implemented on paper, and has never actually arrived.

:::warning `2 events.` and `2 of 412 events shown.` are different sentences
A page that filled up and a catalog that ended print the **identical rows**. The
footer is the only thing that tells them apart, which is why `total` — the
count the API takes *before* paging — is read and reported rather than inferred
from the row count. It is the same class of mistake as reading a `404` as an
empty list, one level up: not "we could not look", but "we stopped looking and
said nothing".

`--offset 200` walks to the next page; `--limit 10000` asks for the lot in one
request. The JSON carries `total`, `offset`, `limit` and a derived `truncated`
so a consumer never has to do that arithmetic itself.

The last page says where it started, `12 of 412 events shown, starting after
the first 400.`, and a page past the end prints `(no events at --offset 500)`
rather than `(no events)`, which is kept for a catalog that has none. Every
verb that takes `--offset` does the same.
:::

:::note `--silent-since-days` is the one filter worth a runbook entry
`tripl events list --project prod --status live --silent-since-days 30` is the
list of events your plan says are **live** that nothing has sent for a month.
That is either a tracking regression nobody noticed or a plan entry nobody
retired, and both are worth knowing before a quarterly review rather than after.
:::

**Cost:** one request, plus one to resolve `--branch` when you pass it.

### `tripl events show`

```
usage: tripl events show [-h] [--url URL] [--api-key KEY] [--config PATH]
                         [--project SLUG] [--branch REF] [--json]
                         [--timeout SECONDS]
                         <event-id>
```

| Flag | Meaning |
|------|---------|
| `<event-id>` | The event to read. Take it from the first column of `events list`, or from `plan search`. |
| `--project SLUG` | **Required**, exactly once. |
| `--branch REF` | Read a plan branch instead of the live main plan. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

```text
tripl events show - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  evt-1  app.screen_view.viewed
    status       live
    reviewed     yes
    event type   app.screen_view (et-1)
    tags         checkout
    last seen    2026-07-31T19:00:00Z
    sunset       -
    drifts       2
    description  Fired when the checkout screen becomes visible
    fields
      screen_name  checkout
      cart_value   ${cart_value}
    meta (by definition id)
      mf-1  TRIPL-412
```

There is **no `<event-id>` name matching**, unlike `<scan>` and `<event-type>`.
Two events of different types may legitimately carry the same name, so there is
no rule that could refuse to guess without also refusing valid input. A wrong id
is discovered by the server, as a `404` and exit 1.

:::note Why this costs two requests
An event's `field_values` carry a `field_definition_id` and **nothing else** —
no name. So `events show` reads the event type's field definitions as well and
prints each value under the field name it sets. Without that second read the
`fields` block is a column of UUIDs, which is the part of this command worth
having, rendered useless.

The `meta` block does **not** get the same treatment, and says so in its
heading. Resolving a `meta_field_definition_id` needs the project's meta-field
catalog, and the shared request layer builds no route for it. A second spelling
of a REST path outside `tripl_cli.api` is exactly what the contract tests
forbid, so the ids are printed honestly instead. Read `--json` and join against
the app if you need the names.
:::

**Cost:** two requests, plus one to resolve `--branch` when you pass it.

## `tripl plan`

The event catalog says *what is tracked*. The plan says **what shape it is
declared to have**: which event types exist, what fields they require, which
`${variable}` placeholders are documented, and which branches carry unreviewed
changes.

```
usage: tripl plan [-h] [--url URL] [--api-key KEY] [--config PATH] <verb> ...
```

Seven verbs: `types`, `fields`, `properties`, `branches`, `revisions`, `changelog` and `search`.
A bare `tripl plan` prints this group's help on stderr and exits 2. Every verb
takes exactly one `--project`, and every one except `branches`, `revisions` and
`changelog` takes `--branch`.

:::note Why `plan types` and not `event-types list`
The grammar everywhere else is *`<plural-noun> <verb>`* — `scans list`,
`drifts dismiss`, `events show`. `plan types` bends it: `types` names a kind,
not an action.

The alternative was one top-level group per REST collection — `event-types
list`, `variables list`, `branches list`, `search` — which is four more entries
in `tripl --help` for four reads, and that is the same objection that rejected
`list-scans`. Nobody arrives at a terminal wanting to query the event-types
collection; they arrive wanting to know what the plan looks like. This is one
group per **question**, not one per collection.
:::

### The `--branch` flag

Every plan read is answered from exactly one revision. Without `--branch` that
is the live **main** plan; with it, the named branch.

```bash
tripl plan branches --project prod           # find the name
tripl plan fields app.purchase --project prod --branch checkout-redesign
```

`--branch` takes a **name or an id**, matched exactly — name first, then id,
never a substring and never case-insensitively. It is literally the matcher
`<scan>` uses, for the same reason: a `--branch` that silently resolved to the
wrong revision would answer plan questions about a plan you are not looking at,
and a read that is quietly wrong is worse than one that refuses. A selector
matching nothing exits 2 and lists the candidates.

A merged or closed branch still resolves: the instance answers a read of it
from the copy the branch held when it ended. [`tripl check`](#tripl-check),
[`tripl codegen`](#tripl-codegen) and [`tripl export`](#tripl-export) print a
`Warning:` line when `--branch` names one, because their answer then no longer
follows the main plan. The first two, and no other command, also take `--branch-if-exists REF`: the same matcher,
but a selector matching nothing, or a merged or closed branch, reads main
instead of failing. It is for a pipeline that passes its git branch name.

:::note `--branch main` reads the live plan too
The API resolves main by the `?branch=` parameter being **absent**, and treats
main's own id, as `GET /branches` lists it, exactly the same. Any other
non-empty value must parse as a UUID belonging to the project or the request is
refused (`400` for a malformed id, `404` for one belonging to another project).
`--branch` is matched against that listing, where main appears under the name
`main`, a name no other branch can take. So `--branch main`, or main's id,
reads the live plan just as omitting the flag does.

Only the output tells the two apart. Without the flag it prints `prod` with no
branch named, and the `--json` document carries `"branch": null`. With
`--branch main` it prints `prod (branch 'main')` and carries main's id and name,
as it prints `prod (branch 'checkout-redesign')` for a working branch.

One consequence worth knowing: `?branch=` is contributed by a shared FastAPI
**dependency**, so it is declared on every route that takes plan context at once
and appears that way in `backend/openapi.json` and in generated clients. Its
schema there is a plain string rather than a UUID, because the dependency parses
the value itself — which is what makes a malformed id the `400` documented above
rather than FastAPI's own `422`.
:::

### `tripl plan types`

```
usage: tripl plan types [-h] [--url URL] [--api-key KEY] [--config PATH]
                        [--project SLUG] [--branch REF] [--json]
                        [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | **Required**, exactly once. |
| `--branch REF` | Read a plan branch instead of the live main plan. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

```text
tripl plan types - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  et-1  app.screen_view  Screen View  17 fields
  et-2  app.purchase     Purchase     9 fields

2 event types.
```

The route answers a bare array and pages nothing, so `total`, `offset` and
`limit` are all `null` in the JSON: there is no next page to miss. It is not
quite unlimited, though — the service applies a defensive cap of 1,000 event
types and reports nothing when it bites, so a project past that number sees a
silently short list here and in the app alike.

The field count is derived rather than served; the API embeds the whole
`field_definitions` array on every row. `tripl plan fields <event-type>` reads
one type's definitions.

**Cost:** one request, plus one to resolve `--branch` when you pass it.

### `tripl plan fields`

```
usage: tripl plan fields [-h] [--url URL] [--api-key KEY] [--config PATH]
                         [--project SLUG] [--branch REF] [--json]
                         [--timeout SECONDS]
                         <event-type>
```

| Flag | Meaning |
|------|---------|
| `<event-type>` | Event type **name or id**, matched exactly — name first, then id. |
| `--project SLUG` | **Required**, exactly once. |
| `--branch REF` | Read a plan branch instead of the live main plan. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

```text
tripl plan fields app.screen_view - https://tripl.example.com (from $TRIPL_BASE_URL)

prod (branch 'checkout-redesign')
  fd-1  screen_name  string  required  pii   enum: checkout|cart
  fd-2  cart_value   number  optional  none

2 fields.
```

The columns are the definition id, the field name, its type, whether it is
required, its sensitivity, and its enum options if it has any. This is what a
value has to satisfy — read it before writing `field_values` through the app or
an agent, and read it when a `enum_violation` drift appears and you want to know
what the declared set actually is.

The enum options go last and unabbreviated. The last column is never padded, so
a forty-value enum costs the rows around it nothing.

`<event-type>` is resolved **on the branch you named**, not on main: a type that
exists only on a branch has no id to find on main, and one renamed on a branch
would otherwise resolve against the wrong name.

**Cost:** two requests — the event-type listing, to resolve `<event-type>`, then
the fields — plus one to resolve `--branch` when you pass it.

### `tripl plan properties`

```
usage: tripl plan properties [-h] [--url URL] [--api-key KEY] [--config PATH]
                             [--project SLUG] [--branch REF] [--offset N]
                             [--limit N] [--json] [--timeout SECONDS]
```

`tripl plan variables` is the same command under its former name.

| Flag | Meaning |
|------|---------|
| `--project SLUG` | **Required**, exactly once. |
| `--branch REF` | Read a plan branch instead of the live main plan. |
| `--offset N` | Skip N properties, to read the next page. Default `0`. |
| `--limit N` | How many properties to ask for, `1`–`5000`, default `200`. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

```text
tripl plan properties - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  var-1  cart_value  number  12 events  1 open drift
  var-2  screen      string  40 events

2 properties.
```

Properties are the documented `${placeholder}` tokens an event name or field
value may carry. The columns are the id, the name, the declared type, how many
events use it, and its open **value drift** count — a property observed carrying
a value outside its documented set. A non-zero count there is the same class of
signal `tripl drifts list` reports for schema, on the other axis.

The ceiling is `5000` rather than the events route's `10000` because that is
what the route enforces; a real project can carry well over a thousand
properties, so the default of `200` is a page and not the catalog.

**Cost:** one request, plus one to resolve `--branch` when you pass it.

### `tripl plan branches`

```
usage: tripl plan branches [-h] [--url URL] [--api-key KEY] [--config PATH]
                           [--project SLUG] [--target-version V] [--json]
                           [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | **Required**, exactly once. |
| `--target-version V` | Only the branches that declare `V` as the app version they ship in. Versions are matched as releases (`6.21`, `6.21.0` and `v6.21.0` are one); the version itself is set in the tripl app. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**No `--branch`.** The branch listing is a property of the project, not of a
revision, so there is no `?branch=` for it to send and a flag that quietly did
nothing would read as one that did something.

```text
tripl plan branches - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  b-0001  main               main     merged  -
  b-9f21  checkout-redesign  working  draft   3 ahead  behind base

2 branches.
```

The columns are the branch id, its name, its kind (`main` or `working`), its
status (`draft`, `ready_for_review`, `changes_requested`, `approved`, `merged`,
`closed`), how many changes it is ahead of its base, and whether its **base has
moved under it**. Both are computed for open branches only: a `merged` or
`closed` row shows `-` and no `behind base`, like `main`.

When any branch declares a target version, a `ships in 6.21.0` column appears
between the status and `ahead`; a project that sets none sees the table above.
With `--target-version`, the footer counts only the branches that matched.

`behind base` is the one to act on. A branch whose base has moved has a diff
that no longer describes what merging it would do — rebase it in the app before
anyone reviews it.

This command exists mostly to give you the name to pass to `--branch`.

:::note What is deliberately not here
`tripl plan diff` is **not** shipped, though the route exists and the MCP
server's `get_branch_diff` tool reads it. The diff answers
`{behind_base, entries, renames, summary}` — not a list — so it does not fit the
one document shape the eight read verbs share, and `behind_base` is too
load-bearing to smuggle into an `items` array. `renames` makes that worse rather
than better: it is a second top-level key, and one that points *at* `entries` —
each pair naming the removal and the addition that are really one renamed row,
which a merge applies as a single in-place update — so flattening the document
to a list would drop the pairing on the floor. A second document shape for one
verb is worse than not shipping it yet.

Merging, reverting and branch transitions are not here either, and never will
be: both surfaces hand that decision back to a human in the tripl app, which is
where the conflict resolution and the review state live.
:::

**Cost:** one request.

### `tripl plan revisions`

```
usage: tripl plan revisions [-h] [--url URL] [--api-key KEY] [--config PATH]
                            [--project SLUG] [--offset N] [--limit N] [--json]
                            [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | **Required**, exactly once. |
| `--offset N` | Skip N revisions, to read the next page. Default `0`. |
| `--limit N` | How many revisions to ask for, `1`–`200`, default `50`. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**No `--branch`.** A revision is a stored copy of the whole plan, and the list
covers every revision of the project, the ones made for plan branches too.

```text
tripl plan revisions - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  5e6f7a8b-0000-4000-8000-00000000cafe  2026-08-01T09:00:00Z  merge     branch 7c1d2e3f-0000-4000-8000-000000009f21  4 event types, 23 events, 9 fields, 6 properties, 1 relation  Merge checkout-redesign
  0a1b2c3d-0000-4000-8000-00000000beef  2026-07-30T14:05:11Z  snapshot  -                                            4 event types, 23 events, 9 fields, 6 properties, 1 relation  Before the checkout redesign

2 revisions.
```

Newest first. The columns are the revision id, when it was stored, its kind,
the plan branch behind it, what the stored plan holds, and the summary its
author gave it, on one line (`-` when it is blank). A character in the summary
that a terminal would act on instead of show, such as an escape, is printed as
its code (`\x1b`).

The kind says what made the revision: `snapshot` is one a person took,
`branch_base` is the copy a plan branch started from, and `merge` is the plan
right after a branch was merged. The last two name their branch by id (`-` once
that branch is deleted); `tripl plan branches` lists the ids. A `snapshot` row
shows `-` there.

The counts leave out whatever the plan has none of: event types, events,
fields, properties, meta fields and relations, in that order. A plan with
nothing in it prints `empty`, and counts that are not whole numbers of zero or
more print `-`.

`(no revisions)` means the project has none. A page past the last one prints
`(no revisions at --offset 50)`, and the footer of any page after the first
counts it against the total: `2 of 7 revisions shown, starting after the first
5.`

This command exists mostly to give you the id to pass to
[`tripl check --revision`](#tripl-check), or to put under `revision:` in the
check configuration — see [Pin the plan](../integrate/tripl-check.md#pin). Any
row's id works there, whatever its kind.

Taking a revision and reverting to one are not here: do both on the project's
History page.

**Cost:** one request.

### `tripl plan changelog`

```
usage: tripl plan changelog [-h] [--url URL] [--api-key KEY] [--config PATH]
                            --compare-to ID [--project SLUG] [--json]
                            [--timeout SECONDS]
                            REVISION
```

| Flag | Meaning |
|------|---------|
| `REVISION` | **Required.** The newer revision's id. |
| `--compare-to ID` | **Required.** The older revision's id to compare against. |
| `--project SLUG` | **Required**, exactly once. |
| `--json` | The whole server response as one JSON document on stdout (`summary`, `items` and `markdown`). |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

Prints what changed from `--compare-to` to `REVISION` as Markdown, exactly as
the server renders it and with nothing around it, so the output can go straight
into a file or a pull request comment. Both ids come from
[`tripl plan revisions`](#tripl-plan-revisions).

```text
# Plan changes

1 renamed, 2 added

## Renamed

### Events

- sign\_up\_old → **sign\_up** (in auth)

## Added

### Events

- **checkout\_done** (in shop)
- **checkout\_started** (in shop)
```

The changelog groups the changes in one fixed order: renamed, deprecated,
removed, added, then changed. Inside a section the groups run event types,
events, fields, properties, meta fields and relations, and rows are sorted by
parent and name, so the same two revisions always print the same text. A field
whose type changed shows `field_type: string → number`; a description or title
that changed is named but its text is not repeated. Changes the system made on
its own, such as retiring an unused property, are counted and left out. Two
identical revisions print `No changes.`.

A revision that does not belong to the project fails with the server's message
and exit 1.

**Cost:** one request.

### `tripl plan search`

```
usage: tripl plan search [-h] [--url URL] [--api-key KEY] [--config PATH]
                         [--project SLUG] [--branch REF] [--type TYPE]
                         [--limit N] [--json] [--timeout SECONDS]
                         <query>
```

| Flag | Meaning |
|------|---------|
| `<query>` | Phrase or partial name, 1–500 characters. Stripped, and a blank one is exit 2. |
| `--project SLUG` | **Required**, exactly once. |
| `--branch REF` | Read a plan branch instead of the live main plan. |
| `--type TYPE` | Restrict to one entity kind. Repeatable. |
| `--limit N` | How many hits to ask for, `1`–`100`, default `20`. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

The entity kinds are `event`, `event_type`, `field`, `meta_field`, `variable`,
`relation`, `tag`, `metric`, `fact_table`, `scan_config`, `alert_rule` and `doc`
— the API's own list, pinned to `backend/openapi.json` by a contract test. `doc`
is a note of the [docs catalog](#tripl-docs), project or organization; read it
with `tripl docs cat`.

The last two are project configuration rather than plan content, and each is
indexed with the text you would look for it by: a scan carries the columns it is
wired to and the warehouse SQL it runs, so `--type scan_config` answers "which
scan reads this table"; an alert rule carries its message and item templates.

```bash
tripl plan search 'checkout funnel' --project prod --type event --limit 2
```

```text
tripl plan search - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  event  evt-1  app.purchase.completed  Purchase  0.92
  event  evt-7  app.checkout.started    Checkout  0.61

2 search results shown — the most this page holds, and more may have matched; raise --limit.
```

The columns are the entity kind, its **id**, its title, its subtitle and a
confidence in `[0, 1]`. The id is in the table rather than only in the JSON
because it is the argument the follow-up takes: search, then read the entity by
id with `tripl events show` or `tripl plan fields`.

:::warning Search is capped by `--limit` alone
There is no `--offset`, because the route has no offset parameter — a hit past
`--limit` is unreachable except by raising it, and the truncation line says
exactly that rather than advising a flag that cannot exist. The JSON reports
`"offset": null` for the same reason.

`"total"` is `null` too, and that is not an omission: the route computes its
total **after** trimming to the limit, so it always equals the page and can
never say how many matched. Reporting it would have read `2 of 2 search results
shown` on a search that dropped hits. The warning above comes from the route's
own `truncated` instead — search retrieves one row past the window it ranks, so
it reports whether a hit was dropped rather than inferring it from a page that
happens to be full. That inference survives only as the fallback for an instance
too old to report the flag. Either way the line warns without a number, because
there is no count to warn with.
:::

:::note Read `semantic_used` before you trust a low score
The `--json` document carries `meta.semantic_used`. When it is `false` the
instance answered from substring matching rather than the semantic index — the
scores mean something different, and a phrase that would have matched
semantically may be missing entirely. A ranking consumer that ignores this will
silently change behaviour the day the index is rebuilt.
:::

**Cost:** one request, plus one to resolve `--branch` when you pass it.

## `tripl release`

Reads how a released app version is doing. The version a branch ships in is
declared on the branch in the tripl app (the **Ships in** field), not from the
CLI: like merging, it stays in the app and the API. Needs a `tk_r_` key and
`--project SLUG` exactly once.

### `tripl release scorecard`

```
usage: tripl release scorecard [-h] [--url URL] [--api-key KEY]
                               [--config PATH] [--project SLUG]
                               [--branch NAME] [--fail-on missing] [--json]
                               [--timeout SECONDS]
                               <version>
```

| Flag | Meaning |
|------|---------|
| `<version>` | **Required.** The app version, e.g. `6.21.0`. Spellings are matched after normalising: `6.21` finds `6.21.0`, `v6.21.0` and `6.21.0+456`, but not `6.21.0-beta.1`. |
| `--project SLUG` | **Required**, exactly once. |
| `--branch NAME` | Only the events this plan branch shipped. A name or an id, matched exactly (see [`tripl plan branches`](#tripl-plan-branches)). |
| `--fail-on missing` | Exit **3** when any event is missing. `missing` is the only value accepted. |
| `--json` | The whole scorecard as one JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

Prints the release status for each scan that records an app version, then one
row per event the shipping branches added or changed, with the worst verdict
across scans and, for a missing event, up to the first place the code sends it.

```text
tripl release scorecard - https://tripl.example.com (from $TRIPL_BASE_URL)

version 6.21.0: live
  scan app events: live

event             verdict  in code
checkout:started  arrived
checkout:paid     missing  src/Pay.swift:9

2 events: 1 arrived, 0 arrived late, 0 too early, 1 missing
```

Everything is computed from data tripl already stored; the command sends no
warehouse query. The verdicts:

| Verdict | Meaning |
|---------|---------|
| `arrived` | The event has a count in the target version. |
| `arrived late` | No count in the target version, but a count in a later one. |
| `too early` | The release is not live, or went live less than 24 hours ago. |
| `missing` | The release has been live for at least 24 hours and the event has no count in it. |
| `not in scan` | The scan counts a different event type than this event's. |
| `unknown` | No scan records an app version, or the event was removed after the merge. |

"Live for 24 hours" is measured against the scan's newest stored data, never
the clock of the machine running the command, so a scan that stopped cannot
turn events `missing`. A test build (a version with a prerelease tag) is never
`missing`. A branch with no saved event list, merged before this feature, shows
no events and a note saying the list is unknown.

With `--fail-on missing` the exit code is 3 when any event is `missing`, and 0
otherwise. Nothing else gates: `too early`, `arrived late` and the contract notes
(open findings that may predate the release, never "caused by" it) are
information. A run at deploy time normally sees events that have not arrived
yet, which is why they do not fail it.

```bash
tripl release scorecard 6.21.0 --project prod --fail-on missing
```

**Cost:** one request, plus one more with `--branch`.

## `tripl annotate`

Posts one marker onto every monitoring (Volume tab) chart in a project — "Deployed web 2026.09.25",
with a link to the release — so the next anomaly on a chart sits next to the
deploy that probably caused it. It is written for a **CI step**: one request,
no prompt, and safe to retry.

```
usage: tripl annotate [-h] [--base-url URL] [--api-key KEY] [--config PATH]
                      [--project SLUG] [--url URL] [--at TIMESTAMP]
                      [--description TEXT]
                      [--scope-type {project_total,event_type,event,metric}]
                      [--scope-ref REF] [--dry-run] [--json]
                      [--timeout SECONDS]
                      <label>
```

| Flag | Meaning |
|------|---------|
| `<label>` | The text drawn on the chart, 1–200 characters. |
| `--project SLUG` | **Required**, exactly once. |
| `--url URL` | The release or pull-request link the chart tooltip opens. `http` or `https`, at most 500 characters. |
| `--at TIMESTAMP` | When it happened, RFC 3339 (`2026-09-25T14:02:00Z`). A value with no offset is read as UTC. Default: now. |
| `--description TEXT` | Longer text for the tooltip, up to 2000 characters. |
| `--scope-type TYPE` | Draw it only on charts of this scope: `project_total`, `event_type`, `event` or `metric`. Needs `--scope-ref`. Omit both for a project-level marker, which every monitoring (Volume tab) chart in the project shows. |
| `--scope-ref REF` | The event type, event or metric the scope names. Needs `--scope-type`. |
| `--dry-run` | Build the request, print it, send nothing. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**Write. Needs a `tk_w_` key backed by an editor or owner. Does not prompt, and
has no `--yes`.**

:::warning `--url` here is the link, not the instance
On every other command `--url` is the instance URL. On `annotate` it is the
link the annotation carries, because that is the API field's name and the flag
every CI example reaches for. Give the instance with `$TRIPL_BASE_URL` (the
usual case in CI), `--base-url`, or `--url` placed **before** the command name:
`tripl --url https://tripl.example.com annotate ...`.
:::

```bash
tripl annotate "Deployed web 2026.09.25" --project prod \
  --url https://github.com/acme/web/releases/tag/2026.09.25
```

```text
tripl annotate - https://tripl.example.com (from $TRIPL_BASE_URL)

prod: annotated 'Deployed web 2026.09.25' at 2026-09-25T14:02:00Z (ann-7f3a).
```

The annotation is created with **source `api`**. Charts draw it muted, with a
rocket icon, and hide it together with the automatic release markers when a
viewer turns **Show releases** off — see
[Chart annotations](../use/feature-reference.md#chart-annotations).

### A `200` means it was already there

The API **de-duplicates** `api` annotations: the same label with source `api`,
posted to the same project within 24 hours, returns the annotation that already
exists — with
a `200` instead of a `201` — rather than drawing it twice. A re-run deploy job
therefore leaves one marker, not two. (Only `api` and the worker's `release`
markers are de-duplicated; `manual` annotations from the app's form never are.)
`annotate` still exits **0**, and says which of the two happened:

```text
tripl annotate - https://tripl.example.com (from $TRIPL_BASE_URL)

prod: annotation 'Deployed web 2026.09.25' already exists (ann-7f3a, at 2026-09-25T14:02:00Z); the API de-duplicated it and nothing new was created.
```

Under `--json` the same fact is `"deduplicated": true` in the
[mutation document](#mutation-documents). Put something unique in the label —
the version, the commit — if two deploys a day are two separate events.

### In a GitHub Actions workflow

```yaml
- name: Mark the deploy on tripl charts
  env:
    TRIPL_BASE_URL: https://tripl.example.com
    TRIPL_API_KEY: ${{ secrets.TRIPL_WRITE_KEY }}
  run: >
    uvx tripl annotate "Deployed web ${{ github.ref_name }}" --project prod
    --url "${{ github.server_url }}/${{ github.repository }}/releases/tag/${{ github.ref_name }}"
```

The same request without the CLI is in the
[Agent API guide](../integrate/agent-api-guide.md#chart-annotations).

**Cost:** one request, or none with `--dry-run`. The slug is not resolved
first: a wrong one comes back as the route's own `404`.

## `tripl check`

Checks tracking code against the plan: unknown events, unknown fields, values
the plan does not allow and, for captured events, missing required fields. It
is built for a **CI step**. The configuration (which functions track which
event type) lives in `.tripl/check.yml` in your repository. The
[`tripl check` guide](../integrate/tripl-check.md) covers the whole file,
the presets, enum sources and interpolated names. To write that file, start
with `tripl check --list`: it only scans, needs no key and sends nothing.

```
usage: tripl check [-h] [--url URL] [--api-key KEY] [--config PATH]
                   [--check-config PATH] [--list | --payloads FILE]
                   [--print-preset [NAME]] [--new-from-rev REF |
                   --new-from-patch FILE] [--baseline FILE]
                   [--write-baseline FILE] [--prune-baseline] [--project SLUG]
                   [--branch REF] [--branch-if-exists REF]
                   [--plan-branch-pattern REGEX] [--revision ID] [--strict]
                   [--strict-suppressions]
                   [--format {text,json,sarif,codequality,junit,markdown}]
                   [--report FORMAT=PATH] [--allow-empty] [--coverage]
                   [--upload] [--default-branch NAME] [--no-cache |
                   --cache-dir DIR] [--json] [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--check-config PATH` | The check configuration to read. Default: the nearest `.tripl/check.yml` (or `.yaml`, or `.json`) in the current directory or a parent, up to the repository root. (`--config` is the connection config file, as on every other command.) |
| `--project SLUG` | The project to check against. Overrides `project` in the check configuration. One of the two is required; an empty or blank one is refused (exit 2). |
| `--branch REF` | Check against a plan branch instead of the live main plan. Name or id, matched exactly, like [`tripl plan --branch`](#the---branch-flag). Overrides `branch` in the check configuration. A branch nobody made is exit 2. An open branch is checked merged with current main ([how](../integrate/tripl-check.md#plan-branch-merged)), each validate request then waiting at least 60 seconds. A merged or closed branch is still read, from the copy it held when it ended, and the run says so in a `Warning:` line. |
| `--branch-if-exists REF` | Check against the plan branch `REF` while it exists and is open (any status but merged or closed), and against the live main plan when no branch has that name or id, or the branch is merged or closed. Matched exactly, like `--branch`. For CI, where the job passes the git branch name without knowing whether a plan branch is named like it: see [Plan branches in CI](../integrate/tripl-check.md#plan-branch-ci). A run that read main instead says so in a `Plan branch …` line; the exit code is the main run's. Overrides `TRIPL_PLAN_BRANCH` and `branch_if_exists` in the check configuration. Refused with `--branch`, with `--list`, with a pinned `--revision` and with `--upload` (exit 2). An empty `REF` names no branch, as an empty `TRIPL_PLAN_BRANCH` does: it is what `--branch-if-exists "$VARIABLE"` passes when the pipeline did not set the variable. |
| `--plan-branch-pattern REGEX` | A regular expression that finds the plan branch name inside the `--branch-if-exists` name (or `TRIPL_PLAN_BRANCH`, or `branch_if_exists`): its first match, or its group 1 when it has one. `'[A-Z]+-[0-9]+'` checks git branch `feature/ABC-123_new-paywall` against plan branch `ABC-123`. No match checks against the live main plan; a name it found is looked up exactly, then regardless of case when one plan branch matches that way. The run then always prints a `Plan branch pattern …` line, and `plan_branch` in the JSON carries `pattern`. Overrides `TRIPL_PLAN_BRANCH_PATTERN` and `plan_branch_pattern` in the check configuration. Never applied to `--branch`; refused with it and with `--list`, and an invalid expression is exit 2. See [Plan branches named after the tracker task](../integrate/tripl-check.md#plan-branch-pattern). |
| `--revision ID` | Check against the stored plan revision `ID` instead of the live plan, so the verdicts do not change when the plan does. [`tripl plan revisions`](#tripl-plan-revisions) lists the ids. See [Pin the plan](../integrate/tripl-check.md#pin). Overrides `revision` in the check configuration; `--revision live` unpins it for one run. Refused with a plan branch, with `--coverage` and with `--list`. An instance too old to pin fails the run (exit 1) instead of answering from the live plan. |
| `--payloads FILE` | Payload mode: validate the events in `FILE` (NDJSON, a JSON array, or one object; `-` reads stdin) instead of scanning source files. A missing required field is an error in this mode. Each event is `{event_type?, name?, fields?, properties?, ref?}`; `ref` labels where it came from (a test, a screen, a step) for a reader and is never checked. To record the file from UI tests and check it in CI, see [Check the events your UI tests send](../how-to/record-events-in-ui-tests.md). |
| `--list` | Scan only, to write the check configuration. It lists every call the configuration matches with what the scan read from it, why a value was not read and the [`tripl-check-ignore` markers](../integrate/tripl-check.md#list-suppressions) that cover it, the functions that pass their own parameter into a tracking call, and the calls that look like tracking but match no call spec. It needs no URL and no key, opens no connection and sends nothing, and it does not read the connection settings, so a malformed `TRIPL_BASE_URL` or config file, or a `--config` path that does not exist, does not stop it. With no check configuration found, it scans the whole git repository it runs in. It refuses `--report`, `--branch`, `--branch-if-exists`, `--plan-branch-pattern`, `--strict`, `--strict-suppressions`, `--allow-empty`, `--new-from-rev`, `--new-from-patch`, `--baseline`, `--write-baseline`, `--prune-baseline`, `--upload`, `--default-branch` and a `--format` other than `text` or `json` (exit 2), and the parser refuses it together with `--payloads`. See [the example below](#tripl-check-list) and the guide's [List what the scan reads](../integrate/tripl-check.md#list). |
| `--print-preset [NAME]` | Print the call specs of the preset `NAME` as YAML to paste under an event type's `calls:`, as the start of your own, and exit 0, even when the reader closes the pipe early. A stdout it cannot write (`> /dev/full`) is exit 1, with one line on stderr. Without `NAME` it prints every preset. Two comment lines head each preset: where to paste it, and, for the event type's first preset, the `style:` to set in a `codegen:` block that has none: the one [`tripl codegen`](../integrate/codegen.md#styles) took from that preset's name. It acts as soon as it is parsed, the way `--help` does: the flags after it are ignored, no command runs, and it prints YAML even with `--json`. An unknown `NAME` is exit 2, and the message lists the presets. |
| `--new-from-rev REF` | Fail only on findings that are new in the change from the commit `REF` to the working tree: a new call, an edited one, or one whose values changed through a constant or an `enums:` file the change edited. Legacy findings, a call moved (to another file too), reformatted or renamed and an edit of the check configuration do not fail the run; under `--branch`, neither does a finding main has too. Needs git and the `REF` commit in the clone, not its history (`git fetch --no-tags --depth=1 origin REF`). An empty `REF` gates nothing and says so on stderr, so one job line can serve merge request and default-branch pipelines. A scanned file git does not track (generated, not added yet, ignored or not) has no base, so its calls count as new. See [Gate on the change](../integrate/tripl-check.md#new-findings). |
| `--new-from-patch FILE` | The same gate, from a diff of the change (base to working tree) in git's format only, a `diff --git` header on every file: `git diff`, `git diff --no-index BASE_DIR .`, `hg diff --git`, `svn diff --git` or `git format-patch` (a series is undone change by change); any prefixes, any context size, `-M` recommended so a rename stays a rename. `-` reads stdin. A plain `diff -u`/`-ruN` is refused (exit 2). Its paths are relative to the repository root, or, outside a repository, to the working directory, as for `git apply`. A path the checkout does not have makes every call count as changed. The patch must cover every change since the base, generated files included: it is all the gate knows. An empty file is a change with nothing new. Needs no git. The parser refuses it together with `--new-from-rev`; both are refused with `--list` and `--payloads` (exit 2). |
| `--baseline FILE` | Fail only on findings the baseline `FILE` does not hold: a file `--write-baseline` wrote and you committed, `.tripl/check-baseline.json` by convention. A finding is held when an entry has its call (by what the call sends, never its line or file), code, field and, for a `policy_violation`, rule at its severity or a higher one, and the entry's count is not used up: a pasted copy past the count, an edited call and a warning that became an error are new. A suppressed finding takes up no count; `no_verdict` is never held. With `--payloads`, an event is keyed on its property names, not their values, and an entry is matched by presence: its count is not enforced. With `--new-from-rev` or `--new-from-patch`, a finding fails only when it is new in the change and not in `FILE`. The one gate for `--payloads` and for runs with no diff base (the default branch, a schedule). A `FILE` that is missing, not a baseline, holds an entry tripl did not write, is of another `version` or `fingerprint_key`, is written for another project or mode, or is also a `--report` path is exit 2 before any request. See [Baseline](../integrate/tripl-check.md#baseline). |
| `--write-baseline FILE` | Run the check and write every finding that fails it (an error, or anything with `--strict`; suppressed ones and `no_verdict` aside) to `FILE`, replacing it, then exit 0 unless an item got no verdict. The same findings always give the same bytes: no timestamp, entries sorted. Refused with `--baseline`, `--prune-baseline`, `--new-from-rev`, `--new-from-patch` and `--list`, and when `FILE` is a directory, a link, a special file or a `--report` path (exit 2). |
| `--prune-baseline` | With `--baseline FILE`: rewrite `FILE` without the findings this run no longer has (an entry's count lowered, or the entry dropped), never adding one; with `--payloads`, only entries this run did not see at all are dropped and counts are kept. It writes nothing when nothing changed, and nothing after a run that could not see everything: the instance was unavailable (exit 4), nothing was checked, a configured file was not read, or an item got no verdict. The exit code is the check's. Refused without `--baseline` (exit 2). |
| `--strict` | Fail on warnings too. Also report a `dynamic_value` finding for every value the scanner could not read, and list the calls where nothing was readable (status `dynamic`) as warnings. |
| `--strict-suppressions` | Also fail the run (exit 1) on a `tripl-check-ignore` marker that is malformed or that suppressed nothing in this run, for a team that wants its markers kept clean. Unused means unused against the plan this run checks (`--branch`, `--revision`) and with its own `--strict`: a marker that names `dynamic_value` is not weighed without `--strict`, which alone raises that finding, and neither is one on a call that got no verdict or that the scan could read nothing of. With `--new-from-rev` or `--new-from-patch`, only a marker in a file the change touches fails, and every marker does when the gate counts every call as changed. `--write-baseline` ignores it. Refused with `--payloads` and `--list` (exit 2). See [Keep markers clean](../integrate/tripl-check.md#strict-suppressions). |
| `--format FORMAT` | What goes to stdout: `text` (the default), `json`, `sarif` for a SARIF 2.1.0 log, `codequality` for a GitLab Code Quality report, `junit` for JUnit XML, or `markdown` for a [merge request note](../integrate/tripl-check.md#summary): the events the change adds, removes or changes, then the findings that fail the run and, with `--strict-suppressions`, the markers that do. See [Output formats](../integrate/tripl-check.md#output). |
| `--report FORMAT=PATH` | Also write the result in `FORMAT` (any of the six) to the file `PATH`. Repeat it for more files: one run, one validation, the same verdicts in each, for example `--report codequality=gl-code-quality-report.json --report junit=tripl-check.xml`. A run that cannot finish writes none, and removes what an earlier run left at those paths; only a command line the parser rejects outright, such as an unknown flag, leaves them. |
| `--allow-empty` | Exit 0 when there is nothing to check. Without it, a configuration that matches no call, or a `--payloads` file with no events, is exit 2: a check that checked nothing must not read as a pass. A `--payloads` file that does not exist is exit 2 even with it: it accepts an empty file, not a missing one. Refused with `--list`, which never fails because nothing matched. |
| `--coverage` | Also report [plan coverage](#tripl-check-coverage): the planned events (status `ready_for_dev`, `implemented` or `live`) that no scanned call sends. It adds two reads to the run and never changes the exit code. Refused with `--payloads` and `--list`. |
| `--upload` | Also record the run in tripl, once the check has finished and before its reports are written: every call with its location, event and findings, under the commit, ref, repository and pipeline that GitLab CI or GitHub Actions variables name (`CI_COMMIT_SHA`, `CI_COMMIT_REF_NAME`, `CI_PROJECT_PATH`, `CI_PIPELINE_URL`; `GITHUB_SHA`, `GITHUB_HEAD_REF` or `GITHUB_REF_NAME`, `GITHUB_REPOSITORY`, the run's URL), and the check directory: the check configuration's `root` relative to the repository root (`.` for the root), or the configuration file's own path when it is not that directory's `.tripl/check.yml`. A run on the repository's default branch becomes what "used in code" shows on each event, one snapshot per repository and check directory, unless it is older than the one tripl holds (by `CI_PIPELINE_CREATED_AT`, else by the commit's timestamp); a run on any other ref, and every merge request or pull request run, goes to the check history only. One line on stderr, after the run's output (or before the error, when a report then cannot be written), says which, or why nothing was recorded, and with `--json` so does the document's [`upload` key](#check-document): a failed upload is a warning and never changes the exit code. Outside those two CI systems, with `--payloads`, `--list`, a plan branch (`--branch-if-exists` included) or a pinned plan revision (from a flag or the check configuration; `--revision live` is fine), it is refused before anything is sent (exit 2); a `TRIPL_PLAN_BRANCH` from the environment is ignored, with a line on stderr. Needs a [`check_upload` or `write` key](../integrate/tripl-check.md#send-results-to-tripl); a run of more than 5,000 calls is not uploaded. |
| `--default-branch NAME` | With `--upload`: the repository's default branch, instead of the one the CI names (`CI_DEFAULT_BRANCH`, or `repository.default_branch` of the GitHub Actions event). Without either, the run goes to the history only. Refused without `--upload` (exit 2). |
| `--no-cache` | Neither read nor write the [scan cache](../integrate/tripl-check.md#cache), which keeps what a scan learned of each file for the next run. `TRIPL_NO_CACHE=1` does the same. A run finds the same calls and values with the cache and without it; the gate's scan of the base still reuses, within the run, what the scan learned of each file the change left alone. Refused with `--payloads`, which scans no source (exit 2); the parser refuses it together with `--cache-dir`. |
| `--cache-dir DIR` | Keep the scan cache in `DIR`, one file there, `check-v1.sqlite`. Default: `TRIPL_CACHE_DIR`, else `$XDG_CACHE_HOME/tripl` (when absolute), else `~/.cache/tripl`, macOS included; on Windows `%LOCALAPPDATA%\tripl\Cache`. In CI, save and restore `DIR` between pipelines: see [Cache the scan in CI](../integrate/tripl-check.md#cache-ci). A directory that cannot be created or written, a cache file that is read-only or locked, or one that is corrupt (only that one is replaced), leaves the run uncached rather than failing it, as does a directory or cache file owned by another user or writable by group or others (one warning line on stderr; see [The scan cache](../integrate/tripl-check.md#cache)). Refused with `--payloads` (exit 2). |
| `--json` | One JSON document on stdout, every human line on stderr. The same as `--format json`. With `--list`, the [`check --list` document](#check---list-document). |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. `--list` ignores it: it sends no request. |

**Read-only, unless `--upload`. A `tk_r_` key is enough.** The request is a
`POST` only because it carries the calls it found, up to 5,000 and about 1 MB
per request (under the instance's smallest body limit), to
[`POST /projects/{slug}/plan/validate`](../integrate/agent-api-guide.md#plan-validation).
It changes nothing. `--upload` adds one write,
[`POST /projects/{slug}/check-runs`](../integrate/agent-api-guide.md#check-runs),
which needs a `tk_c_` (`check_upload`) key bound to the project (its user may be
a viewer there), or a write key of an editor.

```bash
tripl check                                   # static: scan the sources in .tripl/check.yml
tripl check --payloads build/events.ndjson    # payload: validate captured events
tripl check --branch checkout-redesign --format sarif > tripl-check.sarif
tripl check --new-from-rev "$(git merge-base origin/main HEAD)"   # fail only on what this branch adds
```

```text
tripl check - https://tripl.example.com (from $TRIPL_BASE_URL)

App/Checkout/PayButton.swift:42:9  error  se  checkout:tap:pay_buton
    error  unknown_event: The plan has no event of type 'se' 'checkout:tap:pay_buton'
App/Promo/Banner.swift:17:5  error  legacy  promo_banner_shown
    error  value_not_allowed [slot]: 'homepage' is not an allowed value of slot (home, cart)
App/Legacy/Settings.m:88:3  warning  legacy  settings_opened
    warning  deprecated_event: 'settings_opened' is deprecated

214 call sites in 58 files: 211 ok, 1 warning, 2 errors.
```

Items that pass are counted, not listed. Each listed item shows its location,
status, event type and identity (or name), then one indented line per finding.
With `--strict`, calls whose status is `dynamic` are listed too.

Findings use the codes in the guide's
[findings table](../integrate/tripl-check.md#findings): `unknown_event_type`,
`unknown_event`, `deprecated_event`, `unknown_field`, `missing_required_field`,
`value_not_allowed`, `dynamic_value`, `too_dynamic`, `policy_violation`,
`oversize_value` and `no_verdict`, and, with a
[`lint:` section](../integrate/tripl-check.md#lint) in the check config,
`name_characters`, `name_pattern` and `duplicate_constant`.

A comment at the call, `// tripl-check-ignore[unknown_event] -- <reason>`,
suppresses one finding: it no longer fails the run. A `policy_violation` is
listed with the rule it breaks, `policy_violation@naming.event`, and a marker
that names it that way waives that rule only. The text listing counts a suppressed finding
in the summary (`; 1 finding suppressed`) instead of listing it; the JSON, SARIF,
Code Quality and JUnit reports keep it, marked as suppressed with its reason. A
marker without a reason suppresses nothing. A malformed marker and an unused
one get a `Suppression ignored:` or `Unused suppression:` line after the summary
(in SARIF and Code Quality, rules `invalid_suppression` and `unused_suppression`)
and do not fail the run unless `--strict-suppressions` asks them to. Then a
last line says how many do, and the Markdown summary names them:

```text
Unused suppression: Sources/Old.swift:2 tripl-check-ignore[unknown_event] matched no finding.
1 suppression marker fails the run (--strict-suppressions).
```

SARIF, Code Quality and JUnit are the same with and without
`--strict-suppressions`: they list the marker as before. See
[Suppress a finding](../integrate/tripl-check.md#suppress).

When the run asked for a plan branch and did not read an open one, one line
after the summary says what it read instead. Under `--branch-if-exists` (or
`TRIPL_PLAN_BRANCH`, or `branch_if_exists`):

```text
Plan branch checkout-v2 not found: used the main plan.
Plan branch checkout-v2 is merged: used the main plan.
```

Under `--branch` (or `branch`) on a merged or closed branch:

```text
Warning: plan branch checkout-v2 is merged, so this run read its frozen copy, not the main plan. Name no branch to read main, or use --branch-if-exists.
```

With a [plan branch pattern](../integrate/tripl-check.md#plan-branch-pattern)
there is always a line, saying what the pattern found and what the run read:

```text
Plan branch pattern [A-Z]+-[0-9]+ found ABC-123 in feature/ABC-123_new-paywall: used plan branch ABC-123.
Plan branch pattern [A-Z]+-[0-9]+ found ABC-123 in feature/ABC-123_new-paywall: plan branch ABC-123 not found, used the main plan.
Plan branch pattern [A-Z]+-[0-9]+ matched nothing in feature/login: used the main plan.
```

None of them changes the exit code. With `--format json` (or another machine
format on stdout) the line goes to stderr, and the document carries the same
fact as [`plan_branch`](#check-document).

An open plan branch is checked as it will be once merged into main as main is
now ([A branch is checked merged with main](../integrate/tripl-check.md#plan-branch-merged)).
The run says so when main changed since the branch opened, lists the fields
both sides changed (the first 10 that can change a verdict), and says why when
the branch was checked as it stands instead:

```text
Plan branch checkout-v2: checked as it will be once merged into main (main changed since the branch opened).
Plan branch checkout-v2 and main both changed 1 field since the branch opened, all read by this check, which used the branch's version unless a choice is stored on the branch; settle them in "Update from main" before the branch merges:
  - variable item_kind: allowed_values
Plan branch checkout-v2 was checked as it stands, not merged with main: it has no record of the main it was opened from.
Plan branch checkout-v2 is behind main, and this instance cannot check a branch merged with main: what main gained since the branch opened can show up here as errors. "Update from main" on the branch fixes that, or upgrade the instance.
```

The last is an instance older than the merge; the run then reads the branch's
diff once (`GET /projects/{slug}/branches/{id}/diff`) to learn whether main
moved. These lines never change the exit code either; the Markdown summary
carries them, and the JSON document has them as
[`plan_branch.merged_with_main`](#check-document).

With `--new-from-rev` or `--new-from-patch`, the listing shows only the calls
the change made new or changed and anything that fails the run; a `Gate:` line
after the summary counts the rest, a `Plan branch …:` line follows under
`--branch`, and a marker problem is listed only in a file the change touched:

```text
Gate: changes since 1a2b3c4d5e6f (5 files, 3 call sites new or changed). 1 call site fails the run; 41 errors and 12 warnings are not new in this change.
```

The gate changes the exit code, this listing and the gate fields of JSON and
SARIF. Code Quality and JUnit are the same with and without it: GitLab works out
what a merge request adds by comparing them with the default branch's, so under
a gate JUnit can show more failed cases than the exit code counts.

With `--baseline` (or `--write-baseline`), a call whose listed findings the
baseline all holds, and that does not fail the run, is counted on a
`Baseline:` line instead of listed, a listed finding the baseline holds ends
in `(in the baseline)`, and the findings it holds that this run did not have
are counted on a second line (or the prune is reported). Code Quality and
JUnit are again the same with and without it:

```text
Baseline: .tripl/check-baseline.json (57 findings in 41 entries). 1 call site fails the run; 38 errors and 4 warnings are in the baseline.
Baseline: 3 findings it holds were not seen in this run; --prune-baseline drops them.
```

**Exit codes.** 0 when there is no error (and, with `--strict`, no warning)
that a `tripl-check-ignore` marker does not suppress and that, under
`--new-from-rev` or `--new-from-patch`, is new in the change and, with
`--baseline`, is not in the baseline, and, with `--strict-suppressions`, no
marker that fails the run. 1 when there is
at least one, or when the instance refused a request. 2 on a
configuration or usage error, including a configuration that matches no call,
a change the gate cannot read: no git, not a repository, a `REF` that is
not in the clone, a repository git refuses as owned by another user, a git
call over 60 seconds, or a patch that cannot be read, holds no diff or is
not in git's format, and a baseline it cannot use: a `--baseline` file that
is missing, not a baseline, of another version or `fingerprint_key`, or
another project's or mode's, or baseline flags that conflict. All of them
happen before any request. `--write-baseline` exits 0 once it wrote the file,
unless an item got no verdict.
4 when the instance was unavailable, so nothing was checked. `--list` exits 0
whenever the scan ran, whatever it found, and 2 for a configuration error or a
flag it refuses. A reader that closes the pipe early, or a closed stdout or
stderr, does not fail it, and under `--json` neither does a stderr it cannot
write: the document still reaches stdout. A stdout it cannot write (a full
disk, `> /dev/full`) is exit 1, with one line on stderr, for `tripl check` and
`--list` alike; `tripl check` then leaves no report. See [Exit codes](#exit-codes).

### List what the scan reads {#tripl-check-list}

`tripl check --list` scans exactly as `tripl check` does and shows what it
found. It needs no URL and no key, and sends nothing:

```bash
tripl check --list                         # what each matched call reads, and why a value is not read
tripl check --list --json > list.json      # the same as one JSON document
tripl check --print-preset segment_track   # a preset's call specs as YAML, to start your own from
```

```text
tripl check --list - /home/me/shop/.tripl/check.yml, root /home/me/shop (nothing is sent)

app/Tracking.kt:10:9  event  analytics.logEvent  name=? properties=?
    name: parameter event of track (line 9)
    properties: parameter params of track (line 9)
app/checkout/CheckoutScreen.kt:6:9  event  analytics.logEvent  name=checkout_started properties={step=?, cart=main}
    tripl-check-ignore[unknown_field:cart] -- the plan gains cart next release (line 5)
app/checkout/CheckoutScreen.kt:11:9  event  analytics.logEvent  name=promo_${promo}_shown
app/checkout/CheckoutScreen.kt:15:9  event  analytics.logEvent  name=?
    name: action.event: property of parameter action of onAction (line 14)

4 call sites in 2 files: 2 fully read; 2 not sent (no name or field read); 0 sent with a value not read.
Values not read: name 2, properties 1.
Read per event type: event: name 4, properties 2.

Why (call sites, per target):
  name        parameter           1  a parameter of the function the call sits in: the value comes from its callers; add a call spec for that function
  name        parameter_property  1  a property of such a parameter: the value is set where that object is built; configure that, not the function's callers
  properties  parameter           1  a parameter of the function the call sits in: the value comes from its callers; add a call spec for that function

Functions that forward their own parameter into a tracking call (add a call spec for each, so their calls are read):
  track  app/Tracking.kt:9  forwards event (#0) to name, params (#1) to properties  1 call named track elsewhere, none matched (first app/checkout/CheckoutScreen.kt:7)

Suppression markers: 1 read, covering 1 call site.

Calls that look like tracking but match no call spec:
  1  relay  constant  app/checkout/CheckoutScreen.kt:19:9  relay(Events.CHECKOUT_STARTED)
  1  track  name      app/checkout/CheckoutScreen.kt:7:9   tracking.track("checkout_viewed", emptyMap())
```

Each matched call gets one line: its location, event type and callee, then
what the scan read per target, named as a call spec names it (a field called
`name` is `field:name`). `?` is a value it did not read, `a|b` a choice (at
most 5 are shown), and `{key=value}` a dictionary, where `null` is an entry
given as nothing. Under a call with a value not read, one indented line per
reason says why, and `not mapped:` names the arguments the call spec maps to no
target (a label, or `#2` for the third argument). An `object_arg:` argument
that is not a literal is named on the `not passed` line
(`name: not passed, object argument evt is not a literal`), followed by where
it comes from when the function around the call says so
(`: parameter evt of send (line 1)`, a property of a parameter, or a local).
The JSON has it as `read.object_argument`, also on a call whose name is read.
A function that passes its own parameter on as the object argument is listed
with the functions that forward a parameter, as
`forwards evt (#0) as the object argument`. When its callers may write a
label before that argument (always in Swift unless it is declared `_`, by
choice in Kotlin), the row adds
`(object_arg does not read an argument labelled evt)`: `object_arg:` reads an
argument by position, and only one written without a label. A `?` inside
`{…}` is a dictionary entry the scan did not read, and it gets no line: its
reason is only in the JSON, under the dictionary's `entries`
(`read.properties.entries.<key>.reason`). The tally
counts the top-level values only (the name, each field, the properties as a
whole), so the `checkout_started` call above is fully read. An expression is
cut at 60 characters (`EXPRESSION_MAX`), and an example of a call that looks
like tracking at 80 (`EXAMPLE_MAX`), each ending in `...`.

When the scan read a [`tripl-check-ignore` marker](../integrate/tripl-check.md#suppress),
each call a valid one covers gets a line that starts with the marker,
`tripl-check-ignore[<codes>] -- <reason> (line <n>)`, whether the call is fully read or not, and a
`Suppression markers:` line after the summary counts the markers and the call
sites they cover. Under it, a malformed marker gets the `Suppression ignored:`
line `tripl check` prints, and a valid marker that covers no matched call gets
`Suppression on no matched call: <path>:<line> tripl-check-ignore[<codes>].`
`--list` asks for no verdicts, so it cannot tell whether a marker on a call
waives a finding: `Unused suppression:` is only in `tripl check`. A repository
with no marker prints none of these lines.

The text shows every call that passes an event-name constant (signal
`constant`) and the 10 other most frequent groups; `--json` lists them all. The
reason codes are in the [`check --list` document](#check---list-document), and
what to do about each is in the guide's
[List what the scan reads](../integrate/tripl-check.md#list).

With no check configuration found (no `.tripl/check.yml` up to the repository
root and no `--check-config`), `--list` scans the whole git repository it runs
in, every file in a supported language outside the built-in excludes and
hidden directories (`.venv`, `.gradle`, `.next`), and lists the calls that
look like tracking: a place to start the configuration. Nothing matches there,
so the markers are only counted and the malformed ones listed. It reads at most 20000 source
files (`MAX_DISCOVERY_FILES`) and says so when it stops there. Outside a git
repository it is exit 2.

When the check configuration has a [`lint:` section](../integrate/tripl-check.md#lint),
each lint finding gets an indented line under its call, written the way
`tripl check` writes a finding, and the tally gets a `Lint` line. Here two
buttons log one event through two constants, and a third name has a Cyrillic
`е` (shown as `\u0435`) and its properties a typographic apostrophe:

```text
tripl check --list - /home/me/shop/.tripl/check.yml, root /home/me/shop (nothing is sent)

app/Settings.kt:10:9  event  analytics.logEvent  name=save_tap
    warning  duplicate_constant: the event name is read from Events.SAVE_TAP = 'save_tap', the same value as Events.SHARE_TAP of Events; one of them probably names the wrong event
app/Settings.kt:14:9  event  analytics.logEvent  name=save_tap
    warning  duplicate_constant: the event name is read from Events.SHARE_TAP = 'save_tap', the same value as Events.SAVE_TAP of Events; one of them probably names the wrong event
app/Settings.kt:18:9  event  analytics.logEvent  name=sеttings_opened properties={from=Menu, it’s=x}
    warning  name_characters: the event name 's\u0435ttings_opened' has a non-ASCII character U+0435 CYRILLIC SMALL LETTER IE
    warning  name_pattern: the event name 's\u0435ttings_opened' does not match name_pattern '[a-z][a-z0-9_]*'
    warning  name_characters [it’s]: the property key 'it\u2019s' has a non-ASCII character U+2019 RIGHT SINGLE QUOTATION MARK

3 call sites in 1 file: 3 fully read; 0 not sent (no name or field read); 0 sent with a value not read.
Read per event type: event: name 3, properties 1.
Lint, call sites per code: duplicate_constant 2, name_characters 1, name_pattern 1.

Calls that look like tracking but match no call spec: none.
```

With no finding the line reads `Lint: no findings.` `--list` still exits 0
with lint findings, and it reads no `tripl-check-ignore` marker, so it shows a
finding a marker suppresses too. Without a `lint:` section there is no `Lint`
line; discovery mode (no check configuration) never lints.

### Plan coverage {#tripl-check-coverage}

`tripl check` reports the calls that do not match the plan. `--coverage` adds
the opposite list to the same run: the events the plan expects in the code
that no scanned call sends.

```bash
tripl check --coverage
```

```text
3 call sites in 2 files: 2 ok, 0 warnings, 0 errors, 1 only known at runtime (listed with --strict).

Plan coverage (ready_for_dev, implemented, live): 5 planned events of the scanned event types, 2 found in code, 2 not found, 1 possibly sent by a call the scan did not read.

Not found in the scanned files:
  se  profile:open:*        live
  se  checkout:submit:card  ready_for_dev

Possibly sent: 1 call matches no event and could not be fully read (`tripl check --list` shows why):
  legacy  trial_started  implemented

Not scanned: 2 planned events of event types the check config has no calls for: screen (2).
```

Only events with status `ready_for_dev`, `implemented` or `live` are counted:
a draft is not expected in the code yet, and a deprecated or archived event is
expected to leave it. The events are read from the plan the check ran against,
`--branch` included. An event is found when a call of this run matched it.
Every other one is in exactly one of three groups:

| Group | Meaning | What to do |
|-------|---------|------------|
| Not found | No call matched the event, and every call of its event type that matched no event was fully read. | The scanned files do not send it. Implement it, widen `sources`, or change its status in the plan. |
| Possibly sent | A call of its event type matched no event and has a value the scan did not read, so that call may send this event. A call with a templated name (`promo_${id}_shown`) counts only for the events whose name it could spell; a call with an unread name or field counts for every event of its type. | Run [`tripl check --list`](#tripl-check-list) and add the call spec it suggests, so the value is read. |
| Not scanned | The event's type has no call spec in the check configuration. Counted per event type, not listed. | Add the event type to the configuration if this repository sends it. |

The report covers the files under `sources` only: an event sent from another
repository, or from a file a `sources` pattern leaves out, is listed as not
found. It never changes the exit code. In the JSON document it is the
[`coverage`](#check-document) key; the other formats do not carry it.

### In CI {#tripl-check-in-ci}

In GitLab, write the two reports every tier shows on a merge request:

```yaml
image: ghcr.io/tripl-io/tripl-cli:X.Y.Z
script:
  - tripl check --report codequality=gl-code-quality-report.json --report junit=tripl-check.xml
artifacts:
  when: always
  reports:
    codequality: gl-code-quality-report.json
    junit: tripl-check.xml
```

In GitHub Actions, write SARIF for code scanning:

```yaml
- name: Check tracking calls against the plan
  env:
    TRIPL_BASE_URL: https://tripl.example.com
    TRIPL_API_KEY: ${{ secrets.TRIPL_READ_ONLY_KEY }}
  run: uvx tripl@X.Y.Z check --report sarif=tripl-check.sarif

- name: Upload findings to code scanning
  if: always() && hashFiles('tripl-check.sarif') != ''
  uses: github/codeql-action/upload-sarif@v4
  with:
    sarif_file: tripl-check.sarif
    category: tripl-check
```

To fail a merge request only on what it adds, gate the run on its base commit
(the image ships git):

```yaml
script:
  - BASE="${CI_MERGE_REQUEST_TARGET_BRANCH_SHA:-$CI_MERGE_REQUEST_DIFF_BASE_SHA}"
  - '[ -z "$BASE" ] || git fetch --no-tags --depth=1 origin "$BASE"'
  - tripl check --new-from-rev "$BASE" --report codequality=gl-code-quality-report.json --report junit=tripl-check.xml
```

The complete jobs, with the variables, rules and permissions they need, the
gate for every CI, and the hookups for Jenkins, Azure Pipelines, Bitbucket,
CircleCI and TeamCity, are in
[Check tracking code in CI](../how-to/check-tracking-in-ci.md).

**After an upgrade.** A newer `tripl` may read calls an older one left
dynamic (a format, constants joined with `+`, an `if`, `when`, `switch`,
`?:` or `??` over constants, a conditional joined with `+` or passed to a
format, a local set to a constant, a `Bundle().apply { … }` argument, a
TypeScript method, arrow function or function with no return type), and
so report findings on code nobody changed. It may also leave dynamic a call
an older one read, when a newly found function of the same name returns
something else (a TypeScript method named like a `function`), and so stop
reporting its findings. The gate scans both sides of a
change with the same version, so it fails only on what the change adds. A
committed baseline written by the older version does not hold the new
findings, and its entries for calls read differently now are reported as not
seen: write it again, or prune it. See the guide's
[Formats and concatenations](../integrate/tripl-check.md#formats) and
[Enum sources](../integrate/tripl-check.md#enum-sources).

**Cost:** one request per 5,000 distinct calls or payloads, or per 1 MB of
them when that comes first, plus one to resolve
`--branch` or `--branch-if-exists` when you pass it. Under a gate with a plan
branch that was read, one more batch:
the unchanged calls that would fail, validated against main.

## `tripl codegen`

Generates typed tracking code from the plan: Swift, Kotlin and TypeScript
files whose enums and event types come from the plan's values, calling **your
own** tracking wrapper. What is generated for each event type (its style,
languages, transport and templates) is configured in a `codegen` block in the
same `.tripl/check.yml` that `tripl check` reads, and a top-level `codegen`
block sets the output directories, the default languages and the Kotlin
package. The [code generation guide](../integrate/codegen.md) covers the
styles, the configuration, the generated code and custom templates. The
generated shapes are the industry-standard ones and have no switches; a team
whose code has another shape builds it with its own templates, `vars` and
extra `files` (see
[Building your own shape](../integrate/codegen.md#own-shape)).

```
usage: tripl codegen [-h] [--url URL] [--api-key KEY] [--config PATH]
                     [--lang LANG] [--out DIR] [--check-config PATH]
                     [--project SLUG] [--branch REF] [--branch-if-exists REF]
                     [--plan-branch-pattern REGEX] [--model FILE] [--check]
                     [--json] [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--lang LANG` | Only this language: `swift`, `kotlin` or `ts`. Repeat it for more than one. Default: each event type's own `languages` (the top-level `codegen.languages`, else all three). |
| `--out DIR` | Write into DIR instead of the `codegen.out` directories. DIR itself when the run writes one language, `DIR/<lang>` when it writes several. Created when missing. Without `--out` and without `codegen.out`, the run is a configuration error. |
| `--check-config PATH` | The configuration to read, as for [`tripl check`](#tripl-check). Default: the nearest `.tripl/check.yml` (or `.yaml`, or `.json`) at or above the current directory, up to the repository root. Only event types with a `codegen` block are generated. |
| `--project SLUG` | The project to read the plan from. Overrides `project` in the configuration. One of the two is required; an empty or blank one is refused (exit 2). |
| `--branch REF` | Generate from a plan branch instead of the live main plan. Name or id, matched exactly, like [`tripl plan --branch`](#the---branch-flag). Overrides `branch` in the configuration. Not allowed with `--model`. An open branch is read merged with current main, as `tripl check` reads it ([below](#tripl-codegen-merged)), the request then waiting at least 60 seconds. A merged or closed branch is still read, from the copy it held when it ended, with a `Warning:` line. |
| `--branch-if-exists REF` | Generate from the plan branch `REF` while it exists and is open, and from the live main plan when no branch has that name or id, or the branch is merged or closed; the run then prints `Plan branch REF not found: used the main plan.` (or `is merged`, `is closed`). The same flag as on [`tripl check`](#tripl-check), with the same `TRIPL_PLAN_BRANCH` variable and `branch_if_exists` configuration key. `--json` carries `plan_branch`, the object [the check document](#check-document) has. Not allowed with `--branch` or `--model`. An empty `REF` names no branch, as an empty `TRIPL_PLAN_BRANCH` does: it is what `--branch-if-exists "$VARIABLE"` passes when the pipeline did not set the variable. |
| `--plan-branch-pattern REGEX` | The plan branch name inside the `--branch-if-exists` name, as on [`tripl check`](#tripl-check), with the same `TRIPL_PLAN_BRANCH_PATTERN` variable and `plan_branch_pattern` configuration key. Not allowed with `--branch` or `--model`. |
| `--model FILE` | Read a saved `codegen_model` export (from [`tripl export --format codegen_model`](#tripl-export)) instead of asking the instance. No request is sent, and the header line reads `offline (from --model)`. |
| `--check` | Write nothing. Render every file, compare it with what is on disk, and exit 1 when any file is missing, differs or is stale, naming each one. For CI. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**Read-only. A `tk_r_` key is enough.** It reads
[`GET /projects/{slug}/plan/export?format=codegen_model`](../integrate/agent-api-guide.md#plan-export)
once and renders everything locally. It writes one file per event type and
language, named after the event type's namespace (`AppEvents.swift`,
`AppEvents.kt`, `appEvents.ts`), plus one shared file per language that
declares `TriplDestination`: `TriplTransport.swift`, `TriplTransport.kt` and
`triplTransport.ts`. Output is deterministic: the header names the project,
the branch and the plan's content hash, not its revision, and carries no
timestamp, so re-running against an unchanged plan rewrites nothing.

A write also removes **stale** files, ones an earlier run generated that this
run no longer produces. Only files whose header names the same project, in a
language this run writes into that directory, are ever removed; `--check`
reports them as `stale` instead.

```bash
tripl codegen                                        # write into the codegen.out directories
tripl codegen --check                                # CI: exit 1 when a file is out of date
tripl codegen --lang swift --out App/Generated       # one language, straight into App/Generated
tripl export --format codegen_model --out build      # save the plan once...
tripl codegen --model build/codegen_model.json       # ...and generate from it offline
```

The output of the first run on the CLI's test fixture (`cli/tests/codegen`,
with `codegen: {out: generated}` and `--model`):

```text
tripl codegen - offline (from --model)

  created    generated/kotlin/AppEvents.kt
  created    generated/kotlin/LegacyTracking.kt
  created    generated/kotlin/ScreenTracking.kt
  created    generated/kotlin/SdTracking.kt
  created    generated/kotlin/TriplTransport.kt
  created    generated/swift/AppEvents.swift
  created    generated/swift/LegacyTracking.swift
  created    generated/swift/ScreenTracking.swift
  created    generated/swift/SdTracking.swift
  created    generated/swift/TriplTransport.swift
  created    generated/ts/appEvents.ts
  created    generated/ts/legacyTracking.ts
  created    generated/ts/screenTracking.ts
  created    generated/ts/sdTracking.ts
  created    generated/ts/triplTransport.ts

15 files from the plan (revision 9b1f0c52-5d0e-4d6a-8a31-2f6c0e7d4a42 of main): 15 created, 0 changed, 0 unchanged, 0 stale removed.
```

Each file's status is `created`, `changed`, `unchanged` or `stale`. Under
`--check`, the last line says instead that the files are in sync with the
plan, or how many of them are out of date, with a reminder to run
`tripl codegen` and commit the result. The plan revision appears only in this
line and in the JSON document, never in the files.

With `--json`, the document carries `project`, `branch`, `revision`, `check`,
`exit_code` and `files`, one entry per file with `path`, `language`,
`event_type` (`null` for the shared transport file and for a stale file) and
`status`.

**Exit codes.** 0 when the files were written, or with `--check` when every
file matches. 1 with `--check` when a file is missing, differs or is stale, or
when the instance refused the request or a file could not be written. 2 on a
configuration or usage error, including no check configuration, no event type
with a `codegen` block, no output directory, `--model` with `--branch` or
`--branch-if-exists`, and those two flags together. 4
when the instance was unavailable, so nothing was written or compared. See
[Exit codes](#exit-codes).

**Cost:** one request, plus one to resolve `--branch` or `--branch-if-exists`
when you pass it. None with `--model`.

### A plan branch merged with main {#tripl-codegen-merged}

A plan branch is a copy of main from when it opened, so code generated from it
as it stands lacks what main gained since. An open plan branch, however it was
named (`--branch`, `--branch-if-exists`, `TRIPL_PLAN_BRANCH`, the
configuration), is therefore generated **merged with current main**, the plan
[`tripl check`](../integrate/tripl-check.md#plan-branch-merged) checks it
against: what the branch changed comes from the branch, everything else from
main as it is now. The instance merges it read-only; nothing is written to the
branch or to main. There is no flag to turn this off, as there is none on
`tripl check`; "Update from main" makes the branch itself level with main.

What the code is generated from is then the plan main will hold once the branch
merges, so `--check` stays green across the merge unless main changes in
between. It also turns red when main changes while the branch is open, even
outside the branch's own changes; regenerate and commit then.

The run says what happened, after the summary line:

```text
Plan branch checkout-v2: generated as it will be once merged into main (main changed since the branch opened).
Plan branch checkout-v2 and main both changed 1 field since the branch opened; this run generated the branch's version unless a choice is stored on the branch. Settle them in "Update from main" before the branch merges:
  - event checkout:tap:pay_button in se: description
```

Up to 10 such fields are listed. Nothing is printed when the branch is level
with main. When the instance cannot merge the branch (it has no base, or one
from before complete merge baselines, or main changed a row the branch holds
twice under one name), the branch is generated as it stands and a
`Plan branch NAME was generated as it stands, not merged with main: …` line
says why. An instance older than the merge also generates the branch as it
stands, and the run says `This instance cannot read plan branch NAME merged
with main, …`; the exit code is unchanged in every case. `--json` carries the
same in `plan_branch.merged_with_main`, the object
[the check document](#check-document) has there.

### In a GitHub Actions workflow {#tripl-codegen-in-github-actions}

```yaml
- name: Generated tracking code matches the plan
  env:
    TRIPL_BASE_URL: https://tripl.example.com
    TRIPL_API_KEY: ${{ secrets.TRIPL_READ_ONLY_KEY }}
  run: uvx tripl codegen --check
```

This checks every language in one step when the configuration sets
`codegen.out`. The guide has the [full workflow](../integrate/codegen.md#check-in-ci).

## `tripl export`

Exports the plan in one of two formats. `jsonschema` is a bundle of **JSON
Schema** (draft 2020-12) documents, one per live event, for validators and
generators outside tripl; it is the same bundle the **Export JSON Schema**
button on the **Plan history** page downloads. `codegen_model` is the plan as
[`tripl codegen`](#tripl-codegen) reads it, for `tripl codegen --model`
(offline generation, custom template development).

```
usage: tripl export [-h] [--url URL] [--api-key KEY] [--config PATH]
                    --format {jsonschema,codegen_model} [--out DIR]
                    [--check-config PATH] [--project SLUG] [--branch REF]
                    [--json] [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--format FORMAT` | `jsonschema` or `codegen_model`. Required, so that a future format is never picked by default. |
| `--out DIR` | Write into DIR (created when missing). Without it, the export is printed to stdout as JSON and nothing else is printed. |
| `--check-config PATH` | Read `project`, and `branch` or `branch_if_exists`, from this configuration. Default: the nearest `.tripl/check.yml` (or `.yaml`, or `.json`), as for [`tripl check`](#tripl-check). Optional: without one, pass `--project`. |
| `--project SLUG` | The project to export. Overrides `project` in the configuration. One of the two is required; an empty or blank one is refused (exit 2). |
| `--branch REF` | Export a plan branch instead of the live main plan. Name or id, matched exactly, like [`tripl plan --branch`](#the---branch-flag). Overrides `branch` and `branch_if_exists` in the configuration. An open branch is exported merged with current main, as [`tripl codegen`](#tripl-codegen-merged) reads it. A merged or closed branch is still read, from the copy it held when it ended, and a `Warning:` line on stderr says so. |
| `--json` | One JSON document on stdout, every human line on stderr. Needs `--out`, because without it stdout holds the export. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

**Read-only. A `tk_r_` key is enough.** It reads
[`GET /projects/{slug}/plan/export`](../integrate/agent-api-guide.md#plan-export)
once. With `--out DIR` it writes:

| Format | Files |
|--------|-------|
| `jsonschema` | `DIR/bundle.json`, the whole bundle as served less `merged_with_main`, and `DIR/<event type>/<identity>.schema.json`, one schema per event. |
| `codegen_model` | `DIR/codegen_model.json`. |

File names come from plan strings, so they are reduced to `[A-Za-z0-9._-]` and
can never leave DIR; two identities that reduce alike get `-2`, `-3`. An event
type whose name holds a `/` (`web/app`) gets one folder (`web_app`), found from
the schema's own `x-tripl.event_type`. JSON is
written with sorted keys and a trailing newline, so a committed export diffs
cleanly between revisions. A schema the `bundle.json` already in DIR placed
there and this export does not write, an event that left the plan, is removed
(and its event type's folder, once empty) when that `bundle.json` is of the same
plan branch (its `branch_id`); no other file in DIR is touched, and an export of
another project or branch into the same DIR removes nothing.
It then prints one line:
`Exported <N> event schemas of <project> (<branch>, revision <revision>) to <DIR>: <count> files.`
(`the codegen model` instead of the schema count for `codegen_model`), and
`Removed <n> schema file(s) of events no longer in the export.` when it removed any.
With `--json`, the document carries `project`, `branch`, `format`, `revision`,
`files` (the paths written), `schemas` (the number of event schemas, `0`
for `codegen_model`) and `merged_with_main` (what the instance did with an
open plan branch, as in [`tripl codegen`](#tripl-codegen-merged); `null` when
no plan branch was read).

`branch_if_exists` in the configuration means here what it means to
[`tripl check`](../integrate/tripl-check.md#plan-branch-ci): the plan branch is
exported while it exists and is open, and main otherwise, with a
`Plan branch NAME not found: used the main plan.` line (or `is merged`,
`is closed`). An open plan branch is exported merged with current main, with
the lines [`tripl codegen`](#tripl-codegen-merged) prints (`exported` for
`generated`). The instance's `merged_with_main` stays out of the export
written, to DIR or stdout: it names main's hash, which moves whenever main
does, so the same plan (the same `plan_hash`) is always written byte-identical.
It is in the `--json` document instead. These lines and the `Warning:` line go to stderr, with or
without `--out`, so stdout stays the export. `tripl export` has no
`--branch-if-exists` flag and does not read `TRIPL_PLAN_BRANCH`.

In a `jsonschema` export, archived events are left out and deprecated ones are
marked. Each schema has the event type's fields as properties, required fields
in `required`, the event's own values as `const`, enums from the field's
options or the property's allowed values, and `pattern`, `minimum` and
`maximum` from the field's contract. The
[API guide](../integrate/agent-api-guide.md#plan-export-jsonschema) has the
full mapping, and the [`codegen_model` format](../integrate/agent-api-guide.md#plan-export-codegen-model)
too.

```bash
tripl export --project shop --format jsonschema --out build/plan-schema
tripl export --project shop --branch checkout-redesign --format jsonschema --out build/plan-schema
tripl export --project shop --format codegen_model > codegen_model.json
```

**Exit codes.** 0 when the export was written or printed. 1 when the instance
refused the request or a file could not be written. 2 on a usage or
configuration error: a missing `--format`, `--json` without `--out`, no project
from either `--project` or the configuration, or a configuration that does not
parse. 4 when the instance was unavailable, so nothing was written. See
[Exit codes](#exit-codes).

**Cost:** one request, plus one to resolve the branch when a flag or the
configuration names one.

## `tripl docs`

Reads and syncs the **docs catalog**: Markdown notes for people and for AI
agents, such as warehouse gotchas, event query recipes and onboarding guides.
Notes live at two levels. **Project notes** belong to one project.
**Organization notes** belong to the project's organization and show up in every
project of it. `--scope` picks one: `project` or `organization`.

Each note is one Markdown file at a path such as `guides/setup.md`. Folders are
just the paths, so there are no empty folders. A note may start with YAML
frontmatter. The API reads `title`, `description`, `tags` and `audience`
(`human`, `agent` or `both`) from it. Any other key is kept as written, so an
agent skill's `SKILL.md` with `name` and `allowed-tools` round-trips unchanged.
The catalog is **not branch-aware**: every note has one version, and a
`[[event:NAME]]` link inside it resolves against the main plan.

```bash
tripl docs ls --project prod --audience agent
tripl docs cat guides/warehouse-gotchas.md --project prod
tripl docs pull ./notes --project prod
tripl docs push ./checkout-skill --project prod --keep-root
```

`ls`, `cat` and `pull` only read and need nothing but a `tk_r_` key. `push`
writes: it needs a `tk_w_` key backed by an editor or owner, and follows the
[write safety](#write-safety) rules. Organization notes use the same rule today.
The API will narrow organization writes to organization owners and admins once
organization membership exists.

Every verb sees what the key's user sees. A note that is not shared with that
user (see [Sharing](../use/docs-catalog.md#sharing)) is missing from `ls`,
`cat` and `pull`, and `cat` answers "not found" for it, exactly as for a note
that does not exist. With a key of an organization owner or admin, `cat` still
reads such a note by its path; that read is recorded in the audit log as
`doc.break_glass_read`, and the note never shows in `ls` or `pull`. `push` never changes a note's sharing: frontmatter carries
no visibility, and new notes get the default or their folder's setting.

The service's limits: a note is at most **256 KiB**, and one `push` carries at
most **2000 files** and **20 MiB** in total. `push` checks all three before it
sends anything.

Moving, renaming and deleting a single note, and a note's revision history,
stay in the app, where the diff and the **Restore** button are.

### `tripl docs ls`

```
usage: tripl docs ls [-h] [--url URL] [--api-key KEY] [--config PATH]
                     [--project SLUG] [--scope {project,organization,all}]
                     [--audience {human,agent,both}] [--json]
                     [--timeout SECONDS]
```

| Flag | Meaning |
|------|---------|
| `--project SLUG` | **Required**, exactly once. |
| `--scope SCOPE` | `project`, `organization` or `all`, default `all`. |
| `--audience AUDIENCE` | Keep notes written for this reader. A note marked `both` matches `human` and `agent`; `--audience both` keeps only those. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

```text
tripl docs ls - https://tripl.example.com (from $TRIPL_BASE_URL)

prod
  project       guides/warehouse-gotchas.md  both   r3  Warehouse gotchas
  organization  recipes/event-queries.md     agent  r1  Event query recipes

2 docs.
```

The columns are the scope, the path, the audience, the current revision and the
title. The `--json` document is the [`events` and `plan`](#events-and-plan-documents)
shape with `kind: "doc"`, and each item is the API's `DocSummary` as sent.

**Cost:** one request.

### `tripl docs cat`

```
usage: tripl docs cat [-h] [--url URL] [--api-key KEY] [--config PATH]
                      [--lang <code>] [--project SLUG]
                      [--scope {project,organization}] [--json]
                      [--timeout SECONDS]
                      <path>
```

| Flag | Meaning |
|------|---------|
| `<path>` | The note's path, e.g. `guides/setup.md`. |
| `--project SLUG` | **Required**, exactly once. |
| `--scope SCOPE` | `project` or `organization`, default `project`. |
| `--lang CODE` | A stored translation to print (e.g. `en`), or `original`. Without it, the project's language for agents when that translation is up to date, else the original. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

When the language printed is not the one asked for (no translation, one still
being made or failed, or one behind the original), a `note:` line on stderr
says so. See [Translations](../use/docs-catalog.md#translations).

Prints the note **exactly as stored**, frontmatter included, and nothing else on
stdout: no header and no added newline. `tripl docs cat x.md > x.md` therefore
round-trips. A link the API cannot resolve to exactly one target is reported on
stderr as `warning: broken link [[event:NAME]]` (or `ambiguous link`), and the
exit code stays 0. With `--json` the document has `kind: "doc_file"`, and its one
item is the API's `DocFileResponse`, with the parsed frontmatter and every link's
status.

**Cost:** one request.

### `tripl docs pull`

```
usage: tripl docs pull [-h] [--url URL] [--api-key KEY] [--config PATH]
                       [--project SLUG] [--scope {project,organization}]
                       [--force] [--json] [--timeout SECONDS]
                       <dir>
```

| Flag | Meaning |
|------|---------|
| `<dir>` | The folder to write into. Created when it does not exist. |
| `--project SLUG` | **Required**, exactly once. |
| `--scope SCOPE` | `project` or `organization`, default `project`. |
| `--force` | Write into a folder that is not empty. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. |

Exports one scope and writes each note to `<dir>/<path>` as raw UTF-8 bytes, so
the line endings the note was stored with survive. Three rules protect the
folder:

- **A non-empty folder needs `--force`.** That is checked before the export is
  requested, so the refusal is exit 2 and costs no request. With `--force`, the
  files the export carries are overwritten (or left alone when identical) and
  nothing else is touched.
- **No local file is ever deleted.** A note deleted in the app stays on disk
  until you remove it.
- **Every path is checked before the first write.** An absolute path, a `..`
  segment, a backslash, or a path that resolves outside `<dir>` through a
  symlinked folder refuses the whole pull with exit 1, and nothing is written.
  A symlink where a note would land is refused the same way.

The `--json` document has `kind: "pulled_file"`. Each item has `path`,
`local_path`, `size_bytes`, `sha256` and `action`: `written`, `overwritten` or
`unchanged`.

**Cost:** one request.

### `tripl docs push`

```
usage: tripl docs push [-h] [--url URL] [--api-key KEY] [--config PATH]
                       [--project SLUG] [--scope {project,organization}]
                       [--mirror] [--keep-root] [--dry-run] [--yes] [--json]
                       [--timeout SECONDS]
                       <dir>
```

| Flag | Meaning |
|------|---------|
| `<dir>` | The folder to upload. |
| `--project SLUG` | **Required**, exactly once. |
| `--scope SCOPE` | `project` or `organization`, default `project`. |
| `--mirror` | Also **delete** every note of the scope that the folder does not carry. On `organization` the API refuses it to every API key: only an organization owner or admin, signed in to the web app, can mirror organization notes. |
| `--keep-root` | Prefix every path with the folder's own name: `./checkout-skill` uploads `checkout-skill/SKILL.md` instead of `SKILL.md`. |
| `--dry-run` | Walk the folder and print the request, and send nothing. |
| `--yes` | Skip the preview and the question. Required when stdin is not a terminal. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--timeout SECONDS` | Per-request timeout, default `10.0`, range 0.1–600. Raise it for a large folder. |

Uploads every `*.md` under `<dir>` as **one import**. The walk does not follow
symlinks, and it skips anything that is not a note. A skipped file is listed with
its reason and never fails the push:

- files that are not `.md`, such as an agent skill's `scripts/` and `assets/`
- hidden files and directories, such as `.git` and `.DS_Store`
- symlinks

Notes at an existing path are updated. A note whose content is identical is left
alone and gets no new revision. A leading byte-order mark is dropped, because the
API reads frontmatter only when `---` is the very first byte.

`push` refuses with exit 2, before anything is sent, in these cases:

- a note is over 256 KiB or is not UTF-8 (every such file is named)
- the folder is over one import's limits
- the folder holds no `.md` file at all. Under `--mirror` that upload would
  delete every note of the scope.

**It asks first, and the question is not a guess.** On a terminal, `push` first
posts the same bundle with `dry_run=true`. That request changes nothing, and its
answer says how many notes would be created, updated, left unchanged and
deleted:

```text
preview: 1 created, 2 updated, 5 unchanged, 0 deleted.
  created  references/events.md
  updated  SKILL.md
  updated  references/warehouse.md
Push 8 Markdown files from ./checkout-skill into the project notes of prod? 1 created, 2 updated, 5 unchanged, 0 deleted. [y/N]
```

Declining there exits 1 with `tripl: aborted. Nothing was changed.` With
`--yes`, there is no preview and no question, and exactly one request goes out.
If the API refuses a note (invalid frontmatter, a path it will not take), the
whole import is refused, **nothing is changed**, and the command exits 1 with
the API's list of errors.

The `--json` document is the [mutation document](#mutation-documents) with
`action` set to the mode, `merge` or `mirror`, and `result` set to the API's
import result. Its `request.body.files` lists each file's `path` and
`size_bytes` rather than its content, so a twenty-megabyte upload is not
repeated in your terminal.

**Cost:** one request with `--yes`, and two on a terminal (the preview, then the
import).

## `tripl install`

Every command above needs an instance to talk to. This is the one that **makes
one**. It is the executable form of
[Self-hosting & Deployment](./deployment.md#install-with-the-cli) — same compose
file, same variables, same `pull` and `up -d` — with the secret generation and
the file permissions done for you instead of copied out of a code block.

```
usage: tripl install [-h] [--url URL] [--api-key KEY] [--config PATH]
                     --app-url URL [--dir PATH] [--version TAG]
                     [--edition {community,enterprise}]
                     [--telemetry | --no-telemetry] [--wait SECONDS]
                     [--no-start] [--force] [--dry-run] [--yes] [--json]
```

| Flag | Meaning |
|------|---------|
| `--app-url URL` | **Required, no default.** The public origin of the instance you are creating, e.g. `https://tripl.example.com`. Becomes `APP_BASE_URL`, which drives CORS and cookies. A trailing `/` or a pasted `/api/v1` is trimmed. |
| `--dir PATH` | Where the stack lives. Default `./tripl`; always **reported absolute**, whatever you typed. |
| `--version TAG` | Image tag to pin in `.env`. Default `latest`. Must look like a Docker tag — a letter, digit or underscore followed by up to 127 of `[A-Za-z0-9._-]`. |
| `--edition NAME` | Which image `.env` pins as `TRIPL_IMAGE`: `community` (the default, `ghcr.io/tripl-io/tripl`) or `enterprise` (`ghcr.io/tripl-io/tripl-enterprise`). The Enterprise image is private, so run `docker login ghcr.io` with the credentials that come with your subscription before `install` pulls it; `install` prints that reminder and holds no credentials itself. Like `--version`, it does not change an existing `.env`. |
| `--telemetry`, `--no-telemetry` | Anonymous usage telemetry — one small ping a day, no names, emails, hosts or data ([what it holds](./telemetry.md)). Without either flag the new `.env` leaves `TELEMETRY_ENABLED` commented out, so the edition's default applies: **on in Community**, off in Enterprise; `install` then says on stderr that it is on and how to turn it off. Either flag writes `TELEMETRY_ENABLED=true` or `false` instead. Asked once, here: like `--version`, it does not change an existing `.env`; edit that file to change your mind. |
| `--wait SECONDS` | How long to poll `/health` before giving up. Default `300`, range `0`–`3600`. **`0` skips waiting entirely** — it does not mean "probe once". |
| `--no-start` | Write the files and run nothing. Also skips the Docker probe, so it works on a machine with no Docker at all. |
| `--force` | Replace a `compose.yaml` or `rabbitmq.conf` that differs from the packaged one. **Never reaches `.env`.** |
| `--dry-run` | Print the plan; write nothing, run nothing. |
| `--yes` | Skip the confirmation prompt. Required when stdin is not a terminal *and* a prompt would be asked — see [when it asks](#install-only-asks-in-one-case). |
| `--json` | One JSON document on stdout, every human line on stderr. |

:::info Needs a `tripl` CLI newer than 0.3.1
Four things on this page are not in the 0.3.1 release on PyPI yet:
`--no-telemetry` (0.3.1 has `--telemetry` only, and writes
`TELEMETRY_ENABLED=false` without it), the version the `latest` reminder
suggests, the advice a re-run prints when its `--version` was
[not applied](#re-running-is-the-supported-way-to-converge), and
[removing a fresh `.env` after a failed pull](#when-the-pull-fails-on-a-first-install).
`uvx tripl --version` prints the version you have.
:::

:::note `--url` and `--api-key` are inherited, and refused
Both appear in the usage line because every subcommand shares one parent parser.
Passing either **explicitly** to `install` or `upgrade` is **exit 2**, with a
message naming `--app-url` instead. These commands act on a directory; a
connection flag that was silently ignored is how an operator provisions the wrong
box and finds out later.
:::

```bash
tripl install --app-url https://tripl.example.com --version X.Y.Z --dir /srv/tripl
```

`X.Y.Z` is a released version from the
[GitHub releases page](https://github.com/tripl-io/tripl/releases). The image and
this CLI are released together under one number.

`--dry-run` prints exactly what a real run would do, and is worth typing first.
Here without `--version`, so the plan shows the `latest` default:

```bash
tripl install --app-url https://tripl.example.com --dir /srv/tripl --dry-run
```

```text
tripl install - /srv/tripl

app url  https://tripl.example.com
image    ghcr.io/tripl-io/tripl:latest

files
  compose.yaml                  create  0644
  infra/rabbitmq/rabbitmq.conf  create  0644
  .env                          create  0600
  generated into .env, values never printed: ENCRYPTION_KEY, SECRET_KEY, POSTGRES_PASSWORD, RABBITMQ_PASSWORD

commands
  + cd /srv/tripl && docker compose pull
  + cd /srv/tripl && docker compose up -d
  then poll https://tripl.example.com/health for up to 300s

dry run: nothing was written and nothing was run.
```

That is stdout in full. Two more lines can land on **stderr**, and both are
warnings rather than refusals, because only you know whether they apply:

- Leaving `--version` at `latest` prints a reminder to pin a released tag in
  production, since `latest` follows every release and a re-run would move you.
  It suggests `--version` with this CLI's own version, which names a published
  image (a CLI run from an unreleased source tree suggests `X.Y.Z` instead).
- An `http://` `--app-url` prints a warning that the stack forces
  `SESSION_COOKIE_SECURE=true`, so a browser will not store the session cookie
  over plain HTTP — Safari refuses it even on `localhost` — and nobody will stay
  signed in. Legitimate if you terminate TLS elsewhere; otherwise re-run with an
  `https` URL.

The two `+ cd ... && docker compose ...` lines are printed before each command
runs, in a real run too. They are shell-quoted, so they are safe to paste — that
is the point of printing them.

### What it writes

Three files, and only three.

| Path (under `--dir`) | Mode | Contents |
|----------------------|------|----------|
| `compose.yaml` | `0644` | A **verbatim copy** of the production compose file this repository deploys, minus one block — see below. |
| `infra/rabbitmq/rabbitmq.conf` | `0644` | A verbatim copy. Not optional: `compose.yaml` bind-mounts it, and Docker's answer to a missing bind-mount source is to create a *directory* there, after which RabbitMQ fails to start with an error naming neither tripl nor the mount. |
| `.env` | `0600` | Generated. The only file that holds secrets. |

There is deliberately **no data directory**. PostgreSQL lives in the named volume
`pgdata18` and uploaded event photos in the named volume `photos`, so backing up
`--dir` backs up your configuration and **none of your data**.

Each file gets one of five actions, and the same five words appear in the human
table and in the `--json` document:

| Action | Meaning |
|--------|---------|
| `create` | It did not exist. Created with the mode above. |
| `unchanged` | It exists and is byte-identical to the packaged copy. Nothing is opened. |
| `kept` | It exists and **differs**. Yours is kept; the table says so. `--force` turns this into `replace` — for `compose.yaml` and `rabbitmq.conf` only. |
| `replace` | Written beside the target and renamed over it, so a reader never sees a half-written file. |
| `append` | `.env` only. New keys are appended under a dated comment; **nothing already in the file is changed**. |

The packaged `compose.yaml` differs from the repository's in exactly one way: the
`mcp` service's `build:` block is removed, because a fresh host has no source
tree and modern compose *builds* when an image is absent locally. `--profile mcp`
therefore pulls the published `tripl-mcp` image rather than trying to build it. A
contract test asserts the rest is byte-identical, so the file you get is the file
this project deploys.

### The generated `.env`

```text
# tripl instance configuration, generated by `tripl install` on 2026-08-01T09:00:00Z.
#
# Docker Compose reads this file to INTERPOLATE compose.yaml. The containers receive
# only the variables compose.yaml lists in its environment map, so a variable added
# here that compose.yaml does not mention reaches nothing. Every tunable is listed at
# https://docs.tripl.io/run/configuration
#
# This file holds live secrets: mode 600, and it must stay out of version control.
# Back up ENCRYPTION_KEY separately from the database - warehouse and alert-
# destination credentials are encrypted with it and cannot be recovered without it.

# Public origin of this instance. Drives CORS, and must be the exact origin a browser
# reaches. The stack forces SESSION_COOKIE_SECURE=true, so this should be https.
APP_BASE_URL=https://tripl.example.com

# Released image and tag. `tripl upgrade --to X.Y.Z` moves the tag.
TRIPL_IMAGE=ghcr.io/tripl-io/tripl
TRIPL_VERSION=X.Y.Z

# Generated secrets - do not edit by hand.
# ENCRYPTION_KEY is a Fernet key: 32 random bytes, url-safe base64.
ENCRYPTION_KEY=...
SECRET_KEY=...
POSTGRES_PASSWORD=...
RABBITMQ_PASSWORD=...
```

Eight variables, and that is the whole file. It is **not** a copy of
`.env.example`, which is the backend *development* template and is full of
`localhost` URLs and keys `compose.yaml` never reads.

| Variable | How it is produced |
|----------|--------------------|
| `APP_BASE_URL` | Your `--app-url`, normalised. |
| `TRIPL_IMAGE` | `ghcr.io/tripl-io/tripl`, or `ghcr.io/tripl-io/tripl-enterprise` with `--edition enterprise`. |
| `TRIPL_VERSION` | Your `--version`, default `latest`. |
| `ENCRYPTION_KEY` | 32 random bytes, url-safe base64 — 44 characters. This is exactly what a **Fernet** key is, which is what the backend builds from it at startup. |
| `SECRET_KEY` | `secrets.token_urlsafe(48)` — 64 url-safe characters. |
| `POSTGRES_PASSWORD` | `secrets.token_hex(24)` — 48 hex characters. |
| `RABBITMQ_PASSWORD` | `secrets.token_hex(24)` — 48 hex characters. |
| `TELEMETRY_ENABLED` | Commented out (the edition's default), or `true` / `false` with `--telemetry` / `--no-telemetry` ([telemetry](./telemetry.md)). |

The two passwords are **hex on purpose**, not for looks. `compose.yaml` builds
`postgresql+asyncpg://tripl:${POSTGRES_PASSWORD}@postgres:5432/tripl` by plain
string interpolation, so a base64 password containing `/`, `+`, `@` or `:`
corrupts the URL into something that fails to connect with an error naming
neither the password nor the encoding. Hex has no such character. Neither
password can come out as `tripl` or `guest`, the dev defaults the backend's
`assert_production_ready()` refuses outright.

:::danger No generated value is ever printed, and you should keep it that way
The plan, the human output and the `--json` document name the **keys**
(`secrets_generated`) and never the values. A secret printed to a terminal is a
secret in a scrollback buffer, in a `tee` log, and in whatever gets pasted into a
ticket. If you need to read one, read the `0600` file.

`ENCRYPTION_KEY` is the irreplaceable one, and backing it up is a deployment
step rather than a CLI one:
[treat ENCRYPTION_KEY as irreplaceable](./deployment.md#the-variables-the-stack-needs).
:::

### Four rules about writing

1. **`.env` is never overwritten.** It is created, or appended to with your
   confirmation, or left alone. `--force` does not reach it and there is no flag
   that does.
2. **`.env` and `.env.bak.*` are created at `0600` by the `open` call itself**,
   never opened and then `chmod`-ed — that would leave a window, however short,
   in which the database password and `SECRET_KEY` were world-readable. If an
   *existing* `.env` is readable by other users, you get a warning on stderr and
   a `chmod 600` to run; the CLI will not change the mode of a file it did not
   create.
3. **A `compose.yaml` that differs from ours is yours.** It is reported and kept.
4. **The version pin is rewritten by copy-then-replace**, preserving every other
   byte: comments, blank lines, key order and the trailing newline.

`install` also **refuses to run against a tripl source checkout** — a directory
containing `.git` or `backend/src/tripl` — because it writes its own
`compose.yaml` and would land next to the real one. That is exit 2, and the fix
is one `--dir`.

### `install` only asks in one case

A fresh install **does not prompt**. The single confirmation is for an existing
`.env` that is missing some required keys: it names them, says nothing already in
the file will change, and appends under a dated comment. That is where `--yes`
matters — and where a non-TTY without `--yes` is exit 2, as everywhere else in
this CLI.

Consequence worth knowing for a provisioning script: `tripl install` in a
pipeline needs `--yes` **only** if it might meet a half-written `.env`. Pass it
anyway; the alternative is a job that works until the day it does not.

### Re-running is the supported way to converge

`install` is idempotent, not one-shot. A second run against the same directory
reports `unchanged` / `kept` for the files, leaves `.env` alone, and **still runs
`pull` and `up -d`**, because "make the running stack match what is on disk" is
the useful meaning of a re-run.

Leaving `.env` alone includes its `TRIPL_VERSION`. A re-run whose `--version`
differs from the pin warns on stderr that the requested tag was **not** applied,
and says what to do instead, in the same order [`tripl upgrade`](#tripl-upgrade)
judges a move:

- a newer `X.Y.Z` gets `tripl upgrade --to X.Y.Z --dir <dir>`;
- a pair that cannot be ordered (a kept `latest`, say) gets the same command
  plus `--allow-unordered-tag`;
- an older tag gets no upgrade command, because `upgrade` refuses a downgrade:
  if the stack has never started, edit `TRIPL_VERSION` in `.env` by hand;
  otherwise restoring a backup is the way back.

### When the pull fails on a first install

A run that **created** `.env` and then failed at `docker compose pull` (a tag
that was never published answers *manifest unknown*) never reached `up -d`, so
nothing has read the database password or the keys it generated. `install`
therefore removes that `.env` again, says so, and exits **1**; re-running with a
corrected `--version` starts clean. In the `--json` document the `.env` entry of
`files` carries the note `removed: the pull failed before anything read it`.

That is the only time `install` deletes a `.env`. One that existed before the
run is never removed, and nothing is removed once `up -d` has run: by then
PostgreSQL may have initialised its volume with the generated password, and the
file is its only copy.

### What actually runs, and where its output goes

```text
+ cd /srv/tripl && docker compose pull
+ cd /srv/tripl && docker compose up -d
```

No `-f compose.yaml` and no `--project-directory`, on purpose: that is compose
invoked exactly the way you would [by hand](./deployment.md#bring-it-up), and
that page gives the reasons.

Before writing anything, `install` checks for `docker` on `PATH`, then for
`docker compose version`, then for a reachable daemon, and stops at the first
failure with the daemon's **own stderr** echoed under a `docker:` prefix. A
legacy `docker-compose` v1 binary is *detected and named* in the error but never
used: the compose file relies on `depends_on.condition`, which v1 ignores, so the
schema migration would race the app instead of gating it. All three checks are
skipped under `--no-start`.

:::warning compose's output is inherited, never captured
`pull` and `up -d` write straight to your terminal — layer progress, and the one
line that names a failing service. Nothing wraps them. The cost is that their
output **cannot** appear in the `--json` document, which carries the `argv`, the
`cwd`, the env overlay and the `returncode` of each command instead. If you need
the text, it is in your terminal or in the `docker compose logs` the failure
message points you at.

When your stdout or stderr is a pipe whose reader has already gone (`tripl
install | head -1`), compose gets the null device for that stream instead, so
it does not die on its first write and stop the deployment. A reader that goes
away while compose is running is not covered: compose then fails on its next
write, and the run stops as for any other failed command.
:::

### Waiting for `/health`

`docker compose up -d` returns as soon as the containers are *created*, which on
a first run is a minute or more before the app answers: the `migrate` one-shot
still has to apply every Alembic revision. So `install` polls
`<--app-url>/health` **every 5 seconds** until it answers or `--wait` runs out.

:::warning It polls the public URL, so TLS has to be there already
The poll goes to the origin you passed as `--app-url` — not to
`http://localhost:8000`. If your reverse proxy is not in front of port `8000`
yet, `https://tripl.example.com/health` will not answer no matter how healthy the
stack is, and `install` reports a timeout and exits **1** after `--wait`
seconds.

That is a sequencing problem, not a failed install. Either put TLS up first, or
run `tripl install --wait 0`, bring the proxy up, and check by hand:

```bash
curl -fsS http://127.0.0.1:8000/health     # from the deploy host
```
:::

A timeout prints where to look, and does not roll anything back — the stack **is**
started:

```text
The stack was started; it just has not answered yet. A first run applies every
Alembic revision before the app boots, which on a slow disk can outlast the
default wait. Look here, in this order:
  cd /srv/tripl && docker compose ps
  cd /srv/tripl && docker compose logs migrate
  cd /srv/tripl && docker compose logs app
  tripl doctor --url https://tripl.example.com
```

:::note That last line needs an API key you do not have yet
`tripl doctor` demands both a URL **and** a key before it opens a socket, even
though `/health` itself needs neither. On a brand-new instance there is no
account, so there is no key. Come back to that line after you have created the
owner account and a `tk_r_` key — the three `docker compose` lines above it are
the ones that work right now.
:::

### What `install` deliberately does not do

It brings up a **running, empty instance**. It does not create the owner account,
it does not connect a warehouse, and it does not run the first scan. Two of those
three are unreachable over the API at all, and the third depends on them:

- **A data source cannot be created with an API key, of any scope, held by any
  role.** `POST /data-sources` requires an interactive **owner session**; a
  request carrying an API key scope is `403` by construction. Same wall that
  keeps [`tripl scans replay`](#what-is-deliberately-not-here) out of this CLI.
- **An owner account could be registered over the API, and should not be.** It
  would mean accepting a password on an argv — visible through `ps(1)`, kept in
  shell history — and the session cookie the reply sets is `Secure`, so over a
  plain-HTTP first run the cookie is discarded and the "automated" flow breaks
  silently.

So the last thing `install` prints is the truth about **your** instance, read
from the unauthenticated `/auth/status`:

```text
This instance has no accounts yet. Open https://tripl.example.com and create the
first one - it becomes the owner.
Then, signed in as that owner:
  Settings -> Data sources   connect ClickHouse, BigQuery, Databricks, Snowflake,
                             Redshift, Greenplum, Trino, Athena or PostgreSQL.
                             Owner-only, and only from a browser session: an API key
                             cannot reach this endpoint whatever its scope.
  Settings -> API keys       create a tk_r_ key for the CLI.
Then: tripl doctor --url https://tripl.example.com
```

If the instance already has accounts it says so instead, and if registration is
closed it points at **Settings → Members → Invite a member**. If `/auth/status`
could not be read it says *that*, and falls back to the general wording — it never
guesses. See [Members](../administer/admin-guide.md#members) for what happens on
that first sign-in, and
[Connecting a warehouse](./deployment.md#connecting-a-warehouse) for the step
after it.

## `tripl upgrade`

The most dangerous thing this CLI does, and it is built like it. Moving to a new
tag applies Alembic migrations, and those are **not reversible here**.

```
usage: tripl upgrade [-h] [--url URL] [--api-key KEY] [--config PATH] --to TAG
                     [--dir PATH] [--wait SECONDS] [--dry-run] [--yes]
                     [--json] [--allow-unordered-tag]
```

| Flag | Meaning |
|------|---------|
| `--to TAG` | **Required.** The tag to move to: `X.Y.Z`, a released version from the [GitHub releases page](https://github.com/tripl-io/tripl/releases). There is no default and no "upgrade to latest" convenience. |
| `--dir PATH` | Where the stack lives. Default `./tripl`. Must already contain `compose.yaml` **and** `.env`, or it is exit 2 naming `tripl install`. |
| `--wait SECONDS` | As for `install`: default `300`, range `0`–`3600`, `0` skips. |
| `--dry-run` | Print the plan; write nothing, run nothing. |
| `--yes` | Skip the confirmation. **`upgrade` always confirms**, so a non-interactive run always needs this. |
| `--json` | One JSON document on stdout, every human line on stderr. |
| `--allow-unordered-tag` | Proceed even though one of the two tags is not `X.Y.Z`, so the move cannot be checked for being a downgrade. Separate from `--yes` on purpose: `--yes` answers the backup prompt, which every non-interactive run must pass. See [how the two tags are compared](#how-the-two-tags-are-compared). |

The examples below move a hypothetical install from 1.4.0 to 1.5.0.

```bash
tripl upgrade --to 1.5.0 --dir /srv/tripl --dry-run
```

```text
tripl upgrade - /srv/tripl

from  1.4.0
to    1.5.0

commands
  + cd /srv/tripl && TRIPL_VERSION=1.5.0 docker compose pull
  + cd /srv/tripl && docker compose up -d
  the 1.5.0 pin is written to .env between the two, after the pull succeeds
  then poll /health for up to 300s

dry run: nothing was written and nothing was run.
```

The current tag is read out of `.env`, and so is the origin to poll — you set
`APP_BASE_URL` at install time and being asked for it again is one more chance to
type a different one, which is how a CORS mismatch gets introduced during an
upgrade. If `.env` carries no `APP_BASE_URL`, the health wait is reported as
skipped rather than run against a guess.

### How the two tags are compared

| `ordering` | When | What happens |
|------------|------|--------------|
| `same` | The pin already equals `--to`. | `already at X; nothing to do.` **Exit 0**, nothing run, `.env` untouched — a converging provisioning script must not be a failing one. |
| `upgrade` | Both are strict `X.Y.Z` and the target is higher. | Proceeds to the backup gate. |
| `downgrade` | Both are strict `X.Y.Z` and the target is lower. | **Refused outright, exit 2, no override flag.** |
| `unknown` | Either side is not a strict `X.Y.Z` — `latest`, `1.4`, `sha-abc1234`. The first upgrade of an install left at the default `latest` is such a pair. | Prints the plan, then **refuses without `--allow-unordered-tag`**, exit 2. `--yes` alone does not override it, because it only answers the backup prompt, which every non-interactive run must pass. With the flag it proceeds and warns that this may be a downgrade. `--dry-run` previews the refusal. |

```text
tripl: downgrade refused: 1.4.0 -> 1.3.0. Alembic migrations are not reversible here, so the older image cannot read the schema the newer one wrote. Restore your backup instead. There is no override flag.
```

There is no override because there is no safe one. Once `alembic upgrade head`
has run, the old image does not know how to read the new schema, and the honest
instruction is *restore your backup*.

### The backup gate

`upgrade` **prints** the `pg_dump` command and refuses to continue without an
acknowledgement. It never runs it:

```text
backup   cd /srv/tripl && docker compose exec -T postgres \
           pg_dump -U tripl tripl | gzip > tripl-1.4.0.sql.gz
         Take it now. This applies Alembic migrations, which are not reversible.
         ENCRYPTION_KEY lives in .env, not in that dump - back it up separately.
```

A dump this tool invoked and then called "your backup" would be a promise it
cannot keep: it cannot know there is disk space, it cannot verify the dump, and
**the dump does not contain `ENCRYPTION_KEY`** — without which every encrypted
column in it is unreadable.

The prompt names the directory's basename, which is also the compose project
name:

```text
Have you taken that backup of tripl? This upgrades 1.4.0 -> 1.5.0 and applies migrations that cannot be undone. [y/N]
```

Anything but `y`/`yes` aborts with exit 1, and on a non-TTY without `--yes` it is
exit 2 — the same rule as every other prompt on this page.

### Order of operations, and why

```text
pull  ->  write the pin  ->  up -d
```

The **pull comes first** so a bad tag or an unreachable registry leaves `.env`
untouched; the failure message says so explicitly. The pin is written to `.env`
**before** `up -d` rather than passed inline, because an inline
`TRIPL_VERSION=x docker compose pull` applies to the pull only and the following
`up` would start `${TRIPL_VERSION:-latest}` — the exact trap this ordering
exists to avoid. That is why the printed pull line carries the assignment inside
the `cd`, and the `up -d` line does not.

Rewriting `.env` first copies it to `.env.bak.<UTC>` at `0600` and only then
moves the pin, preserving every other byte. That backup is created exclusively:
a second upgrade in the same second **refuses** rather than clobbering the only
copy of the pin you are moving away from.

`upgrade` does **not** run `alembic` and does **not** run
`docker compose run --rm migrate`. The `migrate` one-shot with
`condition: service_completed_successfully` is already the race-free mechanism;
a second CLI-owned migration path would be a second thing to keep in sync.

### When it fails

**The pull failed.** `.env` was never touched. You are still on the old tag and
the stack is still running the old image. Fix the tag or the registry access and
re-run.

**`up -d` failed.** The pin is left at the **new** tag, on purpose:

```text
The `migrate` one-shot runs `alembic upgrade head` before app and workers start,
so this most likely means the schema upgrade failed. Read it:
  cd /srv/tripl && docker compose logs migrate

TRIPL_VERSION is left at 1.5.0 on purpose. Alembic applies revisions one at a
time, so the schema may be partly upgraded; starting the old image against a
partly-new schema would be worse than leaving the stack stopped. Fix the cause and
re-run `tripl upgrade --to 1.5.0`, or restore the backup you took above.
The previous .env is at .env.bak.20260801T090000Z.
```

**`/health` never answered.** Same as for `install`, including the public-URL
trap: exit 1, nothing rolled back, and the `docker compose logs migrate` /
`logs app` lines to read.

## One request layer, shared with the MCP server

`tripl` and the [MCP server](../integrate/mcp-server.md) are two front ends over
one instance, and they now share more than an HTTP client. **Every REST path,
query parameter and response projection either surface uses is defined once**,
in `tripl_cli.api`, which `tripl-mcp` imports. Contract tests in both packages
fail the build if a path literal appears anywhere else.

That has consequences you can rely on:

- `tripl scans list` and the MCP `list_scans` tool return **the same trimmed
  scan-config shape**, including the derived `dispatchable` flag, computed by
  one function rather than two.
- `tripl scans run` and the MCP `trigger_scan` tool post to the same route, and
  cannot drift apart.
- `tripl drifts list` and doctor's `drifts` check spend the same budget with the
  same round-robin planner, and share one definition of *untriaged*.
- `tripl events list` and the MCP `list_events` tool send the same filters to
  the same route, and `tripl plan fields` and `get_event_type_fields` read the
  same two endpoints. What differs is the **projection**: the MCP trims each row
  to the handful of keys an agent needs, because a model pays for every token on
  every turn; the CLI passes rows through whole, because a pipe does not.
- Both surfaces resolve `--branch` / `branch_id` against the same branch
  listing, and `<scan>`, `<event-type>` and `--branch` all run through **one
  matcher** — exact on the name, then on the id — so no two arguments in this
  CLI can mean two different kinds of match.
- The job-history read is **one builder with four deliberate answers**: doctor
  asks for the maximum, 200, because it is measuring how long a streak has run;
  `watch` for 10, because it repeats every ten seconds; `scans jobs` for 50; and
  the MCP `get_scan_status` tool sends no limit at all and takes whatever the
  server's default is. Four different windows, one place they are spelled.

The practical rule for an operator: if `tripl` and an agent disagree about what
a project contains, it is not a difference in how the two clients ask. Compare
key scopes and roles first.

## Exit codes

One table for every command. Every code means the same thing whichever one
produced it, but not every code is reachable from every command — `doctor` owns
3, and nothing else ever reaches it; 4 belongs to the three commands a CI
pipeline gates on, `check`, `codegen` and `export`.

| Code | Meaning |
|------|---------|
| **0** | `doctor`: every check passed, or only warned and `--strict` was not given. `status`: it completed. `watch`: the run completed — `--duration` elapsed. A failed job, a new signal and a failed delivery all still exit 0, because `watch` reaches no verdict. `release scorecard`: the scorecard arrived (and, with `--fail-on missing`, no event is missing). `scans list` / `drifts list`: every read arrived, including a run that legitimately found nothing. `scans jobs`: the history was read. `events list` / `events show` / every `plan` verb: the read arrived — including a page that stopped at `--limit` with more behind it, which is reported in the footer and in `truncated`, not in the exit code. `scans run` / `scans cancel` / `drifts dismiss` / `drifts reopen` / `annotate` / `docs push`: the API accepted the write — or `--dry-run` resolved everything and sent nothing. For `annotate` that includes a `200` for a label the API de-duplicated, which created nothing and is reported as such. `install`: the files are on disk and, unless `--no-start`, `pull` and `up -d` both succeeded and `/health` answered (or `--wait 0` skipped the wait). `upgrade`: the new tag is pinned and running — **or the pin already equalled `--to`**, which runs nothing and is deliberately 0 so a converging provisioning script is not a failing one. `check`: no finding at error severity — and, with `--strict`, none at warning severity either — that a `tripl-check-ignore` marker does not suppress and that, under `--new-from-rev` or `--new-from-patch`, is new in the change and, with `--baseline`, is not in the baseline, and, with `--strict-suppressions`, no `tripl-check-ignore` marker is malformed or unused; `--write-baseline` once it wrote the file, unless an item got no verdict. `check --list`: the scan ran, whatever it found. `codegen`: the files were written — or, with `--check`, every file on disk already matches. `export`: the export was written, or printed to stdout without `--out`. |
| **1** | The tool itself broke, or a command other than `doctor` could not complete a request — unreachable, or the API refused it (a project-scoped key with no `--project` gets a 403 here, on a perfectly healthy instance). `watch` reaches it two ways: a startup read it cannot proceed without (the project listing, or a project's scan listing), and a key revoked mid-run, which ends the run after a `watch.stopped` line carrying `reason: "authentication_failed"`. Every *other* failed read during a run is a `poll.degraded` line, not an exit. Three more routes into 1 belong to the object commands: **any** failed read in a `scans list` or `drifts list` fan-out, a `scans run` whose job came back already `failed`, and a `scans cancel`, `drifts dismiss`, `drifts reopen` or `docs push` you **declined at the prompt** — "the operator said no" must never be readable as "the mutation happened". `install` and `upgrade` reach 1 three ways of their own: `docker compose pull` or `up -d` exited non-zero, `/health` did not answer within `--wait`, or a file could not be written (a read-only directory, or a race with a second `tripl install`). The `events` and `plan` verbs reach 1 the ordinary way and only that way: each reads ONE resource of ONE project, so there is no partial answer to report beside a failure — a refused read is the client's message and exit 1, never an empty table at exit 0. **In none of those is anything rolled back** — for `install` the stack is started, and for a failed `up -d` the new pin is left in place on purpose. The one exception: when `install`'s `pull` fails on a run that created `.env`, that `.env` is removed again, because nothing has started and nothing read it ([when the pull fails on a first install](#when-the-pull-fails-on-a-first-install)). Declining the backup gate is also 1. **`doctor` should never exit 1** — it turns every API failure into a finding, so an exit 1 out of doctor is a bug report, not a diagnosis, unless its report could not be written to stdout (below). `check` is the one command other than `doctor` that reaches 1 **by verdict**: at least one finding at error severity, or at warning severity with `--strict`, that no `tripl-check-ignore` marker suppresses and that, under a gate, is new in the change (a malformed or unused marker decides the code only with `--strict-suppressions`). It also reaches 1 the ordinary way, when the instance refuses a validate request or a `--report` file cannot be written, and then it writes no document and no report, and when its output cannot be written to stdout, and then it leaves no report; with a machine-readable `--format`, a document on stdout means the run completed and the findings decided the code. `codegen --check` also reaches 1 by verdict: a generated file is missing, differs from what the plan produces now, or is stale. `codegen` and `export` reach it the ordinary way too, when the instance refuses the plan read or a file cannot be written. For all three, an instance that is merely *unavailable* is 4, not 1. `docs pull` reaches it when the export carries a path that would land outside `<dir>`, and writes nothing; `docs push` reaches it when the API refuses the import, which then changes nothing. Every command, `--help` and `--version` included, reaches 1 when its output cannot be written to stdout for a reason other than a reader that closed the pipe (a full disk, `> /dev/full`): one line on stderr, `tripl: cannot write to stdout: ...`, in place of a traceback. A write that fails partway stops the command there, with 1. Short output may fail only when it is flushed at the end, after the command has decided its code: then a 0 becomes 1, and any other code (`doctor`'s 3, `check`'s verdict) is kept, with the same line on stderr. When stderr cannot be written either (`> /dev/full 2>&1`), that line is dropped and the exit code is still 1. A reader that closed the pipe early (`tripl events list | head -1`, `| true`) is not a failure: the output ends there, the command still finishes what it was asked to do, and the exit code is the one it would have had (`check` keeps its verdict). `watch`, which runs until stopped, ends when its reader leaves, with 0. |
| **2** | Usage or configuration error: a bad flag, an out-of-range value, no URL, no API key, an unreadable config file. For `doctor` and `status` that is always resolved before any socket opens. `watch` adds two refusals it can only reach *after* reading the project and scan listings — `--scan` matching nothing, and more than 24 selected scan configs — so for it the resolution is two rounds of HTTP in, not zero. The `scans` and `drifts` verbs add: a bare group with no verb, a missing or repeated `--project` on a command that acts on one object, a `<scan>` selector matching nothing or matching two configs, a `--snooze-until` that is not RFC 3339, a `--limit` outside 1–200, a `--status` that is not one of the six, and **`scans cancel` / `drifts dismiss` / `drifts reopen` / `docs push` on a non-TTY without `--yes`**. `annotate` adds: a `--url` that is not an absolute `http`/`https` URL or is over 500 characters, an `--at` that is not RFC 3339, a blank or over-long `<label>`, and `--scope-type` without `--scope-ref` or the reverse. The read groups add: a missing or repeated `--project` (every one of their routes is per project), a `--branch` or `<event-type>` selector matching nothing or matching two, a `--status` or `--type` outside the API's own enum, an `--offset`/`--limit` outside the route's range, a `<query>` that is blank or over 500 characters, and `--branch` on `plan branches` or `plan revisions`, which have no such flag. `docs` adds: a `pull` into a non-empty folder without `--force`, and a `push` of a folder with no `.md` file, a note over 256 KiB or not UTF-8, or more than one import's limits. `install` and `upgrade` add: an explicit `--url` or `--api-key`, an `--app-url` that is not a URL, a `--version`/`--to` that is not a valid image tag, a `--wait` outside 0–3600, a `--dir` that looks like a tripl source checkout, no `docker` on `PATH` / no Compose v2 plugin / a daemon that will not answer, a `--dir` with no stack in it, a refused **downgrade**, an unorderable tag pair without `--allow-unordered-tag`, and any prompt met on a non-TTY without `--yes`. `check` adds: no check configuration, a check configuration that is not valid YAML or names an unknown key or preset, a call entry with no `function` / `pattern` / `objc_selector`, a call entry's [`labels`](../integrate/tripl-check.md#overloads) that is empty, neither an argument label nor a list of them, names `_`, lists one twice or names a part its `objc_selector` does not have, a call entry's [`set`](../integrate/tripl-check.md#fixed-values) that is not a mapping, gives a value that is not a string or a target it cannot set, or sets a target an argument is also mapped to, a call entry's [`compose`](../integrate/tripl-check.md#composed-fields) template that is malformed, names no argument or one the call cannot have, or builds a target an argument is also mapped to or `set` gives, a configuration that matches no call and a `--payloads` file with no events (both unless `--allow-empty`), no project from either `--project` or the file, a `--payloads` file that is not JSON or NDJSON, a `--report` that is not `FORMAT=PATH` with one of the five formats and a file path, that names one file twice, or that names a directory, a link or a special file, a `--branch` matching nothing, and a plan branch pattern that is not a regular expression or is given as `--plan-branch-pattern` beside `--branch`; under `--new-from-rev` or `--new-from-patch`, either one with `--payloads`, a `REF` that starts with `-`, no git on `PATH`, a directory that is not a git checkout, a `REF` that is not in the clone, a repository git refuses as owned by another user, a git call over 60 seconds, and a patch that cannot be read, holds no diff or is not in git's format, all before any request; with `--baseline`, a file that is missing, not a baseline, holds an entry tripl did not write, of another `version` or `fingerprint_key`, or another project's or mode's, a baseline file, read or written, that is also a `--report` path, and conflicting baseline flags (`--write-baseline` with `--baseline`, `--prune-baseline` or a gate flag, `--prune-baseline` without `--baseline`, a file to write that is a directory, a link or a special file), all before any request too, and `--strict-suppressions` with `--payloads`. `check --list` adds: `--report`, `--branch`, `--branch-if-exists`, `--plan-branch-pattern`, `--strict`, `--strict-suppressions`, `--allow-empty`, `--new-from-rev`, `--new-from-patch`, `--baseline`, `--write-baseline`, `--prune-baseline` or a `--format` other than `text` or `json`, `--payloads` with it, and no check configuration outside a git repository (inside one, it scans the repository instead). `codegen` adds: no check configuration, a `codegen` block with an unknown key, style or language, a template file that does not exist or does not parse, a `type_names` value that is not an identifier in one of its languages, no event type with a `codegen` block, no output directory from either `--out` or `codegen.out`, a `--model` file that is not a `codegen_model` export, `--model` with `--branch` or `--plan-branch-pattern`, and a plan branch pattern (`--plan-branch-pattern`, `TRIPL_PLAN_BRANCH_PATTERN` or `plan_branch_pattern`) that is not a regular expression or is given as `--plan-branch-pattern` beside `--branch`. `export` adds: a missing `--format`, and `--json` without `--out`. Either way **no JSON is emitted**, no write is ever sent, and no file is written. |
| **3** | `doctor`: at least one check failed — or, with `--strict`, at least one warned. `release scorecard --fail-on missing`: at least one event is missing. No other command reaches 3, whatever it observes. |
| **4** | `check`, `codegen` and `export` only: the instance was unavailable — it could not be reached, the request timed out, or it answered `429` or a `5xx` — so nothing was decided and nothing was written. `check` also removes what an earlier run left at its `--report` paths, so an old report cannot pass for this run's. A refused key, an unknown project and a redirect stay **1**: a retry does not fix them. It exists so a CI pipeline can let an outage of tripl pass while findings and drift still block (GitLab: `allow_failure: exit_codes: [4]`). Every other command exits 1 on an unavailable instance, except `doctor`, which reports it as a failed check (exit 3). |
| **130** | Interrupted (`Ctrl-C`). For `doctor` and `status` that is an abandoned run. For `watch` **it is the normal ending**: a run without `--duration` has no other way to stop, so 130 out of `watch` means "you pressed Ctrl-C", not "something went wrong". A wrapper that treats non-zero as failure needs to know this before it pages somebody. |

:::note Exit 1 out of a write is not always "it did not happen"
A declined prompt, a 403 and a 404 all exit 1 without changing anything. But so
does a `scans run` whose job **was** created and came back `failed`, and so does
a connection that dropped after the request left. When 1 comes out of a
mutation, read the message: it names which of the two you got. Re-run
`tripl scans jobs` before you retry.
:::

An unreachable instance therefore exits **3** out of `doctor`, not 1 — it is a
finding, like everything else doctor reads. That is precisely what makes an exit
1 out of `doctor` a meaningful signal. Every other command exits **1** on an
unreachable instance, because none of them turns a failed read into a verdict —
except the CI gates `check`, `codegen` and `export`, which exit **4**, so a
pipeline can tell "tripl was down" from "the code is wrong".

:::warning Credentials are required even for the connectivity check
Every command **that talks to an instance** demands both the URL and the API key
before it opens a connection, so a missing key is exit 2 — for `doctor` that
holds even though `/health` itself needs no key. That keeps "you have not
configured a key" cleanly apart from "the instance rejected your key" — two
failures that produced the same shrug during the incident.

`install` and `upgrade` are outside this rule in both directions: they need
neither value, and passing one explicitly is itself exit 2. Their `/health` poll
and their `/auth/status` read go out **unauthenticated**, with no `Authorization`
header, because at install time no account exists and therefore no key can.
:::

:::note Exit 1 out of `install` or `upgrade` never means "nothing happened"
It means the opposite of a declined write. By the time either reaches 1, the
files are on disk and — unless the failure was the `pull` — the containers have
been asked to start. After a failed `install` pull, a `.env` this run generated
is gone again, and `tripl install` (with a corrected `--version`) is the thing
to re-run. A `/health` timeout in particular is often just a slow first
migration or a proxy that is not up yet. Read the message: it names which step
failed and which `docker compose logs` to open. Re-running is safe; that is what
idempotence is for.
:::

### In cron

```sh
#!/bin/sh
# /etc/cron.hourly/tripl-doctor - mails only when something is actually wrong.
set -u

export TRIPL_BASE_URL="https://tripl.example.com"
TRIPL_API_KEY="$(cat /etc/tripl/read-only-key)"
export TRIPL_API_KEY

report="$(tripl doctor --json 2>/dev/null)"
code=$?

case "$code" in
  0) exit 0 ;;                      # healthy, or warnings only: stay quiet
  3) ;;                             # checks failed: fall through and report
  2) echo "tripl doctor is misconfigured (exit 2)" >&2; exit 2 ;;
  *) echo "tripl doctor could not run (exit $code)" >&2; exit "$code" ;;
esac

# cron mails whatever lands on stdout.
printf '%s\n' "$report" | jq -r '
  .checks[].findings[]
  | select(.severity == "fail")
  | "[\(.code)] \(.project // "instance"): \(.message)"'
exit 1
```

### In CI

```yaml
- name: Check the tripl instance
  env:
    TRIPL_BASE_URL: https://tripl.example.com
    TRIPL_API_KEY: ${{ secrets.TRIPL_READ_ONLY_KEY }}
  run: uvx tripl doctor --strict
```

Use `--strict` in a gate you watch every run, and plain `doctor` in an
unattended cron: a job that goes red over a handful of untriaged schema drifts
gets muted, and then nobody sees the failing scan either.

`watch` belongs in neither. It reaches no verdict, so there is no exit code for
a gate to read, and it only ever saw what fell inside its polls. It is the
command you run *by hand*, next to the incident.

:::warning An unattended write needs `--yes` and a second key
`scans cancel`, `drifts dismiss`, `drifts reopen` and `docs push` refuse to
prompt when stdin is not a terminal, so a cron job or a CI step must pass `--yes` — otherwise it exits 2
and sends nothing, every time. Such a job also needs a `tk_w_` key backed by an
editor or owner, which is **not** the read-only key the examples above export.
Do not promote the diagnostic cron's key to write scope so a second job can
share it; mint a second key, and treat an exit 2 from the writing job as a
configuration alarm rather than a flaky run.
:::

A deploy step that posts a chart marker is the one write that needs no `--yes`:
`annotate` never prompts. It still needs that second, `tk_w_` key — see
[`tripl annotate`](#in-a-github-actions-workflow) for a workflow step.

## `--json`

Every command accepts `--json`, and in every case the human-readable report
still happens — on **stderr**, so stdout carries machine-readable output and
nothing else. That includes the confirmation prompt, which is written to stderr
precisely so it can never land inside the document.

What lands on stdout differs by command, because a one-shot report and a follow
mode are not the same shape:

- **Every command except `watch`** puts **at most one JSON document, newline
  terminated, on stdout and nothing else** — exactly one whenever the command
  *completed*. `tripl doctor --json | jq` is a promise, not a habit: doctor
  turns every API failure into a finding, so it emits its document at exit 0 and
  at exit 3 alike. `scans list` and `drifts list` do the same at exit 1 when a
  read inside their *fan-out* failed — that is reported in the document, in
  `errors[]`. They emit nothing if the run never got that far, which for them
  means the project selection itself failed.
- **A command that could not complete writes NOTHING to stdout.** Every exit 2
  and 4, and every exit 1 that comes from a request the API refused (403, 404,
  409, 422), an instance that could not be reached (exit 4 for `check`,
  `codegen` and `export`), a payload of the wrong shape, or a confirmation you
  declined. That covers **every documented failure of `scans
  jobs`, `scans run`, `scans cancel` and `drifts dismiss`**: they raise on the
  first refusal, so there is no document to emit and the reason is on stderr.
  `tripl scans run --json` against a read-only key prints zero bytes on stdout
  and exits 1. **Check the exit code before you parse**, and never treat empty
  stdout as a transient parse error worth retrying — a retried write is not the
  same thing as a retried read.
- **`install` and `upgrade`** follow the first rule with one useful difference:
  they emit their document at exit **1** as well as at exit 0, for the three
  failures that happen *after* the files are written — a failed `pull`, a failed
  `up -d`, and a `/health` timeout. Every exit 2 emits nothing, as everywhere
  else, and so does a file that could not be written, because at that point there
  is no plan outcome to report. The `exit_code` is *in* the document, so a
  provisioning script reads the reason out of the same object it already parsed.
- **`watch`** puts **JSON Lines**: **one object per event**, each on its own
  line, flushed the moment it is produced. There is no enclosing array, no
  trailing summary document, and no way to know in advance how many lines there
  will be — the stream ends when the run does. Per-line flushing is a
  correctness requirement rather than polish: a follow mode that block-buffers
  into `jq` shows nothing for minutes, which reads as a hang in the exact
  situation the command exists for. Use `jq -c` or any JSON Lines reader, never
  a whole-stdin parse.

### Stability contract

Within one `schema_version`, for every command:

- Key names are **never removed or retyped**.
- `status` / `severity` values, check `id`s, finding `code`s, `watch` event
  tokens, and `check --list` reason codes, value kinds and signals are **never
  renamed or repurposed**.
- New keys, new check ids, new finding codes and new event tokens **may appear
  in any release**. Select by `id` — or, in `watch`, by `event` — never by array
  index and never by position in the stream.
- `title`, `summary` and `message` are **prose** and may be reworded at any
  time. `generated_at`, `duration_ms`, `requests` and `tool_version` vary per
  run.

**Assert on `code` and `evidence` — or, in `watch`, on `event` and `data`. Never
assert on prose.**

`schema_version` is **shared** by every command: it is one number for the whole
tool, so a consumer branches on `command` and never on a per-command version.
The `command` values are `"doctor"`, `"status"`, `"watch"`, `"scans list"`,
`"scans jobs"`, `"scans run"`, `"scans cancel"`, `"drifts list"`,
`"drifts dismiss"`, `"install"`, `"upgrade"`, `"check"` and `"check --list"` — the
command's words, one space apart. `check --list` is check's scan-only mode; its
document has its own shape, so it has its own command, wherever `--list` sits
among the flags you typed.

Every document shares the same first six keys: `schema_version`, `tool`,
`tool_version`, `command`, `generated_at` and `duration_ms`.

Every document **of a command that talks to an instance** carries two more before
its own payload: `requests` (how many HTTP requests the run made) and `instance`
(the resolved base URL, where each value came from, and the key scope).

:::warning `install`, `upgrade` and `check --list` carry neither `requests` nor `instance`
Not as `null` — the keys are **absent**. There is no configured base URL and no
API key for a command that provisions a host, `check --list` talks to no
instance at all, and an empty `instance` block would let a consumer believe
those fields were merely unset rather than inapplicable. Branch on `command`
before you read either key.
:::

Output is written ASCII-escaped, documents and lines alike: a non-ASCII
character inside a `message` reaches stdout as a `\uXXXX` sequence, which every
JSON parser (`jq` included) decodes back. The examples below show the decoded
form — only a raw `grep` over stdout would see the difference.

### `doctor` document

A complete run against a healthy instance:

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "doctor",
  "generated_at": "2026-07-31T19:12:51Z",
  "duration_ms": 42,
  "requests": 8,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "instance"
  },
  "status": "pass",
  "exit_code": 0,
  "summary": { "pass": 6, "warn": 0, "fail": 0, "skip": 0 },
  "checks": [
    {
      "id": "connectivity",
      "title": "Instance reachability",
      "status": "pass",
      "summary": "Reached https://tripl.example.com (from $TRIPL_BASE_URL); the API and its database are up.",
      "skip_reason": null,
      "findings": []
    },
    {
      "id": "auth",
      "title": "API key",
      "status": "pass",
      "summary": "The API key authenticates as an instance-wide key (role: owner).",
      "skip_reason": null,
      "findings": []
    },
    {
      "id": "projects",
      "title": "Projects",
      "status": "pass",
      "summary": "1 project selected.",
      "skip_reason": null,
      "findings": []
    },
    {
      "id": "data_sources",
      "title": "Data sources",
      "status": "pass",
      "summary": "1 data source(s) referenced by the selected scan configs; none reports a failed probe.",
      "skip_reason": null,
      "findings": []
    },
    {
      "id": "scans",
      "title": "Scheduled metrics collection",
      "status": "pass",
      "summary": "1 scheduled scan configs are collecting on time.",
      "skip_reason": null,
      "findings": []
    },
    {
      "id": "drifts",
      "title": "Schema drift",
      "status": "pass",
      "summary": "1 event type(s) examined; no untriaged schema drift.",
      "skip_reason": null,
      "findings": []
    }
  ]
}
```

Field notes:

- `instance.base_url_source` / `api_key_source` are verbatim provenance —
  `"--url"`, `"$TRIPL_BASE_URL"`, or the config file's path. *"Why is it talking
  to **that** instance"* was a week of the incident.
- `instance.api_key_scope` is `instance`, `project` or `unknown`. `status`
  always reports `unknown`: it never calls `/auth/me`.
- `summary` always carries all four keys, including the zeroes.
- `checks` always has exactly six entries, in the documented order.
- `skip_reason` is non-null **if and only if** `status == "skip"`.
- `exit_code` echoes what the shell saw, so a consumer reading only the document
  knows the verdict.

The `scans` check from the failing instance shown earlier — the complete object,
findings and all:

```json
{
  "id": "scans",
  "title": "Scheduled metrics collection",
  "status": "fail",
  "summary": "1 of 1 scheduled scan configs is not collecting.",
  "skip_reason": null,
  "findings": [
    {
      "code": "scan_config_failing",
      "severity": "fail",
      "project": "prod",
      "target": { "kind": "scan_config", "id": "scan-1", "name": "prod events" },
      "message": "Scan config 'prod events' (1h) has failed 5 consecutive scheduled runs since 2026-07-31T14:12:51Z. Last error: 'Scan failed due to an internal error.' - that is the backend's generic fallback, not the real cause, so the cause is in the worker log for job job-0.",
      "evidence": {
        "consecutive_failures": 5,
        "last_error": "Scan failed due to an internal error.",
        "last_error_is_generic": true,
        "last_failed_job_id": "job-0",
        "last_failed_at": "2026-07-31T18:12:51Z",
        "last_success_at": "2026-07-31T11:12:51Z",
        "interval": "1h",
        "data_source_id": "ds-1"
      }
    },
    {
      "code": "scan_backoff_active",
      "severity": "warn",
      "project": "prod",
      "target": { "kind": "scan_config", "id": "scan-1", "name": "prod events" },
      "message": "The scheduler has deliberately deferred the next attempt to not before 2026-07-31T22:12:51Z (about 4h after the last failure): 3 or more consecutive failures trigger a backoff, so the worker is not stuck.",
      "evidence": {
        "consecutive_failures": 5,
        "backoff_after": 3,
        "interval_seconds": 3600,
        "deferred_by_seconds_estimate": 14400,
        "next_attempt_not_before_estimate": "2026-07-31T22:12:51Z"
      }
    }
  ]
}
```

Every finding has the same shape: `code`, `severity` (`warn` or `fail` — never
`pass` or `skip`), `project` (may be `null`), `target` (may be `null`), `message`
and `evidence`.

### Evidence keys, by finding code

| Check | Code | Severity | `evidence` keys |
|-------|------|----------|-----------------|
| `connectivity` | `instance_unreachable` | fail | `url`, `status_code`, `body_status` |
| `connectivity` | `instance_database_unreachable` | fail | `url`, `status_code`, `body_status` |
| `connectivity` | `instance_not_tripl` | fail | `url`, `status_code`, `body_status` |
| `auth` | `api_key_invalid` | fail | `status_code`, `detail` |
| `auth` | `auth_unexpected_status` | fail | `status_code`, `detail` |
| `projects` | `project_selector_required` | fail | `api_key_scope` |
| `projects` | `project_list_forbidden` | fail | `status_code`, `error` |
| `projects` | `project_not_found` | fail | `slug`, `status_code` |
| `projects` | `project_not_authorized` | fail | `slug`, `status_code` |
| `projects` | `no_projects_selected` | warn | `excluded_demo_count` |
| `projects` | `project_generation_failed` | fail | `generation_status`, `generation_stage`, `generation_error` |
| `projects` | `project_generating` | warn | `generation_status`, `generation_stage` |
| `data_sources` | `data_source_probe_failed` | fail | `data_source_id`, `data_source_name`, `last_test_status`, `last_test_at`, `last_test_message`, `message_redacted`, `scan_config_ids` |
| `data_sources` | `data_source_probe_stale` | warn | the same, plus `streak_started_at` |
| `scans` | `scan_config_not_dispatchable` | fail | `interval`, `time_column` |
| `scans` | `scan_config_failing` | fail | `consecutive_failures`, `consecutive_failures_truncated`, `jobs_window`, `last_error`, `last_error_is_generic`, `last_failed_job_id`, `last_failed_at`, `last_success_at`, `interval`, `data_source_id` |
| `scans` | `scan_history_window_full` | warn | `interval`, `jobs_window` |
| `scans` | `scan_backoff_active` | warn | `consecutive_failures`, `backoff_after`, `interval_seconds`, `deferred_by_seconds_estimate`, `next_attempt_not_before_estimate` |
| `scans` | `scan_watermark_stale` | warn | `interval`, `time_to`, `behind_seconds` |
| `scans` | `scan_never_collected` | fail | `interval`, `created_at`, `age_seconds`, `jobs_seen` |
| `scans` | `scan_not_dispatched` | fail | `interval`, `last_dispatched_at`, `idle_seconds` |
| `scans` | `scan_interval_unknown` | warn | `interval` |
| `drifts` | `schema_field_deleted_by_accept` | warn | `field_name`, `event_type_id`, `drift_id`, `resolved_at`, `resolved_by` |
| `drifts` | `schema_drift_open` | warn | `untriaged_count`, `oldest_detected_at`, `examples` |
| `drifts` | `drift_scan_truncated` | warn | `project`, `examined`, `total` |
| *several* | `endpoint_unexpected_status` | fail | `path`, `status_code`, `error` |

All timestamps are RFC 3339 in UTC, second precision, with a literal `Z`.

### `status` document

Same envelope, with `command: "status"`, `instance.api_key_scope` always
`"unknown"`, and a `projects` array in place of `status` / `exit_code` /
`summary` / `checks`:

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "status",
  "generated_at": "2026-07-31T19:08:09Z",
  "duration_ms": 15,
  "requests": 2,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "unknown"
  },
  "projects": [
    {
      "slug": "mobile",
      "name": "Mobile",
      "is_demo": false,
      "events": { "total": 98, "active": 95, "event_types": 6 },
      "scans": { "total": 2, "failing": 1 },
      "signals": { "significant_open": 3 },
      "monitors": { "firing": 1 },
      "coverage": { "days": 7, "pct": 91.4, "matched": 388, "total": 425 },
      "errors": []
    }
  ]
}
```

`coverage` is `null` when the coverage read failed, and the reason appears in
that project's `errors` array as `{"section", "status_code", "message"}`. A
failed section never blanks the row — the counts that did arrive are still the
answer.

### `watch` lines

`watch --json` shares the first four keys with the documents above and then
diverges. There is no `generated_at` / `duration_ms` / `requests` block, because
those three describe a run that has already ended, and `instance` moves down into
`watch.started`'s `data`. **Every line carries every key**, without exception —
a consumer never has to test for presence at the top level.

| Key | Type | Meaning |
|-----|------|---------|
| `schema_version` | int | The same number the `doctor` and `status` documents carry. |
| `tool` | string | Always `"tripl"`. |
| `tool_version` | string | The CLI version. Varies per release. |
| `command` | string | Always `"watch"`. |
| `stream` | string | `"meta"`, `"event"` or `"diagnostic"` — see below. Derived from `event`, so the two can never disagree. |
| `seq` | int | Monotonic from 1 within one run, never reused. A gap means the stream was truncated, and sorting by it undoes whatever a log shipper did to the order. |
| `time` | string | When `watch` **observed** the change — RFC 3339, UTC, second precision, literal `Z`. Not when it happened: every domain timestamp is a separately named field inside `data`. |
| `event` | string | The token. This is the contract — see [Event tokens](#event-tokens) for the vocabulary. |
| `project` | string or null | Project slug. `null` on the `meta` lines, which are about the run rather than about a project. |
| `target` | object or null | `{"kind", "id", "name"}`, the same shape a `doctor` finding uses. `null` when the line is not about one object. |
| `message` | string | **Prose**: the human line without its timestamp and token. May be reworded in any release. |
| `data` | object | The payload, under the **backend's own field names**. A key the API did not return at all is **absent**; a key it returned as null is `null`. The distinction is deliberate — a `metrics_collection` job has no replay counters and `watch` does not invent them, so `replay_chunks_total` is missing rather than 0. |

`stream` exists so that a consumer can count the right things. Three values, and
the split is load-bearing: an incident count must not include the CLI's own
transport trouble, and "how much of the window was `watch` blind for" has to
stay answerable.

| `stream` | Tokens | What it is |
|----------|--------|------------|
| `meta` | `watch.started`, `watch.stopped` | The run's own frame: what was followed, and how it ended. |
| `event` | every `job.*`, `signal.*` and `delivery.*` token | What happened on the instance. |
| `diagnostic` | `poll.degraded`, `poll.recovered` | What `watch` could not see. Never an instance event. |

One real line of each class, pretty-printed here; on the wire each is a single
line.

**`meta`** — the first line of every run, and the one that records what the run
was actually configured to do:

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "watch",
  "stream": "meta",
  "seq": 1,
  "time": "2026-07-31T19:10:41Z",
  "event": "watch.started",
  "project": null,
  "target": null,
  "message": "1 project, 1 scan config, poll 10s.",
  "data": {
    "instance": {
      "base_url": "https://tripl.example.com",
      "base_url_source": "$TRIPL_BASE_URL",
      "api_key_source": "$TRIPL_API_KEY",
      "api_key_scope": "unknown"
    },
    "projects": ["prod"],
    "interval_seconds": 10.0,
    "duration_seconds": null,
    "stall_after_seconds": 120.0,
    "jobs_limit": 10,
    "deliveries_limit": 20,
    "slow_stream_min_seconds": 30.0,
    "requests_per_fast_tick": 1,
    "requests_per_slow_tick": 4,
    "baseline": {
      "running_jobs": 1,
      "pending_jobs": 0,
      "open_signals": 0,
      "significant_open_signals": 0,
      "failed_deliveries": 0
    }
  }
}
```

`api_key_scope` is `"unknown"` here for the same reason it is in the `status`
document: `watch` does not read `/auth/me`, and saying "unknown" is cheaper and
more honest than a guess. `baseline` is the preamble's counts — the state that
was already true at attach time and is therefore **never re-emitted as events**.

The last line of every run is `watch.stopped`, also `meta`. Its `data` carries
`reason` (`"interrupted"`, `"duration_elapsed"` or `"authentication_failed"`),
`elapsed_seconds`, `ticks`, `requests`, and `counts` — a tally of every token
emitted during the run, which never counts the stopped line itself.

**`event`** — the line the incident needed, a replay advancing one chunk:

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "watch",
  "stream": "event",
  "seq": 2,
  "time": "2026-07-31T19:10:51Z",
  "event": "job.progress",
  "project": "prod",
  "target": { "kind": "scan_job", "id": "job-91c2", "name": "nightly replay" },
  "message": "'nightly replay' job job-91c2 chunk 4 of 18 (22.2%) collecting 2026-07-05T00:00:00Z..2026-07-06T00:00:00Z, 2m elapsed.",
  "data": {
    "scan_config_id": "scan-1",
    "scan_name": "nightly replay",
    "status": "running",
    "error_message": null,
    "mode": "metrics_replay",
    "replay_progress_phase": "collecting",
    "replay_chunks_total": 18,
    "replay_chunks_completed": 4,
    "replay_progress_percent": 22.2,
    "replay_current_chunk_index": 4,
    "replay_current_chunk_from": "2026-07-05T00:00:00+00:00",
    "replay_current_chunk_to": "2026-07-06T00:00:00+00:00",
    "replay_chunk_interval": "1d",
    "time_from": "2026-07-01T00:00:00+00:00",
    "time_to": "2026-07-31T00:00:00+00:00",
    "created_at": "2026-07-31T19:08:41Z",
    "started_at": "2026-07-31T19:08:41Z",
    "completed_at": null,
    "updated_at": "2026-07-31T19:10:51Z",
    "elapsed_seconds": 130
  }
}
```

`replay_chunks_completed`, `replay_progress_phase` and the rest are the worker's
own key names, unrenamed on purpose: the same string is greppable in the
backend's replay task and in this output, so there is no second spelling to
drift. Two fields are `watch`'s own rather than the job response's:
`elapsed_seconds`, the age of the job at `time`, and `scan_name`, resolved from
the scan listing so a consumer does not need a second lookup to name the config.
`target.name` carries the same name.

:::note Timestamps inside `data` are verbatim, and not all of them match `time`
The envelope's `time` is normalized by the CLI. Everything inside `data` is
copied **exactly as the API returned it** and is never reformatted, which is why
the job's own `started_at` ends in `Z` (it comes from the response model) while
the replay block's `replay_current_chunk_from` ends in `+00:00` (it comes from
the worker's `result_summary`). Parse these values; do not string-compare them,
and do not assume one spelling.
:::

**`diagnostic`** — a read that did not come back. This line is why a non-200 can
never be mistaken for an empty result:

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "watch",
  "stream": "diagnostic",
  "seq": 7,
  "time": "2026-07-31T19:10:51Z",
  "event": "poll.degraded",
  "project": "prod",
  "target": null,
  "message": "signals read failed: HTTP 500 on /projects/{slug}/anomalies/signals. Signal lines are suspended until it recovers - no signal lines does NOT mean no signals.",
  "data": {
    "section": "signals",
    "path": "/projects/{slug}/anomalies/signals",
    "status_code": 500,
    "error": "HTTP 500",
    "consecutive_failures": 1,
    "target": "prod"
  }
}
```

`section`, `path`, `status_code` and `error` are deliberately the key names
`doctor` uses for `endpoint_unexpected_status`, so an extractor written for one
works on the other unchanged. Note that `data.target` on this line is the
**stream's** reference — a project slug, or `slug/scan_config_id` for the `jobs`
section — and is unrelated to the envelope's `target`, which stays `null` on
every diagnostic line.

`poll.degraded` has a second shape, for a full window in which every row was
new: the same keys, with `status_code` and `error` `null` and
`consecutive_failures` `0`, plus `"window_full": true` and `"window"` holding
the limit that was hit. Nothing failed in that case — older rows may simply have
been pushed out between polls.

`poll.recovered` closes a `poll.degraded` run, and its `data` is
`section`, `path`, `failed_polls`, `gap_seconds` and `events_during_gap` — the
last being the number that tells you whether the quiet stretch was `watch` being
blind or the instance being calm.

### `scans list` document

The shared envelope plus a `projects` array. Each project carries `slug`,
`name`, `is_demo`, `scans` and `errors`, and **all five are always present** —
`scans` is `[]` when the listing failed, and the `errors` entry beside it is
what says so.

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "scans list",
  "generated_at": "2026-07-31T19:12:51Z",
  "duration_ms": 31,
  "requests": 3,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "unknown"
  },
  "projects": [
    {
      "slug": "prod",
      "name": "Prod",
      "is_demo": false,
      "scans": [
        {
          "id": "scan-1",
          "name": "prod events",
          "interval": "1h",
          "time_column": "event_time",
          "data_source_id": "ds-1",
          "event_type_id": "et-1",
          "event_type_column": "event_name",
          "event_name_format": "snake_case",
          "replay_chunk_interval": "1d",
          "scan_lookback_hours": 24,
          "created_at": "2026-06-01T09:14:00Z",
          "updated_at": "2026-07-30T11:02:00Z",
          "dispatchable": true
        }
      ],
      "errors": []
    },
    {
      "slug": "mobile",
      "name": "Mobile",
      "is_demo": false,
      "scans": [],
      "errors": [
        {
          "section": "scans",
          "endpoint": "/projects/mobile/scans",
          "status_code": 403,
          "message": "Forbidden (403): the API key lacks the required scope (tk_r_ keys cannot write), is scoped to a different project, or the backing user role is insufficient. API detail: Not authorized for project"
        }
      ]
    }
  ]
}
```

Those twelve keys plus `dispatchable` are **the whole projection** — the same
one the MCP `list_scans` tool returns. A key the API did not return is absent
rather than null, so test for presence before reading `scan_lookback_hours` on
an old instance. `dispatchable` is the CLI's own field, not the API's: it is
`interval` and `time_column` both being set, which is the dispatcher's own
selection predicate.

`errors[]` entries are `{section, endpoint, status_code, message}`, and
`endpoint` is the **concrete** path that failed — not its template — because an
operator listing six projects cannot act on a message that does not say which
one. `status_code` is `null` when nothing answered at all.

### `scans jobs` document

`project`, `scan` (`{id, name}`), the `limit` that was **requested**, and `jobs`
— `ScanJobResponse` rows **verbatim, newest first**. Nothing is trimmed here:
`result_summary` carries the replay chunk counters `watch` reads, and
`error_message` is the whole answer to *why did it fail*.

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "scans jobs",
  "generated_at": "2026-07-31T19:12:51Z",
  "duration_ms": 31,
  "requests": 2,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "unknown"
  },
  "project": "prod",
  "scan": { "id": "scan-1", "name": "prod events" },
  "limit": 3,
  "jobs": [
    {
      "id": "job-91c2",
      "status": "running",
      "created_at": "2026-07-31T19:08:41Z",
      "completed_at": null,
      "error_message": null
    }
  ]
}
```

`limit` is what was asked for. Compare it against `jobs | length` before
concluding a config has no older history.

### `drifts list` document

`status_filter` echoes the `--status` that produced the list, and each project
reports its **own** budget spend:

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "drifts list",
  "generated_at": "2026-07-31T19:12:51Z",
  "duration_ms": 31,
  "requests": 3,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "unknown"
  },
  "status_filter": "all",
  "projects": [
    {
      "slug": "prod",
      "name": "Prod",
      "is_demo": false,
      "event_types_total": 17,
      "event_types_examined": 17,
      "truncated": false,
      "drifts": [
        {
          "id": "drift-1",
          "field_name": "cart_value",
          "drift_type": "type_changed",
          "status": "open",
          "detected_at": "2026-07-28T04:10:00Z",
          "event_type_name": "app.screen_view",
          "untriaged": true
        }
      ],
      "errors": [
        {
          "section": "drifts",
          "endpoint": "/projects/prod/event-types/et-9/drifts",
          "status_code": 404,
          "message": "Not found (404): Event type not found"
        }
      ]
    },
    {
      "slug": "mobile",
      "name": "Mobile",
      "is_demo": false,
      "event_types_total": 240,
      "event_types_examined": 183,
      "truncated": true,
      "drifts": [],
      "errors": []
    }
  ]
}
```

A drift row is the API's `SchemaDriftResponse` **verbatim** — all fourteen
fields, because `resolved_by` and `resolution_note` are how an accidental field
deletion gets traced — plus the two facts the API cannot carry:
`event_type_name`, resolved from the event-type listing so a consumer needs no
second lookup, and `untriaged`, this run's evaluation of *open, or snoozed past
its snooze*.

`event_types_examined` and `truncated` are **per project**, deliberately: the
budget is spent round-robin, so one instance-wide ratio would name no project,
and *"we did not look there"* is only useful when it says where.

:::warning `"drifts": []` is not "no drifts"
Not on its own. It means "no drifts **matching `status_filter`** among the
`event_types_examined` event types whose reads succeeded". Check `errors`,
compare `event_types_examined` with `event_types_total`, and check the process
exit code. The human output prints all three on one screen for exactly this
reason.
:::

### `events` and `plan` documents

The eight read verbs share **one document shape**. `items` holds the rows
whichever verb produced them — including `events show`, which puts its single
event there rather than inventing a second shape for the one command that
returns exactly one thing. `jq '.items[]'` therefore works across the whole
group.

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "events list",
  "generated_at": "2026-08-01T09:12:51Z",
  "duration_ms": 24,
  "requests": 1,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "unknown"
  },
  "project": "prod",
  "branch": null,
  "kind": "event",
  "total": 412,
  "offset": 0,
  "limit": 2,
  "truncated": true,
  "meta": {},
  "items": [
    {
      "id": "evt-1",
      "name": "app.screen_view.viewed",
      "status": "live",
      "event_type_id": "et-1",
      "last_seen_at": "2026-07-31T19:00:00Z",
      "drift_count": 2,
      "tags": [{ "id": "tag-checkout", "name": "checkout" }],
      "field_values": [
        { "id": "fv-1", "field_definition_id": "fd-1", "value": "checkout" }
      ],
      "meta_values": []
    }
  ]
}
```

Every key above is present on all eight, so a consumer never tests for one
before reading it.

| Key | Meaning |
|-----|---------|
| `project` | The slug that was read. Always exactly one. |
| `branch` | `{id, name}` when `--branch` was passed, `null` when it was not. `null` means "no branch was named", not "this is main" (and on `plan revisions`, which lists the whole project, not "these rows are main's": each row carries its own `branch_id`): `--branch main` reads the live plan and still carries main's own id and name, so branch on whether the flag was given rather than on `null` — see [`--branch`](#the---branch-flag). |
| `kind` | What one member of `items` **is**: `event`, `event_type`, `field`, `property`, `branch`, `revision` or `search_result`. Branch on this, never on `command`'s wording. |
| `total` | The count the API reported **before** paging, or `null` where the route reports none. |
| `offset` / `limit` | What was requested, or `null` where the route takes no such parameter. `plan search` has no offset; `plan types`, `plan fields` and `plan branches` page nothing at all. |
| `truncated` | Whether rows were left behind. The route's own answer where it reports one — `plan search` does, and it is exact; otherwise whether `total` exceeds `offset` plus the rows returned; and where a route reports neither, whether the page filled. Derived here so nobody has to do that arithmetic twice. |
| `meta` | Facts the **route** reported about the answer rather than about a row. `{}` on seven of the eight; `{"semantic_used": bool}` on `plan search`. |
| `items` | The API's own objects, **verbatim**. |

:::warning `"truncated": true` is not an error, and `"items": []` is not "none exist"
Truncation is rows left behind: a full page with more behind it, or a route that
says outright it dropped ranked hits. The exit code stays 0, because nothing
failed — the CLI asked for a page and got one. A loop that reads
`items` and stops without checking `truncated` will silently process the first
`limit` rows of a catalog forever.

`"items": []` means "nothing matched **these filters** on **this branch**". A
failed read never reaches this document at all: these verbs read one resource of
one project, so a refusal is exit 1 with the client's message and no JSON.
:::

:::note Rows are verbatim, and that is a decision
`scans list` trims its rows because `base_query` is kilobytes of free-text SQL
that answers no operational question. Nothing here is trimmed, for the opposite
reason: a CLI writes to a pipe, where a dropped field is one you have to go and
fetch again with a second command.

The MCP server does trim the same payloads — `list_events` returns nine keys per
event, not thirty. That is a statement about a *model's* context budget, where
every token is paid for on every turn, and it stays with that consumer. If these
documents ever start trimming, it is a contract change and it will be announced
as one.
:::

### Mutation documents

`scans run`, `scans cancel`, `drifts dismiss`, `drifts reopen`, `annotate` and
`docs push` share one shape. **Every key is present on every one of them**, `null` where it does not apply, so a consumer
never has to test for existence before reading — the same rule the `doctor`
summary follows.

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "drifts dismiss",
  "generated_at": "2026-07-31T19:12:51Z",
  "duration_ms": 31,
  "requests": 1,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "unknown"
  },
  "dry_run": false,
  "request": {
    "method": "POST",
    "path": "/projects/prod/event-types/drifts/drift-1/actions",
    "params": {},
    "body": {
      "action": "snooze",
      "note": "waiting on the mobile release",
      "snoozed_until": "2026-08-04T00:00:00Z"
    }
  },
  "project": "prod",
  "scan": null,
  "job_id": null,
  "drift_id": "drift-1",
  "action": "snooze",
  "deduplicated": null,
  "result": {
    "id": "drift-1",
    "field_name": "cart_value",
    "drift_type": "type_changed",
    "status": "snoozed"
  }
}
```

| Key | Meaning |
|-----|---------|
| `dry_run` | `true` when nothing was sent. |
| `request` | What **was** sent, or under `--dry-run` what **would** be. Exactly `method`, `path`, `params`, `body` — never headers, never the API key. `params` drops nulls, so it is what would go on the wire. |
| `project` | The single `--project` slug. |
| `scan` | `{id, name}` for the two `scans` verbs, else `null`. |
| `job_id` | `scans cancel` only, else `null`. |
| `drift_id` | `drifts dismiss` and `drifts reopen` only, else `null`. |
| `action` | `"false_positive"` or `"snooze"` for `drifts dismiss`, else `null`. |
| `deduplicated` | `annotate` only: `false` when the API created the annotation (`201`), `true` when it returned one that already existed (`200`). `null` for every other verb and under `--dry-run`. |
| `result` | The API's response object, verbatim. **`null` under `--dry-run`, always** — nothing was sent, so there is no result, and the absence is the statement. |

For `scans run` the same document carries `"command": "scans run"`,
`"scan": {"id": ..., "name": ...}`, `"action": null`, and `result` is the
created `ScanJobResponse`. **Read `result.status` before you call it a
success**: a `201` with `"status": "failed"` is what a broker outage looks like,
and it is the reason that case exits 1.

For `annotate` it carries `"command": "annotate"`, `scan`, `job_id`, `drift_id`
and `action` all `null`, `request.body` with `"source": "api"`, and `result` is
the `ChartAnnotationResponse`. Read `deduplicated` before you report "annotation
created": a retried job gets `true`, and the `result` it holds is the earlier
annotation.

### `check` document

One document per run, in either mode. `results` holds one row per call site
(static mode) or captured event (payload mode), **the passing ones included**,
so a consumer can count coverage as well as failures. `summary` counts the rows
by status the way the exit code does.

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "check",
  "generated_at": "2026-09-27T09:12:51Z",
  "duration_ms": 412,
  "requests": 1,
  "instance": {
    "base_url": "https://tripl.example.com",
    "base_url_source": "$TRIPL_BASE_URL",
    "api_key_source": "$TRIPL_API_KEY",
    "api_key_scope": "unknown"
  },
  "project": "shop",
  "branch": null,
  "plan_branch": null,
  "mode": "static",
  "strict": false,
  "config": "/home/ci/shop/.tripl/check.yml",
  "files_scanned": 58,
  "skipped": [],
  "summary": { "checked": 214, "ok": 211, "warnings": 1, "errors": 2, "dynamic": 0 },
  "exit_code": 1,
  "results": [
    {
      "status": "error",
      "location": {
        "path": "App/Checkout/PayButton.swift",
        "line": 42,
        "column": 9,
        "end_line": 42,
        "end_column": 87
      },
      "snippet": "Analytics.shared.log",
      "event_type": "se",
      "name": null,
      "fields": { "category": "checkout", "action": "tap", "label": "pay_buton" },
      "properties": null,
      "complete": false,
      "dynamic": [],
      "event_id": null,
      "identity": "checkout:tap:pay_buton",
      "findings": [
        { "code": "unknown_event", "severity": "error", "field": null, "rule": null,
          "message": "The plan has no event of type 'se' 'checkout:tap:pay_buton'",
          "fingerprint": "4c7e…" }
      ]
    }
  ]
}
```

| Key | Meaning |
|-----|---------|
| `project` | The project slug checked against. |
| `branch` | `{id, name}` when a branch was named (by `--branch` or the check configuration), `null` when it was not — the same rule as the [`events` and `plan` documents](#events-and-plan-documents). |
| `plan_branch` | The working plan branch the run asked for and what it read: `{requested, status, used}`. `requested` is the branch's name (the text as given when no branch has it), `status` its review status as the instance stores it (`draft`, `ready_for_review`, `changes_requested`, `approved`, `merged` or `closed`; `null` when no branch has the name), and `used` is `"branch"`, or `"main"` when `--branch-if-exists` read the main plan instead. `null` when no branch was asked for, or the one asked for is main itself. A `status` of `merged` or `closed` with `used: "branch"` is the run the text output warns about. `branch` above stays what was read, so it is `null` when `used` is `"main"`. With a plan branch pattern, and only then, it also holds `pattern`: `{pattern, name, match}`, the regular expression, the name it was applied to, and what it found (`null` for nothing; `requested` is then `name` and `used` is `"main"`). With `used` `"branch"`, and only then, it also holds `merged_with_main`: `null` when no call was sent, else `{used, unavailable, message, behind_main, main_changed, conflicts}`. `used` is `true` when the calls were judged against the branch merged into current main ([how](../integrate/tripl-check.md#plan-branch-merged)); when `false`, `unavailable` says why: `no_base`, `incomplete_base` or `update_blocked` (the instance's reasons, worded in `message`), `branch_ended` (a merged or closed branch, not asked), `main`, or `server_too_old` (an instance older than the merge, which judged the branch as it stands). `behind_main` is whether main changed since the branch opened (`null` when unknown), `main_changed` whether main changed during the run, and `conflicts` lists every field both sides changed: `{entity_type, name, label, parent, field, kind, taken, stored_choice, affects_check}`, `field` being `@presence` when one side deleted the entity, `kind` one of `changed_on_both`, `added_on_both`, `presence` and `identity_clash`, `taken` the version the check used (`branch`; `main` for a choice stored on the branch, or for an event's `status` the merge keeps as main's; `both` for an identity clash), and `affects_check` whether the field can change a verdict at all. |
| `mode` | `"static"` or `"payloads"`. |
| `strict` | Whether `--strict` was given. |
| `config` | The path of the check configuration that was read (as given to `--check-config`, or the absolute path of the one found), or `null` when none was (payload mode without a config file). |
| `files_scanned` | How many source files the static scan read. `0` in payload mode. |
| `skipped` | The configured files the static scan did not read, each `{path, reason}`: `too_large` (over 2 MB, usually generated or bundled code) or `unreadable`. Empty in payload mode. |
| `summary` | `checked` (every row), and the rows by status: `ok`, `warnings`, `errors`, `dynamic`. With markers (see below), also `suppressed` (the findings a marker waives) and `failing` (the rows that fail the run). |
| `exit_code` | The process exit code: `1` when a row fails the run (an `error` row, or with `strict` a `warning` row, unless a marker suppresses every finding behind its status) or, with `--strict-suppressions`, a marker does; else `0`. |
| `results[].status` | `ok`, `warning` or `error` (the worst finding's severity), or `dynamic`: nothing about the call was readable, so nothing was sent for it. With `--strict` a `dynamic` call, and an otherwise clean row with an `info` finding, becomes a `warning`. |
| `results[].location` | `path`, `line`, `column`, `end_line`, `end_column`. In static mode, the call's span, with 1-based lines and columns and `path` relative to the scan root (the check configuration's `root`, by default the directory that holds `.tripl/`). In payload mode, `path` is the `--payloads` argument as typed, relative to the working directory the command ran in (`<stdin>` for `-`), `line` is the NDJSON line (or `1` for an event in a JSON array), and `column`, `end_line` and `end_column` are `null`. |
| `results[].snippet` | Static mode: the callee or selector as matched, for example `Analytics.shared.log`. Payload mode: `event N` (the 1-based position) for an event in a JSON array, else `""`. |
| `results[].event_type` / `name` | The plan event type name and the event name as read from the call or payload; either may be `null`. |
| `results[].fields` | Field name to value, as sent for validation. A `null` value is dynamic, not missing. |
| `results[].properties` | The literal property dictionary, or `null` when there was none. |
| `results[].complete` | `true` for a payload (a whole event, so a missing required field is an error), `false` for a call site. |
| `results[].dynamic` | The targets whose value was only known at runtime: `name`, `properties`, or field names. A field named like a reserved target is `field:<name>` (`field:name`, `field:properties`), as in a call spec and in `check --list`, so it is never read as the event's name or its properties. |
| `results[].event_id` / `identity` | The plan event the item resolved to, and the identity it was matched by, with `${…}` holes for parts only known at runtime. `event_id` is `null` when nothing matched; both are `null` for a row that was never sent. |
| `results[].findings[]` | `code`, `severity` (`error`, `warning` or `info`), `field` (the plan field concerned, or `null`), `rule` (the policy rule a `policy_violation` breaks, such as `naming.event`; `null` for every other code), a prose `message`, and a `fingerprint`: the finding's line-free identity, the same value as in the SARIF and Code Quality reports (see [Fingerprints](../integrate/tripl-check.md#output)). Select on `code`: the codes are the validator's plus the CLI's own `dynamic_value` (with `--strict`), `oversize_value` (a value over the validator's size limits, sent as `null`), `no_verdict`, and the lint's `name_characters`, `name_pattern` and `duplicate_constant` (only with a [`lint:` section](../integrate/tripl-check.md#lint) in the check config). |

**Suppression keys.** When the static scan read at least one
[`tripl-check-ignore` marker](../integrate/tripl-check.md#suppress), the
document also carries the keys below, each always present with the type shown.
With no marker in the scanned files (and always in payload mode) none of them
is present, and the document is the one above.

| Key | Meaning |
|-----|---------|
| `suppressions[]` | Every marker the scan read, in file order: `location` (`path`, `line`, `column` of the keyword), `targets` (`[{code, field, rule}]`, `field` `null` for any field, `rule` `null` unless the marker names one as `code@rule`), `reason` (the text after `--`, or `null`), `used` (whether it covers a finding with a code it lists in this run; two markers on one call can both be used, though a finding's `suppression` names only the first) and `problem` (`null`, or why it suppresses nothing: `no_codes`, `bad_rule` for a `code@rule` whose rule cannot be read, `not_suppressible` for `no_verdict`, or `no_reason`). |
| `summary.suppressed` | How many findings a marker waives. |
| `summary.failing` | How many rows fail the run. |
| `results[].fails` | Whether the row fails the run. `status` stays the plan's verdict: an `error` row whose findings are all suppressed has `fails: false`. |
| `results[].findings[].suppression` | `null`, or the marker that waives the finding: `{reason, location: {path, line, column}}`. |
| `results[].findings[].fails` | Whether the finding fails the run on its own: an error (or, with `strict`, any finding) that no marker waives. |

With `--strict-suppressions`, and only then, `summary.failing_suppressions`
(present even with no marker, and absent under `--write-baseline`, which
ignores the flag) counts the markers that fail the run, and each
`suppressions[]` entry gains `fails`, whether it is one of them.
`summary.failing` still counts rows alone, so `exit_code` can be `1` with
`failing` at `0`: a marker failed the run.

**Gate keys.** With `--new-from-rev` or `--new-from-patch` (and a gate that
ran: an empty `REF` runs none), the document also carries the keys below, each
always present with the type shown; `exit_code` is then the gated one. Without
either flag none of them is present. `summary.failing`, `results[].fails` and
`results[].findings[].fails` are the ones in the table above, present under a
gate even with no marker.

| Key | Meaning |
|-----|---------|
| `gate` | What the gate compared: `source` (`"rev"` or `"patch"`), `rev` (the `REF` as given, or `null`), `base` (the commit SHA it named, or `null`), `patch` (the `--new-from-patch` argument, `-` for stdin, or `null`), `changed_files` (files the diff changes), `changed_items` (rows the change made new or changed), `unreconstructable` (files the scan reads that the diff did not fit, or that git is told not to look at and that differ from what git has, and each submodule it moves, ending in `/`, each counted as changed throughout), `unmapped` (paths the diff names that the checkout does not have; with any, every row counts as changed), `untracked` (scanned files git does not track, `--new-from-rev` only; every call in them is new), `plan_branch` (`null`, or under `--branch` `{compared, caused}`: the unchanged rows validated against main too, and the findings main does not have), `failing` (rows that fail the run) and `not_new` (rows that would fail without the gate and do not with it). |
| `summary.failing` | How many rows fail the run. |
| `results[].in_change` | Whether the change made the row new or changed: a new call, an edited one, or one whose values changed through a constant or an `enums:` file. `status` stays the plan's verdict. |
| `results[].fails` | Whether the row fails the run. |
| `results[].findings[].in_change` | Whether the finding is new in the change: every finding of a changed row, and one at an unchanged row that the plan branch caused. |
| `results[].findings[].cause` | `null`, or `"plan_branch"` for a finding at an unchanged row that main does not have, or has at a lower severity. |
| `results[].findings[].fails` | Whether the finding fails the run: severe, not suppressed, and new in the change (`no_verdict` fails whatever the gate says). |

**Baseline keys.** With `--baseline`, `--write-baseline` or
`--prune-baseline`, the document also carries the keys below, each always
present with the type shown; `exit_code` is then the one the baseline left.
Without them none is present. `summary.failing`, `results[].fails` and
`results[].findings[].fails` are the ones in the tables above, present with
a baseline even with no marker and no gate.

| Key | Meaning |
|-----|---------|
| `baseline` | What the baseline held and this run matched: `path` (the file as given), `action` (`"check"`, `"prune"` or `"write"`), `entries` and `findings` (the file's entries and the findings they hold, counts summed: as read, or as written), `baselined` (this run's findings the file holds), `stale` (the file's findings this run did not have; without `--strict`, its `dynamic_value` entries are left out, as only `--strict` reports them), `pruned` (under `--prune-baseline`, the findings dropped from the file, `0` when none, else `null`) and `not_pruned` (why `--prune-baseline` left the file alone, else `null`). |
| `results[].findings[].baselined` | Whether the baseline holds the finding, so it does not fail the run. Always `false` for a suppressed finding and for `no_verdict`. |
| `results[].findings[].fails` | With a baseline: severe, not suppressed, not baselined, and, under a gate too, new in the change. |

Pinned to a plan revision (`--revision`, or `revision` in the check
configuration), and only then, the document has a `plan` key: `revision` (the
id), `plan_hash` (the hash of that revision's content) and `created_at` (when
it was taken). Two runs with the same `plan_hash` were judged by the same plan.

With `--coverage`, and only then, the document has a `coverage` key:

| Key | Meaning |
|-----|---------|
| `coverage.statuses` | The event statuses counted: `["ready_for_dev", "implemented", "live"]`. |
| `coverage.planned` / `coverage.found` | The planned events of the scanned event types, and how many of them a call of this run matched. `planned` is `found` plus the lengths of the next two lists. |
| `coverage.not_found[]` | The events no call sends: `{event_id, name, event_type, status}`, in plan order. |
| `coverage.maybe_dynamic[]` | The events a call the scan could not fully read may send, in the same shape. See [Plan coverage](#tripl-check-coverage). |
| `coverage.not_scanned` | Event type name to its number of planned events, for the types the check configuration has no call spec for. |
| `coverage.unread_calls` | The calls that matched no event and have a value the scan did not read. |

With `--upload`, and only then, the document has an `upload` key: whether
tripl recorded the run, and as what. A failed upload is `ok: false`, and
`exit_code` is the check's own either way.

| Key | Meaning |
|-----|---------|
| `upload.ok` | Whether tripl recorded the run. |
| `upload.error` | Why it did not (a refused key, an outage, a run of more than 5,000 calls), or `null`. |
| `upload.run_id` | The id tripl gave the run, or `null` when nothing was recorded. |
| `upload.current` | Whether the run became what "used in code" shows: `true` for the newest default-branch run of its repository and check directory, `false` for a run that went to the history only (another ref, a merge request, or a default-branch run older than the current one), `null` when nothing was recorded. |
| `upload.repository` / `upload.check_root` | The repository as the CI names it, and the check directory: the check configuration's `root` relative to the repository root (`.` for the root), or the configuration file's own path when it is not that directory's `.tripl/check.yml`. |
| `upload.commit_sha` / `upload.ref` / `upload.default_branch` / `upload.merge_request` | What was sent for the run, from the CI's variables (`default_branch` is `null` when none was known). |
| `upload.calls` | How many calls the run has. |

With `--format sarif` stdout carries a SARIF 2.1.0 log instead, and none of the
keys above: each finding is a result whose `ruleId` is its `code`.

### `check --list` document

`tripl check --list --json`: what the scan read from every call the check
configuration matches, and why a value was not read. It talks to no instance,
so it has no `requests` and no `instance`. Every key below is always present,
with the type shown. Trimmed to one call of each list:

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "check --list",
  "generated_at": "2026-10-22T09:12:51Z",
  "duration_ms": 640,
  "project": "shop",
  "config": "/home/ci/shop/.tripl/check.yml",
  "root": "/home/ci/shop",
  "truncated": false,
  "files_scanned": 2,
  "skipped": [],
  "lint": false,
  "summary": {
    "calls": 4, "items": 4, "fully_read": 2, "not_sent": 2,
    "dynamic": { "name": 2, "properties": 1 },
    "reasons": {
      "name": { "parameter": 1, "parameter_property": 1 },
      "properties": { "parameter": 1 }
    },
    "targets": { "event": { "name": 4, "properties": 2 } },
    "default_label_fields": {},
    "lint": {},
    "suppressions": { "markers": 1, "invalid": 0, "no_call": 0, "calls_covered": 1 }
  },
  "calls": [
    {
      "location": { "path": "app/Tracking.kt", "line": 10, "column": 9, "end_line": 10, "end_column": 42 },
      "snippet": "analytics.logEvent",
      "event_type": "event",
      "read": {
        "name": { "kind": "dynamic", "text": null, "choices": [], "entries": null,
                  "reason": "parameter", "expression": "event",
                  "declared": { "function": "track", "line": 9, "type": null } },
        "fields": {},
        "properties": { "kind": "dynamic", "text": null, "choices": [], "entries": null,
                        "reason": "parameter", "expression": "params",
                        "declared": { "function": "track", "line": 9, "type": null } },
        "unmapped": [],
        "object_argument": null,
        "from_spec": {}
      },
      "dynamic": { "name": "parameter", "properties": "parameter" },
      "items": [ { "name": null, "fields": {}, "properties": null, "sent": false } ],
      "lint": [],
      "suppressions": []
    }
  ],
  "suppressions": [
    {
      "location": { "path": "app/checkout/CheckoutScreen.kt", "line": 5, "column": 12 },
      "text": "tripl-check-ignore[unknown_field:cart] -- the plan gains cart next release",
      "targets": [ { "code": "unknown_field", "field": "cart", "rule": null } ],
      "reason": "the plan gains cart next release",
      "problem": null,
      "calls": 1
    }
  ],
  "forwarders": [
    {
      "function": "track",
      "location": { "path": "app/Tracking.kt", "line": 9 },
      "parameters": [
        { "name": "event", "index": 0, "label": "event", "targets": ["name"],
          "object_argument": false },
        { "name": "params", "index": 1, "label": "params", "targets": ["properties"],
          "object_argument": false }
      ],
      "calls": 1,
      "callers": { "same_file": 0, "same_file_matched": 0, "other_files": 1, "other_files_matched": 0,
                   "first_unmatched": { "path": "app/checkout/CheckoutScreen.kt", "line": 7, "column": 9 },
                   "other_files_same_language": 1, "other_files_same_language_matched": 0,
                   "first_unmatched_same_language": { "path": "app/checkout/CheckoutScreen.kt", "line": 7, "column": 9 } },
      "language": "kotlin"
    }
  ],
  "unmatched": [
    {
      "method": "relay", "receivers": { "": 1 }, "signal": "constant", "calls": 1,
      "first": { "path": "app/checkout/CheckoutScreen.kt", "line": 19, "column": 9 },
      "example": "relay(Events.CHECKOUT_STARTED)"
    }
  ]
}
```

| Key | Meaning |
|-----|---------|
| `project` | `--project`, else `project` from the check configuration, else `null`. Only shown: nothing is checked against it. |
| `config` | The path of the check configuration that was read, as in the [`check` document](#check-document), or `null` in discovery mode (no check configuration found, so the whole repository was scanned). |
| `root` | The absolute directory the scan read: the configuration's `root`, or the repository root in discovery mode. Every `path` below is relative to it. |
| `truncated` | `true` when discovery mode stopped at 20000 source files with files left unread. Always `false` with a check configuration. |
| `files_scanned` / `skipped` | As in the [`check` document](#check-document). |
| `lint` | `true` when the check configuration has a [`lint:` section](../integrate/tripl-check.md#lint), so each call's `lint` holds the lint's findings; else `false`. |
| `summary` | Counts of call sites: `calls`; `items`, what `tripl check` would build for them; `fully_read`, the calls with no target left unread (a dictionary entry is no target); `not_sent`, the calls where no name and no field was read, which `tripl check` reports as `dynamic` and sends nothing for (properties alone are not sent). `dynamic` counts per target the calls with a value not read, and `reasons` splits each of those by reason code, so a target's codes add up to its `dynamic` count. `targets` counts per event type and target the calls that pass a value for it, read or not. `default_label_fields` lists per event type, each once, the fields a labelled argument reached only because its call spec has no `args:`. `lint` counts per lint code the calls with a finding of it (`{}` without a `lint:` section). `suppressions` counts the `tripl-check-ignore` markers: `markers`, all that were read; `invalid`, the malformed ones; `no_call`, the valid ones that cover no matched call; and `calls_covered`, the call sites at least one valid marker covers. |
| `calls[]` | One per matched call site, in scan order. `location` and `snippet` as in the [`check` document](#check-document). `read` holds a value per target: `name` and `properties` (`null` when the call passes nothing for it), `fields` (field name to value), `unmapped`, the labels (or `#N` positions) of the arguments the call spec maps to no target, `object_argument` (below), and `from_spec`, which maps each target whose value the call spec gives instead of reading it from one argument to the key that gives it: `set` for a [constant value](../integrate/tripl-check.md#fixed-values), `compose` for one [built from several arguments](../integrate/tripl-check.md#composed-fields) (`{}` when every value came from one argument). `dynamic` maps each target not read to one reason code, `{}` for a call fully read; a dictionary entry not read is no target, and keeps its reason in its own value under `entries`. `items` are what `tripl check` would send for the call, within the validator's size limits: `name`, `fields`, `properties`, and `sent`, which is `false`, and the call counts in `not_sent`, when no name and no field was read: properties alone are not sent. `lint` lists the [lint](../integrate/tripl-check.md#lint)'s findings on the call, each `{code, severity, field, message}` as in the [`check` document](#check-document), whether or not a marker suppresses one (`suppressions` holds the markers that cover the call); `[]` without a `lint:` section. |
| `calls[].read.object_argument` | The call's `object_arg` argument when the scan could not read it, as a `dynamic` value. Its `reason` is refined from the function the call sits in, the way a target's is: `parameter`, `parameter_property` or `local` with `declared` set to that function and line, else the argument's own reason with `declared` `null`. `null` when the call spec has no `object_arg`, or the call passes nothing there or a value the scan read (a literal, `null`). It is set also on a call whose name is read; the text names it on a `not passed` line and, when it is a parameter, in the function's `forwarders` row. |
| `calls[].suppressions[]` | The valid `tripl-check-ignore` markers that cover the call, in file order, `[]` when none does: `location` (`{path, line, column}` of the marker's keyword), `targets` (`{code, field, rule}` each, `field` `null` for a code waived on any field, `rule` `null` unless the marker names one as `code@rule`) and `reason`. They are the markers `tripl check` would let waive a finding on the call; whether one does takes the verdicts, which `--list` does not ask for. |
| `suppressions[]` | Every `tripl-check-ignore` marker the scan read, in scan order, `[]` when there is none: `location`, `targets` and `reason` as above (`reason` is `null` when the marker gives none), `text` (the marker as written, from the keyword on), `problem` (`null` for a valid marker, else `no_codes`, `bad_rule`, `not_suppressible` or `no_reason`, as above) and `calls`, the number of matched calls it covers, 0 for a malformed one. The [`check` document](#check-document) has a `suppressions[]` too, with `used` in place of `calls` and no `text`: `used` says whether the marker waived a finding, which only a run with verdicts knows. In discovery mode nothing matches, so every `calls` is 0. |
| `forwarders[]` | The functions whose own parameter is a value a matched call could not read (reason `parameter`), as a target's value or as the call's `object_arg` argument: add a call spec for each. `function` is the name its callers write: a Swift `init`'s or a TypeScript `constructor`'s is its type's (a value's `declared.function`, like the reason line in the text, still says `init` or `constructor`, and `declared.type` names the type), and one in an anonymous class is not listed. `location` is the declaration's `path` and `line`, and `language` that file's language (`swift`, `objc`, `kotlin`, `java` or `ts`, which takes in JavaScript). `parameters` are the forwarded ones, `{name, index, label, targets, object_argument}`, where `label` is what a caller writes (a Swift argument label, a Kotlin parameter name, else `null`), `targets` are the targets the parameter reaches as a value, and `object_argument` is `true` when a tracking call takes it whole as its `object_arg` argument (`calls[].read.object_argument`); `targets` is `[]` for a parameter forwarded only that way. When `object_argument` is `true` and `label` is not `null`, a call spec for the function reads the object only from the callers that write no label: `object_arg:` does not read a labelled argument. `calls` counts the tracking calls in the function that forward one. `callers` counts the calls of that name, leaving out those in the function's own body: `same_file` and `same_file_matched` in its own file, `other_files` and `other_files_matched` elsewhere, and `first_unmatched` (`{path, line, column}` or `null`), the first one no call spec matches, in its own file first. A Swift `ScreenView.init(screen: name)` or `ScreenView.self.init(screen: name)` is a call of `ScreenView`, and so is an implicit `.init(screen: name)` whose declaration names the type (`let view: ScreenView = .init(screen: name)`; see the forwarders section of the `tripl check` page). They are counted by name alone, so in its own file and elsewhere a call of another function of the same name counts too, a tracking call named like it included. `other_files_same_language`, `other_files_same_language_matched` and `first_unmatched_same_language` count the same way, but only the calls elsewhere in files of the function's own `language`, which the text line shows and the list is ordered by (most unmatched first, after those in its own file): a function of the same name in another language is no caller. A Java call of a Kotlin function, or an Objective-C one of a Swift function, is left out of them too, so the counts by name stay as they were. |
| `unmatched[]` | The calls that look like tracking but match no call spec, grouped by method (the callee's last segment, or an Objective-C selector). `receivers` counts what came before the method (`""` for a bare call), `signal` says why the calls look like tracking, `calls` counts them, `first` locates the first one, and `example` is its source on one line, at most 80 characters. Groups with signal `constant` come first, then the rest by `calls`. |

A target is keyed the way a call spec writes it: `name`, `properties`, a
field's name, or `field:<x>` for a field named like a reserved target
(`field:name`, `field:properties`), so that it never reads as the event's name.
That holds in `summary`, `calls[].dynamic` and
`forwarders[].parameters[].targets`; `calls[].read.fields` and
`calls[].items[].fields` keep the field's own name.

A value is `{kind, text, choices, entries, reason, expression, declared}`, with
every key present:

| Key | Meaning |
|-----|---------|
| `kind` | `text` (a literal), `template` (text with `${…}` holes for its interpolated parts), `choices` (one of several literals), `entries` (a dictionary), `dynamic` (not read) or `absent` (an entry given as `null` or `nil`). |
| `text` | The text, for `text` and `template`; else `null`. |
| `choices` | The literals, for `choices`; else `[]`. |
| `entries` | Key to value, for `entries` (`{}` for an empty literal); else `null`. |
| `reason` | Why a `dynamic` value was not read: one of the codes below. Else `null`. |
| `expression` | A `dynamic` value as written, at most 60 characters. Else `null`. |
| `declared` | `{function, line, type}` for the codes `parameter` and `parameter_property` (the function the call sits in, and its declaration line) and `local` (that function, and the local's line). `function` is the name it is declared with, so a Swift initializer is `init` and a TypeScript one `constructor`; for those, `type` is the type it belongs to, the name its callers write (`ScreenView`), and it is `null` for any other function. `declared` is else `null`, and always `null` on an entry. |

The reason codes. The first eight come from reading the argument. The next three
refine a `variable` from the function the call sits in, a hint read from the
source and never a verdict; an `unknown_constant` or `ambiguous_constant`
that names a parameter is refined too, a bare one such as `kEvent` into
`parameter` and a path through one such as `kEvent.name` into
`parameter_property`, but never into `local`. The last two are about the
target, not a value:

| Code | Meaning |
|------|---------|
| `variable` | A variable the scan does not follow (a property, a lambda parameter, a captured variable), not a constant. |
| `unknown_constant` | A constant or enum case the scan could not resolve: its file is not under `sources` or `enums`, or the case has no string raw value. A name that starts with an upper-case letter, or with `k` and one (`kFIREventSelectContent`), reads as a constant. A bare one that names a parameter of the function the call sits in is `parameter` instead, and a path through such a parameter (`kEvent.name`) is `parameter_property`; a Swift shorthand such as `.home` never is. A local of that name set to a constant is read; any other local of that name does not make it `local`, because the local may be in a block that closed before the call. |
| `ambiguous_constant` | Such a constant that resolves in several objects to different values (`.home` in two enums, `HOME` at file scope in two files), which the field the value goes to does not tell apart. Plain `tripl check` sends it as dynamic, with no finding of its own. |
| `format` | A printf-style format the scan does not fill in: a template it cannot read, a conversion other than a plain `%s`, `%d` or `%@` (a flag, a width or a precision included), arguments the conversions do not use up exactly, an argument that is a dictionary or `null`, more than 50 combinations of arguments that are several values, a spread, or a format inside another format. The guide's [Formats and concatenations](../integrate/tripl-check.md#formats) lists the formats it fills in. `expression` is `format of <template>` when the template was read. A call binds tighter than an operator, so `prefix + y.format(z)` is a `concatenation`, not a format, and a comparison, a range or a word operator makes an `expression` (`a < y.format(z)`, `a..y.format(z)`, `a to y.format(z)`). A word operator is any name between two operands in Kotlin, where it is an infix call, and `instanceof`, TypeScript's `in` or Swift's `is` elsewhere. `[NSString stringWithFormat:…]` is one in Objective-C only: in Swift and TypeScript `[…]` is an array or dictionary literal. |
| `function` | A call of a function the scan does not read. It reads one whose every `return` is a string literal, declared like `fun f(): String` or `fun f() = "…"` (Kotlin), `func f() -> String` (Swift), `String f()` (Java), or `function f()`, a method or a `const f = () => "…"` (TypeScript and JavaScript, with no return type or `: string`), in a file under `sources` or `enums`. The guide's [Enum sources](../integrate/tripl-check.md#enum-sources) lists those it does not read, such as an `async` function, one held by a `let`, or two functions of one name with different results. |
| `conditional` | A choice between values the scan does not read: an `if`, `when`, ternary, Java or Swift `switch`, or `?:` or `??` fallback with a branch that is not a constant, or another `switch` (Java's colon form, a TypeScript or Objective-C one). The guide's [Conditionals and locals](../integrate/tripl-check.md#conditionals) lists the ones it reads. |
| `concatenation` | A concatenation the scan does not join: one with no string literal among its parts and a part that is not a constant (`Events.PREFIX + id`, or a number), or one with a part that is a dictionary, or more than 50 combinations of parts that are several values. |
| `expression` | Any other expression: a chained call, an operator, a subscript, a lambda, or a map literal the scan could not read. |
| `parameter` | A parameter of the function the call sits in: the value comes from its callers. |
| `parameter_property` | A property of such a parameter: the value is set where that object is built. |
| `local` | A local variable of that function, declared before the call, that the scan does not read: it reads one declared once with `val`, `let`, `const` or a Java type and set to a constant (see [Conditionals and locals](../integrate/tripl-check.md#conditionals)). |
| `not_passed` | The call passes no name and no field value the scan can read: no argument or object key the call spec maps to one, only null ones, or an object argument that is not a literal, which `read.object_argument` then holds with its own reason (`parameter` when the function around the call passes its parameter on, and is then in `forwarders`). Always reported on `name`. |
| `wrong_shape` | The value has the wrong shape for its target: properties that are not a dictionary, or a name or field that is one. |

The signals: `constant` (an argument is an event-name constant, a path through a
segment named like `Events` that reads as text), `name` (the method's name says
so: it contains `event`, has a word starting with `track`, or is `capture`,
`screen`, `screenView`, `logScreenView` or `logPurchase`; in TypeScript and
JavaScript the rule is narrower: besides those five names, the main cases are
`track` or `tracking` as the first word, an `event` word behind a first word
such as `log` or `send`, and `event` called on a receiver such as `gtag`) and
`receiver` (a tracking vendor's receiver, such as `analytics` or `firebase`,
calls a tracking verb such as `log`, `track` or `send`). The guide's
[Calls that look like tracking](../integrate/tripl-check.md#list-tracking-like)
has the whole TypeScript and JavaScript `name` rule, the methods that never
give `constant` and the event plumbing left out.

### `install` document

A completed first run. Note the two absent keys — no `requests`, no `instance`.

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "install",
  "generated_at": "2026-08-01T09:00:00Z",
  "duration_ms": 74210,
  "directory": "/srv/tripl",
  "app_base_url": "https://tripl.example.com",
  "image": "ghcr.io/tripl-io/tripl",
  "version": "1.5.0",
  "dry_run": false,
  "files": [
    {
      "path": "compose.yaml",
      "action": "create",
      "mode": "0644",
      "note": "",
      "keys": []
    },
    {
      "path": "infra/rabbitmq/rabbitmq.conf",
      "action": "create",
      "mode": "0644",
      "note": "",
      "keys": []
    },
    {
      "path": ".env",
      "action": "create",
      "mode": "0600",
      "note": "",
      "keys": [
        "APP_BASE_URL",
        "TRIPL_IMAGE",
        "TRIPL_VERSION",
        "ENCRYPTION_KEY",
        "SECRET_KEY",
        "POSTGRES_PASSWORD",
        "RABBITMQ_PASSWORD"
      ]
    }
  ],
  "secrets_generated": [
    "ENCRYPTION_KEY",
    "SECRET_KEY",
    "POSTGRES_PASSWORD",
    "RABBITMQ_PASSWORD"
  ],
  "commands": [
    {
      "argv": ["docker", "compose", "pull"],
      "cwd": "/srv/tripl",
      "env": {},
      "returncode": 0
    },
    {
      "argv": ["docker", "compose", "up", "-d"],
      "cwd": "/srv/tripl",
      "env": {},
      "returncode": 0
    }
  ],
  "health": {
    "status": "ok",
    "waited_seconds": 68.4,
    "attempts": 14,
    "last_error": null
  },
  "bootstrap": {
    "has_users": false,
    "registration_enabled": true,
    "email_configured": false,
    "deployment_mode": "self_hosted",
    "email_verification_required": false
  },
  "exit_code": 0
}
```

| Key | Meaning |
|-----|---------|
| `directory` | Always absolute, whatever `--dir` you typed. |
| `app_base_url` | The normalised `--app-url`. Also the origin `health` was polled at. |
| `image` / `version` | What was pinned in `.env`. |
| `dry_run` | `true` when nothing was written and nothing was run. |
| `files[]` | One entry per planned file, in the order they are applied. `path` is relative to `directory`; `action` is one of `create`, `replace`, `append`, `unchanged`, `kept`; `mode` is the mode **asked for**, as a string (`"0600"` — an integer `384` is not a file mode anybody reads); `note` explains a `kept` (`"differs from the version this CLI ships"`, or `"complete"` for a `.env` that already had every key); `keys` holds variable **names** and never values. |
| `secrets_generated` | The **names** of the secrets this run produced. Empty on a re-run that left `.env` alone. There is a test asserting no generated value appears anywhere in this document. |
| `commands[]` | Every **planned** command with `argv`, `cwd`, the env overlay, and `returncode`. A command that was never reached carries `"returncode": null` rather than being omitted — "the pull failed so `up -d` never ran" is exactly the fact you need, and an absent entry would read as "it ran and we lost the code". Empty under `--no-start`. Compose's own output is not here by construction; see [above](#what-actually-runs-and-where-its-output-goes). |
| `health` | `null` when the run never got there (including `--dry-run`). Otherwise `status` is `ok`, `timeout` or `skipped`; `last_error` carries the last probe's own message (`"HTTP 502"`, `"ConnectError"`) and is `null` when it succeeded or was skipped. |
| `bootstrap` | The `/auth/status` body verbatim — `has_users`, `registration_enabled`, `email_configured`, `deployment_mode`, `email_verification_required` — or `null` if it could not be read. A hosted instance always reports `has_users: true`, so the next steps never offer it a first-owner account. That failure never changes the exit code; it only changes the wording of the next steps. |
| `exit_code` | The process exit code, in the document. |

### `upgrade` document

```json
{
  "schema_version": 1,
  "tool": "tripl",
  "tool_version": "0.1.0",
  "command": "upgrade",
  "generated_at": "2026-08-01T09:00:00Z",
  "duration_ms": 51880,
  "directory": "/srv/tripl",
  "current_version": "1.4.0",
  "target_version": "1.5.0",
  "ordering": "upgrade",
  "dry_run": false,
  "backup_command": "backup   cd /srv/tripl && docker compose exec -T postgres \\\n           pg_dump -U tripl tripl | gzip > tripl-1.4.0.sql.gz\n         Take it now. This applies Alembic migrations, which are not reversible.\n         ENCRYPTION_KEY lives in .env, not in that dump - back it up separately.",
  "env_backup": ".env.bak.20260801T090000Z",
  "commands": [
    {
      "argv": ["docker", "compose", "pull"],
      "cwd": "/srv/tripl",
      "env": {"TRIPL_VERSION": "1.5.0"},
      "returncode": 0
    },
    {
      "argv": ["docker", "compose", "up", "-d"],
      "cwd": "/srv/tripl",
      "env": {},
      "returncode": 0
    }
  ],
  "health": {
    "status": "ok",
    "waited_seconds": 47.1,
    "attempts": 10,
    "last_error": null
  },
  "exit_code": 0
}
```

`commands`, `health`, `dry_run`, `directory` and `exit_code` mean exactly what
they mean for `install`. The rest:

| Key | Meaning |
|-----|---------|
| `current_version` | The `TRIPL_VERSION` read out of `.env` before anything ran. |
| `target_version` | Your `--to`. |
| `ordering` | `same`, `upgrade`, `downgrade` or `unknown` — the comparison [above](#how-the-two-tags-are-compared). A `downgrade` never reaches a document; it is exit 2. |
| `backup_command` | The multi-line `pg_dump` block that was printed, verbatim, so a wrapper can show or log the same text. It was **not** run. |
| `env_backup` | The **basename** of the `.env` copy taken before the pin was moved, or `null` if `.env` was never rewritten. Non-null is the fact a rollback needs; it sits next to `.env` in `directory`. |

Note the env overlay on the pull and not on the `up`: that asymmetry is the whole
[ordering rule](#order-of-operations-and-why), and it is visible in the document.

Useful one-liners:

```bash
# Just the failing check ids.
tripl doctor --json | jq -r '.checks[] | select(.status=="fail") | .id'

# Every scan config that is failing, with its last error.
tripl doctor --json \
  | jq -r '.checks[] | select(.id=="scans") | .findings[]
           | select(.code=="scan_config_failing")
           | "\(.target.name)\t\(.evidence.consecutive_failures)\t\(.evidence.last_error)"'

# Projects with open significant signals.
tripl status --json | jq -r '.projects[] | select(.signals.significant_open > 0) | .slug'

# Live chunk progress of every running replay, one line per advance.
# jq reads JSON Lines by default; --unbuffered is what keeps it live.
tripl watch --json \
  | jq --unbuffered -r 'select(.event=="job.progress")
         | "\(.time)\t\(.data.scan_name)\t\(.data.replay_chunks_completed)/\(.data.replay_chunks_total)"'

# The instance events only, with the CLI's own transport trouble excluded.
tripl watch --json | jq -c --unbuffered 'select(.stream=="event")'

# How blind was the run: every gap, with the events that came out of it.
tripl watch --json --duration 3600 \
  | jq -r 'select(.event=="poll.recovered")
           | "\(.data.section)\t\(.data.gap_seconds)s\t\(.data.events_during_gap) events"'

# Every scan config the scheduler will never select, across every project.
tripl scans list --json \
  | jq -r '.projects[] as $p | $p.scans[]
           | select(.dispatchable == false)
           | "\($p.slug)\t\(.name)\t\(.interval // "no interval")\t\(.time_column // "no time column")"'

# Did any project's scan listing fail? Never read the table without this.
tripl scans list --json | jq -r '.projects[] | select(.errors | length > 0) | .slug'

# The newest failed job of one config, with its error.
tripl scans jobs 'prod events' --project prod --json \
  | jq -r 'first(.jobs[] | select(.status=="failed"))
           | "\(.id)\t\(.completed_at)\t\(.error_message)"'

# Untriaged drifts, oldest first, as slug/event-type/field.
tripl drifts list --json \
  | jq -r '.projects[] as $p | $p.drifts[] | select(.untriaged)
           | [.detected_at, $p.slug, .event_type_name, .field_name, .drift_type] | @tsv' \
  | sort

# Projects the drift budget could not finish.
tripl drifts list --json \
  | jq -r '.projects[] | select(.truncated)
           | "\(.slug): \(.event_types_examined) of \(.event_types_total)"'

# What a write WOULD send, as real JSON rather than the human line's repr.
tripl drifts dismiss drift-1 --project prod --dry-run --json | jq '.request'

# Which files an install would touch, before it touches them.
tripl install --app-url https://tripl.example.com --dry-run --json \
  | jq -r '.files[] | "\(.action)\t\(.mode)\t\(.path)"'

# Did the stack come up, and how long did it take to answer?
tripl install --app-url https://tripl.example.com --yes --json \
  | jq -r '"\(.health.status) after \(.health.waited_seconds)s in \(.health.attempts) attempts"'

# Which compose command failed, if one did. null means it was never reached.
tripl upgrade --to X.Y.Z --yes --json \
  | jq -r '.commands[] | select(.returncode != 0) | "\(.argv|join(" ")) -> \(.returncode)"'

# The .env backup to restore from, empty if the pin was never moved.
tripl upgrade --to X.Y.Z --yes --json | jq -r '.env_backup // empty'

# Events your plan calls live that nothing has sent for a month.
tripl events list --project prod --status live --silent-since-days 30 --json \
  | jq -r '.items[] | .name'

# Did that page carry the whole catalog? Never read `.items` without this.
tripl events list --project prod --json | jq '{total, truncated}'

# One event's field values, under the names they set.
tripl events show evt-1 --project prod --json \
  | jq -r '.items[0].field_values[] | "\(.field_definition_id)=\(.value)"'

# Every required field of every event type, as `<type>.<field>`.
tripl plan types --project prod --json | jq -r '.items[].name' \
  | while read -r type; do
      tripl plan fields "$type" --project prod --json \
        | jq -r --arg t "$type" '.items[] | select(.is_required) | "\($t).\(.name)"'
    done

# Variables carrying values outside their documented set.
tripl plan properties --project prod --json \
  | jq -r '.items[] | select(.open_drift_count > 0) | "\(.name) \(.open_drift_count)"'

# Working branches whose base has moved under them - rebase before review.
tripl plan branches --project prod --json \
  | jq -r '.items[] | select(.behind_base) | .name'

# The newest revision a person took, to pin a check to.
tripl plan revisions --project prod --json \
  | jq -r '[.items[] | select(.kind=="snapshot")][0].id'

# Did the semantic index answer, or did you get substring matches?
tripl plan search 'checkout funnel' --project prod --json | jq '.meta.semantic_used'

# Every error tripl check found, as path:line code.
tripl check --json \
  | jq -r '.results[] | .location as $l | .findings[] | select(.severity=="error") | "\($l.path):\($l.line) \(.code)"'
```

## See also

- [Self-hosting & Deployment](./deployment.md) — the reference behind
  [`tripl install`](#tripl-install): what each service is, how CORS and TLS have
  to be arranged around it, and the by-hand path for a host that cannot run this
  CLI.
- [Configuration reference](./configuration.md) — every environment variable, of
  which the generated `.env` sets seven.
- [Operations Runbook](./runbook.md) — health checks, backups, scaling, rollback.
- [Troubleshooting](../use/troubleshooting.md) — symptom-driven debugging for the
  problems doctor names.
- [MCP server](../integrate/mcp-server.md) — the other first-party client of the
  same API, configured with the same `TRIPL_BASE_URL` / `TRIPL_API_KEY` and
  built on the [same request layer](#one-request-layer-shared-with-the-mcp-server).
  Its `list_scans` / `trigger_scan` / `get_scan_status` tools are the agent-side
  spelling of `tripl scans`.
- [Agent API guide](../integrate/agent-api-guide.md) — the REST surface both
  clients speak.
- [Check code against the plan](../integrate/tripl-check.md) — the
  configuration file, presets and CI workflow behind [`tripl check`](#tripl-check).
- [Generate typed tracking code](../integrate/codegen.md) — the styles,
  `codegen` configuration, transports and templates behind
  [`tripl codegen`](#tripl-codegen), and the schema bundle behind
  [`tripl export`](#tripl-export).
- [API keys & governance](../administer/admin-guide.md#api-keys--governance) —
  scopes, project binding, expiry.

## `tripl reproduce`

Run the same team-owned synthetic app test on the healthy and suspect builds.
Make the adapter record the build identifier, journey name, fixture revision, allowlist
and a list of completed attempts. Each attempt contains only allowlisted event
names in emission order. An empty attempt means the journey completed with zero
events. Omit failed or incomplete attempts. Use an empty runs list if the
journey could not complete. Keep account IDs and event properties out of captures.

```json
{"build":"v1","journey":"checkout","fixture":"order-v1","allowlist":["checkout","purchase"],"runs":[["checkout","purchase"],["checkout","purchase"]]}
```

```sh
tripl reproduce --event purchase --healthy healthy.json --suspect suspect.json --json
tripl reproduce --event purchase --healthy healthy.json --suspect suspect.json --candidate candidate.json --json
```

The healthy build supplies the expected emission count per completed attempt.
Supply at least two completed attempts per build to check for intermittent emissions. Missing artifacts, mismatched
fixtures, a selected event outside any capture allowlist, repeated build IDs and unstable counts produce an inconclusive result
(exit 4). A reproducible count change or still-failing candidate exits 3. Matching
suspect counts or a verified fix exits 0. Malformed captures exit 2. Capture size
is limited to 1 MiB per file. Share the JSON report and the same capture files
with the incident so another engineer can run the quoted command locally.

The command reads the capture files and nothing else. It talks to no instance
and does not read the [connection settings](#config-file), so a
malformed `TRIPL_BASE_URL` or config file does not stop it.

## `tripl journey-capture`

Run the same local synthetic test command for each build, using its build ID,
journey name, fixture revision and output path.

```sh
tripl journey-capture --build v1 --journey checkout --fixture synthetic-order-v1 --output healthy.json --allow-event purchase -- ./checkout-test
```

Like `tripl reproduce`, it talks to no instance and does not read the
[connection settings](#config-file).

See the [runnable checkout example](https://github.com/tripl-io/tripl/tree/main/cli/examples/checkout).

## `tripl compatibility`

During a mobile rollout, keep old and new physical event names in one logical series. Define a single string meta field named `compatibility_mapping`. On your working branch, edit the logical event, insert the example in that field, adjust its table, columns and integer build ranges, then save. Each rule selects one physical event name, platform and inclusive build interval. The logical event's catalog name labels the output.

### `tripl compatibility preview`

Use the event ID of the **branch copy**. The command reads the saved mapping and prints SQL. Run that SQL with your read-only warehouse credentials.

```sh
tripl compatibility preview "$BRANCH_EVENT_ID" --project shop --branch "$BRANCH_ID" \
  --start 2026-11-01 --end 2026-11-08 > preview.sql &&
  clickhouse-client < preview.sql
```

The UTC window includes the start date and excludes the end date, up to 31 days. Review physical, logical, ambiguous, duplicate and unmatched row counts per platform and build. Only configured physical names enter the reconciliation. In a dual-write interval supply a reliable occurrence key unique per business occurrence within platform, build and UTC day. Emissions crossing a UTC day boundary count separately. With no reliable key, ambiguous rows are excluded from the model. Raw records stay in the source table.

### `tripl compatibility model`

After the branch is approved and merged, use the event's **main** ID. Commit the generated SELECT to your analytics repository and review it before deploying a view with your normal warehouse tooling. Use the same view for the checkout dashboard and weekly order report. Compare both totals against the accepted preview before switching either consumer.

```sh
tripl compatibility model "$MAIN_EVENT_ID" --project shop > orders.sql
```

Use `--json` for the SQL and its project, event and branch identifiers. Regenerate the artifact when approved mappings change.
