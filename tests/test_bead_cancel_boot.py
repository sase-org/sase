"""A cancel between an automatic launch and its runner's boot still counts."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.bead_cancel import BeadCanceledError, CanceledBead
from sase.agent.escalation_ledger import episode_key_for, incident_by_id
from sase.agent.launch_admission_runtime import make_approved_agent_dispatcher
from sase.agent.launch_bead import (
    LAUNCH_BEAD_CLOSE_EVENT_FIELD,
    LAUNCH_BEAD_ID_FIELD,
    launch_bead_env,
    launch_bead_fields_from_env,
)
from sase.agent.strand_escalation_launch import (
    launch_strand_escalation,
    reserve_strand_escalation_incident,
)
from sase.bead.changes.origin import bead_event_origin
from sase.main.query_handler import _launch as sase_run
from tests._axe_run_agent_runner_retry_helpers import (
    AGENT_INFO,
    BOOTSTRAP,
    LAUNCH,
    base_patches,
    exec_result,
    run_main,
)
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_queue_helpers import QueuedLaunch, bead_unit
from tests._launch_admission_helpers import agent_result


def boot(
    world: CancelWorld, tmp_path: Path, env: dict[str, str], bead_id: str
) -> dict[str, Any] | None:
    """Boot a runner whose prompt says ``%id(bead=…)``.

    Return its ``done.json`` if it ended before any work, or ``None`` if it ran.
    """
    # The runner takes the project's name from this directory.
    home = tmp_path / PROJECT
    home.mkdir()
    artifacts = world.turn()
    loop = MagicMock(return_value=exec_result(artifacts))

    def extract(*_args: Any, **_kwargs: Any) -> Any:
        # Like the real one, this keeps what the runner recorded first.
        meta = read_json(artifacts, "agent_meta.json")
        return AGENT_INFO._replace(bead_id=bead_id, meta=meta)

    patches = base_patches(artifacts)
    patches[f"{BOOTSTRAP}.extract_directives_and_write_meta"] = extract
    patches[f"{LAUNCH}._promote_bead_claim"] = MagicMock()
    patches[f"{LAUNCH}.run_execution_loop"] = loop
    run_main(patches, home, env=env)
    if loop.called:
        return None
    return read_json(artifacts, "done.json")


def admit(
    queue: QueuedLaunch, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, str]:
    """Dispatch the queue's only unit and return what its runner is given."""
    launched: list[dict[str, str]] = []

    def launch(_prompt: str, *, extra_env: dict[str, str], **_options: Any) -> Any:
        launched.append(extra_env)
        return [agent_result(tmp_path)]

    monkeypatch.setattr("sase.agent.launcher.launch_agents_from_cwd", launch)
    queue.admit(make_approved_agent_dispatcher(queue.request, admission_dir=queue.root))
    [env] = launched
    return env


def strand(bead_id: str, **options: Any) -> dict[str, Any]:
    return reserve_strand_escalation_incident(
        PROJECT,
        bead_id=bead_id,
        stranded_since=1.0,
        last_turn="agent-a",
        last_turn_artifact_dir=None,
        cause="kept",
        episode_key=episode_key_for(
            trigger="strand", project=PROJECT, bead_id=bead_id, stranded_since=1.0
        ),
        decision={
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
        },
        predecessor="agent-a",
        **options,
    )


@pytest.fixture(name="recover")
def recover_strand(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Return a function that launches an incident and gives its proc's env."""
    module = "sase.agent.strand_escalation_launch"
    monkeypatch.setattr(
        f"{module}._strand_launch_vcs_tag", lambda *_args: f"#git:{PROJECT}"
    )
    monkeypatch.setattr(
        "sase.macro.normalize_default_vcs_workflow", lambda prompt: prompt
    )
    monkeypatch.setattr(
        "sase.workspace_provider.lease.acquire_operational_lease",
        lambda *_args, **_kwargs: SimpleNamespace(checkout_dir=Path("/checkout")),
    )
    monkeypatch.setattr(
        "sase.workspace_provider.lease.submit_via_lease",
        lambda request, _lease: request,
    )

    def launch(incident: dict[str, Any], bead_id: str) -> dict[str, str]:
        request = launch_strand_escalation(
            PROJECT, bead_id, incident=incident, last_turn="agent-a", cause="kept"
        )
        return dict(request.env)

    return launch


def run_sase(
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    launch: Any,
) -> tuple[int, list[dict[str, Any]]]:
    """Run ``sase run`` with *env*; return its exit code and its results."""
    results: list[dict[str, Any]] = []
    with monkeypatch.context() as patched:
        patched.delenv("SASE_AGENT", raising=False)
        for name, value in env.items():
            patched.setenv(name, value)
        patched.setattr(sase_run, "defer_launch_for_code_swap", lambda _argv: None)
        patched.setattr(sase_run, "launch_agents_from_cwd", launch)
        patched.setattr(
            "sase.agent.prompt_inputs.missing_required_input_names", lambda _query: []
        )
        patched.setattr(
            "sase.macro.unresolved.scan_query_for_unresolved_references",
            lambda _query: (),
        )
        patched.setattr(
            "sase.ops.commands.run.emit_run_launch_result",
            lambda **result: results.append(result),
        )
        with pytest.raises(SystemExit) as exit_info:
            sase_run.launch_query("do work")
    return int(exit_info.value.code or 0), results


def passed_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str]
) -> dict[str, str]:
    """Return what ``sase run`` in *env* gives the runner it spawns."""
    spawned: list[dict[str, str]] = []

    def launch(_query: str, **options: Any) -> Any:
        spawned.append(options["extra_env"] or {})
        return [agent_result(tmp_path)]

    code, _ = run_sase(monkeypatch, env, launch)
    assert code == 0
    [extra_env] = spawned
    return extra_env


# --- Launch admission ------------------------------------------------------------


def test_a_cancel_after_the_dispatch_stops_the_runner_at_boot(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task, waits=()),))
    env = admit(queue, monkeypatch, tmp_path)
    # That the bead was open is a fact too, and the runner has to learn it.
    assert launch_bead_fields_from_env(env) == {LAUNCH_BEAD_ID_FIELD: task}
    world.cancel(task)

    done = boot(world, tmp_path, env, task)

    assert done is not None
    assert done["outcome"] == "stopped"
    assert f"bead {task} was canceled" in done["stop_reason"]


def test_a_person_may_launch_on_a_canceled_bead_again(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, phase, _ = world.epic()
    event = world.cancel(epic)
    queue = QueuedLaunch(tmp_path, (bead_unit("one", phase, waits=()),))

    env = admit(queue, monkeypatch, tmp_path)

    assert launch_bead_fields_from_env(env)[LAUNCH_BEAD_CLOSE_EVENT_FIELD] == event
    assert boot(world, tmp_path, env, phase) is None


def test_a_scheduled_jobs_unit_carries_its_bead_too(
    world: CancelWorld, tmp_path: Path
) -> None:
    from sase.axe._chop_typed_admission_dispatch import make_axe_chop_agent_dispatcher

    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task, waits=()),))
    launched: list[dict[str, str]] = []

    def launch(_prompt: str, *, extra_env: dict[str, str], **_options: Any) -> Any:
        launched.append(extra_env)
        return [agent_result(tmp_path)]

    dispatcher = make_axe_chop_agent_dispatcher(
        {
            "request_id": "req",
            "unit_dispatch_metadata": {
                "one": {"logical_id": "one", "workspace": f"git:{PROJECT}"}
            },
        },
        launch_agents_from_cwd_fn=launch,
        bundle_dir=queue.bundle,
    )
    assert dispatcher is not None
    queue.admit(dispatcher)

    [env] = launched
    assert launch_bead_fields_from_env(env) == {LAUNCH_BEAD_ID_FIELD: task}


# --- Strand recovery -------------------------------------------------------------


def test_a_cancel_during_an_automatic_recovery_stops_it_at_boot(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recover: Any
) -> None:
    task = world.task()
    with bead_event_origin("host"):
        incident = strand(task)
        # Even one that lands before the process is submitted is news.
        world.cancel(task)
        env = recover(incident, task)

    given = passed_on(monkeypatch, tmp_path, env)

    assert launch_bead_fields_from_env(given) == {LAUNCH_BEAD_ID_FIELD: task}
    done = boot(world, tmp_path, given, task)
    assert done is not None
    assert done["outcome"] == "stopped"


def test_a_recovery_that_a_person_asks_for_runs_after_the_cancel(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recover: Any
) -> None:
    epic, phase, _ = world.epic()
    event = world.cancel(epic)

    env = recover(strand(phase, deliberate=True), phase)

    given = passed_on(monkeypatch, tmp_path, env)
    assert launch_bead_fields_from_env(given)[LAUNCH_BEAD_CLOSE_EVENT_FIELD] == event
    assert boot(world, tmp_path, given, phase) is None


def test_an_incident_from_before_the_record_knows_of_no_close(
    world: CancelWorld, recover: Any
) -> None:
    task = world.task()
    incident = strand(task)
    del incident["payload"]["launch_bead"]
    world.cancel(task)

    env = recover(incident, task)

    assert launch_bead_fields_from_env(env) == {LAUNCH_BEAD_ID_FIELD: task}


def test_sase_run_drops_a_launch_bead_that_is_not_handed_to_it(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = launch_bead_env(world.task())

    assert passed_on(monkeypatch, tmp_path, env) == {}


def test_a_refused_sase_run_reports_the_cancel_and_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = BeadCanceledError(CanceledBead("proj-1", "proj-1", "event"))

    def refuse(_query: str, **_options: Any) -> Any:
        raise error

    code, results = run_sase(monkeypatch, {}, refuse)

    assert code == 1
    assert results == [{"success": False, "message": str(error)}]


def test_a_recovery_the_cancel_refused_is_stopped_and_not_failed(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.scripts import _escalation_chop_reconcile as reconcile
    from sase.scripts._escalation_chop_common import Counts

    task = world.task()
    incident = strand(task)
    world.cancel(task)
    monkeypatch.setattr(
        reconcile,
        "_proc_for_incident",
        lambda _incident: SimpleNamespace(status="error", message="exit 1"),
    )
    monkeypatch.setattr(reconcile, "find_named_agent", lambda *_args, **_kwargs: None)

    reconcile._reconcile_one(incident, now=1.0, counts=Counts())

    stored = incident_by_id(str(incident["incident_id"]))
    assert stored is not None
    assert stored["state"] == "cancelled"
    assert f"bead {task} was canceled" in stored["reason"]
