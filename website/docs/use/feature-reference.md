---
title: Feature Reference
sidebar_position: 7
---

# Feature Reference

This page is a complete map of tripl's user-facing surface, grouped by job
— **Plan**, **Observe**, **Govern** — plus the cross-cutting tools (branch switcher, command
palette, activity feed, AI). Each subsection states what the feature does, how
you reach it, and the key options it exposes.

For the underlying mental model (events vs. event types, scopes, signals) read
[Concepts](./concepts.md) first. For step-by-step walkthroughs see the
[User Guide](./user-guide.md); for fixes see [Troubleshooting](./troubleshooting.md).

:::note Permissions
Roles come in two layers. The **organization role** is `owner`, `admin` or
`member`; in this reference **owner** and **owner-only** mean an owner *or an
admin* of the organization (an admin differs only in not managing owners). The
**project role** of a member is `editor` or `viewer`.

A project is visible only to its **members** and to the organization's owners
and admins; anyone else gets **Project not found**. Mutations
(create/update/delete) inside a project need an **editor** membership (or an
owner/admin); viewer members are rejected. Renaming, resetting a project and
managing who has access (**Settings → Project → Access**) are for owners and
admins and for its creator while the creator holds an editing role (a creator
who is a viewer member gets `403`; a removed creator gets **Project not
found**). Deleting a project is owner-only.
Data sources, members and the audit log require an owner or admin. The
**Instance** settings are for the owners and admins of the organization and the
**platform admin**; the operator sections among them (Security & access,
Observability, System, and the server paths and size cap under Storage) are the
platform admin's alone. Owner-only command-palette entries (such as
**Runtime**) are hidden for everyone else.
:::

## Navigation model

The project sidebar starts with five pages and folds the rest under **More**.
The menu is the same for every role; the addresses are the ones the pages
always had.

| Where | Surfaces |
|------|----------|
| Main pages | **Home** (`/overview`, was Overview), **Events** (with one entry per event type under it), **Alerts** (`/alerting`, was Alerting), **Scans** (`/scans`, briefly named Data), **Reconciliation** |
| **More › Plan** | Event types, Properties, Meta fields, Relations, Docs, Plan branches, Plan history |
| **More › Quality** | Anomalies, Duplicates, Coverage, Metrics, Expected windows |
| **More › Admin** | Audit log (owners only; the heading is hidden with it) |

**More** opens by itself when the page on screen is inside it, and when the demo
guide or the product tour points at a page inside it; otherwise it stays as you
left it. On the first visit after the change it is open for a browser that has
used tripl before, so nobody's pages disappear, and folded for a newcomer. While
More is folded, a dot on its row says when something inside it wants a look
(open signals on Anomalies, open property drift); hovering or focusing the row names them, for example "More 9 open signals". The collapsed icon rail lists
every page, More's under their sub-headings' initials. The command palette still
finds a page by its old name (Overview, Alerting, Scans).

Above the groups sit the **project switcher**, the **branch switcher** (shown
only inside a project), and the **Search or jump** button (⌘K). The pinned
footer holds **Project settings** and **Concepts** (the in-app domain primer),
then your user row: the whole row opens the **account menu** (**Profile**,
**Settings**, **Documentation** — docs.tripl.io in a new tab — **Appearance**,
**Sign out**); the **Search or jump** palette has a **Documentation** row too; **Appearance** opens as a
popover beside the button that opened it. The top bar's crumbs are links: the
project, then the surfaces under it (**Alerts › Rules** opens the
Alerts page and then its Rules tab). A More sub-heading (Plan, Quality, Admin) is
not a page, so its crumb stays plain text, and a main page has none. While the pages read a
plan branch, a **branch strip** under the top bar names the branch and its
status, offers **New event** on that branch (to editors, until it is merged or
closed), and the way back to main. The top bar's **Activity** button opens
and closes the activity rail, the project's most recent activity, newest first (see [Where things show up](#where-things-show-up)). The **Search or jump** palette also finds every
settings section by what it holds ("timezone", "api key", "dark mode") and
offers create actions. Collapsed to an icon rail, the
sidebar keeps the project and branch switchers, Project settings, Concepts and an
account menu, with each icon named in a tooltip. Below 1024px the sidebar is a
drawer opened from the top bar, and below 1600px the activity rail is too. Badge counts come from
the cheap project summary: Events (active events), Event types, Properties,
Anomalies (the open monitoring signals that have no
[verdict](./anomaly-detection.md#signal-verdicts) yet — the same number the
Anomalies page's default **Needs verdict** view shows — when any are open), and Alerts (open incidents, in solid red, when any
are open). The Plan counts describe main, so they are hidden while a branch is
active. Meta fields, Relations, Docs, Metrics, Plan branches, Coverage, Data, and
Audit log carry no count.

**Keyboard shortcuts.** Letter keys work anywhere outside a text field. **?**
opens the shortcut sheet, which lists them all. **c** presses the page's
**New …** button (New event, New metric), or the create button a page marks as
its own when it is labelled otherwise (**New rule**,
**Create key**). **/** focuses the list's search box, and **Ctrl K** (**⌘K** on a
Mac) opens **Search or jump**. **Esc** closes a dialog, menu or drawer.
Inside a project, **g** then a letter, pressed within a second, goes to a page:
**g o** Home, **g e** Events, **g t** Event types, **g m** Metrics, **g n**
Anomalies, **g a** Alerts, **g s** Data and **g b** Plan branches. Like the
other letter keys, the sequence is ignored while you type in a field or while a
dialog or menu is open.

**List filters on a phone.** Below 640px, a list page's filter chips fold into
one **Filters (n)** button, n being how many are set. It opens a bottom sheet
holding the chips (and the date pickers beside them), where filters still apply
as you pick them; **Done** closes it. The search box stays in the row.

---

## Plan

### Event catalog

**Where:** Events (the default project landing surface).

The catalog is a table of plan **events**, split into one tab per **event type**
(plus an "all" view). Each row shows the event name, status, tags, recent volume
and its latest anomaly **signal** state. An event type with open drift gets one
**schema-drift badge** beside the page heading, once per type rather than on
every row of it; the events table on an event type's settings page shows that
type's badge above its toolbar. Under a per-column field or meta filter the
heading's **Total** becomes **Matching**: the matches among the rows checked so
far, as the table footer counts them. Controls include free-text search (`%` and `_` are searched as literal
characters, as in the metrics catalog, fact table and chart searches, and in the
field and meta value filters), status and tag filters, a
"silent since N days" filter, a **Verified** filter (Any / Yes / No,
carried in the URL as `?reviewed=true|false`; **Verified** is a flag of its own,
separate from the **In review** status), an **Owner** filter whose **Me** keeps
the events you own (`?owner=me`; the API takes `owner=me` or a user id, and
`watched=true` for the events you watch), per-column field-value
and meta-value filters,
saved views, column visibility, bulk actions, and a per-tab aggregate metrics
chart. The review queue can sort **Busiest first**, collapse similar-name
clusters for group selection, and expand the selection from loaded rows to
**Select all N** matching events before a bulk status/owner/review/delete action.
Per-column field and meta filters count as part of "matching" too, so under one
the button reads **Select all matching**. The selection is cleared when you
switch tab, branch or server filter, but not when you only change the sort; a bulk change that reaches rows off screen,
covers more than 50 events or archives asks first, and a finished status, owner
or reviewed change offers **Undo** in its toast when every changed row was
loaded. Undo restores the values the table showed, and leaves any selection you
have made since alone. Drag-to-reorder is off while the list is sorted **Busiest first**,
because the rows are not in catalog order then.
The **Verified** column is hidden by default in the column picker but is forced
visible on the review tab (`/events/review`). Bulk **Mark as verified** sets the
flag; it does not move an event out of the review queue.

An event whose name is blank renders as *(unnamed event)* rather than as nothing
at all, so the row keeps a click target and an accessible name, and the event
you most want to clean up can still be opened. Names with
**empty segments** (`::`, `onboarding:start:`) are a different case: those are
real identities and each empty piece still renders as ∅. The same treatment
follows the name onto the Reconciliation page and the command palette.

A **More** menu on the toolbar holds **Export CSV**. It exports the whole
filtered view rather than the rows scrolled into view so far: the active filters
and sort go to the server, the matching events are paged down from it, and the
file is written with the columns the column picker currently shows. **Signal**,
**Δ · 24h** and **48h** are deliberately left out — those cells come from a
metrics request issued only for the rows on screen, so they do not exist for the
rest of the filtered set, and exporting them blank would read as "no volume"
rather than "not fetched". The menu carried an **Ask AI** entry that was never
built; it has been removed rather than shown as permanently unavailable.

### Event detail & editing

**Where:** click an event row to open its detail, or Events ›
*(event type)* › **New event** / **Edit**.

An event belongs to an event type, so a project with none says so in place of
the picker and links to creating one — on the single-event form and on **Add
many events** alike. On **Add many events** the paste box stays locked until a
type is picked.

The event form exposes: **Event type** (required; cannot be changed after
creation); **Name** (e.g. `checkout:completed`); **Title** — an optional
free-text label (up to 500 characters) shown beside the name in lists, the
branch diff and the event page, and searchable, that never takes part in the
identity; **Description** — with a
**Suggest with AI** action that appears when editing an existing event and AI is
enabled; **Status** — one of `draft`, `in_review`, `ready_for_dev`,
`implemented`, `live`, `deprecated`, `archived` (selecting `deprecated` reveals a
**Sunset date** and, when editing an existing event, **Replaced by**); **Owner** — a project member, or none, the same value the
list's bulk bar sets; with none picked, the hint names the selected event
type's owners, who answer for the event and count toward its health score; **Tags**; **Metric breakdowns** (the selected type's scalar
fields and the columns this project's scans collect — `platform` and any
configured breakdown column — plus any other warehouse column typed in by hand;
JSON fields are excluded); **Field values**
(per the event type's schema — boolean/enum selects, a JSON editor for `json`
fields that validates and saves canonical JSON while preserving complete
`${property}` values, property-aware text inputs; a `number` field takes a
number or a `${property}` token, and Save stays disabled while it holds
anything else); and **Meta fields** values. A tag or breakdown column still
sitting in its input when you leave the box or save is added, as if you had
pressed Enter. The **Sunset date** is entered and shown in your local time and
stored as that instant. Changing the event type on a new event keeps the values
of fields the new type has under the same name, and asks first when some values
have nowhere to go.
Once at least three of the type's events have been sampled and 80% of them
share a naming style (`snake_case`, `Title Case`, `a:b` …), the **Name**
placeholder shows one of those names instead of a generic example. A name typed
in another style gets a note under the input, *Other Screen View events look
like "Home Screen View"*, which never blocks saving: the name has to be
whatever the app sends.
For a series of similar events, **Save and add another** creates the current
event, says what it created, and keeps the entered form values in place for the
next one — change what differs and save again. It will not save the same name
twice in a row: an unchanged name is flagged before anything is sent. On an
event type with no scan naming rule, an existing event of the same name is a
warning rather than a refusal. Creating an event confirms with a toast (with
**Open**, or on a branch **View changes**), and on a branch the form says the
event is added to that branch and reaches main when the branch merges. Back on
the Events list after a create — one event or a pasted batch — the list scrolls
to the new rows and marks each **New** for a few seconds.

To start from an event that already exists, press **Duplicate** on its edit
form (beside **Cancel**). It opens **New event** filled in from that event, on
the same branch: the event type, name, title, description, owner, tags, metric
breakdown columns, every field value (`${property}` tokens exactly as written)
and every meta value. The required presence threshold is copied too, and the
notice under the title says so, because the form has no control for it. Status
starts as *Draft*. The sunset date, the successor, the property list and the
**Discussion** are not copied. Copied field values are authored on the new
event, so scans do not overwrite them. A value that no field on the active plan
can hold (a field the type no longer has, or text a scan stored in a number
field) is left out and listed in the notice. The copy cannot be created under
the source's identity: on a type without a scan naming rule, the copied name
blocks **Create event** until you change it; under a rule, a field the name is
built from has to change. Under a rule, **Name** is read-only, so the copy
opens with the cursor in the first field the name is built from, and the hint
under **Name** links to each of those fields. If you have unsaved edits when you press
**Duplicate**, you are asked once whether to discard them. The address carries
the source as `?from=<event id>`, so a reload or a shared link opens the same
prefill. After **Create event** you return to the page you came from, normally
the source's edit form. **Duplicate** is not offered on an event that is shown
read-only because it lives on another plan. On a branch named after a ticket,
a copied value in the linking meta field is kept as copied, even when it names
another ticket; the branch's key is filled in only when the source had none.

A **viewer** who opens an event's edit address is taken to the event's page
(its monitoring detail), where the spec and the **Discussion** are readable; the
**New event** and **Add many events** addresses take a viewer to the list. A main
event opened while a branch is active (or a branch event opened on main) is
shown read-only, with a **Switch to …** button in place of **Save**.
**Add many events** sets **Owner** and **Tags** once for every row, and for a
type it cannot fill in bulk offers **Add one at a time** and **Edit &lt;type&gt;
fields**.

Below the form, the event's **Properties** card is its property list: each
property's type, **Required** switch, allowed values and presence rate, changed
in place and saved at once. When the saved field values name properties through
`${…}` that the list does not carry, the card lists them under **Used in field
values**, with **Add** for one and **Add all (N)** for every one (optional
unless that block's **Required** checkbox is checked); a token that names no property
is not offered. On the monitoring page the card is read-only and only says how
many properties the field values use. See
[An event's property list](./variables-and-templates.md#an-events-property-list).

Under the form, **Used in code** says where the code sends the event, from the
check runs CI uploads with `tripl check --upload`: for each repository and
check directory, the files and lines (`src/cart.ts:12`) its latest
default-branch run found the event at, with that run's ref, commit, age and a
link to its pipeline. A call the check flagged carries its verdict
(**Warning**, **Error**, **Name not read**). A directory whose run found no
call of the event says so, and a project no default-branch run was ever
uploaded to says that, with a link to
[how to upload](../integrate/tripl-check.md#send-results-to-tripl). With a link
template set in [Settings › Project › **Check runs**](#check-runs) each place is a link to the
file in the repository; without one it is plain text. On a branch the block
shows the event on main, which is what a check run resolves its calls to.

The **app version column** is deliberately absent from the breakdown picker, and
adding it by hand is refused: app versions are already collected as their own
version series, so listing the column as a breakdown would collect the same
value twice. A column stored back when the picker still offered it is left
alone — it stays in the list so you can remove it, and collection skips it
either way.

#### Going live on its own {#going-live}

The last lifecycle step is not a click. The first scan that sees an event with
volume moves it from `ready_for_dev` or `implemented` to `live`; a `draft` or
`in_review` event stays where it is, so stray traffic never promotes an event
nobody has signed off on. Three things happen with that step:

- **`first_seen_at` is recorded, once.** The event carries the moment a scan
  first observed it with volume. It is set on the first sighting and never moved
  afterwards, whatever the event's status does later. Events that already had
  volume when the field was introduced were backfilled from their earliest
  bucket with a non-zero count; an event that has never had volume reads `null`.
- **Required fields must be filled.** An event is promoted only when every field
  its event type marks **required** has a non-empty value on the event. An event
  with a required field left blank keeps its status even while traffic arrives —
  the data proves the event is sent, not that its spec is complete. Fill the
  field and the next scan that sees volume promotes it. This is a change in
  behavior: earlier releases promoted on volume alone, so an event that used to
  go live with a blank required field now waits until the field is filled.
- **The step is written down.** The event's history gets a `status` row, and the
  project's activity rail an entry, both attributed to **tripl (scan)** rather
  than to a person. The attribution comes from the change being recorded as made
  by a scan, not from it lacking a user. When the event is covered by an
  [implementation ticket](#implementation-tracker), tripl comments on that
  ticket — *Seen in production data at &lt;time&gt;; marked live.* — in Jira or
  Linear, whichever tracker opened it. The comment is best-effort: a tracker that
  refuses it never holds back the status change.

**An automatic transition is a data fact, not a plan edit.** It applies to
`main` only, and it bypasses the branch rules — merge policy, required
approvals, event-type owner gates — that govern a person's edit, because what it
records is that the data arrived, and no review can make that untrue. A branch
copy of an event is never promoted by a scan.

#### Retiring an event

Setting the status to `deprecated` reveals two fields that together answer what a
reader of a retired event needs to know: **Sunset date** — when it stops being
supported — and **Replaced by** — what to send instead. The replacement is picked
from a searchable list of the project's other events; the search runs on the
server, so any event in the catalog is reachable by typing part of its name, and
the picker prints how many matches it is not showing rather than quietly
truncating. An event cannot replace itself.

**Replaced by is documentation and nothing else.** No scan matches through it, no
collection follows it, and no coverage or metric counts the successor's traffic
towards the retired event. It exists so the catalog answers the question a
sunset date raises and does not answer. The daily
[sunset watch](#sunset-watch) and the [adoption figures](#successor-adoption)
read the successor's own volume to report on the migration; they never add it
to the retired event's numbers.

It is offered only when editing an existing event — a brand-new event has no
predecessor to name — and it is cleared, along with the sunset date, if the event
later leaves `deprecated`: a successor left on a live event would document a
retirement that was called off. The change is recorded in the event's own history
like any other tracked field.

On a **plan branch** the pointer is branch-local, like every other id in a
branch copy. Opening a branch copies the successor relationship onto the
branch's own events, so a branch's retired event points at the branch's copy of
its replacement, never back at `main`. Merging translates it the other way, onto
`main`'s rows, by event type and name — so naming a successor *and* creating it
on the same branch works, and `main` ends up pointing at its own copy. If the
branch's successor cannot be placed on `main` (it was deleted, or the branch
change was rejected), the pointer is cleared rather than left dangling. Deleting
the successor never deletes its predecessor; it only clears the pointer.

#### Sunset watch {#sunset-watch}

A sunset date and a successor are promises about the data, and tripl checks them
once a day. The check produces **lifecycle findings** of two kinds:

- **`sunset_overdue`** — a `deprecated` event whose sunset date has passed is
  still receiving volume: it had events in the last 24 hours. The finding
  carries that 24-hour count (`volume_24h`).
- **`successor_silent`** — the event named as **Replaced by** on a deprecated
  event received no volume in the last 7 days: the retirement points at a
  replacement that is not being sent. The finding carries the successor's
  7-day count (`successor_volume_7d`), which is `0` while the finding is open.

A finding is one row per event and kind. The daily check updates the row it
already has rather than adding another — `first_seen_at` is when the condition
was first found, `last_seen_at` the latest check that still found it — and
closes it with `resolved_at` once the condition clears: the old event goes
quiet, the successor starts receiving traffic, or the event stops being
deprecated. Only open findings — `resolved_at` empty — are warnings.

Open findings are shown where they matter:

- the **event page** lists them (the event payload's `lifecycle_findings`);
- the **Events catalog** marks the row with a lifecycle chip
  (`lifecycle_warning` on the list item) so an overdue retirement is visible
  without opening each event. The chip sits on the **deprecated** event for both
  kinds — a `successor_silent` finding is about the retirement, so it flags the
  retired event and names the quiet successor, rather than flagging the
  successor;
- `GET /api/v1/projects/{slug}/lifecycle-findings` lists them for the project;
- in-app lifecycle notifications report newly opened or reopened findings;
- the weekly plan digest counts open `sunset_overdue` findings;
- a rule with **Lifecycle** switched on alerts on them — see
  [Lifecycle alerts](./alerting.md#lifecycle).

#### Successor adoption {#successor-adoption}

The page of a deprecated event that names a replacement shows how far the
migration has come, as the average daily volume of each over the last 7 days:

```
Old 1,240/day → New 3,800/day
```

Each average is the event's collected volume over the last 7 days, per day;
a collected bucket that straddles either edge of the window counts only for the
part of it inside the window. The same numbers, and the ratio of new to old —
how many times the old event's volume the successor now receives, `3.06` in the
example above — are at
`GET /api/v1/projects/{slug}/events/{event_id}/migration`. The ratio is `null`
when the old event's average is `0`: once the old event is silent there is
nothing to divide by. It answers only for a
deprecated event that has a successor. The figures are read from collected
event metrics, so they cover what the project's scans collect, and they measure
traffic, not users: a successor that also fires in places the old event never
did can overtake it before every sender has moved.

#### Names a scan writes for you

When a scan names the events of this type — its **Event name format**, e.g.
`{category}:{action}:{label}` — the form fills **Name** in from that template as
you type the field values, and the box becomes read-only. This is not a
convenience: the formatted name is also the event's *scan identity*, the key
collection matches on, so an event authored under a different name would never
merge with the traffic it describes. The rows the name is built from are marked
**names the event** and are required, and the form lists any that are still
empty. A placeholder that reads into a JSON field value, such as
`{payload.is_premium}`, is rendered the way a scan renders it: `true`, `false`
and `null`, and nested objects as JSON.

The rule follows the type onto a plan branch. A branch carries its own copy of
every event type while the scan names the `main` copy, so a branch copy
is resolved to its `main` counterpart by name and governed by the same format —
the form and **Add many events…** behave on a branch exactly as they do on
`main`. Every event type response (`GET /event-types`,
`GET /event-types/{id}`) carries the resolved rule as `event_name_format`,
`null` when no scan names the type.

An identity belongs to one event. If another event already answers to the name
being composed, the form links to it and refuses to create a second — a second
event with the same identity would receive no volume, no last-seen time and no
observed values, because collection only ever updates one of them. The API
refuses it too, with `409` naming the event that holds the identity, whether the
request comes from the app, the CLI, the MCP server or
`POST /projects/{slug}/events/bulk` (which applies the same naming rule per
item, rejects a batch whose own items collide, and prefixes its message with
`Event N of M: `). The rule is also a unique key in the database — one event per
scan identity per event type, on each branch — so two creates racing for one
identity end the same way: the loser gets that `409`, never a second event. A
scan that loses the same race adopts the event that won and carries on.

Renaming an event afterwards is safe and deliberately does *not* move the
identity — collection keeps matching the event it already knew. Once the two
differ, the event's **Details** card shows the **Scan identity** row, and
`source_name` carries it in every event response. The human-readable label
belongs in **Title**, which is free to change and never touches the identity.
The same card tells **Created** — when the event was authored — apart from
**First seen**, the first metric bucket that counted it (`first_seen_at` in the
single-event response). An event planned before it shipped shows a dash there
until a collection sees it; a branch copy reads it through its `main` twin.

#### Adding many at once

**More › Add many events…** takes a whole run of events from a pasted block.
Opened from a type's tab, the page starts on that type. What the block carries
follows from the event type. Where a scan names its
events, each line carries the columns the name is built from — separated by a
tab or a comma, or the whole line where the format needs only one column, so a
path with commas in it survives. Where no rule governs the type, each line is
one event name.

Below the box, every line is listed with the event it would create and whether
it can be: `will be created`, `missing <column>`, `repeated above`, or `already
in the catalog`. Only the first kind is sent. Each name is looked up in the
catalog once the paste settles; until every lookup has answered, lines read
`checking…` and **Create** waits. A name whose lookup failed, or matched more
existing events than one lookup reads, or lies past the first 100 names, reads
`will be created, not checked`, and the list says how many there are — the
server refuses a taken identity regardless, so an unchecked line costs a
rejected submit rather than a duplicate.

A type with a required field that the name is not built from takes that field
as an extra column, after the identity columns and before the title: on a type
named by `screen_name` with a required `platform`, a line reads
`checkout_screen<TAB>ios<TAB>Checkout screen`, and the hint under the box gives
the column order. A single identity column — a free name, or a format with one
column — is split on a TAB only, so a name with commas in it stays whole; past
one identity column a comma separates too. An enum value outside the field's
options is caught on its line, e.g. `platform must be one of web, ios`.

Only a type with a required JSON field, or one whose name format reads a value
*inside* a JSON field, cannot be filled this way, and it says so instead. Add
those events one at a time.

The pasted lines are also checked for near-duplicates and naming style in one
request, the same check the single form runs (see
[Duplicate and naming hints](#duplicate-and-naming-hints)). A line that looks
like an existing event carries the warning; its status is unchanged, and it is
still sent.

Behind it is `POST /projects/{slug}/events/bulk`, which applies the naming rule
per item exactly as the single create does. It is one transaction: if any item
is refused — a missing required field, a taken identity, or two items claiming
one identity — nothing is created, and the message names the item by its
position in the batch.

#### Duplicate and naming hints {#duplicate-and-naming-hints}

While you type a new event's name or field values, the form checks them against
the catalog after a short pause. When an existing event scores at or above the
duplicate threshold (0.88), a warning reads
*Looks like **paywall_view** (94%) — Open · Mark as replacement*, followed by
the match's reasons (for example `similar name`, `same event type`,
`1 shared field value`). Up to three matches are listed, those of the same
event type first. **Mark as replacement** makes the save also deprecate that
event, with the new one as its successor; the save bar says so
(*Creating this event also deprecates …*), and **Undo** clears it. Hints about
the project's naming convention appear under the name, followed by
*Suggested: …* and a **Use suggested name** button; there are none for an event
type whose name a scan rule builds. Nothing here blocks **Save**. How the score
and the convention are computed, without any language model, is described in
[Duplicates & naming](./duplicates-and-naming.md). Behind it is
`POST /projects/{slug}/events/duplicate-check`.

Setting an event to `archived` takes it out of circulation on both sides:
`GET /projects/{slug}/events` leaves it out unless the request asks for that
status explicitly (`?status=archived`), so the CLI, the MCP `list_events` tool and any direct API
call agree with the app rather than each hiding it their own way; and metrics
collection skips it, so no new volume is recorded and its `last_seen_at` stops
moving. Archiving is reversible — set another status and collection resumes.

When a scan targeting the selected event type defines an **Event name format**,
new manual events use that same template. The form renders a live name preview
from field values, locks the name input, and blocks save until every referenced
scalar or JSON-path field is present. The backend treats the generated name as the identity and
returns advisory `warnings` if a client supplied a different name. Values saved
manually are marked as authored, so later scans add missing values but do not
overwrite the authored ones. Re-saving an event whose values did not change
keeps each value's authored flag as it was, and the branch diff does not report
a flag-only flip as a change.

### Event field, meta values & tags

Fields are defined on an event type (display name, name, type, required, enum
options, order); each event carries a value per field. Meta fields are
project-wide; each event carries a meta value per meta field. Tags are free-form
labels (lower-cased, trimmed, de-duplicated, and at most 100 characters each).
That normalization happens on every door now — the form, the API, MCP and the
bulk paste — where once it happened only in the web form, so a tag written as
`Checkout` through an API client used to sit beside `checkout` as a second
label. Tags already stored keep the spelling they were given; nothing rewrites
them. The tag filter and the tag list case-fold, so `Checkout` answers to
`checkout` and the two show as one entry whichever way they were written.
Field and meta values accept property
references (`${property}`), and `url`/`date`/`json` field types render
type-appropriate inputs. A **meta** value is capped at 2,000 bytes once stored —
for a field with a link template, that is only the part the template wraps, not
the whole address you paste. The value itself is part of the uniqueness key that
stops one event carrying the same meta value twice, and a database index entry
has a size limit. A field value has no such key and is capped far higher, at
100,000 characters.

**Who owns a field value.** A scan fills field values in from what it observes
and keeps them up to date. The moment you type over one, it is yours: scans stop
touching that field, permanently, and the form says so under the box. To hand it
back, use **Hand back to scans** — that empties the box, and the next scan fills
it in again from live data. Clearing a field and correcting it therefore do
opposite things, which is worth knowing when a value looks wrong: correcting it
freezes your answer, clearing it asks for a fresh one.

**Seeing what else a field holds.** An event carries one value per field, so a
scanned value is one out of however many the event actually fires with. Under
each field, **Split volume by this field** jumps to that column's toggle in the
**Metric breakdowns** row and focuses it, so the column is switched on where the
event's breakdowns are chosen. Once the column is on, the line reads **Split by
this field** with a check and points back to that toggle; once collection has
data for it, **See every value this field takes** opens the event's
**Breakdowns** tab on that column, with a series and a count per value.

**Seen with N values.** When the scan rows behind one event disagree on a field
— one structured event fired on several screens — the field keeps the busiest
row's value, and a line under the box (just above **Split volume by this field**)
names what else the scan saw: *Seen with 2 values in the scan of Oct 5, 2026:
map/main (62%, stored), spot/main (38%)*. The first three are listed, **+N more**
opens the rest of the 20 kept (N counts only those; past the cap the line adds
*and 5 more not kept*), rows with the column empty are listed as *(empty)*, and
*stored* marks the value the scan chose (a value you typed is not marked). The
event page's **Fields** table shows the
same line, shorter, under the value. It is one scan's snapshot, dated — for
counts over time, use the Breakdowns tab. See
[the other store](variables-and-templates.md#the-other-store-an-events-own-field-value)
for when the line is written, replaced and removed.

**Warehouse SQL.** Under the fields, the event page's **Warehouse SQL** block
(collapsed until opened) gives a query that selects this event's rows from the
warehouse, with **Copy SQL**. It is built on every open from the scan that
reads the event's type, so it is never stored and follows any change to the
scan or to the event: the scan's own source query, wrapped, then filtered to
the event's identity, then to the last day, 100 rows. Nothing runs; it is for
pasting into your warehouse's console.

The identity filters follow the scan's naming: with an event name format, only
the columns the format uses (so `{category}:{action}` filters on those two and
not on `label`); without one, every field. The event name column is filtered
when the scan groups types by it. A value that is a single `${property}` is
left out, because the event takes every value of that column. What cannot be
written as an exact filter is left out and named above the query, with a note
that it may return rows of other events too, never fewer than the event's:
a value mixing text and a `${property}`, a JSON column or path, and an event
made by a scan group rule, whose regular-expression conditions are listed
instead. With no scan reading the event type, the block says so. On BigQuery
the time window assumes a `TIMESTAMP` column. A scan's **Parse as JSON**
columns are left as the strings the warehouse stores.

### Event discussion

**Where:** under the form on an event's edit page (Events → open an
event → **Edit**), and on the **New event** form as a single box above the
**Create event** button. A comment
needs an event to hang on, so the thread itself starts once the event exists —
but the question does not wait for it. A note written while authoring is posted
as the first comment the moment **Create event** succeeds. If that post fails
the event is still created and you land on it with your words in its composer
and the reason on screen, rather than losing them.

A threaded **Discussion** (top-level comments plus replies) for the questions
an event raises: "should this fire on cancel too?", "waiting on design". It is
deliberately **not** part of the plan. Title and Description describe the event
and travel with it — into search, the catalog, the branch diff, the approval
hash, and the Markdown spec pasted into the implementation ticket — so a
question written there arrives as if it were part of the specification. Nothing
written in the discussion goes to any of those places.

Every comment shows who wrote it and when, and replies nest under the comment
they answer. Only the comment's author or an owner can delete a comment on an event
or an attachment; the server refuses anyone else with a 403, and the **Delete**
button is shown only to them. It asks for a
confirmation that says how many replies go with it. The same thread powers the notes on an individual attachment and
the review comments on a branch, so all three read and behave alike.

An event has **one** discussion. Open the event on a branch and you see and add
to the same thread as on main, so a question raised while drafting a change is
answerable by whoever is reading the live plan, and merging the branch neither
duplicates nor loses it.

An event created on a branch has no row on main yet, so its discussion,
including the note typed when it was created, starts on the branch copy. If
main gets that event before the merge (a scan finds it, or someone adds it on
main, under the same event type and scan identity), the branch copy shows its
own thread beside main's and starts new ones on main's. The merge moves the
branch copy's thread to main: onto that same main event when main still has it,
so the discussion is not split between two main events when main holds the
event under a different display name. Otherwise it goes to the event the merge
creates or matches by type and name, but only when exactly one event has that
type and name on main after the merge and exactly one on the branch. In every
other case the thread stays with the branch: main has deleted the event, or its
event type, since the branch was cut, or several events share the type and
name, so the merge cannot tell which of them the thread is about.

#### Closing a question

Each top-level comment carries a resolution state, so a thread can end:
**resolve** it when it is answered, **snooze** it for a week when the answer is
not due yet, or **reopen** one that was closed too early. A snooze that has
lapsed counts as open again — the state is worked out when the thread is read,
not written back by a background job, so it is never briefly wrong. The date you
snooze *to* has to be in the future; one that has already passed is refused
rather than stored.

Resolution belongs to the **thread**, not to individual replies: a three-reply
conversation is one question, and only the top-level comment carries the
control. Reopening clears the resolution note along with the state, because a
reopened question has no resolution any more.

The events list can then be filtered by **Questions** — *Open questions* or
*Nothing open* — beside the Status, Silent and Reviewed filters. It is a
server-side filter over the whole catalog, not a narrowing of the loaded page,
and it is branch-aware: because an event has one discussion living on its main
row, a branch listing answers about the same threads main does. On a branch,
*Open questions* matches the events whose own thread or main twin has an
unanswered question; another branch's question on a same-named event does not
count. A row with an unanswered thread carries a small `?n` marker beside its
name, counted over the same threads, so the list can say why it matched. The
exception is several events on main sharing one type and scan identity (two
hand-written `purchase` events under `track`, which nothing forbids): a branch
copy of either matches through a question on any of them, while its marker and
its discussion come from only one of them, so it can match with no marker and
open on a thread that does not hold the question.

The **photo** threads and the **branch review** threads have no resolution
state; only the event discussion does.

#### Mentions and muting

Typing `@` in a comment box opens a list of the project's members; picking one
inserts a mention, stored in the comment as `@[Name](user_id)` and shown as a
name chip. The mentioned member is notified even when they do not watch the
event. Plain `@name` text is not a mention and notifies nobody.

Your first comment on an event subscribes you to it. The thread's **Mute**
toggle keeps that subscription but stops it notifying you; the thread stays
visible, and @mentions still reach you. See
[Notifications & watching](./notifications.md).

### Watch buttons {#watch}

**Where:** a button in the event page's header, and a Watch button on the
event type, metric and plan branch pages.

**Watch** subscribes you to that entity by hand; **Unwatch** removes your
subscription. When you have muted an event's thread, its header button reads
**Muted** and offers **Unmute** and **Unwatch**. Watching an event type brings
the signals, lifecycle findings and open questions on its events, not their
ordinary comments; watch the event itself for those. You are also subscribed
automatically as an event's author, an event type's owner, a commenter on an
event, and a branch's author or reviewer. The rules for what then notifies you
are in [Notifications & watching](./notifications.md).

### Event photos & specs

**Where:** the **Photos & specs** panel on an event's **monitoring detail** page
(Events → open an event, or click an event's signal on More › Quality ›
Anomalies). It is shown for the `event` scope only.

You can upload images (JPEG, PNG, GIF, or WebP by default, up to 10 MB each by default.
Both are instance settings, and the upload area shows the size limit your instance uses) by
drag-and-drop or the **Upload image** button (stored on the configured backend —
local disk or GCS). Several files upload side by side, each with its own
progress; a file that fails is named with the reason while the others still
land, and a file that is not an image is listed as not uploaded rather than dropped
silently. So is a file larger than the instance's size limit, which the page reads
from the server (`GET /api/v1/settings/photo-limits`, open to every signed-in user).
If the limit cannot be read, the file uploads and the server decides. An image type the
instance does not allow comes back as a failed upload with the server's reason. The drop zone
outlines only while a file is dragged over it, and an empty panel is a single line. You can also attach a
**Figma spec** from the **Attach Figma link** button, by URL with an optional title (rendered as an embedded frame with
an "Open in Figma" link), delete a photo or detach a spec, and hold a **threaded
comment** discussion (top-level comments plus one level of replies) per
attachment. On an event of a merged branch, or of a closed one until it is
reopened, the attachments are read-only like the rest of that branch's plan:
uploading, attaching, reordering or deleting one answers `409`. Their comment
threads stay open. A [public demo](../run/public-demo.md#storage) stores no
uploaded image: the panel offers only **Attach Figma link**, and an upload
through the API answers `403`.

Uploads are checked against the file's leading bytes (JPEG, PNG, GIF, WebP): a
WebP saved as `.jpg` is stored and served under its real type when the
organization allows it, and a file whose bytes are no known image gets `415`.
Only raster image types can be allowed; SVG and other non-image types are
refused. Each organization may hold at most `PHOTO_ORG_QUOTA_MB` (5 GB by default)
of attachments, and a user may upload 300 a hour (`RATE_LIMIT_PHOTO_UPLOAD_PER_HOUR`);
over either, the upload answers `413` or `429`. A Figma link must be an `https`
link on `figma.com` to a file, prototype, design or board; a link with spaces or
unencoded punctuation answers `422`. See
[Event attachments](../run/security.md#event-attachments-uploads-and-storage).

### Event types

**Where:** More › Plan › Event types, then open a type.

The list shows each type's key under its display name and, when a scan names
the type's events, that naming rule (*named by* `pv:{variant}`).

A type's page has three tabs — **Summary**, **Events** and **Settings** — and no
separate Settings button in its header. A new type opens on its **Settings**
tab, and its display name defaults to the title-cased name (`page_view` →
*Page View*). The Settings tab stacks: **General** (name, display name, color),
a **Fields** editor (add/edit/reorder/delete fields — type, required flag, enum
options, validation, and a level in the **Sensitivity** column), a **Sensitive
fields** summary, and **Owners** (shown only on the `main` branch — owners are a
fact about `main`'s type, so in branch context neither the list's **Merge
approval** column nor the detail's merge chip is shown, and nothing is asked
for). The list column reads **Owner approval** for a gated type and **Open**
for one without owners; the detail chip reads **Owner approval** or **Open to
merge**.

**Import CSV** in the list's header imports a tracking plan from a CSV file or
a spreadsheet saved as CSV: a preview lists what would be created, updated or
skipped and every row error with its line, and the import is all or nothing.
Editors and above only. See [Importing a tracking plan from CSV](./import-plan-csv.md).

Validation offers what the field's type can use: **Regex** only for `string`
and `url` fields, **Min** / **Max** only for `number`. An `enum` field lists its
options and notes that values outside them are invalid. The share of invalid
values a field tolerates before it counts as drifting is **Max invalid share**. Owners gate
branch merges: a type **with** owners is "gated" (the branch needs a fresh approval from
one of those owners before an authorized editor can merge a branch that adds,
removes, or edits the type itself — its display name, description, color, or
order; a branch that changes only the type's fields or events does not ask for
one); a type with no owners has no owner-approval gate. Owners who cannot edit
the project (viewers) do not count, as approving takes editor access: a type
whose owners are all viewers is not gated, and they get no reviewer seat.
The gate is a review convention for the branch workflow, not an access control:
any editor can add or remove a type's owners, and an editor can still change the
type directly on `main`, which asks for no approval (see
[Security](../run/security.md#roles-and-access-control-rbac) on shared-project editing).

**Deleting an event type is refused with a `409 Conflict` while a scan is bound
to it.** The binding is what tells the scan where to put the events it collects,
and the database clears it on delete rather than refusing — so without the
guard the scan kept running, kept listing, and quietly collected nothing. The
message names every scan involved. Point the scan at another event type, give
it an **Event name column** so it discovers its types from the data, or delete
the scan; then delete the type. A branch's copy of a type is bound by nothing
and deletes as before. Merging a branch that removed the type is refused the
same way, for the same reason.

### Schema drift

Drift is detected when incoming data diverges from an event type's declared
schema and is surfaced as the **schema-drift badge** beside the heading of the
catalog. Drift kinds are `new_field`, `missing_field`, `type_changed`,
`enum_violation`, `required_null_violation`, `regex_violation`, and
`range_violation`. The four contract kinds also come from typed properties: a
drift whose field is a dotted JSON path (`props.plan`) is a property contract,
labelled **property** in the badge (see
[Properties as breakdowns, drift fields and contracts](variables-and-templates.md#properties-as-breakdowns-drift-fields-and-contracts)). Per drift you can **accept**, **snooze** (defaults to 7 days,
and the date you pick has to be in the future), mark **false positive**, or
**reopen**. Only a snooze takes a `snoozed_until`; sending one with any other
action is refused with `422` rather than silently ignored. A resolution note is
optional on every one of them, and an action
that carries no note **leaves the stored note alone**
— re-snoozing a drift does not erase the reason somebody recorded last week.
**Reopen** is the exception and clears the note: a reopened drift has no
resolution to annotate.

Accepting a `new_field` or `type_changed` drift uses the same complex-type
classification as detection: BigQuery `RECORD`/`STRUCT` becomes a JSON field,
while scalar types remain scalar. A snoozed drift becomes active again once its
deadline passes. **Reset drifts** also removes schema-drift rows left behind by
a deleted scan, including rows whose scan reference was set to null.

Accepting a `missing_field` drift **deletes the declared field** from the event
type. tripl refuses that with a `409 Conflict` when a scan on that event
type builds its event names from the column — the plan cannot name its events
without it, and deleting the field would fail every subsequent collection with
*"the event name format references unknown keys"*. The message names the
column, the scan and its format. Fix it by editing the scan's
[**Event name format**](#event-detail--editing) so it no longer references the column, then
accept the drift. A **grouped** scan counts too — one with no bound event type
*and* an **Event name column**, which discovers its event types from the data
and so can produce events for any event type in the project. A scan with
neither does not: it discovers nothing and names nothing, so its format governs
no event type at all.

A placeholder is matched on its **base column**. A format of `{event.category}`
reads the `category` key out of the JSON `event` column, and that lookup only
happens for columns the event type still declares — so the format depends on the
field definition for `event`, and a `missing_field` drift on `event` is refused
exactly as one on `action` is.

A row that simply does not carry the JSON key is a different matter, and is not
a failure. `GROUP BY ALL` over the JSON paths gives a row that omits the key a
group of its own, which is ordinary warehouse shape rather than drift, so the
key contributes an **empty segment** exactly as a NULL regular column does. The
failure is reserved for a missing **base column** — one the query or the event
type no longer supplies — which is what the 409 above protects.

**Why the refusal exists.** A `missing_field` drift for the column `action` was
accepted in good faith on production, on an event type whose scan named
its events `{action}`. The field went away, every collection after it failed
behind the generic *"Scan failed due to an internal error"*, and that scan
collected nothing for four days before anyone connected the two. The 409 is a
redirect rather than a wall: if the column really has vanished upstream, the scan
is already failing whether or not the field definition exists, because the query
cannot supply a value the format needs. Editing the event name format is the one
repair that works in both worlds, which is why it is the only one offered.

:::warning `force` exists, has no button, and is not a convenience
The drift action route
(`POST /api/v1/projects/{slug}/event-types/drifts/{drift_id}/actions`) accepts
`"force": true`, which skips the check and deletes the field. It exists for one
honest case: a **project-wide** scan names the column in its format but
never actually produces events for this event type, so the guard fires on a scan
that was never going to break. It is **API-only by design** — no button in the
app, no flag in the [CLI](../run/cli.md#tripl-drifts). A warning next to an
Accept button is a thing operators click past, and clicking past it in good faith
is precisely how the four-day outage happened; typing `force` into a request body
is not something anyone does by accident.

A `force` request **must** carry a `note` (a blank one is a `422`), and that note
is stored on the drift as its resolution note, so the record of who overrode the
guard and why survives in the audit trail. If you are not sure the scan is
harmless, fix the event name format instead — that costs one edit, and being
wrong here costs a silent collection outage.
:::

### Meta fields

**Where:** More › Plan › Meta fields.
Project-scoped attributes every event carries whatever its type — owner team,
Jira ticket, review date (name, type, enum options, optional link template).
Per-type fields live on each event type. Create, edit, delete.

A link template must contain `${value}` where the key goes (`{value}` is
accepted and saved as `${value}`); the create and edit dialogs show a live
preview of the resulting link and keep **Save** disabled until the template is
valid.

A meta field with a **link template** (`https://tracker.example.com/browse/${value}`)
stores the bare key. Paste a full link that matches the template and the form
strips the template's fixed text before saving — the server does the same to
whatever a client sends — so `https://tracker.example.com/browse/TRK-42` is
stored as `TRK-42` and rendered back as the link. The field's caption shows an
example of what to paste.

**Several values on one event.** Tick **Multiple values** on a `string`, `url`,
or `enum` meta field and the event form gives it a chip input instead of a
single box — one event picked up in two tickets holds both keys, and each is a
link of its own. `boolean` and `date` fields are not offered the option: a
second value there is a contradiction, not a list. Repeats of the same value
are dropped.

Turning the option back off leaves values already stored on their events; the
form then shows the first one, and the next save of that event keeps only it.

### Properties

**Where:** More › Plan › Properties. Typed, reusable `${name}` placeholders referenced
from event field and meta values. Each property separates **documented values**
from scan-observed contexts, and can bind to one or more warehouse columns or
dotted JSON paths. A per-event override replaces the global documented list for
that event. A scan turns a nested JSON object into one `json` property whose
schema describes the object's keys, not one property per nested key — see
[Nested objects](./variables-and-templates.md#nested-objects).

The table shows documented/observed samples, binding paths, the events a
property was **Observed in**, and open value drift; type chips, in the list and on the property's page, show the
schema key (`string`, `number_array`). Below tablet width the **Observed in**,
**Description** and values columns fold into the property's cell: its
description, then how many events scans saw it in and its first observed
values. Observed samples accumulate across runs — re-sampling merges
new values into the stored list, under a cap, instead of replacing it — so the
observed column is a history of what has been seen, not a mirror of the latest
scan window. It also distinguishes two silences: it reads **No
values stored** when the property has contexts but none of them holds a value,
and shows a dash only when no context exists at all. Drift can be accepted
globally or for one event, snoozed, marked false-positive, or reopened; rows
that are not asking for attention sit in both panels behind a toggle named for
what it holds — **Show N resolved**, **Show N snoozed**, or **Show N snoozed or
resolved** — and a scan reopens an accepted row on its own once it observes a
value outside the accepted set. An action without a resolution note preserves
the existing note; send an explicit null to clear it, or reopen the drift.
The event detail repeats the
affected event's review panel.

Each property has its own page, `/p/:slug/variables/:id`, opened from
the `${name}` link in its row. Its tabs are **Definition** (name, type,
description, documented values and bindings), **Drift**, **Overrides** (the
per-event lists) and **Observed** (the scan-observed contexts, with **Clear
observed values**), each addressable with `?tab=` (`drift`, `overrides`,
`observed`; Definition is the default). The row's quick-edit dialog still holds
the same sections for a small change.

Selection enables a bulk bar with **Set type…**, **Set description…** and **Add
values…** — each a popover holding its own field and its own apply button — and
delete. A bulk type change is chosen first and applied with **Set type**, after a
confirm that names how many selected properties have documented values the new
type would reject. Values are checked against the property's type wherever they
are entered — documented values, per-event overrides and bulk-added values: a
Number takes numbers, a Boolean `true` or `false`, a Date `YYYY-MM-DD`, a Datetime
an ISO date-time and JSON valid JSON (array types check each value as one
element). Changing a property's type in its editor lists the documented values
the new type would reject, and holds Save until they are removed. **Exclude from scans** keeps a restorable tombstone so a deliberately
removed scan-owned property is not recreated. Search matches a property's
display name and description **and** its scan source path and bindings, so a
property whose display name was shortened from a dotted path is still findable
by the data path it binds to.

A catalog run can end by **retiring the scan-created properties nothing refers
to any more** — no `${token}` in any stored event field or meta value, no
observed context, no value drift, no per-event override — so a catalog stops
accumulating rows minted from a JSON column keyed by free text. A scan you start
by hand runs this sweep, but scalar-derived properties are deferred if any scan
config in the project lacks a declared lookback. A **scheduled monitoring
collection** does it on every run for a property minted from a path inside a
JSON column — a key that stopped arriving is exactly what the pass is for, and
the key's return mints the property again under a new id — but judges a property
minted from a scalar column only when **every** scan in the project sets
**Limits → Lookback (hours)**: with the field blank a scheduled run reads the slice it is collecting, often
a single hour, and a scalar column that looks enumerable for one quiet hour is
rewritten as literals in every event at once, which is not evidence that its
property is dead. A **metrics replay** never does it: it syncs no catalog, so it
has no current view of which paths your rows carry at all. See [Properties &
templates](./variables-and-templates.md#unreferenced-scan-created-properties-are-retired-automatically)
for what a too-narrow view actually costs.

The pass is deliberately narrow: a typed display name, an edited description, a
hand-added binding, documented values, an override, drift triage, or an
**Exclude from scans** tombstone each keep the row, and a property the run has just created is always
still referenced by that run's own event values. When a run retires anything it
says so in its [details list](#scan-runs).

An **All / In use / Unused** control filters the table by that same rule.
**Unused** is answered by the server with the retirement predicate itself rather
than by an "observed in no events" shortcut, so the count sitting under the
select-all checkbox is exactly the set a run would take — never a superset that
quietly includes rows a live event value still names. API clients pass
`usage=all|used|unused` on `GET /api/v1/projects/{slug}/properties`; the default
is `all` and an unrecognized value is a `422`. See
[Properties & templates](./variables-and-templates.md).

### Event-type relations

**Where:** More › Plan › Relations. Declare connections between event types; create and
delete. Relations are resolved per the active branch. The create dialog groups
the two ends as **From** and **To** and previews the join it describes; the
table shows that join in one cell, with the relation type in words (*belongs
to*). Until some event type has at least one field there is nothing to join:
**New relation** is off, with the reason under it, and the empty page links to
**Event types**.

All four ids a relation names — two event types and two fields — must exist on
the branch it is created in, and a request naming one that does not is refused.
A relation that points outside its own branch is not a relation anybody can
read: the diff, the merge and a branch copy all identify a relation by the names
behind those ids, so one that cannot be resolved took down whichever of them
reached it first. If a project stored such a row before the refusal existed,
creating a branch reports it by id and asks you to delete it.

### Tracking-plan branches & merges

**Where:** the branch switcher (top of the project sidebar) and Plan › Plan
branches. `main` is the live plan; feature branches let you stage changes before
merging. Working surfaces are scoped to the active branch via a `?branch=`
context. Switching branch writes `?branch=` into the address (or removes it for
`main`), so a reload and a copied link keep the branch you picked. Going Back
into an earlier page that named a different branch switches to that branch; if
the page you are on has unsaved changes, you are asked first. When the branch
you are working in is merged, closed or deleted, the app switches back to `main`
and says so. A link that opens a merged or closed branch on purpose (a merged
branch's diff, **Switch to** on an event from that branch) shows it read-only
instead. Merging an owned event type re-checks ownership (see
[Event types](#event-types)). A branch can also declare the app version it ships
in (see [Release scorecard](#release-scorecard)); that one field stays editable
after the merge, and each change is written to the audit log.

The list is split into **Open** and **Closed** tabs, each showing its count, so
landed work stops burying branches still in flight. `main` is listed on Open but
not counted — it is the base you work from, notwithstanding that it is stored as
a merged branch. **Closed** holds both merged and closed branches, each row
chipped with which. Opening a link to a merged branch selects the Closed tab for
you. The branch the rest of the app is showing (the one picked in the sidebar's
branch switcher) is marked **Current** in the list, whichever branch is open
beside it. **New branch** checks the name as you type, can switch you onto the branch
as soon as it is created (on by default), and also opens from the branch
switcher's **New branch from main**. A branch name must start with a letter or
digit, use only letters, digits and `-` `_` `/` `.`, and be at most 64
characters; the API refuses any other name with a `422`.

A **Waiting on you** option joins **Open** and **Closed** when you were asked to review an open branch of this project; it filters the list to those branches. It disappears once nothing waits on you.

A branch's detail shows its name as the page heading (the breadcrumb reads
**More › Plan › Plan branches › &lt;name&gt;**), a **Draft · In review · Approved ·
Merged** progress line with a sentence naming the next step, and **Work on this
branch**, which switches you onto it. **Merge** sits in the action row with the
other transitions; on an approved branch the reopen action reads **Move back to
draft**, and on a closed branch **Reopen branch**; **Close branch** asks before
it closes a branch without merging, and **Submit for review** is disabled while the branch has no changes.
On a branch with no reviewer, **Submit for review** first asks **Who should
review this?**: **Add and submit** adds the picked reviewers and submits,
**Submit without a reviewer** submits as it is, and **Cancel** leaves the branch
a draft.
A viewer gets no **Edit** on change rows. Conflicts cover every entity type
(event types, fields, events, properties, meta fields, relations), grouped by
type and parent, offer **Take main** and **Keep this branch**, and list the
values in the order **Was → Main now → This branch**; a row where one side
deleted what the other edited says so in words instead. Each entity also offers
**Keep this branch for all**, **Take main for all** and **Keep whichever is
filled in**, and with more than one entity listed the same three cover the
whole list; each is one request (`POST .../resolutions/batch`), and it
overwrites choices already made in its scope. "Filled in" takes main's value
only where this branch's is empty (empty text, no value, an empty list) and
main's is not, and this branch's otherwise — both filled included. Deletions are
never set by these: they stay one choice per row, and the list says how many
still need one. An entity both sides added since the branch opened (an event
authored here whose twin a scan made on main, typically) says "Added on both
sides" and puts **Keep whichever is filled in** first. Catalog position
(`order`) is never a conflict: where both sides moved an item, main's position
is kept, and a move made on one side only always lands. The note that main has
moved on since the branch was cut is neutral ("safe to merge") when main
changed other entities only, and amber — linking to the conflicts — when an
entity the branch changed also changed on main or the merge would refuse. It
carries **Update from main**, which opens a dialog listing what main brings per
entity type and each overlap to decide; **Update branch** stays disabled until
every overlap has a choice, sends the choices with the update in one call, and
refuses with "Main changed again" if main moved since the dialog loaded. When
main's changes clash with the branch in a way no choice of side settles, **Merge
to main** reads **Update from main first** and opens the same dialog; an overlap
you choose a side for leaves the merge available. The branch list explains its dot
in a legend: "Main has newer changes since the branch was created". In the merge
confirmation the overlap note appears only when main changed fields the branch
also changed.
Once your own approval stands, **Approve** is no longer the primary button. A long text change is
shown as one paragraph with the edits marked, not as two full copies.

The selected branch is part of the route (`/p/:slug/branches/:branchId`),
so a review is linkable. Each diff row expands to its field-level changes;
collection-valued fields (an event's field values and meta values, its tags, a
property's documented values and per-event overrides) are broken out member by
member rather than dumped whole. A row also links to the entity it describes —
the event, event type, or property — opened in the branch, or on `main` when the
branch deleted it. Events and properties additionally carry **Edit** on the
collapsed row, without expanding it first: an event opens its editor on that
branch, and a property opens its own page
(`/p/:slug/variables/:id`) — including a renamed row, whose Edit reaches the branch-side copy
rather than the base one it is drawn from. A merged or closed branch offers no
Edit, matching what its writes would be refused for: the API answers a plan
write sent with `?branch=` naming a merged branch, or a closed one until it is
reopened, with `409`. That refusal comes after the route's own permission check,
so a caller who could not make the write anyway (a viewer, a read-only API key)
gets the route's `403` instead. Reads, and a search reindex, still work on
either. Photo and Figma spec writes, which address the event by its id rather
than by `?branch=`, answer the same `409` on such a branch's event; comments,
on a photo or on the event, are discussion rather than plan content and still
work there. A write that arrives while the branch is being merged waits for the
merge to finish and is then refused with the same `409`; a merge that starts
while a write to its branch is in progress waits for that write, and so merges
exactly what was approved or refuses the now-stale approval. An edit to main
made during any merge likewise waits and applies on top of the merged plan, and
a merge that starts during an edit to main waits and then reports it as a
conflict where it clashes with the branch, instead of overwriting it. A comment
posted on a branch's event during its merge waits too, and joins its thread on
main. Catalog rows, diff rows and the command palette carry the
branch in the link (`?branch=`), and an entity page opened that way shows a
banner naming the branch it belongs to, so a link handed to a developer opens
the right copy. A diff row also carries **warnings** for an event authored on
the branch without a scan identity — e.g.
`No scan identity: the naming rule 'track:{name}' needs name.` — so a reviewer
sees it before the merge lands an event that would never match its traffic.
Rows may share a name — two events called `purchase:success` under `track`,
which nothing forbids, or two relations between the same two fields. Every
branch copy remembers the `main` row it was made from, so the diff, the conflict
check, the merge and a revert follow each copy to its own row: deleting one of
two such events on a branch deletes exactly that one from `main` when the
branch merges, an edit lands on the row it was made to, and a branch that
deletes both copies and authors one event in their place leaves `main` with
just that event. Rows created on the branch are matched to `main` by name, as
before. A branch opened before this was tracked may still hold namesakes it
cannot tell apart; its diff row for such a name carries a warning to rename one
of the events, or remove one of the relations, before changing either. A property renamed on the branch onto the name of a property the branch deleted merges as
that rename: the deleted property goes, and the renamed one keeps its id, its scan identity
and its observed values. When the deleted property has no scan identity, or `main` changed
it after the branch was cut, the merge cannot tell the rename from an edit of that property
and answers `409`; rename one of them and merge again. A branch
copy of an event reads its metrics, **last seen**, discussion and each field's
**Seen with N values** line through the
`main` event it was copied from (for an event created on the branch, the `main`
event with the same type name and identity), so the branch shows what the live
plan collected rather than blanks. Removals that are the machine's doing — a scan-minted property still
exactly as the scan wrote it being retired (no binding beyond the scan's own, no
documented values or per-event overrides, not renamed, not excluded from scans,
not the removed half of a rename, and not named by a `${token}` in any field or
meta value of an event on the branch), or a removal `main` has already made
since the branch was cut — carry a `housekeeping` reason in the diff response,
are left out of the added/removed/changed counts (`summary.housekeeping` counts them), are
folded into one line under the list, opened on request, and are not what the
merge confirmation warns about. A branch named after a tracker
ticket (`APP-4770`) links to it from the detail
header through the first meta field whose link template takes a key, and a new
event opened in that branch has that meta field pre-filled with the key.
Branch comments identify their author using the current project roster.

**Revert** on a diff row (or on a single field-change row) puts that change back
to the branch's base state: an addition is discarded, an edit is written back,
and a deletion is rebuilt with its child rows (values, tags, overrides) and, for
an event, its successor (`superseded_by`). It never touches `main`, needs the
branch to be open, and refuses instead of half-applying: an event's photos
(their files are not in the plan snapshot), a child whose parent event type is
still deleted, and a change it cannot pin on one row, because several events or
relations answer to its name, or several events to the successor it would
restore. When those rows are in the branch's base snapshot, which is what the
revert restores from and which never changes, renaming on the branch does not
help: undo that change by hand. When the duplicate is the branch's own (the
base held at most one such row), rename or remove it on the branch, then revert.
A successor that no longer exists on the branch is cleared instead.

**Move to branch…** / **Copy to branch…** take the ticked rows of a branch's
diff to another open branch, existing or cut from main in the same dialog. A
move applies them there and reverts them here; a copy only applies them. Both
halves of a rename go together, and what the rows need comes along (a new event
type, field or meta field, a `${token}`'s new property, a successor; on a move,
also what this branch would lose). A dry run previews every write before
confirm. It refuses, naming each row: a field the other branch edited too, a
name taken there with other content, a parent missing there, a deleted event
type, field or meta field (delete it there directly), moving an added event
that has review comments (copy it instead), and branches cut from different
versions of main (the message names the branch to update from main). Copy works
from a closed branch; nothing transfers off a merged one. Review status is left
as it is on both branches. See
[Move or copy changes to another branch](user-guide.md#move-or-copy-changes-to-another-branch).

**As merged** shows one event as `main` will hold it once the branch merges:
its attributes, field values, meta fields, tags and properties together, in a
side panel titled "Event after merge: &lt;name&gt;". It opens from **As merged**
on an event's diff row, and from **As merged** beside each per-event item of a
property row's `event_value_overrides` change, so an event whose only change is
a property is reachable too. Each value is labelled **Added**, **Changed**,
**Removed**, **Unchanged** or **Conflict** as well as colored; "before" is
`main` as it is now, shown struck through beside a changed value. A field
`main` edited after the branch was cut, which the branch left alone, shows
`main`'s newer value with "changed on main since this branch". A field or a
whole collection that both sides changed (an event's field values, say, even
when each side edited a different member) is a conflict: both sides are shown,
and the merge refuses all of the branch while any conflict stands. Once a side
is chosen for each of the event's conflicts, the panel shows the event as that
choice leaves it. An event
`main` deleted while the branch changed it (or the reverse) shows every value
as a conflict, with `main`'s side and the branch's side; an event both sides
added under one name marks only the values the two copies disagree on. A
property whose variable conflicts only on another attribute (its description,
say) keeps its values as they will land, is marked "variable conflicts with
main", and the notes name the clashing attribute. A clean
event on a branch blocked elsewhere says how many other conflicts hold up the
whole merge. A status move to `archived`, or to an earlier status than `main`'s,
is not carried to `main` and is shown as such; catalog order and photos are not
displayed, but a photo clash, an order change and a type or field conflict are
named in the panel's notes. The panel's address is the page's with
`?merged=<event id>`, so a link opens it and Back closes it. It is not offered on
a merged or closed branch, and for a branch older than the complete merge
baseline it shows the merge's own refusal instead
(`GET /projects/{slug}/branches/{branch_id}/merge-preview/event`, by `event_id`
or by `event_type` and `event_name`; read-only, open to viewers).

The branch policy can require a minimum number of **distinct approvals** and can
forbid self-approval. Approval hashes include event values, tags, photos (the
attachments, not the comment threads under them), ownership/review state,
property overrides, and metric breakdown settings, so any later merge-relevant
edit makes the approval stale. Discussion is not a plan change: commenting on a
photo, on an event or on the branch leaves every approval fresh. Neither is the
order the database returns a multi-value meta field's values in: they are
hashed in sorted order.
Three-way merge preserves one-sided main and branch edits; divergent edits to
the same state and parent deletion versus a new child fail with a conflict until
a side is chosen for each. A choice counts only while `main` still holds the
value it was made against. Rows that share a name share one choice: the list
shows each of them, and a change of any of them on `main` drops the choice.
Taking `main`'s side of a deleted event or photo keeps the comments `main` has
on it. A merge with choices first updates the branch from
`main` with them, in the same transaction, so the merged branch's base is `main`
as it was just before the merge.
When the merge removes an uploaded screenshot from main, its stored file is
deleted after the merge commits, unless another attachment, on any branch,
still uses it; a storage failure there is logged and never fails the merge.

#### Implementation tracker {#implementation-tracker}

An owner may configure a separate **Implementation tracker** for the project,
in **Jira** or **Linear** — the settings page has a Jira/Linear switch, and
`tracker_type` is `jira` or `linear`; the API rejects any other value instead of
accepting a setting the ticket worker cannot use.

| Tracker | Settings |
|---------|----------|
| **Jira** | Base URL, project key, account email, API token, issue type (default `Task`) |
| **Linear** | Team id, API key |

The credential is handled the same way for both: only an owner can read or
change the tracker settings, the token or key is encrypted at rest and never
returned — the settings answer only whether one is stored — and it is never
written to the audit log. Switching the tracker between Jira and Linear replaces
the stored credential: the old tracker's token or key (and Jira's project key) is
cleared, because it must never be sent to the other vendor, so enter the new
tracker's credential when you switch. Moving a Jira project's **base URL** to
another origin while a token is stored is refused with `422` until the token is
entered again, since a stored token is only sent to the site it was saved for
(case, a trailing dot, an explicit `:443` and a different path are the same
origin). The token field turns required in the dialog as soon as the site
differs, and a request that carries a new token or clears it is accepted.

**Organization defaults.** An organization's owners and admins can set Jira and
Linear defaults once for every project, under **Settings → Organization →
Trackers** (`GET/PATCH /api/v1/orgs/{org}/settings/trackers`): the Jira base URL,
account email, API token and default project key, and the Linear API key and
default team. A field the project leaves empty uses the organization's default;
a field the project sets wins. The Jira base URL, account email and API token are
one unit: a project that sets any of the three uses none of the organization's,
so the organization's token is never sent to a site a project chose. Enabling
the automation and choosing Jira or Linear stay per project. The project's
tracker settings report which fields come from the organization
(`inherited_fields`). Organization tokens are encrypted at rest, never returned
and never audited; the Jira base URL must be `https` and must not point at a
private address, checked on save and again before every call. Changing the
Jira base URL to another origin while a token is stored also needs the token
entered again (**API token** turns required and **Save** stays disabled until it
is, or the token is removed).

When enabled, a successful merge best-effort creates one implementation ticket —
a Jira issue or a Linear issue — for the added/changed events, and a scheduled
sync promotes covered events to `implemented` when the tracker reports the
ticket done: a Jira issue in the Done category, or a Linear issue whose workflow
state is of type `completed`. The sync never moves an event backwards from a
later status. If the tracker returns a temporary transport or server error while
creating the ticket, the worker retries up to five times with backoff; each
retry first searches for the branch marker to adopt an issue already created by
an earlier attempt. Collection completes the lifecycle on its own — see
[Going live on its own](#going-live) — and leaves a comment on the ticket when
it does. This is branch workflow automation, distinct from the Jira and Linear
**alert destinations** that create incident tickets from monitoring signals; the
two are configured separately and share no credentials.

The merged branch's detail then carries an **Implementation ticket** panel: the
ticket key links straight to the issue in the tracker (only an `http` or `https`
URL becomes a link; any other scheme shows as plain text), next to the ticket
summary and a status chip that reads `Open` until the sync sees the issue done.
The panel is hidden — not shown empty — on branches that opened no ticket, which
is every branch until it merges with the tracker enabled. API clients read the
same list from
`GET /api/v1/projects/{slug}/branches/{branch_id}/implementation-tickets`; it is
read-only (tickets are written by the merge and sync workers) and open to any
authenticated user, and answers `404` for a branch that belongs to another
project.

An **event** sees the same rows from its own side. One ticket covers one
branch, and it records which events that branch touched, so an event carried by
three merged branches is named by three tickets — its detail page lists all of
them under **Implementation tickets**, newest work included, with the same
links and status chips. It is history, not the editable field: the panel is
hidden when nothing has named the event, and it never replaces a ticket key you
type into a meta field yourself. A branch copy of an event shows its main
counterpart's history, since the ticket names the event rather than one copy of
it. The list is at
`GET /api/v1/projects/{slug}/events/{event_id}/implementation-tickets`.

### Release scorecard {#release-scorecard}

**Where:** the branch detail page (Plan › Plan branches), a **Ships in** field in
the header and a **Release scorecard** card below the review steps. Also
`tripl release scorecard` ([CLI](../run/cli.md#tripl-release-scorecard)) and the
[release API](../integrate/agent-api-guide.md#release-scorecard-api).

After a release, the question is whether the events it was meant to ship are
arriving. Declare the app version on the branch (**Ships in**, for example
`6.21.0`); the card then shows how that version is doing and, once the branch has
merged, one verdict per event the merge added or changed. Setting the version
needs the editor role and works on a draft, a branch in review, an approved one
and a **merged** one, because a release is often named after the merge. It is the
one write a merged branch keeps; every change is an audit-log entry
(`plan_branch.set_target_version`). A closed branch is read-only. One version
string applies to every scan that has an app version column; there is no
per-event override yet.

**Release status**, per scan, from stored data only (no warehouse query):

| Status | Meaning |
|--------|---------|
| Not seen yet | No stored count carries the version. Setting it also warns once. |
| Rolling out | Seen, but below the maturity gate that [release markers](./anomaly-detection.md#release-markers-on-charts) use. |
| Live | It passed that same gate; the card says since when. |
| Test build | The version has a prerelease tag (`6.21.0-beta.1`). Its events show as arrived, but are never reported missing. |

**Event verdicts**, per scan, worst one summarised:

| Verdict | Meaning |
|---------|---------|
| Arrived | The event has a count in the target version. |
| Arrived late | No count in the target version, but one in a later version. |
| Too early to tell | The release is not live, or has been live less than 24 hours. |
| Missing | Live for at least 24 hours and no count in the target version. Up to three places the last check run found the call in code are shown. |
| Not in this scan | The scan counts a different event type. |
| Unknown | No scan records an app version, or the event was removed from the plan after the merge. |

The 24 hours run against the scan's **newest stored data**, not the clock, so a
scan that stopped cannot turn events missing. Versions are matched after
normalising (`6.21`, `6.21.0`, `v6.21.0` and `6.21.0+456` are one release; a
prerelease is a different one).

**Which events.** The merge saves the list of events it added or changed on main,
whether or not a tracker ticket exists. A change of status or description counts,
a change to one of its properties does not, the same rule the implementation
ticket uses. A branch merged before this feature has a list only if it opened a
ticket; otherwise the card says the event list is unknown and still shows the
release status. Before the merge the card shows the status and says events are
listed once the branch merges.

**Contract notes.** An event can carry notes that its properties drifted, its
schema drifted or the latest check run reported an error for it, labelled
**open finding**. A drift counts here while the drift lists count it: open, or
snoozed with the snooze over, detected in the last 30 days, and not on a property
excluded from scans. They are findings that are open now, not proof the release
caused them: tripl does not split drift by version, and a drift finding's
timestamp is refreshed each time it is detected again, so a finding can predate
the release. A schema drift applies to every event of its type, so one drifting
field marks every event of that type. Property drifts that name no single event
(a type change) are left out. Notes never turn a verdict red.

**Which versions count.** Versions match as releases (`6.21`, `6.21.0` and
`v6.21.0` are one). A fourth number on a three-part target is read as a build
number, so `6.21.0.1234` counts as `6.21.0`. A build that the scan's prerelease
pattern marks (for example a debug build) does not count as the shipped release.
An event whose type no scan stores for one scan, while another scan stores it,
reads "not in scan" for the first one, so a platform-specific event does not
fail the gate on the other platform's scan. Where scans cover the same events,
the worst result across scans is the event's result. The 24-hour wait before
"missing" is counted from the start of the first live bucket plus one bucket, so
a daily scan waits for a full day after the release turned live.

**What is exact and what is approximate.** Arrived and missing are exact for the
stored counts. Contract notes are an approximation: they come from stored drift
findings and the latest check run, not from a query of that version's data.
Matching is on the version string alone. A scan with a platform column is shown
for all platforms combined (the card says so); version-by-platform results are
not computed. The scorecard reads only the counts tripl already stores, so a
version whose counts were pruned or never stored reads as not seen. A project
with no scan that records an app version gets every event as unknown.

Not built yet: a per-event version override, the exact per-version contract
query, a version-by-platform view, a Releases page and alerts when a scorecard
turns red.

This is not the same as [expected windows](#planned-events), the periods where
numbers are expected to move.

### Dependencies & impact {#dependencies-and-impact}

**Where:** a **Used by** section on the event, event type, property, metric and
fact-table pages, and on each field in the event type page; warnings in the
delete, archive, deprecate and rename flows listed below; and an **Impact**
panel on a plan branch's detail page. What counts as a dependency, and why most of them only warn, is
explained in [Dependencies & impact](./dependencies-and-impact.md).

**Used by** lists what depends on the entity, grouped by kind (events, metrics,
alert rules, relations, properties, fact tables, scans), each item a link to its page
with a short reason next to it, such as *metric uses event in its composition*
or *property bound to field* (said once under the group heading when every item
in the group shares it). Items matched only by name, without a stored id
(a column name in SQL or a JSON-key literal, a fact-table or `fact` metric
column, a property binding by column name, a column on a scan with no event
type), are marked **possible**, with a note that the match is by name and should
be checked. An entity
nothing depends on says so rather than showing an empty list. On a plan branch
the list is resolved on that branch: its own relations and property bindings,
and the metrics and alert rules that use its counterpart on `main`.

**Warnings** name the concrete dependents before you act, summarized as a count
of direct dependents (*2 metrics and 1 alert rule*) with the items listed below
it, possible matches marked the same way. They appear in:

- the events list's bulk **Delete**, **Archive** and **Deprecate** confirm
  dialogs;
- the delete dialogs for an event type, a field (on the event type page) and a
  property;
- the delete dialogs for a metric and a fact table;
- inline on the event form when you rename, deprecate or archive the event, and
  on the property form when you rename the property.

Fields have no rename action, so there is no field-rename warning. A warning
never stops you: confirming goes through even when the list is not empty, and
the server adds no new refusal. Fact tables are the one exception, and they are
unchanged: deleting a fact table that metrics read is still refused with `409`,
and so is an edit that would break a metric, as described under
[Fact tables](#fact-tables).

The **Impact** panel on a branch's detail takes the changes in the branch's diff
that can break something (deleted, deprecated or archived, renamed, or otherwise
edited events, event types, fields and properties) and lists, for each change,
the downstream objects it touches with the same count summary. A rename is shown
once, using the same pairing as the diff; an in-place edit (a field's type, an
event's breakdown columns) is shown as a **change**. The panel sits under the
branch's **Changes**, one line per change with its dependents folded under it
until opened. The panel informs review; it does not stop an approval or a
merge.

Viewers see **Used by** and the Impact panel; the warnings appear only for the
editors who can make the change.

### Merge policy and merge gates

**Where:** More › Plan › **Plan branches → Merge policy**. The old
`/settings/project/plan-rules` address redirects there. The Merge policy dialog
sets approvals (`min_approvals`, `block_self_approval`) and lists, read-only,
what is **also checked on every merge**: event type **owners** (a branch that
changes an owned event type needs one of its owners' approval), required fields
and contracts (which `tripl check` reports), and organization rules. Scan
**Event name format** is the working naming rule for scan-targeted event types.

Rules set once for every project of the organization (naming patterns, required
and forbidden properties, approval of sensitive fields, a protected main) are
[plan governance](../enterprise/governance.md), in the Enterprise edition; the
dialog says so in Community and links to them in Enterprise.

### Check runs {#check-runs}

**Where:** Settings › Project › **Check runs** (route
`/settings/project/check-runs`). Every project member reads it.

**History** lists the runs `tripl check --upload` recorded and tripl still
keeps, newest first, 50 to a page: when each was uploaded, its repository and
check directory, its ref (marked **Default branch**, **Merge request** or
**Branch**), its commit and pipeline, how many calls it checked, how many of
them ended in an error, a warning or a name the check could not read, and
whether it is the **Current** run (the one an event's **Used in code** shows)
or **History only**. Two filters narrow it to one repository and one check
directory. Runs other than the current ones are deleted after 90 days (see
[Send results to tripl](../integrate/tripl-check.md#send-results-to-tripl)).

**Links to the code** holds the repository URL template that turns each place
**Used in code** lists into a link, for example
`https://github.com/org/app/blob/{commit}/{path}#L{line}`, or
`{repository_url}/-/blob/{commit}/{path}#L{line}` for GitLab. It may name
`{repository_url}`, `{repository}`, `{ref}`, `{commit}`, `{path}` and
`{line}`, must name `{path}`, and must be an `http(s)` address whose host is
written out (or that starts with `{repository_url}` and then `/`, `?` or
`#`). The field shows an
example link as you type. An editor changes it, with the Save bar at the top
of the page; a viewer sees it read-only. Emptying it goes back to plain text.

### New project & templates {#project-templates}

**Where:** **New project** on the workspace's project list (and the welcome
screen of an empty workspace); editor role. The dialog asks for a name, URL
slug and description, then offers a **Blank project** (the default) or one of
four industry templates: **E-commerce**, **Subscriptions**, **Mobile games**
and **B2B SaaS**. Each template card shows its description, counts (events,
event types, properties) and version. Below the cards, a **Starter metrics and
alerts** disclosure lists the chosen template's suggestions; the submit button
reads **Create from template** once one is chosen.

A template seeds its starter plan (event types with fields, properties, and
example events with the status **draft**) onto a draft working branch such as
`template/ecommerce`, then opens that branch instead of Home. The
project's main plan stays empty until the branch is merged through the normal
branch review (see **Tracking-plan branches & merges** above); closing the
branch leaves a blank project. Starter metrics and alert rules are suggestions
only, listed in the picker and as a checklist in the branch description: a
metric needs a scan or data source, an alert rule needs a destination, and no
data source, scan, metric or alert is created. A template is applied once, at
creation; later template versions never touch existing projects. See
[Project templates](./project-templates.md) for each template's contents.

### Project general & danger zone

**Where:** Settings › Project › **General**. The rail's Project group
also has **Detection settings**, which leaves the settings area for the
project's detection page (`/p/<slug>/settings/monitoring`); the settings
search (⌘K inside Settings) finds a section by what it holds, such as
"timezone" or "delete project". Edit the project name,
slug, description and timezone (picked from the IANA zones the browser knows,
listed under their current names (Asia/Kolkata, Europe/Kyiv) with each zone's
current UTC offset after the name; alert delivery schedules run on it); set the project-wide number of app releases retained as
explicit version series; rebuild its search index; or use owner-only destructive
resets. Version retention applies to event monitoring and standalone catalog
metrics alike. Renaming the slug refreshes search links for the project's plan
branches so palette and Ask AI results point at the new route. Deleting a project
or resetting its demo clears its slug-specific catalog and monitoring caches.
The page has two cards below the fields: **Maintenance** holds **Rebuild
index**, the resets and **Retire unused properties**, and **Danger zone** holds
only **Delete project**. A read-only user sees the values as text, with no
**Save** or **Rebuild**. Deleting — owner-only, from this danger zone or from a
project's menu on the workspace page — asks you to type the project's slug
before **Delete project** arms, and a refused delete is reported inside the
dialog.

The workspace page lists projects as compact rows, each with a **Details** fold
(the first project's fold starts open);
the attention tiles show **Failed runs** as `0` with a check when all is well, and
**In review** is neutral, with a hint naming the project holding most of the queue;
the facts row on each card says **No open incidents** or counts them
(Details does not repeat it), and a project with nothing set up yet offers **Continue setup**. A project's latest-run line says
**N warehouse rows read** for a metrics run and **N combos grouped in the
warehouse** for a catalog run. When you create a project, its URL
slug is derived from the name and sits under **Customize URL**. If the server
rejects the slug as taken, the **Project URL** field opens with "Another project
already uses this URL. Choose a different one." under it.
Older releases are combined into **Other**. **Reset anomalies**
removes metric and breakdown anomaly records (and
their derived active signals), plus the stored expected-value bands charts draw,
across every scan/catalog metric. **Reset drifts**
removes schema and distribution drift, but not value drift. Both can be
limited to a selected historical period and cannot be undone.

**Retire unused properties** applies the same retirement rule a catalog run
applies (see [Properties](#properties)) across a whole plan branch in one pass —
for the backlog that accumulated before runs started sweeping, and for the
scalar-column properties of a **Catalog + monitoring** config that sets no
**Limits → Lookback (hours)**, which its scheduled runs never judge. It is **two
buttons, not one**: **Preview** commits nothing and reports what the pass would
take, and **Retire** stays disabled until a preview says there is something to
take. Either way the row reports the same breakdown — how many rows can be or
were retired out of how many examined, and how many were kept because something
still references them, because they carry observed values, because they are
documented, because they were edited by hand, or because they are excluded from
scans.

The route behind it is
`POST /api/v1/projects/{slug}/danger/retire-unused-variables`, body
`{"mode": "delete" | "exclude", "dry_run": true}`. `dry_run` defaults to `true`,
so a call that omits it only reports; the response carries `scanned`,
`retirable`, `retired` and the `kept_*` counters the row renders.
`mode: "exclude"` tombstones instead of deleting — for a binding still live in
the warehouse that a later run would otherwise mint again — and is not offered
in the UI, which always deletes. The route honors `?branch=` and defaults to
`main`, records `project.retire_unused_variables` in the audit log when it is
not a dry run — and that entry names the branch it ran against, so a retirement
on a working branch is not read later as one on main — and takes the strict owner
gate: like the other owner-only administration routes it refuses an API key, so
it needs an owner signed in through the browser.

### Plan history & revisions

**Where:** More › Plan › **Plan history** in the sidebar (route
`/p/<slug>/history`). Named plan revisions (snapshots): create a
revision, list them, and diff any two. Each revision is labelled with its kind,
branch openings are folded together, and a diff is grouped by entity and can be
filtered. A merge or a branch opening links to its branch's review by id and
shows the branch's current name; a revision whose branch has since been deleted
shows the name it was created under, with no link. Distinct from per-event
history and the project's audit log. The list pages 50 revisions at a time with
**Newer** and **Older**. A project with no revisions yet shows one empty state
that links to Plan branches: a revision is recorded when a branch opens or
merges, or when you save a snapshot.

To read what changed between two revisions as Markdown, call
`GET /projects/{slug}/revisions/{id}/changelog?compare_to=<older id>` or run
[`tripl plan changelog`](../run/cli.md#tripl-plan-changelog). A Slack or webhook
destination can also [post that changelog when a branch merges](./alerting.md#plan-change-feed).

### Docs catalog {#docs-catalog}

**Where:** More › Plan › **Docs** in the sidebar (routes `/p/<slug>/docs` and
`/p/<slug>/docs/<scope>/<path>`). Markdown notes for people and AI agents,
such as warehouse gotchas, event query recipes, conventions and agent skills.
The tree has two roots. **Project notes** belong to this project.
**Organization notes** belong to its organization and appear in every project
of that organization. Folders come from the note paths
(`recipes/checkout-funnel.md`). The index lists **Recently updated** notes, and
**Ctrl/⌘+P** opens any note by title or path.

- **Editor:** a Markdown source pane with a live preview. Optional YAML
  frontmatter sets `title`, `description`, `tags` and `audience` (`human`,
  `agent` or `both`). tripl keeps every other key, such as a skill's
  `allowed-tools`, unchanged. A save checks the revision you started from. If
  someone saved in the meantime, you can **Load theirs** or **Overwrite with
  mine**.
- **Plan links:** `[[event:NAME]]`, `[[event-type:NAME]]`, `[[field:NAME]]` and
  `[[field:TYPE/NAME]]`, with an optional `|label`. They resolve by name
  against the **main** plan each time the note is shown. A broken link is shown
  in red and listed above the note, but it does not block a save. The event
  detail and event type pages show a **Notes** card with the notes that link to
  them (main plan only), and **New note about this** for editors.
- **Folders:** new note, rename or move (a note or a whole folder, all or
  nothing), and delete a note or a folder.
- **History:** every save is a revision with its author, message and diff.
  **Restore** writes an earlier content as a new revision.
- **Import / export:** export a root as a zip or JSON bundle, and import a
  `.zip` or `.json` file in **Merge** or **Mirror** mode. **Import** is enabled
  after a dry-run preview without errors. Files that are not `.md` are skipped.
  A single top-level folder in the zip is removed unless you keep it, so an
  agent skill (`SKILL.md` plus `references/`) imports as it is.
- **Search:** notes appear in the command palette and in plan search as the
  **Docs** type.

Notes are not branch-aware: each note has one version. Any project member can
read notes. Project editors write project notes. Organization notes are written
by the organization's owners and admins, and mirroring organization notes needs
one of them in a browser session. Changes appear in the **Audit**
tab, in the **Docs** group. Agents use the same notes through MCP (`list_docs`,
`read_doc`, `search_docs`, `write_doc`) and `tripl docs`. See
[Docs catalog](./docs-catalog.md) for the path rules, limits and the import
layout.

---

## Observe

### Home {#overview}

**Where:** Home (the project's home page, route
`/p/<slug>/overview`). A status line under
the title lists what needs a look — open incidents, failing scans and broken
destinations (enabled destinations whose latest delivery failed), each linking
to where it is worked on. The KPI strip right under it carries the open-signal
count, and a warning panel names any data source that is failing or whose last
connection test is stale.

Under the strip, **What disagrees** puts first where the tracking plan and the
warehouse part ways, with three buckets of at most five
rows each: **Undocumented** (events that arrive but are not in the tracking
plan, the Reconciliation page's new undocumented events), **Missing** (events
in the plan that have not arrived in the last 30 days, the same count as on
Coverage) and **Changed sharply** (the open signals the Anomalies page
lists by default, biggest first, and open property drift said in words: *event
X lost property Y*, *event X sends a new property Y*, *property Y changed
type*). Each bucket's number is the total of the list its **View all** link
opens, read through the same endpoint and filters, so the two always agree,
except that **Missing** leaves out events with placeholder names (an unfilled
template such as `${action}`), as Coverage does. A note next to the count says
how many are hidden; Reconciliation still lists them.
property drift has its own count and link to Properties, as it is not an
anomaly, and is left out on a working branch, where Properties does not list
it. Until a scan has run the panel says nothing has been compared yet instead
of an all-clear. Each signal row reads *&lt;actual&gt; vs &lt;expected&gt; expected*
and names the bucket it counts. **Mine** follows (one line when you own and watch nothing): the events and event types
you own or watch, each with its open signals, those with signals first, and an
**Owned events** link to the Events list filtered to **Owner: me**. **Waiting on
you** appears under it only when someone asked you to review a plan branch: the
branches still open for review across every project you belong to, oldest
request first, each with its status, project, author and how long it has
waited (marked once it passes 3 days, when a reminder is sent). Up to eight rows
show, with a count of the rest. Only reviews asked of you by name appear; being
able to approve a branch as an editor does not put it there.

Under the title, **Start here** lists up to three actions worked out from the project's state, most urgent first: a failing or stale data source, then failing scans or a broken destination, then open incidents, then significant deviations, then the review queue. Each has a line saying why (for a data source: whether the last test failed, or how many days it has gone without a test or scan) and links to where the work is. It is hidden when none apply. Once the other onboarding blocks (demo welcome, newcomer card, getting-started checklist) are gone, a **Start with six words** card shows the Concepts page's first words; each links to its row there, and closing it is remembered for that person on that browser. Each KPI caption carries a short note of what it counts. A data source that is failing or stale is the first Start here action (named when there is one, counted when there are several); the Source health panel lists every source with its status, the ones that need attention first. **Significant signals** counts deviations found by detection; the *open incidents from alert rules* in the status line are counted separately.

The KPI strip, which sits above **What disagrees**, shows Active events, Implemented, **In review**, **Significant signals**
and **Plan coverage** (on a working branch the plan counts are that branch's, so they
agree with its Events list); the last three are links to the review queue, the Anomalies
page and Coverage. Below the 90% bar **Plan coverage** is amber, as on the
Coverage page it opens, never red; **In review** is neutral on both. Values show a placeholder while they load rather than a
"0". The **volume**
card, charted from a single scan and titled with that scan's name, leads with
the last 24 hours' total and its change against the 24 hours before, in words
(*−6% vs prior 24h*), over a
dated axis with any anomaly marked, and an **Open chart** link to the full
monitoring detail. Then come a 14-day **new events** series (events added to the
plan per day on the main branch — not a history of the active-events stat),
**Top events · 48h** summed across every scan (each row opens its event and
shows its share of the project's volume in the same window; the shares need not
add up to 100%, since unmatched traffic counts in the total),
**Recent activity** (the activity rail's own rows: an icon per event action,
scan-generated events named by their values, alert rows opening their
delivery, and a scan's burst collapsed into one expandable row), and **Source
health**, beside **Plan health** on a wide screen, whose rows carry a status chip and
link to the data source, with the sources that need attention first. Source health also shows the
[freshness](#source-freshness) chip of a late or overdue source, and a **Late or
overdue scans** list naming each such scan and opening its scan page, so a
delayed warehouse load reads as **Data late** or **Scan overdue** there rather
than only as a drop on the volume card. A project that has never been scanned shows one
**Home fills in after your first scan** state instead of empty panels, and
each panel loads with its own skeleton. That state's own **Connect a data
source** button appears only for an owner who has dismissed the **Get started**
checklist, whose first step is the same link. While the activity rail is open beside the page (wide screens), the
page's own Recent activity panel is hidden rather than listing the same items
twice. Recent activity reads the **main branch** too, like the KPI series: an
open working branch holds its own copy of every event, and those copies are not
listed as separate entries. A row whose target has since been deleted is shown
without a link rather than linking to a page that no longer resolves. The volume card and the Events page's **Event volume** chart both
start from the same default scan — the most recently *created* one, so
editing an unrelated scan never re-points them. The Event volume chart departs from
it in exactly one case: when the tab's event type has no volume under that scan,
it charts the scan that *does* have volume for that tab rather than rendering an
empty card. A project whose event types are split across several scans — one per
event type is a common shape — would otherwise show nothing on every tab but the
default scan's own. Either way the chart names the scan it charted, so the two
surfaces never disagree silently. On a working branch the Event volume chart applies
the page's tag, status and search filters to the branch's own events — the ones
the table lists — and charts the volume their main-branch counterparts collected,
so a tag or status changed on the branch selects the same events in the chart as
in the table. The first card on Home depends on who is reading it.
Whoever manages the project (an owner or admin of the organization, or the
editor who created it) sees a **Get started**
checklist (with a **What is this?** link to Concepts) that ticks steps off
automatically from real project state and hides itself once you are set up. Its
four steps are **Connect a data source** → **Run a catalog + monitoring scan** →
**Review imported events** (with **Add events by hand** as the other way to
finish it) → **Set up alerting**. There is no metric step: an alert rule watches
the project total, event types and events out of the box, and catalog metrics
are opt-in. A step's link opens its page with a **Back to
checklist** bar above it. The bare project address `/p/<slug>` opens this
Home. It is role-aware: connecting a
data source is owner-only, so for a creator who is not an organization owner
that step is shown as **Owner only** with an ask-an-owner hint and is excluded
from progress. Creating a scan also takes an organization owner or admin, so
until the project has its first scan the scan step is **Owner only** for such a
creator too; once an owner has created one, running it is the creator's next
step. The first owner-only step still waiting offers **Send instructions to the
owner**, the text the Scans page gives. Dismissing the checklist offers
**Undo**, and the command palette's **Show getting started** row brings it
back.

An editor or a viewer in a project someone else set up sees a welcome card
instead: **You are a viewer in** the project's name (or an editor), the
organization's owners by name (and, for a viewer, the project's editors), and
three ways in: **Find an event** (opens the command palette, `Ctrl+K` / `⌘K`),
**Open the incidents** (the Alerting Inbox, every status) and **Watch the
events you work with**, which says to open an event and press **Watch**: its
signals, comments and changes then come to you alone, not only to the project's
channel. When the project has a **Start
here** note in Docs (`start-here.md`, or a project note titled "Start here")
that the reader may open, the card links to it. The card closes per person and
per project, with **Undo**.

A member who sees only the projects they were added to, and has none yet, opens
the workspace on **You see a project here once you are added to it**, naming
the organization's owners and admins to ask, with **Try a demo project** and
**Start a project of your own** as links under it.

### Top-bar bell {#top-bar-alerts-bell}

The bell in the top bar opens a popover with two tabs. Its badge counts open
incidents (or unread notifications) and prints the full figure, in the same
compact format as the sidebar (142, 1.2k); the button's label keeps the full count.

**Notifications** lists your own notifications across every project you are a
member of, newest first, with the unread count on the tab and a **Mark all
read** action. Each row links to what it is about (an event, a thread, a
metric, a branch). What produces a notification and who receives it is
described in [Notifications & watching](./notifications.md).

**Incidents** holds what the project owes an answer on; its badge counts open
incidents. It lists **Open incidents** first (each links to its Inbox card), then
**Active signals** (Significant signals), then **Failed deliveries**, a section
that hides when none failed; retrying a Jira or Linear delivery from it asks
first. Sent and pending deliveries are not here: they appear in the activity
rail and on Alerting. On **All projects** (the workspace pages) the tab lists **Projects needing attention**,
worst first ("Checkout app · 1 open incident · 3 signals"): a project with an
open incident links to its Inbox, one with only signals to its Anomalies list.
Its footer link, **All projects**, opens the project list. See
[Alerting](./alerting.md). The destination dialog has no Type
select on create — the type comes from the **New destination** item that
opened it — and edit shows it read-only as **Type**.

#### Where things show up {#where-things-show-up}

Three surfaces, one owner each, so the same event is not listed twice.

| Surface | What it is | What it shows |
|---------|------------|---------------|
| Bell › **Notifications** | Yours, with read and unread | What happened to things you watch, or that mention you |
| Bell › **Incidents** | Open work for the project now | Open incidents, Significant signals and failed alert deliveries (with Retry) |
| Activity rail, and Home's **Recent activity** | The project's most recent activity, newest first, with no read state (anomalies only from the last 7 days) | Anomalies detected, scan runs, alert deliveries and event changes; a few rows carry a next step (**Review**, **Fix scan**, **Check delivery**) that names what is owed, and the row opens the item |

### Alert rules

**Where:** Alerts › **Rules** (route
`/p/<slug>/alerting?section=monitors`). Every alert **rule** in the
project, across all destinations, in one list: the **condition** it watches for
(spike/drop direction, threshold, cooldown), the **destination** it routes to,
its **state** (firing / warning / healthy), when it **last fired**, and its
delivery health (`115 deliveries · 57 incidents · last sent 3h ago`, *last
delivery failed 3h ago*, or *Never delivered*). A firing/warning/healthy rollup sits above the list. Each row
expands to the full labelled settings — scan binding, scopes, direction,
cooldown, thresholds, message template, filters. The enable switch stays on the
row; **replay**, **mute** (**1h / 24h / 7d**), edit and delete sit behind the
row's **…** menu, and opening **replay** runs it straight away. Saving, muting
and deleting confirm with a toast.
Open a rule for its detail page, which adds the fired history; its breadcrumb
reads **Alerts › Rules › &lt;rule&gt;** and the browser tab
**&lt;rule&gt; · Alert rule · &lt;project&gt;**.

The rule editor is four numbered steps — **What to watch**, **When**, **Where**,
and a collapsed **Customize message** — with an **Add to each alert** section after them
(AI explanation and owner emails). A rule is switched on and off from the switch on its
row, not inside the editor; **Replay saved rule** (and **Replay with these edits** once
the form changes) sits in the editor's footer.
A new rule alerts when the change is at least **30%**. The cooldown is entered
as an amount and a unit (minutes, hours, days) and saved in minutes. When the
rule's destination sends on a schedule, the editor shows the digest cadence in
place of the cooldown, which a scheduled destination never applies, and the rule
list reads, for example, **Drops ≥ 70% · Digest: Daily at 10:00**. A rule with only
drift-style scopes reads **Every finding** there, since direction and thresholds do
not apply to it. The guided
setup that creates a first rule includes a step for choosing the scan.
The editor's **Email the owners of affected events and metrics** switch
(`notify_owners`, off by default) makes each delivery also email the owners of the
event types (and catalog metrics) it matched — project members with an email
only, one plain-text email per owner per rule delivery, using the default item
lines rather than the rule's custom template — on top of the rule's destination.
See [Notifying owners](./alerting.md#owner-notifications).

The rule editor and the monitor detail also mark an enabled drift scope whose
source data does not exist anywhere in the project — value drift with no
documented allowed-values list on main and no drift collected, distribution drift
with no scan watching a column and no significant drift collected — with an
inline notice linking to the screen that supplies it (**Properties**, **Scan
settings**). The toggle stays usable,
because the missing data can arrive later; the check is project-wide, so it says
nothing about the particular scan a rule is bound to. See
[When a scope is on but nothing feeds it](./alerting.md#when-a-scope-is-on-but-nothing-feeds-it).

A rule has no **indefinite** mute, and the asymmetry with the Inbox is
deliberate: muting a rule silences every scope it watches, so a rule you never
want to hear from again is a rule that should be **off**, and the enable switch
says that on the list where a permanent mute would read as *healthy, just quiet*.
The Inbox's per-incident mute does offer *indefinitely*, because it silences one
scope of one rule — see
[Silencing an incident](./alerting.md#silencing-an-incident).

A rule is sometimes called a *monitor*; it is the same object, and
`/p/<slug>/monitors` redirects here.

Distinct from the **Monitoring detail** below: the per-scope volume drilldown
(chart, forecast, heatmap) is reached from an event or a signal, not from a rule
row.

### Monitoring detail

**Where:** reached from an event, an event signal, or a catalog row. Renders
per-scope metrics for an `event`, `event_type`, or `project_total` scope, with
tabs: **Volume** (series plus the latest signal as a strip — Flagged bucket /
Change / Actual / Expected / Deviation — and the forecast as a hollow point with
a likely-range whisker), **By version** with version-adoption (only when the scan defines an
app-version column), **Heatmap** (7×24 seasonality), **Distribution** (drift
bands), and **Breakdowns**. The page also surfaces top movers and release
regressions, plus chart annotations on the Volume tab.
On every volume and breakdown chart an anomaly is a triangle pointing the way
it moved — up and red for a spike, down and amber for a drop (an outlined bar in
bar style) — and its tooltip says so with the z-score, and with the signal's
signal's [verdict](./anomaly-detection.md#signal-verdicts) when it has one —
read from its incident when the signal was routed to one. The time axis spans the
whole range you picked, so a series that began partway through starts partway
along rather than at the left edge, and a count's confidence band stops at zero.
The Volume chart draws the expected value and confidence band on every bucket
the detector scored, flagged or not; buckets scored before baselines were
stored (only each scan's evaluation window and replayed ranges gain one later),
buckets not scored at all, and the buckets folded into a reported level shift or
outage show no band (see
[Anomaly detection](anomaly-detection.md#the-baseline-band-on-the-chart)).
For an `event` scope it
additionally renders value drift review and the Photos & specs panel.
An event that is not yet `live` also gets a **Spec** card ahead of the charts:
the scan identity with a copy button, the fields with their required and
**names the event** marks, values sampled from the column, an example payload, and
**Copy as JSON** / **Copy as Markdown** for pasting into a ticket. Optional
fields with no value are folded away on the card and left out of both copies.
The event's **Discussion** thread is on this page too.
For ratios, averages, and other non-count catalog metrics, the version legend
shows each version's latest observed value rather than a sum of daily values.
The range picker defaults to 7 days (30 for a catalog metric); when the scope's
open signal is older than the range you selected, the range is extended back to
that signal's bucket so the page shows what the list linked you to. That covers
both ways it happens — a long-running outage on an `event`, `event_type`, or
`project_total` scope, which is announced once at onset and then never
re-emitted, and a catalog metric flagged further back than the range under a
raised `recent_signal_window_hours`. Only a signal that is still **open** widens
the range; one that has since closed leaves your selection exactly where you put
it.

**Why panel.** Directly under the signal card, a volume signal on an `event`,
`event_type` or `project_total` scope gets a **Why** panel that says where the
change came from. It reads the
[attribution](./anomaly-detection.md#attribution) stored with the anomaly when
it was detected, so it quotes the same numbers as the alert that linked here.

- A **headline** — the same sentence the alert quotes, returned by the API and
  printed verbatim: *"92% of the drop comes from platform = ios (−3,120 of
  −3,390)"*, or *"Platform shifted in both directions; no single value explains
  the drop"* when the column's values offset each other.
- Up to **three breakdown columns**, each with a small diverging bar chart of
  its top values — bars to one side for values that fell, to the other for
  values that rose — and the share of the change the column explains. *Other*
  is never listed as a value.
- On an **event** drilldown each value is a **link** that opens the event's
  **Breakdowns** tab filtered to that value. On event-type and project-total
  drilldowns the values are plain text — there is no per-value breakdown view
  to open there.
- A **release line** when a new app version reached the release gate shortly
  before the bucket: *"Release 4.12 (after 4.11) reached 38% of traffic 3h
  before the drop"* — again the backend's sentence, the same one the alert
  carries.

A scan with no breakdown column shows the panel's empty state instead: **No
breakdown columns configured — add one in scan settings**, linking to that
scan's settings. A signal detected before attribution existed shows no numbers
until the period is replayed.

### Metrics catalog

**Where:** More › Quality › Metrics (route `/p/<slug>/metrics`). A project-wide catalog of
user-defined **metrics** — numbers tracked over time, the counterpart to the event
catalog. Each row shows the metric's name, kind, status (`draft` / `active` /
`archived`), interval, and latest signal state. Metrics are **not branched**: the
catalog reads the same on every branch.

The catalog supports kind/status/review-status/search filters, anomaly and stale-data filters,
reordering, uniform bulk status changes, duplicate-as-draft, manual **Collect
now**, archive/restore, and delete. Collecting a fact metric refreshes every
active metric that depends on the same fact table through the shared batch path:
compatible aggregates are folded into one warehouse query instead of rerunning
the fact-table SQL once per metric. A viewer who opens a metric's edit address
lands on the metric's page instead of a disabled form. Each catalog row shows
the metric's owner as an avatar when it has one. The create/edit form
picks a **kind** and then reveals kind-specific config; a new metric starts on
**From tracked events**, and a kind card says when the project has no events or
no fact tables to build from, and is faded (still selectable) until it has. A
project that tracks no events starts a new metric on **From a fact table**
instead, or on **Custom SQL** when it has no fact tables either. The **internal name** is
filled in from the display name and sits in **Details**; **Description** and
**color** sit under **More options**. Creating a new metric opens a template gallery
first: **Start from scratch** skips it, and a **Browse templates** link on the
form brings it back. The top bar names the edited metric: **Metrics › Active
Sessions › Edit** (a fact table's editor reads **Metrics › Fact tables ›
<table> › Edit**).

- **Custom SQL** — a data source, a read-only `SELECT` or top-level `WITH ... SELECT`
  returning one value per bucket, a time column, and a collection interval.
- **From a fact table** — a reusable fact table built from a read-only `SELECT` or
  top-level `WITH ... SELECT`, an **aggregation** (`count`, `sum`, `avg`, `min`,
  `max`, `count_distinct`), the **measure column** it runs over (a **distinct
  column** for `count_distinct`), optional row filters, optional **breakdowns**,
  and an interval. Row filters can mix reusable named filters from the fact
  table, structured column/operator/value conditions, and raw SQL fragments; all
  rows are combined with `AND`. Ratio fact metrics can also use breakdowns
  when both operands use the same fact table; each breakdown row is that value's
  numerator divided by that value's denominator, so breakdown ratios do not add
  up to the top-line ratio.
- **From tracked events** — derived from already-collected event series, set
  up under **Calculate**, with no
  warehouse query of its own: a **single** event's count, a **ratio** of one event
  to another (A / B), or an event **per distinct user**. Each side names one
  event — searched across the whole catalog — or a whole **event type**, which
  counts every event of that type.

Fact and event-composition metrics have a **Preview** card, a dry run of the
definition as it stands, over the last 50 buckets; nothing is saved. A fact
metric's preview queries the warehouse; an event metric's composes the counts
already collected, on the newest scan grid those events share. After the first
**Preview** it re-runs by itself whenever the definition changes. Behind it is
`POST /projects/{slug}/metrics/series-preview` (editor or owner), whose body is
the same `fact` or `event_composition` definition a save would send.

Every row of a fact metric's filters has to be complete before it saves: a named
filter with no name picked, a condition with no column or value, or an empty SQL
fragment is flagged in place rather than dropped. `in` / `not in` conditions take
one value per chip, so a value may itself contain a comma, and the operators on
offer follow the column's type. Saved filters reload grouped by type — named
filters, then conditions, then SQL fragments. Saved SQL the form did not join
itself (a lowercase `and`, a line break, extra parentheses) reloads as one row,
exactly as stored, and an untouched condition is saved back exactly as stored.

**Changing what a metric measures deletes its history.** Any edit to the
definition — the SQL, the data source, the interval, the fact table,
aggregation, columns or filters, the events, the composition or the kind —
deletes the metric's collected values, breakdowns and anomalies when saved, and
collection starts over. The edit form compares what it would save with what is
stored, says so as soon as they differ and asks before saving. That includes a
metric saved in a shape the form cannot send back unchanged — for example a
condition operator it does not know — where the warning shows before anything
was edited. Edits to the name, description, unit, color, status or dimension
columns keep the history.

A new metric is saved with **Create metric**, or **Save as
draft** when it is not ready; a draft is not collected. A new **Custom SQL**
metric whose current query has not previewed cleanly — never previewed, edited
since, or the preview failed — asks before it is created, since collection
would most likely fail the same way. **Breakdowns** and
dimension columns sit in collapsed sections of the form. A metric carries a
reviewed mark, set with **Mark reviewed** on its page or in the catalog.

Shared fields are name, display name, description, color, unit, owner/review,
status, breakdown columns/limit, optional version/platform columns, and the
anomaly-detection toggle. With a breakdown limit, the values that stay explicit
are ranked once over each collection's whole window, so a long replay split into
chunks keeps the same values in every chunk instead of demoting a value into
**Other** part-way through the series. The ranking counts only the rows the
metric's own filter keeps (either operand's, for a ratio), not the whole fact
table. A metric is monitored only while it is **active** and
its anomaly-detection toggle is on. Turning that toggle off — or moving the
metric out of `active` — stops it being scored and closes its signal on every
surface at once: the catalog row, the metric's own detail page, the Anomalies
page and the sidebar badge, and it also stops being a candidate for alert rules,
so any alert already open on it closes at once ([PagerDuty](./alerting.md#pagerduty)
is told to resolve). Turning it back on starts without the old cooldown: an
anomaly that is still there is sent again. Anomalies already
recorded stay on the chart as history rather than being deleted. A metric is
collected only while **active**; `draft` metrics are saved but not collected,
and `archived` metrics stop collecting.

### Fact tables

**Where:** More › Quality › Metrics › **Fact tables**. A fact table is a reusable,
project-wide data definition behind fact metrics: a safe read-only `SELECT` or
top-level `WITH ... SELECT`, a timestamp column, previewed columns/types,
identifier columns, and named row-filter fragments, each written in a SQL
editor that completes the table's columns. The timestamp column is
picked in the **Columns** card and detected automatically from the previewed
column types. Preview runs the query with
a bounded sample so the form can validate and persist the available columns.

Fact metrics can reference the table's named filters, add structured
column/operator/value conditions, and add a guarded raw filter fragment; all
effective filters are combined with `AND`. Structured values retain their
column type, so numeric conditions compile as numbers rather than quoted strings.
A ratio can combine two fact
operands, including operands from different fact tables. Fact tables and metrics
are indexed by global search and are not copied into plan branches. A viewer
opening a fact table sees its definition read-only (query, timestamp column,
columns and filters as labelled values) rather than the editor.

The list shows each table's data source, timestamp column, and **Used by** —
how many metrics read it. That count includes every metric that reads the table,
so a ratio metric that uses it only as the denominator counts too. The stat
strip's **Tables in use** counts the tables at least one metric reads,
**Unused** counts the tables no metric reads, and
**Used by** links to the metrics catalog narrowed to the metrics that read that
table (`?fact_table=<id>`; API clients pass `fact_table_id` on
`GET /projects/{slug}/metrics`). A row's **⋯** menu has **Edit**, **Duplicate**
and **Delete**. In the editor, after the first **Preview** the column preview
re-runs by itself as the SQL changes, and a new table takes the next palette
color no other table uses.

A fact table that metrics still read cannot be pulled out from under them.
**Deleting** it, **unbinding its data source**, **removing or renaming a named
row filter a metric uses**, and **removing or renaming an introspected column a
metric aggregates, breaks down by, or filters on** are each refused with a
conflict naming the metrics in the way (up to ten, then a count of the rest).
Every metric that references the table counts, whatever its status — a `draft`
or `archived` metric hits the same dangling reference the moment it collects
again — and so does a ratio operand, whose reference lives inside another
metric's config rather than in a column of its own. Change or delete those
metrics first.

The column refusal is the one you are most likely to meet by accident: it fires
on the ordinary re-preview-and-save flow, when you edit the SQL so it stops
projecting a column and save the freshly previewed column list over the old one.
A single save that prunes several used filters — or several used columns — is
refused once, naming every blocked name, so there is no need to iterate one
round trip per name. Refusals across categories are still reported one category
at a time: filters first, then columns, then the unbind.

Adding a column or a filter is unaffected. Dropping one is not, and neither is
the unbind case below — which matters if you drive the API directly. The unbind
refusal is decided by the `data_source_id` **in the request**, not by comparing
it with the stored one, so a client that resubmits the whole object with
`data_source_id: null` is refused even when the table already has no data source
bound. That is exactly the state a *deleted* data source leaves behind — the
fact table survives and its `data_source_id` is set to `NULL` — so the refusal
lands on the edits made to repair such a table, and names metrics that are
already failing for the unrelated reason that there is no source to read. Send a
real `data_source_id` in the same request to get the edit through. The editor on
this page never trips this: it refuses to save at all without a data source
selected.

**Which data sources a fact table may bind.** The same rule `sql`-kind metrics
use: a source is available to this project unless it is identifiably another
project's — that is, its owning project is a different one, or it is a shared
(unowned) source that some other project scans and this one does not. A shared
source **no** project scans is available everywhere. Anything else is refused
with `404 Data source is not available in this project.`, the same sentence on
the save and on the preview. See
[Security → Roles and access control](../run/security.md#roles-and-access-control-rbac).

### Metric detail

**Where:** open a metric from the catalog. The drilldown **reuses the monitoring
detail tabs** (Volume with the latest signal, Heatmap, Distribution, Breakdowns)
for the metric's own scope, so a metric reads like any other monitored series.
The header offers **Activate** on a draft, **Recompute** for a fact-table metric
(it refreshes every active metric on that fact table) and **Collect now** for
the other kinds, **Edit**, and a
**⋯** menu with **Create alert…** (the rule form, already scoped to this
metric) and **Delete metric…**. A metric with no description shows an **Add a
description…** link to the editor. With no values yet the chart says why: a
draft "is a draft and isn't collected"; a fact-table or SQL metric reads "No
values yet — compute now or wait for the next scheduled run".
Its definition card links fact-backed operands to their fact tables, shows the
next scheduled collection (or an explicit due state; *Not collected while
draft* for a draft, and a **Set a schedule** link to the editor for an active
metric with no interval), and exposes
the generated primary collection SQL in a collapsed, read-only editor. This is
the same time-windowed, multi-aggregate statement shape the collector executes
for all compatible dependent metrics on that fact table and interval; separate
breakdown scans are not included in this preview.
The schedule advances after a successful empty collection as well as one that
writes values, so an empty source window still has a concrete next update.
Count-shaped metrics (counts/sums) and fractional metrics (ratios, averages, SQL
values) are scored differently so a ratio that naturally sits below 1 isn't
constantly flagged — see [How anomaly detection works](./anomaly-detection.md).

### Anomaly signals

A signal is emitted when the latest bucket for a scope deviates from its
baseline. Signals appear on Home, as row badges in the events list, in the activity
feed, and on the monitoring detail. Tuning lives at the project **Detection
settings** (route `/p/<slug>/settings/monitoring`): toggle anomaly detection,
choose the scopes to watch (project total / event types / events / metrics), and set the
baseline window (buckets), minimum history (buckets), sigma threshold, minimum
expected count, the open signal window (hours, 1–720, default 24) and the
ingestion-settling allowance (minutes, 0–1440, default 120). Scans
honor these settings. The last two are refused when they collide — the settling
allowance must stay strictly below the open signal window, or every signal would
be stale before it could be scored and the Anomalies page would read zero while
alerts kept firing (see [Detection
latency](./anomaly-detection.md#detection-latency)). The same page lists **Scope overrides** — the scopes that
marking an alert a **false positive** has permanently tightened, each showing the
scan, the sigma threshold and minimum expected count now in force for that scope
alone, and how many false positives produced them. **Remove** puts a scope back
on the project settings; the project settings themselves are never changed by
that feedback. Detection settings only decide what gets **flagged** —
they never notify anyone by themselves. Notification delivery is a separate,
fully available layer: route the resulting signals to Slack, Telegram, a webhook,
email, Jira, Linear, PagerDuty, or Microsoft Teams under **Alerts** (see
[Alerting rules](./alerting.md)).

### Anomalies

**Where:** More › Quality › Anomalies (route `/p/<slug>/anomalies`). A standalone,
cross-event list of every open monitoring signal, biggest first by
**relative effect** (`relative_effect`, with `|z|` only breaking ties) — the same
order Home's **Changed sharply** bucket and the top-bar bell use, so a quiet
scope with an inflated z-score does not lead the list. A rollup shows open-signal,
spike, and drop counts. The list has four columns: **Anomaly** (spike/drop
direction and scope — project total / event type / event / metric), **Change**
(the % change from expected with **Minor** / **Significant** / **Major** beside
it; the z-score is on hover), **Actual / expected** (in the metric's unit when
the signal carries one), and **When** — the absolute start of the bucket it
fired in, and under it when the detector found it ("found 16m ago"). On a daily
or weekly scan that start can be days before the detection itself. On a phone
each row folds onto two lines. Each row is a link to the monitoring detail for
that scope, so it can be opened in a new tab. The scan filter and **Show changes**
are dropdowns in the filter bar. When a series drops all the way to zero, the
Change column reads **dropped to zero** instead of a percentage. A project where
no monitoring scan has collected yet shows **Monitoring isn’t running yet**
rather than an empty list, with one way forward: **Go to Scans**, or, when the
project has no data source, **Connect a data source** for an owner (anyone else
is told an owner has to connect one first). Detection settings stays in the
page header, and the stat strip is hidden while nothing is open. A scope that
dropped to zero and has not emitted since stays on this list for as long as it is
down, rather than ageing out of the open-signal window after a day — the outage
is announced once, so tripl re-checks whether it is still down instead of judging
it by the age of that one announcement (see
[An event that goes silent is reported once](./anomaly-detection.md#an-event-that-goes-silent-is-reported-once)).
That covers a scope which had volume to lose. A scope whose expectation was
itself zero is not held open: nothing was lost, so it ages out normally, and the
open-signal rollup at the top of this page cannot accumulate zero-versus-zero
rows forever — and no new ones arrive, because the detector no longer reports a
bucket that had neither an expectation nor any traffic. Those rows sit below the
default **Show changes: Significant** filter, so what this changes is the rollup's
count rather than the list under it.
When one incident trips several scopes on the same bucket,
the child rows (event type / event) are still shown and tagged `within total
spike` or `within total drop`, following the direction, rather than folded into
the project-total row. The **Show changes** filter
(All / **Significant (≥50%)** / **Major (≥100%)**, defaulting to **Significant**)
trims the list by relative effect (`|actual − expected| / max(expected, 1)`). A **scan filter** sits
beside it whenever signals come from more than one scan, with a count on each
option, so a large legacy scan cannot bury a smaller live one purely by watching
more events; catalog metrics are project-wide rather than scan-bound and get
their own option. Both filters narrow the list already in memory — no extra
request — and the counts on the scan options are taken from the whole stream, so
raising the magnitude cannot make the option you are standing on disappear.
**Both are in the page URL.** The **Show changes** filter is
`?level=<all|significant|major>`, and the default (**Significant**) writes no
parameter; a level the page does not recognize degrades to that default. The
scan filter is `?scan=<scan_config_id>`: it opens the page already
narrowed to that scan, and picking an option writes the parameter back (choosing
**All scans** removes it), so a narrowed view can be shared or bookmarked, and
opening a signal to investigate it and pressing Back returns the filters you
were using rather than resetting them. This
is where a scan run's **Signals added** counter links to. A scan with nothing
open right now keeps its selection and says *No open signals from &lt;scan&gt;* —
a signal closes once the metric comes back to normal, so an older run's link
lands here — with **Show all scans** one click away. Only an id this project does
not have — a deleted scan, a stale bookmark, a hand-edited URL — degrades to
**All scans** and shows the full list. Neither case ever swaps a different
scan's anomalies in for the one you asked for. The
sidebar and top-bar badge, Home **Significant signals** stat, and this page all
report the **same** number — open signals without a verdict across every scope
that clear the Significant threshold — so the badge agrees with the list rather
than reading lower. Sensitivity is tuned in **Detection settings** (see
[How anomaly detection works](./anomaly-detection.md)).

**Verdicts.** Each row's **⋯** menu, and the signal card at the top of a
drilldown, set a verdict on the signal: **Expected** (with a reason —
**campaign**, **release**, **seasonality** or **other**), **Tracking bug**,
**False positive** or **Real issue**, each with an optional note. The row shows
its verdict label, with the note on hover; the drilldown's signal card adds who
set it and when. Viewers see verdicts; editors set and clear them.

- **Expected** documents the cause. It writes an *Expected* annotation on the
  chart at that bucket and hides that one signal; it does not suppress later
  buckets of the same scope.
- **Tracking bug** — once an **event** signal carries it, the menu offers
  **Open a comment on the event**, which opens the event's discussion with a
  prefilled comment.
- **False positive** tunes detection on that scope exactly like marking an
  incident a false positive (see
  [False positives self-tune the thresholds](./anomaly-detection.md#false-positives-self-tune-the-thresholds)).
- **Real issue** records that the move is real.

Under the stat strip, one muted line summarises the verdicts given on the last
30 days of signals: how many, how many were real issues and false positives,
and the detector's **precision** (real issues out of real issues plus false
positives; "n/a" until one of the two exists). **By scope** opens a table of the
same counts per scope, worst first, each linking to its drilldown. The line is
hidden until someone has given a verdict. It counts verdicts stored on the
signals themselves; see
[Verdict precision and the labelled export](./anomaly-detection.md#verdict-precision)
for what is and is not counted, and for the export.

A routed signal's Anomalies row carries an **Incident** link; on the drilldown's
signal card it shows the incident's status, and a signal that was not routed
reads **Not routed** there. For a routed signal the
**incident is the source of truth**: a verdict set on the signal changes the
incident (false positive → `false_positive`; real issue or tracking bug →
`acknowledged`; expected → `resolved`), and an incident status changed in the
Inbox is what the signal shows. Clearing the verdict on a routed signal reopens
its incident, so the UI asks for confirmation first. An Inbox action that moves
the incident to a status a stored verdict no longer agrees with drops that
verdict. A verdict set before the signal was routed carries over, and the new
incident's status is left as it is. See
[When the signal belongs to an incident](./anomaly-detection.md#verdict-and-incident).

The page opens on the **Needs verdict** filter, which lists only signals
without a verdict. The filter runs in the browser over the same signal list the
page already loaded and lives in the URL: the default adds nothing,
`?verdict=all` shows every signal, and `?verdict=<kind>` (for example
`?verdict=tracking_bug`) shows one verdict. The API offers the same cut
separately, as `GET /projects/{slug}/anomalies/signals?needs_verdict=true`.
Counts apply the same **Significant** gate as the badge, so the filter and the
badge agree. Acknowledging a signal is not a verdict, so an acknowledged signal
stays in this view and in the badge. A verdict is recorded in the audit log as
`signal.verdict`, and one on an event signal also appears in that event's
history on its drilldown (not in the top-bar Activity feed).

### Chart annotations

The **annotations** layer on the monitoring Volume tab lets you mark a deploy or
release at a bucket time with a label, optional description, and color; scoped to
the chart and deletable.

Every annotation carries a **source**, and two of the three are written by
something other than a person at the chart:

| Source | Who creates it | How it draws |
|--------|----------------|--------------|
| `manual` | Someone using the annotation form on a chart (or **Annotate** on a signal). | As before: the color it was given. |
| `release` | The metrics worker, automatically, when a new app version goes live. | Muted, with a tag icon. |
| `api` | A deploy pipeline, through `POST /projects/{slug}/annotations` or [`tripl annotate`](../run/cli.md#tripl-annotate). | Muted, with a rocket icon. |

**Automatic release markers.** When a scan has an **app-version column**, the
metrics worker draws one project-level marker, labelled **Release *version***,
the first time a version becomes **active** — the same maturity gate
[release regression](./anomaly-detection.md#release-regression) uses: at least
5% of total traffic by default (the scan's own minimum share, if set) for two
consecutive buckets, with a minimum release volume behind it. The marker sits on
the bucket where the version became active, not on the first stray event from a
tester's device. Three consequences:

- A scan with no app-version column never creates one.
- The **first** version the scan sees gets no marker, and neither does one that
  was already live when the scan started looking: there is no earlier release
  for it to be a change from, and its activation bucket is not when it shipped.
  Markers start with the next release to activate after it.
- There is **one marker per release label per project**, ever. Re-running a scan
  or replaying a period does not draw it again, and prerelease builds excluded
  from the gate never get one.

**Pipeline markers** (`api`) carry an optional **link** — the release notes or
the pull request — and the tooltip opens it in a new tab. The same label posted
again within 24 hours returns the existing marker instead of drawing a second
one, so a retried deploy job is harmless. Only `api` and `release` markers are
de-duplicated (`release` permanently, one per label per project); `manual`
annotations never are — every one you add from the form is created, even with a
label you used a minute ago. See the
[Agent API guide](../integrate/agent-api-guide.md#chart-annotations) for the
request and a GitHub Actions example.

**Show releases.** A **Show releases** toggle appears under a chart only while
that chart currently shows at least one `release` or `api` marker. Turning it
off hides the `release` and `api` markers on every monitoring (Volume tab) chart
in the project and leaves
your `manual` annotations exactly where they were. It is remembered per user,
in this browser, and starts on.

**The Expected windows page.** More › Quality › **Expected windows** lists every annotation in the
project in one place, newest first, with the series each one is on (linking to
its chart) or *project-wide*, and a filter by source (manual, releases, API).
Expected windows are listed above them. Editors and owners can delete either from
here. The page prints a window's times in your local time with the UTC offset,
and a holiday as its UTC day (*Oct 3, 2026, all day UTC*).

### Expected windows {#planned-events}

An **expected window** (a planned event in the API) names a window in which you
expect a series to move — a campaign, a sale, a holiday, a maintenance window —
so the move is not reported as news. The **Expected windows** card under a
monitoring chart (the Volume tab, or Value for a metric) creates one for the
chart in view: **New expected window** opens the form (a label, a start and an end in your local time, and what
it expects (**a rise**, **a drop**, or **either**)). **Starts** and **Ends** each
open one picker, a calendar with the time under it (**Now** fills in the
current minute). The card lists the windows from the start of the chart's range
on, upcoming ones included, so next month's sale stays in view after you add it;
the chart shades a window once its buckets exist.

An anomaly whose bucket falls inside `[start, end)`, whose direction matches,
and whose series is the window's (or any series, for a project-wide window) is
still detected, stored and drawn, but it is marked *planned*:

- the chart shades the window, draws the anomaly's marker in a muted ink, and
  its tooltip reads **Expected window: *label* · Expected rise**;
- it raises **no alert**, no notification, no open signal on the Anomalies page
  and no badge count, and an alert rule's replay does not count it.

A sale that brings a *drop* is still news when the window expects a rise. Where
two windows overlap, the one that started first claims the anomaly. Adding,
editing or deleting a window re-marks the stored anomalies at once; deleting it
makes the anomalies inside it ordinary signals again. Every change is recorded
in the audit log (`planned_event.create`, `.update`, `.delete`). While anomaly
detection is running for the project, saving a window or the holiday calendar,
deleting a metric or running **Reset anomalies** waits up to five seconds and
then answers `409` without changing anything; try again when the run is over.

Through the API: `GET`/`POST /projects/{slug}/planned-events` and
`PATCH`/`DELETE /projects/{slug}/planned-events/{planned_event_id}` (editors and
owners write; a `tk_w_` key bound to the project may too). The scope pairs like a
chart annotation's: `scope_type` and `scope_ref` both set, or both null for the
whole project. The [demo project](./demo-workspace.md) seeds one, *Spring promo
(planned)*, around the best recent day of *Revenue (completed)*.

**Preview impact.** Detection settings › **Preview impact** (editors and owners)
scores the last 1, 2 or 4 weeks once, as of now, under the saved detector settings and
again under the unsaved values on the Detection card above it, and lists the signals that appear or
disappear. It saves nothing, writes nothing to the detection tables and sends no alerts,
and it is not a count of alerts that were sent. One preview runs at a time per instance
(others queue), within a 15-minute budget; a run that ends early is marked partial with
the number of series scored. Disappearing signals are tallied by verdict. A result turns
stale when the settings change after it ran. See
[Preview the impact of a change](./anomaly-detection.md#preview-impact); through the API,
see the [Agent API guide](../integrate/agent-api-guide.md#previewing-detector-settings).

**Holiday calendar.** Detection settings › **Holiday calendar** takes a country,
and its public holidays become project-wide expected windows that expect either
direction — one UTC day each, for last year, this year and next, rolled into the
new year by a nightly job. They come from the
[`holidays`](https://pypi.org/project/holidays/) package, under their English
names, and are listed with a **Holiday** chip. The calendar owns them: they
cannot be edited or deleted one by one (`PATCH`/`DELETE` answers `409`), and
choosing **None** removes them all. Through the API, `holiday_country` (an
ISO 3166-1 alpha-2 code, or null) on `PATCH /projects/{slug}/anomaly-settings`;
`GET /projects/{slug}/anomaly-settings/holiday-countries` lists the codes it
accepts. Expected windows carry `source`: `manual` or `holiday`.

**Suggested recurring windows.** When signals on one series at the same hour of
the same weekday (UTC) are marked *expected* in three different weeks within the
last eight, the Expected windows page suggests the move is a schedule: **Plan next
4** creates the next four one-hour windows at that slot as expected windows on the
series, labelled with the newest verdict's note and expecting the direction the
anomalies moved in (either, if they moved both ways). A suggestion drops out
once an expected window — on the series or project-wide — covers its next slot.
The page shows each slot in your local time with its offset (for example
*Every Monday at 11:00 AM (UTC+2)*), the same clock as the expected windows
listed under it; the description stored on the windows it creates names the
slot in UTC.
Editors and owners see them; through the API,
`GET /projects/{slug}/planned-events/suggestions`, and accepting one is creating
its `windows` with `POST /projects/{slug}/planned-events`.

### Alerting

**Where:** Alerts (Inbox, Rules, Destinations, Delivery log). Destination channels:
**Slack**, **Microsoft Teams**, **Telegram**, **PagerDuty**, **Email**,
**Webhook**, **Jira**, **Linear** (see the
[destination table](./alerting.md#destinations)). Routing
rules carry a **cooldown** (minutes); an optional **Scan** binding
(`scan_config_id`, default **All scans**) that narrows a rule to one scan
configuration — metric-scope anomalies are project-wide and are never delivered
by a scan-bound rule, and deleting a scan unbinds and disables the rules bound to
it rather than widening or deleting them; filters on `event_type` / `event` /
`direction` with operators `=`, `!=`, `IN`, `NOT IN`; thresholds for minimum
percent delta, minimum absolute delta, and minimum expected count; an **include
property value drift** opt-in alongside schema, distribution, and release drift;
and message and items templates with properties such as `${channel}`,
`${destination_name}`, `${rule_name}`, `${scan_name}`, `${scope_label}`,
`${matched_count}`, and `${items_text}`. Metric-scope anomalies are also safe-off
and are enabled by the rule editor's **Metrics** box (`include_metrics`). A rule can be
**simulated/replayed** over the last N days (default 7), optionally overriding
the saved cooldown, minimum percent delta and minimum expected count, plus the
detector's sigma threshold — a project **Detection settings** value rather than a
rule field, accepted only above `0` and up to `10`. Every override applies to
that one run and is written back nowhere. The **Inbox** is one row per incident — keyed by *(scan, rule,
scope, direction)*, or by *(rule, scope, direction)* for a catalog metric, which
is measured once for the whole project, names no scan, and so gets one shared
incident whose acknowledgement holds for every scan — with six actions:
**acknowledge**, **resolve**, **mute**
(**1h / 24h / 7d / indefinitely**), **reopen**, **false positive**, and a
standalone **note**. Acknowledge, resolve, mute and false positive all stop
further deliveries for that incident; only a mute outlives the incident, and only
a false positive changes detection. See
[Silencing an incident](./alerting.md#silencing-an-incident). Incidents also
carry a **checkbox**, and a selection raises an **N selected** bar offering
**acknowledge**, **resolve**, **reopen**, **note** and **mute** (the same 1h /
24h / 7d / indefinitely) — the same levers applied N times, not new ones.
**False positive is not offered in bulk** and the API refuses it with a **422**:
direction is part of the incident key, so a scope's spike and its drop are two
rows, and marking both would ratchet that scope's thresholds twice for one
decision. A bulk note is **copied** into each incident rather than shared, a
bulk mute confirms first, the selection is capped at **200**, and the action
applies to the whole selection or to none of it.
`POST /api/v1/projects/{slug}/alert-inbox/bulk-actions` (editor role) takes
`correlation_group_ids` plus the single route's action fields and returns the
rebuilt cards, a **batch id** and `overrides_written` (always `null`); each
affected incident gets its own audit-log row under that shared batch id. See
[Acting on several incidents at once](./alerting.md#bulk-actions). **Owner
routing:** a rule with `notify_owners` on also emails, after its own delivery
is sent, the owners of the matched items — event-type owners on `main` for event
and event-type scopes and for other signals about an event or event type (drift,
release regression, lifecycle), the metric's owner for a catalog metric, nobody
for project total or source freshness. Owners who cannot see the project or
have no email are neither notified nor listed; when email is unavailable (no
SMTP or Default From, or a demo project) owners are recorded as skipped, never
failing the delivery. One email goes out per rule delivery, so a digest batching
two rules can mean two emails. Each delivery's detail lists its **owner
notifications** (sent / failed / skipped / pending — pending being a short
in-progress claim, reclaimed after 15 minutes); a retried delivery re-attempts
skipped and failed owners. Incident cards and the drilldown **Signal** card show
**Event type owners: @…** (a catalog metric's: **Owner: @…**) and, for editors, an **Email owners now** button for a one-off email
(on a routed signal the button is on its incident card), which also reaches the
owners of a signal no rule routed; it notifies at most 20 owners and skips an
owner notified by hand in the last 10 minutes. See
[Notifying owners](./alerting.md#owner-notifications). **Incident
summary:** with AI on and outside demo projects, each incident card has a
collapsed **Summary** (open by default on the monitoring page of a signal
routed into an incident). It shows at most six sentences (what broke, cause,
release, history, discussion), each citing numbered **Sources**. Sources come
from up to 20 facts that tripl gathers itself, and every source links to its
page when it has one. A cause sentence (or any sentence claiming a cause) that
cites no attribution, release, past verdict, note or comment is dropped, and
every other sentence may cite only the kinds of fact its part covers. If none is left, a fixed *The cause is unknown...*
line is shown instead. The summary is cached per incident against a hash of
its facts: reading it never calls the model, and a change to the facts marks
it stale and generates it once again. Editors can **Regenerate** it. A failed
generation keeps the previous summary. Sensitive field values and drift
sample values are never sent to the model. See
[The incident summary](./alerting.md#incident-summary). The **Delivery
log** lists deliveries filterable by status (pending / sent / failed) with retry
on failures, plus channel, destination, rule, and **scan**. That third section's
`?section=` key is still `audit` — the label changed, the link did not, and it is
not the project-wide **More › Admin › Audit log** below.

The scan filter is deep-linkable the same way Anomalies' is:
`/p/<slug>/alerting?scan=<scan_config_id>` opens the delivery log already
narrowed to one scan, which is where a scan run's **Alerts queued** counter
links. As on Anomalies, an id this project does not have degrades to **All**
once the scan list resolves, so a link to a since-deleted scan shows the full
delivery log rather than a permanently empty one.

---

## Govern

### Reconciliation

**Where:** Reconciliation, one of the sidebar's main pages. **Data match** shows
the share of planned events actually seen in your data over a fixed 14-day window (named by the
"Last 14 days" label on the panel). The per-day bars sit on a fixed 0–100% scale;
a day with no data is drawn as an empty dashed outline rather than as 0%, and a
match that never changes is stated in words ("Stable in every hour with
data over the last 14 days") instead of as a flat line. A project where no scan
has run yet shows **Nothing to reconcile yet** with a **Go to Scans** button
instead of empty panels; once a scan has run, the panels (and the undocumented events inbox's
Accepted / Dismissed tabs) stay even when nothing was read in the window. In the **Undocumented events** inbox each row's
**Accept** is an outline button, and the bulk accept is the one primary action. Screen readers get a summary (lowest, highest,
latest, days without data) and a per-day table. An info button (reachable by keyboard and touch) beside **occurrences matched**
spells out that it measures data match — not the Coverage page's plan coverage — so the two
governance numbers are not read as contradictory. The **Undocumented events** inbox (the API's shadow events; tabs: `new` / `accepted` /
`dismissed`) lists events seen in data but missing from the plan — the ones a
metrics collection finds that no catalog event answers to, which is every new
event of a scan set to
[send them to the reconciliation inbox](#new-events-catalog-or-inbox) — **Accept**
creates the event on the active branch (you pick an event type when none is
inferred), or **Dismiss** it. **Accept** first checks the candidate: when it
looks like an event already in the plan, a dialog *Accept a possible
duplicate?* lists the matches with **Open** links, and **Accept anyway** goes
ahead. A candidate whose identity an event on `main` already holds — a
scheduled catalog sync auto-created the event, or someone added it by hand — is
not offered: the next collection resolves it as accepted and links it to that
event, with nobody recorded as resolving it — the **Accepted** tab marks such a
row *auto-resolved: the plan already has this event* (`auto_resolved` on the
candidate). **Accept** on such a row (an open inbox from before) links it the
same way and creates nothing, and says so: *Linked to the event the plan already
has; nothing was created* (`linked: true` in the response, and on each row of a
bulk accept). On a working branch it links to `main`'s event, the one the
collection matches traffic against; when only the branch has an event with the
identity, the accept is refused — merge the branch, and the next collection
links the candidate itself. When the event holding the identity is archived, it
is refused with *An archived event already has this source identity; restore it
instead*. Two people resolving one row at once cannot both win: the second gets
*Candidate was resolved by another request*, and a collection's own resolving
never overrides a person's. The inbox loads 50 rows at a time and says how
many it is showing ("Showing 50 of 812"); **Show 50 more** loads the next page. The `new` tab carries the count of new events. Tick rows
(or the select-all box) to **Accept** or **Dismiss** them in bulk. A row's
**Show N samples** opens up to five rows the last collection saw for that
identity, each as its column/value pairs, so you can see what the event looks
like before accepting it (`sample_properties` on each candidate; empty until a
collection has observed it). A bulk action
is one request (`POST …/reconciliation/shadow-events/batch`), and each row
succeeds or fails on its own: a refused row shows the reason on the row and the
others still go through. Bulk accept only takes rows that already have an event
type, and rows without one are accepted individually. A scan reads `main`'s plan, so the event type it
inferred is `main`'s; accepting on a working branch writes the branch's own copy
of that type, matched by name. If the branch deleted the type, the accept is
refused and says so — accept on `main`, or pick a type the branch still has.
An accepted event carries the identity the scan observed and **no field
values**: nothing in the inbox could have supplied them. Its required fields
therefore open empty until somebody fills them in, which is the honest state —
the scan has seen the event, the plan has not been written yet. In a scan grouped by an event name column one
generated identity can turn up under more than one event type, and such an
identity is a single inbox row carrying the combined volume across those types,
attributed to the event type that contributed most of it. That happens because
the identity is built from the row's own column values and the event name column
is normally reserved out of that set, so two types collide whenever the values
the name *is* built from coincide. Naming the **Event name column** in the
**Event name format** is the one route that puts the type into the identity (see
[What the scan form asks](#what-the-scan-form-asks)), and it usually separates
them — but it is not a guarantee, because an event group rule that rewrites both
names to one folds them back together anyway.
**Missing events** (the API's dead events: in plan, no data in the last
30 days) can be selected and archived. An implemented event that has never sent
data counts only once it has been in the plan for 30 days, so a new event is not
missing before it has had a chance to ship; the weekly plan digest's "Missing
events (implemented or live, no data)" line counts the same events. Archiving asks for confirmation with the
count and reports how many events it archived. Missing events are computed on the
project's `main` branch and archiving writes to `main`, so on a working branch
the panel is labelled "main branch" and does not offer **Archive** — switch to
`main` to archive. Long lists show 50 rows at a time, with the same **Show N more**. Accepting or archiving
refreshes Coverage, the event lists and the data match straight away.

A search box above both panels narrows the undocumented and the missing lists by
event name across the whole list (the inbox searches on the server). When the missing events span more than
one event type, **Group by event type** sorts them under a heading per type.

**Archiving puts an event away for good.** An archived event is inert: scans stop
refreshing its field values, group rules can neither rewrite nor delete it, and
its warehouse volume leaves data match on *both* sides — it counts as neither
matched nor unmatched. So archiving a busy event does not move the percentage,
and the archived identity never comes back through the undocumented events inbox as an
"unmapped event". If an archived event is still arriving, the scan run says so:
its **run summary** reports how many archived identities were seen and how many
rows they carried, deliberately kept off the data-match percentage rather than
folded into it. Its volume also still appears in the event type's volume series.

**One event for a family of legacy names.** A legacy event whose name varies in
its tail — `profile_click_boat`, `profile_click_kite`, `profile_click_fish` — is
one concept in the plan and many identities in the warehouse. Two things look
like they should join them up, and neither does:

- **Scan identity is derived, never authored.** The server stamps it from the
  governing scan rule. There is no box to type a second name into, so leaving one
  "empty" is not a choice you have.
- **A `${property}` in a name-forming field is stored literally.** The event form
  validates the token and offers its documented values, but the naming rule
  substitutes `{column}` only — so `profile_click_${forecast_profile}` becomes an
  identity that matches nothing at all. The form now says so next to the field.

What does join them up is an **event group rule**, under
Settings › Scans › *Event names and grouping*:

| Field | Pattern | Group name |
| --- | --- | --- |
| `__event_name` | `^profile_click_` | `profile_click` |

The rule rewrites the derived name before the plan is matched, so every future
scan files the whole family under one event. A scan never touches the events the
catalog already holds, and neither does saving a rule: to fold those into the
survivor, run **Apply event groups** on the scan. It carries over everything
listed below.

Rules are tried in order and the first match wins, so put specific rules above a
broad one such as `.*`. An event that already carries a rule's group name is
never folded into another rule's group.

**Apply event groups** acts on the **main plan only**. Events on an open working
branch are left exactly as their author left them: the branch's own copies are
not folded, and merging the branch does not apply the rule to what it brings in
either. Run **Apply event groups** again after the merge to fold those.

`__event_name` is always the derived identity. `event_name` normally means the
same thing — but when the warehouse itself has a column called `event_name`, a
rule on `event_name` matches that column's raw value, and the identity
pseudo-field fills in only where no such column exists. Rules read every column
of the row, not just the ones that became event fields: the reserved role
columns (event type, app version, platform) and the rule columns themselves are
all matchable, and none of them becomes an event field. The one column a rule
cannot match on is the **Time column**.

**What a group merge carries over.** When **Apply event groups** folds several
events into one, the survivor inherits the settings that pointed at the events it absorbed,
so a merge does not quietly undo work you did:

- **detector sensitivity.** A scope you tuned by marking false positives keeps
  its threshold. Where both events were tuned, the stricter setting on each knob
  wins and the false-positive counts add up — the ratchet only ever tightens, so
  a merge can never loosen it.
- **alert rule filters.** A rule that names the event goes on naming the
  survivor, in both directions: an *is* filter keeps covering that traffic and an
  *is not* filter keeps excluding it.
- **chart annotations.** An event-scoped marker moves to the survivor's chart.
  Its text is left exactly as written — only where it is drawn changes.
- **open implementation tickets.** The survivor is still flipped to *implemented*
  when the ticket closes. A closed ticket is left alone; it records what shipped.
- **metric operands.** An event-composition metric follows the survivor, and so
  does the volume, since the merge already sums the series onto it. The one
  exception is a **ratio** whose numerator and denominator both end up on the
  same event: that would compute a flat 1.0 forever, so the metric is marked
  failed instead, naming the events involved so it can be redefined.
- **lifecycle status.** The survivor keeps the furthest-along status of the
  events it absorbs, but only along the `draft` → `in_review` → `ready_for_dev`
  → `implemented` → `live` progression. Retirement is never inferred in either
  direction: folding a `deprecated` member into a live group does not retire the
  group, and folding a live member into a group you deprecated does not
  un-retire it. Where the merge has to create the group event itself, the new
  group event always starts at `in_review` — the same place every event a scan
  mints starts — whatever status the member it was minted from carried, and
  neither the sunset date nor **Replaced by** is carried across. Its members
  then fold in exactly as above, so anything further along still lifts it. What
  that fixed starting point settles is the two cases the fold cannot reach: a
  group minted from a `deprecated` or `archived` member is never born retired
  with no sunset date, and a group whose members are **all `draft`** arrives in
  the review queue rather than as another draft — folding `draft` into
  `in_review` leaves `in_review` standing, so the group is one you are asked to
  look at even though nothing it absorbed had been.

Property data moves too — see
[Properties and templates](./variables-and-templates.md#when-apply-event-groups-folds-events).

**What deleting an event clears.** A merge has a survivor to move things onto; a
delete does not, so the same references are removed instead. Deleting an event —
on its own, in bulk, or by deleting its event type — clears its stored
anomalies, its tuned detector sensitivity, and its event-scoped chart markers,
and drops it from any open implementation ticket. Deleting an event type clears
the same rows kept for the type itself: its anomalies, tuned sensitivity and
chart markers, and the alert filters that name it.

Two consequences are worth knowing before you delete rather than archive:

- **an alert rule that named only that event is switched off.** Its filter row
  goes, and rather than leave the rule pointing at nothing — which would quietly
  widen it to everything its destination watches — the rule is disabled. It
  keeps its name, thresholds and templates, and the Alerts page shows it off
  rather than silently re-aimed. A rule that *excluded* the event stays enabled:
  "exclude these three" genuinely becomes "exclude nothing" once they are gone.
- **the event's anomalies are deleted, not orphaned.** Until this changed they
  outlived the event and, having no event to be filtered on, matched every alert
  rule — so deleting an event could start alerts that archiving it would have
  stopped.

**Archiving remains the non-destructive option**: an archived event keeps all of
this and simply goes quiet.

### Duplicates {#duplicates}

**Where:** More › Quality › Duplicates (route `/p/:slug/duplicates`), next to
Reconciliation. It lists clusters of likely duplicate events on the current
branch: events that are `live`, `implemented` or `ready_for_dev`, compared only
within their own event type and grouped when pairs score at or above the
duplicate threshold (0.88). Each cluster is headed *N events · 93% alike* (its
strongest pair) and shows its events with their status and 7-day volume. The
page proposes the event to keep (most volume, then most advanced status); the
**Keep** radio button picks another. Clusters load 25 at a time and **Load
more** fetches the next ones.

For each event other than the kept one, the **Open** link and an actions menu (the three-dot button) hold:

- **Open** the event (a link beside the menu).
- **Set successor & deprecate**: the "merge" action. After a confirmation it
  sets that event to `deprecated` with the kept event as **Replaced by**,
  through the ordinary event edit, so branch rules, the
  [dependency warnings](#dependencies-and-impact) and the event history apply
  as for any deprecation. No volume moves and nothing is re-pointed; see
  [Retiring an event](#retiring-an-event).
- **Not a duplicate**: dismisses the pair of that event and the kept one, for
  the project on every branch.
- **None are duplicates**: the same for every pair in the cluster, from its
  header. Clusters after the first three start folded.

Viewers see the list; setting a successor and dismissing need an editor. How
pairs are scored is in [Duplicates & naming](./duplicates-and-naming.md).
Behind it are `GET /projects/{slug}/duplicates` and
`POST /projects/{slug}/duplicates/dismiss` (one pair) and
`POST /projects/{slug}/duplicates/dismiss-cluster` (every pair of a cluster).

### Health score {#health-score}

**Where:** a **Health** column (toggle it in the Columns menu) and a **Least
healthy first** sort on Events; a health card with the breakdown on an
event's edit page and on its monitoring detail page; a **Health** column in
More › Plan › Event types and a summary on each event type's page; and the **Plan
health** panel on Home. All of them on the main plan only.

**What:** every event of the **main** plan that is not `archived` gets a health
score from 0 to 100, built from six components. The catalog shows it as a badge
(with a **Least healthy first** sort), the event page and the monitoring detail
show the breakdown, event types show the mean of their events, and Home
has a **Plan health** panel with the trend. Working branches have no score: the
facts it reads (metrics, drifts, lifecycle findings) exist only for main rows, so
the badge and the sort are hidden there and `order_by=health` on a branch answers
400.

The weights are fixed (not configurable per project in v1):

| Component | Weight | Value |
| --- | --- | --- |
| Implemented & seen | 25 | `implemented`/`live`: 1 if seen in the last 7 days, 0.5 within 30 days, 0 if never or older. `deprecated`: 0 with an open *sunset overdue* finding, 0.5 with *successor silent*, otherwise 1. |
| Contract | 20 | Share of the event type's contract rules (required, enum, regex, range) without an active violation drift. |
| Drifts | 15 | 1 − 0.25 per open drift: schema drifts (new, missing or changed field), value drifts on the event, property drifts on the event (a new property or a missing required one; a type change is about a property, not an event, and is not charged), and fields with a significant distribution drift in the last 7 days. |
| Signals | 15 | 1 − 0.5 per open, significant event signal that has no verdict yet. |
| Freshness | 10 | Worst freshness of the scans covering the event: fresh 1, late 0.5, overdue 0. |
| Documentation | 15 | 0.5 for a description, 0.5 for an owner (on the event or its event type). |

A component that does not apply is **excluded** and the remaining weights are
renormalized over what is left, so an event is never marked down for something
it cannot have:

- planned events (`draft`, `in_review`, `ready_for_dev`) are scored on
  documentation only (*Not implemented yet*);
- an event type with no contract rules excludes Contract;
- an event no scan covers excludes Contract, Drifts, Signals and Freshness
  (contract violations are found only by a scan; a scan covers
  an event when it wrote volume for it in the last 30 days or is bound to its
  event type);
- Signals is excluded when anomaly detection is off for the project or its
  **Events** scope is unchecked in **Detection settings**;
- Signals and Freshness are excluded when no covering scan runs on a schedule.

The breakdown lists each component with its weight, its effective weight after
renormalization, its value, the points it contributes and a one-line reason;
excluded ones are greyed out with why. Grades: **healthy** at 80 and above,
**warning** from 50, **unhealthy** below 50. An event type's and the project's
score is the mean of their events' scores.

The project score is snapshotted daily at 05:55 UTC for the trend (kept 400
days). The Monday weekly digest adds a line such as
`- Plan health: 72/100 (-3 vs last week)` and a **Least healthy events** list
(the five lowest, each with its main issue), both read from that snapshot and
left out when there is no snapshot from the last two days.

The score is `round(100 × Σ(weight × value) / Σ(weight))` over the components
that apply, rounded half up. The main issue shown next to a score is the reason
of the component that loses the most points. How each component is counted, a
worked example and the digest rules are in [Health score](./health-score.md).

Behind it are `GET /projects/{slug}/health`, `GET /projects/{slug}/health/events?ids=…`
(up to 150 ids), `GET /projects/{slug}/health/event-types` and
`GET /projects/{slug}/events/{event_id}/health`; viewers can read all of them.
See the [Agent API Guide](../integrate/agent-api-guide.md#health-score).

### Coverage

**Where:** More › Quality › Coverage (route `/p/<slug>/coverage`). A read-only
plan-coverage overview, complementary to Reconciliation's data-match view. The
rollup leads with **plan coverage** — the canonical share of active events that
are implemented — alongside active, implemented, **In review**, and archived
counts, plus an implemented-vs-not-implemented bar. The bar's remainder is
labelled "not implemented" rather than "pending" because it is the arithmetic
remainder (active − implemented) and therefore includes draft and ready-for-dev
events, not just the ones awaiting review. The "N not implemented" figure links
to the Events list filtered to exactly those statuses, and a line under the bar
breaks it down ("Not implemented: N in review, M in another status (draft, ready
for dev or deprecated)"); it says "none in review" when the review queue is
empty and drops the second clause when everything left is in review. An info
button beside the plan-coverage figure (reachable by keyboard and touch) says it
counts active planned events marked implemented, while Reconciliation's data
match counts tracked event occurrences (warehouse rows) that matched a planned
event. Plan coverage under 90% is amber here and on Home tile (never
red, neutral when good), and **In review** is neutral on both. **Missing events** (the same name and wording as on Reconciliation) lists **implemented and live** events with no
data in the last 30 days (the same dead-events signal Reconciliation acts on),
excluding events created inside that window; each row shows the event, its type,
and when it was last seen, with a link to Reconciliation to triage. The panel
names that basis inline, because the Events page's "Silent &gt; 30d" filter spans
every non-archived status and therefore reports a larger total. Events with
placeholder names are left out of the count and the list; a note under the count
says how many and links to Reconciliation.

### Scans

**Where:** Data (route `/p/<slug>/scans`; requires a data source). The
legacy `/p/<slug>/settings/scans` path still resolves — it redirects here, so old
bookmarks and links keep working.

**New scan** opens its own page at `/p/<slug>/scans/new` (owners only), so
**Back** returns to the list and a reload keeps you on the form; creating the
scan takes you to its page, where **Run now** is. The page reads source, table,
preview: picking a **Table** from the source's schema writes
`SELECT * FROM <table>` into the base query (it steps aside once you edit the
query by hand), and the optional sections (event names and grouping, app
version, metrics, new events, limits) sit under one closed **Advanced** toggle
with their defaults unchanged. A saved scan's Configuration tab keeps its own
sections. A scan's page remembers its
tab in the address (`?tab=configuration`), so a reload stays on the tab you
were reading.

Every scan surface states the chain a scan feeds, because a scan's output reaches
you as anomalies and alerts and nothing on these screens used to say so. The list
says it once for all scans; the form says it under the mode you have selected;
and a scan's own page says what *that* scan does today — including the case where
it has a schedule but no time column, so the scheduler never runs it and it
collects no metrics. A run's
**Signals added** and **Alerts queued** counters are links back out to the
[Anomalies](#anomalies) and [Alerting](#alerting) surfaces filtered to that scan
(`?scan=<scan_config_id>` on both). The link filters by **scan**, not by run — a
run's stored summary carries counts only, no signal or delivery ids — so the
tooltips read "from this scan". A counter of `0` renders as plain text: linking
to a page guaranteed to be empty is worse than not linking at all.

#### Source freshness {#source-freshness}

A scan records when its data last moved. Each successful metrics
collection stores **`last_event_at`**, the start of the newest bucket that had
events (bucket resolution, so up to one interval behind the newest event), and
**`last_collection_at`**, when that collection completed. From these two values
and the scan interval, tripl computes a freshness status each time it is read.
The status is never stored.

| Status | Chip | Meaning |
|---|---|---|
| Fresh | none | Data is arriving and the scan runs on schedule. |
| Late | **Data late · &lt;lag&gt;** (warning) | The lag since `last_event_at` has reached `min(3 × interval, settling allowance rounded up to whole intervals + 2 × interval)`. |
| Overdue | **Scan overdue** (danger) | The last completed collection is older than `2 × interval`, so the scan is not running on schedule. This takes precedence over Late. |
| Unknown | none | A manual scan with no interval, or a scan that has not collected yet. |

The chip appears on the scan's page, on the data source cards in
[Data sources](#data-sources--connection-test), and in Home's
[Source health](#overview) panel. While a scan is Late or Overdue, its
drop-direction volume signals are held rather than emitted. See
[Drop signals are held while a source is late](./anomaly-detection.md#held-while-late).
Alert rules can opt in to one **Source freshness** alert per delay. See
[Source freshness](./alerting.md#source-freshness).

#### What the scan form asks

The first question is **What this scan does**, and it decides the shape of the
rest of the form:

- **Catalog + monitoring** — adds events and fields to your tracking plan *and*
  records metric points, so anomalies and alerts can fire. A **Time column** and a
  **Schedule** are both required; the form will not save without them.
- **Catalog only** — adds events and fields to your tracking plan when you run
  it. No schedule, so no metric points, no anomalies and no alerts.

The difference between the two is the **schedule**, and only the schedule: a
config with no interval is never dispatched, which is exactly what catalog-only
means. The **Time column** is asked for in both modes because it does a second
job that has nothing to do with monitoring — it bounds every run to
**Limits → Lookback (hours)**. In Catalog only it is optional and unflagged
(*No time column — read the whole query* is a legitimate answer); leaving it
empty means each run reads everything the base query returns, which the Limits
section says in place of the lookback field. Choosing **Catalog only** never
clears a time column you already saved.

Among scans, only a monitoring scan produces metric points, so only a monitoring
scan can raise a signal on events or send an event alert. Fact and SQL catalog
metrics are collected on their own schedule and give signals and alerts without a
scan. See
[Concepts](concepts.md#monitoring-scan-vs-catalog-only-scan) for the definitions.

**Always visible (the essentials), in the order they appear:** the mode choice,
**Name**, **Data source**, **Base query** (used as a subquery), the **Load
preview** button, **How events are stored** (the
[Event + properties](#event-properties-setup) setup or **Custom**),
[**Parse as JSON**](#parse-as-json) (ClickHouse, BigQuery, Databricks, Snowflake, Trino and Athena sources), then either
**Event column**, **Properties column** and **Event type**, or **Event type**
and **Event name column**, **Time column**
(required in Catalog + monitoring, an optional run bound in Catalog only), — in
Catalog + monitoring only — **Schedule**, and finally the preview panel. The schedule is one of *Every 15 min* (`15m`),
*Every hour* (`1h`), *Every 6 hours* (`6h`), *Every day* (`1d`), or *Every week*
(`1w`).

**Event type** and **Event name column** are one question — where the name of
each event comes from — so they are asked together. Choose an event type and
every row becomes that event; leave it on *Name events from a column* and each
distinct value of the chosen column becomes its own event type. One of the two is
required in both modes: a config with neither cannot name anything, so no run of
it can ingest an event. **Create scan** and **Save** stay disabled until it is
answered, and the preview panel says the same thing rather than asking your
warehouse a question with no answer.

#### The Event + properties setup {#event-properties-setup}

Many event tables keep one row per event: a column holds the event's name and
a JSON column holds its properties — Segment, RudderStack, Amplitude and
Mixpanel exports look like this. **How events are stored → Event + properties**
sets such a table up in one step. You pick two columns after loading the
preview:

- **Event column** — the column holding each row's event name. Every distinct
  value becomes one event. Only non-JSON columns are offered.
- **Properties column** — the JSON column holding the event's properties.
  JSON-typed columns are offered (JSON, Map, struct, `jsonb`…), and so is a
  text column once you tick it under [**Parse as JSON**](#parse-as-json).

Both are pre-filled when a column has a conventional name (`event`,
`event_name`, … and `properties`, `params`, `payload`, …, or the only JSON
column there is). **Event type** is the folder the events are filed under;
leave it on *Events (created if missing)* and saving the scan finds or creates
an event type called **Events**. The **Time column**, schedule, App version and
Limits work as for any scan.

What a run then does:

- **Event names come from the event column only.** Rows of one event that
  carry different JSON keys stay one event; the JSON never splits events.
- **Every key of the properties column is catalogued** as a property of the
  event — the union of the keys its rows carried, each with its presence rate
  and a type inferred from the values (see
  [Properties](./variables-and-templates.md)). There are no JSON paths to pick.
- **Only the columns the setup needs are read.** Besides the two columns, a run
  reads the time column and the columns other settings name (app version,
  platform, metric breakdowns, distribution drift). Other columns of a
  `SELECT *` query are left out, so a user-id column cannot multiply the scan
  into its row cap.
- The event type gets a field for each of the two columns; a run adds them
  when they are missing.

The setup fills in the **Event names and grouping** settings for you — the
event name format is `{<event column>}`, no JSON values are kept as literals,
there is no Event name column and no group rules — so that section is hidden.
Switch to **Custom** to change any of them; the form keeps what you had entered
for each setup, so switching back restores it.

With both columns chosen, **Reload preview** also lists what the sample rows
give: each event, and each of its keys with its type and the share of the
event's sample rows that carried it. It is a sample of the preview rows; **What
this scan would create** below it answers for the whole lookback window. If the
event or properties column is missing from the query, or the properties column
is not JSON (nor ticked under **Parse as JSON**), the preview, the dry run and
every run say so.

Through the API, send `setup_preset: "event_properties"` with
`event_name_column` and `properties_column` on `POST`/`PATCH
/projects/<slug>/scans` (and on the dry run). The response carries the derived
`event_name_format`, `json_value_paths` and `event_type_id`. Sending a
conflicting `event_name_format`, a non-empty `json_value_paths`, an
`event_type_column` or group rules with the preset is a `422`;
`setup_preset: "custom"` switches back.

#### Parse as JSON {#parse-as-json}

Some tables keep the properties as JSON *text* in a plain column: `String` on
ClickHouse, `STRING` on BigQuery, Databricks and Snowflake, `varchar` on Trino and Athena. Tick such a column under **Parse as JSON**
(it lists the preview's text columns) and the scan reads it as a JSON column,
in both setups:

- its keys are discovered and typed, and become properties with a presence
  rate, exactly like a JSON column's — nested objects included (see
  [Properties](./variables-and-templates.md#text-columns-parsed-as-json));
- the Event + properties setup offers it as the **Properties column**;
- its properties (`<column>.<key>`) work as metric breakdowns, distribution
  drift fields and contracts, in runs, scheduled collection, replay, the dry
  run and the preview.

A row whose text is not a JSON **object** — malformed JSON, a bare number or
string, an array, an empty value or `NULL` — does not fail the scan: it reads
as a row carrying none of the keys, so it lowers their presence rate. The
column itself is no longer a plain value for the scan, so it cannot also be
the event column, the Event name column, the time, app version or platform
column, or a plain breakdown or drift field (pick one of its properties
instead). After ticking or unticking a column, **Reload preview** to see it
read the new way; the pickers count a ticked column as JSON straight away.

Only ClickHouse, BigQuery, Databricks, Snowflake, Trino and Athena sources can parse text: the scan wraps
the base query and parses the column once per row it reads (ClickHouse
`isValidJSON`/`JSONType` guarding a cast to `JSON`, BigQuery
`SAFE.PARSE_JSON`, Databricks `try_parse_json` into a `VARIANT`, Snowflake `TRY_PARSE_JSON`, Trino and Athena `try(json_parse(...))`, kept only when it is an object), so the rows a run reads are bounded exactly as before.
ClickHouse needs a server with the `JSON` type (25.x). PostgreSQL is not
supported. Through the API, send `json_string_columns: ["<column>", …]` (at
most 5 plain column names) on `POST`/`PATCH /projects/<slug>/scans`, the
preview and the dry run; on a PostgreSQL source it is a `422`.

The event-type picker uses the project's main plan even when you are viewing a
plan branch. A scan writes catalog changes to main, so create, update and dry-run
reject an event type from a different project or a branch copy. Scan names must
also be unique for their data source; a duplicate name returns a conflict rather
than a server error. A malformed pre-release regex is rejected when the scan is
saved, instead of being ignored during collection.

**Everything else is a collapsed section.** Each carries one line saying what it
is for and what happens if you leave it alone. Editing a saved config opens any
section that already holds a non-default value.

| Section | What it is for | Contains |
| --- | --- | --- |
| **Event names and grouping** | Reshape the names tripl derives from the essentials — rewrite them from a template, collapse high-cardinality values, or merge several into one. Leave it alone and each name is used as it is. | Event name format · Cardinality threshold · Event groups · JSON values to keep as-is |
| **App version** | Attach an app release and platform to every event. Leave it alone if you do not ship versioned apps. | App version column · Platform column · Pre-release version pattern · Traffic share that counts as released |
| **Metric breakdowns and drift** *(Catalog + monitoring only)* | Extra columns to split metrics by, and columns whose value mix you want watched for drift. Leave it alone to collect one series per event. | Metric breakdowns · Value limit · Distribution drift |
| **New events** | What a run does with events your plan does not have yet. Leave it alone to add each one to the tracking plan for review. | Events the plan does not have: *Add them to the tracking plan, in review* (the default) or *Send them to the reconciliation inbox* — see [New events: tracking plan or inbox](#new-events-catalog-or-inbox) |
| **Limits** | Caps on how much warehouse data each run reads. Leave them alone unless runs are slow or expensive. | Replay chunk size *(Catalog + monitoring only)* · Lookback (hours) *(needs a time column — with none, the section says each run reads the whole base query instead of offering the field)* · Row cap per run · Row cap per metrics run *(Catalog + monitoring only — a Catalog only scan has no metrics runs to cap; a cap set while monitoring is kept, not cleared, and returns if you switch back)* |

Sections that need your query's columns stay empty until a preview is loaded and
say so. Editing the base query (or pressing its Format button) keeps the JSON
value paths and drift fields you already chose; the next preview drops only the
ones whose column the new query no longer returns. A numeric limit the backend
would refuse — zero, a negative or a fraction, or a traffic share outside 0–1 —
is flagged under its field, and **Save** says which field to fix instead of
sending it. On a saved scan's **Configuration** tab there is one **Save** for
the whole form, at the foot of the sections; it is enabled once something has
changed. The shared number of releases to retain lives under **Settings → Project
→ General**. The platform column powers the platform-presence matrix. Reserved
role columns (event type, time, version, platform) cannot simultaneously be
selected as scalar breakdown/drift fields. The **Event name format** is the
exception that may name the **Event name column**: a column the format names is
never reserved away, and the row's own value fills the placeholder, so the
`{action}:{category}` shape the field's hint advertises works. The value goes
into the name only — that column still carries no per-event field value of its
own.

#### New events: tracking plan or inbox {#new-events-catalog-or-inbox}

**New events → Events the plan does not have** decides what a run does with an
event no catalog event answers to (by name, or by the source identity an
accepted undocumented event recorded):

- **Add them to the tracking plan, in review** (the default, and what every scan did
  before the setting existed) — the run creates each one as an `in_review`
  event, for someone to approve or archive. Stray traffic never promotes it
  further on its own (see [Going live on its own](#going-live)).
- **Send them to the reconciliation inbox** — the run adds no events. New event
  types and their fields are still added, since the collection counts the
  unplanned volume under them, and so are the properties of events the plan
  already has. Events the plan already has are still matched and updated as
  usual, and a group rule files rows only under a group event the plan has; the
  others are counted in the run's summary (`events_left_unplanned`), and the
  next metrics collection files each one in
  [Reconciliation](#reconciliation)'s **Undocumented events** inbox, where **Accept**
  creates it and **Dismiss** keeps it out. Use this when the plan, not the
  warehouse, is the source of truth — the [demo workspace](./demo-workspace.md)
  is set up this way.

Only a metrics collection files undocumented events, so in **Catalog only** the
inbox never receives them: the field's hint says so, and each run only
reports how many it left out. The [dry run](#the-dry-run--what-this-scan-would-create)
answers for the setting the form holds: with the inbox chosen it still lists
the new events, under the warning *This scan sends undocumented events to the
reconciliation inbox: the N new event(s) below would not be added to the
tracking plan.* In a scan grouped by an event name column, a second warning names
the new event names more than one type shares: the inbox lists each such name
once, under the type with the most volume, and the field's hint says the same. A saved scan's **Configuration** tab shows the setting as **Events
the plan does not have**. In the API it is `auto_create_events` on the scan
(`true` by default); a dry run takes the same field.

#### The preview panel

**Where:** the scan form, at the foot of the always-visible block — after the
fields the answer is computed from. One button, two halves.

1. **What this scan would create** — the dry run, described below. Event names,
   field names and the bounds the answer is under. This is what the panel leads
   with.
2. **Show sample rows** — the raw warehouse rows the query returned, collapsed.
   They are what the column pickers read, and they are useful evidence when the
   answer above surprises you, but they name neither an event nor a field, so
   they are no longer the headline.

The dry run describes one specific draft. Change the form after it ran — a
different event name format, a new group rule, a different cardinality threshold
— and the panel says the answer no longer describes this scan and offers
**Recalculate**, rather than leaving a stale list of event names on screen.

When a draft would add too many events — more than 25 new events, or names
built from more than three `column=value` segments — the answer carries a
warning to narrow the event name format or the grouping before the first run
writes them all into the plan.

A brand-new scan picks its **Event name column** from the very rows this button
loads, so on the first click there is often nothing yet that says how events are
named. The panel says so and asks nothing of your warehouse — *Nothing tells this
scan how to name events yet* — and once you answer, with an **Event type** or
that column, a **Show what this scan would create** button turns the same rows
into the answer.

#### The dry run — what this scan would create

Loading a preview also asks the backend "what would this config create?" and
answers with **event names and field names**, not raw rows. The answer is
computed by pushing the sampled warehouse rows through the *same* planner a real
run uses, so the names you see are the names a run would write — the event name
format, the group rules and the cardinality collapse are all applied for real.
Nothing is written: the planner is a pure function and the dry run holds no
transaction open on your plan.

It counts events the way a run creates them: one per **event type**, not one per
name. A scan that groups on an **Event name column** runs the planner once per
group, exactly as the real scan does, so if two event types both produce the
name `home` you get two entries — and each is labelled *new* or *already in your
plan* against its own event type.

It is deliberately bounded, and says so rather than rounding up. Three separate
partialities are reported independently:

| Bound | What it means | How it reads |
| --- | --- | --- |
| **Lookback window** | With a **Time column**, only rows inside the scan's lookback were read — an event absent from the last 24 hours is not an event that will not be created. With none there is no window, and the whole base query was read. | The summary names the window it used, or says *No time window — the whole base query was read*. |
| **Sample** | The dry run examines at most a fixed number of the *most common* column combinations (5,000 by default, `sample_row_limit`). If it hit that cap, more distinct events exist than it looked at. | "Would create **at least** N events", never a flat N. |
| **Event cap** | Generation stops at 10,000 events per pass. The real scan stops there too. | An explicit note when the cap was reached. |

It never projects a table-wide total. Each event carries its share of the sample
and an exact count of the sampled rows behind it — not an estimate of how many
rows exist in your warehouse.

Four more things it reports, each answering a question the raw rows could not:

- **Templated columns.** A column with more distinct values than the
  **Cardinality threshold** collapses into a `${column}` template, so you get one
  event instead of thousands. The dry run names the column and its distinct
  count, because that is a step function of a threshold you are editing on the
  same form, not a property of your data.
- **Event name format errors.** A format referencing a key the rows cannot supply
  fails *every* run of that config. Catching it here, instead of after two
  hundred failed production runs, is the single most valuable thing this feature
  does. The error is reported, not raised — the dry run still completes.
- **Rows with no derived name.** When every placeholder the **Event name
  format** names resolves to nothing for a row — a NULL column, or a JSON path
  that row does not carry — the name comes out empty. Such rows are **not
  planned** — the preview does not list an event for them, because the run will
  not create one — and the dry run reports the count as a warning:
  *Skipped N rows whose derived event name was empty* (singular *row* when N is
  1). A name with empty **segments** is a different thing and *is* still
  planned: `::` and `onboarding:start:` are real identities with a click target
  and a rendering of their own, and refusing them would leave real traffic
  unplanned.
- **Fields.** A field is either `json` or `string`. That is the entire type
  inference a scan performs; claiming `integer` or `timestamp` would be a claim
  about something the scan does not do. Fields are only reported as "would be
  added" on the event name column path, which is the path that
  creates them; with an explicit event type, columns the event type does not
  declare are listed as **unmapped** instead, because a run would skip them.
  The panel says so in those words — *a run only fills the fields this event
  type already declares* — and reserves *every column is already mapped* for the
  case where nothing is unmapped. When something is, a **Create N fields** button
  sits directly under the panel and declares exactly the columns it just listed
  on that event type; it never offers a reserved column, because it is driven by
  the same `unmapped_columns` answer rather than by a second reading of the
  preview.

Two more warnings come from the duplicate check (`name_warnings`; see
[Duplicates & naming](./duplicates-and-naming.md#scan-dry-run-warnings)), shown
in the dry-run summary:

- **`combinatorial_explosion`**: only for a scan with a name rule. More than 50
  new names under one event type differ only in one slot of the rule, whatever
  the scan's cardinality threshold is. The summary names the slot and the
  pattern, with up to three sample names. Drop the slot from the name format or
  collapse it with an event group rule to fix it.
- **`duplicate`**: a new name that looks like an event of the same type already
  on main. The summary lists *name looks like existing (score)*, linking to the
  existing event.

Both are lexical only and best-effort: if the check cannot run, the dry run
completes without them.

Like the preview, the dry run runs free-text SQL against a stored credential, so
it is **owner-only**.

#### The mode badge

Every scan row and the scan detail header carry a badge derived from the two
columns the dispatcher reads:

| Badge | Meaning |
| --- | --- |
| **Monitoring** | Time column and schedule both set. Collects metric points on a schedule. |
| **Catalog only** | No schedule. Adds events and fields to your tracking plan; no metric points, no anomalies, no alerts. |
| **Needs a time column** | A schedule but **no time column**. The dispatcher never selects it, so the scheduler never runs it and it collects no metric points. Runs you start by hand still add events to your plan. Add a time column to fix it. This is the same finding the CLI reports as `scan_config_not_dispatchable`. |

The **Monitoring** tile at the top of the Scans page counts only the first of
these.

### Scan runs

Starting a scan creates a **run**. (The API and the CLI call the same record a
`job` — `tripl scans jobs`, `scan_job.*` stream events — but every screen in the
web UI says *run*.) From a config you can run a scan, apply event groups, jump
directly to **Review events**, or replay metrics over historical chunks (replay
requires a time column and an interval). Runs expose status, progress, and
curated failure detail. A run's **details** list flags warehouse
columns that carried data but had no matching field in the plan — a real
coverage gap worth fixing. Run, replay, and apply-groups requests refuse to
start a second live job for the same scan. Reaching a configured scan
row limit fails that run rather than returning a partial successful result;
successful summaries therefore do not carry a truncation flag. A stale background
connection-test task is no longer used: the data-source connection test runs
through the API request path.
It stays quiet about columns that were empty for
those rows, and about reserved role columns (event type, time, version,
platform, and any column an event-group rule matches on), which tripl already
uses elsewhere and never expects to have a plan field. A rule condition reserves
a column only when it names one outright: a dotted condition such as
`payload.action` reaches inside a column's JSON rather than claiming the column,
so it reserves nothing and `payload` keeps its field. The same list reports
properties the run retired — *Retired N unused properties no event refers to*,
see [Properties](#properties) — and says nothing when there were none. It also
reports rows the run refused to name: *Skipped N rows whose derived event name
was empty* (singular *row* when N is 1), which means every column the **Event
name format** refers to was NULL for those rows, so the run planned nothing for
them rather than creating a nameless event. Repeated identical failures collapse into
a streak with an expander, and **Run again** retries the config without losing
its history.

**Stopping a run.** **Stop run** is offered on every run that is still queued or
running, whatever kind it is, and a run you stop stays **Cancelled** — a metrics
run that goes on to finish the chunk it was in does not flip the row back to
*Succeeded*, and the metric points it had already written are kept. A catalog run
and an event-group apply each look once, at the last point before they commit:
stopped there they write nothing at all and the plan is exactly as it was.
Stopped after that — while the run is retiring properties or rebuilding the search
index — their work is already durable and it stays: the catalog a scan wrote and
the properties it retired, the merge an apply performed, and the rebuilt index in
either case. A stop cannot un-write a committed transaction. The **run** still
ends **Cancelled** even so. Before it stamps *Succeeded* it re-reads its own row,
and a stop that landed while those tails were running owns the verdict — so the
two halves come apart: the work survives, the run does not claim to have
succeeded. The **run report** is recorded either way, so you can still read what
the run managed to do before you stopped it.

**What period a replay may cover.** A replay period must end **at or before the
last completed interval**: the interval that is still filling holds no complete
bucket to replay. **Replay a period…** — in the scan page header, opening a
dialog — seeds exactly that — the period it
opens with ends on this scan's own last closed bucket and reaches at least 24
hours back — so its defaults are always accepted. A period reaching into the
interval still filling is refused when you submit it, with a message naming the
latest end that would be accepted, instead of being accepted and turning into a
failed run minutes later.

**Filling in the last 30 days.** A scan's first scheduled read already goes back
30 intervals: 30 days on a daily scan, but only 30 hours on an hourly one. So
after the first completed read of a new 15-minute, hourly or 6-hour scan, its
page offers **Fill in the last 30 days?**. **Replay the last 30 days…** opens
the same replay dialog with the period starting 30 days back. tripl has no cost
estimate for a replay, so the offer quotes how many rows the first read went
through instead. The offer goes away once a replay has run, once something is
queued or running, once the scan has 50 jobs, or when you dismiss it (in that
browser). A demo project never shows it: its history is generated in full. Replaying is for owners: anyone else gets **Send instructions to the
owner**, which opens the steps as text to copy and send (tripl sends nothing
itself). The same action stands in for **Connect a data source** and **New
scan** on the Scans page of a project that has neither yet.

The scan list heads four figures: **Scans**, **Monitoring** (scans that have
both a time column and a schedule, so the dispatcher actually picks them up),
**Failing**, and **Warehouse rows · 24h**. The detail page adds **Scanned · last
run**, **New events** (events this run added to the plan; 0 means every event
was already there; the **Recent runs** column is **New events** too), and
**Metric points** — which also say when the last collection
landed and when the next is due, both read from the scheduler's own record
(`last_metrics_run_at` / `next_metrics_run_at` on `GET /projects/{slug}/scans/{scan_id}`)
rather than guessed from the newest run (the next collection shows there even
before the first one). The header's chips carry only the schedule and the
lookback and row caps; the rest are rows below. Changing a scan is for
owners, so a viewer or editor opening the Configuration tab sees a read-only
list of its settings rather than a disabled form. The **Danger zone** on a scan's Configuration
tab holds only **Delete**; replays start from **Replay a period…** in the page
header. **Apply to existing events** sits on the Event mapping tab's **Event
group rules** row. The Configuration tab's save bar appears only once you have
edits, with **Discard** and **Save**. A project with no scans shows a
single empty state in place of the list.

**Warehouse rows · 24h** counts warehouse rows only: those metrics runs read,
and those behind a newer catalog run's breakdown. An older catalog run reports
only the grouped column combinations it read back — a different unit — so
those are not added in; the figure's hover title names them separately
("Catalog runs that report no warehouse rows also read back 153 column
combinations"). The activity endpoint returns the two sums as
`warehouse_rows_24h` and `catalog_combinations_24h`; the older mixed
`rows_read_24h` is their total.

The 24h figure, and the **failed last N runs** tag on a scan's collapsed
failures under **Recent runs**, are exact: the server counts them over each
scan's whole history (`GET /projects/{slug}/scans/activity`), so a scan that
runs every few minutes no longer shows them as floors ending in `+`. A run
counts toward the 24 hours by when it finished, or when it started if it is
still running.

The **Limits** hints quote the instance's real row caps for a scan with none of
its own, read from `GET /api/v1/settings/row-limits` (open to every signed-in
user); until that answers they quote the shipped defaults, 50,000 and 100,000.

**Metric points**, not "metric rows": these are points on a metric time series —
what anomaly detection and alerts are built on — and *Metrics* is the name of a
different surface (More › Quality › Metrics, the catalog of user-defined metrics). The
figure sums all four counters a run reports (per-event, per-type, and their
breakdown variants), so the list and the detail page always show the same number
for the same run.

**Scanned** counts what a run read — bounded by the row caps below — not rows
written into your plan. A metrics run shows the warehouse rows read across
every metrics chunk (bounded by **Row cap per metrics run**). A catalog run shows
the warehouse rows behind the column combinations it read back, with the
combinations beside them — *Read 48,200 warehouse rows (153 distinct column
combinations, grouped in the warehouse)* — bounded by **Row cap per run**. A
catalog run from before that count existed still shows only its combinations
("153 combos"), so the label spans **two populations**. A
column header cannot vary per row, so each figure — the stat card and each cell
in the run table — carries a hover title saying which of the two it is.

#### What a run report says

Expanding a run leads with **What this run did**: plain sentences about your
data, in this order, each omitted when the run has nothing to report for it.

| Line | What it means |
| --- | --- |
| *Read N warehouse rows.* | Rows the run read from your warehouse. A replay adds *across N chunks*; a catalog run adds the column combinations they grouped into, *(M distinct column combinations, grouped in the warehouse)*, and an older catalog run reports only those. Hover for which cap applied. |
| *Added N events to your tracking plan.* | Events that did not exist in the plan and now do. |
| *No new events — all N were already in your plan.* | The run discovered nothing new. Normal on an established catalog, not a failure. |
| *N events were already in your plan and were left as they are.* | The old "Events skipped" counter, with its reason. Nothing was lost or overwritten; their field values were refreshed. |
| *Added N properties.* | Properties the run created from the values it saw. |
| *Looked at N columns in your query.* | Coverage, not a to-do list: how much of your query the run analyzed. |
| *Recorded N metric points.* | Time-series points written. Only a monitoring scan produces these. |
| *Raised N anomaly signals.* | Signals **this run** added. Links to [Anomalies](#anomalies) filtered to this scan. |
| *Queued N alerts.* | Alerts **this run** queued. Links to [Alerting](#alerting) filtered to this scan. |
| *Catalog-only scan — no metric points, so no signals and no alerts.* | Shown on a scan with no schedule, so a green run that produced nothing downstream does not read as a silent failure. |
| *This scan has a schedule but no time column, so the scheduler never runs it — no metric points, so no signals and no alerts. Add a time column to fix it.* | The same silence for the opposite reason: the run you are reading is a manual one, and the schedule above it is never dispatched. It gets its own sentence because calling it a catalog-only scan would name a mode its owner never picked. |

*Raised N anomaly signals* is that run's **delta** — signals the run added. The
**Anomalies** page it links to counts what is **open now** for that scan. The two
answer different questions and routinely disagree; both are correct. Where they
disagree the report puts the other number under the sentence — *5 signals from
this scan are open now*, or *None from this scan are open now* once they have
closed — and where they agree it says nothing, because there is nothing to
reconcile. The same delta is what the activity feed's "N new signals" reports on
a scan card.

Every counter the run reported is still there, verbatim, behind **Show raw
counters**: *Events created*, *Properties created*, *Properties retired* (on
every run but a replay, `0` included), *Events skipped*, *Columns analyzed*,
*Event breakdowns*, *Distribution rows*, *Signals added*, *Alerts queued* — and,
on a scheduled run, the value sampling sweep: *Paths
sampled* (how many still-unobserved paths this run attempted), *Paths with
samples* (how many of those came back with a value — sampled high with zero
back is the signature of a failing sampling query), *Values written* (contexts
whose stored values it changed), and *Contexts unfilled* (what remains to
fill, falling run over run as sampling converges). Nothing was removed — the
sentences lead, the counters follow.

### Audit log

**Where:** More › Admin › Audit log — **owners only**; the nav item is hidden from
everyone else. A record of mutating actions on **this project**, filterable by
action, user and time range; actions that belong to no project (members, API
keys, a project's deletion) are in the organization-wide audit log, part of the
[Enterprise edition](../editions.md). Entries
are grouped under day headers, each reads as a sentence with chips for the
actor and the object, and an expanded entry shows its payload as labelled values
with a **Raw JSON** toggle. Each action reads as a sentence in the row and in the
Action filter, which groups them by area (Events, Schema, Properties,
Versioning, …). Row times, day headings and the From and To filter dates are in
your browser's time zone, which **About this log** names; hover a time to see
the full second and its zone. Each entry also records the
**plan branch** the write was scoped to, so two contradictory edits to the same
object on two branches are told apart. The rule is exact:

Platform settings changes record the names of changed fields without storing
their secret values. Scan runs and metrics replays record the resulting job ID;
branch comments and conflict resolutions, photo and annotation changes, and
project anomaly settings changes record the acting user as well.

- an entry written through `?branch=<working branch id>` carries that branch's id
  and name, and the row shows a **branch chip**;
- an entry with **no chip** was written on **main**, *or* is an action with no
  plan-branch dimension at all — alerting, scans, data sources, users, API keys.
  A blank branch is not an assertion of "main", which is why the row shows a chip
  or nothing rather than labelling anything. Passing main's own id counts as no
  branch — main is spelled as the absence of a branch, so the same write cannot
  render two ways.

The branch **name** is stored verbatim alongside the id, so the trail survives
deleting the branch: the id goes null, the name remains, and the row stays
readable.

This covers the plan writes that carry a branch — `event.*`, `field.*`,
`event_type.*`, `variable.*`, `meta_field.*`, `relation.*` and
`project.retire_unused_variables`. Events are recorded as `event.create`,
`event.bulk_create`, `event.update`, `event.bulk_update`, `event.delete` and
`event.bulk_delete`; a bulk route files one row per request, not one per event,
with the ids — and, for a delete, the names — in the row's payload, sampled to
the first 200 alongside the true count when the request was larger than that.
Retiring events from **Reconciliation → Missing events** is in the log too, filed
as `event.bulk_update`: it is the same write, so it files the same action, with
the ids and the chosen status in the payload. That is the action to filter on —
there is no separate archive action.

Events have a second surface, and the two answer different questions. The audit
log answers **who, what, when and on which branch**, and it survives the event:
an `event.delete` row still names what was deleted after the event and its
history are gone. **Per-event history** on the event's own detail page answers
the **before/after values** of `status`, `name`, `title`, `description`,
`required_presence_threshold`, `sunset_at` and `superseded_by_event_id`, of `tags`, and of each field value (`field:<name>`) and meta value
(`meta:<name>`), opening with a `created` row that names who created the event
and when; it is removed with the event. The event page's **Recent activity**
reads each row as the page shows the attribute: *Status → Live*, *Required
presence → 80%*, a removed value as *cleared*, a removed threshold as *default
(95%)*, the current successor by name, and the first row as *Created as
&lt;name&gt;*. It credits a person by name and a scan as *tripl (scan)*.
Neither is a backup — an `event.delete` row
does not let you reconstruct the deleted event's field values, deliberately, as
a single field value may be 100 000 characters.

Two exclusions, both deliberate: **reordering** an event (drag-to-reorder, and
the move up/down control) is not recorded — it changes display order only, and
would file a row per drag. Events written by a **scan** are not recorded either:
a scan is not a user action, and a collection run that creates ten thousand
events would file ten thousand rows saying that nobody did anything. The log
covers events from this release forward — edits made before it are genuinely not
recorded anywhere and are not backfilled.

Writes made from **Reconciliation** *are* recorded, because each one is a person
deciding something:

- **Accepting** an undocumented event candidate files `event.create`, the same action
  authoring an event by hand files. The scan only *proposed* an identity;
  admitting it into the plan is your decision, and the event that results is
  indistinguishable from one you typed. The payload names the candidate, the
  scan that observed it and how much traffic it carried, which is what tells the
  two doors apart. An accept that only *links* the candidate to an event already
  holding its identity creates nothing, so it files `shadow_event.link` against
  the candidate instead, with the linked event's id and name, the observed
  volume, the scan and the event type in the payload. A collection that links a
  candidate on its own files nothing: nobody decided anything.
- **Dismissing** a candidate creates nothing, so it has an action of its own —
  `shadow_event.dismiss`, filed against the candidate rather than an event. The
  payload carries the identity's latest observed volume (the last collection
  run's, its chunks added up) and the span it has been seen over. Worth recording precisely because nothing is left behind otherwise:
  the candidate row is removed with the scan that found it, taking `resolved by`
  with it.
- **Retiring missing events** files `event.bulk_update`, as above.

The rule behind all three: the action names *what now exists*, not the screen it
was done on. Accepting a candidate is not a different thing to search for than
authoring an event by hand, and there is no separate reconciliation vocabulary
to remember.

The **project itself** is in the log too — `project.create`, `project.update`
(renames included), `project.delete`, and `project.reset` for a demo re-seeded in
place. The delete row is the odd one out and the reason the rest exist: once a
project is gone, so is every per-project surface that could have answered for it,
so that row carries the name and slug in its own **payload** rather than relying
on an id that now resolves to nothing.

This tab lists one project's entries, and it asks for them by **project**, not by
name: the slug in the URL is resolved to the project it currently belongs to. So
renaming a project keeps its history in one place rather than splitting it at the
rename, and a slug freed by a deletion and then taken by a new project does not
hand the newcomer its predecessor's past.

Which leaves the entries with no project to answer to — a data source connected,
a member invited or given a role, a workspace API key minted, and a project's own
deletion, since a deleted project has no page left to open. Those live in the
organization-wide audit log, the owner and admin view of every entry in the
organization with no project filter at all, which is part of the
[Enterprise edition](../editions.md); in Community, **Settings → Organization → Audit log**
shows it with an **Enterprise** tag. It is the same log read at a different
scope, so an entry appears in both places when it belongs to a project, and only
there when it does not.

A **cascade** is neither exclusion: it is recorded, but as the action that
caused it. Deleting an event type, and deleting, merging or reverting a plan
branch, each file their own row — `event_type.delete`, `plan_branch.delete`,
`plan_branch.merge`, `plan_branch.revert` — while the events destroyed with them
get no `event.*` row of their own. So the log tells you which action swept them
away, who ran it and when; it does not name the events it took. The count is on
screen before you commit to it: the event type's **Danger zone** states how many
events the delete will destroy, archived ones included.

Each entry keeps the request payload, which is why it is owner-gated: see
[Security](../run/security.md#roles-and-access-control-rbac).

---

## Cross-cutting tools

### Sign-in and password reset

The sign-in screen toggles between **Sign in** and **Create account**,
and exposes a **Forgot your password?** flow. On a hosted instance **Create
account** also asks for an organization name and URL slug, and the new account
must open the verification link emailed to it before the app opens (a **Check
your inbox** screen offers **Resend email** and **Sign out**). The link
confirms only while you are signed in as the account it was sent to; opened
signed out, it sends you to sign in and back, and confirming signs that account
out of its other sessions; see [Hosted sign-up and
email verification](../administer/admin-guide.md#hosted-sign-up-and-email-verification). After signing in you return to the
page you were sent from, query string included, so an alert link's incident
card or a branch link's branch survives the detour. If your session expires
while the app is open, a sign-in dialog opens over the page instead of
redirecting, so unsaved input is still there once you sign back in. Opening an
invitation or a password-reset link while signed in says which account is signed
in and offers **Sign out and continue**, keeping the link. Entering your account email
requests a reset; the screen then always shows the same neutral confirmation
regardless of whether that address is registered, so it can't be used to probe
for accounts. When the instance has email configured it sends a **single-use
reset link that expires in one hour** — opening it returns you to the sign-in
screen in "choose a new password" mode, where the new password must meet the
same policy as registration (at least 12 characters with a number and a symbol).
When email is **not** configured, no link is sent and the screen says what to do
instead: an owner or admin of your organization can create a single-use reset
link for you under **Settings › Organization › Members**, and if nobody who
could can sign in, whoever runs the server prints one with
`tripl-admin password-reset-link <email>` (see
[`tripl-admin`](../run/configuration.md#tripl-admin)). Completing a reset also signs out the account's other
sessions. Password fields on the sign-in and invitation pages have a
show-password toggle. See **[Security](../run/security.md)** for the token and delivery
details.

### Unsaved input in dialogs

A dialog holding a form you have changed but not saved (for example a property,
a meta field, a relation, the implementation tracker connection, or a note's
sharing) asks **Leave without saving?** before Escape, a click outside it, its
✕ or **Cancel** throws the changes away. **Keep editing** returns to the form
and **Discard changes** closes it. In the property editor, **Open property
page** asks the same way. Saving closes the dialog without asking, and
reloading or closing the tab while such a dialog holds changes gets the
browser's own prompt.

### Profile › Notifications {#profile-notifications}

**Where:** account menu › **Profile** (route `/settings/profile`), section
**Notifications**. Two settings for your own account:

- **Email frequency**: **Off** (in the app only), **Instantly** (one email
  per notification, sent within about a minute), **Daily digest** or
  **Weekly digest**. Default **Daily digest**. A digest groups the
  notifications that are still unread and have not been emailed.
- **Email me when I am mentioned**: on by default. Controls email for
  @mentions separately from the frequency.

Email goes through the organization's email settings (Settings → Organization → Email, or the platform's when it sets none); without SMTP only in-app
notifications work: no email is sent, the section says so, and notifications
still appear under the bell. See
[Notifications & watching](./notifications.md#email).

### Command palette (⌘K)

Open with ⌘K / Ctrl+K (suppressed while you are typing in an input, textarea, or
contenteditable). It offers: **Navigate** commands (All projects, Data sources,
Members, Profile, and owner-only Runtime); the current project's own
destinations, built from the sidebar's nav model so every sidebar destination
has a row, grouped as the sidebar groups them (the main pages under **Pages**,
then **More › Plan**, **More › Quality** and **More › Admin**) and filtered
by role exactly as the sidebar filters them, plus a
**Settings & help** group for the three that are not sidebar entries (Project settings,
Concepts, Detection settings); a **Projects** switcher; an
**Event types** jump list; **branch-aware knowledge search** (from 2 characters)
across events, event types, fields, meta fields, properties, relations, tags,
metrics, fact tables, scans and alert rules — events that differ only in one
naming-rule placeholder are folded into one row ("+ N variants") with a
**Show/Hide N variants** row that expands them in place (see
[Searching events](./searching-events.md)); the keyword answer is shown as soon
as it lands and the semantic re-ranking replaces it when that arrives; **Ask AI** (when AI is
enabled and the query is at least 8 characters, with cited sources); an
**Actions** group; and **Sign out**.

The **Actions** group starts common tasks rather than going to a page. Editors
get **New event**, **New metric** and **New branch** (which opens the
create-branch dialog on the Branches page) for the current project. Inside a
project there is one **Switch to** *branch name* row for main and for every open
branch you are not on; until the branch list has loaded, a single **Switch
branch…** row opens the Branches page instead. Owners get **Invite member**, which opens the Members page with the
invite form's email field focused. Everyone gets the light/dark theme toggle.

Inside the Settings takeover (`/settings/*`) ⌘K opens a **different, narrower
palette**. Those routes carry no project in scope, so this one offers only what
it can honestly reach: every settings section the rail lists (filtered by role
the same way), the projects by name, a **Project settings for &lt;name&gt;** row
per project, the way back out, and Sign out. There is no
knowledge search and no project-scoped destination — the takeover does not know
which project you came from well enough to search it. Leaving through any of its
rows goes through the same unsaved-changes guard as the rail links, so a draft is
never dropped silently, and Esc hands focus back to whatever opened it.

The rail's exit reads **Back to &lt;project name&gt;** — or **Back to workspace**
when no project is bound — and goes to that project's Home. The rail's
Project label is a project switcher. Under **API keys**, revoked keys fold
behind **Show revoked (N)**, and the dialog that reveals a new key names it and
shows the `Authorization` header to send it in. **Members** is three cards:
invite, pending invitations, and the roster. **Access**, under the Project
group, lists who can see the current project; owners, and its creator while
they hold an editing role, add members, switch them between Editor and Viewer,
and remove them there. Removing someone also drops their event-type ownerships
and pending branch-reviewer assignments in the project, and closes their open
live-updates stream within a heartbeat. Where a Get-started step sent you
here (Connect a data source), a **Back to checklist** bar sits above the
section.

That guard now covers **every** way out of the takeover: the rail, this palette,
the Back link, Sign out, the browser's **Back and Forward buttons**, and — as
the browser's own prompt rather than ours — reload and closing the tab. A
destination that keeps the draft, like moving between two Instance sections,
passes without a word. Opening a rail link in a new tab is not a leave at all:
the draft stays exactly where it is.

The authoring pages outside the takeover ask the same question. The event,
bulk-event, metric and fact-table forms, the new-scan page, a scan's
**Configuration** tab (switching to **Overview** included) and the event-type
field page (switching to another tab of the event type included) all ask before
a link, the sidebar, switching branch in the sidebar, **Back**, **Cancel** or
the back chevron drops edits you have not saved; reload and closing the tab get
the browser's own prompt. The alert rule, alert destination and data-source
dialogs ask before **Esc**, a click outside or **Cancel** closes them with your
changes in them, and the data-source edit dialog, which has an address of its
own, asks before **Back** too. A form you have not changed, or have changed
back, never asks.

The two halves of the app-wide palette's list narrow differently, and on purpose.

The **menu rows** — Navigate, the project's own groups, Projects, Event types,
Sign out —
are matched on a plain substring of what you have typed, against both the label
and the grey hint beside it (a route, a project slug, an event type's raw name).
So a project is findable by its slug as well as its name, but the match is
literal: `detection` finds *Detection settings* and `detset` does not. A group
whose rows have all been narrowed away takes its heading with it.

The **knowledge results** are ranked by the search service and are shown in
exactly the order it returned them: best match first, grouped by type, strongest
group first. Nothing is re-scored or re-sorted in the browser, so what you see is
the ranking the server computed — including semantic hits, which a literal
in-browser match would have pushed down or dropped. One consequence
of keeping each type together: a result can sit above a slightly stronger one of
a *different* type, when the weaker one's type opened higher up the list.

A row carrying a **`semantic`** chip is one the **keyword ranking did not
surface** — it is there because the meaning index found it, and the chip's
tooltip says *Found by meaning — the keyword ranking didn't surface this*. The
keyword leg is itself a capped scan, so a weak keyword match crowded out of it
can come back through the meaning index and carry the chip: the chip says which
leg put the row in front of you, not that the word is absent from it. So a row
whose name IS what you typed does not carry the chip, however certain the match:
the chip is about how the row was
found, not how good it is. Nothing changes about the ranking; the chip only
explains rows that would otherwise look like they arrived for no reason.

While the **first** search of a palette session is running the list shows a
**Searching knowledge…** group. After that there are already rows on screen, and
they stay there: the previous query's results remain visible and selectable,
dimmed under an **Updating results…** line, until the new ones arrive — so the
list narrows instead of blinking empty, and Enter always goes to something the
reader can see. If a search comes back with nothing you get **No knowledge
matches** under the query you
typed; and if the request fails you are told the search *failed*, which is not
the same statement as "there is nothing there". When a query matches no menu row
and is too short to search on (one character), the list simply reads **No
matches.**

### Activity feed

A toggleable live panel titled **Activity** (opened and closed from the top
bar's **Activity** button) of recent activity for the project,
or workspace-wide when no project is in scope. It shows up to 20 items of type
`anomaly`, `scan`, `alert`, or `event`, severity-colored, auto-refreshing roughly
every 60 seconds, with a manual refresh. An `anomaly` item, from a scan or a
catalog metric, is dated by the bucket it describes, not by when detection last
re-scored it. It stays in the feed while that bucket is within the last 7 days,
or within 3 intervals of the series' own grid when that is longer. A weekly
series therefore stays visible: its newest reportable anomaly already starts
more than a week back, because the current week is still settling.
A completed `scan` item summarizes what
the run produced — new events, metric points, **new** signals, and how much it
read: **N rows scanned** for a metrics run, and for a catalog run that reports
the warehouse rows behind its column combinations (the figure the scan's run
list shows), **N column combinations** for an older catalog run that reports
only those; every figure on the card is that run's delta, not a project total — and
reads "no new events discovered" when a run on an established catalog finds
nothing new (which is normal, not a failure) rather than a bare "0 events".
The signal figure is that run's own scan and nothing else: it compares the
scan's open signals before and after the run, so it answers *what this run
changed* rather than *what is open in the project*. Within that scan's event
scopes it classifies by exactly the rule the Anomalies page uses, freshness
floor included ([From a detected anomaly to a
signal](./anomaly-detection.md#from-a-detected-anomaly-to-a-signal)), so a run on
a daily or weekly scan is not measured against a shorter window than the page.
Catalog-metric signals belong to the project rather than to a scan and are never
counted on a scan card; the **Anomalies** page and the sidebar badge are where
those are reported.
A burst of same-type items from one scan — for example the events a single scan
implements, which all share the scan's timestamp — collapses into one summary
row ("N events implemented") that expands on click to reveal the individual
items, so a scan no longer floods the feed with near-duplicate rows. When there
is no recent activity the rail narrows and drops its footer instead of holding a
full-width empty column.

### AI-assisted features

Optional. Enable at Settings › Platform › **AI & search** (route
`/settings/instance/ai`) with a provider and API key, and pick the
organization's model under Settings › Organization › **AI**; a status endpoint gates the
AI UI. When enabled: **Suggest with AI** drafts an event description on the event
form, **Ask AI** answers questions in the command palette with linked
sources, and each alerting incident gets a cited
[incident summary](./alerting.md#incident-summary) (never in a demo project). Search indexing (and optional embeddings) is rebuilt from Settings ›
Project › **General** via the **Rebuild index** action, which reports
documents indexed and whether embeddings were queued.

### Data sources & connection test

**Where:** Settings › Organization › **Data sources** (owners and admins). Supported types and
default ports: **ClickHouse** (8123), **PostgreSQL** (5432, **version 14+
required**), **BigQuery** (project/dataset based), **Snowflake** (443; account identifier, database and virtual warehouse), **Databricks** (443;
workspace hostname, catalog and SQL warehouse HTTP path), **Amazon Redshift** (5439; no JSON columns),
**Greenplum** (5432; Greenplum 6 or 7), **Trino** (443; coordinator host, catalog, user (required), optional password, which needs `https`) and
**Amazon Athena** (AWS region, Glue database, access key). Create, edit, and delete
sources; **Test connection** (the new-source dialog can test the connection
before you create it, and nothing is stored by that test; a new source is tested
again as soon as it is created, and an edited one when its host, credentials or
TLS settings change); browse the schema (tables/columns) for the scan
query builder; and view ingestion stats. Health is shown as healthy / stale /
failing / untested. A card also carries the
[freshness](#source-freshness) chip of the scans that read the source, so a
connection can pass its test while its data is still reported late. Each connection card has a **Used by** line naming the scans
that read it, each linking to its scan page (with its project when it sits in
another one, and *and N more* past the first few), or **Not used by any scan**.
Deleting a source that scans read asks you to type its name first, and the
confirmation says how many scans and scan runs are removed with it, naming the
scans when there are three or fewer: *1 scan (Demo scan) and its 42 runs will be
removed with it.* The dialog checks secrets before saving: a BigQuery key must
be valid JSON with `"type": "service_account"` (paste it or **load the key
file**), a Databricks HTTP path is required and must be a path (`/sql/1.0/warehouses/…`), a
Snowflake warehouse is required, an Athena query result location must be an `s3://` location,
not a URL, and PostgreSQL certificates and keys must be PEM blocks
(`-----BEGIN …-----` to `-----END …-----`), not file paths. Credential fields
are excluded from browser autofill, password managers and spell check.

A stored password or key is only sent to the host it was saved for. If you edit
a source so the recipient changes (ClickHouse, PostgreSQL, Greenplum, Redshift
and Trino: host or port; Databricks: host; Snowflake: account host) without
entering the password again, the save is refused with `422` on the `password`
field: "Enter the password again: the stored password or key is only sent to the
host it was saved for." Athena and BigQuery are never affected: AWS signs
requests and never sends the secret, and a BigQuery key names its own endpoint.
Case, a trailing dot and an explicit default port do not count as a move, and
saving with a new password, or an empty one to clear it, is accepted. Changing
`db_type` through the API counts as a move when the recipient changes. The edit
dialog shows the message when you press **Save**.

**Runtime controls.** Every source takes a **query timeout** (default 300s),
applied to the connect handshake and to the query itself. Per-warehouse
connection settings, shown only for the warehouse they apply to:

| Warehouse | Settings |
| --- | --- |
| ClickHouse | JSON path discovery mode (`dynamic` / `all`) |
| PostgreSQL, Redshift, Greenplum | SSL mode, CA certificate, client certificate, client private key (PEM content; the key is stored encrypted and never returned), search path |
| BigQuery | Location, max billed bytes (cost guard, default 100 GiB), dataset allowlist (schema-browse scope) |
| Databricks | HTTP path (required), authentication (access token or OAuth machine-to-machine), default schema, schema allowlist (schema-browse scope) |
| Snowflake | Warehouse (required), authentication (password or key pair), role, default schema, schema allowlist (schema-browse scope) |
| Trino | User (required), scheme (`https` / `http`; a password is only sent over `https`, so a source with a password and `http` cannot connect), default schema, schema allowlist (schema-browse scope) |
| Athena | Workgroup (default `primary`), query result location (`s3://…`), catalog (default `AwsDataCatalog`), schema allowlist (schema-browse scope) |

:::info Not interchangeable — read the capability matrix
The warehouses expose the same features but not the same guarantees.
ClickHouse and PostgreSQL are verified by **executing** tripl's generated SQL
against real servers in CI. BigQuery is verified by Google's real ZetaSQL
analyzer, which proves the SQL is **valid** but never checks a computed **value**.
Databricks is checked against a mocked driver only, which proves neither.
Supported time-column types, nested-JSON behavior, TLS defaults and minimum
versions also differ.

See the **[warehouse capability matrix](../develop/warehouse-parity.md)** for the
per-capability proven/believed/bounded breakdown, setup requirements, permissions,
dialect-correct SQL examples and troubleshooting.
:::

---

## Related pages

- [Concepts](./concepts.md)
- [User Guide](./user-guide.md)
- [Troubleshooting](./troubleshooting.md)
- [Dependencies & impact](./dependencies-and-impact.md)
- [Notifications & watching](./notifications.md)
- [Duplicates & naming](./duplicates-and-naming.md)
- [Agent / API Guide](../integrate/agent-api-guide.md)
- [Configuration](../run/configuration.md)
