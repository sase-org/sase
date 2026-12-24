"""Launch bundles whose units work for beads, for the bead cancel tests."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from sase.agent.direct_typed_launch import write_typed_launch_bundle
from sase.agent.launch_admission_engine import AdmissionEngine, AdmissionProgress
from sase.agent.launch_admission_store import (
    LOCK_FILENAME,
    admission_dir,
    read_journal,
    read_unit_states,
)
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    HoldFieldsWire,
    LaunchUnitWire,
    WaitTargetWire,
    agent_launch_wire_to_json_dict,
)
from tests._bead_cancel_helpers import PROJECT
from tests._launch_admission_helpers import agent_result, agent_unit, plan

BUILDER = WaitTargetWire(kind="agent", name="builder")


def bead_unit(
    logical_id: str,
    bead_id: str,
    *,
    order: int = 0,
    waits: Sequence[WaitTargetWire] = (BUILDER,),
    hold: HoldFieldsWire | None = None,
    machine: str | None = None,
) -> LaunchUnitWire:
    """Return a unit for *bead_id*, which waits for the agent ``builder``."""
    unit = agent_unit(logical_id, source_order=order, waits=list(waits), hold=hold)
    assert isinstance(unit.payload, AgentUnitWire)
    payload = replace(
        unit.payload, identity=logical_id, bead_id=bead_id, dispatch_target=machine
    )
    return replace(unit, payload=payload)


@dataclass
class QueuedLaunch:
    """One launch bundle on disk, and the process that would admit it."""

    tmp_path: Path
    units: tuple[LaunchUnitWire, ...]
    request_id: str = "req"
    project: str = PROJECT
    now: float = 1000.0
    waited: bool = False
    """Whether ``builder`` is done."""

    dispatched: list[str] = field(default_factory=list)
    bundle: Path = field(init=False)

    def __post_init__(self) -> None:
        self.plan = replace(plan(*self.units), selected_project=self.project)
        self.bundle, self.request = write_typed_launch_bundle(
            prompt="Do work",
            expanded_prompt="Do work",
            typed_plan=agent_launch_wire_to_json_dict(self.plan),
            source_cwd=str(self.tmp_path),
            source_surface="cli",
            selected_project=self.project,
            request_id=self.request_id,
        )

    @property
    def root(self) -> Path:
        return admission_dir(self.bundle)

    def admit(
        self,
        dispatch: Callable[..., Any] | None = None,
        *,
        on_sleep: Callable[[], object] | None = None,
        **options: Any,
    ) -> AdmissionProgress:
        """Admit the bundle until it blocks.

        With *on_sleep* it keeps waiting like a coordinator does. Each idle
        moment lasts a minute, and it leaves once *on_sleep* returns ``True``.
        """
        leaving = False

        def sleep(_seconds: float) -> None:
            nonlocal leaving
            self.now += 60
            leaving = on_sleep is not None and on_sleep() is True

        return AdmissionEngine(
            plan=self.plan,
            admission_dir=self.root,
            request_id=self.request_id,
            clock=lambda: self.now,
            sleep=sleep,
            pause_requested=lambda: leaving,
            wait_resolver=self._resolve_wait,
            agent_dispatcher=dispatch or self._dispatch,
            **options,
        ).run(until_blocked=on_sleep is None)

    def phases(self) -> dict[str, str]:
        return {
            logical_id: state["phase"]
            for logical_id, state in read_unit_states(self.root).items()
        }

    def journal(self) -> list[dict[str, Any]]:
        return read_journal(self.root)

    def receipt(self) -> dict[str, Any]:
        loaded = json.loads((self.root / "receipt.json").read_text(encoding="utf-8"))
        assert isinstance(loaded, dict)
        return loaded

    @property
    def lock(self) -> Path:
        return self.root / LOCK_FILENAME

    def _resolve_wait(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [
            {
                "target": {"kind": "agent", "name": "builder"},
                "resolved": self.waited,
                "outcome": "launched" if self.waited else None,
            }
        ]

    def _dispatch(self, unit: LaunchUnitWire, fingerprint: str) -> Any:
        del fingerprint
        self.dispatched.append(unit.logical_id)
        return True, unit.logical_id, None, [agent_result(self.tmp_path)]
