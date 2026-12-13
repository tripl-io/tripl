"""Validating tracking calls and captured payloads against the plan (``tripl check``).

A POST that READS: the route writes nothing, and any project member, viewers
included, may call it. It is still a POST because a batch of up to
``MAX_ITEMS`` items does not fit in a query string.

``?branch=`` follows the rule every plan read follows (see ``api/branches.py``):
omitted means the live main plan. ``?revision=`` names a stored plan revision
to validate against instead (never with ``branch``); the answer's ``plan`` then
says which revision judged the calls (``answering_plan``).

``?merge_with_main=true`` with a branch judges the calls against the branch
merged into main as main is now: what the branch changed from the branch,
everything else from current main. The answer's ``plan.merged_with_main`` says
whether that was done, why not, and which fields both sides changed
(``merged_with_main``); an instance older than the parameter leaves the key
out, and judged the calls against the branch as it stands.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from tripl_cli.api.request import ApiRequest
from tripl_cli.model import JsonDict, JsonList, page_items

VALIDATE = "/projects/{slug}/plan/validate"

ENDPOINTS: tuple[tuple[str, str], ...] = (("post", VALIDATE),)

# Every key a validate item may carry (``PlanValidationItemIn``). The route
# ignores any other key without a word, so a caller that sends raw payloads
# would read an empty verdict as "ok"; checking against this set catches that.
ITEM_KEYS = frozenset({"ref", "event_type", "name", "fields", "properties", "complete"})

# Seconds a ``merge_with_main`` request may take: it builds two snapshots, so it
# is slower than a plain validate.
MERGE_TIMEOUT_SECONDS = 60.0

# The route's own cap on one request body. The CLI splits a larger run into
# batches of at most this many items rather than letting the route answer 422.
MAX_ITEMS = 5000

# A batch's own cap on the size of its encoded body. The instance refuses any
# body over ``max_request_body_mb`` with a 413 before the route sees it; that
# setting is 2 MiB by default and never below 1 MiB, so batches are cut below
# the lowest value it can take. 5000 items of a few hundred bytes each are over
# it, so the item cap alone does not keep a run under the limit.
MAX_BODY_BYTES = 1_000_000

# The route's per-item bounds (``PlanValidationItemIn``). The CLI enforces them
# before sending, so one oversize captured value becomes a warning on its own
# line instead of a 422 that fails the whole batch.
NAME_MAX_LENGTH = 500
EVENT_TYPE_MAX_LENGTH = 100
# Separately for ``fields`` and for ``properties``.
MAX_FIELDS = 200
FIELD_KEY_MAX_LENGTH = 255
FIELD_VALUE_MAX_LENGTH = 2000


def validate(
    slug: str,
    items: Sequence[Mapping[str, Any]],
    *,
    branch: str | None = None,
    revision: str | None = None,
    strict: bool = False,
    merge_with_main: bool = False,
    timeout: float | None = None,
) -> ApiRequest:
    """One batch. ``items`` is sent as given, so it must already be at most ``MAX_ITEMS``.

    ``strict`` asks the route to note values set at runtime as ``info`` findings;
    it is left off the wire when false, the route's default. So is
    ``merge_with_main``, which only means something with ``branch``.
    ``timeout`` replaces the per-request timeout for this one request.
    """
    if len(items) > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} items per validate request, got {len(items)}")
    body: JsonDict = {"items": [dict(item) for item in items]}
    if strict:
        body["strict"] = True
    return ApiRequest(
        "POST",
        VALIDATE.format(slug=slug),
        params={
            "branch": branch,
            "revision": revision,
            "merge_with_main": True if merge_with_main else None,
        },
        json_body=body,
        timeout=timeout,
    )


def batches[T](
    items: Sequence[T], size: int = MAX_ITEMS, *, max_bytes: int | None = None
) -> list[Sequence[T]]:
    """``items`` cut into consecutive runs of at most ``size``. Empty in, empty out.

    With ``max_bytes``, a run also ends before the items' encoded JSON would
    pass that many bytes (``encoded_size``: an upper bound on what any
    supported httpx sends). An item over ``max_bytes`` on its own still goes,
    in a run of its own.
    """
    if size < 1:
        raise ValueError("batch size must be at least 1")
    if max_bytes is None:
        return [items[start : start + size] for start in range(0, len(items), size)]
    runs: list[Sequence[T]] = []
    start = 0
    used = 0
    for index, item in enumerate(items):
        # +2 for the ", " that separates it from the item before.
        cost = encoded_size(item) + 2
        if index > start and (index - start >= size or used + cost > max_bytes):
            runs.append(items[start:index])
            start, used = index, 0
        used += cost
    if start < len(items):
        runs.append(items[start:])
    return runs


def encoded_size(item: Any) -> int:
    """At least the bytes ``item`` takes in a request body, whichever httpx sends it.

    httpx 0.28 encodes compact UTF-8; 0.27, which ``pyproject.toml`` still
    allows, uses ``json.dumps`` defaults: every non-ASCII character escaped as
    ``\\uXXXX`` and a space after each ``,`` and ``:``. Those defaults are never
    shorter than the compact form, so measuring with them bounds both.
    """
    return len(json.dumps(item, default=str))


def answering_plan(payload: Any) -> JsonDict:
    """The response's ``plan``: ``revision``, ``plan_hash``, ``created_at``; ``{}`` when absent.

    Absent means an instance older than the ``revision`` parameter, which
    ignored it and judged the calls by the live plan.
    """
    plan = payload.get("plan") if isinstance(payload, dict) else None
    return plan if isinstance(plan, dict) else {}


def verdicts(payload: Any) -> JsonList:
    """The per-item verdicts of one response, in the order the route answered them."""
    return page_items(payload)


def merged_with_main(plan: JsonDict) -> JsonDict | None:
    """``plan.merged_with_main`` of an answer: what ``?merge_with_main=true`` did.

    ``None`` when the key is missing or null: an instance older than the
    parameter, which ignored it (or a request that did not ask).
    """
    merged = plan.get("merged_with_main")
    return merged if isinstance(merged, dict) else None
