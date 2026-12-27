from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable
from email.utils import parseaddr
from urllib.parse import urlparse

from email_validator import EmailNotValidError, validate_email

_TELEGRAM_BOT_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]+$")
_TELEGRAM_CHAT_ID_RE = re.compile(r"^(?:-?\d+|@[A-Za-z0-9_]+)$")
_ALLOWED_SLACK_HOSTS = {"hooks.slack.com", "hooks.slack-gov.com"}
# RFC 7230 header field-name token characters.
_HTTP_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_RECIPIENT_LIMIT = 50
# Jira project keys / issue type names: ASCII alnum + underscore, kept conservative.
# Atlassian's actual rules are more permissive but harder to encode safely in a URL.
_JIRA_PROJECT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,31}$")
_LINEAR_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LINEAR_LABEL_LIMIT = 20
# PagerDuty Events API v2 integration ("routing") keys are 32 alphanumeric
# characters today. The bound is wider than that so a future, longer key format
# is not refused by us before PagerDuty has had a chance to accept it; the
# alphabet is what keeps a pasted URL or a quoted key from reaching the body.
_PAGERDUTY_ROUTING_KEY_RE = re.compile(r"^[A-Za-z0-9]{1,64}$")
# The four severities the Events API v2 accepts, verbatim. Anything else is a
# 400 from PagerDuty, so refusing it at save time names the field instead.
PAGERDUTY_SEVERITIES = ("critical", "error", "warning", "info")
DEFAULT_PAGERDUTY_SEVERITY = "error"


def normalize_required_text(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def normalize_optional_secret(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _has_disallowed_characters(value: str) -> bool:
    return any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)


# --- generic shapes ---------------------------------------------------------


def _require_clean(value: str | None, *, field: str) -> str:
    """Require a non-empty value with no whitespace / control chars."""
    if value is None:
        raise ValueError(f"{field} is required")
    normalized = normalize_required_text(value, field_name=field)
    if _has_disallowed_characters(normalized):
        raise ValueError(f"{field} must not contain whitespace or control characters")
    return normalized


# IPv6 prefixes that carry an IPv4 address a gateway may forward to: NAT64's
# well-known prefix (RFC 6052) holds it in the last 32 bits, and so does the
# deprecated IPv4-compatible form ::/96 (RFC 4291), e.g. ::a9fe:a9fe.
_NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")
_IPV4_COMPATIBLE_PREFIX = ipaddress.IPv6Network("::/96")


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 one stands for (mapped, 6to4, Teredo, NAT64 or
    IPv4-compatible), if any. For Teredo it is the client's address, the one a
    relay delivers the traffic to."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    if ip in _NAT64_PREFIX or (ip in _IPV4_COMPATIBLE_PREFIX and int(ip) > 1):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for any non-public IP address, to block SSRF to internal hosts.

    ``is_global`` is an allowlist, so it also refuses 100.64.0.0/10, which is not
    ``is_private``. The site-local, reserved and multicast checks stay because
    Python counts some of those ranges as global. Keep the embedded IPv4 check
    though it looks redundant: a later Python may count a wrapper range as global.
    """
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(ip)
        if embedded is not None and _is_blocked_ip(embedded):
            return True
        if ip.is_site_local:
            return True
    return not ip.is_global or ip.is_multicast or ip.is_reserved


class HostResolutionError(ValueError):
    """The host's name did not resolve: refused now, possibly fine on a retry."""


def reject_private_host(hostname: str, *, field: str) -> None:
    """Reject a host that is or resolves to a private or internal IP address.

    Called at config save time and again at send time against DNS rebinding.
    Fails closed on a literal internal IP, any internal resolved address, or DNS
    resolution failure.
    """
    # Literal IP (IPv4/IPv6, possibly bracketed) — no DNS needed.
    try:
        literal = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if _is_blocked_ip(literal):
            raise ValueError(f"{field} must not point to a private or internal address")
        return

    # Hostname: reject if ANY resolved address is internal. Fail closed on errors.
    try:
        addrinfo = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise HostResolutionError(f"{field} host could not be resolved") from exc
    for entry in addrinfo:
        sockaddr = entry[4]
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if _is_blocked_ip(resolved):
            raise ValueError(f"{field} must not point to a private or internal address")


def _validate_https_url(
    value: str | None,
    *,
    field: str,
    allowed_hosts: set[str] | None = None,
    strip_trailing_slash: bool = False,
    block_private_hosts: bool = False,
) -> str:
    """https-only URL validator shared by Slack, Teams, webhook and Jira."""
    normalized = _require_clean(value, field=field)
    parsed = urlparse(normalized)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"{field} must be a valid https URL")
    if allowed_hosts is not None and parsed.hostname not in allowed_hosts:
        hosts = ", ".join(sorted(allowed_hosts))
        raise ValueError(f"{field} must point to one of: {hosts}")
    # SSRF guard for destinations without a host allowlist (webhook, Teams, Jira).
    # Slack is already limited to known public hosts.
    if block_private_hosts:
        if not parsed.hostname:
            raise ValueError(f"{field} must be a valid https URL")
        reject_private_host(parsed.hostname, field=field)
    if strip_trailing_slash:
        normalized = normalized.rstrip("/")
    return normalized


def _validate_id_regex(
    value: str | None,
    *,
    field: str,
    regex: re.Pattern[str],
    error_msg: str,
    optional: bool = False,
) -> str | None:
    """Regex-matched identifier shared by Telegram chat ids and Linear ids."""
    if value is None:
        if optional:
            return None
        raise ValueError(f"{field} is required")
    normalized = value.strip()
    if not normalized:
        if optional:
            return None
        raise ValueError(f"{field} is required")
    if not regex.fullmatch(normalized):
        raise ValueError(error_msg)
    return normalized


def _validate_single_line(
    value: str | None,
    *,
    field: str,
    max_len: int,
    required: bool = False,
) -> str | None:
    """Trimmed text that must not contain CR/LF — for header-like surfaces
    (email subject, jira issue type) where newlines enable header injection."""
    if value is None:
        if required:
            raise ValueError(f"{field} is required")
        return None
    normalized = value.strip()
    if not normalized:
        if required:
            raise ValueError(f"{field} is required")
        return None
    if "\n" in normalized or "\r" in normalized:
        raise ValueError(f"{field} must not contain newlines")
    if len(normalized) > max_len:
        raise ValueError(f"{field} must be <= {max_len} characters")
    return normalized


def _parse_csv_unique(
    value: str | None,
    *,
    item_validator: Callable[[str], str],
    limit: int,
    limit_msg: str,
) -> list[str]:
    """Split a CSV string, validate each entry, drop blanks, dedupe (first wins)."""
    seen: dict[str, None] = {}
    for raw in (value or "").split(","):
        candidate = raw.strip()
        if not candidate:
            continue
        seen.setdefault(item_validator(candidate), None)
    if len(seen) > limit:
        raise ValueError(limit_msg)
    return list(seen)


# --- channel validators -----------------------------------------------------


def validate_slack_webhook_url(value: str | None) -> str:
    return _validate_https_url(value, field="Slack webhook_url", allowed_hosts=_ALLOWED_SLACK_HOSTS)


def validate_telegram_bot_token(value: str | None) -> str:
    normalized = _require_clean(value, field="Telegram bot_token")
    if not _TELEGRAM_BOT_TOKEN_RE.fullmatch(normalized):
        raise ValueError("Telegram bot_token must match <digits>:<token>")
    return normalized


def validate_telegram_chat_id(value: str | None) -> str:
    result = _validate_id_regex(
        value,
        field="Telegram chat_id",
        regex=_TELEGRAM_CHAT_ID_RE,
        error_msg="Telegram chat_id must be a numeric chat id or @channel",
    )
    assert result is not None  # required path
    return result


def validate_webhook_target_url(value: str | None) -> str:
    return _validate_https_url(value, field="Webhook target_url", block_private_hosts=True)


def validate_webhook_header_name(value: str | None) -> str | None:
    normalized = normalize_optional_secret(value)
    if normalized is None:
        return None
    if not _HTTP_HEADER_NAME_RE.fullmatch(normalized):
        raise ValueError("Webhook header name must be a valid HTTP header token")
    return normalized


def validate_webhook_header_value(value: str | None) -> str | None:
    if value is None:
        return None
    # Header values may contain spaces (e.g. "Bearer xyz") but never CR/LF or
    # other control characters — those enable header injection.
    if any((ord(char) < 32 and char != "\t") or ord(char) == 127 for char in value):
        raise ValueError("Webhook header value must not contain control characters")
    normalized = value.strip()
    return normalized or None


def validate_email_address(value: str | None) -> str:
    """RFC-compliant email validation via the ``email-validator`` package
    (the same backend pydantic's ``EmailStr`` uses). DNS deliverability is
    skipped — that's the SMTP server's job at send time."""
    if value is None:
        raise ValueError("Email address is required")
    normalized = value.strip()
    if not normalized:
        raise ValueError("Email address is required")
    try:
        return validate_email(normalized, check_deliverability=False).normalized
    except EmailNotValidError as exc:
        raise ValueError(f"Invalid email address: {exc}") from exc


def validate_sender_address(value: str) -> str:
    """Validate the address part of ``From:`` and return the original string intact.

    Senders put the string into the header as is, display name included. Do not
    use ``validate_email_address`` here: it refuses display names. Alert save,
    test and send paths must all use this check, or a test disagrees with a real
    send. ``EmailMessage`` guards against header injection, not this function.
    """
    _, address = parseaddr(value)
    if not address:
        raise ValueError(f"Not a usable From: address: {value!r}")
    validate_email_address(address)
    return value


def validate_email_recipients(value: str | None) -> str:
    """Parse a comma-separated recipient list and return a normalized CSV.

    Empty / whitespace-only entries are skipped. Duplicates are collapsed but
    order is preserved (first occurrence wins). Raises if no valid recipient
    remains so an empty destination can't slip through.
    """
    if value is None:
        raise ValueError("Email recipients list is required")
    addresses = _parse_csv_unique(
        value,
        item_validator=validate_email_address,
        limit=_RECIPIENT_LIMIT,
        limit_msg=f"Email recipients list cannot exceed {_RECIPIENT_LIMIT} entries",
    )
    if not addresses:
        raise ValueError("Email recipients list must contain at least one address")
    return ", ".join(addresses)


def validate_email_subject_template(value: str | None) -> str | None:
    """Optional subject template. CR/LF would enable header injection; reject."""
    return _validate_single_line(value, field="Email subject template", max_len=500)


def validate_jira_base_url(value: str | None) -> str:
    return _validate_https_url(
        value, field="Jira base_url", strip_trailing_slash=True, block_private_hosts=True
    )


def validate_jira_auth_email(value: str | None) -> str:
    if value is None:
        raise ValueError("Jira auth_email is required")
    return validate_email_address(value)


def validate_jira_api_token(value: str | None) -> str:
    return _require_clean(value, field="Jira api_token")


def validate_jira_project_key(value: str | None) -> str:
    normalized = _require_clean(value, field="Jira project_key").upper()
    if not _JIRA_PROJECT_KEY_RE.fullmatch(normalized):
        raise ValueError("Jira project_key must be uppercase ASCII (e.g. ENG, PLAT_OPS)")
    return normalized


def validate_jira_issue_type(value: str | None) -> str:
    """Issue-type name as configured in Jira (e.g. 'Task', 'Bug'). Atlassian
    treats these as case-sensitive display names — pass through after trimming
    and rejecting CR/LF."""
    result = _validate_single_line(value, field="Jira issue_type", max_len=64, required=True)
    assert result is not None  # required path
    return result


def validate_linear_api_key(value: str | None) -> str:
    return _require_clean(value, field="Linear api_key")


def validate_linear_team_id(value: str | None) -> str:
    """Linear identifiers are UUIDs or short alnum strings — keep the regex
    conservative so a typo doesn't reach the GraphQL endpoint."""
    result = _validate_id_regex(
        value,
        field="Linear team_id",
        regex=_LINEAR_ID_RE,
        error_msg="Linear team_id must be an alnum / dash / underscore id",
    )
    assert result is not None  # required path
    return result


def validate_linear_state_id(value: str | None) -> str | None:
    return _validate_id_regex(
        value,
        field="Linear state_id",
        regex=_LINEAR_ID_RE,
        error_msg="Linear state_id must be an alnum / dash / underscore id",
        optional=True,
    )


def validate_pagerduty_routing_key(value: str | None) -> str:
    """The Events API v2 integration key. A secret: never echoed in an error."""
    normalized = _require_clean(value, field="PagerDuty routing_key")
    if not _PAGERDUTY_ROUTING_KEY_RE.fullmatch(normalized):
        raise ValueError("PagerDuty routing_key must be 1-64 letters and digits")
    return normalized


def validate_pagerduty_severity(value: str | None) -> str | None:
    """One of PagerDuty's four severities; blank is "not given" (None)."""
    normalized = normalize_optional_secret(value)
    if normalized is None:
        return None
    lowered = normalized.lower()
    if lowered not in PAGERDUTY_SEVERITIES:
        raise ValueError(f"PagerDuty severity must be one of: {', '.join(PAGERDUTY_SEVERITIES)}")
    return lowered


def validate_teams_webhook_url(value: str | None) -> str:
    """Validate a Teams webhook or Workflows URL as HTTPS with private hosts blocked.

    Uses no host allowlist because Microsoft serves Teams webhooks from multiple
    domains (webhook.office.com, logic.azure.com, powerplatform.com).
    """
    return _validate_https_url(value, field="Teams webhook_url", block_private_hosts=True)


def _check_linear_id(value: str) -> str:
    if not _LINEAR_ID_RE.fullmatch(value):
        raise ValueError("Linear label_ids must be alnum / dash / underscore ids")
    return value


def validate_linear_label_ids(value: str | None) -> str | None:
    """Comma-separated label ids. Empty / whitespace-only input is normalized
    to None; each entry must match the Linear id format."""
    if value is None:
        return None
    ids = _parse_csv_unique(
        value,
        item_validator=_check_linear_id,
        limit=_LINEAR_LABEL_LIMIT,
        limit_msg=f"Linear label_ids must contain at most {_LINEAR_LABEL_LIMIT} entries",
    )
    if not ids:
        return None
    return ",".join(ids)
