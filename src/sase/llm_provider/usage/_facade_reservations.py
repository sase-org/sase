"""Account-context fence and refresh-reservation lease bindings."""

from __future__ import annotations

import time

from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding
from sase.llm_provider.provider_disable import (
    is_finite_number,
    require_provider_id,
)
from sase.llm_provider.usage._facade_validation import (
    require_account_generation,
    require_context_id,
)
from sase.llm_provider.usage._wire import (
    ProviderUsageAccountContext,
    ProviderUsageRefreshReservation,
    ProviderUsageRefreshReservationOutcome,
)
from sase.llm_provider.usage.errors import ProviderUsageStateError


def prepare_provider_usage_account_context(
    provider: str,
    context_id: str,
    *,
    now: float | None = None,
) -> ProviderUsageAccountContext:
    """Prepare or advance the generation fence for a provider account context."""
    provider = require_provider_id(provider)
    context_id = require_context_id(context_id)
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_prepare_account_context")
    return ProviderUsageAccountContext.from_wire(
        binding(str(sase_home()), provider, context_id, current)
    )


def reserve_provider_usage_refresh(
    provider: str,
    context_id: str,
    account_generation: int,
    operation_id: str,
    ttl_seconds: float,
    *,
    now: float | None = None,
) -> ProviderUsageRefreshReservationOutcome:
    """Reserve or join refresh work for one provider/account generation."""
    provider = require_provider_id(provider)
    context_id = require_context_id(context_id)
    operation_id = require_context_id(operation_id)
    account_generation = require_account_generation(account_generation)
    if not is_finite_number(ttl_seconds) or float(ttl_seconds) <= 0.0:
        raise ValueError("ttl_seconds must be a finite positive number")
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_reserve_refresh")
    return ProviderUsageRefreshReservationOutcome.from_wire(
        binding(
            str(sase_home()),
            {
                "provider": provider,
                "context_id": context_id,
                "account_generation": account_generation,
                "operation_id": operation_id,
                "ttl_seconds": float(ttl_seconds),
            },
            current,
        )
    )


def release_provider_usage_refresh(
    provider: str,
    context_id: str,
    account_generation: int,
    lease_id: str,
    *,
    now: float | None = None,
) -> bool:
    """Release a refresh reservation when the lease still matches."""
    provider = require_provider_id(provider)
    context_id = require_context_id(context_id)
    account_generation = require_account_generation(account_generation)
    lease_id = require_context_id(lease_id)
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_release_refresh")
    return bool(
        binding(
            str(sase_home()),
            provider,
            context_id,
            account_generation,
            lease_id,
            current,
        )
    )


def list_provider_usage_refresh_reservations(
    *,
    now: float | None = None,
) -> tuple[ProviderUsageRefreshReservation, ...]:
    """Return live, unexpired refresh reservations from the usage store."""
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_list_refresh_reservations")
    raw = binding(str(sase_home()), current)
    if not isinstance(raw, list):
        raise ProviderUsageStateError("refresh reservation list is not a list")
    return tuple(ProviderUsageRefreshReservation.from_wire(item) for item in raw)
