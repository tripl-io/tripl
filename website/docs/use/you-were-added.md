---
title: You were added to a project
sidebar_position: 0.5
description: For the person told "from now on you use this" — what tripl is for you, what will arrive, and what is expected of you. There is nothing to set up.
---

# You were added to a project

*For the analyst, PM or engineer who was told "from now on you use this", in a
project someone else set up. Often you meet tripl first as a message in a team
channel, or as an invitation from a colleague.*

**tripl checks your team's tracking plan against the events that arrive in the
warehouse and posts to your channel when something breaks.** There is nothing
for you to set up: the warehouse connection, the scans and the alert rules are
already there. Three facts are about you.

## What it is for you

The reference for your project's events: what an event means, whether it is
arriving right now, and who owns it.

Press `⌘K` (`Ctrl+K`) anywhere in tripl and type a few words, such as "remove
basket item". The event page answers the three questions at the top: its
description, **Last seen** and **Volume · 24h**, and its owner. That answer
comes before you write a query, and before you add an event that already
exists under another name. See [Searching events](./searching-events.md).

## What will arrive

Messages in your team's channel (Slack, Telegram, Microsoft Teams or email) when
something breaks in your project's events. Each one names the project first,
lists what moved, each in one plain sentence that names the event's owner when it has one, with a link to each when tripl knows its own address, and ends with a line that says what tripl
is and what to do:

```text
[tripl · Shop] 1 alerts

- checkout_completed arrived 98% less often than usual between 14:00 and 15:00 (owner: Ann).
  Event checkout_completed: down, actual=12, expected=520, delta=-508 (-97.7%)
  details: https://tripl.example.com/o/acme/p/shop/alerting?incident=…

Rule: Checkout drops · Scan: Production events · Sent to slack: #analytics-alerts

tripl checks this project's tracking plan against the events that arrive in the warehouse and posts here when something breaks. If you know the cause, an editor marks it on the incident in tripl, under Alerts.
```

The numbers under each sentence are for whoever set the alert up, and so is the last-but-one line: which rule fired, which
scan read the data, and where the message went. A project can also collect a
day's alerts into one **digest**, grouped as *down*, *up*, *new* ("usually a
launch, not a breakage") and *drift* ("the data changed shape, not volume").

**A quiet day sends nothing.** There is no "all clear" message.

On Monday morning, a Slack or email channel may also receive the **weekly
digest** for the project. It says so in its first lines: it is for reading,
and anything urgent arrives as a separate alert.

## What is expected of you

Read what broke. If you know the cause, say so: an editor marks it on the
incident, a viewer tells an editor.

The link opens the incident in **Alerts › Inbox**, one click from the chart. If
you are an **editor** of the project, you choose what happened:

| You think | Press | What it does |
| --- | --- | --- |
| I'm on it | **Acknowledge** | No more messages about this incident while it lasts; the row says you have it. |
| It's over | **Resolve** | The same silence, read by the next person as "this is over". |
| Don't tell me before a given time, whatever happens | **Mute 1h / 24h / 7d** | No messages for exactly that long. |
| The alert was wrong | **False positive** | Silences it and makes detection stricter for that event, for good. |

**An incident nobody handles stays open**, and the rule can alert again.

If you are a **viewer**, you only read: the Inbox shows the incident without the
buttons, and an editor of the project, or an owner or admin of the
organization, acts on it. Settings → **Members** lists the organization's
owners and admins.

Details: [Silencing an incident](./alerting.md#silencing-an-incident).

## When you are added

When someone adds you to a project, your notification bell says **You were
added to *project* as *role***, with the one sentence on what tripl is for and
a link to the project's Home. The same notice arrives by email unless you
turned mention emails off. Whoever added you may also have subscribed you to
the event types you will work on, so their signals reach your bell from the
first day.

An invitation can name a project too. Its page says **You will start in the
project *name***, and may carry a short note from the person who invited you.
Once you accept, tripl opens that project's Home.

## If you see no project

An invitation brings you into the **organization**, and into a project only
when it names one. Unless the organization gives every member access by
default, you see a project only once someone adds you to it, as an editor or a
viewer, under **Project settings → Access**. Ask the person who invited you.

## Getting messages about your own events

The channel is for the whole team. To be told personally about the events you
work with, open one and press **Watch**: its signals then reach your
notification bell too. See [Notifications & watching](./notifications.md).

## Where to go next

- **[Start here](./start-here.md)**: what tripl is and what a week with it looks
  like.
- **[Concepts](./concepts.md)**: every word in the product, in plain language.
- **[Investigate a signal](../how-to/investigate-a-signal.md)**: from a message
  to the cause.
