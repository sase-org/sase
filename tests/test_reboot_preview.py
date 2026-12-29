"""A planned restart inspects the local machine and leaves it untouched."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.core.machine_restart_facade import begin_planned_restart
from sase.core.paths import sase_home, sase_projects_dir
from sase.main.parser import create_parser
from sase.main.reboot_handler import handle_reboot_command
from sase.procs.paths import proc_store_path
from sase.procs.runtime import proc_request_sidecar_path
from sase.reboot import preflight
from sase.reboot.facts import read_claims
from sase.reboot.inventory import live_inventory
from sase.reboot.preview import preview_lines, preview_reboot
from sase.reboot.store import RebootStore
from sase.service.platform_definition import build_native_definition
from sase.service.platform_models import CommandResult
from tests._bead_cancel_helpers import (
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._reboot_command_helpers import MONITOR_ID, Commands
from tests._reboot_helpers import (
    Agents,
    Machine,
    build_index,
    change_json,
    project_file_of,
    write_json,
)


class Service:
    """Install a test-only home-scoped definition. Run no manager commands."""

    def __init__(self, root: Path, patch: pytest.MonkeyPatch) -> None:
        patch.setenv("HOME", str(root))
        patch.setenv("SASE_HOME", str(root / "sase-home"))
        for key in (
            "SASE_AGENT",
            "SASE_AGENT_NAME",
            "SASE_ARTIFACTS_DIR",
            "SASE_MONITOR_ID",
        ):
            patch.delenv(key, raising=False)
        patch.setattr("sase.service.platform_units.platform.system", lambda: "Linux")
        exe = root / "sase"
        exe.touch(mode=0o700)
        result = build_native_definition(
            force=True, executable_resolver=lambda: str(exe)
        )
        self.unit = result[0]
        self.unit.definition_path.parent.mkdir(parents=True)
        self.unit.definition_path.write_text(self.unit.content)
        self.enabled = CommandResult(0, "enabled\n")
        self.linger = CommandResult(0, "yes\n")
        self.calls: list[str] = []
        patch.setattr(preflight, "default_runner", self.run)

    def run(self, argv: Sequence[str], *, timeout: float) -> CommandResult:
        assert 0 < timeout <= 2
        self.calls.append(argv[0])
        if argv[0] == "systemctl":
            assert argv == ["systemctl", "--user", "is-enabled", self.unit.unit_name]
            return self.enabled
        assert argv[:2] == ["loginctl", "show-user"]
        return self.linger


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Service:
    return Service(tmp_path, monkeypatch)


@pytest.fixture
def machine(service: Service, monkeypatch: pytest.MonkeyPatch) -> Machine:
    machine = Machine(monkeypatch)
    machine.boot("test")
    monkeypatch.setattr("sase.agent.process_tree.process_is_running", lambda pid: True)
    monkeypatch.setattr(
        "sase.reboot._facts_reader.process_identity_token", lambda pid: f"test:{pid}"
    )
    return machine


@pytest.fixture
def agents(machine: Machine, tmp_path: Path) -> Agents:
    return Agents(machine, tmp_path)


def _files(root: Path) -> dict[Path, bytes | None]:
    return {
        p.relative_to(root): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def _cli(*args: str, full: bool = False) -> int:
    parser = create_parser(only=None if full else "reboot")
    return handle_reboot_command(parser.parse_args(["reboot", *args]))


def test_empty_machine_with_no_history(
    machine: Machine, service: Service, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _files(sase_home())
    assert _cli("--dry-run") == 0
    assert service.calls == ["systemctl", "loginctl"]
    output = capsys.readouterr().out
    assert "athena" in output and "No active local" in output and "Working 0" in output
    assert _files(sase_home()) == before
    assert not machine.store.path.exists()


def test_grouped_preview_with_stale_index_and_distinct_namesakes(
    agents: Agents,
    machine: Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launched = agents.working("session--0", pid=1001, lifecycle_phase="handoff")
    write_json(launched / "done.json", {"outcome": "completed"})
    common = {
        "pid": 1001,
        "process_identity": "test:1001",
        "parent_timestamp": launched.name,
        "launched": False,
    }
    agents.working("session--1", **common)
    now = agents.working("session--2", **common)
    agents.waiting("lean", pid=1004, workspace=0)
    agents.working("old-boot", pid=1005, process_identity="other:1005")
    agents.working("remote", pid=1006, source_machine="other")
    agents.working("pid-reused", pid=789)
    agents.working("exited", pid=1008, stopped_at="now")
    agents.working("done", pid=1009, files={"done.json": {"outcome": "completed"}})
    agents.agent(
        "approval",
        pid=None,
        turn_kind="gate",
        gate_state="pending",
        workspace=None,
        saved_start=False,
    )
    agents.agent(
        "answered",
        pid=None,
        turn_kind="gate",
        gate_state="answered",
        workspace=None,
        saved_start=False,
    )
    build_index()

    agents.agent(
        "queued",
        pid=1012,
        workspace=13,
        lifecycle_phase="waiting",
        files={"waiting.json": {"slot_requested_at": "2027-01-15T12:00:00+00:00"}},
    )
    agents.working("twin", pid=1013, workspace=None, project="home")
    agents.waiting("twin", pid=1014, workspace=None, saved_start=False)
    finishing = agents.working("finishing", pid=1015, workspace=15)
    write_json(
        finishing / ".sase_turn_finishing.json",
        {"pid": 1015, "process_identity": "test:1015"},
    )
    stopped = agents.working("stopped", pid=1016, workspace=16)
    write_user_kill_intent(stopped, pid=1016, source="user")
    agents.working(
        "committing", pid=1017, workspace=17, finalizer_status={"phase": "executing"}
    )
    agents.working(
        "imported",
        pid=1020,
        process_identity="test:1020",
        imported_source_owner={"username": "other", "machine_name": "remote"},
    )
    before = _files(tmp_path)
    monkeypatch.setattr(
        RebootStore, "observe_boot", lambda self: pytest.fail("observed")
    )
    monkeypatch.setattr(
        "sase.procs.store.read_proc_snapshot", lambda: pytest.fail("proc migration")
    )
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("prompt"))
    monkeypatch.setattr("os.kill", lambda *_: pytest.fail("signal"))
    preview = preview_reboot()
    assert not preview.problems
    assert (preview.host, preview.boot_id) == ("athena", "test")
    assert sorted((row.name, row.group) for row in preview.rows) == [
        ("approval", "approval"),
        ("committing", "finish_first"),
        ("finishing", "finish_first"),
        ("lean", "keep_place"),
        ("queued", "keep_place"),
        ("session--2", "pause"),
        ("stopped", "stay_stopped"),
        ("twin", "needs_user"),
        ("twin", "needs_user"),
    ]
    [worker] = [j for j in preview.turns if j.name == "session--2"]
    assert worker.turn.artifacts_dir == str(launched)
    assert worker.turn.turn_dir == str(now)
    assert (
        worker.turn.claim
        == read_claims(str(project_file_of(launched)))[0].to_line().strip()
    )
    assert worker.verdict["key"] == str(now)
    assert _cli("-n") == 0
    text = capsys.readouterr().out
    assert (
        "Working 1" in text and "Waiting or queued 2" in text and "Finishing 2" in text
    )
    assert "Approvals unchanged 1" in text and "Needs you afterwards (2)" in text
    assert "twin — has no workspace" in text and "twin — was launched before" in text
    assert "stopped — was stopped" in text
    assert (
        str(tmp_path) not in text
        and "test:1001" not in text
        and "Do the work" not in text
    )
    assert before == _files(tmp_path)


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({}, "command_cut_off"),
        ({"command": "sleep 30"}, "plain_sleep"),
        ({"monitor_completion_ref": "private"}, "commits_on_success"),
        ({"next_action": None}, "no_follow_up"),
    ],
)
def test_monitor_uses_supervisor_and_proc_without_lock_or_migration(
    machine: Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, Any],
    reason: str,
) -> None:
    commands = Commands(machine, tmp_path, monkeypatch)
    monitor = commands.watch(pid=77, process_identity="old:9", **extra)
    proc = {
        "proc_id": MONITOR_ID,
        "kind": "detached",
        "label": "watch",
        "status": "running",
        "origin": "monitor",
        "pid": 77,
        "supervisor_id": "test:77",
        "created_at": "2027",
        "log_path": "private",
        "cwd": "private",
        "command": ["private"],
    }
    request = proc_request_sidecar_path(MONITOR_ID)
    request.parent.mkdir(parents=True, exist_ok=True)
    write_json(request, {"artifacts_dir": str(monitor)})
    write_json(proc_store_path(), proc)
    before = _files(tmp_path)
    preview = preview_reboot()
    assert not preview.problems
    [turn] = preview.turns
    assert turn.verdict["reason"] == reason
    assert turn.turn.process_identity == "test:77"
    assert "private" not in "\n".join(preview_lines(preview))
    assert before == _files(tmp_path)
    write_json(proc_store_path(), {**proc, "supervisor_id": "test:78"})
    [row] = preview_reboot().rows
    assert row.group == "needs_user"
    write_json(proc_store_path(), proc)
    (monitor / "agent_meta.json").unlink()
    assert any("Cannot match a watched command" in p for p in preview_reboot().problems)


@pytest.mark.parametrize("monitor_state", ["completed", "failed", "timeout"])
def test_settling_monitor_counts_as_finishing(
    machine: Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    monitor_state: str,
) -> None:
    commands = Commands(machine, tmp_path, monkeypatch)
    monitor = commands.watch(
        pid=77, process_identity="old:9", monitor_state=monitor_state
    )
    proc = {
        "proc_id": MONITOR_ID,
        "kind": "detached",
        "label": "watch",
        "status": "running",
        "origin": "monitor",
        "pid": 77,
        "supervisor_id": "test:77",
        "created_at": "2027",
        "log_path": "private",
        "cwd": "private",
        "command": ["private"],
    }
    request = proc_request_sidecar_path(MONITOR_ID)
    request.parent.mkdir(parents=True, exist_ok=True)
    write_json(request, {"artifacts_dir": str(monitor)})
    write_json(proc_store_path(), proc)
    before = _files(tmp_path)

    preview = preview_reboot()

    assert not preview.problems
    [turn] = preview.turns
    assert turn.verdict["verdict"] == "finish_first"
    assert turn.verdict["reason"] == "finishing"
    assert turn.turn.process_identity == "test:77"
    [row] = preview.rows
    assert (row.name, row.group) == ("acme--mon", "finish_first")
    assert before == _files(tmp_path)


def test_dead_or_settled_monitor_is_not_listed(
    machine: Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands = Commands(machine, tmp_path, monkeypatch)
    monitor = commands.watch(
        pid=77, process_identity="old:9", monitor_state="completed"
    )
    proc = {
        "proc_id": MONITOR_ID,
        "kind": "detached",
        "label": "watch",
        "status": "running",
        "origin": "monitor",
        "pid": 77,
        "supervisor_id": "test:77",
        "created_at": "2027",
        "log_path": "private",
        "cwd": "private",
        "command": ["private"],
    }
    request = proc_request_sidecar_path(MONITOR_ID)
    request.parent.mkdir(parents=True, exist_ok=True)
    write_json(request, {"artifacts_dir": str(monitor)})
    write_json(proc_store_path(), proc)

    with monkeypatch.context() as dead:
        dead.setattr("sase.agent.process_tree.process_is_running", lambda pid: False)
        preview = preview_reboot()
        assert not preview.problems and not preview.turns

    # A settled monitor (stopped_at or done.json) is not listed either.
    write_json(proc_store_path(), {**proc, "status": "success"})
    change_json(monitor / "agent_meta.json", lambda m: m.update(stopped_at="now"))
    preview = preview_reboot()
    assert not preview.problems and not preview.turns

    change_json(monitor / "agent_meta.json", lambda m: m.pop("stopped_at", None))
    write_json(monitor / "done.json", {"outcome": "monitored"})
    preview = preview_reboot()
    assert not preview.problems and not preview.turns

    # A proc that really has no turn still reports its problem.
    (monitor / "done.json").unlink()
    (monitor / "agent_meta.json").unlink()
    write_json(proc_store_path(), proc)
    assert any("Cannot match a watched command" in p for p in preview_reboot().problems)


def test_poll_skips_settled_history_and_rechecks_stale_completions(
    agents: Agents,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.reboot import inventory

    machine.restart("test")
    for pid in range(20, 70):
        agents.working(
            f"finished{pid}",
            pid=pid,
            workspace=None,
            saved_start=False,
            files={"done.json": {"outcome": "completed"}},
        )
    waiting = agents.waiting("waiting", pid=70, process_identity=None, workspace=None)
    write_json(waiting / "running.json", {"pid": 70, "process_identity": "test:70"})
    done = waiting / "done.json"
    write_json(done, {})
    build_index()
    read = inventory.read_turn_records
    opened: list[Path] = []

    def record_read(path: Path) -> inventory.TurnRecords:
        opened.append(path)
        return read(path)

    monkeypatch.setattr(inventory, "read_turn_records", record_read)
    state = machine.state()
    assert not live_inventory(state).turns
    assert not opened
    done.unlink()
    [turn] = live_inventory(state).turns
    assert turn.verdict["verdict"] == "keep_place"
    assert opened == [waiting]
    write_json(waiting / "running.json", {"pid": 71, "process_identity": "test:71"})
    [turn] = live_inventory(state).turns
    assert turn.verdict["missing_fact"] == "liveness"


def test_live_bead_cancellation_and_fresh_looks(
    world: CancelWorld,
    agents: Agents,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine.restart("test")
    bead = world.task()
    launched = agents.working("working", pid=1001, launch_bead_id=bead)
    state = machine.state()
    monkeypatch.setattr(
        "sase.bead.workspace._resolve_from_workspace_provider",
        lambda *_: pytest.fail("workspace discovery"),
    )
    monkeypatch.setattr(
        "sase.sdd._store_resolution.provider_sdd_storage_policy",
        lambda *_: pytest.fail("VCS discovery"),
    )
    assert live_inventory(state).turns[0].verdict["missing_fact"] == "bead_canceled"
    spec = project_file_of(launched)
    spec.write_text(f"WORKSPACE_DIR: {world.store.root_dir}\n" + spec.read_text())
    assert live_inventory(state).turns[0].verdict["verdict"] == "pause"
    world.cancel(bead)
    assert live_inventory(state).turns[0].verdict["reason"] == "bead_canceled"
    write_json(launched / "done.json", {"outcome": "completed"})
    assert not live_inventory(state).turns


def test_outdated_start_missing_identity_and_unreadable_facts(agents: Agents) -> None:
    waiter = agents.waiting("waiter", pid=1001)
    change_json(
        waiter / "agent_meta.json", lambda meta: meta.update(runner_start_id="other")
    )
    agents.working("unknown", pid=1002, process_identity=None)
    damaged = agents.working("private", pid=1003)
    (damaged / "agent_meta.json").write_text('{"prompt":"private"')
    agents.touch(damaged)
    preview = preview_reboot()
    assert {t.name: t.verdict["missing_fact"] for t in preview.turns} == {
        "waiter": "start_saved",
        "unknown": "liveness",
        None: "remote",
    }
    assert "private" not in "\n".join(preview_lines(preview))


def test_recovery_off_names_who_will_stay_down(
    agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents.waiting("before", pid=1001)
    agents.working("during", pid=1002, workspace=13)
    monkeypatch.setattr(
        "sase.reboot.inventory.get_reboot_recover_agents", lambda: False
    )
    text = "\n".join(preview_lines(preview_reboot()))
    assert "reboot.recover_agents" in text and "continue in place" not in text
    assert (
        "before — automatic recovery is off" in text
        and "during — automatic recovery is off" in text
    )


def test_entry_point_does_not_record_usage(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.main.entry import main

    monkeypatch.setenv("SASE_FOOTPRINT", "test")
    monkeypatch.setattr("sys.argv", ["sase", "reboot", "--dry-run"])
    before = _files(sase_home())
    with pytest.raises(SystemExit) as done:
        main()
    assert done.value.code == 0
    assert "Restart preview" in capsys.readouterr().out
    assert before == _files(sase_home())


def test_full_parser_and_invalid_flag_combinations(machine: Machine) -> None:
    assert _cli("-n", full=True) == 0
    for args in [
        ("--dry",),
        ("-n", "resume", "-a"),
        ("-n", "status"),
        ("status", "-n"),
    ]:
        with pytest.raises(SystemExit) as bad:
            _cli(*args)
        assert bad.value.code == 2


@pytest.mark.parametrize(
    "marker", ["SASE_AGENT", "SASE_AGENT_NAME", "SASE_MONITOR_ID", "SASE_ARTIFACTS_DIR"]
)
def test_agent_and_monitor_refusal_precedes_probes(
    marker: str,
    machine: Machine,
    service: Service,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_json(tmp_path / "agent_meta.json", {"name": "private"})
    monkeypatch.setenv(marker, str(tmp_path))
    monkeypatch.setenv("SASE_SERVICE_ALLOW_LIFECYCLE_IN_TESTS", "1")
    assert _cli("-n") == 1
    assert "/sase_gate" in capsys.readouterr().out
    assert _cli("status") == 0
    assert not service.calls


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("darwin", "Linux"),
        ("unknown-id", "running boot"),
        ("unknown-time", "running boot"),
        ("damaged", "restart record"),
        ("stale", "boot recovery"),
        ("busy", "already active"),
        ("missing", "sase service init"),
        ("other-home", "out of date"),
        ("no-exe", "out of date"),
        ("linked", "persistent"),
        ("enabled-runtime", "persistent"),
        ("disabled", "persistent"),
        ("manager-timeout", "persistent"),
        ("linger-off", "lingering"),
        ("linger-error", "lingering"),
        ("linger-unknown", "lingering"),
    ],
)
def test_prerequisites_fail_closed(
    mode: str,
    message: str,
    machine: Machine,
    service: Service,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unit = service.unit
    if mode == "darwin":
        monkeypatch.setattr(preflight, "platform_kind", lambda: "darwin")
    elif mode == "unknown-id":
        machine.boot_id = ""
    elif mode == "unknown-time":
        machine.forget_boot_time()
    elif mode == "damaged":
        machine.store.path.parent.mkdir(parents=True)
        machine.store.path.write_text('{"prompt":"private"')
    elif mode == "stale":
        machine.store.observe_boot()
        machine.boot("new")
    elif mode == "busy":
        state = machine.store.observe_boot()
        with machine.store.change(None) as change:
            change.begin_restart(
                begin_planned_restart(
                    restart_id="private",
                    host=state.host,
                    boot_id=state.boot.boot_id,
                    at=machine.now,
                    previous=None,
                )
            )
        assert not preflight.check_restart(machine.store, restart_id="private").problems
        assert preflight.check_restart(machine.store, restart_id="different").problems
    elif mode == "missing":
        unit.definition_path.unlink()
    elif mode == "other-home":
        unit.definition_path.write_text(
            unit.content.replace(str(unit.sase_home), "private")
        )
    elif mode == "no-exe":
        assert unit.executable is not None
        unit.executable.unlink()
    elif mode == "manager-timeout":
        service.enabled = CommandResult(124, "enabled", "private")
    elif mode.startswith("linger-"):
        service.linger = {
            "linger-off": CommandResult(0, "no"),
            "linger-error": CommandResult(125, "yes", "private"),
            "linger-unknown": CommandResult(0, "private"),
        }[mode]
    else:
        service.enabled = CommandResult(0, mode)
    before = _files(sase_home())
    assert _cli("-n") == 1
    text = capsys.readouterr().out
    assert message in text and "private" not in text
    assert _files(sase_home()) == before


@pytest.mark.parametrize("source", ["projects", "claims", "procs", "artifacts"])
def test_unreadable_source_is_never_an_empty_machine(
    source: str,
    agents: Agents,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if source == "projects":
        root = sase_projects_dir()
        root.parent.mkdir(parents=True, exist_ok=True)
        root.write_bytes(b"private")
    elif source == "claims":
        project_file_of(agents.working("worker", pid=1001)).write_bytes(b"private\xff")
    elif source == "artifacts":
        (sase_projects_dir() / "proj" / "artifacts").mkdir(parents=True)
        (sase_projects_dir() / "proj" / "artifacts" / "ace-run").write_bytes(b"private")
    else:
        proc_store_path().parent.mkdir(parents=True)
        proc_store_path().write_bytes(b'{"private":')
    assert _cli("-n") == 1
    text = capsys.readouterr().out
    assert "Cannot restart" in text and "No active local" not in text
    assert "private" not in text
