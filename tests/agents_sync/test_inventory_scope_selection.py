"""Scoped inventories match the full inventory for the requested hoods."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from sase.agents_sync import inventory, inventory_sources
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from tests.agents_sync._inventory_scope_helpers import (
    EXTRA_SHA,
    IDENTITY,
    OWNER,
    UNRELATED_SHA,
    attach_payloads,
    git_probe,
    install_records,
)
from tests.agents_sync.inventory_fixtures import (
    git_log,
    make_target,
    write_artifact,
)


def _session_lane_log(local_name: str, sha: str, committed_at: int) -> str:
    return (
        f"{sha}\x00{committed_at}\x00session lane\x00session lane\n\n"
        f"SASE_AGENT=[alice.athena.{local_name}][2]\n\n"
        "[2]: https://github.com/acme/project--agents/blob/main/"
        f"sessions/alice.athena.{local_name}.md\x00"
    )


def test_empty_requested_hoods_returns_no_work_without_git(tmp_path: Path) -> None:
    target = make_target(tmp_path)
    calls: list[list[str]] = []

    def runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        calls.append(args)
        raise AssertionError("scoped empty inventory must not call git")

    result = inventory.build_project_hood_inventory(
        target,
        IDENTITY,
        git_runner=runner,
        requested_hoods=frozenset(),
    )

    assert result.runs == ()
    assert result.lane_commits == ()
    assert result.diagnostics == ()
    assert calls == []


def test_scoped_inventory_matches_full_selected_hood_and_skips_unrelated_payloads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    target = make_target(tmp_path)
    primary = target.primary_checkout
    selected_live = write_artifact(artifacts, "20260723120001", "foo.bar")
    selected_legacy = write_artifact(artifacts, "20260723120002", "foo.legacy")
    selected_member = write_artifact(artifacts, "20260723120003", "foo.crew--code")
    unrelated = write_artifact(artifacts, "20260723120004", "other.agent")
    unrelated_chat = tmp_path / "unrelated-chat.md"
    unrelated_chat.write_text("UNRELATED CHAT\n")
    attach_payloads(
        unrelated, chat_path=unrelated_chat, commit_sha=UNRELATED_SHA, cwd=primary
    )
    attach_payloads(selected_live, commit_sha=EXTRA_SHA, cwd=primary)
    dismissed = (
        (
            {
                "agent_name": "foo.old",
                "raw_suffix": "20260723110000",
                "status": "DONE",
            },
            "foo-dismissed.json",
        ),
        (
            {
                "agent_name": "other.dismissed",
                "raw_suffix": "20260723110001",
                "status": "DONE",
                "raw_prompt": "UNRELATED DISMISSED PROMPT",
            },
            "other-dismissed.json",
        ),
    )
    install_records(
        monkeypatch,
        (selected_live, selected_legacy, selected_member, unrelated),
        dismissed,
    )
    history_names = (
        "foo.bar",
        "foo.legacy",
        "foo.crew--code",
        "foo.ghost",
        "other.agent",
        "other.ghost",
    )
    log = git_log(history_names) + _session_lane_log("foo.crew", "e" * 40, 20)
    probe = git_probe(
        primary,
        log,
        extra_commits={EXTRA_SHA: (9, "marker"), UNRELATED_SHA: (8, "unrelated")},
    )
    full = inventory.build_project_hood_inventory(
        target, IDENTITY, git_runner=probe.runner
    )
    opened: list[str] = []
    marker_dirs: list[str] = []
    real_read = inventory_sources._read_text_bytes
    real_ref = inventory_sources._read_referenced_text
    real_markers = inventory_sources.commit_markers
    real_commit = inventory_sources.commit_record

    def spy_read(path: Path) -> bytes | None:
        opened.append(str(path))
        return real_read(path)

    def spy_ref(*values: object) -> bytes | None:
        opened.extend(str(value) for value in values if value)
        return real_ref(*values)

    def spy_markers(artifact_dir: Path) -> list[dict[str, object]]:
        marker_dirs.append(str(artifact_dir))
        return real_markers(artifact_dir)

    def spy_commit(repo_root: Path, sha: str, git_runner: object, **kwargs: object):
        opened.append(f"commit:{sha}")
        return real_commit(repo_root, sha, git_runner, **kwargs)

    monkeypatch.setattr(inventory_sources, "_read_text_bytes", spy_read)
    monkeypatch.setattr(inventory_sources, "_read_referenced_text", spy_ref)
    monkeypatch.setattr(inventory_sources, "commit_markers", spy_markers)
    monkeypatch.setattr(inventory_sources, "commit_record", spy_commit)

    scoped = inventory.build_project_hood_inventory(
        target,
        IDENTITY,
        git_runner=probe.runner,
        requested_hoods={"foo"},
    )

    assert {run.local_name for run in scoped.runs} == {
        "foo.bar",
        "foo.legacy",
        "foo.crew--code",
        "foo.old",
        "foo.ghost",
    }
    assert full.hood_runs("foo") == scoped.hood_runs("foo")
    assert full.agent_session_lane_commits("foo") == scoped.agent_session_lane_commits(
        "foo"
    )
    assert "other.agent" not in {run.local_name for run in scoped.runs}
    assert str(unrelated) not in marker_dirs
    assert str(unrelated_chat) not in opened
    assert f"commit:{UNRELATED_SHA}" not in opened
    assert any(str(selected_live) in path for path in marker_dirs)


def test_research_swarm_scoped_inventory_parity_prefixes_and_hydration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    target = make_target(tmp_path)
    primary = target.primary_checkout

    identity = AgentIdentitySnapshot(
        OWNER,
        known_owner_roots=("athena", "alice.athena", "zeus", "bob.zeus"),
    )
    selected_solo = write_artifact(artifacts, "20260723120001", "research.9o.final")
    selected_global = write_artifact(
        artifacts, "20260723120002", "alice.athena.research.9o.worker"
    )
    selected_machine = write_artifact(
        artifacts, "20260723120003", "athena.research.9o.sess--code"
    )
    selected_nested = write_artifact(
        artifacts, "20260723120004", "research.9o.linker.w0--plan"
    )
    similar_prefix = write_artifact(artifacts, "20260723120005", "research.9o2.agent")
    shorter_prefix = write_artifact(artifacts, "20260723120006", "research.9.agent")
    fallback_dot = write_artifact(artifacts, "20260723120007", "research.9o--code.sub")
    fallback_root = write_artifact(artifacts, "20260723120008", "research--plan.9o")
    other_swarm = write_artifact(artifacts, "20260723120009", "research.beta.agent")
    similar_root = write_artifact(artifacts, "20260723120010", "researcher.9o")
    foreign = write_artifact(
        artifacts, "20260723120011", "bob.zeus.research.9o.foreign"
    )

    unrelated_chat = tmp_path / "unrelated-research-chat.md"
    unrelated_chat.write_text("UNRELATED RESEARCH CHAT\n", encoding="utf-8")
    for artifact in (
        similar_prefix,
        shorter_prefix,
        fallback_dot,
        fallback_root,
        other_swarm,
        similar_root,
    ):
        attach_payloads(
            artifact, chat_path=unrelated_chat, commit_sha=UNRELATED_SHA, cwd=primary
        )
    attach_payloads(selected_solo, commit_sha=EXTRA_SHA, cwd=primary)

    dismissed = tuple(
        (
            {"agent_name": agent, "raw_suffix": f"2026072311000{i}", "status": "DONE"},
            filename,
        )
        for i, (agent, filename) in enumerate(
            (
                ("alice.athena.research.9o.old", "9o-dismissed.json"),
                ("research.9o--code.sub", "fallback-dismissed.json"),
                ("research.9o2.old", "9o2-dismissed.json"),
                ("researcher.9o", "researcher-dismissed.json"),
            )
        )
    )
    all_artifacts = (
        selected_solo,
        selected_global,
        selected_machine,
        selected_nested,
        similar_prefix,
        shorter_prefix,
        fallback_dot,
        fallback_root,
        other_swarm,
        similar_root,
        foreign,
    )
    install_records(monkeypatch, all_artifacts, dismissed)
    log = (
        git_log(
            (
                "alice.athena.research.9o.final",
                "athena.research.9o.worker",
                "research.9o.ghost",
                "research.9o--code.sub",
                "research--plan.9o",
                "researcher.9o",
            )
        )
        + _session_lane_log("research.9o.sess", "e" * 40, 20)
        + _session_lane_log("research.9o.linker.w0", "f" * 40, 21)
        + _session_lane_log("research", "d" * 40, 22)
    )
    probe = git_probe(
        primary,
        log,
        extra_commits={EXTRA_SHA: (9, "marker"), UNRELATED_SHA: (8, "unrelated")},
    )
    full = inventory.build_project_hood_inventory(
        target,
        AgentIdentitySnapshot(OWNER),
        git_runner=probe.runner,
    )

    marker_dirs: list[str] = []
    real_markers = inventory_sources.commit_markers

    def spy_markers(artifact_dir: Path) -> list[dict[str, object]]:
        marker_dirs.append(str(artifact_dir))
        return real_markers(artifact_dir)

    monkeypatch.setattr(inventory_sources, "commit_markers", spy_markers)

    scoped_9o = inventory.build_project_hood_inventory(
        target,
        identity,
        git_runner=probe.runner,
        requested_hoods={"research.9o"},
    )

    assert {run.local_name for run in scoped_9o.runs} == {
        "research.9o.final",
        "research.9o.worker",
        "research.9o.sess--code",
        "research.9o.linker.w0--plan",
        "research.9o.old",
        "research.9o.ghost",
    }
    assert any("skipped unclassified record" in line for line in scoped_9o.diagnostics)
    assert full.hood_runs("research.9o") == scoped_9o.hood_runs("research.9o")
    assert full.agent_session_lane_commits(
        "research.9o"
    ) == scoped_9o.agent_session_lane_commits("research.9o")
    for skipped_dir in (
        similar_prefix,
        shorter_prefix,
        fallback_dot,
        fallback_root,
        other_swarm,
        similar_root,
        foreign,
    ):
        assert str(skipped_dir) not in marker_dirs

    # Fallback syntax and bare root remain in ``research``, never ``research.9o``.
    install_records(
        monkeypatch,
        (
            selected_solo,
            fallback_dot,
            fallback_root,
            similar_root,
        ),
        dismissed,
    )
    scoped_root = inventory.build_project_hood_inventory(
        target,
        identity,
        git_runner=probe.runner,
        requested_hoods={"research"},
    )
    assert {run.local_name for run in scoped_root.runs} == {
        "research.9o--code.sub",
        "research--plan.9o",
    }
    assert full.hood_runs("research") == scoped_root.hood_runs("research")
