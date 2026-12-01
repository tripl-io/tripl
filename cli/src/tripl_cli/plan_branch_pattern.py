"""``plan_branch_pattern``: the plan branch name inside a longer git branch name.

Teams often name a plan branch after the tracker task (``ABC-123``) while the
git branch carries a prefix and a slug (``feature/ABC-123_new-paywall``). An
exact match never hits, so every merge request would be checked against main.
The pattern is a regular expression applied to the name a run asks for with
``--branch-if-exists``, ``TRIPL_PLAN_BRANCH`` or ``branch_if_exists``; its first
match (group 1 when the pattern has a group) is the plan branch looked up.
``--branch`` and ``branch`` stay exact: they name a branch that must exist.

Case: a regex can match regardless of case (``(?i)``) but cannot rewrite it, so
a name the pattern produced is looked up exactly first and then, when no
branch has exactly that name, case-insensitively when exactly one branch
matches that way (``abc-123`` finds ``ABC-123``). Tracker keys are
case-insensitive, and an extra option to upper-case would be one more key,
variable and template input for that one need. A name given without a pattern
is still matched exactly.

The name is the untrusted part (anyone who pushes a branch picks it); the
pattern is the team's own, like the rest of the check config. Names longer
than ``MAX_NAME`` are not matched at all, which bounds the work a pattern does;
a pattern with nested quantifiers can still be slow, so keep it simple.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from tripl_cli.errors import TriplConfigError

ENV_PLAN_BRANCH_PATTERN = "TRIPL_PLAN_BRANCH_PATTERN"
FLAG_PLAN_BRANCH_PATTERN = "--plan-branch-pattern"
CONFIG_KEY = "plan_branch_pattern"

# Longer than any branch name a team types; longer names are not matched.
MAX_NAME = 255


@dataclass(frozen=True)
class PatternMatch:
    """What the pattern made of the name a run asked for.

    ``match`` is None when the pattern found nothing in ``name``: the run then
    reads the main plan.
    """

    name: str
    pattern: str
    match: str | None

    @property
    def document(self) -> dict[str, str | None]:
        """``plan_branch.pattern`` in a JSON document."""
        return {"pattern": self.pattern, "name": self.name, "match": self.match}


def compile_pattern(text: str, where: str) -> re.Pattern[str]:
    """``text`` as a regex, or a configuration error (exit 2) naming ``where`` it came from."""
    try:
        return re.compile(text)
    except re.error as exc:
        raise TriplConfigError(f"{where}: {text!r} is not a regular expression: {exc}.") from None


def apply_pattern(pattern: re.Pattern[str], name: str) -> PatternMatch:
    """The plan branch name ``pattern`` finds in ``name``: group 1 if it has one, else the match."""
    found = None if len(name) > MAX_NAME else pattern.search(name)
    text: str | None = None
    if found is not None:
        text = found.group(1) if pattern.groups else found.group(0)
        text = (text or "").strip() or None
    return PatternMatch(name=name, pattern=pattern.pattern, match=text)
