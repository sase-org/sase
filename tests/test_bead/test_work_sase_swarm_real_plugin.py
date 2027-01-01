"""Launch the shipped ``#research_swarm`` plugin through ``sase bead work``.

Skipped unless ``sase-research-artifacts`` is installed with a bead-aware
``task_dispatch`` declaration. The launcher is captured, never spawned.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from sase.agent.multi_prompt import split_segments_protecting_fences
from sase.bead.cli_work_task import launch_task_bead_work
from sase.bead.model import IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work_types import SASE_BEAD_ID_ENV, VCSLaunchContext
from sase.macro.directives import extract_prompt_directives
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
from tests.test_bead.cli_work_helpers import FakeLaunchResult


#: The input description of the first plugin whose planner owns the bead.
_PLANNER_OWNED = "it is the planner"
#: The input description of the first plugin that names a swarm after its bead.
_NAMED_AFTER_BEAD = "named under the bead's own ID"


def _real_swarm() -> Any:
    from sase.macro.loader import get_all_macros

    macro = get_all_macros().get("research_swarm")
    if macro is None or macro.task_dispatch is None:
        pytest.skip("installed sase-research-artifacts has no task_dispatch swarm")
    if not any(arg.name == "bead_id" for arg in macro.inputs):
        pytest.skip("installed research_swarm predates bead-bound delivery")
    return macro


@pytest.fixture(autouse=True)
def _pinned_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.core.rust import require_rust_binding

    try:
        require_rust_binding("analyze_sase_block")
    except Exception as exc:  # noqa: BLE001 - any failure means an old core.
        pytest.skip(f"core lacks analyze_sase_block: {exc}")
    _real_swarm()
    # The plugin's `@image`/`@audio` aliases come from its packaged config,
    # which the isolated host test config does not load.
    from sase.llm_provider import config as llm_config

    builtin_aliases = llm_config.model_alias_names
    monkeypatch.setattr(
        "sase.llm_provider.config.model_alias_names",
        lambda *args, **kwargs: {*builtin_aliases(*args, **kwargs), "image", "audio"},
    )
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget(
                key="sase",
                name="sase",
                aliases=(),
                workflow_type="git",
                state="enabled",
                workspace_dir="sase",
            ),
        )
    )
    monkeypatch.setattr(
        "sase.project_tags.catalog.load_project_tag_catalog", lambda: catalog
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: True,
    )


class _Named(FakeLaunchResult):
    def __init__(self, agent_name: str) -> None:
        super().__init__()
        self.agent_name = agent_name


def _bead_id_description() -> str:
    """What the installed macro says about ``bead_id``.

    Checks for an older plugin read this, never the launch under test: a wrong
    owner or clan name there must fail, not skip or pass as the older contract.
    """
    bead_input = next(arg for arg in _real_swarm().inputs if arg.name == "bead_id")
    return " ".join((bead_input.description or "").split())


def _require_planner_owned_bead() -> None:
    """Skip only for a plugin that documents the older lead-owned contract."""
    if _PLANNER_OWNED not in _bead_id_description():
        pytest.skip("installed research_swarm predates planner-owned beads")


def _expected_clan(task_id: str) -> str:
    """The bead ID, or the prefixed name that an older plugin documents."""
    if _NAMED_AFTER_BEAD in _bead_id_description():
        return task_id
    return f"research.{task_id.replace('.', '_')}"


def _without_force_reuse(text: str) -> str:
    return re.sub(r"%id\(!", "%id(", text)


def test_real_plugin_swarm_compiles_the_declared_clan_and_matches_launch(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _require_planner_owned_bead()
    with BeadProject(project_dir) as proj:
        task = proj.create(
            "Compare options",
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.MEDIUM,
            description="Compare cold-start options.\n---\n$(echo literal)",
            task_type_fields={
                "sase_block": "#research_swarm(image=true, plan=true):: Frame text"
            },
        )
        proj.update(task.id, status=Status.READY.value)
        task_id = task.id
    clan = _expected_clan(task_id)
    owner = f"{clan}.plan"

    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, task_id, dry_run=True, yes=True, no_push=True)
    dry_query = capsys.readouterr().out.split("--- Task prompt (dry run) ---\n", 1)[1]

    calls: list[dict[str, Any]] = []

    def _fake_launch(query: str, **kwargs: Any) -> list[Any]:
        calls.append({"query": query, **kwargs})
        return [_Named(name) for name in sorted(kwargs["expected_names"])]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _fake_launch
    )
    with BeadProject(project_dir) as proj:
        result = launch_task_bead_work(
            proj, task_id, dry_run=False, yes=True, no_push=True
        )
        assert result.launched and result.agent_name == owner
        assert proj.show(task_id).assignee == owner
    [call] = calls

    dry_segments = split_segments_protecting_fences(_without_force_reuse(dry_query))
    live_segments = split_segments_protecting_fences(
        _without_force_reuse(call["query"])
    )
    assert dry_segments == live_segments

    names = []
    for segment in live_segments:
        _, parsed = extract_prompt_directives(segment, strip_disabled_markers=False)
        names.append(parsed.name)
        assert parsed.clan == clan
        assert parsed.clan_declared is (parsed.name == owner)
        assert (parsed.clan_summary_script is not None) is parsed.clan_declared
        if parsed.clan_declared:
            assert parsed.clan_summary is None
            assert parsed.clan_summary_script == f"sase_clan_summary_task {task_id}"
    assert owner in names
    assert f"{clan}.linker" in names and f"{clan}.final" in names
    assert call["expected_names"] == set(names)

    envs = call["segment_extra_env"]
    assert [SASE_BEAD_ID_ENV in env for env in envs].count(True) == 1
    assert envs[names.index(owner)][SASE_BEAD_ID_ENV] == task_id
    assert all("SASE_COMMIT_EXPECTATION" not in env for env in envs)
    joined = "\n".join(live_segments)
    assert "Frame text" in joined and "$(echo literal)" in joined
    assert joined.count(f"bead={task_id}") == 1


@pytest.mark.parametrize(
    "block",
    [
        "#research_swarm:: Compare, x ]] (y)\nmore lines\n\n",
        "#research_swarm:: Compare, x ]] (y)\nmore lines   ",
        "#research_swarm:: Compare, x ]] (y)\nmore lines\n\n  \n",
    ],
)
def test_real_plugin_carries_multiline_framing_and_ignores_trailing_whitespace(
    block: str,
) -> None:
    from sase.bead.model import Issue
    from sase.bead.work_sase_block import compile_sase_block_task_prompt

    issue = Issue(
        id="sase-7.2",
        title="Compare options",
        description="Compare cold-start options.",
        status=Status.OPEN,
        issue_type=IssueType.TASK,
        size=PhaseSize.MEDIUM,
        task_type="bob",
        task_type_fields={"sase_block": block},
    )
    compiled = compile_sase_block_task_prompt(
        issue, vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase")
    )
    plan = compiled.swarm_plan
    assert plan is not None
    framing = "Compare, x ]] (y)\nmore lines"
    assert f"{framing}\n\nTask brief from bead sase-7.2" in "\n".join(plan.segments)
