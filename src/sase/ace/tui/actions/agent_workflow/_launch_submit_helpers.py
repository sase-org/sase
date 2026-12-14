"""Shared helpers for ACE launch submission."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path

from ...launch_count import LaunchCount
from ...util.pump_tasks import spawn_pump_free_task
from ._launch_records import LaunchRecordContext
from ._types import PromptContext

log = logging.getLogger(__name__)


def submitted_vcs_prompt_prefix(prompt: str) -> str | None:
    """Return ``#<workflow>:<ref>`` for *prompt*'s leading VCS tag, if any.

    Project tags (``+<project>``) resolve through the tag-aware helper. When
    tags sit side by side, this is the first one.
    """
    from sase.project_tags import (
        effective_vcs_workflow_tag_with_catalog,
        peek_project_tag_catalog,
    )
    from sase.macro._parsing import extract_project_from_vcs_tag

    tag = effective_vcs_workflow_tag_with_catalog(
        prompt.strip() + " ", peek_project_tag_catalog()
    )
    if tag is None:
        return None
    ref = extract_project_from_vcs_tag(tag)
    if not ref:
        return None
    workflow_type = vcs_workflow_type_from_tag(tag)
    if not workflow_type:
        return None
    return f"#{workflow_type}:{ref}"


def _submitted_vcs_prompt_prefixes(prompt: str) -> tuple[str, ...]:
    """Return the prefix of every project *prompt* leads with, in typed order."""
    from sase.project_tags import (
        leading_project_tag_cluster,
        peek_project_tag_catalog,
    )

    cluster = leading_project_tag_cluster(prompt, peek_project_tag_catalog())
    if cluster is not None:
        return cluster.refs
    prefix = submitted_vcs_prompt_prefix(prompt)
    return () if prefix is None else (prefix,)


def vcs_workflow_type_from_tag(tag: str) -> str | None:
    """Return the workflow-type prefix (e.g. ``"gh"``) of a leading VCS tag."""
    body = tag.strip()
    if not body.startswith("#"):
        return None
    body = body[1:]
    for suffix in ("!!", "??"):
        idx = body.find(suffix)
        if idx != -1:
            body = body[:idx] + body[idx + len(suffix) :]
            break
    for sep in ("(", ":", "_", "+"):
        idx = body.find(sep)
        if idx != -1:
            return body[:idx] or None
    return body or None


def launch_toast_label(prompt: str, fallback: str) -> str:
    """Return the launch-toast label for *prompt*.

    The prompt bar's ``ctx`` is baked when the bar opens; cycling the bar text
    with ``<ctrl+p>`` to a different VCS ref only mutates the text, never the
    context. Deriving the label from the submitted text keeps the "Launching
    agent for ..." toast honest about the cycled-to ref instead of the stale
    baked ``ctx.display_name``. Falls back to *fallback* when the prompt has no
    recognized leading VCS tag. Both spellings are projected through the
    memory-only display map so a directory key never reaches the toast.
    """
    from sase.macro._parsing import extract_project_from_vcs_tag
    from sase.project_display_names import humanize_cl_name

    prefix = submitted_vcs_prompt_prefix(prompt)
    if prefix is None:
        return humanize_cl_name(fallback)
    return humanize_cl_name(extract_project_from_vcs_tag(prefix) or fallback)


def several_launch_toast(count: LaunchCount, suffix: str = "") -> str:
    """Return the toast for a prompt that starts more than one agent."""
    names = count.workspaces()
    where = (
        " ".join(label for label, _accent in names)
        if len(names) > 1
        else count.axes_label()
    )
    return f"Launching {count.total_label()}{f' · {where}' if where else ''}{suffix}…"


def record_submit_time_vcs_replay(prompt: str) -> None:
    """Refresh the Space MRU from the prompt actually submitted.

    ``record_vcs_macro_usage`` already drops the implicit ``#git:home``
    default and known non-launchable projects, so this is safe to call for
    every ACE submit including home-mode and bulk fan-out. Tags side by side
    are all recorded, the first one last so it becomes the current project.
    """
    prefixes = _submitted_vcs_prompt_prefixes(prompt)
    if not prefixes:
        return
    try:
        from sase.history.vcs_macro_mru import record_vcs_macro_usage

        for prefix in reversed(prefixes):
            record_vcs_macro_usage(prefix)
    except Exception:
        log.debug("Failed to refresh Space replay target", exc_info=True)


def schedule_submit_time_vcs_replay(app: object, prompts: Sequence[str]) -> None:
    """Refresh the Space MRU for submitted *prompts* off the UI thread.

    Working out each prompt's VCS prefix can load the project-tag catalog and
    recording it writes the MRU file, so neither belongs in the submit handler
    that must return before the prompt bar's removal is painted.
    """

    # Synchronously flag the launchable-MRU snapshot stale: pure memory, so
    # a `<space>` pressed before the rebuild lands opens blank (phase
    # space-prefill) instead of serving the pre-launch MRU head.
    mark_pending = getattr(app, "mark_launchable_mru_refresh_pending", None)
    if callable(mark_pending):
        try:
            mark_pending()
        except Exception:
            log.debug("Launchable MRU pending-mark skipped", exc_info=True)

    def record_all() -> None:
        for prompt in prompts:
            record_submit_time_vcs_replay(prompt)

    def request_refresh() -> None:
        request = getattr(app, "request_launchable_mru_refresh", None)
        if callable(request):
            try:
                request(reason="launch")
            except Exception:
                log.debug("Launchable MRU refresh skipped", exc_info=True)

    async def record_off_thread() -> None:
        await asyncio.to_thread(record_all)
        request_refresh()

    task = spawn_pump_free_task(
        app,
        record_off_thread(),
        name="launch-vcs-replay",
        registry_attr="_launch_vcs_replay_tasks",
    )
    if task is None:
        # No running event loop means no UI to keep responsive.
        record_all()
        request_refresh()


def dispatch_payload_from_prompt_context(ctx: PromptContext) -> dict[str, object]:
    """Return launch payload fields that identify portable dispatch source."""
    project_name = Path(ctx.project_file).expanduser().parent.name or ctx.project_name
    payload: dict[str, object] = {
        "display_name": ctx.display_name,
        "project_name": ctx.project_name,
        "workflow_name": ctx.workflow_name,
        "project": project_name,
    }
    if ctx.cl_name and ctx.cl_name != project_name:
        payload["patch_ref"] = ctx.cl_name
    return payload


def launch_record_context_from_prompt_context(
    ctx: PromptContext,
) -> LaunchRecordContext:
    project_name = Path(ctx.project_file).expanduser().parent.name
    cl_name = ctx.cl_name or (project_name if not ctx.is_home_mode else "")
    if not cl_name:
        cl_name = ctx.history_sort_key or ctx.display_name
    return launch_record_context(
        display_name=ctx.display_name,
        project_file=ctx.project_file,
        cl_name=cl_name,
        is_project_agent=not ctx.is_home_mode and cl_name == project_name,
    )


def launch_record_context(
    *,
    display_name: str,
    project_file: str,
    cl_name: str,
    is_project_agent: bool | None = None,
) -> LaunchRecordContext:
    project_name = Path(project_file).expanduser().parent.name
    resolved_cl_name = cl_name or project_name or display_name
    return LaunchRecordContext(
        display_name=display_name,
        project_file=project_file,
        cl_name=resolved_cl_name,
        is_project_agent=(
            resolved_cl_name == project_name
            if is_project_agent is None
            else is_project_agent
        ),
    )


__all__ = [
    "launch_record_context",
    "launch_record_context_from_prompt_context",
    "launch_toast_label",
    "record_submit_time_vcs_replay",
    "schedule_submit_time_vcs_replay",
    "several_launch_toast",
    "submitted_vcs_prompt_prefix",
    "vcs_workflow_type_from_tag",
]
