---
title: Try tripl on the demo project
sidebar_label: Try the demo project
sidebar_position: 1
description: Generate a fully populated demo project and see scans, monitoring, alerts and review working, with nothing to connect.
---

# Try tripl on the demo project

**You will:** see the whole product working on realistic data in about ten
minutes, without connecting a warehouse or sending anything anywhere.

**You need:** a running tripl and an account. On a fresh instance, the first
person to register becomes the owner.

## 1. Generate the project

On **All projects**, press **Generate demo project**.

![All projects, with the Generate demo project button at the top right](/img/screenshots/workspace.light.webp#gh-light-mode-only)
![All projects, with the Generate demo project button at the top right](/img/screenshots/workspace.dark.webp#gh-dark-mode-only)

tripl builds a project for an imaginary recipe app, the way a real project
starts: it writes a tracking plan of 157 events across 11 event types, then
scans the **demo warehouse** and collects the last two days of history from it.
That takes about half a minute, and the dialog shows each stage as the server
reaches it; the rest of the 23 days is filled in while you look around (the
banner says how far it is, and the weekly promo verdicts and the full set of
alerts land when it finishes, a few minutes later). You land on metrics, open anomalies from the warehouse's daily incident, value and
schema drift, release regressions, and a plan branch waiting for review.

The demo warehouse is a database of generated traffic on your tripl server,
shared by every demo, so nothing leaves the server. Everything observed in the
demo — the scans, detection, drift and alerting — is tripl's own pipeline
reading it.

## 2. Follow a chapter

The project opens on **Home** with a welcome panel. Press **Start: Find what
broke**.

![The demo project's Home, with the demo banner and the welcome panel](/img/screenshots/demo-welcome.light.webp#gh-light-mode-only)
![The demo project's Home, with the demo banner and the welcome panel](/img/screenshots/demo-welcome.dark.webp#gh-dark-mode-only)

A chapter is a short hands-on lesson. A strip under the banner names the next
step, a ring and a small tag mark the button to press, and the demo guide in a
corner of the window says what to do and where to go. The first chapter,
**Find what broke**, is the job tripl does every day: open an incident on
Anomalies, see the slice that explains it under *Why it changed*, and give it a
verdict. The second, **You were added to a project**, is for the analyst who
lands in a project someone else set up: find an event, open a signal from a
message in the Delivery log, press **Watch**. **Tour & chapters** lists the
others: editing an event, properties and value drift, reviewing a branch,
reconciling the plan, routing an alert, and last, **How it works inside**, which
runs a scan, watches it land, collects a metric and sees the chart move.

Chapters move forward only when *you* act. The demo also runs scans on its own
in the background, and those never skip a step for you.

### Showing tripl to someone in two minutes

A script for a person presenting the demo, live, to a colleague. It needs a
demo project that has been open for a minute, so its first scans have landed.

1. **Say what it is for (15 s).** One sentence: *tripl checks your team's
   tracking plan against the events that arrive in the warehouse and posts to
   your channel when something breaks.*
2. **Open an incident (20 s).** **More › Checks › Anomalies**. Open a spike: the
   chart shows the hour the warehouse disagreed with the event's usual volume.
3. **Show the slice that explains it (25 s).** Under *Why it changed*, the
   platform column names one value, `platform = ios`, carrying most of the
   change. Click it: the chart narrows to that slice. This is the step that
   saves an analyst an afternoon of SQL.
4. **Give a verdict (20 s).** In the Signal card pick **Tracking bug** (or
   **Expected** with a reason) and **Save verdict**. The verdict stays with the
   incident and travels with the next alert.
5. **Switch seats: you were added to a project (30 s).** Press Ctrl K (⌘K on a
   Mac) and find an event by name, `Recipe Saved`. Its page shows when it last
   arrived, its volume and its owner. Then **Alerts › Delivery log**: expand a
   delivery to see the message the team channel received, and follow its link
   to the chart.
6. **Press Watch (10 s).** Back on the event, **Watch**: the channel is for
   everyone; Watch sends that event's signals and comments to you alone.

The demo opens one incident a day, in a rotation of five kinds. Only a spike (on
ios) and a web campaign land on one platform, so pick one of those for step 3. **Start: Find what
broke** on the welcome panel rings the right row for you.

## 3. Look around on your own

A good order, once the first chapter is done:

| Open | What you will find |
| --- | --- |
| **Events** | The tracking plan: every event, its status, its fields and how busy it is. |
| **Home** | The state of the project on one screen. |
| **More › Checks › Anomalies** | The moves detection found, waiting for a verdict. |
| **Alerts** | The incidents alert rules raised, and what was sent. |
| **More › Checks › Reconciliation** | Events in the data but not in the plan, and the reverse. |

Click an event with a red dot to open its monitoring page: the volume chart, the
incident, and *why it changed*, broken down by platform. The warehouse runs one
incident a day at 13:00 UTC, and a release every two weeks that breaks one
event, so there is always something recent to look at.

![An event's monitoring page: volume chart with a spike, the signal and the breakdown of what moved](/img/screenshots/event-monitoring.light.webp#gh-light-mode-only)
![An event's monitoring page: volume chart with a spike, the signal and the breakdown of what moved](/img/screenshots/event-monitoring.dark.webp#gh-dark-mode-only)

## When you are done

Reset or delete the demo from **Manage** on its banner; it never touches your
other projects. When you are ready for your own data, go back to **All
projects**, press **New project**, then
[connect your warehouse](./connect-your-warehouse.md).

**More detail:** [The demo project](../use/demo-workspace.md) lists what the
recipe writes and what the pipeline observes, the calendar of incidents the
warehouse runs, and what the demo deliberately cannot do (such as send a real
Slack message).
