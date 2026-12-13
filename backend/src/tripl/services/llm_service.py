from __future__ import annotations

import http.client
import json
import logging
import urllib.error
import urllib.request
from email.message import Message
from typing import IO, Any
from urllib.parse import urlparse

from tripl.config import settings  # noqa: F401 - kept for test monkeypatching
from tripl.services.app_settings_service import AiConfig

logger = logging.getLogger(__name__)

_MAX_USER_PROMPT_CHARS = 24_000
# One attempt plus one per parameter _adjust_payload_for_error can drop.
_MAX_PARAM_RETRIES = 4
# How much of an organization's endpoint's answer is read; a chat completion
# capped at the configured output tokens is far smaller.
_MAX_PINNED_RESPONSE_BYTES = 8 * 1024 * 1024
# How much of an error body is logged and parsed for the provider's error.
_MAX_ERROR_BODY_CHARS = 2000


def is_enabled(config: AiConfig) -> bool:
    """Whether ``config`` can make a completion.

    ``config`` is required (F20 PR9): there is no env default any more, because
    env holds the OPERATOR's key and a caller that forgot its organization's
    config would otherwise quietly send that organization's text on it.
    """
    return config.ai_enabled and bool(config.ai_api_key)


def _host_allowed(cfg: AiConfig) -> bool:
    """Whether an organization's endpoint may be sent to at all.

    Only for a config that says so (``host_guard``: the ``ai_base_url`` came
    from an organization). Such an endpoint must be https: its request goes
    through :func:`_post_pinned_chat_completions`, which resolves the name right
    before the request, refuses a private address and connects to the vetted
    one, and only speaks TLS, which also keeps the key off the wire.
    """
    if not cfg.host_guard:
        return True
    parsed = urlparse(cfg.ai_base_url)
    if parsed.scheme != "https" or not parsed.hostname:
        logger.warning("AI request refused: the organization's AI endpoint is not an https URL")
        return False
    return True


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect from a chat-completions endpoint.

    urllib's default handler turns a 301/302/303 answer to our POST into a GET
    to any host, carrying the ``Authorization`` header along — so a public
    ``ai_base_url`` answering ``302 -> 169.254.169.254`` would send tripl into
    the internal network past :func:`_host_allowed`, which only checks the
    configured host. A chat-completions POST has no legitimate reason to move,
    so the 3xx surfaces as an ``HTTPError`` (the provider-error branch below).
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


# Not installed with install_opener: other urllib callers keep their policy.
_NO_REDIRECT_OPENER = urllib.request.build_opener(_RefuseRedirects)
#: The same opener, for the search-embedding client (F20 PR10).
NO_REDIRECT_OPENER = _NO_REDIRECT_OPENER


_OPENROUTER_HOST = "openrouter.ai"


def _provider_headers(url: str) -> dict[str, str]:
    """Headers one provider asks for beyond the OpenAI shape.

    OpenRouter attributes traffic to the app named by ``HTTP-Referer`` and
    ``X-Title``; they are optional and carry nothing secret.
    """
    hostname = (urlparse(url).hostname or "").lower()
    if hostname == _OPENROUTER_HOST or hostname.endswith("." + _OPENROUTER_HOST):
        headers = {"X-Title": "tripl"}
        if settings.app_base_url:
            headers["HTTP-Referer"] = settings.app_base_url
        return headers
    return {}


def _provider_error(parsed: object) -> dict[str, Any]:
    """The ``error`` object of a provider's error body, whatever its wrapping.

    OpenAI and Anthropic answer ``{"error": {...}}`` (Anthropic adds a
    top-level ``"type": "error"``); Gemini's OpenAI-compatible endpoint can
    answer a one-element list ``[{"error": {...}}]``.
    """
    if isinstance(parsed, list) and parsed:
        parsed = parsed[0]
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
        return dict(parsed["error"])
    return {}


def _request_headers(url: str, api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        **_provider_headers(url),
    }


def _parsed_provider_error(error_body: str) -> dict[str, Any]:
    try:
        return _provider_error(json.loads(error_body))
    except json.JSONDecodeError:
        return {}


def _post_chat_completions(
    url: str, payload: dict[str, Any], api_key: str, timeout: float
) -> tuple[str | None, dict[str, Any] | None]:
    """POST the payload; return (response_body, None) or (None, provider_error).

    provider_error is the parsed ``error`` object from an HTTP 4xx/5xx response
    (empty dict when the body is missing or not JSON). Network-level failures
    return (None, None) after logging.
    """
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=_request_headers(url, api_key),
        method="POST",
    )
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=timeout) as response:
            return response.read().decode("utf-8"), None
    except urllib.error.HTTPError as exc:
        try:
            error_body = exc.read().decode("utf-8", errors="replace")[:_MAX_ERROR_BODY_CHARS]
        except OSError, http.client.HTTPException:
            error_body = "<unreadable>"
        logger.warning(
            "AI completion request failed with HTTP %s: %s; model=%s url=%s body=%s",
            exc.code,
            exc.reason,
            payload.get("model"),
            url,
            error_body,
        )
        return None, _parsed_provider_error(error_body)
    except OSError, http.client.HTTPException, UnicodeError, TimeoutError:
        logger.exception("AI completion request failed")
        return None, None


def _post_pinned_chat_completions(
    url: str, payload: dict[str, Any], api_key: str, timeout: float
) -> tuple[str | None, dict[str, Any] | None]:
    """:func:`_post_chat_completions` for an organization's endpoint (``host_guard``).

    Sent through ``safe_http.send_pinned``: the name is resolved once, every
    address it gives is vetted, and the connection goes to the vetted one, so a
    short-TTL name cannot answer publicly for the check and privately for the
    connection. A redirect is never followed; it comes back as an error status.
    """
    # Imported here because ``safe_http`` imports this module at its top.
    from tripl.services import safe_http

    try:
        answer = safe_http.send_pinned(
            "POST",
            url,
            _request_headers(url, api_key),
            json.dumps(payload).encode("utf-8"),
            field="AI base URL",
            timeout=timeout,
            max_response_bytes=_MAX_PINNED_RESPONSE_BYTES,
        )
    except safe_http.PrivateHostError:
        logger.warning("AI request refused: the organization's AI host is not public")
        return None, None
    except OSError, ValueError:
        logger.exception("AI completion request failed")
        return None, None
    if 200 <= answer.status < 300:
        if len(answer.body) > _MAX_PINNED_RESPONSE_BYTES:
            logger.warning(
                "AI completion response is larger than %s bytes", _MAX_PINNED_RESPONSE_BYTES
            )
            return None, None
        try:
            return answer.body.decode("utf-8"), None
        except UnicodeError:
            logger.exception("AI completion request failed")
            return None, None
    error_body = answer.body.decode("utf-8", errors="replace")[:_MAX_ERROR_BODY_CHARS]
    logger.warning(
        "AI completion request failed with HTTP %s; model=%s url=%s body=%s",
        answer.status,
        payload.get("model"),
        url,
        error_body,
    )
    return None, _parsed_provider_error(error_body)


# Words a provider's message uses when it refuses a parameter rather than the
# request (a bad key or an unknown model is not worth a retry).
_REFUSAL_WORDS = (
    "unsupported",
    "not supported",
    "unknown",
    "unrecognized",
    "not allowed",
    "invalid",
)
_RETRYABLE_PARAMS = ("response_format", "max_tokens", "temperature")


def _param_named_in_message(error: dict[str, Any], payload: dict[str, Any]) -> str | None:
    """The parameter a provider without OpenAI's ``code``/``param`` refused.

    Anthropic's and Gemini's compatible endpoints describe the problem in
    ``message`` only ("response_format is not supported..."). A sent parameter
    named there next to a refusal word is the one to adjust.
    """
    message = error.get("message")
    if not isinstance(message, str):
        return None
    lowered = message.lower()
    if not any(word in lowered for word in _REFUSAL_WORDS):
        return None
    for param in _RETRYABLE_PARAMS:
        if param in payload and param in lowered:
            return param
    return None


def _adjust_payload_for_error(payload: dict[str, Any], error: dict[str, Any]) -> bool:
    """Mutate payload to work around an unsupported-parameter error.

    Newer OpenAI models (gpt-5.x, o-series) reject ``max_tokens`` in favor of
    ``max_completion_tokens`` and only allow the default ``temperature``; some
    OpenAI-compatible servers do not support ``response_format``.
    Returns True when the payload changed and the request is worth retrying.
    """
    if error.get("code") in {"unsupported_parameter", "unsupported_value"}:
        param = error.get("param")
    else:
        param = _param_named_in_message(error, payload)
    if param is None:
        return False
    if param == "max_tokens" and "max_tokens" in payload:
        payload["max_completion_tokens"] = payload.pop("max_tokens")
        return True
    if param == "temperature" and "temperature" in payload:
        del payload["temperature"]
        return True
    if param == "response_format" and "response_format" in payload:
        del payload["response_format"]
        return True
    return False


def complete(
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int | None = None,
    temperature: float = 0.2,
    response_format: dict[str, Any] | None = None,
    config: AiConfig,
) -> str | None:
    cfg = config
    if not is_enabled(cfg) or not _host_allowed(cfg):
        return None
    api_key = cfg.ai_api_key
    if not api_key:
        logger.warning("AI features enabled but no API key is configured")
        return None

    truncated_user_prompt = user_prompt[:_MAX_USER_PROMPT_CHARS]
    payload: dict[str, Any] = {
        "model": cfg.ai_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": truncated_user_prompt},
        ],
        "max_tokens": max_tokens if max_tokens is not None else cfg.ai_max_output_tokens,
        "temperature": temperature,
    }
    if response_format is not None:
        payload["response_format"] = response_format

    url = cfg.ai_base_url.rstrip("/") + "/chat/completions"
    post = _post_pinned_chat_completions if cfg.host_guard else _post_chat_completions
    body: str | None = None
    for _ in range(_MAX_PARAM_RETRIES):
        body, error = post(url, payload, api_key, cfg.ai_timeout_seconds)
        if body is not None:
            break
        if error is None or not _adjust_payload_for_error(payload, error):
            return None
        logger.info("Retrying AI completion with adjusted parameters: %s", error.get("param"))
    if body is None:
        return None

    try:
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            logger.warning("AI completion response is not an object")
            return None
        choices = parsed.get("choices")
        if not isinstance(choices, list) or not choices:
            logger.warning("AI completion response has no choices")
            return None
        if not isinstance(choices[0], dict):
            logger.warning("AI completion response choice is not an object")
            return None
        message = choices[0].get("message")
        if not isinstance(message, dict):
            logger.warning("AI completion response message is not an object")
            return None
        content = message.get("content")
        if not isinstance(content, str):
            logger.warning("AI completion response content is not a string")
            return None
        return content
    except json.JSONDecodeError:
        logger.exception("Failed to parse AI completion response")
        return None
