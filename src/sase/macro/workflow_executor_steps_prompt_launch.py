"""Launch-selection helpers for workflow prompt steps."""

import json
import os
from collections.abc import Mapping
from typing import Any

from sase.llm_provider.launch_selection import LaunchSelection
from sase.llm_provider.provider_priority import ProviderRoutingContext
from sase.macro.directives import PromptDirectives


def _read_agent_meta(artifacts_dir: str) -> dict[str, Any] | None:
    meta_path = os.path.join(artifacts_dir, "agent_meta.json")
    try:
        with open(meta_path, encoding="utf-8") as stream:
            meta = json.load(stream)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return meta if isinstance(meta, dict) else None


def _launch_selection_from_agent_meta(
    artifacts_dir: str,
    *,
    directives: PromptDirectives,
) -> LaunchSelection | None:
    """Return the recorded agent model when the prompt has no ``%model``.

    Default ``sase pipe`` inherit copies the parent's ``llm_provider`` and
    ``model`` into the successor artifacts dir but does not prepend
    ``%model``. Without this fallback the anonymous workflow step would
    resolve ``llm_provider.default_model`` (Claude on a host that has the
    CLI) and break the inherit contract.
    """
    if getattr(directives, "model", None):
        return None
    meta = _read_agent_meta(artifacts_dir)
    if meta is None:
        return None
    reservation = meta.get("model_alias_reservation")
    if isinstance(reservation, dict) and reservation.get("provisional"):
        return None
    provider = meta.get("llm_provider")
    model = meta.get("model")
    if not isinstance(provider, str) or not provider:
        return None
    if not isinstance(model, str) or not model:
        return None
    effort = meta.get("reasoning_effort")
    if effort is not None and not isinstance(effort, str):
        effort = None
    if effort is not None:
        from sase.llm_provider.registry import honoured_reasoning_effort

        effort = honoured_reasoning_effort(provider, effort, model=model)
    raw_trail = meta.get("model_alias_trail")
    alias_trail: tuple[str, ...] = ()
    if isinstance(raw_trail, list) and all(
        isinstance(item, str) and item for item in raw_trail
    ):
        alias_trail = tuple(raw_trail)
    return LaunchSelection(
        provider=provider,
        model=model,
        reasoning_effort=effort,
        effort_explicit=False,
        alias_trail=alias_trail,
        default_model_alias=meta.get("model_alias"),
        pacing=meta.get("model_pacing"),
    )


def resolve_prompt_step_launch_selection(
    artifacts_dir: str,
    *,
    directives: PromptDirectives,
    provider_disables: Any = None,
    routing_context: ProviderRoutingContext | None = None,
) -> LaunchSelection:
    """Pick reservation, then inherited agent meta, then default_model."""
    from sase.llm_provider.launch_selection import (
        launch_selection_from_reservation,
        resolve_launch_selection,
    )
    from sase.llm_provider.provider_priority import resolve_provider_routing_context

    if routing_context is None:
        routing_context = resolve_provider_routing_context(
            provider_disables=(
                provider_disables if isinstance(provider_disables, Mapping) else None
            )
        )
    meta = _read_agent_meta(artifacts_dir) or {}
    reservation = meta.get("model_alias_reservation")
    provisional = isinstance(reservation, dict) and reservation.get("provisional")
    if (
        isinstance(reservation, dict)
        and reservation.get("redeemed") is False
        and not provisional
    ):
        launch_selection = launch_selection_from_reservation(
            reservation,
            directives=directives,
            model_pacing=meta.get("model_pacing"),
            routing_context=routing_context,
        )
        # Spend invalidated reservations too. Their stale targets must not
        # be inherited when a person has changed the effective routing.
        _mark_model_alias_reservation_redeemed(artifacts_dir, reservation)
        if launch_selection is not None:
            return launch_selection
    elif not provisional:
        inherited = _launch_selection_from_agent_meta(
            artifacts_dir, directives=directives
        )
        if inherited is not None:
            return inherited
    selection = resolve_launch_selection(
        directives,
        directives.model_alias_overrides,
        consume=True,
        routing_context=routing_context,
    )
    assert selection is not None
    if provisional:
        # Replace the preview and its model together. A failed write leaves
        # the preview unredeemable on a retry.
        update_root_agent_meta_from_launch(
            artifacts_dir,
            directives=directives,
            launch_selection=selection,
            discard_provisional=True,
        )
    return selection


def _mark_model_alias_reservation_redeemed(
    artifacts_dir: str,
    reservation: dict[str, Any],
) -> None:
    from sase.axe.run_agent_helpers import update_meta_fields

    redeemed = dict(reservation)
    redeemed["redeemed"] = True
    update_meta_fields(artifacts_dir, {"model_alias_reservation": redeemed})


def update_root_agent_meta_from_launch(
    artifacts_dir: str,
    *,
    directives: PromptDirectives,
    launch_selection: LaunchSelection,
    discard_provisional: bool = False,
) -> None:
    """Reconcile agent_meta.json with the authoritative launch selection."""
    from sase.axe.run_agent_helpers import update_meta_fields

    root_model_alias = (
        directives.model_alias
        if directives.model
        else launch_selection.default_model_alias
    )
    step_model_alias_trail = list(launch_selection.alias_trail)
    root_meta_fields: dict[str, Any] = {
        "model": launch_selection.model,
        "llm_provider": launch_selection.provider,
        "model_alias_origin": launch_selection.alias_origin,
        "explicit_concrete_model_directive": (
            getattr(launch_selection, "explicit_concrete_model_directive", False)
        ),
    }
    remove_keys: list[str] = []
    if discard_provisional:
        remove_keys.append("model_alias_reservation")
    if root_model_alias:
        root_meta_fields["model_alias"] = root_model_alias
    else:
        remove_keys.append("model_alias")
    if launch_selection.pacing is not None:
        root_meta_fields["model_pacing"] = launch_selection.pacing
    else:
        remove_keys.append("model_pacing")
    if step_model_alias_trail:
        root_meta_fields["model_alias_trail"] = step_model_alias_trail
    else:
        remove_keys.append("model_alias_trail")
    if launch_selection.reasoning_effort:
        root_meta_fields["reasoning_effort"] = launch_selection.reasoning_effort
    else:
        remove_keys.append("reasoning_effort")
    update_meta_fields(
        artifacts_dir,
        root_meta_fields,
        remove_keys=tuple(remove_keys),
    )
