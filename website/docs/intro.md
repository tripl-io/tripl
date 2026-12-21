---
slug: /
title: tripl
sidebar_label: Overview
sidebar_position: 1
---

# tripl

**Alerts when your tracking plan and your warehouse disagree. Read-only, no SDK, self-hosted.**

Built for the analytics engineer or analytics lead at a product company that lands its own events in BigQuery, ClickHouse or PostgreSQL.

tripl is the single place where your team writes down what you *intend* to
track, checks it against what your apps are *actually* sending, and gets a
heads-up the moment the numbers start to look wrong.

tripl is warehouse-native and SDK-free: it connects to the data warehouse you
already have, reads the events that are already landing there, and never writes
to it. There's no new SDK to ship and nothing to re-instrument.

- **Proven:** ClickHouse, PostgreSQL, Greenplum and BigQuery (real BigQuery
  values are checked on each release tag).
- **Preview:** Snowflake, Amazon Redshift and Amazon Athena (not yet run against
  a live warehouse), Trino (its value suite runs in CI against upstream Trino,
  but not against the connectors behind a production catalog) and Databricks
  (passed against a live warehouse up to v0.3.2; not checked on later
  releases).

See [proven versus believed](./develop/warehouse-parity.md#read-this-first-proven-versus-believed).
Weighing tripl against other tools? See the
[comparison](./use/compare.md).

![A tripl project's Home: what disagrees, in the Undocumented, Missing and Changed sharply buckets, then Mine and the plan's numbers](/img/screenshots/overview.light.webp#gh-light-mode-only)
![A tripl project's Home: what disagrees, in the Undocumented, Missing and Changed sharply buckets, then Mine and the plan's numbers](/img/screenshots/overview.dark.webp#gh-dark-mode-only)

## Start with whichever of these you are

**"I work with the numbers."** Product manager, analyst, growth, data — you want
to know what this does for you and what a week with it looks like.
→ **[Start here](./use/start-here)**, then
[Concepts](./use/concepts) and the [User Guide](./use/user-guide).

**"I have one thing to do."** Connect a warehouse, set up an alert, invite the
team, look into a chart that moved.
→ **[How-to guides](./how-to/index.md)**: one task per page, with screenshots.

**"I need to get it running."** You have Docker and half an hour, and you want a
working instance pointed at a real warehouse.
→ **[Quick Start](./quick-start)**.

**"I run it for other people."** Deployment, upgrades, backups, configuration,
security, and what to do at 3am.
→ **[Self-hosting & Operations](./run/deployment)** and
[Administration](./administer/admin-guide).

**"I want to drive it from code."** Scripts, CI, or an LLM agent reading and
writing the catalog through the API.
→ **[Agent API guide](./integrate/agent-api-guide.md)**, the
[MCP server](./integrate/mcp-server.md) and the [operator CLI](./run/cli.md).

**"I want to change tripl itself."**
→ **[Development](./develop/architecture)**.

Not sure yet? The hosted demo at **[demo.tripl.io](https://demo.tripl.io)**
needs no install: sign in with Google and you get a demo project of your own. It
runs the newest code on `main`, which can be ahead of the latest release. In
your own instance, a [demo project](./use/demo-workspace) is one click and needs
no warehouse.
