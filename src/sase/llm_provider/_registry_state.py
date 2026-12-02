"""Shared cached registry state for the LLM provider registry.

Owns the process-lifetime caches (plugin manager, metadata payload, and
per-provider CLI availability) behind public accessors so the registry
facade's split modules share one canonical state without importing
``_``-private names across modules.
"""

from __future__ import annotations

import functools
import os
import shutil
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

import pluggy

from ._registry_catalog import build_llm_metadata_payload
from ._registry_metadata import llm_metadata_cache_policy, provider_metadata
from ._registry_plugins import build_llm_plugin_manager
from ._registry_routing import provider_cli_available as routing_cli_available

LLM_EXEC_PROVIDER_ENV = "SASE_LLM_EXEC_PROVIDER"

# Display helpers may run on the TUI thread, where invoking registry discovery
# would turn a paint into plugin loading and metadata I/O. Keep a reference to
# the existing registry cache's last successfully collected payload so those
# helpers can read its colors without resolving the registry themselves.
_published_llm_metadata_payload: Mapping[str, Any] | None = None


@functools.cache
def _cached_plugin_manager() -> pluggy.PluginManager:
    """Return a shared plugin manager containing every ``sase_llm`` plugin.

    Memoized for the process lifetime: entry-point discovery is walked
    exactly once. Tests that mock entry points must clear the cache via
    ``_cached_plugin_manager.cache_clear()``.
    """
    return build_llm_plugin_manager()


def iter_plugins() -> list[tuple[str, object]]:
    """Return registered ``(provider_name, plugin_instance)`` pairs."""
    return list(_cached_plugin_manager().list_name_plugin())


def _direct_metadata_payload() -> dict[str, Any]:
    """Collect LLM metadata directly from pluggy providers inside the host."""
    return build_llm_metadata_payload(
        iter_plugins(),
        provider_metadata,
        llm_metadata_cache_policy(),
    )


@functools.cache
def cached_metadata_payload() -> dict[str, Any]:
    """Return LLM metadata, memoized for the process lifetime.

    Matches the :func:`_cached_plugin_manager` pattern: entry-point discovery
    and per-plugin metadata collection happen once. Tests that monkeypatch
    entry points must clear both caches via
    ``_cached_plugin_manager.cache_clear()`` and
    ``cached_metadata_payload.cache_clear()``.
    """
    payload = _direct_metadata_payload()
    global _published_llm_metadata_payload
    _published_llm_metadata_payload = MappingProxyType(payload)
    return payload


def get_llm_metadata_payload() -> dict[str, Any]:
    """Return cached LLM provider metadata for diagnostics and UI callers."""
    return cached_metadata_payload()


def published_metadata_payload() -> Mapping[str, Any] | None:
    """Return the last successfully collected payload for memory-only readers.

    Display helpers on threads that must not trigger plugin discovery or
    metadata I/O read provider colors from this snapshot instead of resolving
    the registry. Returns ``None`` before the first successful metadata build.
    """
    return _published_llm_metadata_payload


@functools.cache
def provider_cli_available(provider_name: str) -> bool:
    """Return whether a registered provider's declared CLI is installed.

    The process-lifetime cache mirrors the registry metadata caches so Models
    panel refreshes and alias peeks never repeat ``PATH`` scans per row.  A
    ``SASE_<PROVIDER>_PATH`` override takes precedence over the plugin's
    ``llm_autodetect_cli_name``.  Providers that declare no CLI are always
    available.

    Tests that change provider metadata, ``PATH``, or a provider-path override
    should call ``provider_cli_available.cache_clear()``.
    """
    return routing_cli_available(
        provider_name,
        cached_metadata_payload(),
        environ=os.environ,
        which=shutil.which,
    )
