"""Refresh due/admission decisions and refresh-schedule write bindings."""

from __future__ import annotations

import logging
import time
from typing import Any

from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding
from sase.llm_provider.provider_disable import (
    is_finite_number,
    require_provider_id,
)
from sase.llm_provider.usage._facade_reservations import (
    prepare_provider_usage_account_context,
)
from sase.llm_provider.usage._facade_validation import (
    require_account_generation,
    require_context_id,
)
from sase.llm_provider.usage._wire import (
    ProviderUsageMarkHotOutcome,
    ProviderUsageRefreshAdmitOutcome,
    ProviderUsageRefreshDueOutcome,
    ProviderUsageRefreshMarkDueOutcome,
)
from sase.llm_provider.usage.constants import DEFAULT_USAGE_CADENCE_SECONDS
from sase.llm_provider.usage.errors import ProviderUsageStateError

log = logging.getLogger(__name__)


def evaluate_provider_usage_refresh_due(
    provider: str,
    context_id: str,
    account_generation: int,
    *,
    cadence_seconds: float = DEFAULT_USAGE_CADENCE_SECONDS,
    explicit: bool = False,
    adaptive: bool = False,
    min_interval_seconds: float | None = None,
    cli_fingerprint: str | None = None,
    active_cadence_seconds: float | None = None,
    warn_percent: float | None = None,
    now: float | None = None,
) -> ProviderUsageRefreshDueOutcome:
    """Return whether *provider* is due without reserving work."""
    provider = require_provider_id(provider)
    context_id = require_context_id(context_id)
    account_generation = require_account_generation(account_generation)
    if not is_finite_number(cadence_seconds) or float(cadence_seconds) <= 0.0:
        raise ValueError("cadence_seconds must be a finite positive number")
    if type(explicit) is not bool:
        raise ValueError("explicit must be a boolean")
    if type(adaptive) is not bool:
        raise ValueError("adaptive must be a boolean")
    if min_interval_seconds is not None and not is_finite_number(min_interval_seconds):
        raise ValueError("min_interval_seconds must be a finite number")
    if cli_fingerprint is not None and (
        not isinstance(cli_fingerprint, str) or not cli_fingerprint.strip()
    ):
        raise ValueError("cli_fingerprint must be a non-empty string")
    if active_cadence_seconds is not None and not is_finite_number(
        active_cadence_seconds
    ):
        raise ValueError("active_cadence_seconds must be a finite number")
    if warn_percent is not None and not is_finite_number(warn_percent):
        raise ValueError("warn_percent must be a finite number")
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_refresh_due")
    return ProviderUsageRefreshDueOutcome.from_wire(
        binding(
            str(sase_home()),
            {
                "provider": provider,
                "context_id": context_id,
                "account_generation": account_generation,
                "cadence_seconds": float(cadence_seconds),
                "explicit": explicit,
                "adaptive": adaptive,
                "min_interval_seconds": (
                    None
                    if min_interval_seconds is None
                    else float(min_interval_seconds)
                ),
                "cli_fingerprint": (
                    None if cli_fingerprint is None else cli_fingerprint.strip()
                ),
                "active_cadence_seconds": (
                    None
                    if active_cadence_seconds is None
                    else float(active_cadence_seconds)
                ),
                "warn_percent": None if warn_percent is None else float(warn_percent),
            },
            current,
        )
    )


def admit_provider_usage_refresh(
    provider: str,
    context_id: str,
    account_generation: int,
    operation_id: str,
    ttl_seconds: float,
    *,
    cadence_seconds: float = DEFAULT_USAGE_CADENCE_SECONDS,
    explicit: bool = False,
    adaptive: bool = False,
    min_interval_seconds: float | None = None,
    cli_fingerprint: str | None = None,
    active_cadence_seconds: float | None = None,
    warn_percent: float | None = None,
    now: float | None = None,
) -> ProviderUsageRefreshAdmitOutcome:
    """Admit, join, or defer refresh work for one provider/account generation."""
    provider = require_provider_id(provider)
    context_id = require_context_id(context_id)
    operation_id = require_context_id(operation_id)
    account_generation = require_account_generation(account_generation)
    if not is_finite_number(ttl_seconds) or float(ttl_seconds) <= 0.0:
        raise ValueError("ttl_seconds must be a finite positive number")
    if not is_finite_number(cadence_seconds) or float(cadence_seconds) <= 0.0:
        raise ValueError("cadence_seconds must be a finite positive number")
    if type(explicit) is not bool:
        raise ValueError("explicit must be a boolean")
    if type(adaptive) is not bool:
        raise ValueError("adaptive must be a boolean")
    if min_interval_seconds is not None and not is_finite_number(min_interval_seconds):
        raise ValueError("min_interval_seconds must be a finite number")
    if cli_fingerprint is not None and (
        not isinstance(cli_fingerprint, str) or not cli_fingerprint.strip()
    ):
        raise ValueError("cli_fingerprint must be a non-empty string")
    if active_cadence_seconds is not None and not is_finite_number(
        active_cadence_seconds
    ):
        raise ValueError("active_cadence_seconds must be a finite number")
    if warn_percent is not None and not is_finite_number(warn_percent):
        raise ValueError("warn_percent must be a finite number")
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_admit_refresh")
    return ProviderUsageRefreshAdmitOutcome.from_wire(
        binding(
            str(sase_home()),
            {
                "provider": provider,
                "context_id": context_id,
                "account_generation": account_generation,
                "operation_id": operation_id,
                "ttl_seconds": float(ttl_seconds),
                "cadence_seconds": float(cadence_seconds),
                "explicit": explicit,
                "adaptive": adaptive,
                "min_interval_seconds": (
                    None
                    if min_interval_seconds is None
                    else float(min_interval_seconds)
                ),
                "cli_fingerprint": (
                    None if cli_fingerprint is None else cli_fingerprint.strip()
                ),
                "active_cadence_seconds": (
                    None
                    if active_cadence_seconds is None
                    else float(active_cadence_seconds)
                ),
                "warn_percent": None if warn_percent is None else float(warn_percent),
            },
            current,
        )
    )


def mark_provider_usage_hot(
    provider: str,
    until: float,
    *,
    context_id: str = "default",
    now: float | None = None,
) -> ProviderUsageMarkHotOutcome | None:
    """Best-effort hot-hint write for *provider* expiring at *until*.

    Never raises: a hint must not add failure modes to launches or limit
    handling. Returns the parsed outcome, or ``None`` when the write was
    skipped or failed (logged at debug level).
    """
    try:
        checked_provider = require_provider_id(provider)
        checked_context = require_context_id(context_id)
        if not is_finite_number(until):
            raise ValueError("until must be a finite number")
        current = time.time() if now is None else now
        context = prepare_provider_usage_account_context(
            checked_provider, checked_context, now=current
        )
        binding = require_rust_binding("provider_usage_mark_hot")
        return ProviderUsageMarkHotOutcome.from_wire(
            binding(
                str(sase_home()),
                {
                    "provider": checked_provider,
                    "context_id": context.context_id,
                    "account_generation": context.account_generation,
                    "until": float(until),
                },
                current,
            )
        )
    except Exception:
        log.debug("could not mark usage hot for %r", provider, exc_info=True)
        return None


def mark_provider_usage_refresh_due(
    provider: str,
    context_id: str,
    account_generation: int,
    reason: str,
    *,
    due_at: float | None = None,
    now: float | None = None,
) -> ProviderUsageRefreshMarkDueOutcome:
    """Mark *provider* due once for *reason*, optionally at a future time."""
    provider = require_provider_id(provider)
    context_id = require_context_id(context_id)
    account_generation = require_account_generation(account_generation)
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason must be a non-empty string")
    if due_at is not None and not is_finite_number(due_at):
        raise ValueError("due_at must be a finite number")
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_mark_refresh_due")
    return ProviderUsageRefreshMarkDueOutcome.from_wire(
        binding(
            str(sase_home()),
            {
                "provider": provider,
                "context_id": context_id,
                "account_generation": account_generation,
                "reason": reason.strip(),
                "due_at": None if due_at is None else float(due_at),
            },
            current,
        )
    )


def record_provider_usage_refresh_attempt(
    provider: str,
    context_id: str,
    account_generation: int,
    outcome: str,
    *,
    retry_after_seconds: float | None = None,
    cadence_seconds: float = DEFAULT_USAGE_CADENCE_SECONDS,
    reason_code: str | None = None,
    min_interval_seconds: float | None = None,
    cli_fingerprint: str | None = None,
    adaptive: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Record backoff/cooldown after one provider refresh attempt."""
    provider = require_provider_id(provider)
    context_id = require_context_id(context_id)
    account_generation = require_account_generation(account_generation)
    if not isinstance(outcome, str) or not outcome.strip():
        raise ValueError("outcome must be a non-empty string")
    if retry_after_seconds is not None and (
        not is_finite_number(retry_after_seconds) or float(retry_after_seconds) < 0.0
    ):
        raise ValueError("retry_after_seconds must be a finite nonnegative number")
    if not is_finite_number(cadence_seconds) or float(cadence_seconds) <= 0.0:
        raise ValueError("cadence_seconds must be a finite positive number")
    if reason_code is not None and (
        not isinstance(reason_code, str) or not reason_code.strip()
    ):
        raise ValueError("reason_code must be a non-empty string")
    if min_interval_seconds is not None and not is_finite_number(min_interval_seconds):
        raise ValueError("min_interval_seconds must be a finite number")
    if cli_fingerprint is not None and (
        not isinstance(cli_fingerprint, str) or not cli_fingerprint.strip()
    ):
        raise ValueError("cli_fingerprint must be a non-empty string")
    if type(adaptive) is not bool:
        raise ValueError("adaptive must be a boolean")
    current = time.time() if now is None else now
    binding = require_rust_binding("provider_usage_record_refresh_attempt")
    recorded = binding(
        str(sase_home()),
        {
            "provider": provider,
            "context_id": context_id,
            "account_generation": account_generation,
            "outcome": outcome.strip(),
            "retry_after_seconds": (
                None if retry_after_seconds is None else float(retry_after_seconds)
            ),
            "cadence_seconds": float(cadence_seconds),
            "reason_code": (None if reason_code is None else reason_code.strip()),
            "min_interval_seconds": (
                None if min_interval_seconds is None else float(min_interval_seconds)
            ),
            "cli_fingerprint": (
                None if cli_fingerprint is None else cli_fingerprint.strip()
            ),
            "adaptive": adaptive,
        },
        current,
    )
    if not isinstance(recorded, dict):
        raise ProviderUsageStateError("refresh attempt record is not an object")
    return recorded
