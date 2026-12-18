"""Option-list reconciliation and summary rendering for the plans pane."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.text import Text
from textual.widgets import Static

from sase.ace.query.limit_token import apply_limit
from sase.ace.tui.keymaps import KeymapRegistry, key_display_name
from sase.ace.tui.util.debounce import DetailPanelDebouncer
from sase.plan_search.filter_query import PlanFilterQueryError, PlanFilterValues
from sase.plan_search.filter_query import to_query_string
from sase.core.query_profile_corpus_facade import ArtifactQueryIndex

from ....link_reveal import active_pane_link_reveal, pane_canonical_query
from ..._artifact_tab_model import PaneGroupingModeDecl
from ...models.artifact_groups import (
    ArtifactGroupBuildResult,
    group_banner_option_id,
    group_banner_target,
)
from ...models.group_fold import GroupFoldRegistry
from .entry_navigation import ArtifactEntryTarget, LinkRequestState
from .plan_filter_bar import PlanFilterBar
from .plans_data import PlansSnapshot, ProjectArchive
from .plans_deep_archive import (
    DeepArchiveResult,
    deep_archive_coverage,
    merge_archive_matches,
)
from .plans_filtering import PlanFilterIndex
from .plans_list import (
    PlanRow,
    build_grouped_plan_rows,
    build_plan_options,
    plan_row_target,
    row_option_id,
)
from .plans_rendering import (
    build_empty_plan_detail,
    build_plans_hints,
    build_plans_scope,
    build_plans_status,
)
from .query_session import ArtifactQuerySession
from .shell import build_reveal_chip, build_reveal_chip_label
from .types import ARTIFACTS_ACCENTS, ArtifactsPaneContract

PLANS_PANE_ID_PREFIX = "ref:"

if TYPE_CHECKING:
    from textual.containers import Vertical as _MixinBase

    from .plans_navigation import PlansOptionList
else:
    _MixinBase = object


class PlansOptionsMixin(_MixinBase):
    """Own list rebuilding, match counts, and pane summary text."""

    contract: ArtifactsPaneContract | None
    project_scope: str | None
    provider_label: str
    provider_item_noun: str
    filters: PlanFilterValues
    _project_display_name: str | None
    _registry: KeymapRegistry
    _snapshot: PlansSnapshot | None
    _filter_session_open: bool
    _filter_query_error: PlanFilterQueryError | None
    _live_filter_values: PlanFilterValues | None
    _loading: bool
    _load_error: str | None
    _rows: dict[str, PlanRow]
    _entry_jump_hints: dict[ArtifactEntryTarget, str]
    _entry_marks: set[ArtifactEntryTarget]
    _pending_entry_target: ArtifactEntryTarget | None
    _detail_debouncer: DetailPanelDebouncer | None
    _syncing_options: bool
    _display_matched_counts: dict[str, int] | None
    _display_archive_total: int | None
    _display_archive_coverage_label: str | None
    _query_index: ArtifactQueryIndex | None
    _query_session: ArtifactQuerySession

    if TYPE_CHECKING:

        def _deep_archive_result_for(
            self,
            values: PlanFilterValues,
        ) -> DeepArchiveResult | None: ...

        def _display_filter_values(self) -> PlanFilterValues: ...

        def _ensure_filter_index(
            self,
            *,
            needed: bool,
        ) -> PlanFilterIndex | None: ...

        def _filter_coverage(
            self,
            values: PlanFilterValues,
        ) -> tuple[bool, str | None]: ...

        def _invalidate_deep_archive_request(self) -> None: ...

        def _deep_archive_scan_outstanding(self) -> bool: ...

        def _close_filter_session(self) -> None: ...

        def _sync_artifacts_footer(self) -> None: ...

        def _first_selectable_index(self) -> int | None: ...

        def _option_index(self, option_id: str | None) -> int | None: ...

        def _complete_entry_request(
            self, state: LinkRequestState
        ) -> LinkRequestState: ...

        def _option_list(self) -> PlansOptionList | None: ...

        def _selected_option_id(self) -> str | None: ...

        def _update_detail(self) -> None: ...

        def _active_grouping_mode(self) -> PaneGroupingModeDecl | None: ...

        def _group_fold_registry(self) -> GroupFoldRegistry: ...

    def _init_plans_options(self) -> None:
        self._display_matched_counts = None
        self._display_archive_total = None
        self._display_archive_coverage_label = None

    def _group_pane_id(self) -> str:
        snapshot = self._snapshot
        if snapshot is not None:
            return f"{PLANS_PANE_ID_PREFIX}{snapshot.provider_kind}"
        contract = self.contract
        return contract.id if contract is not None else "ref:plan"

    def _group_build_result(
        self,
        *,
        fold_registry: GroupFoldRegistry,
    ) -> ArtifactGroupBuildResult[PlanRow]:
        mode = self._active_grouping_mode()
        snapshot = self._snapshot
        if mode is None or snapshot is None:
            return ArtifactGroupBuildResult(rows=(), known_group_keys=())
        # `self._rows` already holds exactly the currently-visible, filtered
        # rows in section order from the last refresh — reuse it instead of
        # re-deriving the filter/deep-archive merge logic here.
        return build_grouped_plan_rows(
            list(self._rows.values()),
            mode=mode,
            snapshot=snapshot,
            fold_registry=fold_registry,
        )

    def _group_refresh(self, preferred_target: ArtifactEntryTarget | None) -> None:
        preferred_id: str | None = None
        if preferred_target is not None:
            from ...models.artifact_groups import (
                group_banner_option_id,
                is_group_banner_target,
            )

            if is_group_banner_target(preferred_target):
                mode = self._active_grouping_mode()
                if mode is not None:
                    preferred_id = group_banner_option_id(
                        mode.id, tuple(preferred_target.parts[2:])
                    )
            else:
                preferred_id = next(
                    (
                        row_id
                        for row_id, row in self._rows.items()
                        if plan_row_target(row) == preferred_target
                    ),
                    None,
                )
        self._refresh_options(preferred_id=preferred_id)

    def _refresh_options(
        self,
        *,
        preferred_id: str | None = None,
        update_detail: bool = True,
    ) -> None:
        option_list = self._option_list()
        if option_list is None:
            return
        if preferred_id is None:
            preferred_id = self._selected_option_id()
        values = self._display_filter_values()
        matched_option_ids: frozenset[str] | None = None
        archive_entries: tuple[ProjectArchive, ...] | None = None
        self._display_matched_counts = None
        self._display_archive_total = None
        self._display_archive_coverage_label = None
        match_count: int | None = None
        matched_ids: frozenset[str] = frozenset()
        pending_query = False
        limit_truncated = False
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
                matched_ids = frozenset(result.matched_row_ids)
                matching_records = tuple(
                    record for record in filter_index if record.option_id in matched_ids
                )
                matching_records, limit_truncated = apply_limit(
                    matching_records, values.limit
                )
                matched_ids = frozenset(record.option_id for record in matching_records)
                match_count = len(matching_records)
            elif values.is_empty:
                matching_records = tuple(filter_index)
                matching_records, limit_truncated = apply_limit(
                    matching_records, values.limit
                )
                matched_ids = frozenset(record.option_id for record in matching_records)
                match_count = len(matching_records)
            else:
                matching_records = ()
                match_count = None
                pending_query = True
            deep_result = self._deep_archive_result_for(values)
            if deep_result is not None and self._snapshot is not None:
                non_archive_records = tuple(
                    record for record in matching_records if record.kind != "archive"
                )
                preview_archive_ids = frozenset(
                    record.option_id
                    for record in matching_records
                    if record.kind == "archive"
                )
                preview_archive = tuple(
                    item
                    for item in self._snapshot.archive
                    if row_option_id(
                        self._snapshot,
                        "archive",
                        item.project,
                        item.match.plan.path,
                    )
                    in preview_archive_ids
                )
                deep_archive = tuple(
                    item
                    for item in deep_result.archive
                    if row_option_id(
                        self._snapshot,
                        "archive",
                        item.project,
                        item.match.plan.path,
                    )
                    in matched_ids
                )
                archive_entries = merge_archive_matches(
                    preview_archive,
                    deep_archive,
                )
                if values.limit is not None:
                    remaining = max(0, values.limit - len(non_archive_records))
                    if len(archive_entries) > remaining:
                        archive_entries = archive_entries[:remaining]
                        limit_truncated = True
                match_count = len(non_archive_records) + len(archive_entries)
                self._display_archive_total = max(
                    deep_result.scanned_count,
                    len(archive_entries),
                )
                _, coverage_label = deep_archive_coverage(
                    self._snapshot,
                    values,
                    deep_result,
                )
                self._display_archive_coverage_label = (
                    "" if deep_result.exact else coverage_label or "preview"
                )
                if not values.is_empty:
                    matched_option_ids = frozenset(
                        record.option_id for record in non_archive_records
                    ).union(
                        row_option_id(
                            self._snapshot,
                            "archive",
                            item.project,
                            item.match.plan.path,
                        )
                        for item in archive_entries
                    )
                    matched_counts = dict.fromkeys(("proposal", "active", "archive"), 0)
                    for record in non_archive_records:
                        matched_counts[record.kind] += 1
                    matched_counts["archive"] = len(archive_entries)
                    self._display_matched_counts = matched_counts
            if (
                not values.is_empty
                and matched_option_ids is None
                and match_count is not None
            ):
                matched_option_ids = frozenset(
                    record.option_id for record in matching_records
                )
                matched_counts = dict.fromkeys(("proposal", "active", "archive"), 0)
                for record in matching_records:
                    matched_counts[record.kind] += 1
                self._display_matched_counts = matched_counts
        if pending_query:
            exact, coverage_label = self._filter_coverage(values)
            self._sync_query_bar(
                None,
                exact=False,
                coverage_label=coverage_label if not exact else None,
            )
            self._complete_pending_inventory_miss()
            return
        mode = self._active_grouping_mode()
        registry = self._group_fold_registry() if mode is not None else None
        size_option_list = self._option_list()
        list_width = (
            size_option_list.size.width
            if size_option_list is not None and size_option_list.size.width > 0
            else None
        )
        options, rows, known_group_keys = build_plan_options(
            self._snapshot,
            project_scope=self.project_scope,
            loading=self._loading,
            mode=mode,
            fold_registry=registry,
            jump_hints=self._entry_jump_hints,
            marks=self._entry_marks,
            matched_option_ids=matched_option_ids,
            archive_entries=archive_entries,
            accent=self._accent(),
            max_width=list_width,
        )
        if registry is not None:
            registry.clear_unknown(known_group_keys)
        self._rows = rows
        self._banner_target_by_option_id = (
            {}
            if mode is None
            else {
                group_banner_option_id(mode.id, key): group_banner_target(
                    self._group_pane_id(), mode.id, key
                )
                for key in known_group_keys
            }
        )
        # Resolve the pending target against the freshly built ``options``
        # list -- not ``self._rows``, which also holds rows hidden under
        # collapsed banners -- so a fold-hidden target expands its banner
        # instead of reporting a false SELECTED.
        rendered_ids = frozenset(
            option.id
            for option in options
            if option.id is not None and not option.disabled
        )
        pending_target = self._pending_entry_target
        pending_id = self._pending_option_id(rendered_ids)
        if (
            pending_id is None
            and pending_target is not None
            and registry is not None
            and self._expand_group_for_pending_target(pending_target, registry)
        ):
            self._refresh_options(update_detail=update_detail)
            return
        if pending_id is None and pending_target is not None:
            if self._deep_archive_scan_outstanding():
                # A scan for the live values has not resolved yet: keep the
                # pending target so the link-follow transaction waits, and
                # report when the scan's refresh re-renders.
                return
            if self._loaded_current_snapshot():
                # Query and archive coverage are settled. Let the host
                # planner re-resolve a stale provider kind before reporting
                # this remaining miss.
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
        self._update_status()
        self._update_static("#plans-info", self._scope_text())
        exact, coverage_label = self._filter_coverage(values)
        if limit_truncated:
            exact = False
            coverage_label = "capped"
        self._sync_query_bar(
            match_count,
            exact=exact and match_count is not None,
            coverage_label=coverage_label,
            blank=(
                not self._filter_session_open
                and values.is_empty
                and values.limit is None
            ),
            lower_bound=limit_truncated,
        )
        if update_detail:
            if self._detail_debouncer is None or (
                not self._filter_session_open and values.is_empty
            ):
                self._update_detail()
            else:
                self._detail_debouncer.schedule(self._update_detail)
        self._sync_artifacts_footer()

    def _sync_query_bar(
        self,
        match_count: int | None,
        *,
        exact: bool,
        coverage_label: str | None = None,
        blank: bool = False,
        lower_bound: bool = False,
    ) -> None:
        """Keep the persistent Plans bar's text and status lane truthful.

        Called from every ``_refresh_options()`` exit path, including the
        pending-query early return, since a permanent bar must stay correct
        even while the user is not editing it. *coverage_label* carries the
        deep-archive coverage state so it stays visible whether or not a
        session is open. *blank* clears the status lane for an idle, empty
        query, where the placeholder already says there is no filter.
        """
        bar = self.query_one(PlanFilterBar)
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

    def _accent(self) -> str:
        contract = self.contract
        return ARTIFACTS_ACCENTS["plans"] if contract is None else contract.accent

    def _scope_text(self) -> Text:
        text = build_plans_scope(
            self._registry,
            project_scope=self.project_scope,
            project_display_name=self._project_display_name,
            provider_label=self.provider_label,
            accent=self._accent(),
        )
        pane_id = getattr(self, "pane_key", None) or "ref:plan"
        reveal = active_pane_link_reveal(
            self.app,
            pane_id,
            current_canonical=pane_canonical_query(self),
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

    def _status_text(self) -> Text:
        return build_plans_status(
            self._snapshot,
            loading=self._loading,
            load_error=self._load_error,
            matched_counts=self._display_matched_counts,
            archive_total=self._display_archive_total,
            archive_coverage_label=self._display_archive_coverage_label,
            accent=self._accent(),
        )

    def _hints_text(self) -> Text:
        return build_plans_hints(self._registry, accent=self._accent())

    def _empty_detail(self) -> str:
        matched_total = (
            None
            if self._display_matched_counts is None
            else sum(self._display_matched_counts.values())
        )
        return build_empty_plan_detail(
            self._snapshot,
            project_scope=self.project_scope,
            loading=self._loading,
            load_error=self._load_error,
            has_active_filter=not self.filters.is_empty,
            matched_total=matched_total,
            empty_state=(
                self.contract.empty_state
                if self.contract is not None and not self.contract.is_plan_adapter()
                else None
            ),
            provider_label=self.provider_label,
            provider_item_noun=self.provider_item_noun,
        )

    def _update_status(self) -> None:
        self._update_static("#plans-status", self._status_text())

    def _update_static(self, selector: str, content: Any) -> None:
        if not self.is_mounted:
            return
        try:
            self.query_one(selector, Static).update(content)
        except Exception:
            pass

    def _expand_group_for_pending_target(
        self,
        target: ArtifactEntryTarget,
        registry: GroupFoldRegistry,
    ) -> bool:
        result = self._group_build_result(fold_registry=registry)
        changed = False
        for row in result.rows:
            if (
                row.kind == "banner"
                and row.banner is not None
                and row.banner.collapsed
                and target in row.banner.member_targets
            ):
                if registry.expand(row.banner.group_key):
                    changed = True
        return changed

    def _pending_option_id(
        self, rendered_ids: frozenset[str] | None = None
    ) -> str | None:
        target = self._pending_entry_target
        if target is None:
            return None
        return next(
            (
                option_id
                for option_id, row in self._rows.items()
                if (rendered_ids is None or option_id in rendered_ids)
                and plan_row_target(row) == target
            ),
            None,
        )

    def _loaded_current_snapshot(self) -> bool:
        """Return whether the current-scope inventory is already on the pane.

        A background refresh (``_loading``) must not turn an inventory miss
        into ``PENDING``: the loaded snapshot is already authoritative.
        Truncated archive coverage is handled separately by
        :meth:`_deep_archive_scan_outstanding`.
        """
        return (
            self._snapshot is not None and self._snapshot.project == self.project_scope
        )

    def _unfiltered_snapshot_has_target(self, target: ArtifactEntryTarget) -> bool:
        """Return whether the target identity exists under a resolvable kind.

        A plan document's active/archive classification can change between
        chip creation and follow resolution. Its project and path remain the
        stable identity while the follow planner corrects that classification.
        Proposal targets use their bead ID and only resolve as proposals.
        """
        snapshot = self._snapshot
        pane_id = getattr(self, "pane_key", None)
        if pane_id is None:
            contract = self.contract
            pane_id = contract.id if contract is not None else "ref:plan"
        if snapshot is None or target.pane_id != pane_id or len(target.parts) < 3:
            return False
        project, kind, identity = target.parts[0], target.parts[1], target.parts[2]
        if kind == "proposal":
            return any(
                item.project == project and item.notification.id == identity
                for item in snapshot.proposals
            )
        if kind in {"active", "archive"}:
            return any(
                item.project == project and item.document.path == identity
                for item in snapshot.active
            ) or any(
                item.project == project and item.match.plan.path == identity
                for item in snapshot.archive
            )
        return False

    def _complete_pending_inventory_miss(self) -> None:
        """Report ``MISSING`` when a pending target cannot appear later.

        Query evaluation can only hide rows that already exist. A deep
        archive scan can still surface a truncated archive row, so an
        outstanding scan keeps the request pending.
        """
        target = self._pending_entry_target
        if target is None or not self._loaded_current_snapshot():
            return
        if self._deep_archive_scan_outstanding():
            return
        if self._unfiltered_snapshot_has_target(target):
            return
        state = (
            LinkRequestState.FAILED
            if self._load_error is not None
            else LinkRequestState.MISSING
        )
        self._complete_entry_request(state)


__all__ = ["PlansOptionsMixin"]
