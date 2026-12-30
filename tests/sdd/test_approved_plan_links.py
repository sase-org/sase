"""Approval evidence, task projections, and recovery through the real event outbox."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.artifact_cli._link_health_coverage import coverage_report
from sase.artifact_links.derive import DerivableDocument, derive_candidate_links
from sase.artifact_ref_models import ArtifactRefContext
from sase.bead.model import BeadLink, IssueType
from sase.sdd import approved_plan_links as worker
from sase.sdd import approved_plan_tasks as tasks
from sase.sdd import artifact_link_store
from sase.sdd.approved_plan_archive import approved_plans
from sase.sdd.artifact_link_backfill import run_artifact_link_backfill_batch
from sase.sdd.artifact_link_beads import add_bead_endpoint_link
from sase.sdd.artifact_link_outbox import read_artifact_link_outbox_entries
from sase.sdd.artifact_link_store import ArtifactLinkStore
from tests.sdd._artifact_link_acceptance_helpers import PROJECT_KEY, _cluster
from tests.sdd_store._helpers import commit_all, git

_REF = "plan:202609/answer.md"
_DESCRIPTION = "approved plan for this task"
_SEEDS = frozenset(
    {
        "plan:202609/hot.md",
        "plan:202609/renamed_new.md",
        "plan:202609/source.md",
        "research:202609/source.md",
    }
)


def _plan(root: Path, fields: str, ref: str = _REF) -> Path:
    path = root / ref[5:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{fields}\n---\n\n# Plan\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("tier", ["tale", "epic", "legend"])
@pytest.mark.parametrize("own_bead", [False, True])
def test_independent_plan_and_task_rules(
    tmp_path: Path, tier: str, own_bead: bool
) -> None:
    fields = f"tier: {tier}\nbead: p-1\nparent_bead: p-1"
    if own_bead:
        fields += "\nbead_id: p-1.1"
    doc = DerivableDocument(_REF, _plan(tmp_path, fields))
    known = {"p-1", "p-1.1"}
    original = derive_candidate_links([doc], known_bead_ids=known)
    assert len(original) == int(own_bead)
    if own_bead:
        assert (
            original[0].description
            == "derived from the plan's `bead_id:` frontmatter field"
        )
    rows = derive_candidate_links([doc], known_bead_ids=known, task_bead_ids={"p-1"})
    assert rows[:-1] == original
    assert (rows[-1].target_ref, rows[-1].description) == ("bead:p-1", _DESCRIPTION)
    assert (
        derive_candidate_links([doc], known_bead_ids=known, task_bead_ids={"other"})
        == original
    )


@pytest.fixture
def store_and_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ArtifactLinkStore, str]:
    cluster = _cluster(tmp_path, monkeypatch)
    machine = cluster.machine_a
    task = cluster.bead_project.create(
        "Task", IssueType.TASK, task_type="bug", size="small"
    )
    assert machine.store.sdd_store is not None
    store = ArtifactLinkStore.from_sdd_store(
        replace(machine.store.sdd_store, beads_remote_url="beads"), PROJECT_KEY
    )
    monkeypatch.setattr(
        "sase.bead.attachments.remote_visibility.resolve_remote_visibility",
        lambda *_args, **_kwargs: "private",
    )
    monkeypatch.setattr(
        "sase.bead.workspace.resolve_primary_workspace_for_project",
        lambda key: tmp_path,
    )
    monkeypatch.setattr(
        artifact_link_store,
        "resolve_machine_artifact_link_store",
        lambda *a, **kw: store,
    )
    return store, task.id


def _approve(store: ArtifactLinkStore, task: str, ref: str = _REF) -> None:
    root = store.sidecar_roots["plan"]
    _plan(root, f"tier: tale\nbead: {task}", ref)
    commit_all(root, f"Archive approved plan {Path(ref).stem}")
    git(["push"], root)


def test_only_matching_shared_approval_commit_counts(
    store_and_task: tuple[ArtifactLinkStore, str],
) -> None:
    store, task = store_and_task
    root = store.sidecar_roots["plan"]
    fields = f"tier: tale\nbead: {task}"
    refs = [
        f"plan:202609/{name}.md"
        for name in (
            "proposal",
            "rejected",
            "draft",
            "edited",
            "epic",
            "local",
            "untracked",
        )
    ]
    for ref, subject in zip(
        refs,
        (
            "Propose plan",
            "Reject plan",
            "Backfill missing plan archives",
            "Archive approved plan edited",
            "Link approved epic plan to its bead: epic",
        ),
        strict=False,
    ):
        _plan(
            root, fields if ref != refs[4] else f"tier: epic\nparent_bead: {task}", ref
        )
        commit_all(root, subject)
    _plan(root, "tier: tale\nbead: changed", refs[3])
    commit_all(root, "Change the sponsor")
    _approve(store, task)
    _plan(root, fields + "\nstatus: done", _REF)
    commit_all(root, "Mark done")
    git(["push"], root)
    _plan(root, fields, refs[5])
    commit_all(root, "Archive approved plan local")
    _plan(root, fields, refs[6])
    _plan(root, fields, refs[3])
    _plan(root, "tier: tale\nbead: working-copy", _REF)
    plans = approved_plans(
        root, [*refs, _REF, "plan:202610/answer.md", "plan:prompts/202609/epic.md"]
    )
    assert {ref: plan.sponsor for ref, plan in plans.items()} == {
        _REF: task,
        refs[4]: task,
    }
    assert plans[_REF].content and "status: done" in plans[_REF].content


def _sweep(store: ArtifactLinkStore) -> frozenset[str]:
    report, swept = run_artifact_link_backfill_batch(
        store,
        already_swept=_SEEDS,
        batch_size=20,
    )
    assert _REF not in str(report.errors)
    return swept


@pytest.mark.parametrize(
    ("source", "destination", "settled"),
    [
        ("private", "public", True),
        ("unknown", "public", False),
        ("private", "unknown", False),
    ],
)
def test_visibility_before_publication(
    store_and_task: tuple[ArtifactLinkStore, str],
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    destination: str,
    settled: bool,
) -> None:
    store, task = store_and_task
    _approve(store, task)
    _approve(store, task, "plan:202609/second.md")
    visibility = Mock(side_effect=[source, destination])
    monkeypatch.setattr(
        "sase.bead.attachments.remote_visibility.resolve_remote_visibility", visibility
    )
    assert (_REF in _sweep(store)) == settled
    assert visibility.call_count == 2
    assert not store.artifact_link_event_snapshot().rows


def test_manual_link_does_not_count_as_approval(
    store_and_task: tuple[ArtifactLinkStore, str], tmp_path: Path
) -> None:
    store, task = store_and_task
    _approve(store, task)
    assert store.beads_dir is not None
    add_bead_endpoint_link(
        store.beads_dir,
        issue_id=task,
        target_ref=_REF,
        relation="implements",
        direction="in",
        description="manual reason",
        origin="manual",
    )
    assert _REF in _sweep(store)
    assert not store.artifact_link_event_snapshot().rows
    report = coverage_report(
        store, [], context=ArtifactRefContext((), tmp_path, tmp_path, (), ())
    )
    [population] = report.populations
    assert population.name == "approved plan implements task"
    assert (population.linked, population.total) == (0, 1)


def test_worker_retries_delayed_archive_and_partial_projection(
    store_and_task: tuple[ArtifactLinkStore, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sase.sdd import _artifact_link_event_publish as publication
    from sase.bead.store_locator import open_bead_project_for_beads_dir

    store, task = store_and_task
    resolve = Mock(return_value=store)
    monkeypatch.setattr(
        artifact_link_store, "resolve_machine_artifact_link_store", resolve
    )
    real_project = publication._apply_events_to_beads
    failed = Mock(side_effect=OSError("interrupted before projection"))
    monkeypatch.setattr(publication, "_apply_events_to_beads", failed)
    delays: list[float] = []

    def retry(seconds: float) -> None:
        delays.append(seconds)
        if len(delays) == 1:
            _approve(store, task)
        elif len(delays) == 2:
            assert failed.called
            assert store.artifact_link_event_snapshot().durable_event_count == 1
            assert read_artifact_link_outbox_entries(PROJECT_KEY)
            assert _REF not in _sweep(store)
            monkeypatch.setattr(publication, "_apply_events_to_beads", real_project)
        else:
            pytest.fail("worker did not recover")

    start = time.monotonic()
    monkeypatch.setattr(
        worker, "time", SimpleNamespace(monotonic=lambda: start, sleep=retry)
    )
    assert worker.main([PROJECT_KEY, _REF]) == 0
    assert len(delays) == 2
    assert all(
        call.args == (PROJECT_KEY, tmp_path)
        and call.kwargs == {"deadline": start + 300, "require_refresh": True}
        for call in resolve.call_args_list
    )
    assert _REF in _sweep(store)
    assert store.artifact_link_event_snapshot().durable_event_count == 1
    assert not read_artifact_link_outbox_entries(PROJECT_KEY)
    assert store.beads_dir is not None
    with open_bead_project_for_beads_dir(store.beads_dir) as project:
        assert project.show(task).links == [
            BeadLink(_REF, "implements", _DESCRIPTION, "derived", "in", 1)
        ]
    report = coverage_report(
        store, [], context=ArtifactRefContext((), tmp_path, tmp_path, (), ())
    )
    [population] = report.populations
    assert population.linked == population.total == 1


def test_failed_read_defers_but_empty_store_settles(
    store_and_task: tuple[ArtifactLinkStore, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sase.bead.project import BeadProject

    store, task = store_and_task
    _approve(store, task)
    assert store.sdd_store
    unresolved = replace(
        store,
        sdd_store=replace(store.sdd_store, unresolved_sidecars={"beads": "offline"}),
    )
    assert _REF not in _sweep(unresolved)
    with monkeypatch.context() as patch:
        patch.setattr(tasks, "read_link_beads", lambda _: None)
        assert _REF not in _sweep(store)
    with BeadProject.init(tmp_path, beads_dirname="empty") as project:
        assert not project.list_issues()
    empty = replace(store, beads_dir=tmp_path / "empty")
    assert _REF in _sweep(empty)
    assert not store.artifact_link_event_snapshot().rows


def test_legacy_checkpoint_resumes_scan_then_drains_and_skips(
    store_and_task: tuple[ArtifactLinkStore, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from sase.scripts import _artifact_link_backfill_jobs as jobs
    from sase.scripts import sase_chop_artifact_link_backfill as chop
    from sase.scripts._artifact_link_backfill_state import (
        STATE_FILENAME,
        read_sweep_state,
    )
    from sase.scripts._artifact_link_backfill_schedule import (
        SCHEDULE_FILENAME,
        BackfillSchedule,
        write_backfill_schedule,
        read_backfill_schedule,
    )
    from sase.sdd import approved_plan_archive as archive
    from tests._axe_chop_artifact_link_backfill_helpers import _project, _runtime

    store, task = store_and_task
    other = "plan:202609/second.md"
    _approve(store, task)
    _approve(store, task, other)
    _approve(store, "unknown", "plan:202609/unknown.md")
    project = _project(tmp_path, name=PROJECT_KEY)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    state_path = state_dir / STATE_FILENAME
    schedule_path = state_dir / SCHEDULE_FILENAME
    old = _SEEDS | {_REF, other, "plan:202609/unknown.md"}
    state_path.write_text(
        json.dumps({"schema_version": 1, "swept": {PROJECT_KEY: sorted(old)}})
    )
    schedule = BackfillSchedule()
    schedule.record_sweep(PROJECT_KEY, "same", complete=True, now=time.time())
    write_backfill_schedule(schedule_path, schedule)
    monkeypatch.setattr(chop, "_enabled_project_records", lambda: [project])
    monkeypatch.setattr(jobs, "document_sweep_fingerprint", lambda _: "same")
    monkeypatch.setattr(
        jobs, "machine_document_sidecar_roots", lambda *a, **kw: ((), ())
    )
    monkeypatch.setattr(jobs, "_refresh_touch_index_for_project", Mock())
    monkeypatch.setattr(jobs, "_drain_project", lambda *a, **kw: (False, False))
    monkeypatch.setattr(jobs, "_reconcile_project", lambda *a, **kw: False)
    monkeypatch.setattr(
        jobs, "resolve_machine_artifact_link_store", lambda *a, **kw: store
    )
    monkeypatch.setattr(jobs, "_SWEEP_BATCH_SIZE", 1)
    monkeypatch.setattr(archive, "_BATCH_SIZE", 1)
    read = archive._blobs
    requests: list[tuple[str, ...]] = []

    def interrupt(
        root: Path, ids: Iterable[str], deadline: float | None
    ) -> dict[str, bytes]:
        batch = tuple(ids)
        if batch:
            requests.append(batch)
        if len(requests) == 2:
            raise TimeoutError
        return read(root, batch, deadline)

    monkeypatch.setattr(archive, "_blobs", interrupt)
    chop._run(_runtime(tmp_path))
    state = read_sweep_state(state_path)[PROJECT_KEY]
    assert set(state.swept) == old and state.version == 0
    assert len(state.checked) == 1
    assert PROJECT_KEY not in read_backfill_schedule(schedule_path).sweep_fingerprints
    monkeypatch.setattr(archive, "_blobs", read)
    for remaining in [1, 0]:
        result = chop._run(_runtime(tmp_path))
        state = read_sweep_state(state_path)[PROJECT_KEY]
        assert result.counters["sweep_remaining"] == remaining
        assert state.version == 1 and not state.checked
        assert old - set(state.swept) <= {_REF, other}
        assert len(state.swept) == len(old) - remaining
    assert store.artifact_link_event_snapshot().durable_event_count == 2
    assert chop._run(_runtime(tmp_path)).counters["sweep_skipped"] == 1


def test_legacy_scan_skips_manual_events(
    store_and_task: tuple[ArtifactLinkStore, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, task = store_and_task
    _approve(store, task)
    old = _SEEDS | {_REF}
    calls = 0

    def fail_manual_events(_self: tasks.PlanLinkPass) -> set[tuple[str, str]]:
        nonlocal calls
        calls += 1
        raise RuntimeError("manual_events should not be read during scan")

    monkeypatch.setattr(
        tasks.PlanLinkPass, "manual_events", property(fail_manual_events)
    )
    report, swept = run_artifact_link_backfill_batch(
        store,
        already_swept=old,
        batch_size=0,
        upgrade={},
    )
    assert calls == 0
    assert report.upgrade_complete
    assert report.remaining == 1
    assert _REF not in swept
    assert swept == _SEEDS

    batch_report, batch_swept = run_artifact_link_backfill_batch(
        store,
        already_swept=old,
        batch_size=20,
        upgrade={},
    )
    assert calls == 1
    assert batch_report.upgrade_complete
    assert batch_report.remaining == 1
    assert "approved plan checks deferred" in batch_report.errors
    assert _REF not in batch_swept
    assert not store.artifact_link_event_snapshot().rows

    monkeypatch.setattr(
        "sase.bead.attachments.remote_visibility.resolve_remote_visibility",
        lambda *_args, **_kwargs: "unknown",
    )
    unknown_report, unknown_swept = run_artifact_link_backfill_batch(
        store,
        already_swept=old,
        batch_size=0,
        upgrade={},
    )
    assert not unknown_report.upgrade_complete
    assert _REF in unknown_swept


def test_legacy_scan_keeps_progress_when_budget_passes_after_check(
    store_and_task: tuple[ArtifactLinkStore, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from sase.scripts import _artifact_link_backfill_jobs as jobs
    from sase.scripts import sase_chop_artifact_link_backfill as chop
    from sase.scripts._artifact_link_backfill_schedule import (
        SCHEDULE_FILENAME,
        BackfillSchedule,
        read_backfill_schedule,
        write_backfill_schedule,
    )
    from sase.scripts._artifact_link_backfill_state import (
        STATE_FILENAME,
        SWEEP_RULE_VERSION,
        read_sweep_state,
    )
    from tests._axe_chop_artifact_link_backfill_helpers import _project, _runtime

    store, task = store_and_task
    _approve(store, task)
    project = _project(tmp_path, name=PROJECT_KEY)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    state_path = state_dir / STATE_FILENAME
    schedule_path = state_dir / SCHEDULE_FILENAME
    old = _SEEDS | {_REF}
    state_path.write_text(
        json.dumps({"schema_version": 1, "swept": {PROJECT_KEY: sorted(old)}})
    )
    schedule = BackfillSchedule()
    schedule.record_sweep(PROJECT_KEY, "same", complete=True, now=time.time())
    write_backfill_schedule(schedule_path, schedule)
    monkeypatch.setattr(chop, "_enabled_project_records", lambda: [project])
    monkeypatch.setattr(jobs, "document_sweep_fingerprint", lambda _: "same")
    monkeypatch.setattr(
        jobs, "machine_document_sidecar_roots", lambda *a, **kw: ((), ())
    )
    monkeypatch.setattr(jobs, "_refresh_touch_index_for_project", Mock())
    monkeypatch.setattr(jobs, "_drain_project", lambda *a, **kw: (False, False))
    monkeypatch.setattr(jobs, "_reconcile_project", lambda *a, **kw: False)
    monkeypatch.setattr(
        jobs, "resolve_machine_artifact_link_store", lambda *a, **kw: store
    )

    clock = [time.monotonic()]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    expired_once = False

    def expire_during_visibility(*_args: Any, **_kwargs: Any) -> str:
        nonlocal expired_once
        if not expired_once:
            expired_once = True
            clock[0] += chop._SWEEP_WORK_BUDGET_SECONDS + 1.0
        return "private"

    monkeypatch.setattr(
        "sase.bead.attachments.remote_visibility.resolve_remote_visibility",
        expire_during_visibility,
    )

    first = chop._run(_runtime(tmp_path))
    state = read_sweep_state(state_path)[PROJECT_KEY]
    assert state.version == SWEEP_RULE_VERSION
    assert not state.checked
    assert _REF not in state.swept
    assert set(state.swept) == _SEEDS
    assert first.counters["sweep_remaining"] == 1
    assert PROJECT_KEY not in read_backfill_schedule(schedule_path).sweep_fingerprints
    assert not store.artifact_link_event_snapshot().rows

    second = chop._run(_runtime(tmp_path))
    state = read_sweep_state(state_path)[PROJECT_KEY]
    assert second.counters["sweep_skipped"] == 0
    assert second.counters["sweep_remaining"] == 0
    assert _REF in state.swept
    assert store.artifact_link_event_snapshot().durable_event_count == 1
    beads = tasks.read_link_beads(store)
    assert beads and beads.approved == {(_REF, task)}


def test_legacy_checkpoint_respects_queued_manual_link(
    store_and_task: tuple[ArtifactLinkStore, str],
) -> None:
    from sase.sdd.artifact_link_outbox import append_artifact_link_outbox_event
    from tests.sdd._artifact_link_event_store_test_helpers import edge_event

    store, task = store_and_task
    _approve(store, task)
    append_artifact_link_outbox_event(
        project_key=PROJECT_KEY,
        agent_name="agent:manual.athena.worker",
        run_id="run-1",
        event=edge_event(
            "a" * 32,
            source=_REF,
            relation="implements",
            target=f"bead:{task}",
            description="manual reason",
            origin="manual",
        ),
    )
    beads = tasks.read_link_beads(store)
    assert beads is not None and not beads.manual

    old = _SEEDS | {_REF}
    report, swept = run_artifact_link_backfill_batch(
        store,
        already_swept=old,
        batch_size=20,
        upgrade={},
    )
    assert report.upgrade_complete
    assert report.persisted == 0
    assert report.remaining == 0
    assert not report.errors
    assert _REF in swept
    snapshot = store.artifact_link_event_snapshot(include_pending=True, strict=True)
    assert snapshot.durable_event_count == 0
    assert len(snapshot.rows) == 1
    assert snapshot.rows[0]["origin"] == "manual"
    beads = tasks.read_link_beads(store)
    assert beads is not None and not beads.approved


def test_held_publisher_lock_and_competing_sweep_leave_one_operation(
    store_and_task: tuple[ArtifactLinkStore, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fcntl
    from sase.sdd import _artifact_link_event_publish as publication
    from sase.sdd import artifact_link_derivation as derivation

    store, task = store_and_task
    _approve(store, task)
    path = (
        publication.sase_projects_dir()
        / PROJECT_KEY
        / publication.ARTIFACT_LINK_EVENT_LOCK_FILENAME
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with publication.locked_file(path, fcntl.LOCK_EX):
        assert not worker._attempt(PROJECT_KEY, _REF, time.monotonic() + 45)
    assert len(read_artifact_link_outbox_entries(PROJECT_KEY)) == 1
    real = derivation.derive_and_persist_artifact_links

    def race(*args: Any, **kwargs: Any) -> Any:
        # A concurrent sweep wins between the worker's last read and its write.
        assert _REF in _sweep(store)
        return real(*args, **kwargs)

    monkeypatch.setattr(derivation, "derive_and_persist_artifact_links", race)
    assert worker._attempt(PROJECT_KEY, _REF, time.monotonic() + 300)
    assert store.artifact_link_event_snapshot().durable_event_count == 1
    assert not read_artifact_link_outbox_entries(PROJECT_KEY)
    beads = tasks.read_link_beads(store)
    assert beads and beads.approved == {(_REF, task)}


def test_offline_readable_clone_cannot_verify_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.sdd.test_artifact_link_machine_store import (
        _seeded_remote,
        _sidecar_repos_primary,
    )
    from sase.sdd.store import SddMaterializationError

    primary = _sidecar_repos_primary(
        tmp_path,
        roles={
            "plans": _seeded_remote(tmp_path, "plans"),
            "beads": _seeded_remote(tmp_path, "beads"),
        },
    )
    resolve = artifact_link_store.resolve_machine_artifact_link_store
    initial = resolve(PROJECT_KEY, primary, require_refresh=True)
    assert initial.beads_dir and initial.beads_dir.is_dir()
    monkeypatch.setattr("sase.sdd._store_link._pull_sdd_clone", lambda *a, **kw: False)
    with pytest.raises(SddMaterializationError, match="refresh"):
        resolve(PROJECT_KEY, primary, require_refresh=True)
    monkeypatch.setattr(
        "sase.sdd._store_link._pull_sdd_clone",
        lambda root, **kw: root != initial.beads_dir,
    )
    failed = resolve(PROJECT_KEY, primary, require_refresh=True)
    assert failed.sdd_store and "beads" in failed.sdd_store.unresolved_sidecars
    assert tasks.read_link_beads(failed) is None


def test_hidden_clones_publish_to_a_second_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.bead.project import BeadProject
    from tests.sdd.test_artifact_link_machine_store import (
        _seeded_remote,
        _sidecar_repos_primary,
    )
    from tests.sdd_store._helpers import clone

    plans = _seeded_remote(tmp_path, "plans")
    beads = _seeded_remote(tmp_path, "beads")
    primary = _sidecar_repos_primary(tmp_path, roles={"plans": plans, "beads": beads})
    with BeadProject.init(tmp_path, beads_dirname="beads-seed") as project:
        task = project.create("Sponsor", IssueType.TASK, task_type="bug", size="small")
        epic = project.create("Epic", IssueType.PLAN, tier="epic")
        phase = project.create("Phase", IssueType.PHASE, parent_id=epic.id)
    commit_all(tmp_path / "beads-seed", "Add task")
    git(["push"], tmp_path / "beads-seed")
    seed = tmp_path / "plans-seed"
    _plan(seed, f"tier: epic\nparent_bead: {task.id}\nbead_id: {epic.id}")
    for name, bead in [("epic", epic), ("phase", phase)]:
        _plan(seed, f"tier: tale\nbead: {bead.id}", f"plan:202609/{name}.md")
    commit_all(seed, "Archive approved plan answer")
    git(["push"], seed)
    monkeypatch.setattr(
        "sase.bead.workspace.resolve_primary_workspace_for_project", lambda _: primary
    )
    monkeypatch.setattr(
        "sase.bead.project_name.infer_project_name_from_cwd",
        lambda *a, **kw: PROJECT_KEY,
    )
    monkeypatch.setattr(
        "sase.bead.attachments.remote_visibility.resolve_remote_visibility",
        lambda *a, **kw: "private",
    )

    # Run the normal push inline so no sync process can outlive this test.
    def push(root: Path) -> None:
        git(["push"], root)

    monkeypatch.setattr("sase.bead.sync.push_bead_work_launch_async", push)
    assert worker._attempt(PROJECT_KEY, _REF, time.monotonic() + 300)
    assert not (primary / "sase/repos/beads").exists()
    clone(beads, tmp_path / "second")
    with BeadProject(tmp_path, beads_dirname="second") as second:
        [link] = second.show(task.id).links
        assert link == BeadLink(_REF, "implements", _DESCRIPTION, "derived", "in")
        assert not second.show(task.id).notes
    store = artifact_link_store.resolve_machine_artifact_link_store(
        PROJECT_KEY, primary, require_refresh=True
    )
    assert _REF in _sweep(store)
    assert store.artifact_link_event_snapshot().durable_event_count == 2
