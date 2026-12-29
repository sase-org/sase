"""A project renamed from ``FORMER`` to ``CURRENT``, with link state under both.

Names are public so test modules can import them without crossing the
private-name boundary.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from sase.core.paths import sase_projects_dir
from sase.core.rust import require_rust_binding
from sase.linked_repos import hidden_sidecar_clone_dir
from sase.sdd._artifact_link_event_local_store import artifact_link_local_event_root
from sase.sdd._artifact_link_project_identity import (
    ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH,
    adopted_project_identity,
    local_adoption_path,
)
from sase.sdd.artifact_link_outbox import append_artifact_link_outbox_event
from sase.sdd.artifact_link_store import ArtifactLinkStore
from tests._conftest_environment import redirect_sase_home
from tests.sdd._artifact_link_event_store_test_helpers import write_event
from tests.sdd._artifact_link_store_helpers import allow_machine_sidecar_writes
from tests.sdd_store._helpers import clone, commit_all, git, init_bare_repo

CURRENT = "gh_owner__new"
FORMER = "gh_owner__old"
THIRD = "gh_owner__third"

A = "plan:202608/a.md"
B = "plan:202608/b.md"


def put_event(
    operation_id: str,
    key: str = FORMER,
    *,
    source: str = A,
    target: str = B,
    relation: str = "implements",
    description: str = "event-backed link",
    observed: tuple[str, ...] = (),
    created_by: str = "agent:event.athena.worker",
    origin: str = "manual",
) -> dict[str, object]:
    return _event(
        operation_id,
        key,
        {
            "type": "edge-put",
            "edge": _edge(source, relation, target),
            "description": description,
            "observed_operation_ids": list(observed),
        },
        created_by=created_by,
        origin=origin,
    )


def remove_event(
    operation_id: str, key: str, *, observed: tuple[str, ...]
) -> dict[str, object]:
    return _event(
        operation_id,
        key,
        {
            "type": "edge-remove",
            "edge": _edge(A, "implements", B),
            "observed_operation_ids": list(observed),
        },
    )


def _edge(source: str, relation: str, target: str) -> dict[str, object]:
    if relation == "related":
        left, right = sorted((source, target))
        return {
            "kind": "undirected",
            "left_ref": left,
            "relation": relation,
            "right_ref": right,
        }
    return {
        "kind": "directed",
        "source_ref": source,
        "relation": relation,
        "target_ref": target,
    }


def _event(
    operation_id: str,
    key: str,
    kind: Mapping[str, object],
    *,
    created_by: str = "agent:event.athena.worker",
    origin: str = "manual",
) -> dict[str, object]:
    return dict(
        require_rust_binding("artifact_link_event_canonicalize")(
            {
                "schema_version": 1,
                "project_key": key,
                "operation_id": operation_id,
                "created_by": created_by,
                "origin": origin,
                "created_at": "2026-09-09T00:00:00Z",
                "kind": dict(kind),
            }
        )
    )


def register_project(key: str, state: str, workspace: Path) -> None:
    """Write one project spec with an explicit lifecycle state."""

    workspace.mkdir(parents=True, exist_ok=True)
    directory = sase_projects_dir() / key
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{key}.sase").write_text(
        f"WORKSPACE_DIR: {workspace}\nPROJECT_STATE: {state}\n", encoding="utf-8"
    )


def record_bytes(former: str = FORMER, project: str = CURRENT) -> bytes:
    return adopted_project_identity(project, former, None)[1]


def write_record(root: Path, payload: bytes | None = None) -> Path:
    path = root / ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(record_bytes() if payload is None else payload)
    return path


def confirm_locally(former: str = FORMER) -> None:
    path = local_adoption_path(CURRENT)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(record_bytes(former))


def queue_event(
    event: Mapping[str, object],
    *,
    agent: str = "event.athena.worker",
    run_id: str = "run-1",
    now: float | None = None,
) -> None:
    """Queue *event* under its own project key, as that project did."""

    append_artifact_link_outbox_event(
        project_key=str(event["project_key"]),
        agent_name=agent,
        run_id=run_id,
        event=event,
        now=now,
    )


def write_local_event(event: dict[str, object]) -> Path:
    return write_event(artifact_link_local_event_root(str(event["project_key"])), event)


def edges(rows: object) -> set[tuple[str, str, str]]:
    return {
        (str(row["source_ref"]), str(row["relation"]), str(row["target_ref"]))
        for row in rows  # type: ignore[attr-defined]
    }


def plain_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ArtifactLinkStore:
    """A renamed project whose sidecars are plain directories."""

    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    allow_machine_sidecar_writes(monkeypatch)
    register_project(CURRENT, "enabled", tmp_path / "new-ws")
    register_project(FORMER, "disabled", tmp_path / "old-ws")
    roots = {"plan": tmp_path / "plans", "research": tmp_path / "research"}
    for root in roots.values():
        root.mkdir()
    return ArtifactLinkStore(project_key=CURRENT, sidecar_roots=roots)


@dataclass(frozen=True)
class RenamedClones:
    """One machine's hidden clones and the remotes they publish to."""

    store: ArtifactLinkStore
    remotes: dict[str, Path]

    def remote_paths(self, role: str) -> list[str]:
        return git(
            ["ls-tree", "-r", "--name-only", "main"], self.remotes[role]
        ).stdout.splitlines()


def seeded_remotes(
    tmp_path: Path, events: Mapping[str, list[dict[str, object]]]
) -> dict[str, Path]:
    """Create one bare remote per sidecar role holding *events*."""

    remotes: dict[str, Path] = {}
    for role in ("plans", "research"):
        remote = tmp_path / "remotes" / f"{role}.git"
        seed = tmp_path / "seeds" / role
        init_bare_repo(remote)
        clone(remote, seed)
        (seed / "README.md").write_text(f"# {role}\n", encoding="utf-8")
        for event in events.get(role, []):
            write_event(seed, event)
        commit_all(seed, "seed")
        git(["push", "-u", "origin", "main"], seed)
        remotes[role] = remote
    return remotes


def adopted_clones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, publish: bool = True
) -> RenamedClones:
    """Hidden clones whose adoption is published and confirmed here."""

    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    allow_machine_sidecar_writes(monkeypatch)
    register_project(CURRENT, "enabled", tmp_path / "new-ws")
    register_project(FORMER, "disabled", tmp_path / "old-ws")
    remotes = seeded_remotes(tmp_path, {})
    roots: dict[str, Path] = {}
    for role, remote in remotes.items():
        root = Path(hidden_sidecar_clone_dir(CURRENT, role))
        clone(remote, root)
        write_record(root)
        commit_all(root, "adopt")
        if publish:
            git(["push"], root)
        roots["plan" if role == "plans" else role] = root
    confirm_locally()
    return RenamedClones(ArtifactLinkStore(CURRENT, roots), remotes)
