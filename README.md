# tripl

<p align="center">
  <img src="assets/tripl-logo.svg" alt="tripl" width="220" />
</p>

<p align="center"><strong>Your tracking plan, checked against your warehouse.</strong></p>

<p align="center">Document your events, properties and values in one place. tripl checks the plan against what lands in your warehouse and alerts you when they disagree. Read-only, no SDK, self-hosted.</p>

<p align="center">Built for the analytics engineer or analytics lead at a product company that lands its own events in BigQuery, ClickHouse or PostgreSQL.</p>

<p align="center">
  <a href="https://docs.tripl.io/">Docs</a> ·
  <a href="website/docs/quick-start.md">Quick start</a> ·
  <a href="https://demo.tripl.io">Live demo</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="website/static/img/screenshots/event-monitoring.dark.webp" />
  <img src="website/static/img/screenshots/event-monitoring.light.webp" alt="An event in tripl: a +197% volume spike flagged against its baseline, the week of volume behind it, a verdict to give, and the breakdown attributing 85% of the jump to iOS" />
</picture>
<p align="center"><sub>A volume spike on one event, attributed to the slice that caused it.</sub></p>

---

**tripl checks your team's tracking plan against the events that arrive in the
warehouse and posts to your channel when something breaks, so you hear about a
broken event before anyone builds a report on it.**

The **tracking plan** is the events, fields, and values your product is
supposed to send.

**Added to a project someone else set up?** There is nothing for you to set up.
tripl is the reference for your project's events (what an event means, whether
it is arriving, who owns it); you get messages in your team's channel when
something breaks; and if you know the cause, an editor marks it on the incident.
See
[You were added to a project](website/docs/use/you-were-added.md).

- **Plan as code.** One tracking plan for every event, field, and value; changes are
  made on branches, reviewed, and merged.
- **Checked against real data.** Scans read your warehouse tables and propose
  events and fields; reconciliation flags what is undocumented and what stopped
  arriving.
- **Anomalies with a cause.** Seasonal baselines per event, schema and value
  drift, release regressions — each signal broken down by the slice that moved.
- **Alerts where your team works.** Slack, Microsoft Teams, Telegram,
  PagerDuty, email, webhooks, Jira and Linear.

**Warehouse-native and SDK-free.** tripl reads from the warehouse you already
have and never writes to it. There is nothing to ship or re-instrument.

- **Proven:**
  **ClickHouse**, **PostgreSQL**, **Greenplum** and **BigQuery** (real
  BigQuery values are checked on each release tag).
- **Preview:** **Snowflake**, **Amazon Redshift** and **Amazon Athena** (not
  yet run against a live warehouse), **Trino** (its value suite runs in CI
  against upstream Trino, but not against the connectors behind a production
  catalog) and **Databricks** (passed against a live warehouse up to v0.3.2;
  not checked on later releases).

Details per engine:
[proven versus believed](website/docs/develop/warehouse-parity.md#read-this-first-proven-versus-believed).

---

## Quick start

To look around without installing anything, open the hosted demo at
**[demo.tripl.io](https://demo.tripl.io)**: sign in with Google and you get a
demo project of your own. It runs the newest code on `main`, which can be ahead
of the latest release.

To run it yourself:

```bash
cp .env.example .env
docker compose -f compose.dev.yaml up --build
```

Open <http://localhost:5173>, create the first account, and click **Generate
demo project**. No warehouse of your own is needed: the demo writes a tracking
plan of 157 events and collects 23 days of history from a demo warehouse of
generated traffic that tripl keeps on its own database server. Scans, metric
collection, anomaly detection, and reconciliation run against it for real
([what the demo contains](website/docs/use/demo-workspace.md)).

This trial stack listens on localhost (127.0.0.1) only; from another machine,
use an SSH tunnel (`ssh -L 5173:127.0.0.1:5173 <host>`) or the production stack
below. Until you set `ENCRYPTION_KEY` in `.env` (the recipe is in
`.env.example`), warehouse credentials are stored unencrypted, so set it before
you connect a real warehouse.

To use your own data, add a warehouse under **Settings → Data sources** and
follow the **[Quick Start guide](website/docs/quick-start.md)**.

Tried it? [Tell us in one line](https://github.com/tripl-io/tripl/discussions/new?category=show-and-tell&title=I%20tried%20tripl).

| Local dev stack | URL |
|---|---|
| App | http://localhost:5173 |
| API | http://localhost:8000 |
| API reference (interactive) | http://localhost:8000/docs |

---

## What's inside

tripl is organised around three jobs: **Plan**, **Observe**, and **Govern**.

<table>
  <tr>
    <td width="33%" valign="top">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="website/static/img/screenshots/branches.dark.webp" />
        <img src="website/static/img/screenshots/branches.light.webp" alt="A plan branch under review: its status, the change it makes, and what it would affect downstream" />
      </picture>
      <p><strong>📐 Plan</strong><br/>Every event, field, and value in one searchable tracking plan. Changes go on a <em>branch</em> and are reviewed before they merge, like a pull request for your tracking plan.</p>
    </td>
    <td width="33%" valign="top">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="website/static/img/screenshots/overview.dark.webp" />
        <img src="website/static/img/screenshots/overview.light.webp" alt="A project's Home: open signals, plan coverage, a week of volume and the busiest events" />
      </picture>
      <p><strong>📊 Observe</strong><br/>Anomaly detection that learns each event's daily and weekly rhythm, plus schema drift, release regressions, and a metrics catalog. Every signal shows <em>which slice</em> of the data moved.</p>
    </td>
    <td width="33%" valign="top">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="website/static/img/screenshots/reconciliation.dark.webp" />
        <img src="website/static/img/screenshots/reconciliation.light.webp" alt="Reconciliation: how much of the real data matches the plan, events seen but not documented, and documented events that stopped arriving" />
      </picture>
      <p><strong>🛡️ Govern</strong><br/>Reconciliation answers two questions: <em>what's documented but no longer arriving</em>, and <em>what's arriving but was never documented</em>. Coverage, an audit log, and roles round it out.</p>
    </td>
  </tr>
</table>

**Automation.** Scoped, revocable API keys; a CLI (`pip install tripl`); and an
MCP server (`tripl-mcp`) through which an LLM agent can search the plan and
propose changes on a branch; and an [agent skill](skills/) that has a coding
agent implement a task's planned events and check them with `tripl check`.

See [Concepts](website/docs/use/concepts.md) for how the pieces fit together.

---

## Deployment

The default `compose.yaml` runs the published release image: set your secrets,
run `docker compose up -d`, and the app comes up on `:8000`. The
**[deployment guide](website/docs/run/deployment.md)** covers the rest.

**Telemetry is on by default in Community.** The server sends one anonymous
usage ping a day: an instance id, the version and edition, which warehouse
engines are in use and a few rounded counts, never names, emails, hosts, queries
or data.
To turn it off, set `TELEMETRY_ENABLED=false` (or `DO_NOT_TRACK=1`) in `.env`
and restart with `docker compose up -d`. [Telemetry](website/docs/run/telemetry.md)
lists every field. Enterprise has it off by default.

---

## Documentation

📖 The full documentation lives at **[docs.tripl.io/](https://docs.tripl.io/)**
(sources under [`website/docs/`](website/docs)). Good places to start:

- **[Quick Start](website/docs/quick-start.md)** — from `docker compose up` to
  a scanned plan, your own metrics, and a first alert.
- **[Concepts](website/docs/use/concepts.md)** — tracking plans, events,
  branches, and alerts, in plain language.
- **[User guide](website/docs/use/user-guide.md)** — a hands-on walkthrough from
  your first project to a working alert.
- **[Properties & templates](website/docs/use/variables-and-templates.md)** —
  documented values, source bindings, per-event overrides, and value drift.
- **[Agent & API guide](website/docs/integrate/agent-api-guide.md)** — letting an
  LLM agent or a script read and update the plan.

---

## Contributing

tripl is a FastAPI + PostgreSQL backend, a Celery worker that talks to your
warehouses, and a React frontend, all runnable locally with Docker Compose.

- **[CONTRIBUTING.md](CONTRIBUTING.md)** — local setup and commands. The root
  `Makefile` collects the common ones; run `make` to list them.
- **[Architecture](website/docs/develop/architecture.md)** — how the system is
  built, and why.
- **[Release process](website/docs/run/release.md)** — for maintainers: a
  release is one command, `bin/release.sh`.
- **[AGENTS.md](AGENTS.md)** — a navigation map of the repo for coding agents.
- **[Code of conduct](CODE_OF_CONDUCT.md)** and **[security policy](SECURITY.md)**:
  report vulnerabilities privately, never in a public issue.
- Your first pull request asks you to sign the
  **[Contributor License Agreement](CLA.md)** once.

---

## License

The server and the web app are licensed under the
[GNU AGPL v3.0 or later](LICENSE). The [CLI](cli/) and the
[MCP server](mcp-server/) and the [agent skills](skills/) are licensed under the
Apache License 2.0.

"Tripl" and the Tripl logo are trademarks. The code licenses do not cover
them; see [TRADEMARKS.md](TRADEMARKS.md).
