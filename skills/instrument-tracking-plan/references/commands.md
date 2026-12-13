# Commands and tools this skill uses

Every name below exists in the tripl CLI (`tripl --help`, `tripl <command> --help`)
or in the `tripl-mcp` tool list. Full documentation: the
[CLI reference](https://docs.tripl.io/run/cli) and the
[MCP server page](https://docs.tripl.io/integrate/mcp-server).

## Connection

| Setting | Meaning |
|---------|---------|
| `TRIPL_BASE_URL` | The tripl instance, such as `https://tripl.example.com`. Read by the CLI and the MCP server alike. |
| `TRIPL_API_KEY` | `tk_r_…` (read-only, enough for this skill) or `tk_w_…` (also writes). |
| `TRIPL_PLAN_BRANCH` | Plan branch for `tripl check` and `tripl codegen` when neither `--branch` nor `--branch-if-exists` is given. It behaves like `--branch-if-exists` (falls back to main when there is no such open branch) and overrides `branch` and `branch_if_exists` in the config. |
| `TRIPL_PLAN_BRANCH_PATTERN` | Regular expression that finds the plan branch name inside the `--branch-if-exists` or `TRIPL_PLAN_BRANCH` name. Overrides `plan_branch_pattern` in the config. |
| `TRIPL_MCP_ALLOW_MAIN` | MCP server only. `1` lets plan writes run without a branch. Leave it unset. |

## CLI: reading the plan

All take `--project SLUG` and print one JSON document with `--json`.

| Command | Use |
|---------|-----|
| `tripl whoami` | The account, organization and scope behind the key. |
| `tripl doctor` | Check the URL and key work. |
| `tripl plan branches` | Plan branches: id, name, status, changes ahead, `behind base`. |
| `tripl plan types [--branch REF]` | Event types. |
| `tripl plan fields <event-type> [--branch REF]` | One event type's fields: type, required, enum options. |
| `tripl plan search <query> [--branch REF] [--type TYPE] [--limit N]` | Find an event, field or property by phrase. |
| `tripl events list [--branch REF] [--status STATUS] [--meta-value TEXT] [--field-value TEXT] [--search TEXT] [--event-type ID] [--limit N] [--offset N]` | Events by filter. `--status` repeats. `--meta-value` matches a ticket key held in a meta field. |
| `tripl events show <event-id> [--branch REF]` | One event with its field values by name. |
| `tripl docs ls [--audience {human,agent,both}] [--scope {project,organization,all}]` | Team notes. |
| `tripl docs cat <path> [--scope {project,organization}]` | One note. |

`--branch` takes a plan branch name or id, matched exactly.

## CLI: generating and checking code

| Command | Use |
|---------|-----|
| `tripl codegen [--branch REF \| --branch-if-exists REF] [--plan-branch-pattern REGEX] [--lang LANG] [--out DIR]` | Write typed tracking code for the event types with a `codegen` block. |
| `tripl codegen --check` | Exit 1 when the generated files differ from the plan. |
| `tripl check --list` | Scan only: what each call reads and why a value is not read. No key, nothing sent. |
| `tripl check [--branch REF \| --branch-if-exists REF] [--plan-branch-pattern REGEX]` | Validate the tracking calls against the plan. |
| `tripl check --new-from-rev REF` | Fail only on findings new since commit `REF`. |
| `tripl check --coverage` | Also list planned events (`ready_for_dev`, `implemented`, `live`) no scanned call sends. In `--json`: `coverage.not_found`, `coverage.maybe_dynamic`, `coverage.not_scanned`. |
| `tripl check --format markdown` / `--report markdown=PATH` | The merge request note: events added, changed and removed, and failing findings. |
| `tripl check --strict` | Also fail on warnings and list values the scan could not read. |
| `tripl check --check-config PATH` | Read another check config than the nearest `.tripl/check.yml`. |

Exit codes of `tripl check`: `0` passes, `1` findings or a refused request,
`2` configuration or usage error, `4` instance unavailable.

Suppression marker, at the call: `// tripl-check-ignore[<code>] -- <reason>`,
or `<code>:<field>` to waive one field only.

## MCP tools

Read tools (any key):

| Tool | Arguments |
|------|-----------|
| `list_projects` | — |
| `list_branches` | `slug` |
| `get_branch_diff` | `slug, branch_id`: entries with `entity_type`, `kind` (`added`, `changed`, `removed`), `name`, `entity_id`, `field_changes`; plus `renames` and `behind_base` |
| `validate_payloads` | `slug, payloads, branch_id?, revision_id?, merge_with_main?, strict?, complete?`: at most 50 payloads and 200 KB; each payload has only `ref`, `event_type`, `name`, `fields`, `properties`, `complete` |
| `get_dependencies` | `slug, kind, entity_id, depth?, branch_id?`: `kind` is `event`, `event_type`, `field`, `variable` (a property), `metric`, `fact_table`, `alert_rule` or `relation`; answers `upstream` and `downstream` edges |
| `search_plan` | `slug, q, types?, limit?, branch_id?` |
| `list_events` | `slug, search?, status?, tag?, field_value?, meta_value?, event_type_id?, …, branch_id?` |
| `get_event` | `slug, event_id, branch_id?` |
| `get_event_properties` | `slug, event_id, branch_id?` |
| `list_event_types` | `slug, branch_id?` |
| `get_event_type_fields` | `slug, event_type_id, branch_id?` |
| `list_variables` | `slug, branch_id?, offset?, limit?` |
| `get_variable_values` | `slug, variable_id, branch_id?` |
| `list_docs` | `slug, scope?, audience?` |
| `read_doc` | `slug, scope, path, lang?` |
| `search_docs` | `slug, q, scope?, limit?` |

A read with `branch_id` answers the branch as it stands, without what main
gained since it opened. `tripl check` and `tripl codegen` read an open branch
merged with current main.

Write tools (`tk_w_` key; this skill uses them only when the user asks for a
plan change): `create_event` and `update_event` require `branch_id`. In
`update_event`, `field_values` and `meta_values` replace the whole list.
