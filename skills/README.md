# Agent skills

Skills that teach an AI coding agent to work with tripl. Each is a folder in
the [Agent Skills](https://agentskills.io) format: a `SKILL.md` with a name and
a description of when to use it, then the steps, and reference files beside it.

| Skill | What it does |
|-------|--------------|
| [instrument-tracking-plan](instrument-tracking-plan/SKILL.md) | Takes one task's events from its plan branch into the code: lists what is planned and not sent yet, adds the tracking calls, runs `tripl check` until it passes and writes the merge request summary. |

To install one in Claude Code, Codex or another agent, see
[Agent skill](https://docs.tripl.io/integrate/agent-skill) in the docs.

The skills are licensed under the Apache License 2.0 ([LICENSE](LICENSE)), like
the CLI and the MCP server, so you can copy them into your own repositories.
