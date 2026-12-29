"""Former project keys whose artifact-link state a renamed project may read.

A project's key comes from ``owner/repo``, so renaming the repository changes
the key while every stored link event keeps the one it was written under. Each
document sidecar can carry a committed record, ``link-events/PROJECT.json``,
that names the current key and the former ones. It is stated, never guessed,
because a key mismatch can also mean the wrong store.

The shared record explains the events in its own sidecar and nothing else.
Reading a former project's private directory on this machine also needs a local
confirmation and a former project that is still registered here as disabled.
sase-core owns the record's rules; this module only finds and reads the files.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
import subprocess
from typing import TYPE_CHECKING, Any

from sase.core.paths import sase_projects_dir, validate_sase_project_name
from sase.core.rust import require_rust_binding

if TYPE_CHECKING:
    from sase.sdd._artifact_link_store_impl import ArtifactLinkStore

ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH = Path("link-events") / "PROJECT.json"
_LOCAL_CONFIRMATION_FILENAME = "artifact-link-project-identity.json"


class _ArtifactLinkProjectIdentityError(RuntimeError):
    """A project identity record is unreadable, unsafe, or names another project."""


@dataclass(frozen=True, slots=True)
class ArtifactLinkProjectIdentity:
    """The project keys one store accepts, resolved for one operation."""

    project_key: str
    accepted_by_root: Mapping[Path, tuple[str, ...]] = field(default_factory=dict)
    root_problems: tuple[tuple[Path, str], ...] = ()
    local_former_keys: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()

    def accepted_keys(self, root: Path) -> tuple[str, ...]:
        """Return the keys accepted under one resolved sidecar *root*."""

        return self.accepted_by_root.get(root, (self.project_key,))

    @property
    def shared_former_keys(self) -> tuple[str, ...]:
        """Return every former key that some sidecar's record names."""

        return tuple(
            sorted(
                {key for keys in self.accepted_by_root.values() for key in keys}
                - {self.project_key}
            )
        )


def adopt_project_command(former_key: str) -> str:
    """Return the command that previews adopting *former_key*."""

    return f"sase artifact link adopt-project {former_key}"


def read_artifact_link_project_identity(root: Path) -> dict[str, Any] | None:
    """Return one sidecar's validated identity record, or ``None`` without one."""

    resolved = root.expanduser().resolve(strict=False)
    return _read_record(resolved, ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH)


def accepted_artifact_link_project_keys(
    root: Path, project_key: str
) -> tuple[str, ...]:
    """Return the keys *root* accepts for *project_key*, current key first."""

    return _accepted_keys(project_key, read_artifact_link_project_identity(root))


def adopted_project_identity(
    project_key: str,
    former_key: str,
    existing: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], bytes, bool]:
    """Return the record adopting *former_key*, its bytes, and whether it changed."""

    try:
        adoption = require_rust_binding("artifact_link_project_identity_adopt")(
            project_key,
            former_key,
            None if existing is None else dict(existing),
        )
    except (TypeError, ValueError) as exc:
        raise _ArtifactLinkProjectIdentityError(str(exc)) from exc
    return (
        dict(adoption["record"]),
        str(adoption["canonical_json"]).encode("utf-8"),
        bool(adoption["changed"]),
    )


def resolve_artifact_link_project_identity(
    project_key: str,
    sidecar_roots: Mapping[str, Path],
) -> ArtifactLinkProjectIdentity:
    """Resolve which keys each sidecar, and this machine, may read.

    A bad record is returned as a root problem instead of raised, so a caller
    can report it as a finding. Any doubt about a former project's private
    state leaves that state alone and says why in ``diagnostics``.
    """

    accepted: dict[Path, tuple[str, ...]] = {}
    problems: list[tuple[Path, str]] = []
    observed: list[Path] = []
    for raw_root in sidecar_roots.values():
        root = raw_root.expanduser().resolve(strict=False)
        if root in accepted or not root.is_dir():
            continue
        observed.append(root)
        try:
            accepted[root] = accepted_artifact_link_project_keys(root, project_key)
        except _ArtifactLinkProjectIdentityError as exc:
            accepted[root] = (project_key,)
            problems.append((root, str(exc)))
    identity = ArtifactLinkProjectIdentity(
        project_key=project_key,
        accepted_by_root=accepted,
        root_problems=tuple(problems),
    )
    shared = identity.shared_former_keys
    if not shared:
        return identity
    everywhere = {
        key for key in shared if all(key in accepted[root] for root in observed)
    }
    local_keys, diagnostics = _confirmed_local_keys(
        project_key,
        shared,
        recorded_everywhere=frozenset() if problems else frozenset(everywhere),
    )
    return ArtifactLinkProjectIdentity(
        project_key=project_key,
        accepted_by_root=accepted,
        root_problems=tuple(problems),
        local_former_keys=local_keys,
        diagnostics=diagnostics,
    )


def former_queue_problem(store: ArtifactLinkStore, former_key: str) -> str | None:
    """Return why *former_key*'s queue may not be published yet, if anything.

    Every configured document sidecar must have the adoption on its remote.
    Publishing sooner would give another machine an event it must reject.
    """

    identity = resolve_artifact_link_project_identity(
        store.project_key, store.sidecar_roots
    )
    if former_key not in identity.local_former_keys:
        reason = "; ".join(identity.diagnostics) or "it is not confirmed here"
        return f"former project queue {former_key} was left alone: {reason}"
    unresolved = sorted(store.unresolved_document_kinds)
    if unresolved:
        return (
            f"former project queue {former_key} waits for unavailable document "
            f"sidecars: {', '.join(unresolved)}"
        )
    unpublished = sorted(
        kind
        for kind, root in store.sidecar_roots.items()
        if not _adoption_is_published(root, store.project_key, former_key)
    )
    if unpublished:
        return (
            f"former project queue {former_key} waits for its published adoption "
            f"in: {', '.join(unpublished)}"
        )
    return None


def require_events_accepted(
    store: ArtifactLinkStore,
    destinations: Mapping[str, Iterable[Path]],
) -> None:
    """Refuse a publication unless every destination accepts its event's key.

    *destinations* maps each incoming event key to the roots that must store
    those events. This runs before the publisher writes anything.
    """

    for event_key, roots in destinations.items():
        for root in roots:
            if event_key not in accepted_artifact_link_project_keys(
                root, store.project_key
            ):
                raise _ArtifactLinkProjectIdentityError(
                    f"{root} does not accept link events under project key "
                    f"{event_key!r}; if the project was renamed, preview "
                    f"`{adopt_project_command(event_key)}`"
                )
        if event_key == store.project_key:
            continue
        problem = former_queue_problem(store, event_key)
        if problem is not None:
            raise _ArtifactLinkProjectIdentityError(problem)


def former_project_directory(former_key: str) -> Path | None:
    """Return a former project's state directory, or ``None`` when it has none.

    Raises when the directory or its link state is a symlink, because the key
    must select exactly that project's own files.
    """

    try:
        validate_sase_project_name(former_key)
    except ValueError as exc:
        raise _ArtifactLinkProjectIdentityError(str(exc)) from exc
    projects = sase_projects_dir()
    directory = projects / former_key
    if directory.is_symlink():
        raise _ArtifactLinkProjectIdentityError(f"{directory} is a symlink")
    if not directory.is_dir():
        return None
    if directory.resolve(strict=False).parent != projects.resolve(strict=False):
        raise _ArtifactLinkProjectIdentityError(f"{directory} escapes {projects}")
    from sase.sdd._artifact_link_outbox_types import (
        ARTIFACT_LINK_OUTBOX_FILENAME,
        ARTIFACT_LINK_OUTBOX_PARKED_FILENAME,
    )

    found = False
    for relative in (
        Path("link-events") / "v1",
        Path("link-events") / "quarantine",
        Path(ARTIFACT_LINK_OUTBOX_FILENAME),
        Path(ARTIFACT_LINK_OUTBOX_PARKED_FILENAME),
    ):
        _require_no_symlink(directory, relative)
        found = found or (directory / relative).exists()
    return directory if found else None


def disabled_project_problem(project_key: str) -> str | None:
    """Return why *project_key* is not a registered, disabled project here."""

    try:
        state = _registered_states().get(project_key)
    except Exception as exc:  # noqa: BLE001 - an unknown status gives no access.
        return f"the project registry could not be read: {exc}"
    if state is None:
        return f"{project_key} is not a registered project here"
    if state != "disabled":
        return f"{project_key} is {state}, so this may be its own state"
    return None


def local_adoption_path(project_key: str) -> Path:
    """Return where this machine records the former keys it confirmed."""

    validate_sase_project_name(project_key)
    return sase_projects_dir() / project_key / _LOCAL_CONFIRMATION_FILENAME


def read_local_adoption(project_key: str) -> dict[str, Any] | None:
    """Return this machine's confirmation record for *project_key*, if any."""

    path = local_adoption_path(project_key)
    return _read_record(path.parent, Path(path.name))


def _confirmed_local_keys(
    project_key: str,
    shared: tuple[str, ...],
    *,
    recorded_everywhere: frozenset[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    confirmed: tuple[str, ...] = ()
    confirmation_problem: str | None = None
    try:
        confirmed = _accepted_keys(project_key, read_local_adoption(project_key))
    except _ArtifactLinkProjectIdentityError as exc:
        confirmation_problem = str(exc)
    keys: list[str] = []
    diagnostics: list[str] = []
    for key in shared:
        try:
            if former_project_directory(key) is None:
                continue
            problem = _local_access_problem(
                key,
                confirmed=confirmed,
                confirmation_problem=confirmation_problem,
                recorded_everywhere=recorded_everywhere,
            )
        except _ArtifactLinkProjectIdentityError as exc:
            problem = str(exc)
        if problem is None:
            keys.append(key)
        else:
            diagnostics.append(f"link state under former key {key} not read: {problem}")
    return tuple(keys), tuple(diagnostics)


def _local_access_problem(
    key: str,
    *,
    confirmed: tuple[str, ...],
    confirmation_problem: str | None,
    recorded_everywhere: frozenset[str],
) -> str | None:
    if key not in recorded_everywhere:
        return "not every document sidecar here has a valid record of it yet"
    if confirmation_problem is not None:
        return confirmation_problem
    if key not in confirmed:
        return f"not confirmed on this machine; preview `{adopt_project_command(key)}`"
    return disabled_project_problem(key)


def _registered_states() -> dict[str, str]:
    """Return every registered project's exact key and lifecycle state."""

    from sase.core.project_lifecycle_facade import list_project_records

    return {
        record.project_name: record.state
        for record in list_project_records(sase_projects_dir(), "all")
    }


def _accepted_keys(
    project_key: str, record: Mapping[str, Any] | None
) -> tuple[str, ...]:
    if record is None:
        return (project_key,)
    try:
        keys = require_rust_binding("artifact_link_project_identity_accepted_keys")(
            project_key, dict(record)
        )
    except (TypeError, ValueError) as exc:
        raise _ArtifactLinkProjectIdentityError(str(exc)) from exc
    return tuple(str(key) for key in keys)


def _read_record(root: Path, relative: Path) -> dict[str, Any] | None:
    path = root / relative
    if not path.is_symlink() and not path.exists():
        return None
    _require_no_symlink(root, relative)
    if not path.is_file():
        raise _ArtifactLinkProjectIdentityError(f"{path} is not a regular file")
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise _ArtifactLinkProjectIdentityError(
            f"could not read {path}: {exc}"
        ) from exc
    return _parse_record(payload, source=str(path))


def _parse_record(payload: bytes, *, source: str) -> dict[str, Any]:
    try:
        return dict(
            require_rust_binding("artifact_link_project_identity_parse")(
                payload.decode("utf-8")
            )
        )
    except (TypeError, ValueError) as exc:
        raise _ArtifactLinkProjectIdentityError(
            f"{source} is not a valid project identity record: {exc}"
        ) from exc


def _require_no_symlink(root: Path, relative: Path) -> None:
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise _ArtifactLinkProjectIdentityError(f"{current} is a symlink")


def _adoption_is_published(root: Path, project_key: str, former_key: str) -> bool:
    """Return whether *root*'s upstream branch already names *former_key*."""

    relative = ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH.as_posix()
    try:
        result = subprocess.run(
            ["git", "show", f"@{{upstream}}:{relative}"],
            cwd=root,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    try:
        record = _parse_record(result.stdout, source=f"{root}@{{upstream}}")
        return former_key in _accepted_keys(project_key, record)
    except _ArtifactLinkProjectIdentityError:
        return False


__all__ = [
    "ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH",
    "ArtifactLinkProjectIdentity",
    "accepted_artifact_link_project_keys",
    "adopt_project_command",
    "adopted_project_identity",
    "disabled_project_problem",
    "former_project_directory",
    "former_queue_problem",
    "local_adoption_path",
    "read_artifact_link_project_identity",
    "read_local_adoption",
    "require_events_accepted",
    "resolve_artifact_link_project_identity",
]
