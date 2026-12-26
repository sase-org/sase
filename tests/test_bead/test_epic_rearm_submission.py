"""Durable re-arm submission tests: one stable proc per (epic, boot).

A reboot kills every epic waiter of the old boot. The re-arm submission
publishes one recovery claim keyed by the close token ``rearm:<boot_id>``,
submits one ``sase bead work <epic> --yes-to-all`` proc for it, and shares
the replay, consumed, and conflict handling of zombie recovery. The
pre-submit verifier is the re-arm guard, never the zombie close-token check.
"""

from __future__ import annotations

from hashlib import sha256
from typing import Any

import pytest

from sase.bead._recovery_submit_identity import (
    rearm_close_token,
    rearm_proc_id,
    rearm_request_fingerprint,
    recovery_proc_id,
)
from sase.bead._recovery_submit_rearm import (
    _rearm_concurrency_keys,
    _rearm_proc_request,
)
from sase.bead.recovery import RecoveryPublicationResult
from sase.bead.recovery_submit import (
    OUTCOME_ABORTED,
    OUTCOME_CONSUMED,
    OUTCOME_REPLAYED,
    OUTCOME_SUBMITTED,
    REARM_PROC_TAGS,
    RECOVERY_GUARD_KIND_REARM,
    RECOVERY_GUARD_KIND_ZOMBIE,
    RECOVERY_PROC_ORIGIN,
    SASE_RECOVERY_CLOSE_TOKEN_ENV,
    SASE_RECOVERY_PROJECT_ENV,
    SASE_RECOVERY_REARM_BOOT_ID_ENV,
    RecoveryGuardError,
    RecoveryLaunchGuard,
    recovery_guard_from_env,
    submit_rearm_launch,
)
from sase.core.recovery_facade import RecoveryClaim
from sase.procs.models import Proc
from sase.procs.request import ProcSubmitRequest

PROJECT = "alpha"
EPIC = "demo-1"
BOOT = "boot-new"
OTHER_BOOT = "boot-newer"


def _claim_key(project_id: str, epic_id: str, close_token: str) -> str:
    digest = sha256()
    for part in (project_id, epic_id, close_token):
        digest.update(part.encode())
        digest.update(b"\x00")
    return digest.hexdigest()


@pytest.fixture
def fake_claim_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.bead._recovery_submit_identity.recovery_claim_key", _claim_key
    )


def _claim(*, boot: str = BOOT) -> RecoveryClaim:
    token = f"rearm:{boot}"
    key = _claim_key(PROJECT, EPIC, token)
    return RecoveryClaim(
        project_id=PROJECT,
        epic_id=EPIC,
        close_token=token,
        owner_machine="athena",
        proc_id=f"epic-rearm-{key}",
        request_fingerprint=f"epic-rearm:{key}",
        activation_generation=1,
        created_at="2026-12-15T12:00:00Z",
    )


def _permit(claim: RecoveryClaim) -> RecoveryPublicationResult:
    return RecoveryPublicationResult(
        launch_permit=True,
        reason="local_winner_published",
        published=True,
        local_winner=True,
        claim=claim,
    )


def _proc(proc_id: str, status: str) -> Proc:
    return Proc(
        proc_id=proc_id,
        label=f"Epic re-arm · {EPIC}",
        kind="command",
        status=status,
        command=["sase", "bead", "work"],
        cwd="/tmp",
        origin="axe",
        created_at="2026-12-15T12:00:00Z",
        log_path="/tmp/rearm.log",
    )


def _never_submit(request: ProcSubmitRequest) -> Proc:
    raise AssertionError(f"must not submit {request.proc_id}")


def _passing_verify(_project: str, _epic: str, _boot: str) -> None:
    return None


def test_rearm_identity_is_deterministic_and_boot_scoped(
    fake_claim_key: None,
) -> None:
    token = rearm_close_token(BOOT)
    assert token == f"rearm:{BOOT}"
    key = _claim_key(PROJECT, EPIC, token)
    assert rearm_proc_id(PROJECT, EPIC, BOOT) == f"epic-rearm-{key}"
    assert rearm_request_fingerprint(PROJECT, EPIC, BOOT) == f"epic-rearm:{key}"
    assert _rearm_concurrency_keys(PROJECT, EPIC, BOOT) == (
        f"epic-rearm:{PROJECT}:{EPIC}:{BOOT}",
    )
    # A later boot is a new event; a zombie close token is a different one.
    assert rearm_proc_id(PROJECT, EPIC, OTHER_BOOT) != rearm_proc_id(
        PROJECT, EPIC, BOOT
    )
    assert rearm_proc_id(PROJECT, EPIC, BOOT) != recovery_proc_id(PROJECT, EPIC, token)


def test_rearm_proc_request_runs_bead_work_with_the_boot_carrier(
    fake_claim_key: None,
) -> None:
    request = _rearm_proc_request(project=PROJECT, epic_id=EPIC, boot_id=BOOT)
    assert request.command == ["sase", "bead", "work", EPIC, "--yes-to-all"]
    assert request.label == f"Epic re-arm · {EPIC}"
    assert request.origin == RECOVERY_PROC_ORIGIN == "axe"
    assert request.project == PROJECT
    assert list(request.tags) == list(REARM_PROC_TAGS)
    assert list(request.tags) == ["epic-recovery", "epic-rearm"]
    assert request.env == {
        SASE_RECOVERY_REARM_BOOT_ID_ENV: BOOT,
        SASE_RECOVERY_PROJECT_ENV: PROJECT,
    }
    assert SASE_RECOVERY_CLOSE_TOKEN_ENV not in (request.env or {})
    assert request.proc_id == rearm_proc_id(PROJECT, EPIC, BOOT)
    assert request.request_fingerprint == rearm_request_fingerprint(PROJECT, EPIC, BOOT)
    assert tuple(request.concurrency_keys) == _rearm_concurrency_keys(
        PROJECT, EPIC, BOOT
    )


def test_rearm_submit_publishes_the_boot_claim_then_submits(
    fake_claim_key: None,
) -> None:
    claim = _claim()
    published: list[dict[str, Any]] = []
    verified: list[tuple[str, str, str]] = []
    submitted: list[ProcSubmitRequest] = []

    def fake_publish(project: str, request: dict[str, Any]) -> Any:
        assert project == PROJECT
        published.append(dict(request))
        return _permit(claim)

    def fake_verify(project: str, epic: str, boot: str) -> None:
        verified.append((project, epic, boot))

    def fake_submit(request: ProcSubmitRequest) -> Proc:
        submitted.append(request)
        return _proc(claim.proc_id, "pending")

    result = submit_rearm_launch(
        PROJECT,
        EPIC,
        boot_id=BOOT,
        owner_machine="athena",
        publish_claim=fake_publish,
        lookup_proc=lambda _proc_id: None,
        verify=fake_verify,
        submit_proc=fake_submit,
    )

    assert result.outcome == OUTCOME_SUBMITTED
    assert result.proc_id == claim.proc_id
    assert result.claim == claim
    assert published == [
        {
            "project_id": PROJECT,
            "epic_id": EPIC,
            "close_token": f"rearm:{BOOT}",
            "owner_machine": "athena",
            "proc_id": claim.proc_id,
            "request_fingerprint": claim.request_fingerprint,
        }
    ]
    assert verified == [(PROJECT, EPIC, BOOT)]
    assert len(submitted) == 1
    assert submitted[0].command == ["sase", "bead", "work", EPIC, "--yes-to-all"]
    assert submitted[0].env == {
        SASE_RECOVERY_REARM_BOOT_ID_ENV: BOOT,
        SASE_RECOVERY_PROJECT_ENV: PROJECT,
    }


def test_rearm_second_call_for_the_same_boot_never_submits_again(
    fake_claim_key: None,
) -> None:
    claim = _claim()
    store: dict[str, Proc] = {}
    launches: list[str] = []

    def submit(request: ProcSubmitRequest) -> Proc:
        assert request.proc_id is not None
        launches.append(request.proc_id)
        proc = _proc(request.proc_id, "running")
        store[request.proc_id] = proc
        return proc

    def call() -> Any:
        return submit_rearm_launch(
            PROJECT,
            EPIC,
            boot_id=BOOT,
            publish_claim=lambda _p, _r: _permit(claim),
            lookup_proc=store.get,
            verify=_passing_verify,
            submit_proc=submit,
        )

    first = call()
    second = call()
    store[claim.proc_id] = _proc(claim.proc_id, "success")
    third = call()

    assert first.outcome == OUTCOME_SUBMITTED
    assert second.outcome == OUTCOME_REPLAYED
    assert third.outcome == OUTCOME_CONSUMED
    assert launches == [claim.proc_id]
    assert {first.proc_id, second.proc_id, third.proc_id} == {claim.proc_id}


def test_rearm_submit_without_permit_never_submits(fake_claim_key: None) -> None:
    def no_permit(_project: str, _request: dict[str, Any]) -> Any:
        return RecoveryPublicationResult(
            launch_permit=False,
            reason="activation_disabled",
            published=False,
            local_winner=False,
        )

    result = submit_rearm_launch(
        PROJECT,
        EPIC,
        boot_id=BOOT,
        publish_claim=no_permit,
        lookup_proc=lambda _proc_id: None,
        verify=lambda *_args: pytest.fail("no permit must not verify"),
        submit_proc=_never_submit,
    )
    assert result.outcome == OUTCOME_ABORTED
    assert result.reason == "no_launch_permit:activation_disabled"
    assert result.proc is None


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        ("pending", OUTCOME_REPLAYED),
        ("running", OUTCOME_REPLAYED),
        ("success", OUTCOME_CONSUMED),
        ("error", OUTCOME_CONSUMED),
    ],
)
def test_rearm_existing_row_replays_or_stays_consumed_without_verifying(
    fake_claim_key: None, status: str, outcome: str
) -> None:
    claim = _claim()
    result = submit_rearm_launch(
        PROJECT,
        EPIC,
        boot_id=BOOT,
        publish_claim=lambda _p, _r: _permit(claim),
        lookup_proc=lambda proc_id: _proc(proc_id, status),
        verify=lambda *_args: pytest.fail("an existing row must not re-verify"),
        submit_proc=_never_submit,
    )
    assert result.outcome == outcome
    assert result.proc is not None and result.proc.status == status


def test_rearm_guard_refusal_aborts_before_submit(fake_claim_key: None) -> None:
    claim = _claim()

    def refuse(_project: str, epic: str, _boot: str) -> None:
        raise RecoveryGuardError(f"re-arm guard refused {epic}: live_owner")

    result = submit_rearm_launch(
        PROJECT,
        EPIC,
        boot_id=BOOT,
        publish_claim=lambda _p, _r: _permit(claim),
        lookup_proc=lambda _proc_id: None,
        verify=refuse,
        submit_proc=_never_submit,
    )
    assert result.outcome == OUTCOME_ABORTED
    assert result.reason.startswith("guard_refused:")
    assert "live_owner" in (result.diagnostic or "")
    assert result.proc is None


def test_rearm_submit_conflict_replays_the_winner(fake_claim_key: None) -> None:
    claim = _claim()
    winner = _proc(claim.proc_id, "pending")
    attempts: list[str] = []

    def conflict(request: ProcSubmitRequest) -> Proc:
        attempts.append(request.proc_id or "")
        raise RuntimeError("active concurrency key overlaps")

    result = submit_rearm_launch(
        PROJECT,
        EPIC,
        boot_id=BOOT,
        publish_claim=lambda _p, _r: _permit(claim),
        lookup_proc=lambda _proc_id: winner if attempts else None,
        verify=_passing_verify,
        submit_proc=conflict,
    )
    assert result.outcome == OUTCOME_REPLAYED
    assert result.proc == winner


def test_rearm_empty_boot_id_never_publishes(fake_claim_key: None) -> None:
    result = submit_rearm_launch(
        PROJECT,
        EPIC,
        boot_id="  ",
        publish_claim=lambda _p, _r: pytest.fail("no boot ID must not publish"),
        lookup_proc=lambda _proc_id: None,
        verify=_passing_verify,
        submit_proc=_never_submit,
    )
    assert result.outcome == OUTCOME_ABORTED
    assert result.reason == "no_boot_id"


def test_guard_from_env_round_trips_both_kinds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(SASE_RECOVERY_CLOSE_TOKEN_ENV, raising=False)
    monkeypatch.delenv(SASE_RECOVERY_REARM_BOOT_ID_ENV, raising=False)
    assert recovery_guard_from_env(PROJECT) is None

    monkeypatch.setenv(SASE_RECOVERY_REARM_BOOT_ID_ENV, BOOT)
    rearm = recovery_guard_from_env(PROJECT)
    assert rearm == RecoveryLaunchGuard(
        project=PROJECT, kind=RECOVERY_GUARD_KIND_REARM, rearm_boot_id=BOOT
    )
    with pytest.raises(RecoveryGuardError, match="project identity is unknown"):
        recovery_guard_from_env(None)

    monkeypatch.delenv(SASE_RECOVERY_REARM_BOOT_ID_ENV)
    monkeypatch.setenv(SASE_RECOVERY_CLOSE_TOKEN_ENV, "demo-1.4:evt-9")
    zombie = recovery_guard_from_env(PROJECT)
    assert zombie == RecoveryLaunchGuard(
        project=PROJECT, expected_close_token="demo-1.4:evt-9"
    )
    assert zombie is not None and zombie.kind == RECOVERY_GUARD_KIND_ZOMBIE


def test_guard_from_env_refuses_when_both_carriers_are_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SASE_RECOVERY_CLOSE_TOKEN_ENV, "demo-1.4:evt-9")
    monkeypatch.setenv(SASE_RECOVERY_REARM_BOOT_ID_ENV, BOOT)
    with pytest.raises(RecoveryGuardError, match="both"):
        recovery_guard_from_env(PROJECT)
