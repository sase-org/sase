"""File viewing methods for sase's TUI app."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from sase.pager import (
    AttachedTarget,
    AttachedTargetHandler,
    PagerDocument,
    PagerOrigin,
    PagerSection,
    PagerScreen,
    PagerTargetSpan,
    document_from_paths,
)
from sase.artifact_ref_operations import split_link_location
from sase.pager.app import PendingAction
from sase.pager._resolve_location import apply_link_location
from sase.pager.known_kinds import freeze_known_kinds, known_kinds_from_link_context
from sase.pager.link_context import LinkResolutionContext, default_link_context
from sase.pager.resolve import (
    LinkResolution,
    link_target_for_artifact_entry_target,
    resolve_link,
)
from sase.pager.syntax_policy import pager_syntax_session_from_config

from ....hint_types import ViewFilesResult
from ....hints import build_editor_args
from ..clipboard import schedule_copy_delivery
from ...util.external_tool import suspend_for_external_tool
from ...util.pump_tasks import spawn_pump_free_task
from ...util.trace import tui_trace
from ...widgets import AgentDetail, PatchDetail, HintInputBar
from ._types import HintMixinBase

if TYPE_CHECKING:
    from ...models.agent import Agent
    from ...widgets.prompt_panel._agent_display_state import (
        AgentHintRender,
        CommitViewSpec,
    )


_AGENT_HINT_RENDER_REGISTRY = "_agent_hint_render_tasks"

#: `AttachedTarget` kind for a commit hint listed in `_commit_manifest_section`.
_COMMIT_TARGET_KIND = "commit"


def build_pager_document(
    files: Sequence[str],
    commit_specs: Sequence[CommitViewSpec] = (),
    *,
    link_context: LinkResolutionContext | None = None,
    bead_sections: Sequence[PagerSection] = (),
    attachment_sections: Mapping[str, Sequence[PagerSection]] | None = None,
) -> PagerDocument:
    """Read every selected file and assemble one `PagerDocument`.

    Does real file I/O (design doc phase `ace` step 1) and so must run off
    the event loop (`tui_perf` rule 1) — callers dispatch this through
    ``asyncio.to_thread`` before touching UI state. Bead sections come from
    the caller and are already resolved off-thread. So are *attachment_sections*,
    keyed by their path in *files*; those files are never read as plain text here.
    """
    resolved_context = default_link_context() if link_context is None else link_context
    known_kinds = known_kinds_from_link_context(resolved_context)
    prepared = attachment_sections or {}
    document = document_from_paths(
        [path for path in files if path not in prepared],
        link_context=resolved_context,
        known_kinds=known_kinds,
    )
    if prepared:
        from ._view_attachments import with_attachment_sections

        document = with_attachment_sections(document, files, prepared)
    if not commit_specs and not bead_sections:
        return document
    commit_sections = (
        (_commit_manifest_section(commit_specs, known_kinds=known_kinds),)
        if commit_specs
        else ()
    )
    sections = (*commit_sections, *bead_sections, *document.sections)
    title = document.title
    if bead_sections and not files:
        if len(bead_sections) == 1:
            title = bead_sections[0].title
        else:
            title = f"{len(bead_sections)} beads"
    elif bead_sections and files:
        if len(bead_sections) == 1:
            bead_label = "1 bead"
        else:
            bead_label = f"{len(bead_sections)} beads"
        file_label = "1 file" if len(files) == 1 else f"{len(files)} files"
        title = f"{bead_label} · {file_label}"
    return PagerDocument(
        sections=sections,
        title=title,
        origin=document.origin,
        link_context=document.link_context,
    )


def _commit_manifest_section(
    commit_specs: Sequence[CommitViewSpec],
    *,
    known_kinds: Sequence[str] = (),
) -> PagerSection:
    """One small section listing selected commits, keyed via `AttachedTarget`.

    A `CommitViewSpec` has no rendered text a scanner could ever discover
    (design doc section D3: "the scanner cannot recover ... objects, not
    substrings") — this is the one caller-cooperation point the `document`
    phase built `AttachedTarget` for. Materialized report hints need no such
    treatment: their written content already contains scannable typed refs.

    The rendered commit subjects are ordinary prose, though, so this
    section freezes the same configured kinds as the file sections beside
    it — a typed ref in a subject must not be mis-scanned as a file path.
    """
    lines: list[str] = []
    targets: list[AttachedTarget] = []
    offset = 0
    for spec in commit_specs:
        label = spec.short_sha or spec.sha
        line = f"{label}  {spec.subject}".rstrip()
        targets.append(
            AttachedTarget(
                kind=_COMMIT_TARGET_KIND,
                target=spec,
                start=offset,
                end=offset + len(label),
            )
        )
        lines.append(line)
        offset += len(line) + 1
    body = "\n".join(lines) + "\n"
    return PagerSection(
        identity="pager-commits",
        title="Selected commits",
        kind=_COMMIT_TARGET_KIND,
        body=body,
        targets=tuple(targets),
        origin=PagerOrigin.DIFF,
        known_kinds=freeze_known_kinds(known_kinds),
    )


def _handle_commit_attached_target(
    screen: PagerScreen,
    target: PagerTargetSpan,
    action: PendingAction,
) -> None:
    """Dispatch a pressed commit label from inside the pager (design doc D8)."""
    from ...modals.commit_view_modal import CommitViewModal

    spec = cast("CommitViewSpec", target.target)
    if action == "copy":
        schedule_copy_delivery(
            screen,
            spec.sha or spec.short_sha,
            copied_label="commit SHA",
            task_name="sase-pager-copy-commit",
        )
        return
    if action == "edit":
        if not spec.diff_path:
            screen.notify(
                f"No raw diff path for commit {spec.short_sha or spec.sha}",
                severity="warning",
            )
            return
        editor = os.environ.get("EDITOR") or "nvim"
        argv = build_editor_args(editor, [os.path.expanduser(spec.diff_path)])
        with suspend_for_external_tool(
            screen.app,
            action="pager_open_editor",
            tool_kind="editor",
            command=argv[0],
            path_count=1,
        ):
            subprocess.run(argv, check=False)
        return
    screen.app.push_screen(CommitViewModal((spec,)))


def resolve_ref_from_link_index(
    app: object,
    ref: str,
    *,
    context: LinkResolutionContext | None = None,
) -> LinkResolution:
    index = getattr(app, "_link_index", None)
    targets_by_ref = getattr(index, "targets_by_ref", None)
    target_for = getattr(index, "target_for", None)
    split = split_link_location(ref)
    base = split.base
    if targets_by_ref is not None and callable(target_for) and base in targets_by_ref:
        target = target_for(base)
        if target is None:
            return LinkResolution()
        resolved = link_target_for_artifact_entry_target(base, target, context=context)
        if resolved is not None:
            return LinkResolution(target=apply_link_location(resolved, split.location))
    return resolve_link(ref, context=context)


class FileViewingMixin(HintMixinBase):
    """Mixin providing file viewing actions."""

    def action_view_files(self) -> None:
        """View files for the current Patch or Agent, tracing the keypath.

        Wraps the whole ``v`` keypath so a capture can read the keypress →
        hint-bar-visible interval out of ``tui_trace.jsonl`` directly.
        """
        with tui_trace("agents.view_files", tab=self.current_tab):
            self._action_view_files_impl()

    def _action_view_files_impl(self) -> None:
        """View files for the current Patch or Agent."""
        if self._refocus_existing_hint_bar():
            return

        self._hint_tool_call_reports = {}
        self._hint_glossary_reports = {}
        self._hint_memory_reports = {}
        self._hint_memory_version_pins = {}
        self._hint_artifact_read_refs = {}
        self._hint_commit_views = {}
        if self.current_tab == "agents":
            self._view_agent_files()
            return

        patches = getattr(
            self,
            "patches",
            getattr(self, "changespecs", []),  # legacy compatibility alias
        )
        if not patches:
            return

        patch = patches[self.current_idx]

        # Re-render detail with hints
        detail_widget = self.query_one("#detail-panel", PatchDetail)  # type: ignore[attr-defined]
        query_str = self.canonical_query_string  # type: ignore[attr-defined]
        hint_mappings, _, _, _ = detail_widget.update_display_with_hints(
            patch,
            query_str,
            hints_for=None,
            hooks_collapsed=self.hooks_collapsed,  # type: ignore[attr-defined]
            stitches_collapsed=getattr(
                self,
                "stitches_collapsed",
                getattr(self, "commits_collapsed", None),
            ),
            mentors_collapsed=self.mentors_collapsed,  # type: ignore[attr-defined]
            timestamps_collapsed=self.timestamps_collapsed,  # type: ignore[attr-defined]
            deltas_collapsed=self.deltas_collapsed,  # type: ignore[attr-defined]
        )

        if not hint_mappings:  # No files available
            self.notify("No files available to view", severity="warning")  # type: ignore[attr-defined]
            self._refresh_display()  # type: ignore[attr-defined]
            return

        # Store state for later processing
        self._hint_mode_active = True
        self._hint_mode_hints_for = None  # "all" hints
        self._hint_mappings = hint_mappings
        self._hint_patch_name = patch.name
        self._hint_changespec_name = patch.name  # type: ignore[attr-defined] # legacy compatibility alias

        # Mount the hint input bar
        detail_container = self.query_one("#detail-container")  # type: ignore[attr-defined]
        if not detail_container.is_attached:
            return
        hint_bar = HintInputBar(mode="view", id="hint-input-bar")
        detail_container.mount(hint_bar)

    def _view_agent_files(self) -> None:
        """View files for the current agent (Agents tab), traced end to end."""
        with tui_trace("agents.view_agent_files") as extra:
            self._view_agent_files_impl(extra)

    def _view_agent_files_impl(self, extra: dict[str, object]) -> None:
        """View files for the current agent (Agents tab)."""
        if self._refocus_existing_hint_bar():
            extra["outcome"] = "refocused"
            return

        from ..agents._archive_actions import resolve_agents_read_agent

        agent = resolve_agents_read_agent(self)
        if agent is None:
            extra["outcome"] = "no_agent"
            return

        extra["agent_session_container"] = agent.is_agent_session_container_row
        try:
            from ...widgets import AgentDetail as _HintAgentDetail

            _hint_detail = self.query_one("#agent-detail-panel", _HintAgentDetail)  # type: ignore[attr-defined]
            ensure = getattr(_hint_detail, "ensure_main_deck_shown", None)
            if callable(ensure):
                ensure()
        except Exception:
            pass

        # Enter hint mode and paint the input before starting the annotated
        # document render. The readiness event bridges the after-refresh spawn
        # gap so a submission can never race partially published mappings.
        self._cancel_agent_hint_render_tasks()
        session = self._agent_hint_render_session
        agent_identity = tuple(agent.identity)
        ready = asyncio.Event()
        self._agent_hint_render_identity = agent_identity
        self._agent_hint_render_ready = ready
        self._hint_mode_active = True
        self._hint_mode_hints_for = None  # "all" hints
        self._hint_mappings = {}
        self._hint_tool_call_reports = {}
        self._hint_glossary_reports = {}
        self._hint_memory_reports = {}
        self._hint_memory_version_pins = {}
        self._hint_artifact_read_refs = {}
        self._hint_commit_views = {}
        self._hint_patch_name = agent.cl_name
        self._hint_changespec_name = agent.cl_name  # type: ignore[attr-defined] # legacy compatibility alias

        # Mount the hint input bar in the agent detail container
        detail_container = self.query_one("#agent-detail-container")  # type: ignore[attr-defined]
        if not detail_container.is_attached:
            self._cancel_agent_hint_render_tasks()
            self._hint_mode_active = False
            self._hint_mode_hints_for = None
            extra["outcome"] = "detached_container"
            return
        with tui_trace("agents.view_hint_bar_mount"):
            hint_bar = HintInputBar(mode="view", id="hint-input-bar")
            detail_container.mount(hint_bar)
        extra["outcome"] = "mounted_render_pending"

        agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]

        def spawn_render() -> None:
            self._spawn_agent_hint_render_task(
                agent_detail,
                agent,
                agent_identity,
                session,
                ready,
            )

        call_after_refresh = getattr(self, "call_after_refresh", None)
        if callable(call_after_refresh):
            call_after_refresh(spawn_render)
        else:
            # Narrow unit-test/fallback apps do not own a Textual refresh
            # scheduler, but still exercise the same pump-free task path.
            spawn_render()

    def _spawn_agent_hint_render_task(
        self,
        agent_detail: AgentDetail,
        agent: Agent,
        agent_identity: tuple[object, ...],
        session: int,
        ready: asyncio.Event,
    ) -> None:
        """Spawn one session-scoped annotated render outside Textual's pump."""
        if not self._agent_hint_render_session_is_current(session, agent_identity):
            ready.set()
            return

        task = spawn_pump_free_task(
            self,
            self._render_agent_hint_document(
                agent_detail,
                agent,
                agent_identity,
                session,
                ready,
            ),
            name="ace-agent-view-hints",
            registry_attr=_AGENT_HINT_RENDER_REGISTRY,
        )
        if task is None:
            ready.set()
            return
        self._agent_hint_render_task = task

    async def _render_agent_hint_document(
        self,
        agent_detail: AgentDetail,
        agent: Agent,
        agent_identity: tuple[object, ...],
        session: int,
        ready: asyncio.Event,
    ) -> AgentHintRender | None:
        """Render and publish hints only while their originating view is current."""
        try:
            # Keep this task observably deferred even in fallback apps where it
            # was not spawned from an after-refresh callback.
            await asyncio.sleep(0)
            if not self._agent_hint_render_session_is_current(session, agent_identity):
                return None

            hint_render = agent_detail.update_display_with_hints(agent)
            if not self._agent_hint_render_session_is_current(session, agent_identity):
                return None

            self._hint_mappings = hint_render.file_hints
            self._append_tool_run_log_hint_targets(agent)
            self._hint_tool_call_reports = hint_render.tool_call_reports
            self._hint_glossary_reports = hint_render.glossary_reports
            self._hint_memory_reports = hint_render.memory_reports
            self._hint_artifact_read_refs = hint_render.artifact_read_refs
            self._hint_commit_views = hint_render.commit_views
            if (
                not hint_render.file_hints
                and not hint_render.commit_views
                and not hint_render.header_enrichment_pending
            ):
                self.notify(  # type: ignore[attr-defined]
                    "No files or commits found in agent details",
                    severity="warning",
                )
                self._remove_hint_input_bar()  # type: ignore[attr-defined]
            return hint_render
        finally:
            if self._agent_hint_render_session == session:
                self._agent_hint_render_task = None
                ready.set()

    def _append_tool_run_jump_hint_targets(
        self, agent: Agent, rows: Any, next_number: int
    ) -> int:
        """Append one ``⚒ run <8hex>`` jump target per visible linked run.

        Covers runs linked from visible LLM Calls rows or Context
        ``Tool run`` rows (via the agent-scoped node runs) plus every
        visible Runs block. Returns the next free hint number.
        """

        try:
            from ...tool_runs.links_jumps import (
                TOOLRUN_JUMP_TARGET_PREFIX,
                run_jump_hint_label,
                tool_run_jump_target,
                visible_tool_run_jump_targets,
            )
        except Exception:
            return next_number
        try:
            mappings = self._hint_mappings
        except Exception:
            return next_number
        seen_targets = set()
        try:
            seen_targets = set(mappings.values())
        except Exception:
            pass
        candidates: list[Any] = []
        try:
            from ...tool_runs.links_context import node_runs_for_agent
            from ...tool_runs.summaries import (
                cached_node_summary_for_selector,
                selector_for_agent,
            )

            selector = selector_for_agent(agent)
            summary = (
                cached_node_summary_for_selector(selector)
                if selector is not None
                else None
            )
            for run in node_runs_for_agent(agent, summary):
                candidates.append(run)
        except Exception:
            pass
        try:
            for run in rows or ():
                candidates.append(run)
        except Exception:
            pass
        # Direct label/target helpers (genuine consumers for symvision).
        for run in candidates:
            try:
                run_id = str(getattr(run, "run_id", "") or "").strip()
                if not run_id:
                    block_id = str(getattr(run, "block_id", "") or "").strip()
                    run_id = block_id
                if not run_id:
                    continue
                _label = run_jump_hint_label(run_id)
                target = tool_run_jump_target(run_id)
                if target is None or not target.startswith(TOOLRUN_JUMP_TARGET_PREFIX):
                    continue
                if target in seen_targets:
                    continue
                mappings[next_number] = target
                seen_targets.add(target)
                next_number += 1
            except Exception:
                continue
        # Visible-block pairs (ordered, deduped) for any missed rows.
        try:
            for _label, target in visible_tool_run_jump_targets(rows):
                if target in seen_targets:
                    continue
                mappings[next_number] = target
                seen_targets.add(target)
                next_number += 1
        except Exception:
            pass
        return next_number

    def _append_tool_run_log_hint_targets(self, agent: Agent) -> None:
        """Append one ``⚒ run log`` target per visible run block.

        Numbers continue past the file and commit hints so every
        visible run block on the ``⚒ Runs`` card is addressable from
        ``v`` hint mode. Never raises; a missing summary simply adds
        no targets.
        """
        try:
            from ...tool_runs.hints import (
                hint_number_for_tool_run,
                visible_tool_run_log_targets,
            )
            from ...tool_runs.summaries import (
                cached_node_summary_for_selector,
                selector_for_agent,
            )
            from ...tool_runs.snapshot import get_snapshot
            from ...widgets.decks.tool_runs.view import tool_runs_rows_for_document
        except Exception:
            return
        try:
            selector = selector_for_agent(agent)
            if selector is None:
                return
            summary = cached_node_summary_for_selector(selector)
            if summary is None:
                return
            snapshot = get_snapshot()
            snapshot_runs = tuple(snapshot.runs or ()) if snapshot else ()
            rows, _total, _truncated = tool_runs_rows_for_document(
                summary, snapshot_runs
            )
        except Exception:
            return
        try:
            mappings = self._hint_mappings
            commit_views = getattr(self, "_hint_commit_views", {}) or {}
            try:
                next_number = max([*mappings, *commit_views]) + 1
            except (TypeError, ValueError):
                next_number = 1
            for _label, target in visible_tool_run_log_targets(rows):
                from ...tool_runs.hints import run_id_from_hint_target

                run_id = run_id_from_hint_target(target)
                if run_id is None:
                    continue
                if hint_number_for_tool_run(mappings, run_id) is not None:
                    continue
                mappings[next_number] = target
                next_number += 1
            try:
                self._append_tool_run_jump_hint_targets(agent, rows, next_number)
            except Exception:
                pass
        except Exception:
            pass

    def _agent_hint_render_session_is_current(
        self,
        session: int,
        agent_identity: tuple[object, ...],
    ) -> bool:
        """Return whether a deferred render may still publish into the UI."""
        if (
            self._agent_hint_render_session != session
            or self._agent_hint_render_identity != agent_identity
            or not self._hint_mode_active
            or self.current_tab != "agents"
        ):
            return False
        selected = self._get_selected_agent()  # type: ignore[attr-defined]
        return selected is not None and tuple(selected.identity) == agent_identity

    def _open_files_in_editor(self, result: ViewFilesResult) -> None:
        """Open files in $EDITOR (requires suspend)."""
        import subprocess

        def run_editor() -> None:
            editor = os.environ.get("EDITOR") or "nvim"
            editor_args = build_editor_args(editor, result.files)
            subprocess.run(editor_args, check=False)

        with self.suspend():  # type: ignore[attr-defined]
            run_editor()

    def _view_files_with_pager_screen(self, document: PagerDocument) -> None:
        """View *document* through `PagerScreen` inside the running ACE app.

        Dismissing the modal leaves this app's own tab and selection exactly
        as they were — a trail-exhausted `backspace` in the pager needs no
        extra handling to land back here.
        """
        try:
            handlers: dict[str, AttachedTargetHandler] = {}
            session = pager_syntax_session_from_config()
            screen = PagerScreen(
                document,
                attached_handlers=handlers,
                resolve_ref_fn=lambda ref, *, context=None: resolve_ref_from_link_index(
                    self, ref, context=context
                ),
                syntax_enabled=session.syntax_enabled,
            )
            handlers[_COMMIT_TARGET_KIND] = lambda target, action: (
                _handle_commit_attached_target(screen, target, action)
            )
            self.push_screen(screen)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - keep pager failures inside ACE
            self.notify(f"Could not open pager: {exc}", severity="error")  # type: ignore[attr-defined]

    def _view_files_with_artifact_file_viewer(
        self, files: Sequence[tuple[str, str]]
    ) -> None:
        """View ``(path, view mode)`` pairs through the terminal artifact viewer.

        Used when the selection contains at least one supported image, video, or
        PDF so media binaries render through the artifact viewer instead of being
        piped through ``bat``/``cat``. The mode travels along because the viewer
        follows symlinks, and an attachment's target has no extension to go by.
        Requires suspend, matching the pager flow.
        """
        from ...graphics import ArtifactFileViewSpec, view_artifact_files

        specs = [
            ArtifactFileViewSpec(path, kind="file" if mode == "text" else mode)
            for path, mode in files
        ]
        with self.suspend():  # type: ignore[attr-defined]
            result = view_artifact_files(specs)
        if result.warning is not None:
            self.notify(result.warning, severity="warning")  # type: ignore[attr-defined]

    def _copy_files_to_clipboard(self, files: list[str]) -> None:
        """Copy file paths to system clipboard."""
        home = str(Path.home())
        shortened_files = [
            f.replace(home, "~", 1) if f.startswith(home) else f for f in files
        ]
        content = " ".join(shortened_files)
        schedule_copy_delivery(
            self,
            content,
            copied_label=f"{len(files)} path(s)",
            task_name="sase-copy-hinted-file-paths",
        )
