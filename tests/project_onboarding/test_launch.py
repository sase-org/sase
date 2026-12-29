"""Configured launch integration up to the real launcher's spawn boundary."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from sase import workspace_provider
from sase.ace.tui.actions.agent_workflow._ref_resolution import resolve_ref_from_prompt
from sase.agent.launch_cwd import (
    launch_agents_from_cwd,
    launch_planned_bead_work_agents,
)
from sase.agent.launch_guard import LaunchUnitInput
from sase.agent.launch_request import (
    LaunchRequestCreationResult,
    LaunchRequestError,
    create_launch_approval_request_from_prompt,
    dispatch_approved_launch_request,
)
from sase.agent.launch_slots import plan_launch_slots
from sase.config import core
from sase.core.paths import sase_projects_dir
from sase.project_onboarding.configured import load_configured_projects
from sase.project_tags import ProjectTagError
from sase.workspace_provider._hookspec import ResolvedRef
from tests._macro_swarm_helpers import xp
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests._stubbed_launch_helpers import macro_catalog

from ._apply_test_support import IDENTITY, KEY, REF, FakeGh, fake_gh, git

__all__ = ["fake_gh"]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGh) -> Path:
    from sase.agent.names import reset_name_registry_caches_for_tests

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    reset_name_registry_caches_for_tests()
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(core, "CONFIG_DIR", directory)
    path = directory / "sase.yml"
    path.write_text("projects: {fleet: {repo: gh:sase-org/bob, aliases: [net]}}\n")
    seed = fake_gh.home / "seed"
    (seed / "sase/sase.yml").write_text("is_sase_managed: true\n")
    git(seed, "commit", "-am", "managed")
    git(seed, "push")
    fake_gh.sase_managed = True
    return path


@pytest.fixture
def spawned(config: Path, monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGh) -> Mock:
    spawn = Mock(side_effect=spawn_result_with_planned_name)
    monkeypatch.setattr("sase.agent.launcher.spawn_agent_subprocess", spawn)
    monkeypatch.setattr(
        "sase.main.utils.ensure_project_file_and_get_workspace_num",
        lambda **_: (None, None, None),
    )
    monkeypatch.setattr("sase.history.prompt.add_or_update_prompt", Mock())
    monkeypatch.setattr("sase.history.prompt.record_failed_launch_prompt", Mock())
    monkeypatch.setattr(
        "sase.running_field.claim_next_axe_workspace", Mock(return_value=7)
    )
    monkeypatch.setattr(
        "sase.running_field.get_workspace_directory_for_num",
        lambda n, key: (f"/work/{key}/{n}", None),
    )

    def resolve(ref: str, workflow: str) -> ResolvedRef:
        if ref != KEY:
            return fake_gh.resolve(ref, workflow)
        spec = sase_projects_dir() / KEY / f"{KEY}.sase"
        assert spec.is_file()
        checkout = fake_gh.checkouts[IDENTITY]
        return ResolvedRef(str(spec), KEY, checkout, checkout)

    monkeypatch.setattr(workspace_provider, "resolve_ref", resolve)
    return spawn


@pytest.mark.parametrize(
    "ref", ["+fleet", "+NET", f"#gh:{KEY}", "#gh:fleet", "#gh:net", f"#gh:{REF}"]
)
def test_first_use_and_offline_repeat(
    ref: str,
    spawned: Mock,
    fake_gh: FakeGh,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompt = f"{ref} do this work"
    assert plan_launch_slots(prompt).workspaces == ("+fleet",)
    assert not fake_gh.resolve_calls
    first = launch_agents_from_cwd(prompt)
    messages = capsys.readouterr()
    assert "Setting up +fleet" in messages.err and "+fleet is ready" in messages.err
    assert not messages.out
    monkeypatch.setattr(
        workspace_provider, "probe_repo", lambda *_: pytest.fail("offline")
    )
    monkeypatch.setattr(
        "sase.project_onboarding.setup_configured_project",
        lambda *_a, **_kw: pytest.fail("already ready"),
    )
    again = launch_agents_from_cwd(prompt)
    assert not capsys.readouterr().err
    assert fake_gh.resolve_calls == [REF]
    assert spawned.call_count == 2
    for result in first + again:
        assert result.project_name == KEY
        assert result.workspace_dir == f"/work/{KEY}/7"
    assert all(c.kwargs["vcs_ref"] == ("gh", KEY) for c in spawned.call_args_list)


@pytest.mark.parametrize(
    "prompt",
    [
        "%{a=+net|b=+fleet} work",
        "%alt(+net, +fleet) work",
        "%r:2 +fleet work",
        "#where do this\n---\n#where do that",
        "#variants work",
        "%{a=#where|b=#gh:fleet} work",
    ],
)
def test_expanded_workspaces_are_prepared_once(
    prompt: str, spawned: Mock, fake_gh: FakeGh
) -> None:
    with macro_catalog(
        xp("where", "#gh:fleet"), xp("variants", "%{#gh:fleet | #gh:net}")
    ):
        launches = launch_agents_from_cwd(prompt)
    assert len(launches) == 2
    assert fake_gh.resolve_calls == [REF]
    assert all(r.project_name == KEY for r in launches)
    assert all("#git:home" not in c.kwargs["prompt"] for c in spawned.call_args_list)


def test_supplied_units(spawned: Mock) -> None:
    launch_agents_from_cwd("original", launch_units=[LaunchUnitInput("+fleet start")])
    assert spawned.call_args.kwargs["project_name"] == KEY


@pytest.mark.parametrize(
    "status", ["unavailable", "not_found", "unmanaged", "resolver", "wrong_key"]
)
def test_last_project_stops_batch(
    status: str,
    spawned: Mock,
    fake_gh: FakeGh,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase import running_field
    from sase.history import prompt

    if status == "unmanaged":
        fake_gh.sase_managed = False
    elif status in {"resolver", "wrong_key"}:

        def resolve(ref: str, workflow: str) -> ResolvedRef:
            if ref != KEY:
                return fake_gh.resolve(ref, workflow)
            if status == "resolver":
                raise RuntimeError("lost provider")
            return ResolvedRef("wrong", "home", "wrong", "wrong")

        monkeypatch.setattr(workspace_provider, "resolve_ref", resolve)
    else:
        fake_gh.probe_status = status  # type: ignore[assignment]
    with pytest.raises(ProjectTagError, match="Nothing was launched"):
        launch_agents_from_cwd("first\n---\n#gh:fleet last")
    spawned.assert_not_called()
    assert isinstance(running_field.claim_next_axe_workspace, Mock)
    running_field.claim_next_axe_workspace.assert_not_called()
    assert isinstance(prompt.record_failed_launch_prompt, Mock)
    prompt.record_failed_launch_prompt.assert_called_once()


def test_resolver_cannot_create_project(config: Path, fake_gh: FakeGh) -> None:
    with pytest.raises(ProjectTagError, match="not set up"):
        resolve_ref_from_prompt("#gh:fleet work", "gh", skip_workspace=True)
    assert not fake_gh.resolve_calls


@pytest.mark.parametrize("typed", [True, False])
def test_review_is_offline_and_rejects_changed_config(
    typed: bool,
    spawned: Mock,
    config: Path,
    fake_gh: FakeGh,
) -> None:
    prompt = '+net %proc("ls")' if typed else "+net inspect"
    request = create_launch_approval_request_from_prompt(prompt, reason="inspect")
    assert isinstance(request, LaunchRequestCreationResult)
    assert "+fleet (gh:sase-org/bob)" in request.preview_path.read_text()
    assert load_configured_projects()[0].status == "not_set_up"
    config.write_text("projects: {fleet: {repo: gh:other/repo, aliases: [net]}}\n")
    with pytest.raises(LaunchRequestError, match="new review"):
        dispatch_approved_launch_request(request.response_dir)
    assert not fake_gh.resolve_calls
    spawned.assert_not_called()


def test_bead_segments_preflight_before_reservations(
    spawned: Mock, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    reserve = Mock()
    monkeypatch.setattr(
        "sase.agent.launch_cwd_bead_work._reserve_planned_bead_work_launch", reserve
    )
    fake_gh.probe_status = "unavailable"
    with pytest.raises(ProjectTagError, match="Nothing was launched"):
        launch_planned_bead_work_agents(
            segments=["#gh:else %id:first work", "#gh:fleet %id:last work"],
            segment_extra_env=[None, None],
            expected_names=["first", "last"],
            project_name=KEY,
        )
    reserve.assert_not_called()
    spawned.assert_not_called()


def test_inline_expansion_is_shared_with_execution(
    spawned: Mock, tmp_path: Path
) -> None:
    path = tmp_path / "calls"
    with macro_catalog(xp("place", f"$(echo once >> {path}) #gh:fleet")):
        assert plan_launch_slots("#place work").workspaces == ("+fleet",)
        assert not path.exists()
        launch_agents_from_cwd("#place work")
    assert path.read_text().splitlines() == ["once"]
    assert spawned.call_args.kwargs["project_name"] == KEY
    assert "#place" not in spawned.call_args.kwargs["prompt"]


def test_local_macro(spawned: Mock) -> None:
    prompt = "---\nmacros:\n  _place: '#gh:net'\n---\n#_place work"
    assert plan_launch_slots(prompt).workspaces == ("+fleet",)
    launch_agents_from_cwd(prompt)
    assert spawned.call_args.kwargs["project_name"] == KEY


def test_unrelated_targets_and_literals(config: Path, fake_gh: FakeGh) -> None:
    from sase.agent.launch_configured import prompt_projects

    inputs = [
        "#gh:another/bob work",
        "#gh:fleet_patch work",
        "#gh:@fleet work",
        "#git:fleet work",
        "explain `#gh:fleet`",
        "example\n```\n#gh:fleet\n```",
        "%macros_enabled:false\n#gh:fleet\n%macros_enabled:true",
    ]
    assert not list(prompt_projects(inputs))
    assert resolve_ref_from_prompt(inputs[-1], "gh") is None
    assert not fake_gh.resolve_calls


def test_disabled_project_never_reenabled(spawned: Mock, fake_gh: FakeGh) -> None:
    from sase.main.project_handler_lifecycle import (
        set_project_state_locked,
        get_project_record,
    )
    from sase.agent.launch_projects import enable_known_project_for_launch_ref

    launch_agents_from_cwd("+net start")
    spawned.reset_mock()
    set_project_state_locked(KEY, "disabled")
    for ref in ("+net", "#gh:fleet", f"#gh:{REF}", f"#gh:{KEY}"):
        with pytest.raises(ProjectTagError, match="disabled"):
            launch_agents_from_cwd(f"{ref} start")
    with pytest.raises(ProjectTagError, match="disabled"):
        enable_known_project_for_launch_ref(KEY)
    assert get_project_record(KEY).state == "disabled"
    spawned.assert_not_called()


@pytest.mark.parametrize(
    "prompt", ["+fleet +other work", "+fleet work\n---\n+other last"]
)
def test_partial_setup_is_kept_without_spawning(
    prompt: str,
    spawned: Mock,
    config: Path,
    fake_gh: FakeGh,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config.write_text("projects: {fleet: gh:sase-org/bob, other: gh:sase-org/other}\n")

    def probe(workflow: str, ref: str) -> Any:
        fake_gh.probe_status = "not_found" if ref != REF else "found"
        return fake_gh.probe(workflow, ref)

    monkeypatch.setattr(workspace_provider, "probe_repo", probe)
    with pytest.raises(ProjectTagError, match="not found"):
        launch_agents_from_cwd(prompt)
    assert [p.status for p in load_configured_projects()] == ["ready", "not_set_up"]
    assert fake_gh.resolve_calls == [REF]
    spawned.assert_not_called()


def test_batch_validates_before_first_setup(
    spawned: Mock, config: Path, fake_gh: FakeGh
) -> None:
    config.write_text("projects: {fleet: gh:sase-org/bob, other: gh:sase-org/other}\n")
    spec = sase_projects_dir() / "existing" / "existing.sase"
    spec.parent.mkdir(parents=True)
    spec.write_text("PROJECT_NAME: other\n")
    with pytest.raises(ProjectTagError, match="other"):
        launch_agents_from_cwd("#gh:fleet first\n---\n#gh:other second")
    assert not fake_gh.resolve_calls
    spawned.assert_not_called()


def test_typed_failure_before_conditions_or_holds(
    spawned: Mock,
    fake_gh: FakeGh,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sase.agent.launch_admission import dispatch_typed_launch_request
    from sase.agent.launch_request_planning import prepare_typed_launch_plan

    fake_gh.probe_status = "unavailable"
    holds = Mock()
    monkeypatch.setattr("sase.agent.launch_admission.pre_arm_typed_plan_holds", holds)
    evaluate = Mock()
    launch_proc = Mock()
    plan = prepare_typed_launch_plan(
        '%if::\n```bash\ntrue\n```\n#gh:initial start\n---\n#gh:net %proc("ls")',
        selected_project="initial",
    )
    with pytest.raises(LaunchRequestError, match="Nothing was launched"):
        dispatch_typed_launch_request(
            tmp_path / "bundle",
            {"typed_plan": plan, "request_id": "test"},
            condition_evaluator=evaluate,
            proc_dispatcher=launch_proc,
        )
    holds.assert_not_called()
    evaluate.assert_not_called()
    launch_proc.assert_not_called()
    spawned.assert_not_called()


@pytest.mark.parametrize("approved", [False, True])
def test_typed_project_ready_before_condition(
    approved: bool, spawned: Mock, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.direct_typed_launch import dispatch_direct_typed_launch
    from sase.agent.launch_request import read_launch_request

    prompt = "%if::\n```bash\ntrue\n```\n+net do work"
    seen = []

    def evaluate(
        self: Any, unit: Any, waits: Any, context: dict[str, Any]
    ) -> tuple[str, None]:
        seen.append((context["selected_project"], load_configured_projects()[0].status))
        return "eligible", None

    monkeypatch.setattr(
        "sase.agent.launch_admission_engine.AdmissionEngine._evaluate_condition",
        evaluate,
    )
    monkeypatch.setattr(
        "sase.agent.launch_admission_engine.AdmissionEngine._uses_condition_workspace",
        lambda *_: False,
    )
    if approved:
        request = create_launch_approval_request_from_prompt(prompt, reason="work")
        assert isinstance(request, LaunchRequestCreationResult)
        assert not fake_gh.resolve_calls
        bundle = request.response_dir
        result = dispatch_approved_launch_request(bundle)
    else:
        dispatched = dispatch_direct_typed_launch(prompt, source_surface="cli")
        assert dispatched is not None
        result, bundle = dispatched
    assert result.plan_digest == read_launch_request(bundle)["plan_digest"]
    assert seen == [(KEY, "ready")]
    assert spawned.call_args.kwargs["project_name"] == KEY
    assert fake_gh.resolve_calls == [REF]


def test_remote_only_sets_up_on_receiver(
    spawned: Mock,
    fake_gh: FakeGh,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    dispatch = Mock(
        return_value=SimpleNamespace(
            message="settled", payload={"dispatch": {"state": "settled"}}
        )
    )
    monkeypatch.setattr("sase.dispatch.launch.maybe_dispatch_launch", dispatch)
    request = create_launch_approval_request_from_prompt(
        "%dispatch:apollo +net inspect", reason="inspect"
    )
    assert isinstance(request, LaunchRequestCreationResult)
    dispatch_approved_launch_request(request.response_dir)
    assert not fake_gh.resolve_calls
    spawned.assert_not_called()
    assert dispatch.call_args.kwargs["payload"]["project"] == KEY
    forwarded = dispatch.call_args.args[0].replace("%dispatch:apollo", "")
    result = launch_agents_from_cwd(forwarded, origin="generated")
    assert result[0].project_name == KEY
    assert fake_gh.resolve_calls == [REF]


def test_bead_work_resolves_configured_workspace(
    spawned: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.agent.names.mutate_registered_name_reservations", Mock())
    launches = launch_planned_bead_work_agents(
        segments=["#gh:fleet %id:first inspect", "#gh:net %id:last inspect"],
        segment_extra_env=[None, None],
        expected_names=["first", "last"],
        project_name=KEY,
    )
    assert [(r.project_name, r.workspace_dir) for r in launches] == [
        (KEY, f"/work/{KEY}/7"),
        (KEY, f"/work/{KEY}/7"),
    ]


@pytest.mark.parametrize("ref", ["+net", f"#gh:{KEY}"])
def test_run_from_cli(ref: str, spawned: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from sase.main.query_handler._launch import _launch_query

    monkeypatch.setattr(
        "sase.ops.cli.load_request", lambda _: SimpleNamespace(payload={})
    )
    monkeypatch.setattr("sase.ops.commands.run.emit_run_launch_result", Mock())
    with pytest.raises(SystemExit) as exit_info:
        _launch_query(f"{ref} inspect", release_swap_lock=Mock())
    assert exit_info.value.code == 0
    assert spawned.call_args.kwargs["project_name"] == KEY
    assert spawned.call_args.kwargs["workspace_dir"] == f"/work/{KEY}/7"


def test_approval_uses_reviewed_macro(spawned: Mock, fake_gh: FakeGh) -> None:
    with macro_catalog(xp("place", "#gh:net")):
        request = create_launch_approval_request_from_prompt(
            "#place work", reason="work"
        )
    assert isinstance(request, LaunchRequestCreationResult)
    assert not fake_gh.resolve_calls
    with macro_catalog(xp("place", "#git:home")):
        dispatch_approved_launch_request(request.response_dir)
    assert spawned.call_args.kwargs["project_name"] == KEY
    assert fake_gh.resolve_calls == [REF]


def test_remote_approval_rejects_changed_alias(
    spawned: Mock, config: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispatch = Mock()
    monkeypatch.setattr("sase.dispatch.launch.maybe_dispatch_launch", dispatch)
    request = create_launch_approval_request_from_prompt(
        "%dispatch:apollo +net inspect", reason="inspect"
    )
    assert isinstance(request, LaunchRequestCreationResult)
    assert "+fleet (gh:sase-org/bob)" in request.preview_path.read_text()
    config.write_text("projects: {fleet: gh:sase-org/bob, net: gh:other/repo}\n")
    with pytest.raises(LaunchRequestError, match="new review"):
        dispatch_approved_launch_request(request.response_dir)
    assert not fake_gh.resolve_calls
    dispatch.assert_not_called()


def test_update_registers_new_alias_without_cloning(
    config: Path, spawned: Mock, fake_gh: FakeGh
) -> None:
    launch_agents_from_cwd("+fleet inspect")
    config.write_text(
        "projects: {gateway: {repo: gh:sase-org/bob, aliases: [route]}}\n"
    )
    assert load_configured_projects()[0].status == "update"
    result = launch_agents_from_cwd("+route inspect")
    assert load_configured_projects()[0].status == "ready"
    assert fake_gh.resolve_calls == [REF]
    assert result[0].project_name == KEY
    assert result[0].workspace_dir == f"/work/{KEY}/7"
