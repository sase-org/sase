"""Shared durable submission helpers for ACE agent actions."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sase.ace.tui.durable_ops import (
    agent_directive_concurrency_key,
    agent_tribe_concurrency_key,
    cleanup_concurrency_key,
    launch_concurrency_key,
    operation_fingerprint,
    sase_command_argv,
)
from sase.ops.names import (
    AGENT_CLEANUP,
    AGENT_DRAIN,
    AGENT_PERSIST_DIRECTIVE,
    AGENT_PERSIST_HIJACK,
    AGENT_PERSIST_RECOVER,
    AGENT_REVERT,
    MACHINE_AGENT_ACTION,
    MACHINE_ATTENTION_ACTION,
    REBOOT_RESUME,
    RUN_LAUNCH,
)

from .proc_actions import TrackedProcCompletion


def submit_agent_directive(
    app: Any,
    *,
    artifacts_dir: str,
    payload: Mapping[str, Any],
    cl_name: str,
    display_name: str,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
    tribe_store: bool = False,
    duplicate_message: str = "A directive update is already running for this agent",
) -> bool:
    """Submit ``sase agent persist-directive`` through the durable adapter."""
    request_payload = dict(payload)
    request_payload.setdefault("artifacts_dir", artifacts_dir)
    key = (
        agent_tribe_concurrency_key()
        if tribe_store
        else agent_directive_concurrency_key(artifacts_dir)
    )
    submitted = app._submit_durable_proc(
        sase_command_argv("agent", "persist-directive", artifacts_dir),
        operation=AGENT_PERSIST_DIRECTIVE,
        request=request_payload,
        request_fingerprint=operation_fingerprint(
            AGENT_PERSIST_DIRECTIVE, request_payload
        ),
        concurrency_keys=(key,),
        proc_type="agent-directive",
        display_name=display_name,
        cl_name=cl_name,
        project_file=artifacts_dir,
        duplicate_message=duplicate_message,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    return submitted is not None


def submit_agent_revert(
    app: Any,
    *,
    name: str,
    payload: Mapping[str, Any],
    cl_name: str,
    project_file: str,
    display_name: str,
    concurrency_key: str,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
) -> bool:
    """Submit ``sase agent revert`` through the durable adapter."""
    submitted = app._submit_durable_proc(
        sase_command_argv("agent", "revert", name),
        operation=AGENT_REVERT,
        request=payload,
        request_fingerprint=operation_fingerprint(AGENT_REVERT, payload),
        concurrency_keys=(concurrency_key,),
        proc_type="revert_agent",
        display_name=display_name,
        cl_name=cl_name,
        project_file=project_file,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=True,
    )
    return submitted is not None


def _hijack_target_key(project_file: str, session_or_name: str) -> str:
    """Return the target-level dedup key for one TUI hijack submission."""
    try:
        from sase.agent.hijack.ledger import target_key_for
    except Exception:
        import hashlib

        base = f"{project_file or ''}::{session_or_name or ''}"
        return hashlib.sha256(base.encode("utf-8")).hexdigest()
    try:
        return target_key_for(project_file, session_or_name)
    except Exception:
        import hashlib

        base = f"{project_file or ''}::{session_or_name or ''}"
        return hashlib.sha256(base.encode("utf-8")).hexdigest()


def submit_agent_hijack(
    app: Any,
    *,
    name: str,
    identity: str,
    cl_name: str,
    project_file: str,
    display_name: str,
    session_name: str | None = None,
    action: str = "hijack",
    hijack_id: str | None = None,
    target_key: str | None = None,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
) -> bool:
    """Submit ``sase agent persist-hijack`` as a durable TUI proc."""
    payload: dict[str, Any] = {"name": name, "action": action or "hijack"}
    if hijack_id:
        payload["hijack_id"] = hijack_id
    resolved_target = target_key or _hijack_target_key(
        project_file, session_name or name
    )
    payload["target_key"] = resolved_target
    payload["project_file"] = project_file
    if session_name:
        payload["session_name"] = session_name
    submitted = app._submit_durable_proc(
        sase_command_argv("agent", "persist-hijack"),
        operation=AGENT_PERSIST_HIJACK,
        request=payload,
        request_fingerprint=operation_fingerprint(AGENT_PERSIST_HIJACK, payload),
        concurrency_keys=(f"agent-hijack:{resolved_target}",),
        proc_type="agent-hijack",
        display_name=display_name,
        cl_name=cl_name,
        project_file=project_file,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    return submitted is not None


def submit_agent_recovery(
    app: Any,
    *,
    name: str,
    hijack_id: str,
    expected_revision: int,
    action: str,
    cl_name: str,
    project_file: str,
    display_name: str,
    model: str | None = None,
    prompt: str | None = None,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
) -> bool:
    """Submit one CAS-pinned recovery action through a durable proc."""
    payload: dict[str, Any] = {
        "name": name,
        "expected_hijack_id": hijack_id,
        "expected_revision": int(expected_revision),
        "action": action,
    }
    if model:
        payload["model"] = model
    if prompt is not None:
        payload["prompt"] = prompt
    submitted = app._submit_durable_proc(
        sase_command_argv("agent", "persist-recover"),
        operation=AGENT_PERSIST_RECOVER,
        request=payload,
        request_fingerprint=operation_fingerprint(AGENT_PERSIST_RECOVER, payload),
        concurrency_keys=(f"agent-hijack-recovery:{hijack_id}",),
        proc_type="agent-recover",
        display_name=display_name,
        cl_name=cl_name,
        project_file=project_file,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    return submitted is not None


def submit_agent_launch(
    app: Any,
    *,
    prompt: str,
    workflow: str,
    cl_name: str,
    project_file: str,
    display_name: str,
    extra_payload: Mapping[str, Any] | None = None,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
    on_handle: Callable[[str, str], None] | None = None,
) -> Any:
    """Submit ``sase run`` through the durable adapter.

    ACE is the trusted surface that confirms forced agent-name reuse (the
    ``%id(!name)`` marker a kill-and-edit relaunch writes), so every launch it
    submits authorizes the child ``sase run`` to consume that marker via the
    ``allow_force_reuse`` payload field. A plain ``sase run`` invoked without a
    request sidecar (a turn, an agent skill) has no such field and keeps the
    default unauthorized behavior. The field is placed last so it can never be
    overridden by *extra_payload*.
    """
    payload = {
        "prompt": prompt,
        "workflow": workflow,
        **dict(extra_payload or {}),
        "allow_force_reuse": True,
    }
    return app._submit_durable_proc(
        sase_command_argv("run"),
        operation=RUN_LAUNCH,
        request=payload,
        request_fingerprint=operation_fingerprint(RUN_LAUNCH, payload),
        concurrency_keys=(launch_concurrency_key(workflow),),
        proc_type="launch",
        display_name=display_name,
        cl_name=cl_name,
        project_file=project_file,
        on_complete=on_complete,
        on_handle=on_handle,
        reload_on_complete=False,
        notify_on_complete=False,
    )


def submit_provider_drain(
    app: Any,
    *,
    provider: str,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
) -> bool:
    """Submit ``sase agent drain`` through the durable adapter."""
    argv = sase_command_argv("agent", "drain", provider, "--yes", "--json")
    payload: dict[str, Any] = {
        "provider": provider,
        "origin": "ace_manual_disable",
        "automatic": True,
    }
    label = f"Drain {provider.upper()}"
    submitted = app._submit_durable_proc(
        argv,
        operation=AGENT_DRAIN,
        request=payload,
        request_fingerprint=operation_fingerprint(AGENT_DRAIN, payload),
        concurrency_keys=(f"provider-drain:{provider}",),
        proc_type="agent.drain",
        label=label,
        display_name=label,
        cwd=Path.home(),
        duplicate_message=f"A provider drain is already running for {provider.upper()}",
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    return submitted is not None


def submit_reboot_resume(
    app: Any,
    *,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
) -> bool:
    """Submit ``sase reboot resume --all`` through the durable adapter.

    The request leaves out unfinished commits and unsaved work, which a person
    can include on the command line.
    """
    payload = {"leave_warned": True}
    submitted = app._submit_durable_proc(
        sase_command_argv("reboot", "resume", "--all"),
        operation=REBOOT_RESUME,
        request=payload,
        request_fingerprint=operation_fingerprint(REBOOT_RESUME, payload),
        concurrency_keys=("reboot-resume",),
        proc_type="reboot-resume",
        display_name="Continue paused agents",
        cwd=Path.home(),
        duplicate_message="The paused agents are already being continued",
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    return submitted is not None


def submit_agent_cleanup(
    app: Any,
    *,
    proc_type: str,
    identity: str,
    payload: Mapping[str, Any],
    cl_name: str,
    project_file: str,
    display_name: str,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
    on_settled: Callable[[], None] | None = None,
) -> bool:
    """Submit ``sase agent persist-cleanup`` through the durable adapter."""
    request_payload = dict(payload)
    request_payload.setdefault("action", proc_type)
    submitted = app._submit_durable_proc(
        sase_command_argv("agent", "persist-cleanup"),
        operation=AGENT_CLEANUP,
        request=request_payload,
        request_fingerprint=operation_fingerprint(AGENT_CLEANUP, request_payload),
        concurrency_keys=(cleanup_concurrency_key(proc_type, identity),),
        proc_type=proc_type,
        display_name=display_name,
        cl_name=cl_name,
        project_file=project_file,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
        on_settled=on_settled,
    )
    return submitted is not None


def submit_machine_agent_action(
    app: Any,
    *,
    kind: str,
    alias: str,
    agent_names: Sequence[str],
    payload: Mapping[str, Any],
    display_name: str,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
) -> bool:
    """Submit ``sase machine agent`` through the durable adapter."""
    extra = list(agent_names)
    if kind == "fork":
        instruction = payload.get("fork_prompt")
        if instruction:
            extra.append(str(instruction))
    argv = sase_command_argv("machine", "agent", kind, alias, *extra)
    submitted = app._submit_durable_proc(
        argv,
        operation=MACHINE_AGENT_ACTION,
        request=dict(payload),
        request_fingerprint=operation_fingerprint(MACHINE_AGENT_ACTION, payload),
        concurrency_keys=(f"ace:machine-agent:{alias}:{kind}",),
        proc_type=f"machine.agent.{kind}",
        display_name=display_name,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    return submitted is not None


def submit_machine_attention_action(
    app: Any,
    *,
    kind: str,
    alias: str,
    request_id: str,
    payload: Mapping[str, Any],
    display_name: str,
    on_complete: Callable[[TrackedProcCompletion[Any]], None] | None = None,
) -> bool:
    """Submit ``sase machine attention`` through the durable adapter."""
    argv = sase_command_argv("machine", "attention", kind, alias, request_id)
    submitted = app._submit_durable_proc(
        argv,
        operation=MACHINE_ATTENTION_ACTION,
        request=dict(payload),
        request_fingerprint=operation_fingerprint(MACHINE_ATTENTION_ACTION, payload),
        concurrency_keys=(f"ace:machine-attention:{alias}:{request_id}",),
        proc_type=f"machine.attention.{kind}",
        display_name=display_name,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    return submitted is not None


__all__ = [
    "submit_agent_hijack",
    "submit_agent_cleanup",
    "submit_agent_directive",
    "submit_agent_launch",
    "submit_machine_agent_action",
    "submit_machine_attention_action",
    "submit_provider_drain",
    "submit_reboot_resume",
    "submit_agent_revert",
]
