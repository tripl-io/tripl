---
title: Running a public demo
sidebar_position: 8
---

# Running a public demo

:::info Enterprise
A public demo is part of the [Enterprise edition](../editions.md): the
`PUBLIC_DEMO` switch, the pool of demos seeded ahead of time and the nightly
purge of idle organizations are its package's, and a public demo runs hosted.
Its recipe is documented with that edition.
:::

A public demo is a tripl instance anyone can sign in to with Google and try on
generated demo projects. Every visitor gets an organization of their own, and
whatever would reach outside the instance is refused: connecting a warehouse,
delivering alerts outside the app, filing tracker tickets, AI.

## The demo warehouse and the pool

Every demo on the instance reads the same [demo
warehouse](../use/demo-workspace.md#the-demo-warehouse), so a public demo
prepares no data per visitor: a demo's plan is written and its history collected
from the warehouse when it is created. What grows with visitors is tripl's own
database, and the daily prune keeps each demo's observed rows inside the
warehouse's retention.

Building a demo takes about half a minute of worker time before it opens, and
a few more minutes after, filling in the older history while the visitor
looks around, newest day first, so the charts grow back from the last two days
one day per replay job (one worker task each, so a busy instance queues them rather than
stalling). Keep a small pool seeded
ahead of time, so a visitor gets one at once: `DEMO_POOL_SIZE=2` or `3` covers
visitors arriving minutes apart, and the pool refills after each claim. A larger
pool mostly spends worker time seeding demos nobody claims before
`DEMO_POOL_MAX_AGE_HOURS` discards them. Run the warehouse on PostgreSQL rather
than the in-memory engine (**Settings → Instance → System** says which one demos
use): the in-memory engine regenerates rows in each worker process, which a busy
instance pays for on every collection.

### A server of its own for the warehouse {#warehouse-server}

On a public demo, strangers write the SQL the warehouse runs: a scan's query, a
fact table, a SQL metric, a preview. The reader role they share cannot write,
cannot see or signal other sessions, and is held to 15 seconds a statement,
small sorts and bounded spills to disk. But PostgreSQL has no setting that caps
a statement's memory: an aggregate's state or one long value can take a
gigabyte, and on the server tripl's own database lives on, the kernel's OOM
killer would restart that database with it.

So with `DEMO_WAREHOUSE_MODE=auto`, a public demo leaves a warehouse on tripl's
own server alone: `migrate` provisions nothing there, the writer stays idle,
demos run on the in-memory engine, and **Settings → Instance → System** says
why. Give the warehouse a PostgreSQL server of its own with a memory limit,
and name it in `DEMO_WAREHOUSE_URL`; a statement that exhausts that limit
restarts the warehouse's server only, and the demos' next collection retries.
In compose, a second PostgreSQL service does it:

```yaml
services:
  demo-warehouse-db:
    image: pgvector/pgvector:0.8.7-pg18-trixie  # the stack's own image
    environment:
      POSTGRES_DB: tripl_demo
      POSTGRES_USER: tripl_demo
      POSTGRES_PASSWORD: ${DEMO_WAREHOUSE_DB_PASSWORD:?set it in .env}
    volumes:
      - demo-warehouse:/var/lib/postgresql
    mem_limit: 1g
    cpus: 1
    restart: unless-stopped
    logging:  # rotated like the stack's own services
      driver: json-file
      options:
        max-size: "10m"
        max-file: "5"
volumes:
  demo-warehouse:
```

and, for the api, the worker and beat:

```bash
DEMO_WAREHOUSE_URL=postgresql://tripl_demo:<password>@demo-warehouse-db:5432/tripl_demo
```

`tripl_demo` is that server's superuser, so `migrate` provisions the reader
with every limit, the revoked functions included. `DEMO_WAREHOUSE_MODE=postgres`
overrides the rule and reads a warehouse on tripl's own server anyway: an
operator's explicit choice, for a demo whose visitors are trusted.

## What the instance keeps {#storage}

A public demo runs for months, and every visitor writes to it, so what it
stores has to stop growing on its own:

- **A demo's history.** The daily prune deletes a demo's rows older than the
  warehouse's retention (`DEMO_WAREHOUSE_RETENTION_DAYS`): its collected
  series and anomalies, alerts and inbox entries of incidents that ended,
  notifications, triage of signals that are gone, release markers, and the
  scan previews and dry runs a visitor ran. The demo's plan stays, and so does
  what a person decided that still applies: an incident left muted or
  acknowledged, a mute on a signal, a marker someone drew. An incident muted
  with no end also keeps its last alert, so it stays in the inbox and can be
  unmuted. The daily plan-health snapshots of a demo go after the same
  horizon; those of every other project keep their 400 days. Previews and dry
  runs of every project go after `SCAN_PREVIEW_RETENTION_DAYS` anyway.
- **Attachments and comments.** An event holds at most 50 attachments (images
  and Figma links together) and an attachment's thread at most 500 comments;
  past that the server answers 409.
- **Uploads.** A visitor cannot upload images to an event's **Photos & specs**:
  the server refuses the upload and the app does not offer it. Attaching a
  Figma link (a URL, no file) still works, as on the demo's own events.
- **Container logs.** The compose stack rotates every container's log
  ([Container logs](./deployment.md#container-logs)); a service you add in a
  `compose.override.yaml`, such as the warehouse's server above, needs
  `logging:` of its own (an override file cannot use `compose.yaml`'s anchor).
- **Visitors' organizations.** These are deleted only by the nightly purge of
  idle organizations, which is off until `IDLE_ORG_RETENTION_DAYS` is set.
  Set it on a public demo, or its database grows with every visitor.

## Semantic search

Demo projects search by meaning out of the box, from embedding vectors bundled
with the release for the demo's own text and its suggested queries (`purchase
funnel`, `money back`); other queries fall back to keyword matching. For semantic search on any query, the operator sets
`PUBLIC_DEMO_SEARCH_EMBEDDINGS=true` alongside `SEARCH_EMBEDDINGS_ENABLED=true`
and an embeddings key: a public demo otherwise drops that key with every other
AI credential. What visitors type into search, and the demo projects' text,
then go to the embedding provider on the operator's key, so use a key of its
own with a budget cap set at the provider. Generative AI stays off either way.

## Signing in

The sign-in page of a public demo offers **Continue with Google** and nothing
else: no email and password form, no single sign-on panels, no sign-up tabs.
The operator's own accounts still have passwords; they sign in at
`/auth?mode=password`, which shows the full form. The address is not linked from
anywhere in the app.

## Share a demo with colleagues

On a public demo an invitation is a link only (no email) and always grants
**Member**. The colleague signs in with Google using the invited address, then
opens the link and accepts it. They keep their own workspace and gain
**Viewer** access to the inviting organization's demo projects: those ready when
they accept, and each demo generated in that organization later. A project role
they already had is kept.

## Settings

Settings offers a visitor only what the demo takes. The organization's own
**Email**, **AI**, **Semantic search**, **Photo storage**, **Trackers** and **Limits** are left
out of the rail and both command palettes, as are, with the Enterprise edition,
**Single sign-on**, **Provisioning** and **Audit webhook**: the server refuses
every change to them on a public demo. Opened by its address, such a page says
the demo does not offer it and links to the quick start instead of showing a
form whose every save is refused.

Every edition can generate a demo project for a team to try tripl on
(**Generate demo project**); that is not a public demo.
