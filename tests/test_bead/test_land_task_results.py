"""What the built-in land agent gets for each kind of result, with a stub model."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path
import re
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from sase.agent import macro_swarm
from sase.axe.run_agent_exec import _build_wait_namespace
from sase.axe.run_agent_phases import resolve_wait_context
from sase.bead.task_swarm_plan import plan_task_swarm
from sase.bead.work_task_swarm import compile_task_swarm
from sase.llm_provider._invoke import invoke_agent
from sase.llm_provider.commit_finalizer_baseline import capture_dirty_baseline
from sase.llm_provider.types import InvokeResult
from sase.macro import loader, processor
from sase.macro.runtime_context import bind_runtime_template_vars
from tests._agent_names_fixtures import make_agent
from tests.finalizers_live_e2e_test_helpers import (
    attach_bare_remote,
    init_live_repo,
    isolate_host_config,
    load_result,
    prepare_live_env,
    run_git,
    submit_from_context,
)
from tests.test_bead._work_sase_swarm_helpers import swarm_task, swarm_vcs
from tests.test_bead.work_sase_block_helpers import (
    install_pinned_compiler_catalogs,
    sample_prompts,
    to_macro,
)

TASK = "sase-7.2"
MEMBERS = ("opus", "sonnet")
Act = Callable[[str], None]


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_host_config(monkeypatch, tmp_path)
    install_pinned_compiler_catalogs(monkeypatch)
    macros = {name: to_macro(wf) for name, wf in sample_prompts().items()}
    for module in (loader, macro_swarm, processor):
        monkeypatch.setattr(module, "get_all_macros", lambda project=None: macros)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    # The commit runs in a subprocess, which looks up who owns the machine.
    (tmp_path / ".sase").mkdir()
    (tmp_path / ".sase" / "machine_name").write_text("test\n")
    config = tmp_path / ".config" / "sase"
    config.mkdir(parents=True)
    (config / "sase_test.yml").write_text(
        "id:\n  username: alice\n  machine_name: test\n"
    )


def _land_prompt() -> str:
    """Return the land agent's launch prompt, without its workspace line."""
    issue = swarm_task("%{%m:opus | %m:sonnet} Fix the cache.")
    plan = plan_task_swarm(
        issue.task_type_fields["sase_block"], bead_id=TASK, project="sase"
    )
    assert plan is not None
    compiled = compile_task_swarm(
        issue, plan, project="sase", vcs_context=swarm_vcs(), feedback=None
    )
    assert compiled.segment_names[-1] == f"{TASK}.land"
    return compiled.segments[-1].split("\n", 1)[1]


def _member(home: Path, order: int, name: str, **meta: Any) -> Path:
    """Record one finished member with its reply."""
    reply = home / f"{name}.md"
    reply.write_text(f"## Response\n\n{name} says {order}\n")
    return make_agent(
        home,
        "proj",
        f"202605060101{order:02}",
        f"{TASK}.{name}",
        done=True,
        outcome="completed",
        response_path=str(reply),
        extra_meta={"launch_submitted_at": "2026-05-06T01:00:00.000000Z", **meta},
    )


def _run_land_agent(
    home: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, act: Act | None = None
) -> str:
    """Render the prompt as the runner does and run it with a stub model."""
    artifacts = home / "land-artifacts"
    prepare_live_env(monkeypatch, artifacts, repo)
    capture_dirty_baseline(str(repo), str(artifacts))
    seen: list[str] = []

    def answer(prompt: str, *_args: Any, **_kwargs: Any) -> InvokeResult:
        seen.append(prompt)
        if act is not None:
            act(prompt)
        return InvokeResult(content="done")

    provider = MagicMock()
    provider.invoke.side_effect = answer
    provider.resolve_model_name.return_value = "model"
    monkeypatch.setattr(
        "sase.llm_provider._invoke.get_provider", lambda *_args, **_kwargs: provider
    )
    context = resolve_wait_context([f"{TASK}.{name}" for name in MEMBERS])
    namespace = _build_wait_namespace(
        Mock(wait_context=context, artifacts_dir=str(artifacts))
    )
    with bind_runtime_template_vars({"wait": namespace, "bead_id": TASK}):
        invoke_agent(
            _land_prompt(),
            agent_type="test",
            suppress_output=True,
            artifacts_dir=str(artifacts),
        )
    [prompt] = seen
    assert "#bd/land_task" not in prompt and "{{" not in prompt
    assert f"You are the land agent for task bead {TASK}." in prompt
    return prompt


def _results(prompt: str) -> list[dict[str, Any]]:
    listed = re.search(r"\(quoted data\):\s(.*?)\n\nYou own", prompt, flags=re.DOTALL)
    assert listed is not None
    # The prompt formatter may wrap the list at its spaces.
    results: list[dict[str, Any]] = json.loads(listed[1].replace("\n", " "))
    assert [result["name"] for result in results] == [
        f"{TASK}.{name}" for name in MEMBERS
    ]
    return results


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = init_live_repo(tmp_path / "repo")
    attach_bare_remote(path, tmp_path / "repo.git")
    return path


def test_diffs_end_in_one_commit_of_the_chosen_attempt(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for order, name in enumerate(MEMBERS, start=1):
        artifacts = _member(tmp_path, order, name)
        (repo / "README.md").write_text(f"fixed by {name}\n")
        patch = tmp_path / f"{name}.diff"
        patch.write_text(run_git(repo, "diff").stdout)
        run_git(repo, "checkout", "-q", "--", ".")
        row = {
            "method": "create_proposal",
            "repo_name": "main",
            "result": str(patch),
            "diff_path": str(patch),
            "diff_sha256": hashlib.sha256(patch.read_bytes()).hexdigest(),
        }
        (artifacts / "commit_results.json").write_text(json.dumps([row]))

    def act(prompt: str) -> None:
        [chosen] = _results(prompt)[1]["diffs"]
        assert (chosen["repo"], chosen["added"], chosen["removed"]) == ("main", 1, 1)
        run_git(repo, "apply", "--3way", chosen["path"])
        submit_from_context(tmp_path / "land-artifacts")

    prompt = _run_land_agent(tmp_path, repo, monkeypatch, act)

    assert "git apply --3way <path>" in prompt
    assert load_result(tmp_path / "land-artifacts")["status"] == "success"
    remote = tmp_path / "repo.git"
    assert run_git(remote, "rev-list", "--count", "main").stdout.strip() == "2"
    assert run_git(remote, "show", "main:README.md").stdout == "fixed by sonnet\n"
    assert not run_git(repo, "status", "--porcelain").stdout


def test_commits_are_listed_to_check_together(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for order, name in enumerate(MEMBERS, start=1):
        row = {
            "method": "create_commit",
            "repo_name": "main",
            "commit_sha": str(order) * 40,
            "message": f"fix: {name}",
        }
        path = _member(tmp_path, order, name) / "commit_results.json"
        path.write_text(json.dumps([row]))

    prompt = _run_land_agent(tmp_path, repo, monkeypatch)

    assert [result["commits"] for result in _results(prompt)] == [
        [{"repo": "main", "sha": str(order) * 40, "subject": f"fix: {name}"}]
        for order, name in enumerate(MEMBERS, start=1)
    ]
    assert "Check that the commits work together" in " ".join(prompt.split())


@pytest.mark.parametrize(
    ("kind", "instruction"),
    [
        ("markdown", "write one report that answers the task"),
        ("plan", "propose one plan with your `/sase_plan` skill"),
    ],
)
def test_reports_and_plan_drafts_become_one(
    tmp_path: Path,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    instruction: str,
) -> None:
    from sase.core.artifact_file_explicit import store_explicit_artifact_file

    for order, name in enumerate(MEMBERS, start=1):
        artifacts = _member(tmp_path, order, name)
        source = tmp_path / f"{name}-work.md"
        source.write_text(f"# From {name}\n")
        store_explicit_artifact_file(
            source_path=source, kind=kind, agent_artifacts_dir=artifacts
        )

    prompt = _run_land_agent(tmp_path, repo, monkeypatch)

    for result in _results(prompt):
        [artifact] = result["artifacts"]
        assert artifact["kind"] == kind
        assert result["plan_file"] == (artifact["path"] if kind == "plan" else "")
    assert instruction in " ".join(prompt.split())


def test_answers_alone_become_one_answer(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for order, name in enumerate(MEMBERS, start=1):
        _member(tmp_path, order, name)

    prompt = _run_land_agent(tmp_path, repo, monkeypatch)

    for result, name in zip(_results(prompt), MEMBERS, strict=True):
        assert name in Path(result["reply_path"]).read_text()
        assert not (result["diffs"] or result["commits"] or result["artifacts"])
    assert "give one answer, and say where the agents differed" in " ".join(
        prompt.split()
    )
