"""Version chips and the launch row for the Agents-tab MEMORY lane.

The hint system carries :class:`MemoryVersionPin` entries (one per hint
number) so a row whose chip resolved to a committed version opens the
pager pinned to the version read, and the launch row opens the recorded
root bundle for explicit runs or ``AGENTS.md`` at the launch version (or
its not-in-git snapshot) for native, fallback, and pre-E3 runs.

Each audited memory read carries the blob OID the agent actually saw
(``MemoryReadEvent.blob_oid`` for a single note, ``included_blob_oids``
pairs for a batch). Resolving each blob through
``AceMemoryHistory.version_for_blob`` tells whether that version is still
current. The launch row prefers the recorded root bundle when the launch
manifest's delivery is ``explicit``; otherwise it resolves the workspace
root ``AGENTS.md`` from launch evidence (``agent_meta.json``) instead of
from time.

All I/O runs on the caller's (worker) thread; every failure omits its
chip or row rather than raising.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.text import Text

CHIP_NOW_STYLE = "dim"
CHIP_PAST_STYLE = "#9d7cd8"
CHIP_UNCOMMITTED_STYLE = "#FFAF00"
CHIP_UNAVAILABLE_STYLE = "dim"

LAUNCH_GLYPH = "◇"


@dataclass(frozen=True)
class MemoryVersionChip:
    """One resolved version chip: text plus its Rich style."""

    text: str
    style: str

    def as_text(self) -> Text:
        """Return this chip as a Rich ``Text`` span."""
        return Text(f"  {self.text}", style=self.style)


@dataclass(frozen=True)
class MemoryLaunchRow:
    """The resolved as-launched instruction row.

    ``kind="bundle"`` is the recorded root bundle for an explicit run.
    ``kind="snapshot"`` is the workspace ``AGENTS.md`` snapshot used for
    native, fallback, and pre-E3 runs.
    """

    display: str
    chip: MemoryVersionChip | None
    blob_oid: str | None
    ordinal: int | None
    unavailable: bool = False
    kind: str = "snapshot"
    snapshot_path: str | None = None
    logical_filename: str | None = None


@dataclass(frozen=True)
class MemoryVersionPin:
    """A hint-numbered, version-pinned memory pager target.

    ``revision`` is a resolved ``vN`` ordinal selector (never a blob, so
    old wheels open it too). ``snapshot_path`` carries the not-in-git
    snapshot file for launch rows whose bytes were never committed;
    ``snapshot_title`` is its read-only document title.
    """

    scope_key: str
    repo_root: str
    subject: str
    revision: str
    title: str
    snapshot_path: str | None = None
    snapshot_title: str | None = None
    logical_filename: str | None = None


def _chip_for_result(
    result: dict[str, Any] | str | None,
) -> MemoryVersionChip | None:
    """Return the per-read chip for a ``version_for_blob`` result.

    ``None`` (no blob, ambiguous prefix, unresolvable scope) renders no
    chip. A ``LookupError``-style miss is the caller's amber
    ``uncommitted`` chip; pass ``"uncommitted"`` as *result* for it.
    """
    if result is None:
        return None
    if result == "uncommitted":
        return MemoryVersionChip("◌ uncommitted at read", CHIP_UNCOMMITTED_STYLE)
    if not isinstance(result, dict):
        return None
    try:
        ordinal = int(result.get("ordinal", 0) or 0)
        newer_count = int(result.get("newer_count", 0) or 0)
        now_matches = bool(result.get("now_matches", False))
    except (AttributeError, TypeError, ValueError):
        return None
    if now_matches:
        return MemoryVersionChip("≡ now", CHIP_NOW_STYLE)
    if newer_count > 0:
        return MemoryVersionChip(f"v{ordinal} ⟲ {newer_count} newer", CHIP_PAST_STYLE)
    if ordinal > 0:
        return MemoryVersionChip(f"v{ordinal}", CHIP_PAST_STYLE)
    return None


def _aggregate_chip(
    results: list[dict[str, Any] | None | str],
) -> MemoryVersionChip | None:
    """Return one aggregate chip for a batch read's per-target results."""
    counted = [item for item in results if item is not None]
    if not counted:
        return None
    changed = sum(
        1
        for item in counted
        if item == "uncommitted"
        or (isinstance(item, dict) and not bool(item.get("now_matches", False)))
    )
    total = len(counted)
    if changed == 0:
        return MemoryVersionChip("≡ now", CHIP_NOW_STYLE)
    return MemoryVersionChip(f"⟲ {changed} of {total} changed", CHIP_PAST_STYLE)


def scope_for_event(event: Any, service: Any, target: str = "") -> Any | None:
    """Return the history scope that holds one *target* of a read, or ``None``.

    Another project's memory resolves from the checkout that was read, then
    from that project's registered checkout. A home note uses the home scope.
    The reader's own memory uses the same ``content_root`` resolution as the
    Memory pane's ring: the event's project, falling back to the read's
    ``cwd``. An unresolvable scope omits the chips.
    """
    try:
        target_project = getattr(event, "target_project", None)
        if target_project:
            target_root = getattr(event, "target_root", None)
            root = Path(str(target_root)).expanduser() if target_root else None
            if root is None or not root.is_dir():
                root = _project_checkout(str(target_project))
        elif _is_home_target(event, target):
            return service.home_scope()
        else:
            root = _project_checkout(str(getattr(event, "project", "") or ""))
            cwd = getattr(event, "cwd", "") or ""
            if root is None and cwd:
                root = Path(str(cwd)).expanduser()
        return None if root is None else service.project_scope(root)
    except Exception:
        return None


def _project_checkout(project: str) -> Path | None:
    """Return a project's registered checkout (fail-open)."""
    try:
        from sase.memory.cli_common import resolve_memory_cli_project

        resolved = resolve_memory_cli_project(project)
    except Exception:
        return None
    return None if resolved is None else Path(resolved.project_root)


def _is_home_target(event: Any, target: str) -> bool:
    if getattr(event, "target_project", None) or not getattr(event, "scope_origin", ()):
        return False
    from sase.memory.read_log import HOME_MEMORY_OWNER, memory_read_owner

    return memory_read_owner(event, target) == HOME_MEMORY_OWNER


def core_selector_for_target(target: str, repo_root: Path) -> str:
    """Translate a read target to a core history selector (fail-open)."""
    try:
        from sase.memory.history.cli_history_selectors import (
            translate_history_selector,
        )

        return translate_history_selector(target, repo_root)
    except Exception:
        return target


def resolve_event_chips(
    event: Any,
    *,
    history: Any,
    service: Any,
) -> tuple[MemoryVersionChip | None, list[tuple[str, int | None]]]:
    """Resolve one event's chip plus per-target ``(target, ordinal)`` pins.

    Returns ``(chip, pins)``. Single-note reads yield one per-read chip;
    batch reads yield one aggregate chip. Pins name the resolved ordinal
    for each target with a blob (``None`` when unresolvable) so hints can
    open the pager at the version read.
    """
    pairs = _event_blob_pairs(event)
    if not pairs:
        return None, []
    # A batch reads from at most two scopes: the project's and home's.
    scopes: dict[bool, Any | None] = {}
    for target, _oid in pairs:
        is_home = _is_home_target(event, target)
        if is_home not in scopes:
            scopes[is_home] = scope_for_event(event, service, target)
    if not any(scope is not None for scope in scopes.values()):
        return None, []
    results: list[dict[str, Any] | None | str] = []
    pins: list[tuple[str, int | None]] = []
    for target, oid in pairs:
        if not oid:
            pins.append((target, None))
            continue
        scope = scopes[_is_home_target(event, target)]
        if scope is None:
            pins.append((target, None))
            continue
        repo_root = Path(str(getattr(scope, "repo_root", "") or ""))
        selector = core_selector_for_target(target, repo_root)
        try:
            result = history.version_for_blob(scope, selector, oid)
        except LookupError:
            results.append("uncommitted")
            pins.append((target, None))
            continue
        except Exception:
            pins.append((target, None))
            continue
        results.append(result)
        try:
            pins.append((target, int(result.get("ordinal", 0) or 0) or None))
        except (AttributeError, TypeError, ValueError):
            pins.append((target, None))
    if len(results) == 1 and len(pairs) == 1 and results[0] not in (None,):
        first = results[0]
        chip = _chip_for_result(first if isinstance(first, dict) else first)
        return chip, pins
    chip = _aggregate_chip(results)
    return chip, pins


def _event_blob_pairs(event: Any) -> list[tuple[str, str | None]]:
    """Return ``(target, blob_oid)`` pairs for one read event."""
    included = getattr(event, "included_blob_oids", ()) or ()
    if included:
        pairs: list[tuple[str, str | None]] = []
        for entry in included:
            try:
                target, oid = entry
            except (TypeError, ValueError):
                continue
            pairs.append((str(target), str(oid) if oid else None))
        if pairs:
            return pairs
    selectors = tuple(getattr(event, "selectors", ()) or ())
    targets = list(selectors) or [getattr(event, "canonical_path", "") or ""]
    blob = getattr(event, "blob_oid", None)
    oid = str(blob) if blob else None
    return [(str(target), oid) for target in targets if str(target)]


def _read_launch_evidence(agent: Any) -> dict[str, Any]:
    """Return the parsed ``agent_meta.json`` for *agent* (fail-open)."""
    try:
        artifacts_dir = agent.get_artifacts_dir()
    except Exception:
        return {}
    if not artifacts_dir:
        return {}
    try:
        raw = (Path(str(artifacts_dir)) / "agent_meta.json").read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def resolve_launch_row(
    agent: Any,
    *,
    history: Any,
    service: Any,
) -> MemoryLaunchRow | None:
    """Resolve the as-launched instruction row for *agent*.

    Explicit runs open the recorded root bundle. Native, fallback, and
    pre-E3 runs keep the workspace root ``AGENTS.md`` snapshot (or
    ``workspace_head``). Returns ``None`` when the agent predates evidence
    capture or no scope resolves: those agents show no launch row. A
    snapshot whose bytes match no committed blob yields the not-in-git
    row; gone snapshot bytes yield the unavailable row.
    """
    workspace_dir = getattr(agent, "workspace_dir", None)
    if not workspace_dir:
        return None
    try:
        scope = service.project_scope(Path(str(workspace_dir)))
    except Exception:
        return None
    bundle_row = _launch_row_from_bundle(agent)
    if bundle_row is not None:
        return bundle_row
    evidence = _read_launch_evidence(agent)
    snapshots = evidence.get("instruction_snapshot", ())
    if not isinstance(snapshots, (list, tuple)):
        snapshots = ()
    entry = _root_agents_entry(snapshots, Path(str(workspace_dir)))
    if entry is not None:
        return _launch_row_from_snapshot(entry, scope=scope, history=history)
    head = evidence.get("workspace_head")
    if isinstance(head, str) and head.strip():
        return _launch_row_from_head(head.strip(), scope=scope, history=history)
    return None


def _launch_row_from_bundle(agent: Any) -> MemoryLaunchRow | None:
    """Build the launch row from the recorded root bundle, if explicit."""
    try:
        artifacts_dir = agent.get_artifacts_dir()
    except Exception:
        return None
    if not artifacts_dir:
        return None
    try:
        from sase.instructions.manifests import (
            LaunchRootBundle,
            bundle_size,
            delivery_channel,
            launch_root_bundle,
        )

        located = launch_root_bundle(artifacts_dir)
    except Exception:
        return None
    if not isinstance(located, LaunchRootBundle) or not located.is_explicit:
        return None
    entry = located.entry
    bundle_path = entry.bundle_path
    if bundle_path is None:
        return None
    filename = bundle_path.name
    display = f"Instructions as launched · {filename.removesuffix('.md')}"
    channel = delivery_channel(entry) or "—"
    size = bundle_size(entry)
    if size <= 0 and located.integrity.data is not None:
        size = len(located.integrity.data)
    size_text = f"{size:,}" if size else "0"
    integrity_label = located.integrity.label
    chip_text = f"{channel} · {size_text} · {integrity_label}"
    if integrity_label == "bytes match":
        style = CHIP_NOW_STYLE
    elif integrity_label == "MISMATCH":
        style = CHIP_UNCOMMITTED_STYLE
    else:
        style = CHIP_UNAVAILABLE_STYLE
    return MemoryLaunchRow(
        display=display,
        chip=MemoryVersionChip(chip_text, style),
        blob_oid=None,
        ordinal=None,
        unavailable=integrity_label == "missing",
        kind="bundle",
        snapshot_path=str(bundle_path),
        logical_filename=filename,
    )


def _root_agents_entry(snapshots: Any, workspace_dir: Path) -> dict[str, Any] | None:
    """Return the snapshot entry for the workspace root ``AGENTS.md``."""
    try:
        wanted = (workspace_dir / "AGENTS.md").resolve(strict=False)
    except OSError:
        return None
    for entry in snapshots:
        if not isinstance(entry, dict):
            continue
        raw_path = entry.get("path")
        if not raw_path:
            continue
        try:
            candidate = Path(str(raw_path)).resolve(strict=False)
        except OSError:
            continue
        if candidate == wanted:
            return dict(entry)
    return None


def _launch_row_from_snapshot(
    entry: dict[str, Any], *, scope: Any, history: Any
) -> MemoryLaunchRow | None:
    """Build the launch row from one ``instruction_snapshot`` entry."""
    oid = entry.get("blob_oid")
    blob = str(oid) if isinstance(oid, str) and oid else None
    if not blob:
        return MemoryLaunchRow(
            display="AGENTS.md",
            chip=MemoryVersionChip("snapshot unavailable", CHIP_UNAVAILABLE_STYLE),
            blob_oid=None,
            ordinal=None,
            unavailable=True,
        )
    try:
        result = history.version_for_blob(scope, "AGENTS.md", blob)
    except LookupError:
        chip = MemoryVersionChip("◌ as launched · not in git", CHIP_UNCOMMITTED_STYLE)
        if not _snapshot_bytes_present(blob):
            chip = MemoryVersionChip("snapshot unavailable", CHIP_UNAVAILABLE_STYLE)
            return MemoryLaunchRow(
                display="AGENTS.md",
                chip=chip,
                blob_oid=blob,
                ordinal=None,
                unavailable=True,
            )
        return MemoryLaunchRow(
            display="AGENTS.md", chip=chip, blob_oid=blob, ordinal=None
        )
    except Exception:
        return MemoryLaunchRow(
            display="AGENTS.md",
            chip=MemoryVersionChip("snapshot unavailable", CHIP_UNAVAILABLE_STYLE),
            blob_oid=blob,
            ordinal=None,
            unavailable=True,
        )
    try:
        ordinal = int(result.get("ordinal", 0) or 0)
        newer_count = int(result.get("newer_count", 0) or 0)
        now_matches = bool(result.get("now_matches", False))
    except (AttributeError, TypeError, ValueError):
        return None
    if now_matches:
        chip = MemoryVersionChip("≡ now", CHIP_NOW_STYLE)
    elif newer_count > 0:
        chip = MemoryVersionChip(
            f"v{ordinal} ⟲ {newer_count} newer since launch", CHIP_PAST_STYLE
        )
    else:
        chip = MemoryVersionChip(f"v{ordinal}", CHIP_PAST_STYLE)
    return MemoryLaunchRow(
        display="AGENTS.md", chip=chip, blob_oid=blob, ordinal=ordinal or None
    )


def _launch_row_from_head(
    head: str, *, scope: Any, history: Any
) -> MemoryLaunchRow | None:
    """Build the launch row from a ``workspace_head`` commit fallback."""
    try:
        resolved = history.version_at_commit(scope, "AGENTS.md", head)
    except Exception:
        return None
    version = resolved.get("version") if isinstance(resolved, dict) else None
    if not isinstance(version, dict):
        return None
    try:
        ordinal = int(version.get("ordinal", 0) or 0)
    except (TypeError, ValueError):
        return None
    if ordinal <= 0:
        return None
    blob = version.get("blob_oid")
    blob_oid = str(blob) if isinstance(blob, str) and blob else None
    try:
        timeline = history.timeline(
            scope, "AGENTS.md", include_hidden=True, wait_for_change=True
        )
        committed = [
            int(row.get("ordinal", 0) or 0)
            for row in timeline.get("versions", ())
            if isinstance(row, dict) and int(row.get("ordinal", 0) or 0) > 0
        ]
        newest = max(committed) if committed else ordinal
    except Exception:
        newest = ordinal
    newer_count = max(0, newest - ordinal)
    if newer_count > 0:
        chip = MemoryVersionChip(
            f"v{ordinal} ⟲ {newer_count} newer since launch", CHIP_PAST_STYLE
        )
    else:
        chip = MemoryVersionChip("≡ now", CHIP_NOW_STYLE)
    return MemoryLaunchRow(
        display="AGENTS.md", chip=chip, blob_oid=blob_oid, ordinal=ordinal
    )


def _snapshot_bytes_present(blob: str) -> bool:
    """Return whether the not-in-git snapshot bytes are still stored."""
    try:
        return (Path.home() / ".sase" / "instruction_snapshots" / blob).is_file()
    except OSError:
        return False


__all__ = [
    "CHIP_NOW_STYLE",
    "CHIP_PAST_STYLE",
    "CHIP_UNAVAILABLE_STYLE",
    "CHIP_UNCOMMITTED_STYLE",
    "LAUNCH_GLYPH",
    "MemoryLaunchRow",
    "MemoryVersionChip",
    "MemoryVersionPin",
    "core_selector_for_target",
    "resolve_event_chips",
    "resolve_launch_row",
    "scope_for_event",
]
