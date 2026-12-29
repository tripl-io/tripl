---
title: User Guide
sidebar_position: 2
---

# User Guide

This is a task-oriented walkthrough of tripl, written for product managers and
analysts. It follows the same four-step shape the product is built around —
**Plan → Observe → Govern → Connect** — and takes you from an empty screen to a
working, tuned alert.

It assumes the app is already running and reachable in your browser — if it
isn't yet, the [Quick Start](../quick-start.md) gets you from zero to a running
instance and a first working alert. If a term
here is unfamiliar, the [Concepts](./concepts) page explains every idea in plain
language; this guide focuses on *doing* rather than *defining*.

:::tip Want just one task?
The [How-to guides](../how-to/index.md) cover the common jobs one page at a time,
with a screenshot of every screen: connecting a warehouse, setting up an alert,
investigating a signal, inviting the team.
:::

Inside a project, the left sidebar starts with five pages — **Home**,
**Events**, **Alerts**, **Scans** and **Reconciliation** — and folds the rest
under **More**, in three sub-headings: **Plan**, **Quality** and **Admin**. The
menu is the same for every role. More opens by itself when the page you are on,
or the page the demo guide or the product tour points at, is inside it, and it
remembers whether you left it open. **Connect** is not in the sidebar: wiring
up a warehouse is done once in the organization's settings rather than per
project. This guide's chapters follow
the order you usually set things up in, **Connect → Plan → Observe → Govern**,
not the menu. Press `⌘K` (or
`Ctrl-K`) anywhere to search or jump. The palette's **Actions** group also
starts common tasks: New event, New metric, New branch, switching branch,
Invite member (owners) and the theme toggle.

---

## Before you start

1. Open the app and create the first account on the sign-in screen. **The first
   person to register becomes the owner of the organization** (and the instance's
   platform admin); everyone who registers after that joins as a **member**, who
   sees the projects they create or are added to.

   :::note Forgot your password?
   The sign-in screen has a **Forgot your password?** link. When the instance has
   email configured (see **[Email delivery](../run/security.md)** / the SMTP
   settings), it emails a single-use reset link that expires in one hour; open it
   to choose a new password. If email is **not** configured, no link is sent: an
   owner or admin of your organization can create a single-use reset link for
   you under **Settings → Organization → Members** and give it to you, and if
   nobody who could can sign in, whoever runs the server can print one with
   `tripl-admin password-reset-link <your email>`
   ([details](../run/configuration.md#tripl-admin)). To avoid leaking
   who has an account, the request always shows the same confirmation regardless of
   whether the address is registered.
   :::
2. After signing in you land on your projects. If you already have exactly one
   project, tripl takes you straight into it; otherwise you see the workspace
   dashboard.

   Everything you see belongs to an **organization**, and the address says which:
   the workspace is `/o/{org}` and a project page is `/o/{org}/p/{project}/…`
   (for example `/o/default/p/web/events`). Older links of the form
   `/p/{project}/…` still work and open the same page in the organization that
   holds the project. If you belong to more than one organization, the switcher
   above the project switcher in the sidebar moves you between them; each has
   its own projects, data sources, API keys and members. Its settings are under
   **Settings → Organization** (see the
   [Administration guide](../administer/admin-guide.md#organizations-in-the-app)).
3. From the dashboard you have two ways forward:
   - **Generate demo project** — a complete project on generated data to explore.
   - **New project** — an empty project for your real work.

:::tip Start with the demo project
For your first ten minutes, generate the demo project. It is fully populated and
needs no warehouse, so you can learn the product before wiring up any data.
:::

A **project** is one tracking plan and everything around it — its own events,
scans, metrics, and alert rules. Each project also has its own **members**:
only they (and the organization's owners and admins) can see it, and whoever
creates a project is an editor member of it. Add people in **Settings → Project →
Access**, as an **editor** or a **viewer** of that project. Organization roles
(owner, admin, member) and data-source connections are organization-wide, although
API keys can be bound to one project.
A company with an
iOS app, an Android app, and a website that share analytics is usually *one*
project; two unrelated products are two projects.

---

## Tour the demo project

Generate the demo project and open it. You now have a realistic catalog with
events, collected metrics, detector-produced anomalies, and schema/distribution
drift — all read from the **demo warehouse**, and kept fresh over time.

![The demo project on first open: the demo banner, the welcome panel and Home](/img/screenshots/demo-welcome.light.webp#gh-light-mode-only)
![The demo project on first open: the demo banner, the welcome panel and Home](/img/screenshots/demo-welcome.dark.webp#gh-dark-mode-only)

:::note The demo project is not your data
The demo's data lives in the **demo warehouse** — a database of generated
traffic on your own tripl server, shared by every demo and read through a
read-only role that sees nothing else. Its plan is written by a recipe; what it
observes is not faked: real scans, metric collection, anomaly detection and
reconciliation run **over** that warehouse, which a background writer keeps
advancing, with an incident every day. Alert deliveries are recorded to a **local simulated sink** — nothing is
ever sent to Slack, Telegram, email, a webhook, Jira, Linear, PagerDuty, or
Microsoft Teams. Delete or reset
it whenever you like; it never touches your real projects.

See **[The demo project](./demo-workspace.md)** for what the recipe writes,
what the pipeline observes, and what is intentionally unavailable.
:::

**Start with the coached chapters.** The welcome panel's **Start: Find what
broke** opens the first of them, and **Tour & chapters** lists them all — short
hands-on lessons: find what broke (open an incident, see the slice that explains
it, give a verdict), you were added to a project (find an event, open a signal
from a message, press Watch), edit an event, properties & value drift, review a
branch, reconcile the plan, route an alert, explore the rest, and last, how it
works inside (scan → metric → chart). A
strip under the demo banner tracks which chapter and step you are on and links
to the next action, a ring and a small tag mark the button that performs it,
and the demo guide in a corner of the window says what to do. Chapters
advance on **your** actions only: the scheduler keeps collecting the demo
warehouse in the background, and those collections never tick a chapter forward. Dismiss or
restart any chapter whenever you like. (Prefer to read first? **Take the
tour** walks the same surfaces without asking you to do anything.)

Then a good order to look around:

- **Events** — browse the tracking plan. Open an event to see its fields,
  values, tags, status, and recent change history.
- **Home** — where the tracking plan and your warehouse disagree (undocumented, missing and changed sharply), what you own or watch, and the health of the whole project.
- **Alerts → Rules** — see which alert rules are firing and
  where they route. Then open an event that is showing a signal and study its
  monitoring detail: the volume chart, the forecast, the heatmap, and the
  breakdown of what moved.
- **Reconciliation** — see the missing events (in the plan, no
  longer arriving) and the undocumented ones (arriving, not in the plan).

Once that makes sense, the sections below show how to build the same thing from
your own data.

---

## Connect: point tripl at your warehouse

> Skip this section entirely if you are only exploring the demo project.

tripl never stores your raw analytics events. It connects to a warehouse you
already run, reads from it on a schedule, and keeps only the aggregated counts it
needs.

### Add a data source

1. Open **Settings → Organization → Data sources**.
2. Press **New data source** for your warehouse — **ClickHouse**, **BigQuery**,
   **Databricks**, **Snowflake**, **Amazon Redshift**, **Greenplum**, **Trino**,
   **Amazon Athena**, or **PostgreSQL** — and fill in the connection details:
   - **ClickHouse**: host, port (8123), database, username, password. Optionally
     pick a **JSON path discovery** mode for `JSON`-typed columns.
   - **PostgreSQL**: host, port (5432), database, username, password. **Version 14
     or newer is required** — tripl buckets time with `date_bin()`, which older
     servers do not have, and the connection test refuses them. Optionally set an
     **SSL mode**, a **CA / client certificate**, and a **search path**.
   - **BigQuery**: GCP project ID, a default dataset, and a service-account JSON
     key pasted into the form. Optionally set the dataset **location**, a **max
     billed bytes** cost guard (100 GiB by default), and a **dataset allowlist**
     for the schema browser.
   - **Databricks**: server hostname, catalog, the SQL warehouse's **HTTP path**,
     and an access token — or, with **OAuth machine-to-machine**, a service
     principal's client ID and secret. Optionally set a **default schema** and a
     **schema allowlist** for the schema browser. Only SQL warehouses are
     supported; see [Connect your warehouse](../how-to/connect-your-warehouse.md#databricks)
     for the grants it needs.
   - **Snowflake**: account identifier, database, user, the **virtual warehouse**
     queries run on, and a password — or, with **Key pair**, the user's PEM
     private key. Optionally set a **role**, a **default schema** and a **schema
     allowlist**; see [Connect your warehouse](../how-to/connect-your-warehouse.md#snowflake).
   - **Amazon Redshift**: the Serverless workgroup's or cluster's endpoint, port
     (5439), database, username, password, and the same optional settings as
     PostgreSQL. Redshift sources have **no JSON columns**: a `SUPER` column is
     read as an opaque value. See [Connect your warehouse](../how-to/connect-your-warehouse.md#amazon-redshift).
   - **Greenplum**: the coordinator's host, port (5432), database, username,
     password, and the same optional settings as PostgreSQL. Greenplum 6 or 7,
     including the Cloudberry, Greengage and WarehousePG forks.
   - **Trino** (and Starburst): the coordinator's host and port (443), the
     **catalog** in the database field, a user name, and a password when the
     coordinator asks for one (sent only over HTTPS). Optionally pick the
     **scheme** (`https` by default), a **default schema** and a **schema
     allowlist**; see [Connect your warehouse](../how-to/connect-your-warehouse.md#trino).
   - **Amazon Athena**: the **AWS region**, the Glue **database**, and an
     **access key ID** and **secret access key**. Optionally a **workgroup**
     (`primary` by default), a **query result location** in S3, a **catalog**
     and a schema allowlist; see [Connect your warehouse](../how-to/connect-your-warehouse.md#amazon-athena).
3. Every warehouse — BigQuery, Databricks, Snowflake, Trino and Athena included — accepts a **query timeout in seconds**
   (300 by default).
4. Save, then click **Test** on the connection card.

![The New data source dialog, with the fields for ClickHouse](/img/screenshots/data-source-add.light.webp#gh-light-mode-only)
![The New data source dialog, with the fields for ClickHouse](/img/screenshots/data-source-add.dark.webp#gh-dark-mode-only)

tripl only ever *reads* from the warehouse; it never writes to it.

:::info Warehouses are not interchangeable
They support the same features, but not with the same guarantees.
ClickHouse, PostgreSQL, Greenplum and Trino are verified by **executing**
tripl's generated SQL against real servers in CI. BigQuery's SQL is checked on
every pull request by Google's own ZetaSQL analyzer, and its computed values are
proven on real BigQuery for release tags. Databricks is checked against a mocked
driver on pull requests; its live suite passed on release tags up to v0.3.2 and
is not run now. **Snowflake, Amazon Redshift, Amazon Athena, Trino and Databricks are in preview**: the
Type picker lists them as *&lt;name&gt; (preview)* and a connected source shows a
**Preview** chip on its card, until their live value-conformance suites pass on current releases
(see [proven versus believed](../develop/warehouse-parity.md#read-this-first-proven-versus-believed)).
There are also real differences in supported time-column types, nested
JSON behavior, TLS defaults and minimum versions.

Before you commit to a warehouse, read the
**[warehouse capability matrix](../develop/warehouse-parity.md)**. It states, per
capability, what is proven, what is merely believed, and what is bounded — plus
per-warehouse setup requirements, permissions and dialect-correct SQL examples.
:::

:::caution PostgreSQL TLS: know what your mode does
Left unset, **SSL mode** resolves to `require` for remote hosts and `prefer`
for localhost. An explicit `prefer` uses TLS if the server offers it and
**silently falls back to plaintext if it does not**, and `require` encrypts
without checking the certificate — to also authenticate the server, choose
`verify-full` and supply a CA certificate.
:::

:::warning Only owners and admins manage data sources
Connecting, editing, testing, and deleting data sources is restricted to the
organization's **owners and admins**. Members — project editors and viewers —
can use the events that a scan produces but cannot change the connection itself. Data sources live in the organization's settings and
are shared across the organization rather than scoped to a single project.
:::

Deleting a connection removes its scans with it. It is refused, with a conflict
naming the metrics, while an SQL metric in any project uses the connection, or
while metrics read a fact table bound to it. Move those metrics or fact tables to
another source first. A fact table that no metric reads does not block the delete.

### Read the connection health

Each connection card shows the result of its last test, led by its health word
(healthy / stale / failing, or an "untested" chip before the first test). A new
connection is tested as soon as you create it, and an edited one is re-tested
when you change its host, credentials or TLS settings. The **Warnings** count at
the top includes stale checks as well as failed ones.

- **Green** — the last test passed, or a scan read the source, within the last
  seven days.
- **Amber** — no successful test or scan has read the source for more than seven
  days, so tripl no longer treats it as a confident "healthy". Click **Re-test**
  in the card footer to refresh it.
- **Red** — the last test failed; the card shows the error message and offers
  **Re-test** and **Edit** in its footer.

:::note A test only checks reachability
A successful test means tripl can reach the warehouse right now. Data sources can
silently break later (rotated credentials, network changes), which is why tripl
greys out stale "healthy" checks instead of leaving a permanent green light.
Re-test if anything looks wrong.
:::

---

## Plan: write down what should be tracked

You can write the plan by hand, let a scan draft it from real data, or — most
commonly — do a bit of both.

### Option A — let a scan draft it

1. Create a **scan** that points at the warehouse table where your events land.

![The New scan form: what the scan does, its data source, the base query and the preview](/img/screenshots/scan-new.light.webp#gh-light-mode-only)
![The New scan form: what the scan does, its data source, the base query and the preview](/img/screenshots/scan-new.dark.webp#gh-dark-mode-only)
2. **Load the preview** to see the event names and fields tripl would create
   from the real data — worked out by the same planner a real run uses, and
   bounded by the window and sample it says it read — then run it.
3. The scan proposes **events, fields, and value lists** from what it actually
   found. Keep what makes sense and adjust the rest.

Set the scan's **Event name format** when event identity is assembled from field
values (for example `{action}:{category}`). The same template governs manual
creation for that event type: the event form previews the generated name and
requires every referenced field. This prevents a hand-written event and its
scan-generated counterpart from becoming two different catalog rows. A row whose
format resolves to nothing — every column it names was NULL for that row — is
skipped rather than becoming a nameless event, and the run report says how many:
*Skipped N rows whose derived event name was empty*.

This is the fastest way to turn an existing warehouse into a written plan, and
it is what populates monitoring later.

### Option B — write it by hand

![The event form: event type, name, title, description, status and owner](/img/screenshots/event-edit.light.webp#gh-light-mode-only)
![The event form: event type, name, title, description, status and owner](/img/screenshots/event-edit.dark.webp#gh-dark-mode-only)

1. **Event types** — create folders for related events (for example `Commerce`,
   `Onboarding`) so a catalog of hundreds of events stays organized.
2. **Events** — add events, give each a clear description, and attach the
   **fields** it carries. Mark any field that holds personal or sensitive data.
   Where a scan names the events of a type, the **Name** is written for you
   from the field values and is the identity collection matches on — put the
   human-readable label in **Title** instead (`Order paid`, `Video started`).
   The title shows beside the name in lists, the diff and the event page, is
   searchable, and can be changed at any time without touching the identity.
3. **Meta fields** — define **meta fields**, the documentation attributes every
   event carries whatever its type (owner team, Jira ticket, review date),
   reusable **properties** for templates you use in more than one place, and
   **relations** that declare a join between event types (a field on one holds
   the same value as a field on another).

### Option C — import a spreadsheet

If the plan already lives in a spreadsheet, save it as CSV and press
**Import CSV** on **More › Plan › Event types** (editors and above). A preview
lists what will be created, updated or skipped and every row error with its
line number before anything is written, and the import applies all rows or
none. See [Importing a tracking plan from CSV](./import-plan-csv.md).

### Reuse values with properties

Create a property under **More › Plan › Properties**, document the values the team
expects, and add the warehouse column or dotted JSON path that supplies it. Use
`${variable_name}` in event field or meta values; the event form shows matching
properties, documented values, and warnings for unknown tokens. A JSON field
must be valid JSON; tripl saves its canonical JSON form while preserving complete
template values such as `${variable_name}`.

Scans keep observed samples separate from the documented list, and the samples
accumulate — a re-scan merges what it saw into the stored evidence instead of
replacing it, so a value observed once does not vanish when later scan windows
stop carrying it. If a new value
appears, review the drift from the Properties table or the affected event: accept
it globally, accept a complete override for that event, snooze it, or mark it a
false positive. If a scan-created property should stay out of the plan, choose
**Exclude from scans** instead of delete so the next scan does not recreate it.

Scans also clean up after themselves: each catalog run deletes the properties it
created that nothing refers to any more — no `${token}` left in any event field
or meta value, no observed values, no drift, no override. Anything you renamed,
edited, documented, or excluded is left alone, and so is a property a single `${token}`
still names. See [Properties & templates](./variables-and-templates.md) for the
full workflow.

### Move events through their lifecycle

As events get built and verified, move them through their statuses — **Draft**,
**In review**, **Ready for dev**, **Implemented**, **Live** — and **Deprecate**
or **Archive** the ones you retire. The last step happens on its own: the
first data collection sees for an event in **Ready for dev** or **Implemented**
moves it to **Live**. **Draft** and **In review** events stay put, so stray
traffic never promotes an event nobody has signed off on, and so does an event
with a **required** field left empty. The promotion records when the event was
first seen, adds a history entry and an activity-rail entry signed **tripl
(scan)**, and comments on the
event's implementation ticket if it has one. It happens on main only and does not
wait for branch review: it records that the data arrived, not a plan edit (see
[Going live on its own](./feature-reference.md#going-live)).

Retiring an event is watched too. Once a day tripl looks for a **deprecated**
event still receiving traffic after its sunset date, and for one whose **Replaced
by** event has received nothing for 7 days. Both findings flag the deprecated
event —
it carries the lifecycle chip in the catalog and lists the finding on its page,
naming the quiet replacement where that is the problem — and a deprecated event's page shows
the migration as *Old 1,240/day → New 3,800/day*. See
[Sunset watch](./feature-reference.md#sunset-watch).

Verification is tracked separately: mark an
event **verified** once you've checked it, independent of its status. The two
axes really are independent — an event can be verified and still sit in
**In review** — which is why the **Review queue** tab counts events whose
*status* is `in_review`, and not the events nobody has reviewed yet. On the
Events page you can select several rows at once and use the bulk action bar to
**set status**, **mark as verified**, **assign an owner** (or **Unassign**, the
same picker's first entry, which clears the owner across the selection), or
**delete** in one go.
Saved views, column toggles, and filters (by status, tag, silent days, verified
state, or field value) help you work through a large catalog.

The **Status** filter takes several statuses at once — tick **Draft** and
**In review** to see both. Each lands in the page URL as its own `?status=`
parameter, so the combination survives a reload or a shared link. With nothing
ticked (**Any status**) the list shows every status except **Archived** — or,
on the review and archived tabs, the status that tab is for; tick **Archived**
to see archived events alongside the rest.

The toolbar's **Verified** filter takes **Any**, **Yes** or **No** and lives
in the page URL — `?reviewed=true` or `?reviewed=false`, with **Any** writing no
parameter — so "what still needs checking" can be bookmarked or sent to a
colleague. **Verified** is a flag of its own, separate from the **In review**
status: **Mark as verified** does not take an event out of the review queue.
The **Verified** column is off by default in the column picker, but it is forced
visible on the **Review queue** tab (`/events/review`), where the flag is the
point of the screen and a bulk **Mark as verified** would otherwise change
nothing you could see.

A few more things about the Events page:

![The Events page: every event with its health, recent volume, status and type](/img/screenshots/events.light.webp#gh-light-mode-only)
![The Events page: every event with its health, recent volume, status and type](/img/screenshots/events.dark.webp#gh-dark-mode-only)

- A row under the title switches between **All**, **Review queue (n)** and
  **Archived**; on the last two the page is titled **Review queue** and
  **Archived events**. The count on **Review queue** is project-wide: it ignores
  the tab, filters and search. The search term follows you between the three
  views.
- An event leaves the **Review queue** when its status moves on from
  **In review** (bulk **Set status**). **Mark as verified** only sets the
  **Verified** flag and keeps it there; a note above the queue says so, also for read-only members.
  **Traffic without owner** in the filter row narrows any view to events
  seen in the last 7 days that nobody owns yet; it replaces the **Owner** and
  **Activity** filters (picking either one clears it).
- **Chart signals** in the header counts open signals on the series the chart
  shows (the project total and each event type) only. The project-wide count on
  Overview and Anomalies also includes single events and metrics, so it can be
  higher.
- The **Event volume** chart starts collapsed. Ranges longer than 7 days group
  by day, and an open signal is marked on the chart.
- Clicking the **48h** column header toggles **Busiest first**.
- **Clear filters** clears the search box too.
- On a phone the filters fold behind a **Filters (n)** button. Each event
  becomes a card whose chips name themselves (for example *Recent signal*,
  *Health 89*, *48h*).
- On the **All** tab, type-specific field columns start hidden; turn them on in
  **Columns**.
- Clicking a row opens the event's page. Its header's **Discussion (n)** chip
  jumps to the event's comment thread, and while the event is unverified the
  **⋯** menu offers editors **Mark as verified**, the list's bulk action for
  this one event. Under the header,
  an **Overview / Specification / Monitoring / History** switch scrolls to each
  section and writes the choice to the URL (`?section=`), so a link reopens on
  it. The signal's chart leads with the flagged bucket and its own period (for
  example "6:00 PM · 45 vs 93 · −52% · one hour"); the **Change vs prior 24h**
  figure is labelled "last 24h", so the two comparisons do not read as a
  contradiction. On **By version**, a version keeps one colour in both charts,
  and the adoption share names its base ("of N events in 7d").
- **Saved views** are kept in your browser and hold the search, filters and
  sort.
- A viewer who follows a link to an event lands on its monitoring detail page.
- A new project shows a first-run state offering **New event**, **Import from
  a scan** and **Add many events**; while the project has no event types it
  offers **Create an event type** and **Import from a scan** instead, since
  every event belongs to a type.

---

## Plan safely with branches

Once a plan is live and people trust it, stop editing it directly. Change it on a
branch instead — the same idea as a pull request for code.

1. Open **Plan branches** and create a new branch (or pick **New branch from
   main** in the branch switcher). You get a private copy of the whole plan,
   and by default you are switched onto it as soon as it is created.
2. Make your changes on the branch. A branch switcher keeps every plan page in
   that branch's context, so the live (main) plan is untouched while you work.
3. Assign a reviewer with **Reviewer** and press **Submit for review**. tripl does not
   notify a reviewer when they are assigned — no email and no in-app message —
   so send them the branch link yourself.
4. The reviewer reads the **diff** — exactly what changed on the branch since it
   was created. Changes that landed only on main appear as the branch being
   behind, not as branch changes. Each row expands to the field-level detail:
   collections such as an event's field values, meta values and tags are broken
   down member by member (`currency: USD → EUR`), and the row links straight to
   the event, event type, or property it describes, opened in that branch. The
   selected branch lives in the page URL, so a review can be shared as a link.
   The reviewer leaves named comments and either requests changes or approves.

   ![A branch with one modified event, its review steps, Approve and Request changes](/img/screenshots/branches.light.webp#gh-light-mode-only)
   ![A branch with one modified event, its review steps, Approve and Request changes](/img/screenshots/branches.dark.webp#gh-dark-mode-only)

5. **Merge.** tripl matches events by name, so nothing is duplicated and the
   metrics, history, and alerts already attached to an event stay attached.
   Non-conflicting edits on either side merge automatically, including child
   state such as values, tags, photos/comments, overrides, and breakdown
   settings. If both sides changed the same state differently, merge reports a
   conflict until you choose a side for it in the Conflicts panel. A choice
   counts while main still holds the value you chose against; when main changes
   it again, the merge asks again. A new review round clears the choices.

**Ships in.** Type the app version a branch is released in (for example `6.21.0`)
in the **Ships in** field on the branch page. It stays editable after the merge.
Once the version has data, the **Release scorecard** card says whether each event
the merge added or changed arrived, arrived late, is too early to tell or is
missing. See [Release scorecard](./feature-reference.md#release-scorecard).

**Update from main.** When main has newer changes, the branch shows a note
under its change counts: neutral ("safe to merge") when main changed other
entities only, amber when main also changed something the branch changed.
**Update from main** brings main's newer changes into the branch without
touching your own. The dialog lists what main brings per entity type, then
every overlap — a field, event, property, meta field, relation or event type
that both sides changed — with two choices each: **Keep this branch** or
**Take main**. To decide a whole entity at once — or the whole list — use
**Keep this branch for all**, **Take main for all** or **Keep whichever is
filled in**, which keeps the side that has a value and this branch's where
both do; these replace choices you already made in their scope. When one side deleted something the other side edited, the
choice is between keeping it and deleting it (or restoring it); taking main's
deletion of an event type also removes what the branch added or edited under it.
Deletions are always picked one by one, never by the "for all" actions.
Catalog position is never asked about: when both sides moved an item, main's
position is kept — so a re-sort made on the branch is lost for items main also
moved — and a move made on one side only always lands. The
update runs once every overlap has a choice, and afterwards the branch counts
from main as it is now: kept values stay in the diff as branch changes, taken
values leave it. Approvals given before the update need renewing. A branch
created before complete merge baselines existed cannot be updated; copy its
changes to a new branch.

Handing a branch to a developer works the same way: send the link. Catalog
rows, diff rows and the command palette keep the branch in the URL
(`?branch=`), and an event opened from such a link shows a banner naming the
branch, so the developer reads the right copy rather than main's. On that
event's monitoring page, an event that is not yet live shows a **Spec** card —
the identity with a copy button, the fields with the ones that name the event
marked, values sampled from the column and an example payload — with **Copy as
JSON** / **Copy as Markdown** for the ticket. If a diff row carries a warning
that an event on the branch has **no scan identity**, fix that before merging:
such an event would never match its traffic.

If an event type has **owners**, merging a branch that adds, removes, or edits
the type itself (display name, description, color, order) requires a sign-off
from one of them. Changing only its fields or events does not. Only an owner who
can edit the project counts: approving takes editor access, so a type whose
owners are all viewers merges without one.

Owners can make review stricter under **More › Plan › Plan branches → Merge policy**:
require several distinct approvals and block authors from approving their own
branch. Approvals are tied to the reviewed plan hash, so any later content edit
makes them stale and requires review again. An approval also stops counting
once its author loses editor access to the project (removed, or demoted to
viewer); the branch marks it "(no access)" and leaves it out of the approvals
count. The Merge policy dialog on **Plan branches**
lists these gates in one place. Organization-wide rules (naming, forbidden
properties, sensitive fields, a protected main) are [plan
governance](../enterprise/governance.md), an Enterprise feature.

Optionally configure the **Implementation tracker** from Plan branches, in
**Jira** or **Linear** (a switch on the settings page picks one; Linear needs a
team id and an API key; switching between them clears the stored token or key,
so enter the new tracker's credential when you switch). After a merge, tripl creates one implementation ticket
for added/changed events and polls it in the background; when the tracker reports
it done — Jira's Done category, or a Linear state of type *completed* — those
events advance to `implemented` unless they are already further along the
lifecycle. This tracker is separate from a Jira or Linear alert destination,
which opens incident tickets from monitoring signals.

The notes below describe Jira. Each ticket tripl opens there carries a label naming the branch it came from
(`tripl-branch-<id>`), and tripl looks for that label before opening one. Jira's
create call has no idempotency key, so if a worker dies between opening the issue
and recording it, that label is the only way the retry can tell the issue already
exists rather than opening a second one — leave it on the issue. Two caveats
worth knowing: Jira indexes new issues asynchronously, so a retry within seconds
of the first attempt can still miss it; and if the search itself fails tripl
opens the ticket anyway, because a duplicate you can see and close beats a merged
branch with no ticket at all.

Select the merged branch to reach its ticket: the **Implementation ticket**
panel on the branch detail shows the ticket key as a link that opens the issue
in the tracker, and a chip that flips from `Open` to `Done` once the background poll
sees it closed. Branches that opened no ticket show no panel.

### See an event as it will be after merge

The diff lists a branch's work field by field, and a property change sits on the
property's row rather than the event's. To read one event whole, press **As
merged** on its row, or beside the event's item in a property's per-event
changes. A side panel shows the event as `main` will hold it after the merge:
what the branch changed, marked against `main` as it is now; what `main` changed
since you cut the branch, kept and marked "changed on main since this branch";
and its properties with their documented values. Anything both sides changed is
a **Conflict** — the merge will refuse the whole branch until you choose a side.
Once you have, the panel shows the side you chose. The panel's link (`?merged=…`) can be shared, and Back
closes it. See [Feature reference](feature-reference.md#tracking-plan-branches--merges)
for the details.

### Undo one change on a branch

A branch is not all-or-nothing. Expand any row in the diff and press **Revert**
to put that change back to the state the plan was in when the branch was opened:

- a change the branch **added** is discarded — the entity is deleted from the
  branch;
- a change the branch **edited** is written back, either every field at once or
  one field at a time (each field-change row has its own Revert);
- an entity the branch **deleted** is restored, together with its field values,
  meta values, tags, and per-event overrides.

Reverting only ever touches the branch — main is left alone — and it works while
the branch is open: a closed branch has to be reopened first, and a merged one
stays read-only. Neither takes any other plan edit (a closed one until it is
reopened), photos and Figma specs included; comments still work. Some things
are refused rather than half-done: an event's **photos** are not restored
(their files are not part of the plan snapshot); a field or event cannot come
back before the event type it belongs to, so restore the event type first; and
a change the revert cannot pin on one row, because several events share its
name or several answer to the successor it would restore, is refused. If the
plan already held those events when the branch was opened, undo the change by
hand: renaming one on the branch does not help. Renaming (or removing) one
helps only when the branch itself added the duplicate.

### Move or copy changes to another branch

When review splits a task in two, the changes that belong to the new task do
not have to be authored again. On the branch's page, tick the rows in
**Changes** and choose **Move to branch…** or **Copy to branch…**:

- **Move** puts the changes on the branch you pick and undoes them here, exactly
  as **Revert** on each row would.
- **Copy** puts them on the branch you pick and leaves this branch as it is.

Pick an open branch, or **New branch…** to cut one from main with a name and a
description. The dialog previews the transfer before anything is written — it
makes every write and throws them away — and lists:

- **Will move / Will copy**: the rows you ticked. A rename shows in the
  Changes list as one row or as two (a removal and an addition); ticking
  either half ticks the other, this list names both halves, and the dialog
  and the confirmation count it as one change.
- **Also carried**: what those rows cannot land without, each with the row that
  needs it. An event brings the new event type it belongs to, the new or edited
  field and meta field its values use, the new property its `${token}` names
  and the new event it is superseded by. A move also takes what this branch
  would otherwise lose when the rows are undone here: the remaining new events
  of a moved event type, the events valued for a moved field, the relations on
  a moved field, the properties documenting values for a moved event and the
  events using a moved property's token.
- **Skipped (already on target)**: rows the other branch already says the
  same. A move still takes them off this branch.

The transfer refuses rather than guesses, and names every row it refuses at
once. Fix the other branch and try again:

- **The other branch edited the same field.** Undo that edit there, or leave
  the row out.
- **The name is already taken there** with different content. Rename or remove
  it there, or make the two the same.
- **Something the row needs is missing there** (its event type, a field, a
  meta field, a successor), usually because the other branch deleted it. Add it
  back there, or include the row that adds it.
- **A deleted event type, field or meta field.** Deleting one on the other
  branch would also delete every event, value or relation that uses it there,
  including ones only that branch has. Delete it on that branch directly. For
  the same reason, renaming an event type, field or meta field (which the list
  shows as a deletion plus an addition) cannot be transferred.
- **An added event with review comments cannot be moved**: undoing it here
  would delete the comments, since main has no copy of the event to keep them
  on. Copy it instead (the comments stay here), or resolve and delete them
  first.
- **The two branches were cut from different versions of main.** The message
  names the branch that is behind: run **Update from main** on it (the link
  opens it), then try again. A new branch is always cut from main as it is now,
  so a branch opened before main last changed has to be updated before its
  rows can move to a new one.

A few things to know:

- A transfer does not reset review status on either branch. Approvals given
  before it go stale like after any other edit.
- Photos are copied to the other branch, but a move cannot take a photo change
  off this branch: undoing a change does not restore photos. Remove them here
  by hand if they should go. For the same reason, a moved deletion of an event
  that had photos brings the event back here without them.
- With **New branch…**, the branch is created when you confirm, and then the
  rows move. If main changed in that moment the transfer is refused and the new
  branch stays empty and selected; delete it if you do not need it.
- Copying a new event or property to two branches makes the second one to
  merge conflict by name with the first.

### Branch best practices

- **One branch per change.** Keep a branch focused on a single addition or
  cleanup so the diff is easy to review and quick to approve.
- **Review before merge, always.** The diff and reviewer step exist precisely so
  the live plan is never half-finished or broken.
- **Keep main releasable.** Treat main as the version analysts and alerts rely
  on; do experimental work on branches.
- **Know which renames a merge understands.** A merge matches rows by name, so a
  rename can read as deleting one row and adding another — which strands what
  hung off the original: its metrics, its change history, the property values
  observed against it, and any alert filter that named it. Spec **photos** are
  the exception, because they travel in the plan snapshot: the merge re-attaches
  them to whichever row ends up holding the name.
  - **A row a scan discovered survives it.** tripl remembers the name such a row
    arrived under, and a merge uses that remembered name to recognize a rename
    and move the existing row instead of replacing it. Renaming a scanned
    **event** or a scanned **property** on a branch is safe.
  - **A row with no remembered name does not.** An event written into the plan by
    hand and a property you added yourself have no scanned name behind them, so
    nothing identifies them across a rename and they still merge as a delete plus
    an add. Neither does a rename tripl cannot pin to one row — two events under
    the same event type sharing a remembered name are left alone rather than
    guessed between.
  - **Everything else reads as delete-plus-add whatever its history:** renaming
    an **event type**, a **field**, or a **meta field**, and moving an event to a
    different event type, which is a move rather than a rename and is applied as
    one.
  - For the renames that do not survive, edit the description, fields, or tags
    instead of renaming when you can; when you cannot, expect to re-attach
    anything the old row carried.

### Recovering from a mistake

:::warning Branch review is the real safety net
The branch review step is your best protection — it is far easier to catch a
mistake in a diff than to unwind it afterwards. **Before** a merge, any change on
a branch can be reverted from the diff (see [Undo one change on a
branch](#undo-one-change-on-a-branch)). **After** a merge there is no "undo merge"
button, and deleting an event is permanent: an event and its change history are
removed outright — the **Audit log** keeps an `event.delete` row naming who
deleted it and when, which tells you what happened but does not make the values
recoverable — and its collected metrics are keyed to the event internally, so
re-creating an event with the same name produces a **new** event with no prior
metrics or history. Post-merge recovery is manual.
:::

If something lands on main that shouldn't have:

- **A wrong edit or merge** — open the **Audit log** (under **More › Admin**) to see
  exactly who changed what and when, then make a follow-up branch that sets the
  values back and merge it through review. An action older than the first page
  is still reachable: page back with **Older** (or narrow the filter first).
  An audit row also shows **which branch** the write was made in — a chip naming
  the working branch, or no chip for a write that was not branch-scoped (main, or
  an action with no branch to name at all) — which is how you tell a branch edit
  that arrived through a merge from someone editing main directly while tracing a
  wrong change. Event creates, edits and deletes are in this log too, with the
  branch chip like any other plan write. Each event also has its own field-level
  change history on its detail page, which is where the **before and after
  values** live and which helps you work out what the correct values were — that
  history is removed with the event, while the audit row survives it.
- **A deleted event** — re-create its definition by hand (description, fields,
  tags) and let monitoring start collecting again from the next scan. The
  deleted event's earlier metrics and history are not restored.

---

## Write down what the plan cannot say: Docs

Some knowledge does not fit in an event definition: which warehouse table
double-counts retries, how to query a checkout funnel, why a field is in cents.
**More › Plan › Docs** keeps it as Markdown notes next to the plan, for people and for
AI agents (they read the same notes through MCP and `tripl docs`).

![A note in Docs, with links to events and the language switch above it](/img/screenshots/docs-note.light.webp#gh-light-mode-only)
![A note in Docs, with links to events and the language switch above it](/img/screenshots/docs-note.dark.webp#gh-dark-mode-only)

1. Open **Docs** and choose **New note**. A path with a `/` makes the folder
   too — `recipes/checkout-funnel.md`. Pick **This project** or the
   **Organization** root: organization notes show up in every project of the
   organization.
2. Write Markdown in the editor; the preview on the right renders it as you
   type. Link plan entities by name with `[[event:checkout_started]]`,
   `[[event-type:checkout]]` or `[[field:checkout/amount]]` (add `|label` for
   your own link text). A link that points at nothing on the main plan turns
   red and is listed above the note, so a rename never breaks a note silently.
3. Optional frontmatter at the top sets the title, a description, tags and the
   audience (`human`, `agent` or `both`).
4. **Save**. Every save is a revision: **History** shows who changed what, with
   a diff, and **Restore** brings an earlier version back as a new revision.

Notes that link to an event or event type appear on its page under **Notes**,
with **New note about this** for editors. **Ctrl/⌘+P** on the Docs page opens
any note by title or path, and the global search (**Ctrl/⌘+K**) finds notes by
their text. **Import / export** moves a whole folder of `.md` files in or out as
a zip — an agent skill (`SKILL.md` plus `references/`) imports as it is.

Viewers read notes; editors write them. Notes are not branch-aware: there is one
version of each, and links resolve against main. More in
[Docs catalog](./docs-catalog).

---

## Observe: watch the data

With a plan in place and metrics collecting, monitoring comes to life: tripl
learns the normal rhythm of every event — including time-of-day and weekday
patterns — and raises a **signal** on an unexpected spike or drop. Detection
is on for a new project. A project created before this change keeps its setting,
off until an admin turns it on in **Project settings → Monitoring**. It needs no
alert rule.

- **Home** — start here for the state of the whole project.
- **Alert rules** (Alerting › Rules) — the list of your alert rules, each attached to a scope, with
  the condition it watches for, where it routes, and its live state.
- **Metrics** — define project-wide metrics of three kinds: **From tracked
  events**, **From a fact table**, or **Custom SQL**. A new metric starts on
  **From tracked events**; a kind card says so when the project has no events
  or no fact tables yet. The form opens on a template gallery — **Start from
  scratch** skips it, and **Browse templates** brings it back. A metric can
  have an **Owner**, shown as an avatar on its catalog row. Create one with
  **Create metric**, or **Save as draft** — a draft is not
  collected until **Activate** on its page. Creating a Custom SQL metric whose
  query has not previewed cleanly asks first. The top bar reads
  **Metrics › <metric> › Edit** while you edit one. Fact tables keep a reusable read-only query, introspected columns,
  and named filters; a fact metric applies an aggregate or ratio to them. Active
  metrics collect on schedule and open the same monitoring drilldown as event
  volume. The drilldown links back to the source fact table, shows when the next
  collection is due, and can reveal the generated primary batch SQL without
  executing it — to viewers too, since it is built from configuration they can
  already read. Running **Recompute** on a fact metric refreshes the other
  active metrics on that fact table in the same multi-aggregate batch rather
  than scanning it once per metric. The catalog lists every metric, keeps its
  search, status, kind, review-status and stat filters in the address (so Back and shared links
  return to the same view), and reports a finished **Collect now** even if you
  have moved on to another page. A metric carries a reviewed mark, set with
  **Mark reviewed**. A metric page's **⋯** menu has **Create alert…**, which
  opens the rule form already scoped to that metric. Archiving, one metric or
  many, can be undone from the confirmation toast.
- **Fact tables** — saving a fact table reads its columns from the SQL whenever
  the SQL or data source changed since the last **Preview columns**, and checks
  that the timestamp column is one of them. Named row filters are written in a
  SQL editor that completes the table's columns. **Delete fact table** in the
  editor, or **Delete** in a row's **⋯** menu on the list, removes one; while
  fact metrics still read it, the refusal names them.

Open an event's **monitoring detail** (from the event or one of its signals) to
see, across tabs:

![An event with a drop: the chart, the signal awaiting a verdict and Why it changed](/img/screenshots/event-monitoring.light.webp#gh-light-mode-only)
![An event with a drop: the chart, the signal awaiting a verdict and Why it changed](/img/screenshots/event-monitoring.dark.webp#gh-dark-mode-only)

- **Volume** (**Value** for a catalog metric) — every drilldown opens on the
  last 7 days, at hourly granularity or the metric's collection interval if
  that is coarser. Granularities that would draw more than 500 points over the
  selected range are not offered, except the collection interval itself: a
  15-minute metric can always be read at 15 minutes, with its anomaly band.
  When you pick a coarser granularity, event
  volumes and additive metrics (counts and sums) add up, while ratios,
  averages, percentages and distinct counts are averaged, so a conversion rate
  stays on its own scale. The range, granularity, tab and filters are kept in
  the page address, so a link or a refresh reopens the same view. The chart
  of an event, an event type or the total volume includes a short **forecast** of where
  the next native-interval point should land — a hollow point with a whisker for
  its likely range — only when the selected granularity matches that collection
  interval, plus a strip summarizing the latest signal (**Flagged bucket**,
  **Change**, **Actual**, **Expected**, **Deviation**) and **top movers** showing
  which slice of the data moved. The chart has a legend, a partial first or last
  bucket of a rolled-up range is drawn dashed, and the caption under it says
  what one point is and how fresh the series is: *Hourly · newest bucket 12m
  ago · collected 8m ago · next Sep 26, 3:00 PM* (or *next collection due now*),
  the last two from the scan's own collection record. The signal summary offers
  **Annotate** to mark the flagged bucket, on every scope. A metric's **Delete** is in the page's **…** menu, and the project
  total's page is titled **Total volume**. Other rollups omit the forecast because one
  native bucket is not a forecast for the whole aggregate bucket. You can also
  add **annotations** to mark deploys, releases, or incidents directly on the
  chart. Pick the day from the calendar (arrow keys move by day and week, Page
  Up/Down by month) and type the time beside it; it is your local time, and
  starts at now. Annotations draw in a neutral
  color so they cannot be mistaken for anomalies, and deleting one asks first
  (a project-wide annotation is removed from every monitoring chart in the project).
  Markers you did not draw yourself — **Release *version*** when a new app
  version goes live, and deploy markers posted by a pipeline — show muted with a
  small icon; **Show releases** hides them and leaves your own annotations in
  place. See [Chart annotations](./feature-reference.md#chart-annotations).
- **Heatmap** — activity by hour of day and day of week; a cell's detail appears
  on hover or tap. It needs a scan that collects hourly or finer; on a 6-hour, daily or weekly scan the tab explains that there is no hour-of-day detail instead of drawing a mostly empty grid.
- **Distribution** — whether a field's mix of values is drifting (reported as a
  PSI score and a band of *normal / minor / significant*).
- **Breakdowns** *(event-level)* — splits an event's volume into one series per
  value of a chosen column. For the scan's designated platform column, share
  anomalies are called out separately when one platform's ratio changes even
  though total volume remains stable. The tab has its own range and
  granularity controls. The chart draws up to eight values at
  once and says how many it left out; pick values below it to compare others.
- **By version** — appears only when the event's scan names an app-version
  column. It splits volume across recent releases, tracks adoption, and lists
  **release regressions** (what disappeared or dropped in the newest release
  versus the previous one; while a new release is still rolling out with
  nothing found, the list keeps the release before it and says so — see
  [Hand-over](./anomaly-detection.md#release-regression)). The regressions list covers the whole scan, not
  only the event you are looking at; each row links to its event. Scans without
  a version column simply don't show this tab.

Choose how many releases remain visible under **Settings → Project → General →
Version monitoring**. The same value applies immediately, without recollecting
data, to event charts, adoption/project totals, and catalog metric version
charts. Older releases are combined into **Other**.

**Schema drift** — a new field appearing, a relied-upon field vanishing, or a
field carrying new values — surfaces in the catalog alongside your events.

:::note "No data yet" is normal at first
Several of these views read directly from collected metrics, so they stay empty
until a scan has actually run and gathered counts. You'll see messages like *"No
metrics data available — run a scan to start collecting volume metrics"* on the
volume chart, a similar prompt on the heatmap, and *"No breakdown groups yet"* on
Breakdowns. None of these mean anything is broken — they mean metrics haven't
landed for that scope yet. Connect a source, run a scan, and give it time to
collect before judging what detection shows.
:::

To use Breakdowns, edit the event and add a column under **Metric breakdowns**,
then run a scan; its volume will then split into a series per value of that
column.

If the defaults are too sensitive or too quiet for a given event, tune what
counts as "abnormal" in the project's **Detection settings**.

---

## Alerting: get the right person notified

A signal only helps if someone hears about it. Open **Alerts**. It is
split into four tabs: **Inbox** (incidents to triage, and where an alert link
lands you), **Rules** (every alert rule with its live firing state — replay,
mute, edit and delete sit behind each row's **…** menu), **Destinations** (the channels rules route to), and
**Delivery log** (every delivery, for checking whether a message physically went
out). A project with nothing configured yet skips the tabs and shows a guided setup
instead, which also asks which scan the first rule should watch. Once the project
has a scan, that setup opens on **Where should alerts go?**: pick Slack, Telegram
or email, fill in the channel, and **Create daily digest** creates the destination and
an alert rule in one step — volume changes and release regressions only, sent as
a daily digest at 09:00 project time. Another channel, or a rule of your own,
is behind **Set it up manually**. A member without the editor or owner role
gets **Send instructions to the owner** there instead: the steps as copyable text.

![Alerting → Rules: each rule with its condition, destination and live state](/img/screenshots/alert-rules.light.webp#gh-light-mode-only)
![Alerting → Rules: each rule with its condition, destination and live state](/img/screenshots/alert-rules.dark.webp#gh-dark-mode-only)

### 1. Add a destination

Create at least one place alerts can go. tripl supports:

- **Slack** (incoming webhook URL)
- **Telegram** (bot token + chat ID)
- **Webhook** (a generic endpoint that receives a JSON payload, with an optional
  secret header for auth)
- **Email** (one or more recipient addresses; SMTP host and credentials come from
  the instance config)
- **Jira** (opens a new issue per delivery)
- **Linear** (opens a new issue per delivery)
- **PagerDuty** (an Events API v2 integration key and a severity; see
  [PagerDuty](./alerting.md#pagerduty))
- **Microsoft Teams** (a channel webhook URL that receives an Adaptive Card; see
  [Microsoft Teams](./alerting.md#microsoft-teams))

The [destination table](./alerting.md#destinations) lists what each one needs.
Mark the destination **enabled** when you save it.

:::note Not in the demo project
A demo project cannot send anywhere: it only accepts its own local demo sink, and
adding any of the destinations above is refused. Rules, replay, deliveries, and
the Inbox are still fully explorable there — the sends are simulated and recorded
locally. See [The demo project](./demo-workspace.md).
:::

### 2. Create a rule

A rule decides *which* signals are worth interrupting someone for and routes them
to a destination. The editor walks four steps: **What to watch** (the scopes),
**When** (spikes, drops or both, how big a change has to be — a new rule starts
at 30% — and a **cooldown**, entered as an amount and a unit, so the same
problem doesn't notify you repeatedly), **Where** (the destination), and
**Customize message**, collapsed until you want to change the template. AI explanation and owner notifications are under
**Add to each alert**; the rule's on/off switch is on its row in the list. Saving confirms with a toast. Schema drift, distribution drift,
property value drift, and release regressions are separate opt-in toggles; they
stay off until the rule explicitly subscribes to them.

![The New alert rule dialog: what to watch, when, and the cooldown](/img/screenshots/alert-rule-new.light.webp#gh-light-mode-only)
![The New alert rule dialog: what to watch, when, and the cooldown](/img/screenshots/alert-rule-new.dark.webp#gh-dark-mode-only)

:::tip Simulate before you switch it on
Use the rule's **Replay** (in its **…** menu; it runs as soon as it opens) to run
recent days of real data against it and see exactly what it *would* have sent — you can even override the cooldown to compare.
Tune it until it's signal rather than noise before turning it on.
:::

### 3. Track what was sent

- **Deliveries** records every alert that went out — its full content and whether
  it succeeded — with filters by status, channel, destination, rule, and scan.
- The **Inbox** is one row per incident, with six actions: **acknowledge**,
  **resolve**, **mute** (1h / 24h / 7d / indefinitely), **reopen**, **false
  positive**, and a **note** on its own. The first four of those stop further
  alerts for that incident — but only a mute lasts beyond the incident, and only
  a false positive tells the detector anything. See
  [Silencing an incident](./alerting.md#silencing-an-incident).
- After a bad deploy you rarely want to press those buttons twenty times: tick
  the incidents' checkboxes and the **N selected** bar acknowledges, resolves,
  reopens, notes or mutes all of them at once. It is the same decision applied N
  times, with one exception — **false positive** stays per incident, because it
  permanently retunes the scope it fired on. See
  [Acting on several incidents at once](./alerting.md#bulk-actions).

:::note "My alert never fired"
If you expected an alert and the Deliveries list says *"No deliveries yet"* or the
Inbox says *"No correlated alert groups"*, work through this checklist:

1. **Is there data to alert on?** Alerts come from monitoring signals, which come
   from collected metrics. Event signals need a scheduled scan; fact and SQL
   catalog metrics produce signals and alerts from their own collections without
   a scan.
2. **Is the rule enabled, and the destination enabled?** Both must be on.
3. **Does the rule actually match?** Check its scope, direction, and minimum
   change size — a real anomaly that's smaller than your threshold won't send.
4. **Is the cooldown swallowing it?** A recent delivery for the same problem can
   suppress the next one until the cooldown elapses.
5. **Did delivery fail?** Set the Deliveries status filter to **Failed** to see
   transport errors (a bad Slack URL, an SMTP problem, etc.). A failure from a
   transient network error — unreachable host, refused connection, a timeout —
   retries itself a few times over the following minutes; any other failure,
   every Jira or Linear delivery, and a delivery whose destination was
   disabled at the time, waits for the row's **Retry** button.
6. **Did you silence it yourself?** An incident you acknowledged, resolved, muted
   or marked a false positive stops delivering — and **acknowledged** counts,
   which is the one people do not expect. Handled incidents sort below open ones,
   so use the Inbox's **status** filter to find it rather than scrolling.

Replaying the rule against recent data is the quickest way to confirm whether it
*would* match before you wait for the next real anomaly.
:::

---

## Govern: keep plan and reality honest

![Reconciliation: data match, undocumented events to accept and missing events to archive](/img/screenshots/reconciliation.light.webp#gh-light-mode-only)
![Reconciliation: data match, undocumented events to accept and missing events to archive](/img/screenshots/reconciliation.dark.webp#gh-dark-mode-only)

- **Reconciliation** — run this regularly. It's your gap checklist:
  missing events (in the plan, no longer arriving) to retire, and undocumented
  events (arriving, not in the plan) to add to it.
- **Audit log** — every meaningful change, filterable by who, what, and when,
  and paged with **Newer** / **Older** so the list is not limited to the most
  recent entries. Each entry also names the **branch** it was written in, so two
  contradictory edits to the same object on two branches are told apart rather
  than reading as one person changing their mind. Entries with no branch chip
  were written on main, or are actions that have no branch to name at all
  (alerting, scans, data sources, users, API keys). This is also your first stop
  when recovering from a mistaken change.
- **Roles** — under **Settings → Organization → Members**, invite teammates into the organization as
  a **member**, an **admin** or an **owner**. Owners and admins hold every
  project and manage people, data sources and scan SQL; an admin cannot make or
  remove owners. A member sees only the projects they are added to, as an
  **editor** (can change the plan, and alerts) or a **viewer** (read-only) of
  each — set per project under **Settings → Project → Access**. Instance-wide
  operator settings (security, observability) belong to the platform admin,
  which on a self-hosted instance is whoever registered first.
- **API keys** — issue keys for scripts and AI agents, scoped to **read** or
  **write**, optionally locked to a single project and given an expiry. Revoke
  them at any time. See the [Agent API guide](../integrate/agent-api-guide) for
  details.

---

## A realistic first week

If you're rolling tripl out on real data, this order tends to work well:

1. **Day 1** — connect your warehouse and run a scan to draft the plan.
2. **Days 2–3** — clean up the draft: descriptions, types, sensitive-data flags,
   value lists. Invite your team.
3. **Day 4** — let metrics collect, then review the first signals and tune
   detection sensitivity on the events you care about most.
4. **Day 5** — add alert destinations and a couple of rules, replay them, and
   turn them on.
5. **Ongoing** — make plan changes on branches with review, and run
   reconciliation regularly to keep plan and reality in step.

---

## Quick troubleshooting reference

| Symptom | Most likely cause | What to do |
| --- | --- | --- |
| Charts say "no metrics data" | No scan has collected counts yet | Connect a source, run a scan, wait for collection |
| Data source card is amber | No successful test or scan in seven days | Click **Re-test** on the card |
| Data source card is red | Connection failed | Fix credentials, **Edit** then **Re-test** |
| "By version" tab missing | Scan has no app-version column | Set the version column on the scan (optional) |
| A deleted scan property comes back | Its source binding is still present | Use **Exclude from scans**; restore it later if needed |
| A scan-created property disappeared | A catalog run retired it — nothing in the plan referenced it. A scheduled collection does this too (a property minted from a scalar column only when the scan sets **Limits → Lookback (hours)**), so it can happen without anyone starting a scan | Expected cleanup; edit, document, or exclude a property you want kept |
| A property value keeps showing as drift | It is outside the effective documented list | Accept it globally or for that event, or resolve/snooze the drift |
| Alert never arrived | No signal, rule off, threshold/cooldown, or delivery failed | Work the "alert never fired" checklist above |
| Wrong change merged | — | Use the **Audit log** + a corrective branch through review |
| Event deleted by mistake | Deletion is permanent | Check the **Audit log** for who deleted it and when (an `event_type.delete` row, if the whole type went with it); re-create the definition by hand — earlier metrics/history are not restored |

For a wider list of issues, see [Troubleshooting](./troubleshooting).

---

## Compare a SQL metric draft with its saved definition

Before saving an edit to a SQL metric's filter or denominator, open the metric
and press **Compare with saved** in the Query card. tripl runs the saved query
and your draft against the same data source, interval and recent window, then
shows both series side by side with the absolute change and the percentage
change per bucket. The totals line gives the net shift the KPI would see in
that window.

How to read it:

- Bucket times follow the rest of the app: an hourly or finer bucket is shown
  in your local time, with the offset in the column header, and a daily or
  weekly bucket is the UTC day it covers, labelled UTC.
- **—** in a cell means no value, not zero. A bucket present on only one side
  is counted as missing and excluded from the totals.
- A **zero saved baseline** has no percentage (the change is still shown in
  absolute terms).
- If one side's preview fails or times out, the comparison names that side and
  is withheld, so a half-result never looks like a clean comparison.

Comparing is a dry run: it never changes the saved definition or the values
already collected.

## Where to go next

- Don't recognize a term used here? → [Concepts](./concepts)
- Keeping team notes and agent skills next to the plan? → [Docs catalog](./docs-catalog)
- Automating tripl from a script or agent? → [Agent API guide](../integrate/agent-api-guide)
- Working on tripl itself? → [Architecture](../develop/architecture) and
  [CONTRIBUTING.md](https://github.com/tripl-io/tripl/blob/main/CONTRIBUTING.md)
