---
title: Notifications & watching
sidebar_position: 10
---

# Notifications & watching

tripl tells you when something you care about changes: someone comments on an
event you work on, mentions you, asks an open question about your event, a
signal fires on a metric you watch, or a branch needs your review. Notifications
land in the **Notifications** tab of the bell in the top bar, and can also reach
you by email, one at a time or as a daily or weekly digest.

The bell holds two more things besides your notifications, and the activity
rail is a third, separate surface. Each has one owner, so the same event is not
listed twice:

| Surface | What it shows |
|---------|---------------|
| Bell › **Notifications** | What happened to things you watch, or that mention you, with read and unread |
| Bell › **Incidents** | Open incidents, Significant signals and failed alert deliveries (with Retry) |
| Activity rail | The project's most recent activity, newest first, with no read state |

The full table is in [Where things show up](./feature-reference.md#where-things-show-up).

This page covers what you watch and why, what notifies you, how to quiet a
thread, how @mentions work and how email delivery is set. Alert rules are a
separate mechanism for routing signals to team channels; see
[Alerting rules](./alerting.md). A Slack or webhook destination can also post a
changelog whenever a branch is merged, see
[plan changes](./alerting.md#plan-change-feed).

## Watching

You **watch** (subscribe to) individual things in a project:

| What | Where the Watch button is |
|------|---------------------------|
| An event | the event page's header, next to the event's name |
| An event type | the event type's page |
| A catalog metric | the metric's page |
| A plan branch | the branch's page |

Watching an event type brings the **signals**, **lifecycle findings** and
**open questions** on all of its events, so the owners of a type hear about
what matters on each of its events without watching every one. It does not
bring the ordinary comments and replies on those events: to follow an event's
discussion, watch the event itself (commenting on it does that for you).

**Watch** subscribes you by hand; **Unwatch** removes your subscription. Both
change only your own subscription and nobody else's.

### Automatic subscriptions

You do not have to watch everything by hand. tripl subscribes you when you
become involved:

| You become | You are subscribed to |
|------------|-----------------------|
| The **author** of an event (you created it) | that event |
| An **owner** of an event type | that event type (its events' signals, lifecycle findings and open questions) |
| The **owner** of a catalog metric | that metric (its signals) |
| A **commenter** (your first comment on an event) | that event |
| The **author** of a plan branch | that branch |
| A **reviewer** of a plan branch | that branch |

A subscription remembers every reason it exists (for example *author* and
*commenter*), plus *manual* when you pressed **Watch** yourself.

### Muting

While you are watching an event, event type, catalog metric or branch, the
**Watching** button opens a menu with **Mute** (or **Unmute**) and **Unwatch**;
an event's comment thread also carries a **Mute** toggle. Muting keeps your
subscription and leaves the item visible to you, but stops notifications about
it — including alert-rule owner notices and manual **Notify owners now** asks.
Direct comment **@mentions still reach you** on a muted event.

**Unwatch does not stop a rule that notifies owners, Mute does.** Unwatching
drops your subscription row, while muting records that you do not want
notifications about that event, event type or metric. To mute something you are
not currently watching, press **Watch**, then **Mute**.

## What notifies you

| Notification | Who receives it |
|--------------|-----------------|
| **New comment** or **reply** on an event | everyone watching the event (not the watchers of its event type) |
| **New comment** or **reply** on a plan branch | everyone watching the branch |
| **@mention** in any comment | the member you mentioned, whether or not they watch the event or branch, and even if they muted it |
| **Open question** on an event | the event's author and its event type's owners |
| **Signal** on an event, event type or metric | the people watching it; a signal on an event also reaches the watchers of its event type |
| **Lifecycle finding** opened on an event | the people watching the event or its event type |
| **Alert on something you own** (a rule that notifies owners) | owners of the matched event types or catalog metrics who have not muted the item and have not already been told about it |
| **A colleague asks you to look at an incident or a signal** | the current owners of the incident's or signal's event type or catalog metric, unless they muted it or are the person asking |
| **Branch review requested** | the reviewers you asked |
| A **reminder** that a branch review is still waiting | a reviewer who was asked and has not approved: after the request has waited 3 days, then at most once every 3 days. Never for a branch that is merged, closed or back in draft, never to someone removed as a reviewer, no longer a member of the project, or a viewer of it, never for a demo project, and never for a muted branch. A reviewer whose approval went stale after the branch changed is not reminded (the branch page shows the stale approval) |
| **Branch approved**, **branch merged** | the branch's author, its reviewers and everyone watching the branch |
| **You were added to a project** | the person someone else added to a project as an editor or a viewer |

A mention counts once: if a comment mentions you, you get the mention and not
also the plain comment or open-question notification for it.

Rules that apply to all of them:

- **You are never notified about your own action.** Your comment, your
  approval or your merge notifies other people, not you.
- **Members only.** A notification goes only to people who are members of the
  project at the moment it is sent. Someone who has watched an event and was
  later removed from the project receives nothing about it, and your
  notification list shows only projects you are currently a member of. The
  same check happens before every email.
- **Signals are rate-limited.** You get one notification for each new signal on
  what you watch, and at most one signal notification per watched entity every
  6 hours. A rule's notice and a signal notification about the same signal are
  one, so you are not notified twice in either order. A signal that is hidden,
  or already has a [verdict](./anomaly-detection.md#signal-verdicts), never
  notifies anyone.

Each notification has a short title and text and links to the place it is
about: the event, the thread, the metric or the branch.

## @mentions

In a comment box, type `@` to pick a project member from a list of the
project's members. The comment stores the mention in the form
`@[Name](user_id)`, and it is shown as a name chip. The mentioned member is
notified even if they do not watch the event.

Only mentions picked from the list count. Plain text such as `@anna` is not
read as a mention and notifies nobody. You can mention only members of the
project, and someone who has left the project by the time the comment is
posted is skipped.

## Reading notifications

Open the bell in the top bar. The **Notifications** tab lists your
notifications across all your projects, newest first, with the unread count on
the tab. Click a notification to go to what it is about. **Mark all read**
clears the unread count. The **Incidents** tab shows the open incidents, active
signals and failed alert deliveries described in
[Feature reference › Top-bar bell](./feature-reference.md#top-bar-alerts-bell).

## Email

Email is the only channel outside the app for now. Set it in **Profile ›
Notifications**:

| Setting | Options | Default |
|---------|---------|---------|
| **Email frequency** | **Off** (in the app only), **Instantly** (one email per notification), **Daily digest**, **Weekly digest** | **Daily digest** |
| **Email me when I am mentioned or asked to look at something** | on / off | on |

- **Instantly** emails each notification on its own, within about a minute of
  it being created.
- **Daily** and **Weekly** send one digest, grouping the notifications that
  are still unread and have not been emailed yet. A notification you have
  already read in the app is left out of the digest.
- **Email me when I am mentioned or asked to look at something** controls email
  for `@mentions` and manual **Notify owners now** asks separately from the
  frequency, so you can keep a quiet digest and still hear about them by email,
  or turn them off entirely. Alert-rule owner notices follow **Email frequency**.
- **You were added to a project** is emailed like a mention: at once, whatever
  the email frequency says, and never when mention emails are off. It names the
  project and your role, says in one sentence what tripl is for, and links to
  the project's Home.
- A notification is emailed at most once, whichever path sends it.
- Emails use the project organization's email settings (its own, or the
  platform's it inherits). Without SMTP only in-app
  notifications work: no email is sent, the Profile section says so, and your
  choices are kept for when SMTP is set up. See
  [Configuration](../run/configuration.md).

## Related pages

- [Feature reference](./feature-reference.md): the bell, the Watch buttons and
  the Profile section
- [Agent / API Guide › Notifications and subscriptions](../integrate/agent-api-guide.md#notifications)
- [Alerting rules](./alerting.md): routing signals to channels and notifying
  owners
