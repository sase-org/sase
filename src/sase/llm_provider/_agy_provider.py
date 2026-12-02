"""Public provider adapter implementation for Antigravity (`agy`).

The Antigravity CLI provider runs ``agy --print`` non-interactively. On agy
at or past 1.1.15 it passes ``--output-format stream-json`` and parses the
machine-readable stream into live reply deltas, live ``tool_calls.jsonl``
rows, ``usage.json``, and run metadata, with salvage and error mapping when
the stream ends without a result. Below that floor it keeps the legacy
plain-stdout path through the shared :func:`stream_process_output` helper
plus the guarded SQLite trajectory extractor.

(Model catalog, short aliases, and tier defaults live in the bundled
``models.yml`` manifest; see ``model_manifest.py``.)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._agy_cli import AGY_CLI_NAME, resolve_agy_executable
from ._agy_invocation import AgyInvocationMixin
from ._hookspec import hookimpl
from .instruction_delivery import legacy_instruction_delivery
from .model_manifest import (
    provider_model_advisories,
    provider_model_names,
    provider_short_aliases,
    provider_tier_model,
)
from .types import InvokeResult, LLMInvocationOptions, ModelTier

if TYPE_CHECKING:
    from .retry_config import ProviderRetryConfig
    from .usage.types import UsageProbeContext
    from .usage_limit_config import ProviderUsageLimitConfig


class AgyProvider(AgyInvocationMixin):
    """LLM provider that invokes the Antigravity CLI (`agy`)."""

    def resolve_model_name(self, model_tier: ModelTier = "large") -> str:
        """Return the Antigravity model name for the given tier."""
        return provider_tier_model("agy", model_tier)

    @hookimpl
    def llm_provider_name(self) -> str:
        return "agy"

    @hookimpl
    def llm_provider_short_name(self) -> str:
        return "agy"

    @hookimpl
    def llm_resolve_model_name(self, model_tier: ModelTier) -> str:
        return self.resolve_model_name(model_tier)

    @hookimpl
    def llm_known_model_names(self) -> list[str]:
        # Exact stable slugs reported by `agy models`; keep CLI ordering.
        return list(provider_model_names("agy"))

    @hookimpl
    def llm_model_short_aliases(self) -> dict[str, str]:
        # Compact aliases for model picker labels and same-provider fan-out ids.
        return provider_short_aliases("agy")

    @hookimpl
    def llm_supported_reasoning_efforts(self) -> list[str]:
        return []

    @hookimpl
    def llm_model_advisories(self) -> dict[str, dict[str, str]]:
        return provider_model_advisories("agy")

    @hookimpl
    def llm_usage_capabilities(self) -> dict[str, object]:
        return {
            "probe": True,
            "passive_events": False,
            "min_probe_interval_seconds": 120,
        }

    @hookimpl
    def llm_usage_probe(self, context: UsageProbeContext) -> dict[str, object] | None:
        from .usage.agy import collect_agy_usage

        return collect_agy_usage(
            context, executable=context.executable or resolve_agy_executable()
        )

    @hookimpl
    def llm_skill_template_context(self) -> dict[str, str]:
        return {
            "provider_name": "Antigravity",
            "provider_tool_name": "Antigravity CLI",
            "provider_native_ask_tool": "ask_user",
        }

    @hookimpl
    def llm_skill_deploy_subpath(self) -> str:
        return ".gemini/antigravity-cli"

    @hookimpl
    def llm_cli_status_color(self) -> str:
        # Distinct Antigravity indigo/violet — deliberately not Gemini blue.
        return "#6E5DE7"

    @hookimpl
    def llm_autodetect_priority(self) -> int:
        # Late fallback, inheriting the retired Gemini CLI slot.
        return 30

    @hookimpl
    def llm_autodetect_cli_name(self) -> str:
        return AGY_CLI_NAME

    @hookimpl
    def llm_auth_evidence(self) -> dict[str, list[str]]:
        # Antigravity's standard login uses an OS keyring, which doctor cannot
        # inspect offline without risking interactivity. Only env vars are
        # declared as deterministic evidence.
        return {
            "credential_paths": [],
            "api_key_env_vars": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
        }

    @hookimpl
    def llm_install_metadata(self) -> dict[str, object]:
        return {
            "manager": "native",
            "scope": "user",
            "display_name": "Antigravity CLI",
            "vendor": "Antigravity",
            "docs_url": "https://antigravity.google/docs/cli-install",
            "self_update_argv": ["update"],
        }

    @hookimpl
    def llm_interactive_cli(self) -> dict[str, object]:
        return {
            "menu_key": "a",
            "bypass_args": ["--dangerously-skip-permissions"],
            "model_args": ["--model", "{model}"],
        }

    @hookimpl
    def llm_default_retry_config(self) -> ProviderRetryConfig:
        from .retry_config import (
            _RETRY_CONTINUATION_NUDGE,
            ProviderRetryConfig,
        )

        # Antigravity does not yet document a stable error contract, so these
        # patterns target the Google-stack transport/rate-limit/timeout failures
        # `agy` surfaces from the Gemini backend it routes to (gRPC status names
        # plus the CLI's own print timeout). They deliberately avoid the bare
        # HTTP "429"/"Too Many Requests" wording that the Codex provider already
        # owns, so the global error-based retry finder stays unambiguous. The
        # patterns are case-insensitive substrings; users can extend them via
        # ``llm_provider.retry.agy`` in sase.yml.
        return ProviderRetryConfig(
            max_retries=3,
            error_patterns=[
                "RESOURCE_EXHAUSTED",
                "UNAVAILABLE",
                "DEADLINE_EXCEEDED",
                "deadline exceeded",
                "rate limit",
                "print-timeout",
                "connection reset",
            ],
            wait_times=[60, 300, 1800],
            continuation_prompt=_RETRY_CONTINUATION_NUDGE,
            preserve_workspace=True,
        )

    @hookimpl
    def llm_default_usage_limit_config(self) -> ProviderUsageLimitConfig:
        from .usage_limit_config import ProviderUsageLimitConfig

        # Captured Antigravity quota failures use this prose and a reset hint
        # shaped like "Resets in 4h14m50s"; the parser consumes hours/minutes
        # and adds its grace buffer. Keep the transport-level Google API
        # patterns too, since Antigravity can surface backend errors directly.
        return ProviderUsageLimitConfig(
            patterns=[
                (
                    "individual quota reached. please upgrade your subscription "
                    "to increase your limits"
                ),
                "resource_exhausted",
                "quota exceeded",
                "insufficient_quota",
                "you exceeded your current quota",
            ],
        )

    def instruction_delivery(self) -> dict[str, object]:
        return legacy_instruction_delivery()

    @hookimpl
    def llm_instruction_delivery(self) -> dict[str, object]:
        return self.instruction_delivery()

    @hookimpl
    def llm_invoke(
        self,
        prompt: str,
        model_tier: ModelTier,
        suppress_output: bool,
        model_override: str | None,
        options: LLMInvocationOptions | None,
    ) -> InvokeResult:
        return self.invoke(
            prompt,
            model_tier=model_tier,
            suppress_output=suppress_output,
            model_override=model_override,
            options=options,
        )
