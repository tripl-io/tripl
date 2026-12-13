---
name: instrument-tracking-plan
description: Instrument the analytics for one task end to end against a tripl tracking plan. Finds the plan branch for the task (often named after the tracker ticket, such as ABC-123), lists the events and fields planned there that the code does not send yet, adds the tracking calls (through `tripl codegen` typed helpers or the project's own wrapper from `.tripl/check.yml`), runs `tripl check` until it reports no errors, and writes the merge request summary. Use when asked to "add analytics", "add tracking", "instrument events", "implement the tracking plan", "send the events for ABC-123", "fix tripl check", or to implement events an analyst planned in tripl, even when tripl is not named but the repository has a `.tripl/check.yml`.
license: Apache-2.0
---

# Instrument a task's analytics from the tripl plan

The plan in tripl says which events and fields a task needs. This skill takes
those from the task's plan branch into the code and proves the result with
`tripl check`. Every command and tool named here is listed, with its flags, in
[references/commands.md](references/commands.md).

## Ground rules

- **Never invent an event, field or value.** Send only what the plan holds. When
  the code needs something the plan lacks, stop and ask the analyst to add it to
  the task's plan branch. Do not ship it and suppress the finding.
- **Do not edit the plan unless the user asks you to.** Even then, write only on
  an open plan branch, never on main: the MCP write tools need a `tk_w_` key
  and refuse to run without a `branch_id` unless the server operator turned that
  off. Merging a plan branch is a human decision made in the tripl app.
- **A read-only `tk_r_` key is enough** for everything below except plan edits.
- **Values known only at run time stay dynamic.** Pass the variable. Do not
  hard-code a plan value to satisfy the check.
- Do not hand-edit files that `tripl codegen` wrote. Regenerate them.

## Before you start

You need one of two ways to read the plan:

- **The tripl MCP server** (`tripl-mcp`) connected to your agent, or
- **The `tripl` CLI** (`uvx tripl …` or `pip install tripl`) with
  `TRIPL_BASE_URL` and `TRIPL_API_KEY` set. `tripl whoami` shows the key's scope
  and project; `tripl doctor` checks the connection.

You run `tripl check` and `tripl codegen` with the CLI in either case. Read
`.tripl/check.yml` (or `.tripl/check.yaml` / `.tripl/check.json`) at the
repository root or above the code you change. It names the `project` slug, the
event types this repository sends and the functions that send them, and may set
`plan_branch_pattern` or `branch_if_exists`. With no check configuration the
repository is not set up for `tripl check`. Say so and stop: setting it up is
its own task (`tripl check --list` is where it starts).

## 1. Find the task's plan branch

1. Take the task key from the user, or from the git branch
   (`git branch --show-current`, for example `feature/ABC-123_new-paywall`). If
   the config has `plan_branch_pattern`, it is the regular expression that
   finds the plan branch name inside the git branch name.
2. List the plan branches. MCP: `list_branches(slug)`. CLI:
   `tripl plan branches --project SLUG`.
3. Pick the branch with exactly that name. It must be open: status `draft`,
   `ready_for_review`, `changes_requested` or `approved`.

- **No branch with that name:** ask the user which branch it is, or whether the
  events are already on main.
- **The branch is merged:** its events are on main. Work against main (pass no
  branch).
- **The branch is closed:** the plan change was rejected. Stop and ask.
- **`behind base` (CLI) / `behind_base` (MCP diff):** fine for you, since
  `tripl check` and `tripl codegen` read an open branch merged with current
  main. Mention it in the summary so the analyst can update the branch.

## 2. List what the code must send

Start from what the branch changed, then subtract what the code already sends.

**With MCP:**

1. `get_branch_diff(slug, branch_id)`: keep the entries with `kind` `added` or
   `changed` and `entity_type` `event`. Also keep `field_definition`,
   `variable` and `event_type` entries whose `parent` is an event type listed
   under `event_types` in the check config: a new allowed value, a renamed
   field or a new required field arrives as one of these, not as an `event`
   entry. Map each to the events and calls it affects with
   `get_event_type_fields` or `get_variable_values` before you write the list.
   Read `renames` before you treat a removal as a deletion: a rename is a
   removal beside an addition.
2. For each event: `get_event(slug, event_id, branch_id)` for its field values,
   status and description (the description usually says when it fires);
   `get_event_type_fields(slug, event_type_id, branch_id)` for required fields
   and allowed values; `get_event_properties(slug, event_id, branch_id)` for its
   properties. `get_variable_values(slug, variable_id, branch_id)` gives a
   property's allowed values.
3. Before you rename, deprecate or remove an event or property in code or in
   the plan, `get_dependencies(slug, kind, entity_id)` lists the metrics, alert
   rules and other plan objects that use it.
4. Team notes for agents may hold conventions: `list_docs(slug, audience="agent")`,
   then `read_doc(slug, scope, path)`; or `search_docs(slug, q)`.

**With the CLI** (there is no diff command):

1. Scope the task with two runs, `tripl check --coverage --json` (main) and
   `tripl check --branch PLAN_BRANCH --coverage --json`. In the document,
   `coverage.not_found` lists planned events that no scanned call sends, and
   `coverage.maybe_dynamic` those a call the scan could not fully read may
   send. `not_found` covers the whole plan, not only the branch: it includes
   events on main for a long time that another platform or repository sends.
   The task's events are those in the branch's `not_found` that main's does
   not list. (`tripl events list --branch PLAN_BRANCH --json` against
   `tripl events list --json` gives the same difference.) Ask the user before
   you instrument anything outside that difference. Coverage counts only
   events with status `ready_for_dev`, `implemented` or `live`.
2. If the team records the ticket in a meta field,
   `tripl events list --project SLUG --branch PLAN_BRANCH --meta-value ABC-123`
   finds the task's events whatever their status.
   `--status draft --status in_review` finds events still in draft or in
   review, which coverage leaves out.
3. `tripl events show EVENT_ID --project SLUG --branch PLAN_BRANCH` for one
   event; `tripl plan fields EVENT_TYPE --project SLUG --branch PLAN_BRANCH` for
   its type's fields; `tripl plan search QUERY --project SLUG --branch PLAN_BRANCH`
   when you only have a phrase.
4. Team notes: `tripl docs ls --project SLUG --audience agent`, then
   `tripl docs cat PATH --project SLUG --scope SCOPE`, with SCOPE
   (`project` or `organization`) taken from the note's row in the listing.

Then:

- An event whose type has no entry under `event_types` in the check config is
  sent from another repository, or the config is incomplete. Ask before you
  instrument it here.
- An event still in `draft` or `in_review` may not be final. Implement it
  only if the user says so, and note it.
- Changed events matter too: a new allowed value, a renamed field or a new
  required field can mean existing calls must change.

Write the list down: event, event type, fields with the values to send, and
where it fires. Ask the user about anything the plan leaves unclear,
especially where in the code the event fires.

## 3. Add the tracking calls

Find out how this repository sends each event type, in this order:

1. **Generated code.** If the event type has a `codegen` block in the check
   config, regenerate from the plan branch and use the generated API:

   ```bash
   tripl codegen --branch PLAN_BRANCH
   ```

   Commit the regenerated files with the change. The generated enums and types
   make a wrong value a compile error. If the repository already runs
   `tripl codegen --check` in CI, it stays green once the plan branch merges.
2. **The project's wrapper.** Otherwise call the function the config lists
   under `event_types.<type>.calls` (`function`, `pattern` or `objc_selector`),
   passing each plan field through the argument the config maps to it (`args`,
   `positional`, `name_arg`, `properties_arg`). Copy the shape of an existing
   call of the same wrapper (search the code for the function name) and reuse
   the constants or enums the config's `enums:` files declare.

Write plan values so the scan can read them: string literals, enum cases or
constants, not values assembled at run time. A value that really is known only
at run time (an id, a price) goes in as the variable. `tripl check` counts it
as dynamic and does not fail on it.

## 4. Check until there are no errors

Run the check against the plan branch, limited to what this change adds:

```bash
tripl check --branch PLAN_BRANCH --new-from-rev "$(git merge-base origin/main HEAD)" --coverage
```

When the config sets `plan_branch_pattern`, you can pass the git branch instead
and let the pattern find the plan branch:
`--branch-if-exists "$(git branch --show-current)"` in place of `--branch`. It
falls back to main without failing, so read the `Plan branch …` line it prints.

Exit codes: `0` no failing finding, `1` findings (or a refused request), `2`
configuration or usage error, `4` instance unavailable. Fix each error at its
call by its code:

| Code | Usual fix |
|------|-----------|
| `unknown_event` | A typo, or the event is not on this plan branch. Compare with the plan; never add the event yourself. |
| `value_not_allowed` | Send one of the allowed values the plan lists. |
| `unknown_field` | A misspelled key, or a field the plan does not define. Ask the analyst rather than keep it. |
| `wrong_type` | Send the JSON type the plan gives the property. |
| `deprecated_event` | New code should not send it. Ask which event replaces it. |
| `unknown_event_type` | The check config names a type the plan lacks. A config problem, not your call. |

If a call you added does not show up, or a value reads as dynamic when it is
a constant, `tripl check --list` shows what the scan reads from each call and
why a value is not read. It needs no key and sends nothing.

Run it again until it exits `0`. The coverage report should no longer list the
task's events as not found.

**Suppressing** a finding with
`// tripl-check-ignore[<code>] -- <reason>` at the call is for a deliberate
exception the user agrees to, such as a debug-only event that never reaches
production. It is not a way to get a missing plan entry past the check. A
marker with no reason suppresses nothing.

## 5. Summarise for the merge request

Generate the analytics part of the description:

```bash
tripl check --branch PLAN_BRANCH --new-from-rev "$(git merge-base origin/main HEAD)" --format markdown
```

Add to it:

- **Instrumented:** each event, its file and line, and the plan branch it came
  from.
- **Sent as dynamic:** the fields whose value is known only at run time, and
  where the value comes from.
- **Not done:** planned events left out and why (sent from another repository,
  still a draft, unclear placement), and questions for the analyst.
- **Suppressed:** each `tripl-check-ignore` marker with its reason.
- **Merge order:** merge the plan branch in tripl before this code. Merged
  first, the code fails `tripl check` against main with `unknown_event` until
  the plan catches up.
