"""The agent skills name only commands and flags the parser has.

``skills/`` teaches a user's coding agent to run ``tripl check``, ``tripl
codegen`` and the plan reads. An agent follows those pages literally, so a
renamed verb or a dropped flag there is a command that fails on the user's
machine rather than a typo a reader skips over. Every ``tripl`` command line in
their code spans, and every flag after it, is read back against
``build_parser()``, and so is the docs page that installs them.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from tests.test_contract import REPO_ROOT, _command_paths, _leaf_parsers
from tripl_cli.cli import build_parser

SKILLS_ROOT = REPO_ROOT / "skills"
SKILL_DOCS_PAGE = REPO_ROOT / "website" / "docs" / "integrate" / "agent-skill.md"

# Flags of other programs the pages show beside a tripl command.
FOREIGN_FLAGS = frozenset({"--show-current", "--depth"})

_FENCE = re.compile(r"^[ \t]*```([^\n]*)\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)
# Fenced blocks whose lines are commands; a ```markdown block is prose.
_SHELL = frozenset({"bash", "sh", "shell", "console"})
_INLINE = re.compile(r"`([^`\n]+)`")
_COMMAND = re.compile(r"(?<![\w/-])tripl((?:\s+[a-z][a-z-]*)+)")
_FLAG = re.compile(r"(?<![\w-])--[a-z][a-z-]*")


def _pages() -> list[Path]:
    pages = sorted(SKILLS_ROOT.rglob("*.md"))
    assert pages, "found no skill pages - the walk is broken"
    return [*pages, SKILL_DOCS_PAGE]


def _code_segments(text: str) -> list[str]:
    """Each shell block line and each inline code span, as its own segment."""
    segments = [
        line
        for language, block in _FENCE.findall(text)
        if language.strip() in _SHELL
        for line in block.splitlines()
    ]
    return [*segments, *_INLINE.findall(_FENCE.sub("", text))]


def _invocations(segment: str, paths: set[str]) -> list[tuple[str, str]]:
    """``(command path, the rest of the segment)`` for each tripl command in it."""
    matches = list(_COMMAND.finditer(segment))
    found: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        path = "tripl"
        for word in match.group(1).split():
            if f"{path} {word}" not in paths:
                break
            path = f"{path} {word}"
        end = matches[index + 1].start() if index + 1 < len(matches) else len(segment)
        found.append((path, segment[match.start(1) : end]))
    return found


def _options(parser: argparse.ArgumentParser) -> set[str]:
    return {option for action in parser._actions for option in action.option_strings}


def test_every_tripl_command_line_in_the_skills_parses() -> None:
    parser = build_parser()
    paths = set(_command_paths(parser))
    leaves = _leaf_parsers(parser)
    wrong: list[str] = []
    for page in _pages():
        for segment in _code_segments(page.read_text(encoding="utf-8")):
            for path, rest in _invocations(segment, paths):
                if path == "tripl":
                    wrong.append(f"{page.name}: `{segment}` names no tripl command")
                    continue
                if path not in leaves:
                    # A group (`tripl plan`) followed by a word that is not one of its verbs.
                    if len(rest.split()) > len(path.split()) - 1:
                        wrong.append(f"{page.name}: `{segment}`: {path} has no such verb")
                    continue
                unknown = [f for f in _FLAG.findall(rest) if f not in _options(leaves[path])]
                unknown = [f for f in unknown if f not in FOREIGN_FLAGS]
                if unknown:
                    wrong.append(f"{page.name}: `{segment}`: {path} has no {unknown}")
    assert not wrong, "the skills name what the parser does not have:\n  " + "\n  ".join(wrong)


def test_every_flag_in_the_skills_belongs_to_some_command() -> None:
    """A flag shown away from its command (in prose, ``in place of `--branch` ``) is real too."""
    every = set().union(*(_options(leaf) for leaf in _leaf_parsers(build_parser()).values()))
    wrong = sorted(
        f"{page.name}: {flag}"
        for page in _pages()
        for segment in _code_segments(page.read_text(encoding="utf-8"))
        for flag in _FLAG.findall(segment)
        if flag not in every and flag not in FOREIGN_FLAGS
    )
    assert not wrong, f"the skills name flags no tripl command has: {wrong}"


def test_the_walk_finds_the_commands_the_skill_is_built_on() -> None:
    """Guards the regexes: a walk that finds nothing passes the two tests above."""
    paths = set(_command_paths(build_parser()))
    named = {
        path
        for page in _pages()
        for segment in _code_segments(page.read_text(encoding="utf-8"))
        for path, _ in _invocations(segment, paths)
    }
    assert {"tripl check", "tripl codegen", "tripl events list", "tripl plan branches"} <= named


def test_the_cli_path_scopes_not_found_to_the_branch() -> None:
    """``coverage.not_found`` spans the whole plan, so the skill diffs it with main."""
    text = (SKILLS_ROOT / "instrument-tracking-plan" / "SKILL.md").read_text()
    assert "covers the whole plan" in text
    assert "tripl check --coverage --json" in text
