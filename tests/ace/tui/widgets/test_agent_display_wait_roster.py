"""WAITING ON and WAITED ON BY jump-roster tests."""

from __future__ import annotations

from datetime import datetime

from rich.text import Text

from sase.ace.tui.agent_completion import collect_agent_wait_status_maps
from sase.ace.tui.models.fold_scale import AGENT_FOLD_SCALE
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.widgets.prompt_panel._agent_display_header import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_display_wait_roster import (
    WAITED_ON_BY_ROSTER_TITLE,
    WAITING_ON_ROSTER_TITLE,
    append_waiting_on_section,
    wait_roster_entries,
)
from sase.ace.tui.widgets.prompt_panel._member_roster import MemberJumpMap
from sase.core.agent_scan_wire_markers_wait_identity import WaitIdentityTargetWire
from tests.ace.tui.widgets._agent_display_helpers import make_agent

_NOW = datetime(2026, 12, 6, 20, 54, 20)
_TARGET_DIR = "/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205348"


def _waiter_and_target() -> tuple[object, object]:
    waiter = make_agent(
        agent_name="1kt",
        cl_name="waiter",
        status="WAITING",
        project_file="/tmp/tailnet/tailnet.sase",
        raw_suffix="20261206205420",
        artifacts_dir="/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205420",
        wait_identity_targets=[
            WaitIdentityTargetWire(
                artifact_dir=_TARGET_DIR,
                project_name="tailnet",
                timestamp="261206_205348",
            )
        ],
        start_time=_NOW,
    )
    target = make_agent(
        agent_name="1ks",
        cl_name="target",
        status="RUNNING",
        project_file="/tmp/tailnet/tailnet.sase",
        raw_suffix="20261206205348",
        artifacts_dir=_TARGET_DIR,
        start_time=datetime(2026, 12, 6, 20, 53, 48),
    )
    return waiter, target


def test_waiting_on_entries_number_live_targets_and_leave_missing_unnumbered() -> None:
    waiter, target = _waiter_and_target()
    ghost = make_agent(
        agent_name="ghost-waiter",
        cl_name="ghost-waiter",
        status="WAITING",
        waiting_for=["missing"],
        start_time=_NOW,
    )
    maps = collect_agent_wait_status_maps([waiter, target, ghost])

    waiting_on, waited_on_by = wait_roster_entries(waiter, maps)
    assert waited_on_by == ()
    assert len(waiting_on) == 1
    assert waiting_on[0].is_numbered is True
    assert waiting_on[0].label == "1ks"
    assert waiting_on[0].target_role == "wait_target"
    assert waiting_on[0].identity == target.identity

    missing_on, _waiters = wait_roster_entries(ghost, maps)
    assert len(missing_on) == 1
    assert missing_on[0].is_numbered is False
    assert missing_on[0].label == "missing"


def test_waited_on_by_lists_only_waiting_waiters() -> None:
    waiter, target = _waiter_and_target()
    done_waiter = make_agent(
        agent_name="done-waiter",
        cl_name="done-waiter",
        status="DONE",
        waiting_for=["1ks"],
        start_time=_NOW,
    )
    maps = collect_agent_wait_status_maps([waiter, target, done_waiter])

    waiting_on, waited_on_by = wait_roster_entries(target, maps)
    assert waiting_on == ()
    assert len(waited_on_by) == 1
    assert waited_on_by[0].label == "1kt"
    assert waited_on_by[0].is_numbered is True
    assert waited_on_by[0].identity == waiter.identity


def test_waiting_on_roster_is_first_in_the_shared_jump_sequence() -> None:
    waiter, target = _waiter_and_target()
    maps = collect_agent_wait_status_maps([waiter, target])
    published: list[MemberJumpMap] = []

    _header, _ = build_header_text(
        waiter,
        cheap=True,
        wait_status_maps=maps,
        member_jump_map_publisher=published.append,
    )

    assert len(published) == 1
    jump_map = published[0]
    assert [section.title for section in jump_map.sections] == [WAITING_ON_ROSTER_TITLE]
    assert [target.number for target in jump_map.targets] == ["0"]
    assert jump_map.targets[0].role == "wait_target"
    assert jump_map.targets[0].member_identity == target.identity
    assert jump_map.targets[0].label == "1ks"


def test_waited_on_by_roster_numbers_after_waiting_on() -> None:
    first, target = _waiter_and_target()
    second = make_agent(
        agent_name="1ku",
        cl_name="second-waiter",
        status="WAITING",
        waiting_for=["1ks"],
        start_time=_NOW,
    )
    maps = collect_agent_wait_status_maps([first, second, target])
    published: list[MemberJumpMap] = []

    _header, _ = build_header_text(
        target,
        cheap=True,
        wait_status_maps=maps,
        member_jump_map_publisher=published.append,
    )

    jump_map = published[0]
    assert [section.title for section in jump_map.sections] == [
        WAITED_ON_BY_ROSTER_TITLE
    ]
    assert [row.number for row in jump_map.targets] == ["0", "1"]
    assert {row.label for row in jump_map.targets} == {"1kt", "1ku"}


def test_waiting_agent_that_is_also_a_target_numbers_waiting_on_first() -> None:
    mid = make_agent(
        agent_name="mid",
        cl_name="mid",
        status="WAITING",
        waiting_for=["target"],
        start_time=_NOW,
    )
    target = make_agent(
        agent_name="target",
        cl_name="target",
        status="RUNNING",
        start_time=_NOW,
    )
    waiter = make_agent(
        agent_name="waiter",
        cl_name="waiter",
        status="WAITING",
        waiting_for=["mid"],
        start_time=_NOW,
    )
    maps = collect_agent_wait_status_maps([waiter, mid, target])
    published: list[MemberJumpMap] = []

    _header, _ = build_header_text(
        mid,
        cheap=True,
        wait_status_maps=maps,
        member_jump_map_publisher=published.append,
    )

    jump_map = published[0]
    assert [section.title for section in jump_map.sections] == [
        WAITING_ON_ROSTER_TITLE,
        WAITED_ON_BY_ROSTER_TITLE,
    ]
    assert [row.number for row in jump_map.targets] == ["0", "1"]
    assert jump_map.targets[0].label == "target"
    assert jump_map.targets[1].label == "waiter"


def test_missing_wait_targets_render_as_unnumbered_dim_question_rows() -> None:
    waiter = make_agent(
        agent_name="1kt",
        cl_name="waiter",
        status="WAITING",
        waiting_for=["missing"],
        start_time=_NOW,
    )
    maps = collect_agent_wait_status_maps([waiter])
    waiting_on, _waiters = wait_roster_entries(waiter, maps)
    text = Text()
    jump_map = append_waiting_on_section(
        text,
        agent=waiter,
        entries=waiting_on,
        panel_level=FoldLevel.FULLY_EXPANDED,
        scale=AGENT_FOLD_SCALE,
    )

    assert jump_map is not None
    assert jump_map.targets == ()
    assert "WAITING ON · 1" in text.plain
    assert " ? " in text.plain
    assert "missing" in text.plain
