from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
from pathlib import Path
import subprocess
from types import ModuleType, SimpleNamespace

import pytest
import sase_core_rs

from sase.agents_sync.git import run_git, run_git_bytes
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.inventory_models import (
    InventoryLaneCommitHistory,
    InventoryRelationship,
)
from sase.agents_sync.models import CommitRecord, ProjectTarget
from sase.agents_sync.publication import publish_agent_hood
from sase.agents_sync.publication_replay_recovery import (
    BUNDLE_NAME,
    CHECKSUMS_NAME,
    OBJECTS_DIR,
    PRESERVED_DIR,
    PROGRESS_NAME,
    REVISIONS_NAME,
    recover_stale_replay,
)
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    snapshot_path,
)
from sase.agents_sync.v2_io import (
    content_digest,
    read_hood_snapshot,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2RelationshipRecord,
    V2RelationshipTarget,
    V2RunRecord,
    is_session_container,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_APPLY_ACTION_ALREADY_COMPLETE,
    REPLAY_APPLY_ACTION_APPLY,
    REPLAY_APPLY_ACTION_REFUSE,
    REPLAY_APPLY_ACTION_REPORT,
)
from sase.plan_chain import AGENT_SESSION_KEY
from sase.sase_agent import agent_session_page_path

from tests.agents_sync.git_sync_fixtures import git, setup_repo, target

ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = ROOT / "tools" / "agents_publication_recover_replay"

SHARED_CHAT = b"shared chat\n"
LOCAL_CHAT = b"LOCAL UNIQUE CHAT\n"
REMOTE_CHAT = b"REMOTE UNIQUE CHAT\n"
SESSION_CHAT = b"LOCAL SESSION CHAT\n"
STALE_BROWSING = "STALE LOCAL BROWSING\n"
PENDING_OBJECT = b"pending unique object\n"

RESEARCH_PROJECT = V2ProjectIdentity("proj", "Project")
RESEARCH_SESSION_COMMIT = CommitRecord(
    "d" * 40, "research.alpha session work", 1753099200
)
ALPHA_CHAT = b"alpha member chat\n"
BETA_CHAT = b"beta agent chat\n"
EXTRA_CHAT = None
EXTERNAL_WAIT = "alice.athena.zzz.external.agent"


def _research_run(
    owner: AgentOwnerIdentity,
    source_id: str,
    local_name: str,
    *,
    chat: bytes | None,
    agent_session: str | None = None,
    clan: str | None = None,
    commit: bool = False,
    relationships: tuple[InventoryRelationship, ...] = (),
) -> InventoryRun:
    metadata: tuple[tuple[str, object], ...] = (("model", "gpt"),)
    if agent_session is not None:
        metadata += ((AGENT_SESSION_KEY, agent_session),)
    if clan is not None:
        metadata += (("agent_clan", clan),)
    return InventoryRun(
        source_id,
        local_name,
        f"{owner.username}.{owner.machine_name}.{local_name}",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        metadata,
        (CommitRecord("e" * 40, local_name, 1753099201),) if commit else (),
        f"prompt for {local_name}\n".encode(),
        chat,
        agent_session,
        clan,
        relationships,
        f"20260723120{source_id[-2:]}",
    )


def _research_pair(owner: AgentOwnerIdentity) -> tuple[InventoryRun, ...]:
    return (
        _research_run(
            owner,
            "run-alpha-1",
            "research.alpha--code",
            chat=ALPHA_CHAT,
            agent_session="research.alpha",
            clan="alpha-clan",
            relationships=(
                InventoryRelationship("parent", "run-beta-1", "source_run_id", True),
                InventoryRelationship("wait", EXTERNAL_WAIT, "global_name"),
            ),
        ),
        _research_run(
            owner,
            "run-beta-1",
            "research.beta.agent",
            chat=BETA_CHAT,
            clan="beta-clan",
        ),
    )


def _research_inventory(owner: AgentOwnerIdentity) -> ProjectHoodInventory:
    lane = InventoryLaneCommitHistory(
        "research.alpha", True, (RESEARCH_SESSION_COMMIT,)
    )
    return ProjectHoodInventory(
        owner, "proj", _research_pair(owner), lane_commits=(lane,)
    )


def _publish_research_pair(
    sync_target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    inventory: ProjectHoodInventory,
) -> None:
    identity = AgentIdentitySnapshot(owner)
    publish_agent_hood(
        sync_target,
        repo,
        "research.alpha--code",
        identity=identity,
        inventory=inventory,
    )
    publish_agent_hood(
        sync_target,
        repo,
        "research.beta.agent",
        identity=identity,
        inventory=inventory,
    )


def _hood_snapshot(repo: Path, owner: AgentOwnerIdentity, hood: str) -> V2HoodSnapshot:
    return read_hood_snapshot(repo / snapshot_path(owner, hood))


def _write_hood_snapshots(
    repo: Path,
    owner: AgentOwnerIdentity,
    snapshots: dict[str, V2HoodSnapshot],
) -> None:
    entries: dict[str, V2OwnerHoodEntry] = {}
    for hood, snapshot in snapshots.items():
        encoded = v2_json_bytes(snapshot.to_json_dict())
        path = repo / snapshot_path(owner, hood)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encoded)
        entries[hood] = V2OwnerHoodEntry(
            content_digest(encoded),
            None,
            len(snapshot.runs),
            sum(is_session_container(item.kind) for item in snapshot.containers),
        )
    manifest = V2OwnerManifest(owner, RESEARCH_PROJECT, tuple(sorted(entries.items())))
    from sase.agents_sync.v2_io import owner_manifest_path

    manifest_path = repo / owner_manifest_path(owner)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(v2_json_bytes(manifest.to_json_dict()))


def _clone_peer(tmp_path: Path, remote: Path, name: str) -> Path:
    peer = tmp_path / name
    git(tmp_path, "clone", str(remote), str(peer))
    git(peer, "config", "user.name", "Tests")
    git(peer, "config", "user.email", "tests@example.test")
    return peer


def _move_run_between_shards(
    repo: Path, owner: AgentOwnerIdentity, source_id: str, hood: str
) -> None:
    """Move one run record into another shard snapshot, fixing the manifest."""
    from dataclasses import replace

    snapshots: dict[str, V2HoodSnapshot] = {}
    moved = None
    moving_relationships: list[V2RelationshipRecord] = []
    for candidate in ("research.alpha", "research.beta"):
        snapshot = _hood_snapshot(repo, owner, candidate)
        remaining = tuple(
            run for run in snapshot.runs if run.source_run_id != source_id
        )
        if len(remaining) != len(snapshot.runs):
            moved = next(run for run in snapshot.runs if run.source_run_id == source_id)
        remaining_ids = {run.source_run_id for run in remaining}
        staying = []
        for relationship in snapshot.relationships:
            if relationship.source_run_id == source_id:
                moving_relationships.append(relationship)
            else:
                staying.append(relationship)
        snapshots[candidate] = replace(
            snapshot,
            runs=remaining,
            relationships=tuple(staying),
            containers=tuple(
                container
                for container in snapshot.containers
                if set(container.member_source_run_ids) <= remaining_ids
            ),
        )
    assert moved is not None
    target = snapshots[hood]
    snapshots[hood] = replace(
        target,
        runs=tuple(sorted((*target.runs, moved), key=lambda item: item.source_run_id)),
        relationships=tuple(
            sorted(
                (*target.relationships, *moving_relationships),
                key=lambda item: (
                    item.kind,
                    item.source_run_id,
                    item.target.kind,
                    item.target.source_run_id or item.target.global_name or "",
                ),
            )
        ),
    )
    _write_hood_snapshots(repo, owner, snapshots)


def replace_snapshot_runs(
    snapshot: V2HoodSnapshot, runs: tuple[V2RunRecord, ...]
) -> V2HoodSnapshot:
    from dataclasses import replace

    return replace(snapshot, runs=runs)


@dataclass(frozen=True, slots=True)
class _ReplayFixture:
    remote: Path
    sidecar: Path
    target: ProjectTarget
    owner: AgentOwnerIdentity
    backup: Path
    head: str
    object_relpath: str


def _load_tool() -> ModuleType:
    loader = SourceFileLoader("agents_publication_recover_replay", str(TOOL_PATH))
    spec = importlib.util.spec_from_file_location(
        "agents_publication_recover_replay", TOOL_PATH, loader=loader
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(
    owner: AgentOwnerIdentity,
    name: str,
    suffix: str,
    *,
    chat: bytes,
    agent_session: str | None = None,
) -> InventoryRun:
    metadata: tuple[tuple[str, object], ...] = (("model", "gpt"),)
    if agent_session is not None:
        metadata += ((AGENT_SESSION_KEY, agent_session),)
    return InventoryRun(
        f"run-{suffix}",
        name,
        f"{owner.username}.{owner.machine_name}.{name}",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        metadata,
        (),
        f"prompt for {name}\n".encode(),
        chat,
        agent_session,
        None,
        (),
        f"20260723120{suffix}",
    )


def _publish(
    sync_target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    runs: tuple[InventoryRun, ...],
) -> None:
    publish_agent_hood(
        sync_target,
        repo,
        "foo",
        identity=AgentIdentitySnapshot(owner),
        inventory=ProjectHoodInventory(owner, "proj", runs),
    )


def _commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _chat(repo: Path, owner: AgentOwnerIdentity, name: str) -> Path:
    return repo / "agents" / f"{owner.username}.{owner.machine_name}.{name}" / "chat.md"


def _manifest(repo: Path, owner: AgentOwnerIdentity) -> Path:
    return (
        repo
        / "users"
        / owner.username
        / "machines"
        / owner.machine_name
        / "manifest.json"
    )


def _readme(repo: Path, owner: AgentOwnerIdentity, name: str) -> Path:
    return (
        repo / "agents" / f"{owner.username}.{owner.machine_name}.{name}" / "README.md"
    )


def _plant_pending_object(repo: Path) -> str:
    digest = hashlib.sha256(PENDING_OBJECT).hexdigest()
    relative = str(sase_core_rs.artifact_object_relpath(digest))
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PENDING_OBJECT)
    return relative


def _prepare_stale_replay(
    tmp_path: Path, *, shared_chat: bytes = SHARED_CHAT
) -> _ReplayFixture:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    shared = (_run(owner, "foo", "01", chat=shared_chat),)
    _publish(sync_target, sidecar, owner, shared)
    _commit(sidecar, "shared hood")
    git(sidecar, "push", "origin", "HEAD")

    peer = tmp_path / "peer"
    git(tmp_path, "clone", str(remote), str(peer))
    git(peer, "config", "user.name", "Tests")
    git(peer, "config", "user.email", "tests@example.test")
    peer_primary = tmp_path / "peer-primary"
    peer_primary.mkdir()
    peer_target = ProjectTarget(
        "proj",
        "Project",
        peer_primary,
        (peer_primary.resolve(),),
        peer,
        str(remote),
    )
    _publish(
        peer_target,
        peer,
        owner,
        (
            *shared,
            _run(owner, "foo.remote", "remote", chat=REMOTE_CHAT),
        ),
    )
    _commit(peer, "remote unique owner content")
    git(peer, "push", "origin", "HEAD")

    _publish(
        sync_target,
        sidecar,
        owner,
        (
            *shared,
            _run(owner, "foo.local", "local", chat=LOCAL_CHAT),
            _run(
                owner,
                "foo.bar--code",
                "sess",
                chat=SESSION_CHAT,
                agent_session="foo.bar",
            ),
        ),
    )
    _readme(sidecar, owner, "foo").write_text(STALE_BROWSING, encoding="utf-8")
    manifest = json.loads(_manifest(sidecar, owner).read_text(encoding="utf-8"))
    manifest["hoods"]["foo"]["files"] = [
        "agents/alice.athena.foo/README.md",
        "agents/alice.athena.foo.retired/README.md",
    ]
    _manifest(sidecar, owner).write_text(json.dumps(manifest), encoding="utf-8")
    head = _commit(sidecar, "unpublished unique local content")
    object_relpath = _plant_pending_object(sidecar)
    git(sidecar, "fetch")
    return _ReplayFixture(
        remote,
        sidecar,
        sync_target,
        owner,
        tmp_path / "backup",
        head,
        object_relpath,
    )


def _recover(fixture: _ReplayFixture, *, apply: bool) -> object:
    return recover_stale_replay(
        expected_head=fixture.head,
        backup_dir=fixture.backup,
        target=fixture.target,
        apply=apply,
        owner=fixture.owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )


def test_report_only_writes_a_verified_backup_without_resetting(
    tmp_path: Path,
) -> None:
    fixture = _prepare_stale_replay(tmp_path)
    before = git(fixture.sidecar, "rev-parse", "HEAD").stdout.strip()

    report = _recover(fixture, apply=False)

    assert report.error is None
    assert report.action == REPLAY_APPLY_ACTION_REPORT
    assert report.ahead == 1
    assert report.behind == 1
    assert git(fixture.sidecar, "rev-parse", "HEAD").stdout.strip() == before
    assert (fixture.backup / BUNDLE_NAME).is_file()
    assert (fixture.backup / CHECKSUMS_NAME).is_file()
    assert (fixture.backup / REVISIONS_NAME).is_file()
    revisions = json.loads(
        (fixture.backup / REVISIONS_NAME).read_text(encoding="utf-8")
    )
    checksums = json.loads(
        (fixture.backup / CHECKSUMS_NAME).read_text(encoding="utf-8")
    )
    assert revisions["head"] == fixture.head
    assert REVISIONS_NAME in checksums
    assert CHECKSUMS_NAME not in checksums
    assert PROGRESS_NAME not in checksums
    progress = json.loads((fixture.backup / PROGRESS_NAME).read_text(encoding="utf-8"))
    assert progress["stage"] == "verified"
    snapshot = (
        fixture.backup
        / PRESERVED_DIR
        / "users"
        / "alice"
        / "machines"
        / "athena"
        / "hoods"
        / "foo"
        / "snapshot.json"
    )
    assert snapshot.is_file()
    assert (fixture.backup / OBJECTS_DIR / fixture.object_relpath).is_file()
    assert any("foo.local" in path for path in report.owner_content_paths)


def test_report_reads_identical_crlf_payloads_without_normalizing_them(
    tmp_path: Path,
) -> None:
    fixture = _prepare_stale_replay(tmp_path, shared_chat=b"chat with CRLF\r\n")

    report = _recover(fixture, apply=False)

    assert report.error is None
    assert report.refused_divergences == ()


def test_apply_keeps_local_terminal_transition_when_upstream_matches_merge_base(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    initial_steps = b'{"steps":["start"]}\n'
    extended_steps = b'{"steps":["start","finish"]}\n'
    active = replace(
        _run(owner, "foo", "01", chat=SHARED_CHAT),
        state="active",
        finished_at=None,
        prompt_steps_bytes=initial_steps,
    )
    _publish(sync_target, sidecar, owner, (active,))
    _commit(sidecar, "active base run")
    git(sidecar, "push", "origin", "HEAD")

    completed = replace(
        active,
        state="completed",
        finished_at="2026-10-21T12:00:00+00:00",
        prompt_steps_bytes=extended_steps,
    )
    _publish(sync_target, sidecar, owner, (completed,))
    head = _commit(sidecar, "complete local run")
    fixture = _ReplayFixture(
        remote,
        sidecar,
        sync_target,
        owner,
        tmp_path / "backup",
        head,
        "",
    )

    report = _recover(fixture, apply=False)
    assert report.error is None
    assert report.refused_divergences == ()

    applied = _recover(fixture, apply=True)

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(verify))
    _manifests, snapshots, _summaries, _diagnostics = load_validated_publication(verify)
    snapshot = snapshots[("alice", "athena", "foo")]
    run = next(item for item in snapshot.runs if item.global_name == active.global_name)
    assert run.state == "completed"
    steps_ref = dict(run.files)["prompt_steps"]
    assert (verify / steps_ref.path).read_bytes() == extended_steps


def test_apply_keeps_both_sides_unique_content_and_pending_objects(
    tmp_path: Path,
) -> None:
    fixture = _prepare_stale_replay(tmp_path)
    report = _recover(fixture, apply=False)
    assert report.error is None

    applied = _recover(fixture, apply=True)

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    assert applied.outcome is not None
    assert applied.outcome.committed and applied.outcome.pushed
    assert _chat(fixture.sidecar, fixture.owner, "foo.local").read_bytes() == LOCAL_CHAT
    assert (
        _chat(fixture.sidecar, fixture.owner, "foo.remote").read_bytes() == REMOTE_CHAT
    )
    assert (
        _chat(fixture.sidecar, fixture.owner, "foo.bar--code").read_bytes()
        == SESSION_CHAT
    )
    assert STALE_BROWSING not in _readme(
        fixture.sidecar, fixture.owner, "foo"
    ).read_text(encoding="utf-8")
    assert (fixture.sidecar / fixture.object_relpath).read_bytes() == PENDING_OBJECT
    assert (fixture.sidecar / agent_session_page_path("alice.athena.foo.bar")).is_file()
    manifests, snapshots, _summaries, _diagnostics = load_validated_publication(
        fixture.sidecar
    )
    assert manifests
    hood = snapshots[("alice", "athena", "foo")]
    names = {run.global_name for run in hood.runs}
    assert "alice.athena.foo.local" in names
    assert "alice.athena.foo.remote" in names
    alice = next(item for item in manifests if item.owner.username == "alice")
    assert dict(alice.hoods)["foo"].files is None
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(fixture.remote), str(verify))
    load_validated_publication(verify)
    assert _chat(verify, fixture.owner, "foo.local").read_bytes() == LOCAL_CHAT
    assert _chat(verify, fixture.owner, "foo.remote").read_bytes() == REMOTE_CHAT
    assert (verify / fixture.object_relpath).read_bytes() == PENDING_OBJECT


def test_interrupted_apply_resumes_and_second_apply_is_already_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = _prepare_stale_replay(tmp_path)
    _recover(fixture, apply=False)

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("interrupted export pass")

    with monkeypatch.context() as patched:
        patched.setattr(
            "sase.agents_sync._publication_replay_recovery_apply._replay_export_pass",
            boom,
        )
        interrupted = _recover(fixture, apply=True)
        assert interrupted.error is not None
        assert "interrupted export pass" in interrupted.error
        progress = json.loads(
            (fixture.backup / PROGRESS_NAME).read_text(encoding="utf-8")
        )
        assert progress["stage"] == "replaying"
        assert not _chat(fixture.sidecar, fixture.owner, "foo.local").is_file()

    resumed = _recover(fixture, apply=True)
    assert resumed.error is None
    assert resumed.action == REPLAY_APPLY_ACTION_APPLY
    assert _chat(fixture.sidecar, fixture.owner, "foo.local").read_bytes() == LOCAL_CHAT
    assert (
        _chat(fixture.sidecar, fixture.owner, "foo.remote").read_bytes() == REMOTE_CHAT
    )

    again = _recover(fixture, apply=True)
    assert again.error is None
    assert again.already_complete
    assert again.action == REPLAY_APPLY_ACTION_ALREADY_COMPLETE


def test_apply_refuses_when_head_changes_after_report_only(tmp_path: Path) -> None:
    fixture = _prepare_stale_replay(tmp_path)
    report = _recover(fixture, apply=False)
    assert report.error is None
    git(fixture.sidecar, "commit", "--allow-empty", "-m", "head moved after report")

    refused = _recover(fixture, apply=True)

    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert "HEAD changed" in refused.error
    assert (
        json.loads((fixture.backup / PROGRESS_NAME).read_text(encoding="utf-8"))[
            "stage"
        ]
        == "verified"
    )


def test_unreconcilable_same_run_bytes_refuse_before_reset(tmp_path: Path) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    _publish(
        sync_target,
        sidecar,
        owner,
        (_run(owner, "foo", "01", chat=b"bbbb\n"),),
    )
    _commit(sidecar, "upstream chat")
    git(sidecar, "push", "origin", "HEAD")

    peer = tmp_path / "peer"
    git(tmp_path, "clone", str(remote), str(peer))
    git(peer, "config", "user.name", "Tests")
    git(peer, "config", "user.email", "tests@example.test")
    peer_primary = tmp_path / "peer-primary"
    peer_primary.mkdir()
    peer_target = ProjectTarget(
        "proj",
        "Project",
        peer_primary,
        (peer_primary.resolve(),),
        peer,
        str(remote),
    )
    _publish(
        peer_target,
        peer,
        owner,
        (_run(owner, "foo", "01", chat=b"cccc\n"),),
    )
    _commit(peer, "upstream also changes chat")
    git(peer, "push", "origin", "HEAD")

    _publish(
        sync_target,
        sidecar,
        owner,
        (_run(owner, "foo", "01", chat=b"aaaaaaaaaa\n"),),
    )
    head = _commit(sidecar, "diverging unpublished chat")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"
    before = git(sidecar, "rev-parse", "HEAD").stdout.strip()

    report = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert report.action == REPLAY_APPLY_ACTION_REFUSE
    assert report.refused_divergences
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == before
    assert (backup / PROGRESS_NAME).is_file()


def test_recover_replay_cli_requires_backup_and_expected_head() -> None:
    tool = _load_tool()
    with pytest.raises(SystemExit):
        tool._parse_args([])
    args = tool._parse_args(
        ["-p", "bob-cli", "-H", "abc123", "-b", "/tmp/backup", "-a"]
    )
    assert args.project == "bob-cli"
    assert args.expected_head == "abc123"
    assert args.backup_dir == "/tmp/backup"
    assert args.apply is True


def test_recover_replay_cli_prints_json_report(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = _load_tool()
    fake = SimpleNamespace(
        project_key="proj",
        action=REPLAY_APPLY_ACTION_REPORT,
        stage="verified",
        apply=False,
        already_complete=False,
        observed_head="a" * 40,
        expected_head="a" * 40,
        upstream="b" * 40,
        ahead=1,
        behind=2,
        error=None,
        browsing_paths=("README.md",),
        owner_content_paths=("agents/alice.athena.foo/chat.md",),
        archive_object_paths=(),
        unknown_paths=(),
        preserved_hoods=("foo",),
        refused_divergences=(),
        backup_dir="/tmp/backup",
        outcome=None,
    )
    monkeypatch.setattr(tool, "recover_stale_replay", lambda **_kwargs: fake)

    assert tool.main(["-p", "proj", "-H", "a" * 40, "-b", "/tmp/backup"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == REPLAY_APPLY_ACTION_REPORT
    assert payload["project"] == "proj"
    assert payload["ahead"] == 1


def _reassemble_legacy_research_root(repo: Path, owner: AgentOwnerIdentity) -> None:
    """Fold the published research shards back into one legacy root snapshot."""
    from dataclasses import replace

    alpha = _hood_snapshot(repo, owner, "research.alpha")
    beta = _hood_snapshot(repo, owner, "research.beta")
    relationships = []
    for snapshot in (alpha, beta):
        for relationship in snapshot.relationships:
            target = relationship.target
            if (
                relationship.kind == "parent"
                and target.kind == "global_name"
                and target.global_name
                == f"{owner.username}.{owner.machine_name}.research.beta.agent"
            ):
                relationships.append(
                    replace(
                        relationship,
                        target=V2RelationshipTarget(
                            "source_run_id", source_run_id="run-beta-1"
                        ),
                        required=True,
                    )
                )
            else:
                relationships.append(relationship)
    runs = tuple(sorted((*alpha.runs, *beta.runs), key=lambda item: item.source_run_id))
    containers = tuple(
        sorted(
            (*alpha.containers, *beta.containers),
            key=lambda item: (item.kind, item.global_name),
        )
    )
    ancestors = tuple(sorted({*alpha.structural_ancestors, *beta.structural_ancestors}))
    legacy = V2HoodSnapshot(
        owner,
        RESEARCH_PROJECT,
        "research",
        f"{owner.username}.{owner.machine_name}.research",
        ancestors,
        runs,
        containers,
        tuple(relationships),
    )
    for hood in ("research.alpha", "research.beta"):
        (repo / snapshot_path(owner, hood)).unlink()
    _write_hood_snapshots(repo, owner, {"research": legacy})


def _snapshot_edge_targets(
    snapshot: V2HoodSnapshot,
) -> set[tuple[str, str | None]]:
    return {
        (
            relationship.kind,
            relationship.target.source_run_id or relationship.target.global_name,
        )
        for relationship in snapshot.relationships
    }


def test_apply_replays_preserved_only_legacy_root_losslessly(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = _research_inventory(owner)
    _publish_research_pair(sync_target, sidecar, owner, inventory)
    _reassemble_legacy_research_root(sidecar, owner)
    alpha_chat = (
        sidecar / "agents" / "alice.athena.research.alpha--code" / "chat.md"
    ).read_bytes()
    beta_chat = (
        sidecar / "agents" / "alice.athena.research.beta.agent" / "chat.md"
    ).read_bytes()
    assert alpha_chat == ALPHA_CHAT
    assert beta_chat == BETA_CHAT
    head = _commit(sidecar, "unpublished two-run legacy research root")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    applied = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    assert applied.outcome is not None
    assert applied.outcome.committed and applied.outcome.pushed
    assert verify_backup(backup) == (True, None)
    alpha = _hood_snapshot(sidecar, owner, "research.alpha")
    beta = _hood_snapshot(sidecar, owner, "research.beta")
    assert {run.global_name for run in alpha.runs} == {
        "alice.athena.research.alpha--code"
    }
    assert {run.global_name for run in beta.runs} == {
        "alice.athena.research.beta.agent"
    }
    assert (
        sidecar / "agents" / "alice.athena.research.alpha--code" / "chat.md"
    ).read_bytes() == alpha_chat
    assert (
        sidecar / "agents" / "alice.athena.research.beta.agent" / "chat.md"
    ).read_bytes() == beta_chat
    edges = _snapshot_edge_targets(alpha)
    assert ("parent", "alice.athena.research.beta.agent") in edges
    assert ("wait", EXTERNAL_WAIT) in edges
    sessions = [item for item in alpha.containers if item.kind == "session"]
    assert len(sessions) == 1
    assert [commit.sha for commit in sessions[0].commits] == [
        RESEARCH_SESSION_COMMIT.sha
    ]
    clans = [item for item in alpha.containers if item.kind == "clan"]
    assert {item.global_name for item in clans} == {"alice.athena.alpha-clan"}
    session_page = sidecar / agent_session_page_path("alice.athena.research.alpha")
    assert session_page.is_file()
    assert "research.alpha session work" in session_page.read_text(encoding="utf-8")
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(verify))
    load_validated_publication(verify)


def test_apply_replays_dotted_research_selection_without_touching_sibling(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = _research_inventory(owner)
    _publish_research_pair(sync_target, sidecar, owner, inventory)
    _commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")
    beta_before = (sidecar / snapshot_path(owner, "research.beta")).read_bytes()

    extra = _research_run(owner, "run-extra-1", "research.alpha.extra", chat=EXTRA_CHAT)
    dotted_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*_research_pair(owner), extra),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=dotted_inventory,
    )
    head = _commit(sidecar, "unpublished dotted research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    applied = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    assert applied.preserved_hoods == ("research.alpha",)
    alpha = _hood_snapshot(sidecar, owner, "research.alpha")
    assert {run.global_name for run in alpha.runs} == {
        "alice.athena.research.alpha--code",
        "alice.athena.research.alpha.extra",
    }
    sessions = [item for item in alpha.containers if item.kind == "session"]
    assert [commit.sha for commit in sessions[0].commits] == [
        RESEARCH_SESSION_COMMIT.sha
    ]
    assert ("wait", EXTERNAL_WAIT) in _snapshot_edge_targets(alpha)
    assert (sidecar / snapshot_path(owner, "research.beta")).read_bytes() == beta_before


def test_moved_research_run_between_shards_refuses_before_reset(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = _research_inventory(owner)
    _publish_research_pair(sync_target, sidecar, owner, inventory)
    _commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    peer = _clone_peer(tmp_path, remote, "peer")
    _move_run_between_shards(peer, owner, "run-alpha-1", "research.beta")
    git(peer, "add", "-A")
    git(peer, "commit", "-m", "upstream moves alpha run into beta")
    git(peer, "push", "origin", "HEAD")

    lone = _research_run(
        owner, "run-local-1", "research.alpha.local", chat=b"local chat\n"
    )
    moved_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*_research_pair(owner), lone),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=moved_inventory,
    )
    head = _commit(sidecar, "unpublished local research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert refused.refused_divergences
    assert any(
        "alice.athena.research.alpha--code" in entry
        for entry in refused.refused_divergences
    )
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == head
    assert verify_backup(backup) == (True, None)
    progress = json.loads((backup / PROGRESS_NAME).read_text(encoding="utf-8"))
    assert progress["stage"] != "complete"
    assert not refused.already_complete


def test_duplicate_identity_across_shards_refuses_before_reset(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = _research_inventory(owner)
    _publish_research_pair(sync_target, sidecar, owner, inventory)
    alpha = _hood_snapshot(sidecar, owner, "research.alpha")
    beta = _hood_snapshot(sidecar, owner, "research.beta")
    duplicated = replace_snapshot_runs(
        beta,
        tuple(
            sorted(
                (*beta.runs, alpha.runs[0]),
                key=lambda item: item.source_run_id,
            )
        ),
    )
    _write_hood_snapshots(
        sidecar, owner, {"research.alpha": alpha, "research.beta": duplicated}
    )
    head = _commit(sidecar, "unpublished duplicated research run")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert refused.refused_divergences
    assert any("run-alpha-1" in entry for entry in refused.refused_divergences)
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == head


def test_upstream_layout_change_between_report_and_apply_refuses(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = _research_inventory(owner)
    _publish_research_pair(sync_target, sidecar, owner, inventory)
    _commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    extra = _research_run(
        owner, "run-extra-1", "research.alpha.extra", chat=b"extra chat\n"
    )
    changed_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*_research_pair(owner), extra),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=changed_inventory,
    )
    head = _commit(sidecar, "unpublished dotted research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    reported = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=False,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )
    assert reported.error is None

    peer = _clone_peer(tmp_path, remote, "peer")
    _move_run_between_shards(peer, owner, "run-beta-1", "research.alpha")
    git(peer, "add", "-A")
    git(peer, "commit", "-m", "upstream moves beta run into alpha")
    git(peer, "push", "origin", "HEAD")

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert refused.refused_divergences
    assert any(
        "alice.athena.research.beta.agent" in entry
        for entry in refused.refused_divergences
    )
    assert git(sidecar, "rev-parse", "HEAD").stdout.strip() == head
    assert not refused.already_complete


def test_resumed_replay_refuses_when_upstream_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    fixture = _prepare_stale_replay(tmp_path)
    _recover(fixture, apply=False)

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("interrupted export pass")

    with monkeypatch.context() as patched:
        patched.setattr(
            "sase.agents_sync._publication_replay_recovery_apply._replay_export_pass",
            boom,
        )
        interrupted = _recover(fixture, apply=True)
        assert interrupted.error is not None

    peer = _clone_peer(tmp_path, fixture.remote, "late-peer")
    (peer / "unrelated.txt").write_text("upstream moved on\n", encoding="utf-8")
    git(peer, "add", "-A")
    git(peer, "commit", "-m", "upstream advances during recovery")
    git(peer, "push", "origin", "HEAD")

    resumed = _recover(fixture, apply=True)

    assert resumed.action == REPLAY_APPLY_ACTION_REFUSE
    assert resumed.error is not None
    assert "upstream moved" in resumed.error
    assert not resumed.already_complete
    assert verify_backup(fixture.backup) == (True, None)
    progress = json.loads((fixture.backup / PROGRESS_NAME).read_text(encoding="utf-8"))
    assert progress["stage"] != "complete"


def test_verify_preserved_replayed_requires_every_preserved_run(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_apply import (
        _verify_preserved_replayed,
    )

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = _research_inventory(owner)
    _publish_research_pair(sync_target, sidecar, owner, inventory)
    preserved = inventory.runs

    _verify_preserved_replayed(
        sidecar, owner, ("research.alpha", "research.beta"), preserved
    )

    ghost = _research_run(owner, "run-ghost-1", "research.alpha.ghost", chat=b"ghost\n")
    with pytest.raises(AgentsSyncFormatError):
        _verify_preserved_replayed(
            sidecar,
            owner,
            ("research.alpha", "research.beta"),
            (*preserved, ghost),
        )


def test_apply_replays_cross_owner_external_global_name_relationship(
    tmp_path: Path,
) -> None:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    bob = AgentOwnerIdentity("bob", "apollo")
    sync_target = target(tmp_path, remote, sidecar)
    _publish_research_pair(sync_target, sidecar, owner, _research_inventory(owner))
    _commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    bob_target = "bob.apollo.research.gamma.agent"
    cross_owner_alpha = _research_run(
        owner,
        "run-alpha-1",
        "research.alpha--code",
        chat=ALPHA_CHAT,
        agent_session="research.alpha",
        clan="alpha-clan",
        relationships=(
            InventoryRelationship("parent", "run-beta-1", "source_run_id", True),
            InventoryRelationship("wait", bob_target, "global_name", target_owner=bob),
        ),
    )
    cross_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (cross_owner_alpha, _research_pair(owner)[1]),
        lane_commits=(
            InventoryLaneCommitHistory(
                "research.alpha", True, (RESEARCH_SESSION_COMMIT,)
            ),
        ),
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=cross_inventory,
    )
    head = _commit(sidecar, "unpublished cross-owner wait edge")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    applied = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    alpha = _hood_snapshot(sidecar, owner, "research.alpha")
    waits = [
        rel
        for rel in alpha.relationships
        if rel.kind == "wait" and rel.target.global_name == bob_target
    ]
    assert len(waits) == 1
    assert waits[0].target.owner == bob
    verify = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(verify))
    load_validated_publication(verify)


def test_merge_relationship_rows_refuses_conflicting_target_owner() -> None:
    from sase.agents_sync._publication_replay_recovery_apply import (
        _merge_relationship_rows,
    )

    bob = AgentOwnerIdentity("bob", "apollo")
    carol = AgentOwnerIdentity("carol", "mars")

    merged = _merge_relationship_rows(
        (InventoryRelationship("wait", "bob.apollo.x", "global_name"),),
        (
            InventoryRelationship(
                "wait", "bob.apollo.x", "global_name", target_owner=bob
            ),
        ),
        "alice.athena.a",
    )
    assert merged[0].target_owner == bob

    with pytest.raises(AgentsSyncFormatError, match="target owner"):
        _merge_relationship_rows(
            (
                InventoryRelationship(
                    "wait", "bob.apollo.x", "global_name", target_owner=bob
                ),
            ),
            (
                InventoryRelationship(
                    "wait", "bob.apollo.x", "global_name", target_owner=carol
                ),
            ),
            "alice.athena.a",
        )


def test_unreadable_listed_research_blobs_fail_closed(tmp_path: Path) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import (
        _research_layout_divergences,
    )
    from sase.agents_sync._publication_replay_recovery_support import (
        read_merge_base_runs,
    )

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    _publish_research_pair(sync_target, sidecar, owner, _research_inventory(owner))
    base_commit = _commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    def failing_show_runner(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[bytes]:
        if args and args[0] == "show" and args[1].endswith("snapshot.json"):
            return subprocess.CompletedProcess(args, 128, b"", b"corrupt blob")
        return run_git_bytes(cwd, args, network=network, op=op)

    diagnostics = _research_layout_divergences(
        sidecar, owner, ("research.alpha",), failing_show_runner
    )
    assert diagnostics
    assert any(
        "could not read listed upstream research snapshot" in d for d in diagnostics
    )

    with pytest.raises(
        AgentsSyncFormatError,
        match="could not read listed merge-base research snapshot",
    ):
        read_merge_base_runs(
            sidecar,
            owner,
            ("research.alpha",),
            base_commit,
            failing_show_runner,
        )


def test_rejected_push_retry_rechecks_research_layout_and_refuses(
    tmp_path: Path,
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    inventory = _research_inventory(owner)
    _publish_research_pair(sync_target, sidecar, owner, inventory)
    _commit(sidecar, "research pair")
    git(sidecar, "push", "origin", "HEAD")

    extra = _research_run(
        owner, "run-extra-1", "research.alpha.extra", chat=b"extra chat\n"
    )
    changed_inventory = ProjectHoodInventory(
        owner,
        "proj",
        (*_research_pair(owner), extra),
        lane_commits=inventory.lane_commits,
    )
    publish_agent_hood(
        sync_target,
        sidecar,
        "research.alpha--code",
        identity=AgentIdentitySnapshot(owner),
        inventory=changed_inventory,
    )
    head = _commit(sidecar, "unpublished dotted research.alpha change")
    git(sidecar, "fetch")
    backup = tmp_path / "backup"

    peer = _clone_peer(tmp_path, remote, "competing-peer")
    pushed_once = False

    def racing_git_runner(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[str]:
        nonlocal pushed_once
        if cwd == sidecar and args == ["push"] and not pushed_once:
            pushed_once = True
            _move_run_between_shards(peer, owner, "run-alpha-1", "research.beta")
            git(peer, "add", "-A")
            git(peer, "commit", "-m", "peer moves alpha run to beta")
            git(peer, "push", "origin", "HEAD")
        return run_git(cwd, args, network=network, op=op)

    refused = recover_stale_replay(
        expected_head=head,
        backup_dir=backup,
        target=sync_target,
        apply=True,
        owner=owner,
        git_runner=racing_git_runner,
        lock_timeout_seconds=2.0,
    )

    assert pushed_once
    assert refused.action == REPLAY_APPLY_ACTION_REFUSE
    assert refused.error is not None
    assert "alice.athena.research.alpha--code" in refused.error
    assert verify_backup(backup) == (True, None)
    progress = json.loads((backup / PROGRESS_NAME).read_text(encoding="utf-8"))
    assert progress["stage"] != "complete"
    assert not refused.already_complete
