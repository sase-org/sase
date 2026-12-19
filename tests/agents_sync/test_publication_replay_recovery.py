"""Local replay and CLI recovery tests for agents_sync publication replay."""

from __future__ import annotations

from dataclasses import replace
import importlib.util
from importlib.machinery import SourceFileLoader
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from sase.agents_sync.git import run_git
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_replay_recovery import (
    BUNDLE_NAME,
    CHECKSUMS_NAME,
    OBJECTS_DIR,
    PRESERVED_DIR,
    PROGRESS_NAME,
    REVISIONS_NAME,
    recover_stale_replay,
)
from sase.agents_sync.publication_validation import load_validated_publication
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_APPLY_ACTION_ALREADY_COMPLETE,
    REPLAY_APPLY_ACTION_APPLY,
    REPLAY_APPLY_ACTION_REFUSE,
    REPLAY_APPLY_ACTION_REPORT,
)
from sase.sase_agent import agent_session_page_path

from tests.agents_sync._publication_replay_recovery_helpers import (
    LOCAL_CHAT,
    PENDING_OBJECT,
    REMOTE_CHAT,
    ReplayFixture,
    SESSION_CHAT,
    SHARED_CHAT,
    STALE_BROWSING,
    chat_path,
    clone_peer,
    commit,
    make_run,
    prepare_stale_replay,
    publish_hood,
    readme_path,
    recover_fixture,
)
from tests.agents_sync.git_sync_fixtures import git, setup_repo, target

ROOT = Path(__file__).resolve().parents[2]
TOOL_PATH = ROOT / "tools" / "agents_publication_recover_replay"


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


def test_report_only_writes_a_verified_backup_without_resetting(
    tmp_path: Path,
) -> None:
    fixture = prepare_stale_replay(tmp_path)
    before = git(fixture.sidecar, "rev-parse", "HEAD").stdout.strip()

    report = recover_fixture(fixture, apply=False)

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
    fixture = prepare_stale_replay(tmp_path, shared_chat=b"chat with CRLF\r\n")

    report = recover_fixture(fixture, apply=False)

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
        make_run(owner, "foo", "01", chat=SHARED_CHAT),
        state="active",
        finished_at=None,
        prompt_steps_bytes=initial_steps,
    )
    publish_hood(sync_target, sidecar, owner, (active,))
    commit(sidecar, "active base run")
    git(sidecar, "push", "origin", "HEAD")

    completed = replace(
        active,
        state="completed",
        finished_at="2026-10-21T12:00:00+00:00",
        prompt_steps_bytes=extended_steps,
    )
    publish_hood(sync_target, sidecar, owner, (completed,))
    head = commit(sidecar, "complete local run")
    fixture = ReplayFixture(
        remote,
        sidecar,
        sync_target,
        owner,
        tmp_path / "backup",
        head,
        "",
    )

    report = recover_fixture(fixture, apply=False)
    assert report.error is None
    assert report.refused_divergences == ()

    applied = recover_fixture(fixture, apply=True)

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
    fixture = prepare_stale_replay(tmp_path)
    report = recover_fixture(fixture, apply=False)
    assert report.error is None

    applied = recover_fixture(fixture, apply=True)

    assert applied.error is None
    assert applied.action == REPLAY_APPLY_ACTION_APPLY
    assert applied.outcome is not None
    assert applied.outcome.committed and applied.outcome.pushed
    assert (
        chat_path(fixture.sidecar, fixture.owner, "foo.local").read_bytes()
        == LOCAL_CHAT
    )
    assert (
        chat_path(fixture.sidecar, fixture.owner, "foo.remote").read_bytes()
        == REMOTE_CHAT
    )
    assert (
        chat_path(fixture.sidecar, fixture.owner, "foo.bar--code").read_bytes()
        == SESSION_CHAT
    )
    assert STALE_BROWSING not in readme_path(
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
    assert chat_path(verify, fixture.owner, "foo.local").read_bytes() == LOCAL_CHAT
    assert chat_path(verify, fixture.owner, "foo.remote").read_bytes() == REMOTE_CHAT
    assert (verify / fixture.object_relpath).read_bytes() == PENDING_OBJECT


def test_interrupted_apply_resumes_and_second_apply_is_already_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = prepare_stale_replay(tmp_path)
    recover_fixture(fixture, apply=False)

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("interrupted export pass")

    with monkeypatch.context() as patched:
        patched.setattr(
            "sase.agents_sync._publication_replay_recovery_apply._replay_export_pass",
            boom,
        )
        interrupted = recover_fixture(fixture, apply=True)
        assert interrupted.error is not None
        assert "interrupted export pass" in interrupted.error
        progress = json.loads(
            (fixture.backup / PROGRESS_NAME).read_text(encoding="utf-8")
        )
        assert progress["stage"] == "replaying"
        assert not chat_path(fixture.sidecar, fixture.owner, "foo.local").is_file()

    resumed = recover_fixture(fixture, apply=True)
    assert resumed.error is None
    assert resumed.action == REPLAY_APPLY_ACTION_APPLY
    assert (
        chat_path(fixture.sidecar, fixture.owner, "foo.local").read_bytes()
        == LOCAL_CHAT
    )
    assert (
        chat_path(fixture.sidecar, fixture.owner, "foo.remote").read_bytes()
        == REMOTE_CHAT
    )

    again = recover_fixture(fixture, apply=True)
    assert again.error is None
    assert again.already_complete
    assert again.action == REPLAY_APPLY_ACTION_ALREADY_COMPLETE


def test_apply_refuses_when_head_changes_after_report_only(tmp_path: Path) -> None:
    fixture = prepare_stale_replay(tmp_path)
    report = recover_fixture(fixture, apply=False)
    assert report.error is None
    git(fixture.sidecar, "commit", "--allow-empty", "-m", "head moved after report")

    refused = recover_fixture(fixture, apply=True)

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
    publish_hood(
        sync_target,
        sidecar,
        owner,
        (make_run(owner, "foo", "01", chat=b"bbbb\n"),),
    )
    commit(sidecar, "upstream chat")
    git(sidecar, "push", "origin", "HEAD")

    peer = clone_peer(tmp_path, remote, "peer")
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
    publish_hood(
        peer_target,
        peer,
        owner,
        (make_run(owner, "foo", "01", chat=b"cccc\n"),),
    )
    commit(peer, "upstream also changes chat")
    git(peer, "push", "origin", "HEAD")

    publish_hood(
        sync_target,
        sidecar,
        owner,
        (make_run(owner, "foo", "01", chat=b"aaaaaaaaaa\n"),),
    )
    head = commit(sidecar, "diverging unpublished chat")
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


def test_resumed_replay_refuses_when_upstream_moves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents_sync._publication_replay_recovery_backup import verify_backup

    fixture = prepare_stale_replay(tmp_path)
    recover_fixture(fixture, apply=False)

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("interrupted export pass")

    with monkeypatch.context() as patched:
        patched.setattr(
            "sase.agents_sync._publication_replay_recovery_apply._replay_export_pass",
            boom,
        )
        interrupted = recover_fixture(fixture, apply=True)
        assert interrupted.error is not None

    peer = clone_peer(tmp_path, fixture.remote, "late-peer")
    (peer / "unrelated.txt").write_text("upstream moved on\n", encoding="utf-8")
    git(peer, "add", "-A")
    git(peer, "commit", "-m", "upstream advances during recovery")
    git(peer, "push", "origin", "HEAD")

    resumed = recover_fixture(fixture, apply=True)

    assert resumed.action == REPLAY_APPLY_ACTION_REFUSE
    assert resumed.error is not None
    assert "upstream moved" in resumed.error
    assert not resumed.already_complete
    assert verify_backup(fixture.backup) == (True, None)
    progress = json.loads((fixture.backup / PROGRESS_NAME).read_text(encoding="utf-8"))
    assert progress["stage"] != "complete"
