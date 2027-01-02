"""Model, workspace, and runner-queue fields for the Agents tab model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

from .agent_types import LinkedRepoMetadata

if TYPE_CHECKING:
    from sase.core.agent_scan_wire_markers_wait_identity import (
        BareWaitWire,
        WaitIdentityTargetWire,
    )
    from sase.core.agent_scan_wire_markers_wait_turn import WaitTurnBindingWire
    from sase.core.wait_epic_follow_view import EpicFollowView

    from ._row_urgency import RowUrgency


@dataclass
class AgentStateQueueFields:
    """Provider, workspace, wait-directive, and runner-slot state for one row."""

    # Model name from %model directive (only when explicitly set)
    model: str | None = None

    # LLM provider name (e.g., "claude", "agy")
    llm_provider: str | None = None

    # Effective reasoning-effort level (e.g. "xhigh"), resolved from the
    # %effort/@effort directive or llm_provider.default_effort. Rendered as a
    # uniform suffix on the Model field across every provider.
    reasoning_effort: str | None = None

    # Bare launch-time alias recorded when %model:@<alias> was used. Rendered
    # as a provenance chip and never re-resolved at display time.
    model_alias: str | None = None

    # The runner's final decision, independent of current provider readings.
    model_pacing: dict[str, Any] | None = None

    # VCS provider display name (e.g., "GitHub", "Mercurial")
    vcs_provider: str | None = None

    # Resolved directory the agent ran in. This matters for directory-mode
    # agents where workspace_num is 0 and no RUNNING-field claim exists.
    workspace_dir: str | None = None

    # Linked repositories resolved at agent launch. Populated from
    # ``agent_meta.json["linked_repos"]`` during existing metadata enrichment.
    linked_repos: tuple[LinkedRepoMetadata, ...] = field(
        default_factory=tuple,
        compare=False,
    )

    # Agent name assigned via %id directive or manual TUI naming
    agent_name: str | None = None

    # Precomputed name used by the Agents-tab row annotation and detail header.
    # Session root rows present the bare container name while retaining their
    # concrete persisted member name in ``agent_name``.
    presented_agent_name: str | None = field(
        default=None,
        init=False,
        compare=False,
    )

    # Precomputed identity used for hood/neighbor relationships. Unlike
    # ``presented_agent_name``, this retains a concrete agent session member suffix;
    # only explicit prefixes belonging to the selected current owner are
    # removed during snapshot normalization.
    presented_identity_name: str | None = field(
        default=None,
        init=False,
        compare=False,
    )

    # Names this agent is waiting for (from %wait directives)
    waiting_for: list[str] = field(default_factory=list)

    # Bead IDs this agent is waiting to reach closed status.
    waiting_for_beads: list[str] = field(default_factory=list)

    # Hood names whose current members this agent is waiting for.
    waiting_for_hoods: list[str] = field(default_factory=list)

    # Effective positive `%wait(for_epic=)` armed targets: the ordered
    # intersection of `wait_for_epics_of` and `waiting_for`. Absent means
    # this waiter never follows an epic.
    wait_for_epics_of: list[str] = field(default_factory=list)

    # Persisted per-target epic-follow stages (`launching` / `following` /
    # `blocked`), with `waiting.json` overriding `agent_meta.json` at load.
    wait_epic_follows: list[EpicFollowView] = field(default_factory=list)

    # Compact bound-turn projection (`name` → pinned `turn_name`), with
    # `waiting.json` overriding `agent_meta.json` at load.
    wait_turn_bindings: list[WaitTurnBindingWire] = field(default_factory=list)

    # Identity-only wait targets (name-less `wait_for_artifacts` records),
    # with `waiting.json` overriding `agent_meta.json` at load.
    wait_identity_targets: list[WaitIdentityTargetWire] = field(default_factory=list)

    # Immutable provenance for a bare `%wait`. Meta-only; never taken
    # from `waiting.json`.
    bare_wait: BareWaitWire | None = None

    # Duration wait in seconds (from %wait(time=5m) directive)
    wait_duration: float | None = None

    # Absolute time wait target as ISO 8601 string (from %wait(time=1430) directive)
    wait_until: str | None = None

    # Runner-slot wait metadata projected from waiting.json / agent_meta.json.
    # ``queue_capacity`` is the canonical authored budget; ``wait_runners`` is
    # the display alias kept in sync by :meth:`set_queue_capacity`. Occupied
    # capacity units and per-waiter admission limits are projected separately
    # from the snapshot below. ``queue_capacity_multiplier`` is the mutually
    # exclusive multiplier or fraction form. Its presence means explicit.
    queue_capacity: int | None = None
    queue_capacity_multiplier: float | None = None
    queue_capacity_explicit: bool = False
    # The role that supplied the limit above, or ``None`` when someone typed it.
    queue_capacity_role: str | None = None
    # The urgency level that supplied the limit above, or ``None``. Each capacity
    # snapshot replaces the limit with what the level gives now.
    queue_capacity_urgency: int | None = None
    # Whether that level's limit stays within the machine's, unlike a typed one.
    queue_capacity_urgency_bounded: bool = False
    wait_runners: int | None = None
    wait_runners_explicit: bool = False
    wait_priority: int | None = None
    wait_priority_explicit: bool = False
    # The same for the priority.
    wait_priority_urgency: int | None = None
    queue_weight: float | None = None
    queue_weight_explicit: bool = False
    queue_weight_invalid: bool = False
    queue_weight_error: str | None = None
    # ``agent_meta.json::agent_role``: role this turn runs under.
    agent_role: str | None = None
    # ``agent_meta.json::role_grant``: the role this turn asked for while it ran.
    role_grant: dict[str, Any] | None = None
    # ``agent_meta.json::queue_roles``: queue settings that a prompt gave per role.
    queue_roles: dict[str, Any] | None = None
    # ``agent_meta.json::urgency_level`` and ``urgency_source``: the level that was
    # typed for this turn's session, or that its job gave it. Never the default.
    urgency_level: int | None = None
    urgency_source: str | None = None
    runner_claim_owner_key: str | None = None
    slot_requested_at: str | None = None
    held_by: str | None = None
    hold_expires_at: float | None = None

    # Snapshot-derived display context. These values are recomputed from the
    # already-loaded Agents refresh payload after full and artifact-delta
    # merges; rendering them never triggers another filesystem scan. Queue
    # position and size cover every live slot waiter in shared Rust display
    # order, even while the runner pool is full.
    runner_slots_in_use: int | None = None
    runner_occupied_capacity: float | None = None
    runner_effective_limit: float | None = None
    runner_admission_limit: float | None = None
    runner_slot_queue_position: int | None = None
    runner_slot_queue_size: int | None = None
    runner_capacity_blockers: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    # ``None`` for either means Rust gave no answer for this row.
    runner_capacity_shortfall: float | None = None
    runner_eligible: bool | None = None
    # What the row's urgency level means now, looked up off the UI thread.
    urgency_view: RowUrgency | None = None

    # Per-record capacity accounting projected from the authoritative machine
    # report (or the roster Rust snapshot before the first report lands).
    # Attached by artifact dir to agent rows, never workflow-step rows; clan
    # containers carry the summed aggregate of their members' distinct claims, and
    # sequential session containers carry their turns' charge.
    # ``None`` state means no report has been applied yet (no mark, no line).
    capacity_state: str | None = None
    capacity_charged: float | None = None
    capacity_weight_source: str | None = None
    capacity_reason: str | None = None
    capacity_claim_owner_key: str | None = None
    capacity_claim_holder_dir: str | None = None
    capacity_claim_holder_name: str | None = None
    capacity_accounting_available: bool | None = None

    # True while this row's own pending_question.json marker exists. Root rows
    # with this flag have yielded their runner slot; agent session status propagation
    # must not be used as a substitute because a child question remains exempt.
    runner_slot_yielded: bool = False

    # Explicit artifacts directory path (for workflow steps loaded from marker files)
    artifacts_dir: str | None = None

    # Embedded workflow name for steps within embedded workflows
    # (e.g., "git", "propose")
    embedded_workflow_name: str | None = None

    # Whether this is a pre-prompt step from an embedded workflow
    is_pre_prompt_step: bool = False

    # Whether this agent should be hidden by default (shown with '.' toggle)
    hidden: bool = False

    @property
    def queue_limit_is_typed(self) -> bool:
        """Return whether someone typed the limit, when the row has one."""
        return self.queue_capacity_role is None and self.queue_capacity_urgency is None

    @property
    def queue_capacity_bounded(self) -> bool:
        """Return whether the limit stays within the machine's, as a role's does."""
        return (
            self.queue_capacity_role is not None or self.queue_capacity_urgency_bounded
        )

    def set_queue_capacity(
        self,
        value: int | None,
        *,
        explicit: bool = False,
        multiplier: float | None = None,
        role: str | None = None,
        urgency_level: int | None = None,
        bounded: bool = False,
    ) -> None:
        """Set canonical capacity and keep the wait_runners display alias in sync.

        Integer and multiplier forms are mutually exclusive: setting one
        clears the other. When both are supplied the integer wins, matching
        persisted compatibility reads. *role* names the role that supplied the
        limit, and *urgency_level* the level that did, so leaving both out makes
        the limit a typed one. *bounded* says that a level's limit stays within
        the machine's. A role's always does.
        """
        self.queue_capacity_urgency = urgency_level
        self.queue_capacity_role = (
            None if value is None and multiplier is None else role
        )
        self.queue_capacity_urgency_bounded = bounded and urgency_level is not None
        if multiplier is not None and value is None:
            self.queue_capacity = None
            self.queue_capacity_explicit = explicit
            self.queue_capacity_multiplier = multiplier
            self.wait_runners = None
            self.wait_runners_explicit = False
            return
        self.queue_capacity = value
        self.queue_capacity_explicit = explicit
        self.queue_capacity_multiplier = None
        self.wait_runners = value
        self.wait_runners_explicit = explicit
