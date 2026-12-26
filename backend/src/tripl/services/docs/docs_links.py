"""Links inside docs catalog notes (F22, GH #299; F24 part 2, GH #308).

A note links with ``[[kind:target]]`` plus an optional label
(``[[event:signup|the signup event]]``). Links inside fenced or inline code are
text, not links. The kinds:

* plan entities, by NAME: ``event``, ``event-type``, ``field`` (``NAME`` or
  ``EVENT_TYPE/NAME``), ``variable``, ``metric``, ``branch``, ``scan`` and
  ``data-source``;
* by id, so they survive renames and moves: ``doc`` (another note, with an
  optional ``#heading`` anchor), ``alert-rule`` (rule names are not unique) and
  ``user`` (an @mention, rendered ``@Name``).

A link is stored as written (``DocLink``) and resolved on every read, against
the project's MAIN branch for branched plan entities: a renamed event shows up
as a broken link with up to three relink suggestions instead of silently
pointing at a stale id. Routes match the search index's builders
(``services/search/search_documents.py``), so a link opens the same page a search hit
does. A link to a note the reader may not see resolves as ``unavailable`` and
names nothing (``services/docs/docs_link_targets.py``).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import cast

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.doc_file import DocFile, DocLink
from tripl.models.project import Project
from tripl.schemas.docs import (
    DocAudience,
    DocBacklinkItem,
    DocLinkKind,
    DocLinkResolution,
    DocLinkStatus,
)
from tripl.services.docs.docs_access import any_scope_filter, visible_docs_clause
from tripl.services.docs.docs_fences import blank, blank_fences
from tripl.services.docs.docs_paths import MAX_LINKS_PER_FILE

_KIND_BY_SYNTAX: dict[str, DocLinkKind] = {
    "event": "event",
    "event-type": "event_type",
    "field": "field",
    "doc": "doc",
    "variable": "variable",
    "metric": "metric",
    "alert-rule": "alert_rule",
    "branch": "branch",
    "scan": "scan",
    "data-source": "data_source",
    "user": "user",
}
SYNTAX_BY_KIND: dict[str, str] = {kind: syntax for syntax, kind in _KIND_BY_SYNTAX.items()}
#: Kinds stored by id; every other kind is stored by name.
ID_KINDS: frozenset[str] = frozenset({"doc", "alert_rule", "user"})

LINK_PATTERN = re.compile(
    r"\[\[("
    + "|".join(re.escape(syntax) for syntax in sorted(_KIND_BY_SYNTAX, key=len, reverse=True))
    + r"):([^\]|\n]{1,500})(?:\|([^\]\n]{1,200}))?\]\]"
)
_INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1", re.DOTALL)


@dataclass(frozen=True)
class ParsedLink:
    kind: DocLinkKind
    target: str
    qualifier: str | None
    label: str | None
    start: int
    end: int
    raw: str


def _strip_code(body: str) -> str:
    return _INLINE_CODE.sub(lambda match: blank(match.group(0)), blank_fences(body))


def canonical_id(text: str) -> str | None:
    """The canonical text of a UUID (lower case, hyphenated), or None."""
    try:
        return str(uuid.UUID(text.strip()))
    except ValueError:
        return None


def split_target(kind: DocLinkKind, value: str) -> tuple[str, str | None]:
    """``(target, qualifier)``.

    A field splits ``TYPE/NAME`` (the qualifier is the event type); a note link
    splits ``TARGET#anchor`` (the qualifier is the heading anchor). A target
    stored by id is written in its canonical form, so two spellings of one
    UUID are one link.
    """
    text = value.strip()
    if kind == "field" and "/" in text:
        qualifier, _, name = text.partition("/")
        if qualifier.strip() and name.strip():
            return name.strip(), qualifier.strip()
    if kind == "doc":
        target, _, anchor = text.partition("#")
        target = target.strip()
        return canonical_id(target) or target, anchor.strip() or None
    if kind in ID_KINDS:
        return canonical_id(text) or text, None
    return text, None


def raw_link(kind: str, target: str, qualifier: str | None) -> str:
    """The canonical reference text, without a label."""
    syntax = SYNTAX_BY_KIND.get(kind, kind)
    if kind == "doc":
        return f"[[doc:{target}#{qualifier}]]" if qualifier else f"[[doc:{target}]]"
    name = f"{qualifier}/{target}" if qualifier else target
    return f"[[{syntax}:{name}]]"


def extract_links(body: str) -> list[ParsedLink]:
    """Every plan link in ``body`` outside code, in order, at most ``MAX_LINKS_PER_FILE``."""
    searchable = _strip_code(body)
    links: list[ParsedLink] = []
    for match in LINK_PATTERN.finditer(searchable):
        kind = _KIND_BY_SYNTAX[match.group(1)]
        target, qualifier = split_target(kind, match.group(2))
        if not target:
            continue
        # Offsets match the original, where inline code in a label is intact.
        label = body[slice(*match.span(3))].strip() if match.group(3) else None
        links.append(
            ParsedLink(
                kind=kind,
                target=target,
                qualifier=qualifier,
                label=label or None,
                start=match.start(),
                end=match.end(),
                raw=body[match.start() : match.end()],
            )
        )
        if len(links) >= MAX_LINKS_PER_FILE:
            break
    return links


def rewrite_links_as_text(body: str) -> str:
    """Links as plain words, for the search index body.

    ``[[kind:name|label]]`` becomes ``name label``. A link stored by id becomes
    its label alone: a UUID is noise to the index, and a note's title must not
    reach another note's index entry (the reader of one may not see the other).
    """

    def _plain(match: re.Match[str]) -> str:
        kind = _KIND_BY_SYNTAX[match.group(1)]
        target, qualifier = split_target(kind, match.group(2))
        label = (match.group(3) or "").strip()
        if kind in ID_KINDS:
            return label
        parts = [qualifier, target, label]
        return " ".join(part for part in parts if part)

    return LINK_PATTERN.sub(_plain, body)


def parse_ref(ref: str) -> tuple[DocLinkKind, str, str | None]:
    """``kind:target`` as used by ``GET /docs/links?ref=``; ValueError when malformed."""
    syntax, sep, value = ref.partition(":")
    kind = _KIND_BY_SYNTAX.get(syntax.strip())
    if not sep or kind is None:
        raise ValueError(
            f"'{ref}' is not kind:target with kind one of {', '.join(_KIND_BY_SYNTAX)}"
        )
    target, qualifier = split_target(kind, value)
    if not target or len(target) > 500:
        raise ValueError(f"'{ref}' has no target")
    return kind, target, qualifier


@dataclass(frozen=True)
class LinkRef:
    kind: DocLinkKind
    target: str
    qualifier: str | None = None


def status_of(candidates: int) -> DocLinkStatus:
    return "broken" if candidates == 0 else "resolved" if candidates == 1 else "ambiguous"


#: At most this many current names are compared against a broken link.
MAX_POOL = 20_000

_NOUNS: dict[str, str] = {
    "event": "event",
    "event_type": "event type",
    "field": "field",
    "doc": "note",
    "variable": "variable",
    "metric": "metric",
    "alert_rule": "alert rule",
    "branch": "branch",
    "scan": "scan",
    "data_source": "data source",
    "user": "person",
}
# Plan entities that live on a branch: a name is looked up on the main plan.
_ON_MAIN = frozenset({"event", "event_type", "field", "variable"})


def link_warning(resolution: DocLinkResolution) -> str | None:
    """The human sentence for a link that does not resolve; None when it does."""
    kind = resolution.kind
    noun = _NOUNS[kind]
    raw = resolution.raw
    if resolution.status == "unavailable":
        # One sentence whether the note is gone or hidden from this reader, so
        # the answer never confirms that a hidden note exists.
        return f"Link {raw} points at a note that is unavailable (deleted, or not visible to you)"
    if resolution.status == "ambiguous":
        where = "on the main plan" if kind in _ON_MAIN else "in this project"
        return (
            f"Ambiguous link {raw}: {resolution.candidates} {noun}s are named "
            f"'{resolution.target}' {where}; it opens the first"
        )
    if resolution.status != "broken":
        return None
    hint = f"; did you mean {', '.join(repr(name) for name in resolution.suggestions)}?"
    hint = hint if resolution.suggestions else ""
    if kind == "user":
        return f"Broken mention {raw}: not a member of this organization"
    if kind == "doc":
        if resolution.reason == "path_form" and resolution.suggestions:
            title = f" ('{resolution.label}')" if resolution.label else ""
            return (
                f"Link {raw} names a path, but notes are linked by id: save the note to "
                f"link the note at this path{title} by its id"
            )
        if resolution.reason == "path_form":
            return (
                f"Broken link {raw}: notes are linked by id, "
                "and no note you can read is at this path"
            )
        return f"Broken link {raw}"
    if resolution.reason == "invalid_id":
        return f"Broken link {raw}: an {noun} is linked by its id"
    if kind in ID_KINDS:
        return f"Broken link {raw}: no {noun} with this id in this project"
    where = f" on event type '{resolution.qualifier}'" if resolution.qualifier else ""
    scope = "on the main plan" if kind in _ON_MAIN else "in this project"
    return f"Broken link {raw}: no {noun} named '{resolution.target}'{where} {scope}{hint}"


def backlink_target(kind: DocLinkKind, name: str) -> str:
    """How a backlinks query names its target: a canonical id for id kinds."""
    text = name.strip()
    if kind in ID_KINDS:
        return canonical_id(text) or text
    return text


async def backlinks(
    session: AsyncSession,
    project: Project,
    kind: DocLinkKind,
    name: str,
    qualifier: str | None = None,
    *,
    user_id: uuid.UUID | None,
) -> list[DocBacklinkItem]:
    """Notes in this project or its organization that link to ``kind:name``.

    Only the notes ``user_id`` can see (F24, ``docs_access.visible_docs_clause``);
    ``None`` sees ``level`` notes only. ``name`` is a note's, an alert rule's or a
    user's id for the kinds stored by id.

    A qualified field (``checkout/amount``) also matches unqualified links to the
    same field name, since those may mean it; an unqualified query matches every
    link to the name. A note link matches whatever heading it anchors to, and a
    note never lists itself.
    """
    target = backlink_target(kind, name)
    conditions = [DocLink.kind == kind, DocLink.target == target]
    if kind == "field" and qualifier:
        conditions.append(or_(DocLink.qualifier.is_(None), DocLink.qualifier == qualifier))
    if kind == "doc":
        target_id = canonical_id(target)
        if target_id is not None:
            conditions.append(DocFile.id != uuid.UUID(target_id))
    rows = await session.execute(
        select(DocFile, DocLink.target, DocLink.qualifier)
        .join(DocLink, DocLink.doc_file_id == DocFile.id)
        .where(
            *conditions,
            any_scope_filter(project),
            visible_docs_clause(user_id),
        )
        .order_by(DocFile.organization_id.is_not(None), func.lower(DocFile.path))
    )
    items: list[DocBacklinkItem] = []
    seen: set[uuid.UUID] = set()
    for doc, link_target, link_qualifier in rows:
        if doc.id in seen:
            continue
        seen.add(doc.id)
        items.append(
            DocBacklinkItem(
                scope=doc.scope,
                path=doc.path,
                title=doc.title,
                description=doc.description,
                audience=cast(DocAudience, doc.audience),
                link_raw=raw_link(kind, link_target, link_qualifier),
            )
        )
    return items
