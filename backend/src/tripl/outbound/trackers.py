"""Jira and Linear clients, for ticket destinations and implementation tickets.

A ticket DESTINATION creates issues with :func:`send_jira_issue` and
:func:`send_linear_issue`; the latter reads a Linear GraphQL error as "no issue
id". Implementation tickets (GH #258) use :func:`create_linear_issue`, which
raises instead, plus the find, status and comment calls.

None of them logs or echoes a credential: errors carry the tracker's message
text only.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from urllib.parse import quote

from tripl.outbound import http

LINEAR_GRAPHQL_URL = "https://api.linear.app/graphql"

# Linear workflow state TYPES (stable across every team's custom workflow):
# triage, backlog, unstarted, started, completed, canceled.
LINEAR_COMPLETED_STATE_TYPE = "completed"


class LinearGraphQLError(ValueError):
    """Linear answered 200 with a GraphQL ``errors`` array."""


def _linear_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": api_key, "Accept": "application/json"}


def _linear_call(
    *,
    api_key: str,
    query: str,
    variables: dict[str, object],
) -> dict[str, object]:
    """Run one GraphQL operation and return its ``data`` object.

    Linear reports most failures (bad team id, revoked key surfaced as a
    GraphQL error, validation) as HTTP 200 with an ``errors`` array, which the
    shared transport would hand back as a success. Raise instead, with the
    messages only — the request itself carries the key.
    """
    response = http.post_json(
        LINEAR_GRAPHQL_URL,
        {"query": query, "variables": variables},
        headers=_linear_headers(api_key),
    )
    if not isinstance(response, dict):
        raise LinearGraphQLError("Linear returned no JSON body")
    errors = response.get("errors")
    if isinstance(errors, list) and errors:
        messages = [
            str(error.get("message"))
            for error in errors
            if isinstance(error, dict) and error.get("message")
        ]
        raise LinearGraphQLError("Linear error: " + ("; ".join(messages) or "unknown error"))
    data = response.get("data")
    if not isinstance(data, dict):
        raise LinearGraphQLError("Linear returned no data")
    return data


def _issue_triple(issue: object) -> tuple[str | None, str | None, str]:
    if not isinstance(issue, dict):
        return (None, None, "")
    issue_id = issue.get("id")
    identifier = issue.get("identifier")
    url = issue.get("url")
    return (
        issue_id if isinstance(issue_id, str) else None,
        identifier if isinstance(identifier, str) else None,
        url if isinstance(url, str) else "",
    )


def create_linear_issue(
    *,
    api_key: str,
    team_id: str,
    title: str,
    description: str,
) -> tuple[str | None, str | None, str]:
    """Create an issue on ``team_id``; ``(issue_id, identifier, url)``.

    Raises ``LinearGraphQLError`` unless Linear says ``success: true`` AND hands
    back the issue's ``id`` and ``identifier``. A 200 with ``success: false``
    (or a payload without the issue) created nothing we can point at; returning
    ``(None, None, "")`` would let the caller persist a ticket row with no
    external id, which then counts as "this branch has its ticket" and blocks
    every retry. Raising leaves nothing persisted, so the next merge tries again.
    """
    mutation = (
        "mutation IssueCreate($input: IssueCreateInput!) {"
        " issueCreate(input: $input) { success issue { id identifier url } }"
        " }"
    )
    data = _linear_call(
        api_key=api_key,
        query=mutation,
        variables={"input": {"teamId": team_id, "title": title, "description": description}},
    )
    created = data.get("issueCreate")
    if not isinstance(created, dict) or created.get("success") is not True:
        raise LinearGraphQLError("Linear did not create the issue (success is not true)")
    issue_id, identifier, url = _issue_triple(created.get("issue"))
    if not issue_id or not identifier:
        raise LinearGraphQLError("Linear created no issue id and identifier")
    return (issue_id, identifier, url)


def find_linear_issue_by_marker(
    *,
    api_key: str,
    team_id: str,
    marker: str,
) -> tuple[str | None, str | None, str]:
    """The team's issue whose description carries ``marker``, or ``(None, None, "")``.

    The Linear twin of ``find_jira_issue_by_label``: Linear's create takes no
    idempotency key either, so a re-run create asks first. The marker is
    written into the description by ``create_linear_issue``'s caller; it is a
    uuid-derived token, so a substring match cannot hit an unrelated issue.
    """
    query = (
        "query FindIssue($filter: IssueFilter) {"
        " issues(filter: $filter, first: 1) { nodes { id identifier url } }"
        " }"
    )
    data = _linear_call(
        api_key=api_key,
        query=query,
        variables={
            "filter": {
                "team": {"id": {"eq": team_id}},
                "description": {"contains": marker},
            }
        },
    )
    issues = data.get("issues")
    nodes = issues.get("nodes") if isinstance(issues, dict) else None
    first = nodes[0] if isinstance(nodes, list) and nodes else None
    return _issue_triple(first)


def get_linear_issue_state_type(
    *,
    api_key: str,
    issue_id: str,
) -> str | None:
    """The issue's workflow state TYPE, lowercased (``completed`` when done).

    Polled on the state type rather than its name for the reason the Jira poll
    reads the status category: any team's "Done", "Shipped" or "Released" is a
    ``completed`` state.
    """
    query = "query IssueState($id: String!) { issue(id: $id) { state { type } } }"
    data = _linear_call(api_key=api_key, query=query, variables={"id": issue_id})
    issue = data.get("issue")
    state = issue.get("state") if isinstance(issue, dict) else None
    state_type = state.get("type") if isinstance(state, dict) else None
    if not isinstance(state_type, str) or not state_type.strip():
        return None
    return state_type.strip().lower()


def add_linear_comment(
    *,
    api_key: str,
    issue_id: str,
    body: str,
) -> bool:
    """Post a comment on a Linear issue; True when Linear reports success."""
    mutation = (
        "mutation CommentCreate($input: CommentCreateInput!) {"
        " commentCreate(input: $input) { success }"
        " }"
    )
    data = _linear_call(
        api_key=api_key,
        query=mutation,
        variables={"input": {"issueId": issue_id, "body": body}},
    )
    created = data.get("commentCreate")
    return isinstance(created, dict) and created.get("success") is True


def add_jira_comment(
    *,
    base_url: str,
    auth_email: str,
    api_token: str,
    issue_key: str,
    body_text: str,
) -> bool:
    """Post a comment on a Jira issue (REST v3, ADF body); True when Jira returns its id."""
    credentials = base64.b64encode(f"{auth_email}:{api_token}".encode()).decode()
    response = http.post_json(
        f"{base_url}/rest/api/3/issue/{quote(issue_key, safe='')}/comment",
        {"body": build_jira_adf_body(body_text)},
        headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
    )
    return isinstance(response, dict) and isinstance(response.get("id"), str)


def build_jira_adf_body(text: str) -> dict[str, object]:
    """Render plain text as Atlassian Document Format (ADF).

    One paragraph per non-empty line is enough for the alert message — we don't
    need the full rich tree, just a structure Jira will accept and display as a
    multi-line ticket body.
    """
    paragraphs: list[dict[str, object]] = []
    for line in text.splitlines():
        if not line:
            paragraphs.append({"type": "paragraph", "content": []})
            continue
        paragraphs.append(
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": line}],
            }
        )
    if not paragraphs:
        paragraphs.append({"type": "paragraph", "content": []})
    return {"type": "doc", "version": 1, "content": paragraphs}


def send_jira_issue(
    *,
    base_url: str,
    auth_email: str,
    api_token: str,
    project_key: str,
    issue_type: str,
    summary: str,
    body_text: str,
    labels: Sequence[str] | None = None,
) -> tuple[str | None, str | None]:
    """Create a Jira issue and return ``(issue_id, issue_key)`` from the response.

    ``labels`` is how a caller makes its own create findable again. Jira's create
    is not idempotent and offers no idempotency key, so the only way to answer
    "did I already create this?" after a crash is to have written something
    searchable onto the issue itself. Omitted by default, so the
    alerting path sends exactly the payload it always has.
    """
    credentials = base64.b64encode(f"{auth_email}:{api_token}".encode()).decode()
    url = f"{base_url}/rest/api/3/issue"
    fields: dict[str, object] = {
        "project": {"key": project_key},
        "issuetype": {"name": issue_type},
        "summary": summary,
        "description": build_jira_adf_body(body_text),
    }
    if labels:
        fields["labels"] = list(labels)
    payload: dict[str, object] = {"fields": fields}
    response = http.post_json(
        url,
        payload,
        headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
    )
    issue_id = response.get("id") if isinstance(response, dict) else None
    issue_key = response.get("key") if isinstance(response, dict) else None
    return (
        issue_id if isinstance(issue_id, str) else None,
        issue_key if isinstance(issue_key, str) else None,
    )


def find_jira_issue_by_label(
    *,
    base_url: str,
    auth_email: str,
    api_token: str,
    label: str,
) -> tuple[str | None, str | None]:
    """The issue carrying ``label``, as ``(issue_id, issue_key)``, or ``(None, None)``.

    This is the read half of the idempotency ``send_jira_issue``'s ``labels``
    makes possible: having stamped a create with a label derived from what it was
    for, a later run can ask whether that create already happened rather than
    repeating it.

    TWO LIMITS, both deliberate and both failing SAFE — a miss here means the
    caller creates, which is exactly what it did before this existed:

    - Jira indexes asynchronously, so an issue created moments ago may not be
      searchable yet. A re-claimed job inside that window still duplicates.
    - This asks the JQL search endpoint. If an instance answers it differently
      than expected, the parse below yields ``None`` and nothing breaks.
    """
    credentials = base64.b64encode(f"{auth_email}:{api_token}".encode()).decode()
    # Quoted so a label is never parsed as JQL syntax; labels cannot contain
    # spaces or quotes, and the caller derives this one from a uuid.
    jql = quote(f'labels = "{label}"', safe="")
    url = f"{base_url}/rest/api/3/search/jql?jql={jql}&fields=id,key&maxResults=1"
    response = http.get_json(
        url,
        headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
    )
    issues = response.get("issues") if isinstance(response, dict) else None
    first = issues[0] if isinstance(issues, list) and issues else None
    if not isinstance(first, dict):
        return (None, None)
    issue_id = first.get("id")
    issue_key = first.get("key")
    return (
        issue_id if isinstance(issue_id, str) else None,
        issue_key if isinstance(issue_key, str) else None,
    )


def get_jira_issue_status(
    *,
    base_url: str,
    auth_email: str,
    api_token: str,
    issue_key: str,
) -> str | None:
    """Return a Jira issue's status **category** key, lowercased.

    Jira groups statuses into three categories — ``new`` (to-do),
    ``indeterminate`` (in-progress) and ``done`` — via
    ``fields.status.statusCategory.key``. Polling on the category (not the
    workflow-specific status name) means any "done"-category status closes the
    ticket regardless of a project's custom workflow. Returns ``None`` when the
    field is missing or malformed."""
    credentials = base64.b64encode(f"{auth_email}:{api_token}".encode()).decode()
    url = f"{base_url}/rest/api/3/issue/{issue_key}?fields=status"
    response = http.get_json(
        url,
        headers={"Authorization": f"Basic {credentials}", "Accept": "application/json"},
    )
    if not isinstance(response, dict):
        return None
    fields = response.get("fields")
    if not isinstance(fields, dict):
        return None
    status = fields.get("status")
    if not isinstance(status, dict):
        return None
    category = status.get("statusCategory")
    if not isinstance(category, dict):
        return None
    key = category.get("key")
    if not isinstance(key, str) or not key.strip():
        return None
    return key.strip().lower()


def send_linear_issue(
    *,
    api_key: str,
    team_id: str,
    title: str,
    body_text: str,
    state_id: str | None = None,
    label_ids: list[str] | None = None,
) -> tuple[str | None, str | None]:
    """Create a Linear issue and return ``(issue_id, identifier)`` from the response."""
    input_payload: dict[str, object] = {
        "teamId": team_id,
        "title": title,
        "description": body_text,
    }
    if state_id:
        input_payload["stateId"] = state_id
    if label_ids:
        input_payload["labelIds"] = label_ids
    mutation = (
        "mutation IssueCreate($input: IssueCreateInput!) {"
        " issueCreate(input: $input) { success issue { id identifier } }"
        " }"
    )
    response = http.post_json(
        LINEAR_GRAPHQL_URL,
        {"query": mutation, "variables": {"input": input_payload}},
        headers={"Authorization": api_key, "Accept": "application/json"},
    )
    issue: dict[str, object] = {}
    if isinstance(response, dict):
        data = response.get("data")
        if isinstance(data, dict):
            issue_create = data.get("issueCreate")
            if isinstance(issue_create, dict) and isinstance(issue_create.get("issue"), dict):
                issue = issue_create["issue"]
    issue_id = issue.get("id")
    identifier = issue.get("identifier")
    return (
        issue_id if isinstance(issue_id, str) else None,
        identifier if isinstance(identifier, str) else None,
    )
