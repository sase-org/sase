"""Bead doctor diagnosis and repair of recovery records after a rename."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.bead import cli_admin, cli_admin_doctor, cli_admin_repairs, recovery_rekey
from sase.bead.project import BeadProject
from sase.core.recovery_facade import arm_recovery_activation
from tests.test_bead._cli_doctor_helpers import doctor_args
from tests.test_bead._recovery_rekey_helpers import (
    CUTOFF,
    NEW,
    OLD,
    RenamedStore,
    add_claim,
    clone,
    commit_all,
    commit_records,
    git,
    renamed_store,
)
from tests.test_bead.resolution_test_helpers import isolate_bead_store_resolution


def _infer(monkeypatch: pytest.MonkeyPatch, *, cwd: str | None, store: str | None):
    def infer(path: str | None = None, **_kwargs: object) -> str | None:
        return cwd if path is None else store

    monkeypatch.setattr("sase.bead.prefix_policy.infer_project_name_from_cwd", infer)
    monkeypatch.setattr("sase.bead.project_name.infer_project_name_from_cwd", infer)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RenamedStore:
    """A renamed project whose doctor reads ``primary`` and leases ``lease``."""
    renamed = renamed_store(tmp_path)
    _infer(monkeypatch, cwd=NEW, store=NEW)
    monkeypatch.setattr(
        recovery_rekey, "_enabled_workspaces", lambda: {NEW: str(tmp_path)}
    )
    monkeypatch.setattr(
        "sase.bead.cli_location.resolve_beads_location",
        lambda *_a, **_k: SimpleNamespace(expected_remote_url=str(renamed.remote)),
    )

    @contextmanager
    def project() -> Iterator[SimpleNamespace]:
        yield SimpleNamespace(beads_dir=renamed.primary)

    @contextmanager
    def lease(name: str, **_kwargs: object) -> Iterator[SimpleNamespace]:
        yield SimpleNamespace(project=name, beads_dir=renamed.lease, context=None)

    monkeypatch.setattr(cli_admin_repairs, "get_project", project)
    monkeypatch.setattr(
        "sase.bead.background_store.writable_bead_store_for_machine", lease
    )
    monkeypatch.setattr(
        recovery_rekey, "_machine_commit", lambda _context: commit_records
    )
    monkeypatch.setattr(
        "sase.bead.background_store.schedule_beads_sidecar_convergence",
        lambda project: git(renamed.primary, "config", "test.converge", project),
    )
    return renamed


def _refusal(store: RenamedStore, capsys: pytest.CaptureFixture[str]) -> str:
    """Run the repair, require that it published nothing, return its error."""
    tip = store.tip
    cli_admin_repairs.repair_recovery_identity(assume_yes=True)
    captured = capsys.readouterr()
    assert store.tip == tip
    assert "✓" not in captured.out
    assert captured.err.startswith("ERROR: ")
    return captured.err


def test_doctor_warns_and_names_the_repair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject.init(tmp_path):
        pass
    beads_dir = tmp_path / "sdd" / "beads"
    arm_recovery_activation(str(beads_dir), {"project_id": OLD, "armed_at": CUTOFF})
    isolate_bead_store_resolution(monkeypatch, tmp_path)

    _infer(monkeypatch, cwd=OLD, store=None)
    cli_admin.handle_bead_doctor(doctor_args())
    assert "--fix-recovery-identity" not in capsys.readouterr().out

    _infer(monkeypatch, cwd=NEW, store=None)
    cli_admin.handle_bead_doctor(doctor_args())
    output = capsys.readouterr().out
    assert (
        f"WARNING: epic recovery is off: its records name project key '{OLD}', "
        f"but this project's key is '{NEW}'"
    ) in output
    assert "sase bead doctor --fix-recovery-identity" in output
    assert "OK: no issues found" not in output


def test_doctor_flag_dispatches_with_the_yes_choice(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(cli_admin_doctor, "repair_recovery_identity", calls.append)
    cli_admin.handle_bead_doctor(doctor_args())
    cli_admin.handle_bead_doctor(doctor_args(fix_recovery_identity=True))
    cli_admin.handle_bead_doctor(doctor_args(fix_recovery_identity=True, yes=True))
    assert calls == [False, True]


def test_repair_previews_then_publishes(
    store: RenamedStore, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_admin_repairs.repair_recovery_identity(assume_yes=True)
    captured = capsys.readouterr()
    assert captured.err == ""
    for expected in (OLD, NEW, CUTOFF, "generation 3", "Claims to move:  2"):
        assert expected in captured.out
    assert f"published as {store.tip[:12]}" in captured.out
    assert git(store.primary, "config", "test.converge") == NEW

    git(store.primary, "pull", "-q")
    cli_admin_repairs.repair_recovery_identity(assume_yes=True)
    assert "No recovery records to move." in capsys.readouterr().out


def test_repair_accepts_a_move_that_a_peer_published(
    store: RenamedStore, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_admin_repairs.repair_recovery_identity(assume_yes=True)
    tip = store.tip
    capsys.readouterr()
    # The preview clone has not synced, so it still shows the old key.
    cli_admin_repairs.repair_recovery_identity(assume_yes=True)
    assert "already published by another machine" in capsys.readouterr().out
    assert store.tip == tip


@pytest.mark.parametrize(
    ("answer", "moves"), [("y", True), ("n", False), ("", False), (None, False)]
)
def test_repair_asks_before_it_writes(
    store: RenamedStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str | None,
    moves: bool,
) -> None:
    tip = store.tip
    monkeypatch.setattr("sys.stdin.isatty", lambda: answer is not None)
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    cli_admin_repairs.repair_recovery_identity(assume_yes=False)
    output = capsys.readouterr().out
    assert "Recovery identity repair preview:" in output
    assert ("repair cancelled; no changes applied" in output) is not moves
    assert (store.tip != tip) is moves


def test_repair_refuses_while_the_old_project_is_enabled(
    store: RenamedStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        recovery_rekey, "_enabled_workspaces", lambda: {NEW: "/w", OLD: "/x"}
    )
    assert f"{OLD} is still an enabled project" in _refusal(store, capsys)


def test_repair_refuses_an_unknown_or_conflicting_owner(
    store: RenamedStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _infer(monkeypatch, cwd=NEW, store="gh_o__other")
    assert "belongs to gh_o__other" in _refusal(store, capsys)

    _infer(monkeypatch, cwd=NEW, store=None)
    monkeypatch.setattr(recovery_rekey, "_enabled_workspaces", dict)
    assert "is not an enabled project here" in _refusal(store, capsys)

    _infer(monkeypatch, cwd=None, store=None)
    tip = store.tip
    cli_admin_repairs.repair_recovery_identity(assume_yes=True)
    assert "No recovery records to move." in capsys.readouterr().out
    assert store.tip == tip


def test_repair_refuses_another_repository(
    store: RenamedStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sase.bead.cli_location.resolve_beads_location",
        lambda *_a, **_k: SimpleNamespace(expected_remote_url=str(tmp_path / "x.git")),
    )
    assert "configured beads repository" in _refusal(store, capsys)
    monkeypatch.setattr(
        "sase.bead.cli_location.resolve_beads_location", lambda *_a, **_k: None
    )
    assert "has no configured beads repository" in _refusal(store, capsys)


def test_repair_refuses_records_that_changed_since_the_preview(
    store: RenamedStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rival = clone(store.remote, tmp_path / "rival")
    claim = next((rival / "recovery" / "claims").iterdir())
    claim.write_text(
        claim.read_text(encoding="utf-8").replace("athena", "apollo"), encoding="utf-8"
    )
    commit_all(rival, "same count, different owner")
    git(rival, "push", "-q")
    assert "changed after the preview" in _refusal(store, capsys)


def test_repair_refuses_a_damaged_record(
    store: RenamedStore, capsys: pytest.CaptureFixture[str]
) -> None:
    add_claim(store.primary, OLD, "demo-9", "demo-9.1:evt", "epic-recovery")
    claims = store.primary / "recovery" / "claims"
    (claims / "junk.json").write_text("{", encoding="utf-8")
    assert "recovery claim junk cannot be moved" in _refusal(store, capsys)
