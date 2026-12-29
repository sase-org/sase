"""LLM provider check registry facade for ``sase doctor``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.diagnostics import CheckSpec
from sase.doctor._providers_common import (
    optional_str,
    providers_from_payload,
    setup_hint,
)
from sase.doctor.checks_providers_advisory import check_llm_model_advisory
from sase.doctor.checks_providers_auth import check_llm_auth
from sase.doctor.checks_providers_cli_shadow import check_llm_cli_shadow
from sase.doctor.checks_providers_default import check_llm_default
from sase.doctor.checks_providers_pacing import check_llm_pacing
from sase.doctor.checks_providers_registry import (
    check_llm_registry,
    check_llm_shipped_model_policy,
)
from sase.doctor.checks_providers_usage import check_llm_usage

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext


def provider_check_specs(context: DoctorContext) -> tuple[CheckSpec, ...]:
    """Return default LLM provider check specs."""
    return (
        CheckSpec(
            id="llm.registry",
            group="llm",
            title="LLM provider registry",
            runner=check_llm_registry,
        ),
        CheckSpec(
            id="llm.model_policy",
            group="llm",
            title="Shipped model policy",
            runner=check_llm_shipped_model_policy,
        ),
        CheckSpec(
            id="llm.default",
            group="llm",
            title="Default LLM provider",
            runner=lambda: check_llm_default(context),
        ),
        CheckSpec(
            id="llm.auth",
            group="llm",
            title="Default LLM provider auth",
            runner=lambda: check_llm_auth(context),
        ),
        CheckSpec(
            id="llm.cli_shadow",
            group="llm",
            title="Agent CLI install shadows",
            runner=lambda: check_llm_cli_shadow(context),
        ),
        CheckSpec(
            id="llm.model_advisory",
            group="llm",
            title="Model advisories",
            runner=check_llm_model_advisory,
        ),
        CheckSpec(
            id="llm.usage",
            group="llm",
            title="Subscription usage cache",
            runner=lambda: check_llm_usage(context),
        ),
        CheckSpec(
            id="llm.pacing",
            group="llm",
            title="Weekly usage pacing",
            runner=check_llm_pacing,
        ),
    )


__all__ = [
    "optional_str",
    "provider_check_specs",
    "providers_from_payload",
    "setup_hint",
]
