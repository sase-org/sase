"""Option reconciliation and summary rendering for the Beads pane."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from textual.widgets import Static

from sase.ace.query.limit_token import apply_limit
from sase.ace.tui.keymaps import KeymapRegistry, key_display_name
from sase.ace.tui.util.debounce import DetailPanelDebouncer
from sase.bead.filter_query import BeadFilterQueryError, BeadFilterValues
from sase.bead.filter_query import to_query_string
from sase.core.query_profile_corpus_facade import ArtifactQueryIndex

from ....link_reveal import active_pane_link_reveal, pane_canonical_query
from ...models.group_fold import GroupFoldRegistry
from .bead_filter_bar import BeadFilterBar
from .beads_data import BeadsSnapshot
from .beads_filtering import BeadFilterIndex, without_implied_agents
from .beads_list import BeadRow, bead_row_target, build_bead_options
from .beads_rendering import (
    build_beads_hints,
    build_beads_scope,
    build_beads_status,
    build_empty_bead_detail,
)
from .beads_standing import shown_runs
from .entry_navigation import ArtifactEntryTarget, LinkRequestState
from .query_session import ArtifactQuerySession
from .shell import (
    ArtifactsPaneState,
    build_reveal_chip,
    build_reveal_chip_label,
)
from .types import ARTIFACTS_ACCENTS, ArtifactsPaneContract

if TYPE_CHECKING:
    from textual.containers import Vertical as _MixinBase
    from .beads_navigation import BeadsOptionList
else:
    _MixinBase = object


class BeadsOptionsMixin(_MixinBase):
    contract: ArtifactsPaneContract | None
    project_scope: str | None
    _project_display_name: str | None
    _registry: KeymapRegistry
    _snapshot: BeadsSnapshot | None
    _epic_fold_registry: GroupFoldRegistry
    _loading: bool
    _load_error: str | None
    _rows: dict[str, BeadRow]
    filters: BeadFilterValues
    _filter_session_open: bool
    _filter_query_error: BeadFilterQueryError | None
    _entry_jump_hints: dict[ArtifactEntryTarget, str]
    _entry_marks: set[ArtifactEntryTarget]
    _pending_entry_target: ArtifactEntryTarget | None
    _detail_debouncer: DetailPanelDebouncer | None
    _syncing_options: bool
    _live_filter_values: BeadFilterValues | None
    _display_matched_counts: dict[str, int] | None
    _display_matched_triage_count: int | None
    _query_index: ArtifactQueryIndex | None
    _query_session: ArtifactQuerySession

    if TYPE_CHECKING:

        def _display_filter_values(self) -> BeadFilterValues: ...

        def _ensure_filter_index(
            self,
            *,
            needed: bool,
        ) -> BeadFilterIndex | None: ...

        def _option_list(self) -> BeadsOptionList | None: ...

        def _complete_entry_request(
            self, state: LinkRequestState
        ) -> LinkRequestState: ...

        def _set_bead_rows(
            self,
            rows: dict[str, BeadRow],
            options: list[Any],
        ) -> None: ...

        def _selected_option_id(self) -> str | None: ...

        def _update_detail(self) -> None: ...

        def _close_filter_session(self) -> None: ...

        def _sync_artifacts_footer(self) -> None: ...

        def pane_state(
            self,
            *,
            has_active_filter: bool = ...,
        ) -> ArtifactsPaneState: ...

        def _seed_new_epic_keys(self) -> None: ...

        def _expanded_epic_keys(self) -> set[tuple[str, str]]: ...

    def _init_beads_options(self) -> None:
        self._display_matched_counts = None
        self._display_matched_triage_count = None

    def _refresh_options(
        self,
        *,
        preferred_id: str | None = None,
        update_detail: bool = True,
    ) -> None:
        option_list = self._option_list()
        if option_list is None:
            return
        self._seed_new_epic_keys()
        if preferred_id is None:
            preferred_id = self._selected_option_id()
        values = self._display_filter_values()
        matched_option_ids: frozenset[str] | None = None
        match_count: int | None = None
        limit_truncated = False
        self._display_matched_counts = None
        self._display_matched_triage_count = None
        self._expand_parent_for_pending_target()
        pending_query = False
        filter_index = self._ensure_filter_index(
            needed=(
                self._filter_session_open
                or not values.is_empty
                or values.limit is not None
            )
        )
        if filter_index is not None:
            query_index = self._query_index
            query = to_query_string(values)
            result = (
                None
                if query_index is None or not query
                else self._query_session.result(query, query_index)
            )
            if result is not None:
                matched_option_ids = frozenset(result.matched_row_ids)
                matching_records = without_implied_agents(
                    tuple(
                        record
                        for record in filter_index
                        if record.option_id in matched_option_ids
                    )
                )
                matching_records, limit_truncated = apply_limit(
                    matching_records, values.limit
                )
                matched_option_ids = frozenset(
                    record.option_id for record in matching_records
                )
                match_count = len(matching_records)
            elif values.is_empty:
                matching_records = without_implied_agents(tuple(filter_index))
                matching_records, limit_truncated = apply_limit(
                    matching_records, values.limit
                )
                if values.limit is not None:
                    matched_option_ids = frozenset(
                        record.option_id for record in matching_records
                    )
                match_count = len(matching_records)
            else:
                matching_records = ()
                match_count = None
                pending_query = True
            if not values.is_empty and match_count is not None:
                matched_counts = dict.fromkeys(("task", "flag", "epic", "phase"), 0)
                triage_count = 0
                standing = set()
                for record in matching_records:
                    if record.standing is not None:
                        # Its runs and agents count as part of a standing task.
                        standing.add(record.standing)
                    else:
                        matched_counts[record.row_kind] += 1
                    if record.row_kind == "task" and "triage" in record.has_labels:
                        triage_count += 1
                matched_counts["standing"] = len(standing)
                self._display_matched_counts = matched_counts
                self._display_matched_triage_count = triage_count
        if pending_query:
            self._sync_query_bar(None, exact=False)
            self._complete_pending_inventory_miss()
            return
        options, rows = build_bead_options(
            self._snapshot,
            project_scope=self.project_scope,
            loading=self._loading,
            expanded_epics=self._expanded_epic_keys(),
            jump_hints=self._entry_jump_hints,
            marks=self._entry_marks,
            matched_option_ids=matched_option_ids,
        )
        self._set_bead_rows(rows, options)
        pending_id = self._pending_option_id()
        if pending_id is None and self._pending_entry_target is not None:
            if self._loaded_current_snapshot():
                # This query has settled. Hand a remaining miss to the host
                # planner, which can re-resolve a stale chip kind and retry.
                state = (
                    LinkRequestState.FAILED
                    if self._load_error is not None
                    else LinkRequestState.MISSING
                )
                self._complete_entry_request(state)
        if pending_id is not None:
            preferred_id = pending_id
        target_index = next(
            (
                index
                for index, option in enumerate(options)
                if option.id == preferred_id
            ),
            None,
        )
        if target_index is None:
            target_index = next(
                (index for index, option in enumerate(options) if not option.disabled),
                None,
            )
        self._syncing_options = True
        try:
            option_list.replace_options(options, highlighted=target_index)
        finally:
            self._syncing_options = False
        if pending_id is not None:
            self._complete_entry_request(LinkRequestState.SELECTED)
        self._update_static("#beads-status", self._status_text())
        self._update_static("#beads-info", self._scope_text())
        self._sync_query_bar(
            match_count,
            exact=match_count is not None and not limit_truncated,
            blank=(
                not self._filter_session_open
                and values.is_empty
                and values.limit is None
            ),
            coverage_label="capped" if limit_truncated else None,
            lower_bound=limit_truncated,
        )
        if update_detail:
            if self._detail_debouncer is None:
                self._update_detail()
            else:
                self._detail_debouncer.schedule(self._update_detail)
        self._sync_artifacts_footer()

    def _sync_query_bar(
        self,
        match_count: int | None,
        *,
        exact: bool,
        blank: bool = False,
        coverage_label: str | None = None,
        lower_bound: bool = False,
    ) -> None:
        """Keep the persistent Beads bar's text and status lane truthful.

        Called from every ``_refresh_options()`` exit path, including the
        pending-query early return, since a permanent bar must stay correct
        even while the user is not editing it. *blank* clears the status
        lane for an idle, empty query, where the placeholder already says
        there is no filter.
        """
        bar = self.query_one(BeadFilterBar)
        if not self._filter_session_open:
            bar.set_query(to_query_string(self.filters))
        if self._filter_query_error is not None:
            return
        if blank:
            bar.clear_status()
        else:
            bar.set_status(
                match_count,
                exact=exact,
                error=None,
                coverage_label=coverage_label,
                lower_bound=lower_bound,
            )

    def _scope_text(self) -> Any:
        text = build_beads_scope(
            self._registry,
            project_scope=self.project_scope,
            project_display_name=self._project_display_name,
            accent=self._accent(),
        )
        reveal = active_pane_link_reveal(
            self.app, "beads", current_canonical=pane_canonical_query(self)
        )
        if reveal is not None:
            text.append("\n")
            text.append_text(
                build_reveal_chip(
                    label=build_reveal_chip_label(reveal.ref, reveal.label),
                    accent=self._accent(),
                    return_hint=key_display_name(self._registry.app.prev_query),
                )
            )
        return text

    def _status_text(self) -> Any:
        return build_beads_status(
            self._snapshot,
            loading=self._loading,
            load_error=self._load_error,
            matched_counts=self._display_matched_counts,
            matched_triage_count=self._display_matched_triage_count,
        )

    def _hints_text(self) -> Any:
        return build_beads_hints(self._registry, accent=self._accent())

    def _accent(self) -> str:
        contract = self.contract
        return ARTIFACTS_ACCENTS["beads"] if contract is None else contract.accent

    def _empty_detail(self) -> str:
        matched_total = (
            None
            if self._display_matched_counts is None
            else sum(self._display_matched_counts.values())
        )
        return build_empty_bead_detail(
            self._snapshot,
            project_scope=self.project_scope,
            loading=self._loading,
            load_error=self._load_error,
            has_active_filter=not self.filters.is_empty,
            matched_total=matched_total,
        )

    def _update_static(self, selector: str, content: Any) -> None:
        if not self.is_mounted:
            return
        try:
            self.query_one(selector, Static).update(content)
        except Exception:
            pass

    def _expand_parent_for_pending_target(self) -> None:
        target = self._pending_entry_target
        if target is not None:
            self._expand_parent_for_target(target)

    def _expand_parent_for_target(self, target: ArtifactEntryTarget) -> bool:
        snapshot = self._snapshot
        if (
            len(target.parts) < 3
            or target.pane_id != "beads"
            or target.parts[1] not in {"phase", "task", "agent"}
            or snapshot is None
        ):
            return False
        project, bead_id = target.parts[0], target.parts[2]
        if target.parts[1] != "phase":
            parent = next(
                (
                    key
                    for key, group in snapshot.standing.items()
                    if key[0] == project
                    and any(run.id == bead_id for run in shown_runs(group.runs))
                ),
                None,
            )
            if parent is None:
                return False
            expanded = self._epic_fold_registry.expand(parent)
            if target.parts[1] == "agent":
                expanded |= self._epic_fold_registry.expand((project, bead_id))
            return expanded
        for (phase_project, epic_id), phases in snapshot.phases_by_epic.items():
            if phase_project != project:
                continue
            if any(phase.issue.id == bead_id for phase in phases):
                return self._epic_fold_registry.expand((project, epic_id))
        return False

    def _pending_option_id(self) -> str | None:
        target = self._pending_entry_target
        if target is None:
            return None
        return next(
            (
                option_id
                for option_id, row in self._rows.items()
                if bead_row_target(row) == target
            ),
            None,
        )

    def _loaded_current_snapshot(self) -> bool:
        """Return whether the current-scope inventory is already on the pane.

        A background refresh (``_loading``) must not turn an inventory miss
        into ``PENDING``: the loaded snapshot is already authoritative, and
        enrichment reloads do not add or remove bead identities.
        """
        return (
            self._snapshot is not None and self._snapshot.project == self.project_scope
        )

    def _unfiltered_snapshot_has_target(self, target: ArtifactEntryTarget) -> bool:
        """Return whether the target identity exists under any resolvable kind.

        Link chips can carry a stale Beads kind. The project and bead ID are
        authoritative; the follow planner corrects task/epic/phase/flag kind
        after it has the loaded row model.
        """
        snapshot = self._snapshot
        if snapshot is None or target.pane_id != "beads" or len(target.parts) < 3:
            return False
        project, kind, bead_id = target.parts[0], target.parts[1], target.parts[2]
        if kind == "agent":
            return any(
                agent.name == target.parts[-1]
                for key, group in snapshot.standing.items()
                if key[0] == project
                for agent in group.facts.agents.get(bead_id, ())
            )
        if kind not in {"epic", "flag", "task", "phase"}:
            return False
        if any(
            bead.project == project and bead.issue.id == bead_id
            for beads in (snapshot.epics, snapshot.flags, snapshot.tasks)
            for bead in beads
        ):
            return True
        return any(
            phase.project == project and phase.issue.id == bead_id
            for phases in snapshot.phases_by_epic.values()
            for phase in phases
        )

    def _complete_pending_inventory_miss(self) -> None:
        """Report ``MISSING`` when a pending target is absent from inventory.

        Query evaluation and background refreshes can only hide or restyle
        rows that already exist. A bead the current snapshot does not
        contain cannot appear later from either, so waiting on them would
        conflate loading with absence.
        """
        target = self._pending_entry_target
        if target is None or not self._loaded_current_snapshot():
            return
        if self._unfiltered_snapshot_has_target(target):
            return
        state = (
            LinkRequestState.FAILED
            if self._load_error is not None
            else LinkRequestState.MISSING
        )
        self._complete_entry_request(state)


__all__ = ["BeadsOptionsMixin"]
