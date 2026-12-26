"""Execution-time re-arm guard tests for the bead-work launch path.

The re-arm proc reaches ``launch_epic_bead_work`` with a re-arm guard. The
guard re-runs the sase-core re-arm reducer in guard mode inside the epic
launch lock, before any readiness, preclaim, cleanup, or spawn work, and
refuses a changed boot or an epic that is no longer eligible. Zombie recovery
and re-arm never both launch one epic: whichever runs second sees the first
one's live owner and refuses.
"""

from __future__ import annotations

import io
import re
import shutil
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from sase.bead.cli_work_handler import launch_epic_bead_work
from sase.bead.cli_work_handler_errors import BeadWorkError
from sase.bead.epic_rearm import check_rearm_guard
from sase.bead.model import BeadTier, IssueType
from sase.bead.project import BeadProject
from sase.bead.recovery import RecoveryPublicationResult
from sase.bead.recovery_submit import (
    OUTCOME_SUBMITTED,
    RECOVERY_GUARD_KIND_REARM,
    RecoveryGuardError,
    RecoveryLaunchGuard,
    check_recovery_close_token,
    recovery_guard_from_env,
    submit_rearm_launch,
)
from sase.core.recovery_facade import RecoveryClaim
from sase.procs.models import Proc
from sase.procs.request import ProcSubmitRequest

from ._epic_rearm_helpers import (
    BOOT_NOW,
    BOOT_OLD,
    PROJECT,
    land_name,
    pin_boot,
    route_home,
    route_store,
    write_slot,
)
from .cli_work_helpers import seed_diamond

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")

_FORCED_ID = re.compile(r"^%id\(!([^,)]+)(?:, clan=([^,)]+))?")


@pytest.fixture
def home(project_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pin_boot(monkeypatch)
    route_store(monkeypatch, project_dir)
    return route_home(monkeypatch, project_dir)


def _rearm_guard(boot: str = BOOT_NOW) -> RecoveryLaunchGuard:
    return RecoveryLaunchGuard(
        project=PROJECT, kind=RECOVERY_GUARD_KIND_REARM, rearm_boot_id=boot
    )


def _forbid_every_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    for target in (
        "sase.bead.cli_work_handler_publish.checkpoint_epic_work_launch",
        "sase.bead.cli_work_handler_publish.launch_bead_work_agents",
        "sase.bead.cli_work_handler_launch.prepare_selected_bead_work_force_reuse",
        "sase.agent.names.wipe_agent_name_for_reuse",
    ):
        monkeypatch.setattr(
            target, lambda *_args, **_kwargs: pytest.fail("guard must run first")
        )
    for method in ("mark_ready_to_work", "preclaim_epic_work"):
        monkeypatch.setattr(
            BeadProject,
            method,
            lambda *_args, **_kwargs: pytest.fail("guard must run first"),
        )


def _launch(project_dir: Path, epic_id: str, **kwargs: Any) -> Any:
    options: dict[str, Any] = {
        "dry_run": False,
        "yes": True,
        "yes_to_all": True,
        "no_push": True,
    }
    options.update(kwargs)
    with BeadProject(project_dir) as project:
        return launch_epic_bead_work(project, epic_id, **options)


def test_guard_passes_for_previous_boot_waiters(project_dir: Path, home: Path) -> None:
    epic_id, _ = seed_diamond(project_dir)
    write_slot(home, land_name(epic_id), epic_id=epic_id)

    verdict = check_rearm_guard(PROJECT, epic_id, BOOT_NOW)

    assert verdict.action == "rearm"
    assert verdict.rearm_slots == (land_name(epic_id),)


def test_guard_refuses_a_changed_boot(project_dir: Path, home: Path) -> None:
    epic_id, _ = seed_diamond(project_dir)
    write_slot(home, land_name(epic_id), epic_id=epic_id)

    with pytest.raises(RecoveryGuardError, match="current boot is 'boot-now'"):
        check_rearm_guard(PROJECT, epic_id, BOOT_OLD)
    with pytest.raises(RecoveryGuardError, match="claimed for boot '<none>'"):
        check_rearm_guard(PROJECT, epic_id, "")


def test_guard_ignores_the_cutoff_and_the_rearmed_mark(
    project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guard mode never reads the zombie report and ignores the cutoff."""
    epic_id, _ = seed_diamond(project_dir)
    write_slot(home, land_name(epic_id), epic_id=epic_id, booted_at=None)
    monkeypatch.setattr(
        "sase.bead.zombie.load_zombie_report",
        lambda _project: pytest.fail("guard mode must not read the zombie report"),
    )

    assert check_rearm_guard(PROJECT, epic_id, BOOT_NOW).action == "rearm"


def test_guard_refusal_in_bead_work_aborts_before_cleanup(
    project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live owner appeared after scheduling: nothing is wiped or launched."""
    epic_id, phase_ids = seed_diamond(project_dir)
    dead_land = write_slot(home, land_name(epic_id), epic_id=epic_id)
    write_slot(
        home,
        phase_ids[0],
        epic_id=epic_id,
        phase_bead_id=phase_ids[0],
        waiting=False,
        alive=True,
    )
    _forbid_every_mutation(monkeypatch)

    with pytest.raises(BeadWorkError, match=r"no longer eligible.*live_owner"):
        _launch(project_dir, epic_id, recovery_guard=_rearm_guard())

    assert (dead_land / "waiting.json").is_file()
    with BeadProject(project_dir) as project:
        assert project.show(epic_id).assignee == ""


def test_guard_boot_change_in_bead_work_aborts_before_cleanup(
    project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id, _ = seed_diamond(project_dir)
    dead_land = write_slot(home, land_name(epic_id), epic_id=epic_id)
    _forbid_every_mutation(monkeypatch)

    with pytest.raises(BeadWorkError, match="current boot"):
        _launch(project_dir, epic_id, recovery_guard=_rearm_guard(BOOT_OLD))

    assert (dead_land / "waiting.json").is_file()


def test_unknown_guard_kind_in_bead_work_refuses_before_cleanup(
    project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id, _ = seed_diamond(project_dir)
    write_slot(home, land_name(epic_id), epic_id=epic_id)
    _forbid_every_mutation(monkeypatch)

    with pytest.raises(BeadWorkError, match="unknown kind 'future'"):
        _launch(
            project_dir,
            epic_id,
            recovery_guard=RecoveryLaunchGuard(project=PROJECT, kind="future"),
        )


def _seed_landing_epic(project_dir: Path) -> str:
    """An in-progress epic whose only phase is closed and whose land owns it."""
    with BeadProject(project_dir) as project:
        epic = project.create("Landing epic", IssueType.PLAN, tier=BeadTier.EPIC)
        project.update(epic.id, status="in_progress", assignee=land_name(epic.id))
        phase = project.create("Phase", IssueType.PHASE, parent_id=epic.id)
        project.close([phase.id], reason="done")
    return epic.id


def _route_zombie_ownership_to_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Feed the zombie collector real records scanned from the fixture home.

    Production reads ownership from the persistent artifact index, which
    tests do not build; the scanned records carry the same facts.
    """

    def from_disk(
        _project: str, assignees: set[str]
    ) -> dict[str, tuple[list[Any], bool]]:
        from sase.core.agent_scan_facade import scan_agent_artifacts
        from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
        from sase.core.paths import sase_projects_dir

        snapshot = scan_agent_artifacts(
            sase_projects_dir(),
            AgentArtifactScanOptionsWire(
                include_prompt_step_markers=False, only_workflow_dirs=("ace-run",)
            ),
        )
        return {
            key: (
                [
                    record
                    for record in snapshot.records
                    if record.agent_meta is not None
                    and key in {record.agent_meta.name, record.agent_meta.agent_session}
                ],
                True,
            )
            for key in assignees
        }

    monkeypatch.setattr("sase.bead.zombie.session_record_cache", from_disk)


def test_zombie_guard_refuses_after_the_rearm_launch(
    project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id = _seed_landing_epic(project_dir)
    _route_zombie_ownership_to_disk(monkeypatch)
    finished = write_slot(
        home, land_name(epic_id), epic_id=epic_id, waiting=False, done=True
    )
    from sase.bead.zombie import load_zombie_report

    (row,) = load_zombie_report(PROJECT).report.rows
    assert (row.state, row.recovery_eligible) == ("zombie", True)
    token = row.close_token
    assert token
    check_recovery_close_token(PROJECT, epic_id, token)

    # The re-arm relaunches the land agent: a live waiter of the current boot.
    shutil.rmtree(finished)
    write_slot(home, land_name(epic_id), epic_id=epic_id, alive=True)

    with pytest.raises(RecoveryGuardError, match=r"no longer an eligible zombie"):
        check_recovery_close_token(PROJECT, epic_id, token)


def test_rearm_guard_refuses_after_the_zombie_recovery_launch(
    project_dir: Path, home: Path
) -> None:
    epic_id = _seed_landing_epic(project_dir)
    dead_land = write_slot(home, land_name(epic_id), epic_id=epic_id)
    assert check_rearm_guard(PROJECT, epic_id, BOOT_NOW).action == "rearm"

    # Zombie recovery wipes the dead land and relaunches it live.
    shutil.rmtree(dead_land)
    write_slot(home, land_name(epic_id), epic_id=epic_id, waiting=False, alive=True)

    with pytest.raises(RecoveryGuardError, match="no_previous_boot_waiters"):
        check_rearm_guard(PROJECT, epic_id, BOOT_NOW)

    # A dead previous-boot slot that survived still sees the live owner.
    write_slot(home, epic_id, epic_id=epic_id, suffix="legacy-land")
    with pytest.raises(RecoveryGuardError, match="live_owner"):
        check_rearm_guard(PROJECT, epic_id, BOOT_NOW)


def _forced_reuse_names(rendered: str) -> set[str]:
    names: set[str] = set()
    for line in rendered.splitlines():
        match = _FORCED_ID.match(line)
        if match is None:
            continue
        name, clan = match.group(1), match.group(2)
        names.add(f"{clan}.{name}" if clan else name)
    return names


def test_full_flow_rearm_relaunches_the_original_agent_names(
    project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One previous-boot epic: one submitted proc that keeps the names."""
    epic_id, phase_ids = seed_diamond(project_dir)
    first, *waiting_phases = phase_ids
    write_slot(home, first, epic_id=epic_id, phase_bead_id=first, waiting=False)
    for phase_id in waiting_phases:
        write_slot(home, phase_id, epic_id=epic_id, phase_bead_id=phase_id)
    write_slot(home, land_name(epic_id), epic_id=epic_id)
    original_names = {*phase_ids, land_name(epic_id)}

    def permit(_project: str, request: dict[str, Any]) -> RecoveryPublicationResult:
        return RecoveryPublicationResult(
            launch_permit=True,
            reason="local_winner_published",
            published=True,
            local_winner=True,
            claim=RecoveryClaim(
                project_id=request["project_id"],
                epic_id=request["epic_id"],
                close_token=request["close_token"],
                owner_machine=request["owner_machine"],
                proc_id=request["proc_id"],
                request_fingerprint=request["request_fingerprint"],
                activation_generation=1,
                created_at="2026-12-15T12:00:00Z",
            ),
        )

    store: dict[str, Proc] = {}
    submitted: list[ProcSubmitRequest] = []

    def submit(request: ProcSubmitRequest) -> Proc:
        submitted.append(request)
        proc = Proc(
            proc_id=request.proc_id or "",
            label=request.label or "",
            kind="command",
            status="pending",
            command=list(request.command or []),
            cwd="/tmp",
            origin=request.origin or "",
            created_at="2026-12-15T12:00:00Z",
            log_path="/tmp/rearm.log",
        )
        store[proc.proc_id] = proc
        return proc

    def call() -> Any:
        return submit_rearm_launch(
            PROJECT,
            epic_id,
            boot_id=BOOT_NOW,
            publish_claim=permit,
            lookup_proc=store.get,
            submit_proc=submit,
        )

    first_call = call()
    second_call = call()

    assert first_call.outcome == OUTCOME_SUBMITTED
    assert second_call.outcome != OUTCOME_SUBMITTED
    (request,) = submitted
    assert request.command == ["sase", "bead", "work", epic_id, "--yes-to-all"]

    for key, value in (request.env or {}).items():
        monkeypatch.setenv(key, value)
    guard = recovery_guard_from_env(PROJECT)
    assert guard == _rearm_guard()

    rendered = io.StringIO()
    with redirect_stdout(rendered):
        _launch(project_dir, epic_id, dry_run=True, recovery_guard=guard)
    prompt = rendered.getvalue().split("--- Multi-prompt (dry run) ---\n", 1)[1]

    assert _forced_reuse_names(prompt) == original_names
