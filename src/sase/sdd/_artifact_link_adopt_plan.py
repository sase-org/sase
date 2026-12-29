"""Plan the adoption of a renamed project's former key.

The plan reads the machine's hidden document-sidecar clones as they are and
writes nothing: no pull, no lock file, no Git index refresh. It checks the
whole store in memory as it would read after the adoption, so a conflict is
found before any record is written. Apply builds the same plan again under the
locks and compares tokens.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import subprocess
from typing import Any

from sase._git_remote import git_remotes_match
from sase.core.paths import sase_projects_dir
from sase.sdd._artifact_link_event_store import (
    ARTIFACT_LINK_EVENT_DIR,
    ArtifactLinkEventSnapshot,
    ArtifactLinkEventStoreAdapter,
)
from sase.sdd._artifact_link_outbox_parked import read_artifact_link_parked_entries
from sase.sdd._artifact_link_project_identity import (
    ArtifactLinkProjectIdentity,
    accepted_artifact_link_project_keys,
    adopted_project_identity,
    disabled_project_problem,
    former_project_directory,
    read_artifact_link_project_identity,
    read_local_adoption,
)
from sase.sdd._store_types import document_sidecar_roles

_ADOPT_TOKEN_PREFIX = "adopt-"


class ArtifactLinkAdoptError(RuntimeError):
    """The adoption was refused, or could not be published and confirmed."""


@dataclass(frozen=True, slots=True)
class AdoptSidecar:
    """One configured document sidecar and its hidden clone on this machine."""

    role: str
    root: Path
    remote_url: str


@dataclass(frozen=True, slots=True)
class AdoptRole:
    """What adoption finds in one sidecar, and the record it would hold."""

    sidecar: AdoptSidecar
    head: str
    events_tree: str | None
    event_counts: Mapping[str, int]
    record: bytes
    record_changed: bool

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "event_counts": dict(self.event_counts),
            "events_tree": self.events_tree,
            "head": self.head,
            "record": json.loads(self.record),
            "record_changed": self.record_changed,
            "remote_url": self.sidecar.remote_url,
            "role": self.sidecar.role,
        }


@dataclass(frozen=True, slots=True)
class _FormerLocalState:
    """Link state the former project still has on this machine."""

    local_events: int = 0
    queued_events: int = 0
    parked_events: int = 0


@dataclass(frozen=True, slots=True)
class ArtifactLinkAdoptPlan:
    """A checked adoption, ready to preview or apply."""

    project_key: str
    project_name: str
    former_key: str
    former_name: str
    roles: tuple[AdoptRole, ...]
    former_local: _FormerLocalState
    local_confirmed: bool
    quarantine_findings: tuple[str, ...]

    @property
    def changed_roles(self) -> tuple[AdoptRole, ...]:
        return tuple(role for role in self.roles if role.record_changed)

    @property
    def complete(self) -> bool:
        return self.local_confirmed and not self.changed_roles

    @property
    def token(self) -> str:
        """Return the preview token over keys, remotes, heads and records.

        Local counts are left out, since a queue may move between the preview
        and the apply without changing what would be published.
        """

        payload = {
            "former_key": self.former_key,
            "project_key": self.project_key,
            "roles": [
                {
                    "head": role.head,
                    "record": role.record.decode("utf-8"),
                    "remote_url": role.sidecar.remote_url,
                    "role": role.sidecar.role,
                }
                for role in self.roles
            ],
        }
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return f"{_ADOPT_TOKEN_PREFIX}{digest[:16]}"

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "complete": self.complete,
            "former_local": {
                "local_events": self.former_local.local_events,
                "parked_events": self.former_local.parked_events,
                "queued_events": self.former_local.queued_events,
            },
            "former_project": {"key": self.former_key, "name": self.former_name},
            "local_confirmed": self.local_confirmed,
            "project": {"key": self.project_key, "name": self.project_name},
            "quarantine_findings": list(self.quarantine_findings),
            "roles": [role.to_json_dict() for role in self.roles],
            "token": self.token,
        }


def configured_adopt_sidecars(
    project_key: str, workspace: Path
) -> tuple[AdoptSidecar, ...]:
    """Return every configured document sidecar's existing hidden clone.

    Nothing is cloned or pulled. A sidecar without a clone stops the preview,
    because adopting in only some of them would leave the store split.
    """

    from sase.linked_repos import hidden_sidecar_clone_dir
    from sase.sdd.store import resolve_sdd_store
    from sase.workspace_provider.store import PRIMARY_WORKSPACE_NUM

    store = resolve_sdd_store(workspace, PRIMARY_WORKSPACE_NUM)
    if not store.is_sidecar_storage:
        raise ArtifactLinkAdoptError("this project has no document sidecars")
    sidecars: list[AdoptSidecar] = []
    for role in document_sidecar_roles(store.split_sidecar_roles(), include_plans=True):
        remote_url = store.remote_url_for_kind(role)
        if remote_url is None:
            raise ArtifactLinkAdoptError(f"sidecar {role} has no configured remote")
        root = Path(hidden_sidecar_clone_dir(project_key, role))
        if not (root / ".git").is_dir():
            raise ArtifactLinkAdoptError(
                f"sidecar {role} has no machine clone at {root} yet; the "
                "artifact_link_backfill job creates it"
            )
        sidecars.append(AdoptSidecar(role, root.resolve(strict=False), remote_url))
    return tuple(sidecars)


def plan_artifact_link_adoption(
    project_key: str,
    former_key: str,
    sidecars: Iterable[AdoptSidecar],
    *,
    lock_queues: bool = False,
) -> ArtifactLinkAdoptPlan:
    """Check one adoption against the store as it would read afterwards."""

    if former_key == project_key:
        raise ArtifactLinkAdoptError(f"{former_key} is already this project's key")
    names = _project_names(project_key)
    roles: list[AdoptRole] = []
    accepted: dict[Path, tuple[str, ...]] = {}
    evidence = False
    for sidecar in sidecars:
        head = _require_ready_clone(sidecar)
        existing = read_artifact_link_project_identity(sidecar.root)
        named = former_key in accepted_artifact_link_project_keys(
            sidecar.root, project_key
        )
        record, payload, changed = adopted_project_identity(
            project_key, former_key, existing
        )
        accepted[sidecar.root] = (project_key, *record["former_project_keys"])
        counts = _event_counts(project_key, sidecar, accepted[sidecar.root])
        evidence = evidence or named or counts.get(former_key, 0) > 0
        roles.append(
            AdoptRole(
                sidecar=sidecar,
                head=head,
                events_tree=_tree_id(sidecar.root, head),
                event_counts=counts,
                record=payload,
                record_changed=changed,
            )
        )
    if not roles:
        raise ArtifactLinkAdoptError("this project has no document sidecars")
    if not evidence:
        raise ArtifactLinkAdoptError(
            f"no shared link event or record names {former_key}, so nothing shows "
            "that this project used that key"
        )
    problem = disabled_project_problem(former_key)
    if problem is not None:
        raise ArtifactLinkAdoptError(problem)

    has_local_state = former_project_directory(former_key) is not None
    snapshot = ArtifactLinkEventStoreAdapter(
        project_key,
        {role.sidecar.role: role.sidecar.root for role in roles},
        identity=ArtifactLinkProjectIdentity(
            project_key=project_key,
            accepted_by_root=accepted,
            local_former_keys=(former_key,) if has_local_state else (),
        ),
        lock_queues=lock_queues,
    ).snapshot(strict=False)
    parked = {
        key: tuple(
            item.entry.id
            for item in read_artifact_link_parked_entries(key, lock=lock_queues)
        )
        for key in (project_key, *((former_key,) if has_local_state else ()))
    }
    _require_readable_store(snapshot, parked)
    local_record = read_local_adoption(project_key)
    _record, _payload, unconfirmed = adopted_project_identity(
        project_key, former_key, local_record
    )
    return ArtifactLinkAdoptPlan(
        project_key=project_key,
        project_name=names.get(project_key, project_key),
        former_key=former_key,
        former_name=names.get(former_key, former_key),
        roles=tuple(roles),
        former_local=_former_local_state(snapshot, former_key, parked),
        local_confirmed=not unconfirmed,
        quarantine_findings=tuple(
            finding.render() for finding in snapshot.quarantine_findings
        ),
    )


def adopt_git(root: Path, *args: str) -> str:
    """Run one read-only Git command that takes no optional lock."""

    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", *args],
            cwd=root,
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ArtifactLinkAdoptError(f"git {args[0]} failed in {root}: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ArtifactLinkAdoptError(
            f"git {args[0]} failed in {root}: {detail or 'no output'}"
        )
    return result.stdout.decode("utf-8", errors="replace").strip()


def _require_ready_clone(sidecar: AdoptSidecar) -> str:
    """Return the clone's head once its remote, branch and tree are safe."""

    root, role = sidecar.root, sidecar.role
    for direction in ((), ("--push",)):
        urls = adopt_git(
            root, "remote", "get-url", *direction, "--all", "origin"
        ).splitlines()
        if len(urls) != 1 or not git_remotes_match(urls[0], sidecar.remote_url):
            raise ArtifactLinkAdoptError(
                f"the {role} clone's origin is not its configured remote "
                f"{sidecar.remote_url}"
            )
    branch = adopt_git(root, "symbolic-ref", "--short", "HEAD")
    upstream = adopt_git(root, "rev-parse", "--abbrev-ref", "@{upstream}")
    if upstream != f"origin/{branch}":
        raise ArtifactLinkAdoptError(
            f"the {role} clone's branch {branch} tracks {upstream}, not origin/{branch}"
        )
    if adopt_git(root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise ArtifactLinkAdoptError(f"the {role} clone has uncommitted changes")
    if adopt_git(root, "rev-list", "--max-count=1", "@{upstream}..HEAD"):
        raise ArtifactLinkAdoptError(
            f"the {role} clone has commits that are not published"
        )
    return adopt_git(root, "rev-parse", "HEAD")


def _tree_id(root: Path, head: str) -> str | None:
    listed = adopt_git(root, "ls-tree", "-d", head, ARTIFACT_LINK_EVENT_DIR)
    return listed.split()[2] if listed else None


def _event_counts(
    project_key: str, sidecar: AdoptSidecar, accepted: tuple[str, ...]
) -> dict[str, int]:
    """Count one sidecar's events by project key, refusing unrelated keys."""

    snapshot = ArtifactLinkEventStoreAdapter(
        project_key,
        {sidecar.role: sidecar.root},
        identity=ArtifactLinkProjectIdentity(
            project_key=project_key, accepted_by_root={sidecar.root: accepted}
        ),
        lock_queues=False,
    ).snapshot(include_pending=False, strict=False)
    unrelated = [
        finding.message
        for finding in snapshot.validation_findings
        if finding.kind == "project-mismatch"
    ]
    if unrelated:
        raise ArtifactLinkAdoptError(f"{sidecar.role}: {'; '.join(unrelated)}")
    counts = Counter(
        str(candidate.event["project_key"])
        for candidate in snapshot.candidates
        if candidate.root == str(sidecar.root)
    )
    return dict(sorted(counts.items()))


def _require_readable_store(
    snapshot: ArtifactLinkEventSnapshot, parked: Mapping[str, tuple[str, ...]]
) -> None:
    """Refuse when the adopted store would not reduce cleanly.

    Collision checks group by project key, but the reducer needs operation ids
    to be unique across keys. A parked entry can return to the queue later, so
    it counts too.
    """

    keys_by_operation: dict[str, set[str]] = {}
    for candidate in snapshot.candidates:
        keys_by_operation.setdefault(str(candidate.event["operation_id"]), set()).add(
            str(candidate.event["project_key"])
        )
    for key, operation_ids in parked.items():
        for operation_id in operation_ids:
            keys_by_operation.setdefault(operation_id, set()).add(key)
    reused = sorted(
        operation_id
        for operation_id, keys in keys_by_operation.items()
        if len(keys) > 1
    )
    if reused:
        shown = ", ".join(reused[:3])
        raise ArtifactLinkAdoptError(
            f"{len(reused)} operation ID(s) are used under more than one project "
            f"key: {shown}"
        )
    if not snapshot.healthy:
        problems = snapshot.blocking_problem_messages
        raise ArtifactLinkAdoptError(
            f"the store would have {len(problems)} blocking problem(s): "
            + "; ".join(problems[:4])
        )


def _former_local_state(
    snapshot: ArtifactLinkEventSnapshot,
    former_key: str,
    parked: Mapping[str, tuple[str, ...]],
) -> _FormerLocalState:
    former = [
        candidate
        for candidate in snapshot.candidates
        if candidate.event["project_key"] == former_key
    ]
    return _FormerLocalState(
        local_events=sum(
            (candidate.source_locator or "").startswith("local:")
            for candidate in former
        ),
        queued_events=sum(candidate.tier == "pending" for candidate in former),
        parked_events=len(parked.get(former_key, ())),
    )


def _project_names(project_key: str) -> dict[str, str]:
    """Return display names by key, requiring *project_key* to be enabled."""

    from sase.core.project_lifecycle_facade import list_project_records
    from sase.core.project_lifecycle_wire import effective_project_name

    try:
        records = list_project_records(sase_projects_dir(), "all")
    except Exception as exc:  # noqa: BLE001 - an unknown status is a refusal.
        raise ArtifactLinkAdoptError(
            f"the project registry could not be read: {exc}"
        ) from exc
    if not any(
        record.project_name == project_key and record.state == "enabled"
        for record in records
    ):
        raise ArtifactLinkAdoptError(f"{project_key} is not an enabled project here")
    return {record.project_name: effective_project_name(record) for record in records}


__all__ = [
    "AdoptRole",
    "AdoptSidecar",
    "ArtifactLinkAdoptError",
    "ArtifactLinkAdoptPlan",
    "adopt_git",
    "configured_adopt_sidecars",
    "plan_artifact_link_adoption",
]
