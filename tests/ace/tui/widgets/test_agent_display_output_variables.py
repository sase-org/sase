"""Tests for agent display output variables."""

from __future__ import annotations

import json
from pathlib import Path

from rich.text import Text

from sase.ace.tui.models._loaders._meta_enrichment import (
    enrich_agent_from_meta,
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.widgets.prompt_panel._artifact_files import ArtifactFilePath
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import (
    _DetailHeaderSummary,
    build_header_text,
)
from sase.core.agent_scan_wire import AgentMetaWire
from sase.core.output_variable_values import VarValue
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_display_metadata_helpers import (
    assert_dim_divider_before,
    assert_logical_section_is_compact,
    assert_rendered_section_is_compact,
)


def _agent_session_root(**overrides: object) -> Agent:
    defaults: dict[str, object] = {
        "cl_name": "output-var-session",
        "raw_suffix": "20260708090000",
        "agent_name": "output-var-session",
        "role_suffix": "--plan",
        "agent_session": "output-var-session",
        "agent_session_role": "root",
        "plan_chain_root": True,
    }
    defaults.update(overrides)
    return make_agent(**defaults)


def _agent_session_child(
    tmp_path: Path,
    name: str,
    *,
    role_suffix: str,
    agent_session_role: str,
    output_variables: dict[str, VarValue],
) -> Agent:
    artifacts_dir = tmp_path / name
    artifacts_dir.mkdir()
    return make_agent(
        cl_name=f"output-var-session--{name}",
        raw_suffix=f"20260708090{name}",
        parent_timestamp="20260708090000",
        artifacts_dir=str(artifacts_dir),
        agent_name=f"output-var-session--{name}",
        agent_session="output-var-session",
        agent_session_role=agent_session_role,
        role_suffix=role_suffix,
        output_variables=output_variables,
    )


def _style_at(text: Text, needle: str, *, start: int = 0) -> str | None:
    position = text.plain.index(needle, start)
    for span in reversed(text.spans):
        if span.start <= position < span.end:
            return str(span.style)
    return str(text.style) if text.style else None


def test_output_variables_section_absent_when_empty() -> None:
    agent = make_agent()

    header, _ = build_header_text(agent, cheap=True)

    assert "OUTPUT VARIABLES" not in header.plain


def test_output_variables_section_orders_before_artifacts_and_workflow_variables() -> (
    None
):
    agent = make_agent(
        output_variables={
            "z_status": "ok",
            "a_notes": "line one\nline two",
        },
        step_output={"meta_result": "ready"},
    )
    summary = _DetailHeaderSummary(
        artifact_file_paths=[
            ArtifactFilePath(
                display_path="artifact.txt",
                actual_path="/tmp/artifact.txt",
            )
        ],
    )

    header, _ = build_header_text(agent, cheap=False, summary=summary)
    plain = header.plain

    assert "OUTPUT VARIABLES\n" in plain
    assert "a_notes:\n  line one\n  line two\n" in plain
    assert "z_status: ok\n" in plain
    assert plain.index("a_notes:") < plain.index("z_status:")
    assert plain.index("OUTPUT VARIABLES\n") < plain.index("Files:\n")
    assert plain.index("OUTPUT VARIABLES\n") < plain.index("WORKFLOW VARIABLES\n")
    assert_dim_divider_before(header, "OUTPUT VARIABLES\n")
    assert_logical_section_is_compact(header, "OUTPUT VARIABLES", "a_notes:")
    assert_logical_section_is_compact(header, "WORKFLOW VARIABLES", "Result:")
    assert_rendered_section_is_compact(header, "OUTPUT VARIABLES", "a_notes:")
    assert_rendered_section_is_compact(header, "WORKFLOW VARIABLES", "Result:")


def test_filesystem_and_wire_output_variables_render_identically(
    tmp_path: Path,
) -> None:
    variables: dict[str, VarValue] = {
        "config": {
            "enabled": True,
            "limits": [3, None],
        },
        "empty": [],
        "report_path": "/tmp/report.md",
        "summary": "first line\nsecond line",
    }
    stored: dict[str, object] = {
        **variables,
        "invalid_number": float("nan"),
    }
    (tmp_path / "agent_meta.json").write_text(
        json.dumps(
            {
                "output_variables": stored,
            }
        ),
        encoding="utf-8",
    )
    filesystem_agent = make_agent()
    wire_agent = make_agent()

    enrich_agent_from_meta(filesystem_agent, str(tmp_path))
    enrich_agent_from_meta_wire(
        wire_agent,
        AgentMetaWire(output_variables=stored),
        None,
        None,
    )

    filesystem_header, _ = build_header_text(filesystem_agent, cheap=True)
    wire_header, _ = build_header_text(wire_agent, cheap=True)

    assert filesystem_agent.output_variables == variables
    assert wire_agent.output_variables == variables
    assert filesystem_header.plain == wire_header.plain


def test_structured_output_variables_render_canonical_lines_and_kind_styles() -> None:
    agent = make_agent(
        output_variables={
            "cfg": {
                "enabled": True,
                "limits": [3, None],
                "targets": [
                    {"file": "src/a.py", "severity": "high"},
                    {"file": "src/b.py", "severity": "low"},
                ],
            },
            "empty_list": [],
            "empty_map": {},
            "ratio": 2.5,
            "status": "ok",
        }
    )

    header, _ = build_header_text(agent, cheap=True)
    plain = header.plain
    section_start = plain.index("OUTPUT VARIABLES")

    assert (
        "cfg:\n"
        "  enabled: true\n"
        "  limits · 2 items\n"
        "    • 3\n"
        "    • null\n"
        "  targets · 2 items\n"
        "    • file: src/a.py\n"
        "      severity: high\n"
        "    • file: src/b.py\n"
        "      severity: low\n"
        "empty_list: []\n"
        "empty_map: {}\n"
        "ratio: 2.5\n"
        "status: ok\n"
    ) in plain
    assert _style_at(header, "cfg", start=section_start) == "bold #87D7FF"
    assert _style_at(header, "enabled", start=section_start) == "#87D7FF"
    assert _style_at(header, "true", start=section_start) == "italic #AFAFAF"
    assert _style_at(header, "• 3", start=section_start) == "#5FAFD7"
    assert _style_at(header, "· 2 items", start=section_start) == "dim"
    assert _style_at(header, "3\n", start=section_start) == "#FFAF5F"
    assert _style_at(header, "null", start=section_start) == "italic #AFAFAF"
    assert _style_at(header, "[]", start=section_start) == "dim"
    assert _style_at(header, "ok", start=section_start) == "#5FD75F"


def test_output_variables_aggregate_two_children_distinct_keys(
    tmp_path: Path,
) -> None:
    root = _agent_session_root()
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={"build_report": "/tmp/build.md"},
    )
    continuation = _agent_session_child(
        tmp_path,
        "continuation",
        role_suffix="--1",
        agent_session_role="review",
        output_variables={"answer_path": "/tmp/answer.md"},
    )
    root.followup_agents = [coder, continuation]

    header, _ = build_header_text(root, cheap=True)
    plain = header.plain

    assert "OUTPUT VARIABLES · 2 agents\n" in plain
    assert "coder  build_report: /tmp/build.md\n" in plain
    assert "1      answer_path: /tmp/answer.md\n" in plain


def test_output_variables_keep_same_key_from_multiple_children(
    tmp_path: Path,
) -> None:
    root = _agent_session_root()
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={"result_path": "/tmp/build-result.md"},
    )
    continuation = _agent_session_child(
        tmp_path,
        "continuation",
        role_suffix="--1",
        agent_session_role="review",
        output_variables={"result_path": "/tmp/question-result.md"},
    )
    root.followup_agents = [coder, continuation]

    header, _ = build_header_text(root, cheap=True)
    plain = header.plain

    assert "coder  result_path: /tmp/build-result.md\n" in plain
    assert "1      result_path: /tmp/question-result.md\n" in plain


def test_output_variables_root_without_vars_aggregates_children(
    tmp_path: Path,
) -> None:
    root = _agent_session_root()
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={"coder_result": "ready"},
    )
    commit = _agent_session_child(
        tmp_path,
        "commit",
        role_suffix="--commit",
        agent_session_role="commit",
        output_variables={"commit_sha": "abc1234"},
    )
    root.followup_agents = [coder, commit]

    header, _ = build_header_text(root, cheap=True)
    plain = header.plain

    assert "OUTPUT VARIABLES · 2 agents\n" in plain
    assert "coder  coder_result: ready\n" in plain
    assert "commit commit_sha: abc1234\n" in plain


def test_output_variables_root_and_child_are_attributed(
    tmp_path: Path,
) -> None:
    root = _agent_session_root(output_variables={"plan_path": "/tmp/plan.md"})
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={"code_path": "/tmp/code.md"},
    )
    root.followup_agents = [coder]

    header, _ = build_header_text(root, cheap=True)
    plain = header.plain

    assert "OUTPUT VARIABLES · 2 agents\n" in plain
    assert "plan   plan_path: /tmp/plan.md\n" in plain
    assert "coder  code_path: /tmp/code.md\n" in plain


def test_output_variables_single_contributor_stays_flat(
    tmp_path: Path,
) -> None:
    root_only = _agent_session_root(output_variables={"only": "root"})
    child_only_root = _agent_session_root(agent_name="child-only-session")
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={"only": "child"},
    )
    child_only_root.followup_agents = [coder]

    root_header, _ = build_header_text(root_only, cheap=True)
    child_header, _ = build_header_text(child_only_root, cheap=True)

    assert "OUTPUT VARIABLES ·" not in root_header.plain
    assert "plan   only: root\n" not in root_header.plain
    assert "only: root\n" in root_header.plain
    assert "OUTPUT VARIABLES ·" not in child_header.plain
    assert "coder  only: child\n" not in child_header.plain
    assert "only: child\n" in child_header.plain


def test_output_variables_multiline_value_aligns_under_role_gutter(
    tmp_path: Path,
) -> None:
    root = _agent_session_root()
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={"notes": "line one\nline two"},
    )
    continuation = _agent_session_child(
        tmp_path,
        "continuation",
        role_suffix="--1",
        agent_session_role="review",
        output_variables={"answer": "ready"},
    )
    root.followup_agents = [coder, continuation]

    header, _ = build_header_text(root, cheap=True)

    assert "coder  notes:\n         line one\n         line two\n" in header.plain


def test_attributed_structured_variables_keep_role_gutter_at_every_depth(
    tmp_path: Path,
) -> None:
    root = _agent_session_root()
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={
            "cfg": {
                "flags": [True, False],
                "targets": [{"file": "a"}, {"file": "b"}],
            }
        },
    )
    continuation = _agent_session_child(
        tmp_path,
        "continuation-structured",
        role_suffix="--1",
        agent_session_role="review",
        output_variables={"answer": "ready"},
    )
    root.followup_agents = [coder, continuation]

    header, _ = build_header_text(root, cheap=True)

    assert (
        "coder  cfg:\n"
        "         flags · 2 items\n"
        "           • true\n"
        "           • false\n"
        "         targets · 2 items\n"
        "           • file: a\n"
        "           • file: b\n"
    ) in header.plain


def test_output_variables_order_root_then_followups_and_sorted_keys(
    tmp_path: Path,
) -> None:
    root = _agent_session_root(output_variables={"z_root": "last", "a_root": "first"})
    coder = _agent_session_child(
        tmp_path,
        "coder",
        role_suffix="--code",
        agent_session_role="code",
        output_variables={"z_child": "last", "a_child": "first"},
    )
    root.followup_agents = [coder]

    header, _ = build_header_text(root, cheap=True)
    plain = header.plain

    assert plain.index("plan   a_root: first") < plain.index("plan   z_root: last")
    assert plain.index("plan   z_root: last") < plain.index("coder  a_child: first")
    assert plain.index("coder  a_child: first") < plain.index("coder  z_child: last")
