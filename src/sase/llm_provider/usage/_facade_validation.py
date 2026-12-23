"""Argument validators shared by the usage-refresh facade modules."""

from __future__ import annotations

from sase.llm_provider.provider_disable import is_provider_id


def require_context_id(value: object) -> str:
    """Validate an opaque provider context, operation, or lease identifier."""
    if not isinstance(value, str):
        raise ValueError("context identifier must be a string")
    if not is_provider_id(value):
        raise ValueError("context identifier must be non-empty plain text")
    return value


def require_account_generation(value: object) -> int:
    """Validate a generation fence value."""
    if type(value) is not int or value < 0:
        raise ValueError("account_generation must be a nonnegative integer")
    return value
