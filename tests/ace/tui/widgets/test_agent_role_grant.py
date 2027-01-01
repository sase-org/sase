"""A role asked for mid-turn: the ``↑worker`` row mark and the ``Role:`` lines."""

from __future__ import annotations

import json
from datetime import datetime
from io import StringIO
from pathlib import Path

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment import (
    enrich_agent_from_meta,
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.fleet_agents import project_fleet_agents
from sase.ace.tui.widgets._agent_list_render_agent import (
    cached_format_agent_option,
    format_agent_option,
)
from sase.ace.tui.widgets._agent_list_render_cache import AgentRenderCache
from sase.ace.tui.widgets.prompt_panel._agent_display_header_renderable import (
    AgentHeaderRenderable,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from sase.ace.tui.widgets.prompt_panel._queue_detail_signature import (
    queue_detail_signature,
)
from sase.core.agent_scan_facade import scan_agent_artifacts, scan_agent_artifacts_list
from sase.core.runner_slots.role_grant import (
    GRANT_HANDED_ON,
    GRANT_QUEUED,
    GRANTED_AT_ONCE,
)
from tests.ace.tui._fleet_summary_fixture import fleet_summary
from tests.ace.tui.fleet_fixture import fleet_host_response
from tests.ace.tui.models._agent_tree_clan_status_helpers import make_base_agent
from tests.ace.tui.widgets._agent_display_helpers import make_agent

_NOW = datetime(2026, 7, 25, 14, 40)
_ASKED = "2026-07-25T18:02:00+00:00"
_LATER = "2026-07-25T18:20:00+00:00"
_ENDED = "2026-07-25T18:31:00+00:00"
_REASON = "Run cargo test to confirm the claim race"
_HELD = {"how": GRANTED_AT_ONCE, "granted_at": _ASKED}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch, tz_divergence: None) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_queue_field.local_now", lambda: _NOW
    )


def _grant(**fields: object) -> dict[str, object]:
    return {
        "role": "worker",
        "weight": 4.0,
        "how": GRANTED_AT_ONCE,
        "reason": _REASON,
        "requested_at": _ASKED,
        "granted_at": None,
        "ended_at": None,
        **fields,
    }


def _row(agent: Agent) -> Text:
    return format_agent_option(agent, 0, is_selected=False)[0]


def _mark_style(agent: Agent, mark: str = "↑worker") -> str | None:
    """Return the style of the row's mark, or ``None`` when it has none."""
    row = _row(agent)
    at = row.plain.find(mark)
    if at < 0:
        return None
    return next(str(span.style) for span in row.spans if span.start == at)


def _role(agent: Agent) -> list[str]:
    section = build_queue_section(agent)
    return [] if section is None else [line.plain for line in section.role_lines]


@pytest.mark.parametrize(
    ("status", "grant", "style", "story"),
    [
        (
            "RUNNING",
            _HELD,
            "bold #5FD7AF",
            "worker · asked and granted 14:02 · until this turn ends",
        ),
        (
            "RUNNING",
            {"how": GRANT_HANDED_ON},
            "#5FD7AF",
            "worker · asked 14:02 · next turn waits for 4 units",
        ),
        (
            "QUEUED",
            {"how": GRANT_QUEUED},
            "#5FD7AF",
            "worker · asked 14:02 · starts by itself when 4 units fit",
        ),
        (
            "RUNNING",
            {"how": GRANT_QUEUED, "granted_at": _LATER},
            "bold #5FD7AF",
            "worker · asked 14:02 · granted 14:20 · until this turn ends",
        ),
        (
            "DONE",
            {**_HELD, "ended_at": _ENDED},
            None,
            "worker · granted 14:02 · ended 14:31",
        ),
        # A retry in the same process gave the units back; the turn goes on.
        (
            "RUNNING",
            {**_HELD, "ended_at": _ENDED},
            None,
            "worker · granted 14:02 · ended 14:31",
        ),
        (
            "DONE",
            {"how": GRANT_HANDED_ON, "ended_at": _ENDED},
            None,
            "worker · asked 14:02 · moved to the next turn",
        ),
        # Stopped before anything could stamp the end.
        ("FAILED", _HELD, None, "worker · granted 14:02"),
        ("FAILED", {"how": GRANT_QUEUED}, None, "worker · asked 14:02 · never granted"),
    ],
)
def test_each_moment_has_its_own_mark_and_story(
    status: str, grant: dict[str, object], style: str | None, story: str
) -> None:
    agent = make_agent(status=status, agent_name="a.cld", role_grant=_grant(**grant))
    assert _mark_style(agent) == style
    assert _role(agent) == [story, f"“{_REASON}”"]
    if style is not None:
        assert ") ↑worker a.cld" in _row(agent).plain


def test_only_the_role_is_green() -> None:
    section = build_queue_section(make_agent(role_grant=_grant(**_HELD)))
    assert section is not None
    story, reason = section.role_lines
    assert (story.style, reason.spans) == ("", [])
    assert [
        (story.plain[span.start : span.end], span.style) for span in story.spans
    ] == [
        ("worker", "#5FD7AF"),
        (" · asked and granted 14:02", "dim"),
        (" · until this turn ends", "dim"),
    ]


def test_a_stopped_turn_ends_its_grant_when_it_stopped() -> None:
    agent = make_agent(
        status="FAILED",
        stop_time=datetime(2026, 7, 25, 14, 33),
        role_grant=_grant(**_HELD),
    )
    assert _role(agent)[0] == "worker · granted 14:02 · ended 14:33"


@pytest.mark.parametrize("grant", [None, {}, {"role": 3}, _grant(how="other")])
def test_other_agents_show_neither(grant: dict[str, object] | None) -> None:
    agent = make_agent(agent_name="coder", queue_weight=4.0, role_grant=grant)
    plain = make_agent(agent_name="coder", queue_weight=4.0)
    assert _row(agent) == _row(plain)
    assert _role(agent) == []


def test_another_day_is_named_and_an_empty_reason_is_left_out() -> None:
    agent = make_agent(
        role_grant=_grant(**{**_HELD, "granted_at": "2026-07-24T18:02:00Z"}, reason=" ")
    )
    assert _role(agent) == [
        "worker · asked and granted Jul 24 14:02 · until this turn ends"
    ]


def _session(*, worker_status: str) -> tuple[Agent, Agent]:
    shared = {"cl_name": "s", "agent_session": "s"}
    root = make_agent(
        **shared,
        status="DONE",
        agent_name="s--plan",
        raw_suffix="20260725140000",
        agent_session_role="root",
        stop_time=datetime(2026, 7, 25, 14, 3),
        role_grant=_grant(how=GRANT_HANDED_ON, ended_at=_ASKED),
    )
    worker = make_agent(
        **shared,
        status=worker_status,
        agent_name="s--worker",
        raw_suffix="20260725140300",
        parent_timestamp=root.raw_suffix,
        agent_session_role="worker",
        start_time=datetime(2026, 7, 25, 14, 3),
        role_grant=_grant(
            how=GRANT_QUEUED,
            granted_at=None if worker_status == "QUEUED" else _LATER,
            ended_at=_ENDED if worker_status == "DONE" else None,
        ),
    )
    apply_status_overrides([root, worker])
    return root, worker


@pytest.mark.parametrize(
    ("worker_status", "style", "story"),
    [
        ("QUEUED", "#5FD7AF", "starts by itself when 4 units fit"),
        ("RUNNING", "bold #5FD7AF", "until this turn ends"),
        ("DONE", None, "ended 14:31"),
    ],
)
def test_a_session_row_speaks_for_its_current_turn(
    worker_status: str, style: str | None, story: str
) -> None:
    root, worker = _session(worker_status=worker_status)
    assert root.is_agent_session_container_row
    assert _mark_style(root) == _mark_style(worker) == style
    assert _role(root) == _role(worker)
    assert _role(root)[0].endswith(f" · {story}")


def test_a_later_light_turn_clears_the_session_row() -> None:
    root, worker = _session(worker_status="DONE")
    after = make_agent(
        cl_name="s",
        agent_session="s",
        agent_name="s--2",
        agent_session_role="feedback",
        raw_suffix="20260725143200",
        parent_timestamp=root.raw_suffix,
        start_time=datetime(2026, 7, 25, 14, 32),
    )
    apply_status_overrides([root, worker, after])
    assert _mark_style(root) is None
    assert _role(root) == []
    assert _role(worker)[0] == "worker · granted 14:20 · ended 14:31"


def test_a_clan_row_shows_no_mark() -> None:
    members = [make_base_agent(f"crew.{i}", str(i), clan="crew") for i in (1, 2)]
    for member in members:
        member.role_grant = _grant(**_HELD)
    clan = next(row for row in project_clan_tree(members) if row.is_clan_container)
    assert _mark_style(clan) is None
    assert all(_mark_style(member) for member in members)


def test_a_new_grant_repaints_the_row_and_the_open_detail() -> None:
    agent = make_agent(agent_name="a")
    cache = AgentRenderCache()

    def seen() -> tuple[str, object]:
        row = cached_format_agent_option(cache, agent, 0, is_selected=False)[0]
        return row.plain, queue_detail_signature(agent, None)

    states = [seen()]
    for fields in ({"how": GRANT_HANDED_ON}, {"how": GRANT_HANDED_ON, "ended_at": "x"}):
        agent.role_grant = _grant(**fields)
        states.append(seen())
    assert "↑worker" in states[1][0]
    assert states[0][0] == states[2][0].replace(" ↑worker", "")
    assert len({repr(detail) for _, detail in states}) == len(states)


@pytest.mark.parametrize("width", [44, 110])
@pytest.mark.parametrize("detached", [False, True])
def test_a_long_reason_wraps_under_the_value_column(width: int, detached: bool) -> None:
    agent = make_agent(
        agent_name="a",
        capacity_state="holding",
        capacity_charged=4.0,
        runner_effective_limit=32.0,
        role_grant=_grant(**_HELD, reason=" ".join([_REASON] * 4)),
    )
    header, _ = build_header_text(agent, cheap=True, detach_identity=detached)
    assert isinstance(header, AgentHeaderRenderable)
    shown: object = header
    if detached:
        assert header.identity_header is not None
        shown = header.identity_header.expanded
    stream = StringIO()
    Console(file=stream, width=width, color_system=None).print(shown, end="")
    lines = [line.rstrip() for line in stream.getvalue().splitlines()]
    start = next(i for i, line in enumerate(lines) if line.startswith("Role:  worker"))
    end = next(i for i, line in enumerate(lines) if line.startswith("Queue: holds 4"))
    block = lines[start:end]
    assert all(cell_len(line) <= width for line in block)
    assert all(line.startswith(" " * 7) and line[7] != " " for line in block[1:])
    assert " ".join(" ".join(block).split()).endswith(f"{_REASON}”")


def test_every_loader_carries_the_grant_from_disk(tmp_path: Path) -> None:
    grant = _grant(**_HELD)
    directory = tmp_path / "projects/demo/artifacts/ace-run/20260725140000"
    directory.mkdir(parents=True)
    meta = {"name": "a", "agent_role": "worker", "role_grant": grant}
    (directory / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    (full,) = scan_agent_artifacts(tmp_path / "projects").records
    (compact,) = scan_agent_artifacts_list(tmp_path / "projects").records
    assert full.agent_meta is not None and compact.meta is not None
    assert full.agent_meta.agent_role == compact.meta.agent_role == "worker"

    rows = [make_agent() for _ in range(3)]
    enrich_agent_from_meta(rows[0], str(directory))
    enrich_agent_from_meta_wire(rows[1], full.agent_meta, None)
    enrich_agent_from_compact_meta(rows[2], compact.meta, None)
    assert [row.role_grant for row in rows] == [grant] * 3


def test_a_remote_row_shows_the_mark_only_when_its_machine_sends_it() -> None:
    sent = fleet_summary(agent_id="new", agent_name="apollo.new", queue_weight=4.0)
    sent["role_grant"] = {
        key: value for key, value in _grant(**_HELD).items() if value is not None
    }
    older = fleet_summary(agent_id="old", agent_name="apollo.old", queue_weight=4.0)
    response = fleet_host_response(alias="apollo", summaries=(sent, older))
    rows = project_fleet_agents(catalog_response=response).fleet_rows
    marks = {row.agent_name: _mark_style(row) for row in rows}
    assert marks == {"apollo.new": "bold #5FD7AF", "apollo.old": None}
