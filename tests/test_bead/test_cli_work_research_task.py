"""Tests for multi-segment ``#research_swarm`` ``sase bead work`` launches."""

from __future__ import annotations

import argparse
import re
import shlex
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_validation import (
    force_reuse_owner_names,
    iter_explicit_launch_name_directives,
)
from sase.bead import cli as bead_cli
from sase.bead.work_research import (
    _append_lead_delivery_instructions,
    _append_linker_delivery_instructions,
)
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import Issue, IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work import (
    SASE_BEAD_ID_ENV,
    VCSLaunchContext,
    build_research_task_prompt_plan,
    is_research_task,
    research_task_work_segment_env,
)
from sase.macro.directives import extract_prompt_directives
from sase.macro.models import InputArg, InputType, Macro
from sase.main.parser_bead_lifecycle_state import register_bead_return_parser

from .cli_work_helpers import (
    FakeLaunchResult,
    make_args,
    write_bead_agent_meta,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


@pytest.mark.parametrize(
    "rendered",
    [
        _append_lead_delivery_instructions(
            "Report text",
            task_id="sase-report.1",
            use_linker=False,
            linker_name="sase-report.linker",
        ),
        _append_linker_delivery_instructions("Report text", task_id="sase-report.1"),
    ],
)
def test_rendered_research_return_commands_parse_repeated_evidence(
    rendered: str,
) -> None:
    match = re.search(r"`(sase bead return [^`]+)`", rendered)
    assert match is not None
    argv = shlex.split(match.group(1))
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    register_bead_return_parser(subparsers)

    args = parser.parse_args(argv[2:])

    assert args.command == "return"
    assert args.id == "sase-report.1"
    assert args.evidence == [
        "<file:explicit:<id>>",
        "research:<YYYYMM>/<name>/<name>.md",
    ]


_RESEARCH_SWARM_CONTENT = """\
{%- set researchers = [
  {"short": "cdx", "model": "codex/gpt-6.3-astra@xhigh"},
  {"short": "cld", "model": "claude/opus@xhigh"},
] -%}
{%- set run_linker = linker -%}
{%- set lead_report = "<name>__final.md" if run_linker else "<name>.md" -%}
{%- for r in researchers -%}
%id({{ r.short }}, clan=research.{@1})
%m:{{ r.model }} #_queue

You are researcher {{ r.short }}.

{{ prompt }} #research(suffix={{ r.short }})

---
{% endfor -%}
%clan(research.{@1}, tribe=research, summary=[[[bold]RESEARCH PROMPT:[/bold] {{ prompt }}]]) %id:research.{@1}.final %m:@xlarge
{% for r in researchers %}%wait:research.{@1}.{{ r.short }} {% endfor %}#_queue

You are the lead researcher.
Research request:

{{ prompt }}

Steps:
1. Read reports.
2. Write <name>/{{ lead_report }}.
{%- if run_linker or plan %}
5. Register consolidated report via `sase artifact create`.
{%- endif %}
---
%if(should_run={{ image }}) %id(image, clan=research.{@1}) %m:@image
%wait:research.{@1}.final #_queue
---
%if(should_run={{ run_linker }}) %id(linker, clan=research.{@1}) %m:@xlarge
%wait:research.{@1}.final #_queue

You are the linker agent for research.{@1}.
Publish <name>.md and register via `sase artifact create`.
{%- if plan %}
---
%if(should_run={{ plan }}) %id(plan, clan=research.{@1}) %m:@xlarge
%wait:research.{@1}.final
Plan {{ prompt }}
{%- endif %}
"""


def _research_swarm_macro() -> Macro:
    return Macro(
        name="research_swarm",
        content=_RESEARCH_SWARM_CONTENT,
        inputs=[
            InputArg(name="prompt", type=InputType.TEXT),
            InputArg(name="image", type=InputType.BOOL, default=False),
            InputArg(name="linker", type=InputType.BOOL, default=False),
            InputArg(name="plan", type=InputType.BOOL, default=False),
        ],
        local_macros={
            "_queue": Macro(name="_queue", content="%q(1.5x, w=0.25)"),
        },
    )


def _bob_issue(
    bead_id: str = "sase-1yx.1",
    *,
    title: str = "Research widget latency",
    description: str = "Investigate cold-start latency in widget pipeline.",
    fields: dict[str, str] | None = None,
    issue_type: IssueType = IssueType.TASK,
    task_type: str = "bob",
) -> Issue:
    now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    return Issue(
        id=bead_id,
        title=title,
        status=Status.READY,
        issue_type=issue_type,
        task_type=task_type,
        task_type_fields=dict(fields or {"mode": "research"}),
        size=PhaseSize.MEDIUM,
        created_at=now,
        updated_at=now,
        created_by="bob",
        description=description,
    )


def _install_bob_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.task_types import hookimpl
    from sase.task_types.registry import (
        TASK_TYPE_ENTRY_POINT_GROUP,
        assemble_task_type_registry,
    )
    from tests.test_bead._task_close_fixture import _Dist, _EntryPoint, _entry_points_fn

    class _Plugin:
        @hookimpl
        def task_type_specs(self) -> tuple[dict[str, Any], ...]:
            return (
                {
                    "schema_version": 1,
                    "task_type": "bob",
                    "label": "Bob",
                    "summary": "Test Bob task type.",
                    "when_to_use": "Only in tests.",
                    "agent_creatable": False,
                    "close": {"require_evidence": True},
                    "fields": [
                        {
                            "name": "mode",
                            "type": "enum",
                            "required": True,
                            "role": ["data"],
                            "label": "Mode",
                            "help": "Dispatch mode.",
                            "values": ["direct", "plan", "research"],
                        },
                        {
                            "name": "research_linker",
                            "type": "string",
                            "required": False,
                            "role": ["data"],
                            "label": "Research linker",
                            "help": "Optional linker toggle.",
                        },
                    ],
                },
            )

    monkeypatch.setattr(
        "sase.task_types._project_config.load_config_layers", lambda: []
    )
    registry = assemble_task_type_registry(
        entry_points_fn=_entry_points_fn(
            [
                _EntryPoint(
                    "test-bob",
                    TASK_TYPE_ENTRY_POINT_GROUP,
                    _Plugin(),
                    dist=_Dist(name="sase-test-bob"),
                )
            ]
        )
    )
    import sase.task_types as task_types_pkg
    import sase.task_types.fields as fields_mod
    import sase.task_types.registry as registry_mod

    monkeypatch.setattr(fields_mod, "get_task_type_registry", lambda: registry)
    monkeypatch.setattr(registry_mod, "get_task_type_registry", lambda: registry)
    monkeypatch.setattr(task_types_pkg, "get_task_type_registry", lambda: registry)


@pytest.fixture(autouse=True)
def _research_task_vcs_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.bead.cli_work_task.resolve_task_vcs_launch_context",
        lambda: VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )


def test_is_research_task_predicate() -> None:
    assert is_research_task(_bob_issue()) is True
    assert is_research_task(_bob_issue(fields={"mode": "plan"})) is False
    assert is_research_task(_bob_issue(fields={"mode": "direct"})) is False
    assert is_research_task(_bob_issue(task_type="bug")) is False
    assert is_research_task(_bob_issue(issue_type=IssueType.PHASE)) is False


def test_build_research_task_prompt_default_contract() -> None:
    issue = _bob_issue("sase-1yx.1")
    plan = build_research_task_prompt_plan(
        issue,
        vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
        research_swarm_macro=_research_swarm_macro(),
    )

    assert plan.clan == "research.sase-1yx_1"
    assert plan.lead_name == "research.sase-1yx_1.final"
    assert plan.linker_name is None
    assert plan.segment_names == (
        "research.sase-1yx_1.cdx",
        "research.sase-1yx_1.cld",
        "research.sase-1yx_1.final",
    )
    assert "research.{@1}" not in plan.query
    assert len(plan.query.split("\n---\n")) == 3

    for seg, expected_name in zip(plan.segments, plan.segment_names, strict=True):
        assert seg.splitlines()[0] == "+sase"
        directives = iter_explicit_launch_name_directives(seg)
        assert len(directives) == 1
        assert directives[0].name == expected_name
        assert directives[0].force_reuse is True

    cdx_seg, cld_seg, final_seg = plan.segments
    assert "%id(!cdx, clan=research.sase-1yx_1)" in cdx_seg
    assert "%id(!cld, clan=research.sase-1yx_1)" in cld_seg
    assert "bead=" not in cdx_seg
    assert "bead=" not in cld_seg
    assert "%clan" not in cdx_seg
    assert "%clan" not in cld_seg

    assert "%clan(research.sase-1yx_1, tribe=research" in final_seg
    assert "%id(!research.sase-1yx_1.final, bead=sase-1yx.1)" in final_seg
    assert "clan=research.sase-1yx_1)" not in final_seg

    # Explicit research_linker="false" and title-only issue match the default path.
    explicit_false_plan = build_research_task_prompt_plan(
        _bob_issue(
            "sase-1yx.2",
            title="Title only brief",
            description="",
            fields={"mode": "research", "research_linker": "false"},
        ),
        vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
        research_swarm_macro=_research_swarm_macro(),
    )
    assert explicit_false_plan.linker_name is None
    assert "Title only brief" in explicit_false_plan.segments[-1]
    assert "sase artifact create" in explicit_false_plan.segments[-1]

    for seg, expected_name in zip(plan.segments, plan.segment_names, strict=True):
        _cleaned, parsed = extract_prompt_directives(seg)
        assert parsed.name == expected_name
        assert parsed.name_force_reuse is True
        assert parsed.clan == "research.sase-1yx_1"
        if expected_name == plan.lead_name:
            assert parsed.clan_declared is True
            assert parsed.bead_id == "sase-1yx.1"
        else:
            assert parsed.clan_declared is False
            assert parsed.bead_id is None
    # Default path (linker=false, plan=false) injects mandatory artifact registration.
    assert "sase artifact create" in final_seg
    assert "research:<YYYYMM>/<name>/<name>.md" in final_seg
    assert "sase bead return sase-1yx.1 -o done" in final_seg
    assert "sase bead close sase-1yx.1" in final_seg

    envs = research_task_work_segment_env(
        "sase-1yx.1",
        plan.segment_names,
        lead_name=plan.lead_name,
    )
    assert len(envs) == 3
    assert SASE_BEAD_ID_ENV not in envs[0]
    assert SASE_BEAD_ID_ENV not in envs[1]
    assert envs[2][SASE_BEAD_ID_ENV] == "sase-1yx.1"
    assert "SASE_COMMIT_EXPECTATION" not in envs[2]


def test_build_research_task_prompt_linker_and_vault_hazards() -> None:
    issue = _bob_issue(
        "sase-9a.2.3",
        title="Check [[weird]] ]] brackets\nand quotes",
        description=(
            "Vault text {{ 1 / 0 }} #unknown_macro %wait(bad)\n"
            "```\n"
            "unclosed fence\n"
            "---\n"
            "more lines with ]]) inside"
        ),
        fields={"mode": "research", "research_linker": "true"},
    )
    plan = build_research_task_prompt_plan(
        issue,
        vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="customproj"),
        research_swarm_macro=_research_swarm_macro(),
        feedback="Check ]]) also in feedback",
    )

    assert plan.clan == "research.sase-9a_2_3"
    assert plan.lead_name == "research.sase-9a_2_3.final"
    assert plan.linker_name == "research.sase-9a_2_3.linker"
    assert plan.segment_names == (
        "research.sase-9a_2_3.cdx",
        "research.sase-9a_2_3.cld",
        "research.sase-9a_2_3.final",
        "research.sase-9a_2_3.linker",
    )
    assert len(plan.query.split("\n---\n")) == 4
    assert force_reuse_owner_names(plan.query.split("\n---\n")) == list(
        plan.segment_names
    )

    for seg in plan.segments:
        assert seg.splitlines()[0] == "#git:customproj"
        assert len(iter_explicit_launch_name_directives(seg)) == 1
        _cleaned, parsed = extract_prompt_directives(seg)
        assert parsed.clan == "research.sase-9a_2_3"
        assert parsed.name_force_reuse is True
        if parsed.name == plan.lead_name:
            assert parsed.clan_declared is True
            assert parsed.bead_id == "sase-9a.2.3"
            assert parsed.clan_summary is not None
            assert "RESEARCH TASK sase-9a.2.3:" in parsed.clan_summary
        else:
            assert parsed.clan_declared is False
            assert parsed.bead_id is None

    final_seg, linker_seg = plan.segments[2], plan.segments[3]
    assert "%id(!research.sase-9a_2_3.final, bead=sase-9a.2.3)" in final_seg
    assert 'bead_action: "keep"' in final_seg
    assert "%id(!linker, clan=research.sase-9a_2_3)" in linker_seg
    assert "bead=" not in linker_seg
    assert "sase bead return sase-9a.2.3 -o done" in linker_seg
    assert "sase bead close sase-9a.2.3" in linker_seg


def test_build_research_task_prompt_rejects_top_level_feedback_separator() -> None:
    with pytest.raises(ValueError, match="top-level '---'"):
        build_research_task_prompt_plan(
            _bob_issue(),
            vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
            research_swarm_macro=_research_swarm_macro(),
            feedback="part 1\n---\npart 2",
        )


def test_missing_research_swarm_macro_raises_task_work_error(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_bob_registry(monkeypatch)
    with BeadProject(project_dir) as proj:
        task = proj.create(
            "Research missing macro",
            IssueType.TASK,
            task_type="bob",
            task_type_fields={"mode": "research"},
            size=PhaseSize.MEDIUM,
        )
        proj.update(task.id, status=Status.READY.value)
        task_id = task.id

    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda **_k: {})
    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError, match="research_swarm"):
            launch_task_bead_work(proj, task_id, dry_run=True, yes=False, no_push=True)


def test_launch_research_task_multisegment_preclaim_partial_and_rollback(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_bob_registry(monkeypatch)
    swarm_macro = _research_swarm_macro()
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda **_k: {"research_swarm": swarm_macro},
    )

    with BeadProject(project_dir) as proj:
        task = proj.create(
            "Research end-to-end",
            IssueType.TASK,
            task_type="bob",
            task_type_fields={"mode": "research", "research_linker": "true"},
            size=PhaseSize.MEDIUM,
            description="Investigate end-to-end swarm launch.",
        )
        proj.update(task.id, status=Status.READY.value)
        task_id = task.id

    slug = task_id.replace(".", "_")
    lead_name = f"research.{slug}.final"
    linker_name = f"research.{slug}.linker"
    cdx_name = f"research.{slug}.cdx"
    cld_name = f"research.{slug}.cld"

    # Dry run prints all 4 segments without checkpointing or spawning.
    dry_result = bead_cli.handle_bead_work(
        make_args(task_id, dry_run=True),
    )
    assert dry_result is None
    out = capsys.readouterr().out
    assert f"%id(!{lead_name}, bead={task_id})" in out
    assert f"%id(!linker, clan=research.{slug})" in out

    # Full launch preclaims lead_name, passes per-segment env, returns lead_name.
    launch_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_a, **_k: True,
    )

    class _NamedLaunchResult(FakeLaunchResult):
        def __init__(self, *, agent_name: str, workspace_num: int) -> None:
            super().__init__()
            self.agent_name = agent_name
            self.workspace_num = workspace_num

    def _fake_launch(query: str, **kwargs: Any) -> list[Any]:
        launch_calls.append({"query": query, **kwargs})
        names = sorted(kwargs["expected_names"])
        return [
            _NamedLaunchResult(agent_name=name, workspace_num=9)
            if name == lead_name
            else _NamedLaunchResult(agent_name=name, workspace_num=5)
            for name in names
        ]

    monkeypatch.setattr("sase.bead.cli_work_task.launch_bead_work_agents", _fake_launch)

    with BeadProject(project_dir) as proj:
        res = launch_task_bead_work(
            proj, task_id, dry_run=False, yes=True, no_push=True
        )
        assert res.launched is True
        assert res.agent_name == lead_name
        assert res.workspace_num == 9
        assert proj.show(task_id).assignee == lead_name
        assert proj.show(task_id).status is Status.IN_PROGRESS

    assert len(launch_calls) == 1
    assert launch_calls[0]["expected_names"] == {
        cdx_name,
        cld_name,
        lead_name,
        linker_name,
    }
    assert len(launch_calls[0]["segment_extra_env"]) == 4
    assert launch_calls[0]["segment_extra_env"][2][SASE_BEAD_ID_ENV] == task_id
    assert SASE_BEAD_ID_ENV not in launch_calls[0]["segment_extra_env"][3]

    # Partial subset relaunch: mark cdx live (unbound researcher meta) so only cld, final, linker relaunch.
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(fake_home, cdx_name, bead_id=None, done=False)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    launch_calls.clear()

    with BeadProject(project_dir) as proj:
        res2 = launch_task_bead_work(
            proj, task_id, dry_run=False, yes=True, no_push=True
        )
        assert res2.launched is True
        assert res2.agent_name == lead_name

    assert launch_calls[0]["expected_names"] == {cld_name, lead_name, linker_name}
    assert len(launch_calls[0]["query"].split("\n---\n")) == 3
    assert len(launch_calls[0]["segment_extra_env"]) == 3

    # Mismatched launch count rolls back preclaim cleanly.
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
        lambda *_a, **_k: [FakeLaunchResult()],
    )
    rollbacks: list[str] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_task.rollback_task_work_launch",
        lambda _p, tid, **_k: rollbacks.append(tid),
    )
    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError, match="expected 3 task agent"):
            launch_task_bead_work(proj, task_id, dry_run=False, yes=True, no_push=True)
    assert rollbacks == [task_id]
