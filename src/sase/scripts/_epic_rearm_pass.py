"""One pass's inputs, state, and counters for the ``epic_rearm`` job."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from sase.chops.builtin import BuiltinChopRuntime
from sase.chops.sdk import SummaryValue
from sase.core.epic_rearm_facade import EpicRearmVerdict
from sase.scripts._epic_rearm_notices import RearmNoticeTarget
from sase.scripts._epic_rearm_scan import EpicGroup, WaiterScan
from sase.scripts._epic_rearm_state import (
    EpicBootKey,
    EpicRearmState,
    EpicSettlement,
    write_state,
)
from sase.scripts._epic_recovery_activation import ProjectActivation

#: Settlement reasons the job writes besides the reducer's skip reasons.
SETTLED_REARMED = "rearmed"
SETTLED_REARM_ENDED = "rearm_ended"
SETTLED_REARM_FAILED = "rearm_failed"
SETTLED_LIVE_OWNER = "live_owner"
SETTLED_CRASH_NOTICED = "crash_noticed"


@dataclass
class PassCounts:
    """Counters surfaced in every summary."""

    armed: bool = False
    projects: int = 0
    waiters: int = 0
    dead_previous_boot: int = 0
    dead_same_boot: int = 0
    epics: int = 0
    settled: int = 0
    eligible: int = 0
    submitted: int = 0
    would_submit: int = 0
    consumed: int = 0
    deferred: int = 0
    failed: int = 0
    notices: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def add_scan(self, scan: WaiterScan) -> None:
        self.projects = scan.projects
        self.waiters = scan.waiters
        self.dead_previous_boot = scan.dead_previous_boot
        self.dead_same_boot = scan.dead_same_boot
        self.epics = len(scan.groups)

    def add_reasons(self, counts: Mapping[str, int]) -> None:
        for key, value in counts.items():
            self.reasons[key] = self.reasons.get(key, 0) + value

    def fields(self, *, dry_run: bool) -> dict[str, SummaryValue]:
        fields: dict[str, SummaryValue] = {
            "armed": "true" if self.armed else "false",
            "projects": self.projects,
            "waiters": self.waiters,
            "dead_previous_boot": self.dead_previous_boot,
            "dead_same_boot": self.dead_same_boot,
            "epics": self.epics,
            "settled": self.settled,
            "eligible": self.eligible,
            "submitted": self.submitted,
        }
        if dry_run:
            fields["would_submit"] = self.would_submit
        fields.update(
            {
                "consumed": self.consumed,
                "deferred": self.deferred,
                "failed": self.failed,
                "notices": self.notices,
            }
        )
        fields.update(sorted(self.reasons.items()))
        return fields


@dataclass
class RearmPass:
    """One pass's inputs, state, and counters."""

    runtime: BuiltinChopRuntime
    dry_run: bool
    boot_id: str
    now: float
    deadline: float
    state: EpicRearmState
    state_path: Path
    counts: PassCounts
    activations: dict[str, ProjectActivation] = field(default_factory=dict)
    verdicts: dict[EpicBootKey, EpicRearmVerdict] = field(default_factory=dict)
    submissions: int = 0

    def key(self, group: EpicGroup) -> EpicBootKey:
        return (group.project, group.epic_id, self.boot_id)

    def out_of_time(self) -> bool:
        return time.monotonic() >= self.deadline

    def persist(self) -> None:
        if self.dry_run:
            return
        try:
            write_state(self.state_path, self.state)
        except Exception as exc:  # noqa: BLE001 - next pass can safely retry.
            self.counts.warnings.append(f"failed to persist re-arm state: {exc}")

    def settle(
        self,
        group: EpicGroup,
        reason: str,
        *,
        proc_id: str = "",
        keep_existing: bool = False,
    ) -> None:
        key = self.key(group)
        existing = self.state.settled.get(key)
        dirs = frozenset(group.dirs)
        if existing is not None:
            dirs |= existing.dirs
            if keep_existing:
                self.state.settled[key] = replace(existing, dirs=dirs)
                return
        self.state.settled[key] = EpicSettlement(
            reason=reason, dirs=dirs, proc_id=proc_id
        )

    def notice_target(self, group: EpicGroup) -> RearmNoticeTarget:
        verdict = self.verdicts.get(self.key(group))
        land_agent = (verdict.land_agent if verdict else None) or (
            f"{group.epic_id}.land"
        )
        return RearmNoticeTarget(
            project=group.project,
            epic_id=group.epic_id,
            boot_id=self.boot_id,
            cl_name=group.jump_cl_name,
            land_agent=land_agent,
        )

    def notify(
        self,
        dedup_key: str,
        post: Callable[..., bool],
        *args: object,
        **kwargs: object,
    ) -> bool:
        """Post one notice unless this boot already recorded *dedup_key*.

        Returns whether *dedup_key* is recorded for this boot, so a caller
        settles only after its notices are; report mode records nothing.
        """
        if self.dry_run:
            return False
        if dedup_key in self.state.notified:
            return True
        try:
            posted = post(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - retried on the next pass.
            self.counts.warnings.append(f"notice {dedup_key} failed: {exc}")
            return False
        self.state.notified[dedup_key] = self.boot_id
        if posted:
            self.counts.notices += 1
        return True
