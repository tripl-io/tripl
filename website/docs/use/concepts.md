---
title: Concepts
sidebar_position: 1
---

# Concepts

This page explains the ideas behind tripl in plain language. Read it once and
the rest of the product — and the rest of the docs — will make sense. No setup
or code required.

If you're impatient: tripl helps you **write down what your product should
track**, **check it against what's really happening**, and **get told when the
two stop matching**.

Inside a project the same glossary is one click away: a small info icon
beside the Scans, Coverage, Reconciliation and Anomalies headings (and beside
Metrics while the Fact tables tab is open) shows the term's one-line
definition on hover and opens its entry on the in-app Concepts page.

---

## Start with six words

Someone told "from now on you use tripl", or who first meets it as a Slack or
Telegram message, can start with these six.

- **Source** — the warehouse your app's events already land in, connected
  once. tripl reads it on a schedule and never writes to it.
- **Event** — one thing that happens in your product, under the exact name your
  app sends: `checkout_completed`, `screen_view`. Everything else in tripl is
  about events.
- **Field** — a piece of data an event carries, such as `price` or
  `screen_name`.
- **Tracking plan** — the written list of the events you expect and the fields
  each one carries. tripl checks it against what really arrives: **undocumented
  events** arrive without being in it, **missing events** are in it but stopped
  arriving.
- **Incident** — a problem tripl found, such as a spike, a drop or a schema
  drift, that an alert rule sent to your team. It waits in the Inbox until
  somebody acts on it.
- **Alert** — the message about an incident that reaches Slack, Telegram, email
  or another destination. An [alert rule](#alert-rule) decides which problems
  send one, and where.

To see how these meet, follow one drop
[from an event to a notification](#from-an-event-to-a-notification).

---

## The big picture

There are three things tripl helps you do, and they build on each other:

1. **Plan** — describe the events and data your product is supposed to send.
2. **Observe** — pull the real numbers from your warehouse and watch them.
3. **React** — get alerted when reality drifts from the plan.

Everything below is a piece of one of those three jobs.

---

## A project

A **project** is one tracking plan and everything around it. If your company has
an iOS app, an Android app, and a website that share the same analytics, that's
usually one project. If you run two products that have nothing to do with each
other, that's two projects. Each project has its own plan, scans, metrics, and
alerts. Users and data-source connections belong to the organization; an API
key can still be restricted to one project slug.

---

## The building blocks of a plan

These are the pieces you arrange to describe what should be tracked.

### Event

An **event** is one thing that happens in your product that you care about:
`checkout_completed`, `video_played`, `signup_started`. It's the central object
in tripl. An event has a name, a description, the fields it carries, and a
lifecycle status: `draft`, `in_review`, `ready_for_dev`, `implemented`, `live`,
`deprecated`, or `archived`. Where a scan names events, the name is also the
event's *scan identity* — the key collection matches on; an optional **title**
is a free-text label shown beside it and never part of the identity. Review
state, owner, and an optional deprecation sunset date add workflow context
without changing the event's identity. The step to `live` is taken by the data:
the first scan that sees an approved event with volume promotes it and records
when it was first seen, and a daily check flags retired events that keep firing
past their sunset date or whose replacement stays silent.

### Event type

An **event type** groups related events and defines their shared fields,
ownership and naming — a way to keep a tracking plan of hundreds of events
organized. For example, a `Commerce` event type might contain `cart_opened`,
`checkout_started`, and `checkout_completed`.

### Field

A **field** is a piece of data attached to an event — like `price`, `currency`,
or `screen_name`. Each field has a type and a description, and can be marked as
carrying **personal or sensitive data** so everyone knows to handle it carefully.

### Meta field

A **meta field** is a documentation attribute every event can carry, whatever
its type — the owning team, a Jira ticket, a review date. You define it once at
the project level (**More › Plan › Meta fields**) and fill it in per event; the fields
an event sends in its payload are defined on its event type instead.

### Property

A **property** is a typed, reusable `${placeholder}`. It separates the contract
your team documents from the values a scan observes. A property can hold a
global documented-value list, warehouse column or dotted JSON-path bindings,
and a complete per-event override when one event is the exception. Scans use the
bindings to adopt the same property, report novel values as drift, and preserve
hand-authored event field values instead of overwriting them. A scan-created
property that nothing in the plan refers to any more is retired at the end of a
later catalog run — always by a manual scan, and by a scheduled collection too,
which judges a property minted from a JSON path on every run but one minted from
a scalar column only when the config declares a lookback window, since a run
reading one interval cannot tell a quiet scalar column from an enumerable one;
one a person renamed, edited, documented, or excluded from scans is kept. See
[Properties & templates](./variables-and-templates.md) for the full workflow.

### Field, meta field and property

| | What it is | Where you edit it | Does your app send it? | Example |
| --- | --- | --- | --- | --- |
| **Field** | A piece of data an event carries in its payload. | On the event type (**More › Plan › Event types**); each event's expected values are set on the event. | Yes. | `price` on `checkout_completed` |
| **Meta field** | A note about the event that your team keeps in tripl. Every event can carry it. | Defined under **More › Plan › Meta fields**; filled in on each event. | No. | `owner_team`: `payments` |
| **Property** | A described `${name}` placeholder that stands for a changing value inside a field value. | **More › Plan › Properties** | Not as such. Your app sends the value that takes the placeholder's place. | `${product_id}` as the value of the field `product` |

### Relation

A **relation** declares a join between event types: a field on one holds the
same value as a field on another (for example `purchase.user_id →
signup.user_id`), so drift and coverage can follow the join. Relations are
created, edited in place (**Edit** on a relation's row) and deleted from
**More › Plan › Relations**.

### Metric

A **metric** is the number-shaped counterpart to an event: a value you watch over
time rather than a thing that happens. "Revenue per hour", "the share of checkouts
that succeed", or "sign-ups per active user" are metrics. Like an event, you define
it yourself — but instead of a stream of occurrences it produces **one number per
time bucket**. A metric is one of three kinds:

- **SQL** — a read-only `SELECT` or top-level `WITH ... SELECT` you write that
  returns one value per bucket, run against a data source on its own interval.
- **Fact** — a count, sum, average, min, max, or distinct count over a reusable
  fact table. A fact metric can be one aggregate or a ratio of two operands;
  named filters, structured conditions, raw filter fragments, and breakdowns
  are optional.
- **Event composition** — built from events you already collect: a single event's
  count, a ratio of one event to another, or an event per distinct user.

Each metric has a lifecycle — **draft**, **active**, **archived** — and once
active it is monitored exactly like an event. Only an active metric is monitored:
archiving one (or putting it back in draft) stops its collection, closes any open
signal on every surface and withdraws it from alerting, while the anomalies it
already recorded stay on its chart as history. Unlike the rest of the plan,
metrics are **project-wide and aren't branched**.

### Docs

**Docs** are Markdown notes kept next to the plan for what the plan cannot say:
warehouse gotchas, query recipes, how a funnel is meant to be read. Each project
has its own, and the organization's are shared. A note links plan entities
with `[[event:name]]`, and agents read notes through MCP and the CLI. See
[Docs catalog](./docs-catalog.md).

---

## Branches: changing the plan safely

Here's the idea that makes tripl different from a spreadsheet.

The plan everyone trusts is the **main** plan. You never edit it directly.
Instead, you create a **branch** — a private copy of the whole plan. You make
your changes there, share the branch for **review**, and only when it's approved
do you **merge** it back into main.

If that sounds like how teams change code with pull requests, that's exactly the
point. It means:

- The live plan is never half-finished or broken while you work.
- Every change gets a second pair of eyes before it lands.
- A branch can say which app version it ships in, so after the release tripl
  checks that the events it merged are arriving (the **release scorecard**).
- You can see precisely what changed on a branch since it was created (the
  **diff**). Changes that landed only on main are shown separately as the branch
  being behind; they are not misreported as branch deletions.

A couple of things tripl handles for you so merging is safe:

- **Identities survive a merge.** When your branch and main both touched the
  same event, tripl matches them up by name rather than creating a duplicate, so
  the metrics, history, and alerts already attached to that event stay attached.
- **Non-conflicting edits merge automatically.** If you changed an event
  description while a teammate added a tag, field value, photo comment, or
  another child on main, both land. If both sides changed the same state to
  different values, tripl reports a conflict rather than overwriting either
  side. For each overlap you choose whether to **keep this branch**'s version or
  **take main**'s: the merge lands what you chose, and **Update from main**
  brings it, with main's other newer changes, into the branch without merging. Branches created before complete merge baselines were introduced
  cannot be updated; copy their changes to a new branch.
- **Owners can gate their event types.** An event type can have **owners**;
  merging a branch that adds, removes, or edits the type itself (its display
  name, description, color, or order) requires a sign-off from one of them.
  Changes to only the type's fields or events do not ask for one.

---

## Connecting real data

A plan is only half the story. The other half is what your apps actually send.

### Data source

A **data source** is a connection to a data warehouse where your real analytics
events land — **ClickHouse**, **BigQuery**, **Databricks**, **Snowflake**, **Amazon Redshift**, **Greenplum**, **Trino**, **Amazon Athena**, or **PostgreSQL**. tripl reads from
it; it never writes to it. Your warehouse stays entirely under your control.

### Scan

A **scan** points at a table in your warehouse and reads what's really there.
From the real columns and values it sees, it can **propose events, fields, and
value lists automatically**. Two ways to use it:

- **Bootstrapping** — you have data but no written plan yet; a scan gives you a
  first draft in minutes.
- **Keeping in step** — you have a plan; a scan tells you where reality has
  moved on without it.

### Monitoring scan vs catalog-only scan

Every scan is one of two things, and you choose which when you create it:

- A **monitoring scan** ingests events into your plan **and** records metric
  points on a schedule. It needs a **time column** (what tripl buckets the
  counts by) and a **schedule** (how often it runs). Both are required, because
  without either one the scheduler never picks the scan up.
- A **catalog-only scan** discovers events and fields and stops there. It has no
  schedule — that absence is what makes it catalog-only — so it runs when you
  start it and records no metric points. It may still name a **time column**,
  which does not turn it into a monitoring scan: there it only bounds each run to
  the lookback window instead of reading everything the base query returns.

**For events, only a monitoring scan produces metric points, and metric points are
what everything downstream is built on** — no points means no event
[signals](#monitor--signal), and no signals means no event [alerts](#alert-rule).
Fact and SQL catalog metrics do not need a scan: they are collected on their own
schedule and give signals and alerts from that. A catalog-only scan is a perfectly
good choice when you only want to keep the plan honest; it is a bad surprise when
you expected to be watched. The badge on each scan's row tells you which one you
have.

### Event counts

Behind monitoring, a **monitoring** scan rolls your raw events up into **counts
over slices of time** — "how many `checkout_completed` events happened each
hour". tripl collects these on that scan's schedule and stores them, building up
the history that monitoring — and event-composition [metrics](#metric) — needs.
A catalog-only scan has no schedule, so it contributes none of this history.

---

## Watching the data

### Signal {#monitor--signal}

tripl itself learns what "normal" looks like for every event — including the
fact that traffic is higher at lunchtime than at 3am, and higher on weekdays
than weekends — and raises a **signal** when the real numbers stray too far
from that expectation. Detection is on for a new project. A project created
before this change keeps its setting, off until an admin turns it on in
**Project settings → Monitoring**. While it is on, it runs on every monitoring
scan: no alert rule is needed for a signal to appear, and the other Detection
settings only tune its sensitivity.

"Signal" is used in two ways:

- **On the Anomalies page** (and in the open-signal counts) a signal is an open
  **volume** anomaly: a **spike** or a **drop** on the project total, an event
  type, an event or a metric.
- **In alert rules and [Alerting rules](./alerting.md#where-signals-come-from)**
  the word is wider. It also covers schema, distribution, value and property
  drift, release regressions, late sources and lifecycle findings. A rule can
  route these, but the Anomalies page does not list them.

Every [alert rule](#alert-rule) attached to a scope carries a live state —
firing, warning, or healthy (it can also be muted, which is an independent
flag). The **Alerts → Rules** tab lists them. An alert rule doesn't
detect anything itself: it decides which signals matter and where they go. The
API and older links call the same object a *monitor*.

Detection watches three levels: the **whole project**, an **event type**, or a
single **event** — and each active **metric** is watched the same way, as its
own scope. The per-event volume drilldown — chart, forecast, heatmap — is the
**monitoring detail**, reached from an event or one of its signals.

### Expected windows

**Annotations** are markers on monitoring charts — a deploy, a release, a note —
and **expected windows**: a campaign or a sale during which a spike or a drop is
expected rather than news. **More › Quality › Expected windows** lists every one in the
project, newest first.

### Schema drift

**Schema drift** is when the *structure* of your data changes, not just the
volume: a field shows up that you never documented, one you relied on stops
appearing, or a field starts carrying values it never used to. tripl watches for
this and surfaces it alongside the tracking plan.

### Property value drift

**Property value drift** is when a bound property starts carrying values outside
its effective documented list. It is reviewed per event: accept the new values
globally or only for that event, snooze the evidence, mark it false-positive, or
reopen it. Unlike observed samples, accepting a drift changes the plan contract.
An acceptance covers exactly the values you accepted — a later scan reopens the
drift when it sees a value outside that set.

A field whose value is exactly one token, such as `${product_id}`, is checked
whatever the column's cardinality: the scan compares the raw values it read
for that event's column with the property's documented list. A value with other
text around the token (`promo_${product_id}`) is not checked, because the scan
cannot tell which part of what it read is the property. Neither is a field
marked sensitive: a drift stores and alerts the values themselves. On a
`number` or `boolean` field the comparison ignores spelling, so `10.00` matches
a documented `10` and `True` a documented `true`.

### Reconciliation

**Reconciliation** is the plan-versus-reality report. It answers two questions
at once:

- **Missing events** — documented in the plan, but no longer arriving in the
  data. The API calls them dead events.
- **Undocumented events** — arriving in the data, but not in the plan. The API
  calls them shadow events.

It's the fastest way to find the gaps between what you think you track and what
you actually track.

### App version & release regression

A scan or catalog metric can name an optional **app version column**. When it
does, tripl keeps a metric series per release. One project-level **Releases to
keep** setting under **Settings → Project → General** controls how many latest
releases stay explicit across event monitoring, adoption, project totals, and
SQL/fact/event-composition metrics; older releases fold into a single
**"Other"** bucket. "Latest" follows version order: SemVer precedence, and
plain dotted numbers that are not strict SemVer (`15.8`, `15.10`, `1.2.3.4`)
compared numerically, so `15.10` is newer than `15.9`. Event scans also watch for a **release regression**: an
event that disappeared or fired far less in the newest release than in the one
before it.

New projects retain five releases by default; you can raise or lower that value
for the product's release cadence.

Releases roll out gradually, and a build spends its first stretch seen only by
developers and testers, so tripl judges a release only once it takes a real
share of the project's version traffic. The same project-total maturity status
is used by every event and catalog metric on that source, so a rare event or a
ratio cannot make an already rolled-out release look like a pre-release. tripl
then compares the new release against the previous one over the window where
both are live. That catches "we shipped 2.4 and
`checkout_completed` stopped firing" without crying wolf during the rollout.

When a standalone SQL or fact metric is not already tied to a scan, tripl uses
the version-enabled scan on that metric's data source with the largest
project-total volume in the selected window. It deliberately does not merge
overlapping scans, which could double-count traffic or mix bucket grids.

Per-version lines are observational rollout views, not stable cohorts for the
generic breakdown detector. Their expected ramp-up and decline do not produce
regular anomaly markers or appear as movers in unrelated volume alerts. Other
breakdowns — such as country, platform, or plan — keep their normal anomaly
monitoring; release-specific problems use the dedicated regression detector
above.

The column is **optional**: scans without one (a web stream, say) behave exactly
as before — no per-version series, no regressions, nothing extra to see.

---

## Reacting

### Alert destination

An **alert destination** is somewhere a notification can be sent: **Slack**,
**Microsoft Teams**, **Telegram**, **PagerDuty**, **email**, a generic
**webhook**, **Jira**, or **Linear**. You set these up once per project; the
[destination table](./alerting.md#destinations) lists what each one needs.

### Alert rule

An **alert rule** decides *which* signals are worth interrupting someone for, and
*where* to send them. A rule can filter by scope, by direction (only spikes,
only drops, or both), by how big the change is, and it can stay quiet for a
**cooldown** period so the same underlying problem doesn't page you over and
over. It also defines the **message template** — what the notification actually
says.

The Rules tab shows each alert rule with its current state beside its
configuration (the API calls that live view a *monitor*). Detection and
rules work in sequence: tripl's automatic detection decides *whether* something
looks wrong (it raises signals), while an **alert rule** decides *whether a
signal is worth telling you about* and *where to send it* — it routes signals
to a [destination](#alert-destination).

### Simulator

Before you switch a rule on, the **simulator** replays the last several days of
real data against it and shows you what it *would* have sent. It's how you tune a
rule to be useful without first living through a week of noisy or missed alerts.

### Delivery

A **delivery** is the record of one attempt to send an alert — what it said,
where it went, and whether it succeeded. **Alerts → Delivery log** lists them, so
it is your paper trail for everything tripl has told the team.

---

## From an event to a notification

One example, from start to finish: your app sends `checkout_completed`, and the
count falls after a release. The numbers are made up.

1. **Scan.** A [monitoring scan](#monitoring-scan-vs-catalog-only-scan) reads the
   events table in your warehouse every hour.
   *Where you see it:* **Scans**.
2. **Metric points.** Each run records how many `checkout_completed` events
   happened in each hour: about 400 at this time of day, then 100.
   *Where you see it:* the chart in the event's monitoring detail.
3. **Detection.** tripl compares the new hour with what it expects and finds it
   far too low. A release marker on the chart, if you added one, shows what
   changed at that time. This needs detection on, but no alert rule. It is on for
   a new project. A project created before this change keeps its setting, off
   until an admin turns it on in **Project settings → Monitoring**.
   *Where you see it:* the same chart, where the hour is marked as an anomaly.
4. **Signal.** The open anomaly is a signal: a drop, 100 against 400 expected.
   *Where you see it:* **More › Quality › Anomalies**, and the open-signal count
   on **Home**.
5. **Alert rule.** A rule under a Slack destination takes drops only, of 30% or
   more, with a 24-hour cooldown. This drop matches.
   *Where you see it:* **Alerts → Rules**.
6. **Incident.** Because the rule routed the signal, the drop is now an incident:
   one rule, one scope, one direction. It stays one incident while the drop goes
   on.
   *Where you see it:* **Alerts → Inbox**. Acknowledge it, resolve it, mute it or
   mark it a false positive there.
7. **Delivered message.** Slack receives a message that names the event, the
   direction, and the actual and expected counts. With the default **Immediately**
   schedule it is sent after that collection. A digest schedule holds the message
   until the next send; the incident appears in the Inbox at that send too.
   *Where you see it:* your Slack channel, and **Alerts → Delivery log**.

If no rule matches, the chain stops at step 4: the signal is on the Anomalies
page, but there is no incident and no message.

**"Alert" means two things in the app.** **Alerts** is the page that holds the
Inbox, the rules, the destinations and the delivery log. **An alert** is one
message sent to a destination, which the delivery log and the API call a
*delivery*. An *alert rule* is the filter that decides what is sent.

---

## Staying in control

### Roles

Access is decided at two levels.

Everyone belongs to the **organization** with one role:

- **Owner** — holds every project, and manages people, data sources, scan SQL
  and the organization's settings.
- **Admin** — the same as an owner, except that an admin cannot make someone an
  owner or remove an owner.
- **Member** — sees only the projects they have access to.

A member's access to each **project** is one of:

- **Editor** — can change the plan and alerts, and run scans.
- **Viewer** — can look, can't change anything. Pages show a viewer what there
  is to read and leave out the buttons that change it, with one line saying so.
- **None** — the project is hidden from them.

A member starts with the organization's **default access to projects**, which
can be overridden per project under **Settings → Project → Access**. A
project's own name, slug and retention can be changed by the person who created
it, or by an owner or admin.

Separately, the **platform admin** is the operator of the instance: the
instance-wide settings (security, email, storage, the AI endpoint) are theirs,
and the flag grants no access to any project. On a self-hosted instance the
first account to register is both the organization's owner and the platform
admin. The full table is in the admin guide's
[Roles & permissions](../administer/admin-guide.md#roles--permissions).

### Duplicates

**Duplicates** (**More › Quality › Duplicates**) are events that look like the same
thing under different names. Keep one and retire the others with it as their
successor. See [Duplicates & naming](./duplicates-and-naming.md).

### API key

An **API key** lets a script or an AI agent talk to tripl without a human logged
in. Keys are scoped to be safe: **read** keys can only look, **write** keys can
edit, and a key can be locked to a single project and given an expiry date. They
can be revoked at any time. Creating and revoking keys requires an interactive
session; a Bearer key cannot manage keys. See **[agent-api-guide.md](../integrate/agent-api-guide.md)** for
the details.

### Audit log

The **audit log** records every meaningful change in a project — who did it, what
they changed, and when — so you can always answer "how did this get like this?".

---

## Word in the app, name in the API

The app uses one word for each thing. The API, the CLI, MCP and saved links keep
the older names, so a script, an agent or a bookmark keeps working:

| In the app | In the API, CLI and addresses |
| --- | --- |
| Source | data source (`data_source_id`) |
| Tracking plan | plan (`main` and plan branches) |
| Undocumented events | shadow events (`/reconciliation/shadow-events`) |
| Missing events | dead events (`/reconciliation/dead-events`) |
| Alert rule | rule, monitor (`?section=monitors`, `/monitors/<id>`) |
| Property | variable (`variable_id`) |
| Alert | delivery |

---

## Where to go next

- Want to actually do something? → **[user-guide.md](user-guide.md)**
- Connecting an agent or a script? → **[agent-api-guide.md](../integrate/agent-api-guide.md)**
- Curious how it's built? → **[architecture.md](../develop/architecture.md)**
