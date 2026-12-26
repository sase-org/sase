"""A moved claim still blocks the launch it was made for.

The claims are the only record of a consumed recovery once its proc row is
gone, so these tests send the scheduler's own new-key requests through the
real core and a real published store.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.bead._sync_publication import PushOutcome
from sase.bead.recovery import (
    RecoveryPublicationResult,
    _publish_recovery_claim_in_store,
)
from sase.bead.recovery_rekey import _RecoveryRekeyError, _read_preview
from sase.bead.recovery_submit import (
    OUTCOME_ABORTED,
    OUTCOME_SUBMITTED,
    claim_replays_under,
    submit_rearm_launch,
    submit_recovery_launch,
)
from sase.core.recovery_facade import inspect_recovery_store, rekey_recovery_project
from tests.test_bead._recovery_rekey_helpers import (
    BOOT,
    CLOSED_EPIC,
    CLOSE_TOKEN,
    NEW,
    OLD,
    OWNER,
    REARMED_EPIC,
    RenamedStore,
    commit_all,
    git,
    preview_of,
    publish,
    renamed_store,
)


@pytest.fixture
def moved(tmp_path: Path) -> RenamedStore:
    store = renamed_store(tmp_path)
    publish(store, store.lease, preview_of(store.primary))
    return store


def _publisher(store: RenamedStore) -> Any:
    def commit(beads_dir: Path, message: str) -> bool:
        if git(beads_dir, "status", "--porcelain"):
            commit_all(beads_dir, message)
        return True

    def push(beads_dir: Path) -> PushOutcome:
        git(beads_dir, "push", "-q")
        return PushOutcome(pushed=True, skipped_no_remote=False, error=None)

    def publish_claim(
        _project: str, request: Mapping[str, Any]
    ) -> RecoveryPublicationResult:
        return _publish_recovery_claim_in_store(
            store.lease, request, commit=commit, push=push
        )

    return publish_claim


def _never(*_args: object, **_kwargs: object) -> Any:
    pytest.fail("a consumed recovery must not reach this step")


def test_moved_close_claim_blocks_its_owners_new_key_request(
    moved: RenamedStore,
) -> None:
    tip = moved.tip
    outcome = submit_recovery_launch(
        NEW,
        CLOSED_EPIC,
        close_token=CLOSE_TOKEN,
        owner_machine=OWNER,
        publish_claim=_publisher(moved),
        lookup_proc=lambda _proc_id: None,
        load_report=_never,
        submit_proc=_never,
    )
    assert outcome.outcome == OUTCOME_ABORTED
    assert outcome.reason == "no_launch_permit:not_local_winner"
    assert moved.tip == tip


def test_moved_rearm_claim_blocks_only_its_own_boot(moved: RenamedStore) -> None:
    def rearm(boot_id: str, submit_proc: Any) -> Any:
        return submit_rearm_launch(
            NEW,
            REARMED_EPIC,
            boot_id=boot_id,
            owner_machine=OWNER,
            publish_claim=_publisher(moved),
            lookup_proc=lambda _proc_id: None,
            verify=lambda *_args: None,
            submit_proc=submit_proc,
        )

    blocked = rearm(BOOT, _never)
    assert blocked.outcome == OUTCOME_ABORTED
    assert blocked.reason == "no_launch_permit:not_local_winner"

    fresh = rearm("boot-2", lambda request: SimpleNamespace(id=request.proc_id))
    assert fresh.outcome == OUTCOME_SUBMITTED
    assert len(moved.published_paths()) == 4


def test_a_new_close_of_a_moved_epic_can_still_win(moved: RenamedStore) -> None:
    permits: list[RecoveryPublicationResult] = []

    def record(project: str, request: Mapping[str, Any]) -> RecoveryPublicationResult:
        permits.append(_publisher(moved)(project, request))
        return permits[-1]

    def unreadable(_proc_id: str) -> Any:
        raise OSError("stop after the permit")

    submit_recovery_launch(
        NEW,
        CLOSED_EPIC,
        close_token="demo-1.2:evt-7",
        owner_machine=OWNER,
        publish_claim=record,
        lookup_proc=unreadable,
        load_report=_never,
        submit_proc=_never,
    )
    assert permits[0].launch_permit is True


def test_moving_back_to_the_original_key_is_refused(moved: RenamedStore) -> None:
    claims = inspect_recovery_store(str(moved.lease), NEW).claims
    assert len(claims) == 2
    for item in claims:
        assert item.claim is not None
        assert claim_replays_under(OLD, item.claim)
        assert not claim_replays_under(NEW, item.claim)

    with pytest.raises(_RecoveryRekeyError, match="could launch that recovery again"):
        _read_preview(moved.lease, NEW, OLD)

    # The guard matters: the core alone would allow it, and the owner would win.
    request = {"from_project_id": NEW, "to_project_id": OLD}
    assert rekey_recovery_project(str(moved.lease), request).state == "rekeyed"
