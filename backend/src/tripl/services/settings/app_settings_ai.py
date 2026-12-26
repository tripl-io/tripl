"""AI section of the runtime settings: chat and search-embedding config.

Sibling of :mod:`tripl.services.settings.app_settings_service`; callers import these
names directly from here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import TYPE_CHECKING, Any

from tripl import tenancy
from tripl.config import settings
from tripl.services.settings.app_settings_core import build_service_values

if TYPE_CHECKING:
    from tripl.services.settings.app_settings_sources import ResolvedSettings


@dataclass(frozen=True)
class AiConfig:
    """Effective AI configuration used by LLM and embedding callers.

    API keys are already resolved (field-specific override -> field-specific
    env -> ``OPENAI_API_KEY`` env fallback) and decrypted.
    """

    ai_enabled: bool
    ai_base_url: str
    ai_model: str
    ai_api_key: str
    ai_timeout_seconds: int
    ai_max_output_tokens: int
    describe_system_prompt: str
    ask_system_prompt: str
    alert_explanation_system_prompt: str
    search_embeddings_enabled: bool
    search_embedding_provider: str
    search_embedding_model: str
    search_embedding_api_key: str
    #: Where the OpenAI-compatible embeddings endpoint lives: the operator's
    #: ``SEARCH_EMBEDDING_BASE_URL``, or an organization's own (F20 PR10).
    search_embedding_base_url: str
    # True when ``ai_base_url`` came from an ORGANIZATION (any deployment mode):
    # ``llm_service`` then re-checks the host right before the request
    # (reject_private_host, the DNS-rebinding half of the SSRF guard).
    host_guard: bool = False
    # The same for ``search_embedding_base_url`` and ``embedding_service``.
    embedding_host_guard: bool = False


AI_CONFIG_FIELDS = frozenset(f.name for f in fields(AiConfig)) - {
    "host_guard",
    "embedding_host_guard",
}


def env_ai_config() -> AiConfig:
    return build_ai_config({})


def build_ai_config(overrides: dict[str, Any]) -> AiConfig:
    return _ai_config_from(build_service_values(overrides))


def _ai_config_from(
    values: Mapping[str, Any], *, host_guard: bool = False, embedding_host_guard: bool = False
) -> AiConfig:
    config = AiConfig(
        **{field: values[field] for field in AI_CONFIG_FIELDS},
        host_guard=host_guard,
        embedding_host_guard=embedding_host_guard,
    )
    if tenancy.public_demo():
        # Every call a stranger can trigger would run on the operator's key, so
        # a public demo has no AI whatever the settings say. Demo
        # projects still search semantically from their bundled embedding
        # fixture, which needs no provider. PUBLIC_DEMO_SEARCH_EMBEDDINGS lets
        # the operator keep the embeddings (cheap, budget-capped at the
        # provider); generative AI stays off either way.
        if settings.public_demo_search_embeddings:
            return _without_generative_ai(config)
        return _without_credentials(config)
    return config


def _without_generative_ai(config: AiConfig) -> AiConfig:
    return replace(config, ai_enabled=False, ai_api_key="")


def _without_credentials(config: AiConfig) -> AiConfig:
    return replace(
        _without_generative_ai(config),
        search_embeddings_enabled=False,
        search_embedding_api_key="",
        search_embedding_base_url="",
    )


def disabled_ai_config() -> AiConfig:
    """What an organization gets when its settings cannot be read: no AI at all.

    Built from the env values with every credential removed, so nothing in it
    can reach the operator's provider (critique #19: fail closed in org scope).
    """
    return _without_credentials(env_ai_config())


def ai_config_for(resolved: ResolvedSettings) -> AiConfig:
    return _ai_config_from(
        resolved.values,
        host_guard="ai_base_url" in resolved.guarded_hosts,
        embedding_host_guard="search_embedding_base_url" in resolved.guarded_hosts,
    )
