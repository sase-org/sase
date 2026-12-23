"""Where variable blocks land in headers, and how they resize and refresh."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from rich.console import Console, RenderableType

from sase.ace.tui.models._agent_clan_sections import (
    ClanSectionSnapshot,
    aggregate_clan_in_memory,
)
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_tribe_summary import build_agent_tribe_summary_snapshot
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.util.renderable_digest import (
    renderable_cheap_token,
    renderable_content_digest,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_clan import (
    build_clan_detail_text,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header_renderable import (
    AgentHeader,
    AgentHeaderRenderable,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_display_state import HeaderHintState
from sase.ace.tui.widgets.prompt_panel._agent_display_tribe import (
    build_tribe_detail_text,
)
from sase.ace.tui.widgets.prompt_panel._hint_caps import (
    HINT_TRUNCATION_MESSAGE,
    HintContentBudget,
)
from sase.ace.tui.widgets.prompt_panel._workflow_render import (
    build_workflow_detail_renderable,
)
from sase.ace.tui.widgets.prompt_panel._workflow_types import WorkflowDetailSnapshot
from sase.core.output_variable_values import VarValue
from tests.ace.tui.widgets._agent_display_clan_helpers import make_clan_agent
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_display_tribe_helpers import NOW, make_tribe_agent
from tests.ace.tui.widgets._prompt_panel_section_navigation_helpers import render_panel

_NOTE = (
    "Corrected the evidence to describe the installed Bob dry runs and editor "
    "checks, since no build, test or committed capture verified the checkout."
)
_VARIABLES: dict[str, VarValue] = {"grill_notes": [_NOTE, "Second."], "status": "ok"}
_ROWS = [
    "grill_notes · 2 items",
    "  • Corrected the evidence to describe the installed Bob dry runs and editor",
    "    checks, since no build, test or committed capture verified the checkout.",
    "  • Second.",
    "status: ok",
]

both_identities = pytest.mark.parametrize("detach", [False, True])


def _rendered(document: RenderableType, width: int = 120) -> list[str]:
    console = Console(width=width, color_system=None)
    text = "".join(segment.text for segment in console.render(document))
    return [row.rstrip() for row in text.split("\n")]


def _body(rows: list[str], heading: str) -> list[str]:
    """Return the rows under ``heading`` up to the next blank row."""
    (start,) = [index for index, row in enumerate(rows) if row.endswith(heading)]
    end = rows.index("", start)
    return rows[start + 1 : end]


def _session(variables: dict[str, dict[str, VarValue]]) -> Agent:
    root = make_agent(
        cl_name="demo",
        raw_suffix="20260708090000",
        agent_name="demo",
        role_suffix="--plan",
        agent_session="demo",
        agent_session_role="root",
        plan_chain_root=True,
    )
    root.followup_agents = [
        make_agent(
            cl_name=f"demo--{role}",
            raw_suffix=f"2026070809{index:02}00",
            parent_timestamp="20260708090000",
            agent_name=f"demo--{role}",
            agent_session="demo",
            agent_session_role=role,
            role_suffix=f"--{role}",
            output_variables=values,
        )
        for index, (role, values) in enumerate(variables.items(), start=1)
    ]
    return root


@both_identities
def test_turn_draws_output_and_workflow_variables_in_place(detach: bool) -> None:
    agent = make_agent(
        output_variables=deepcopy(_VARIABLES),
        step_output={"meta_summary": _NOTE, "meta_flag": True},
        error_message="It broke",
    )

    header, _ = build_header_text(agent, cheap=True, detach_identity=detach)
    rows = _rendered(header)

    assert _body(rows, "OUTPUT VARIABLES") == _ROWS
    assert _body(rows, "WORKFLOW VARIABLES") == [
        "Summary:",
        "  Corrected the evidence to describe the installed Bob dry runs and editor",
        "  checks, since no build, test or committed capture verified the checkout.",
        "Flag: True",
    ]
    assert rows.index("It broke") > rows.index("WORKFLOW VARIABLES")
    assert agent.output_variables == _VARIABLES
    # Everything around the blocks is drawn once and in order.
    surrounding = [row for row in rows if row.startswith("─")]
    assert len(surrounding) == header.plain.count("─" * 50)
    assert "".join("".join(rows).split()) == "".join(header.plain.split())


@both_identities
def test_session_contributors_keep_their_labels_and_shared_names(detach: bool) -> None:
    root = _session({"code": {"notes": _NOTE}, "test": {"notes": ["a b"], "z": 1}})

    header, _ = build_header_text(root, cheap=True, detach_identity=detach)

    assert _body(_rendered(header), "OUTPUT VARIABLES · 2 agents") == [
        "coder  notes:",
        "         Corrected the evidence to describe the installed Bob dry runs and",
        "         editor checks, since no build, test or committed capture verified the",
        "         checkout.",
        "test   notes · 1 item",
        "         • a b",
        "test   z: 1",
    ]


@both_identities
def test_workflow_parent_keeps_labels_order_and_supplied_strings(detach: bool) -> None:
    agent = make_agent(agent_type=AgentType.WORKFLOW, workflow="demo", status="DONE")
    snapshot = WorkflowDetailSnapshot(
        artifacts_path=None,
        workflow_state=None,
        inputs={"task": "fix"},
        meta_raw=None,
        meta_fields=[("Result #1", "true"), ("Result #2", _NOTE), ("Answer", "42")],
        steps=[],
        error=None,
        traceback=None,
        prompt_content=None,
        embedded_markers={},
        embedded_meta={},
    )

    rows = _rendered(
        build_workflow_detail_renderable(agent, snapshot, detach_identity=detach)
    )

    assert _body(rows, "WORKFLOW VARIABLES") == [
        "Result #1: true",
        "Result #2:",
        "  Corrected the evidence to describe the installed Bob dry runs and editor",
        "  checks, since no build, test or committed capture verified the checkout.",
        "Answer: 42",
    ]
    assert _body(rows, "INPUTS") == ['  task: "fix"']
    assert rows.index("INPUTS") < rows.index("WORKFLOW STEPS")


def _clan(variables: dict[str, dict[str, VarValue]], workspace: Path) -> Agent:
    members = []
    for index, (name, values) in enumerate(variables.items()):
        member = make_clan_agent(
            f"research.{name}",
            status="DONE",
            start=datetime(2026, 7, 17, 12, 0, 0) + timedelta(seconds=index),
            stop=datetime(2026, 7, 17, 13, 0, 0),
        )
        member.workspace_dir = str(workspace)
        member.output_variables = values
        members.append(member)
    return project_clan_tree(members)[0]


@both_identities
def test_clan_and_tribe_name_each_variable_once_under_its_member(
    detach: bool, tmp_path: Path
) -> None:
    variables = {"one": deepcopy(_VARIABLES), "two": {"status": "late"}}
    clan = build_clan_detail_text(
        _clan(variables, tmp_path),
        fold_level=FoldLevel.FULLY_EXPANDED,
        detach_identity=detach,
    )
    agents = [
        make_tribe_agent(name, "DONE", suffix=name) for name in ("first", "second")
    ]
    agents[0].output_variables = deepcopy(_VARIABLES)
    agents[1].output_variables = {"status": "late"}
    tribe = build_tribe_detail_text(
        build_agent_tribe_summary_snapshot(
            "epic", agents, panel_collapsed=True, now=NOW
        ),
        fold_level=FoldLevel.EXHAUSTIVE,
        detach_identity=detach,
    )
    member_rows = [
        "  grill_notes · 2 items",
        "    • Corrected the evidence to describe the installed Bob dry runs and editor",
        "      checks, since no build, test or committed capture verified the checkout.",
        "    • Second.",
        "  status: ok",
    ]

    for document, first, second in (
        (clan, ".one", ".two"),
        (tribe, "first", "second"),
    ):
        assert isinstance(document, AgentHeaderRenderable)
        assert _body(_rendered(document), "OUTPUT VARIABLES · 3") == [
            first,
            *member_rows,
            second,
            "  status: late",
        ]


def _resize_header(note: str = _NOTE) -> AgentHeader:
    agent = make_agent(
        output_variables={"notes": [note] * 3, "cfg": {"why": note}},
        step_output={"meta_summary": note},
    )
    header, _ = build_header_text(agent, cheap=True, detach_identity=True)
    return header


def test_section_anchors_follow_the_rows_at_every_width() -> None:
    header = _resize_header()
    renders = []

    for width in (120, 40, 120):
        rows = _rendered(header, width)
        panel = render_panel(header, width=width)
        anchors = {
            anchor.identity: anchor.row
            for anchor in panel._section_anchors  # noqa: SLF001
        }
        assert anchors["output-variables"] == rows.index("OUTPUT VARIABLES")
        assert anchors["workflow-variables"] == rows.index("WORKFLOW VARIABLES")
        renders.append(rows)

    assert renders[0] == renders[2]
    assert len(renders[1]) > len(renders[0])


def test_rebuilding_keeps_the_cache_key_until_a_nested_value_changes() -> None:
    first, rebuilt = _resize_header(), _resize_header()
    changed = _resize_header(_NOTE.replace("Bob", "Rob"))

    for key in (renderable_cheap_token, renderable_content_digest):
        assert key(first) == key(rebuilt)
        assert key(first) != key(changed)


def test_clan_hints_follow_display_order_and_survive_resizing(tmp_path: Path) -> None:
    container = _clan(
        {
            "one": {
                "src/name.py": {
                    "src/key.py": "src/value.py",
                    "z": [f"See src/item.py. {_NOTE}", "one\n- src/line.py ends"],
                }
            }
        },
        tmp_path,
    )
    state = HeaderHintState(1, {}, None, {})

    document = build_clan_detail_text(
        container, fold_level=FoldLevel.FULLY_EXPANDED, hint_state=state
    )
    mappings = dict(state.hint_mappings)
    wide = _rendered(document)
    narrow = _rendered(document, 30)

    assert list(mappings.values()) == [
        str(tmp_path / f"src/{name}.py") for name in ("key", "value", "item", "line")
    ]
    assert "  src/name.py:" in wide
    assert "    [1] src/key.py: [2] src/value.py" in wide
    assert any(row.startswith("      • See [3] src/item.py. Corrected") for row in wide)
    assert "        - [4] src/line.py ends" in wide
    assert max(map(len, _body(wide, "OUTPUT VARIABLES · 1"))) in range(70, 81)
    assert len(narrow) > len(wide)
    assert _rendered(document) == wide
    assert state.hint_mappings == mappings
    assert state.hint_counter == 5


def test_over_budget_piece_stays_whole_with_one_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = "\n".join(["src/head.py", *(f"filler {n}" for n in range(20)), "tail end"])
    container = _clan(
        {"one": {"a": "src/first.py", "big": [lines, lines], "c": "src/last.py"}},
        tmp_path,
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_display_clan.HintContentBudget",
        lambda: replace(HintContentBudget(), remaining_lines=10),
    )
    state = HeaderHintState(1, {}, None, {})

    document = build_clan_detail_text(
        container,
        snapshot=ClanSectionSnapshot(in_memory=aggregate_clan_in_memory(container)),
        fold_level=FoldLevel.FULLY_EXPANDED,
        hint_state=state,
    )
    body = _body(_rendered(document), "OUTPUT VARIABLES · 3")

    assert body[:3] == [".one", "  a: [1] src/first.py", "  big · 2 items"]
    assert body.count("      tail end") == 2
    assert sum("filler" in row for row in body) == 40
    assert body[-2:] == [f"    … {HINT_TRUNCATION_MESSAGE}", "  c: [2] src/last.py"]
    assert document.plain.count(HINT_TRUNCATION_MESSAGE) == 1
    assert list(state.hint_mappings.values()) == [
        str(tmp_path / "src/first.py"),
        str(tmp_path / "src/last.py"),
    ]
