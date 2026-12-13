---
title: Agent skill (instrument a task's analytics)
sidebar_label: Agent skill
description: Install the instrument-tracking-plan skill so Claude Code, Codex or another coding agent takes a task's events from its plan branch into the code and proves them with tripl check.
---

# Agent skill: instrument a task's analytics {#agent-skill}

An analyst plans a task's events on a plan branch. A developer, or the coding
agent working beside them, then has to send exactly those events, with the
fields and values the plan allows. The **`instrument-tracking-plan`** skill
teaches an agent that job, end to end:

1. Find the task's plan branch, usually named after the tracker task
   (`ABC-123`), the way [`tripl check`](./tripl-check.md#plan-branch-pattern)
   maps a git branch to it.
2. List the events and fields planned there that the code does not send yet,
   through the [MCP server](./mcp-server.md) or the CLI
   ([`tripl check --coverage`](./tripl-check.md#coverage), `tripl events list`).
3. Add the tracking calls: through the typed helpers
   [`tripl codegen`](./codegen.md) generates when the project uses them, else
   through the project's own wrapper as `.tripl/check.yml` configures it.
4. Run `tripl check` on the change ([`--new-from-rev`](./tripl-check.md#new-findings))
   until it reports no errors.
5. Write the merge request summary
   ([`--format markdown`](./tripl-check.md#summary)) plus what was left out:
   values known only at run time, suppressed findings and their reasons,
   questions for the analyst.

It keeps to the plan. The agent never invents an event: when the code needs
one the plan lacks, it asks the analyst to add it to the plan branch. It
does not edit the plan unless you ask, and then only on a branch. A read-only
`tk_r_` key is all it needs.

The skill lives in the repository at
[`skills/instrument-tracking-plan`](https://github.com/tripl-io/tripl/tree/main/skills/instrument-tracking-plan),
in the [Agent Skills](https://agentskills.io) format: a `SKILL.md` and a
command reference beside it. It is licensed under Apache 2.0, like the CLI and
the MCP server.

## What it needs {#requirements}

- A repository set up for `tripl check`: a `.tripl/check.yml` that names the
  project and the functions that send each event type. See
  [The config file](./tripl-check.md#config-file).
- The [`tripl` CLI](../run/cli.md) on the agent's path, with `TRIPL_BASE_URL`
  and `TRIPL_API_KEY` set. The agent runs `tripl check` and, when the project
  uses it, `tripl codegen`.
- Optional: the [tripl MCP server](./mcp-server.md) connected to the agent.
  With it the agent reads the plan branch's diff (`get_branch_diff`), each
  event and its fields directly, and what depends on an event or property
  (`get_dependencies`). Without it the agent reads the plan through
  `tripl check --coverage`, `tripl events list` and `tripl plan fields`.

A read-only key is enough for both. Create one as in
[Let an AI agent read the plan](../how-to/connect-an-ai-agent.md#1-create-a-key);
a key fenced to the one project the repository sends to is the safest choice.

## Install it in Claude Code {#claude-code}

Copy the folder into a skills directory. For yourself, in every repository:

```bash
git clone --depth 1 https://github.com/tripl-io/tripl.git /tmp/tripl-src
mkdir -p ~/.claude/skills
cp -R /tmp/tripl-src/skills/instrument-tracking-plan ~/.claude/skills/
```

For everyone who works on one app repository, commit it there instead, under
`.claude/skills/instrument-tracking-plan/`.

Claude Code picks the skill up in the next session. It uses it when a request
matches the skill's description ("add the analytics for ABC-123", "instrument
the events from the plan", "fix tripl check"), and you can also ask for it by
name.

To give it the MCP server as well:

```bash
claude mcp add tripl \
  -e TRIPL_BASE_URL=https://tripl.example.com \
  -e TRIPL_API_KEY=tk_r_... \
  -- uvx tripl-mcp
```

## Install it in Codex or another agent {#other-agents}

The skill is plain Markdown, so any agent that reads instructions from the
repository can follow it. Copy the folder into the app repository, for example
to `tools/agent-skills/instrument-tracking-plan/`, and point the agent's
instructions file at it. For Codex and other agents that read `AGENTS.md`:

```markdown
## Analytics

To add or change analytics tracking for a task, follow
tools/agent-skills/instrument-tracking-plan/SKILL.md. Never send an event
that the plan in tripl does not have.
```

An agent that supports Agent Skills natively loads the folder from its own
skills directory instead; see that agent's documentation for where it looks.
Add the MCP server through the agent's MCP settings as on the
[MCP server page](./mcp-server.md); the skill uses the CLI where the MCP
server is missing.

## Team conventions {#conventions}

The skill reads your team's [Docs notes](../use/docs-catalog.md) for agents
(`audience: agent`) before it writes code, through `list_docs` or
`tripl docs ls --audience agent`. A note there is the place for what the plan
cannot say: which screen owns which wrapper, how your team names constants,
which events another repository sends.

## In CI {#ci}

The skill gets a change to a green `tripl check` before you push it. The same
check on every merge request keeps it green when nobody runs the skill; see
[Check tracking code in CI](../how-to/check-tracking-in-ci.md). With a
[plan branch pattern](./tripl-check.md#plan-branch-pattern) the CI job checks
each merge request against its task's plan branch, the same branch the skill
worked from.
