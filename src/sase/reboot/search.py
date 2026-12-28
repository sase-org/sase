"""Look for the turns that the end of a boot cut off.

A shutdown leaves notes, and a loss of power leaves nothing. So the search goes
from the surest hint to the slowest look, and each step can be the last one of a
process that runs out of time:

1. ``exact``: the notes of runners that got the signal, the workspace claims, and
   the watched commands.
2. ``index``: the turns that the artifact index does not know to be over.
3. ``disk``: the turns that the index has never heard of.
4. ``relatives``: the other turns that the same processes ran.

Only the files of a turn say which boot it belonged to. The index just names the
directories that are not worth a look.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from sase.reboot.records import TurnRecords, read_turn_records
from sase.reboot.state import RebootState

type _Stage = Literal["exact", "index", "disk", "relatives", "done"]

_STAGES: tuple[_Stage, ...] = ("exact", "index", "disk", "relatives", "done")

#: A turn's files cannot be older than the boot that it ran in. The clock may
#: have been set right in the meantime, so leave a day.
_CLOCK_SLACK_SECONDS = 86_400.0

#: How many directories to look at between two looks at the time.
_ROWS_AT_ONCE = 200

_INDEX_COLUMNS = (
    "artifact_dir",
    "workflow_dir_name",
    "has_done_marker",
    "parent_timestamp",
)


@dataclass(frozen=True, slots=True)
class SearchPosition:
    """How far the search got. A later process can go on from here."""

    stage: _Stage = "exact"
    after: str | None = None
    """The last directory that this stage looked at. It goes back in time."""
    found: tuple[str, ...] = ()
    """The directories of the turns that were cut off."""
    gaps: tuple[str, ...] = ()
    """What could not be looked at, so that more turns may be missing."""

    @property
    def is_done(self) -> bool:
        """Whether every place was looked at."""
        return self.stage == "done"

    def encode(self) -> dict[str, Any]:
        """Return the form that the store saves."""
        return asdict(self)

    @classmethod
    def decode(cls, saved: Mapping[str, Any]) -> SearchPosition:
        """Return a saved position, or the start if *saved* is not one."""
        found, gaps = saved.get("found"), saved.get("gaps")
        after = saved.get("after")
        if (
            saved.get("stage") not in _STAGES
            or not (after is None or isinstance(after, str))
            or not _are_texts(found)
            or not _are_texts(gaps)
        ):
            return cls()
        return cls(saved["stage"], after, tuple(found or ()), tuple(gaps or ()))


@dataclass(frozen=True, slots=True)
class _Index:
    """What the artifact index says about each turn directory."""

    over: Mapping[str, bool]
    children: Mapping[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    """The turns that name another one as their parent, by its project and
    timestamp."""


def search_for_turns(
    state: RebootState, position: SearchPosition, *, out_of_time: Callable[[], bool]
) -> SearchPosition:
    """Go on from *position* until every place was looked at or time is up.

    Time is only looked at after some progress, so that a search that keeps
    running out of it still ends.
    """
    search = _Search(state, position)
    while not search.position.is_done:
        search.step()
        if out_of_time():
            break
    return search.position


class _Search:
    def __init__(self, state: RebootState, position: SearchPosition) -> None:
        self.position = position
        self._boot_ids = frozenset(state.unhandled_boot_ids)
        self._ended_before = state.boot.booted_at
        self._written_after = (
            min(b.booted_at for b in state.boots if b.boot_id in self._boot_ids)
            - _CLOCK_SLACK_SECONDS
        )
        self._index: _Index | None = None
        self._rows: list[str] | None = None

    def step(self) -> None:
        """Look at the next few places."""
        stage = self.position.stage
        if stage == "exact":
            self._add(self._noted_dirs())
            self._add(self._claimed_dirs())
            self._add(self._command_dirs())
            self._next_stage()
        elif stage == "relatives":
            for directory in self.position.found:
                self._add(self._relatives(directory))
            self._next_stage()
        else:
            self._look_at_rows()

    # --- Notes and claims ---------------------------------------------------

    def _noted_dirs(self) -> Iterable[str]:
        from sase.agent.cut_off import cut_off_notes

        for run in cut_off_notes():
            if self._was_cut_off(run.turn_dir):
                yield run.turn_dir

    def _claimed_dirs(self) -> Iterable[str]:
        from sase.core.agent_artifact_paths import (
            ACE_RUN_WORKFLOW_DIR,
            resolve_agent_artifact_timestamp_path,
        )
        from sase.reboot.facts import read_claims
        from sase.workflows.utils import get_project_file_path

        for project in _projects():
            try:
                claims = read_claims(get_project_file_path(project))
            except (OSError, ValueError) as error:
                self._add_gap(f"the workspace claims of {project}: {error}")
                continue
            for claim in claims:
                if not claim.artifacts_timestamp:
                    continue
                directory = resolve_agent_artifact_timestamp_path(
                    project, ACE_RUN_WORKFLOW_DIR, claim.artifacts_timestamp
                )
                if self._was_cut_off(directory) or self._launch_was_cut_off(directory):
                    yield str(directory)

    def _command_dirs(self) -> Iterable[str]:
        """Return the monitors whose commands were cut off.

        Somebody may have settled one as lost already. Then the index takes it
        for over.
        """
        from sase.core.process_identity import identity_boot_id
        from sase.monitor_state import MONITOR_PROC_ORIGIN
        from sase.procs.runtime import proc_request_sidecar_path, read_json_object
        from sase.procs.store import read_proc_snapshot

        try:
            procs = read_proc_snapshot().procs
        except (OSError, RuntimeError, ValueError) as error:
            self._add_gap(f"the watched commands: {error}")
            return
        for proc in procs:
            if (
                proc.origin != MONITOR_PROC_ORIGIN
                or identity_boot_id(proc.supervisor_id) not in self._boot_ids
            ):
                continue
            request = read_json_object(proc_request_sidecar_path(proc.proc_id))
            directory = request.get("artifacts_dir")
            if isinstance(directory, str) and self._was_cut_off(directory):
                yield directory

    # --- Turn directories ---------------------------------------------------

    def _look_at_rows(self) -> None:
        if self._rows is None:
            self._rows = self._listed_dirs()
        batch, self._rows = self._rows[:_ROWS_AT_ONCE], self._rows[_ROWS_AT_ONCE:]
        self._add(directory for directory in batch if self._was_cut_off(directory))
        if self._rows:
            self.position = replace(self.position, after=batch[-1])
        else:
            self._next_stage()

    def _listed_dirs(self) -> list[str]:
        """Return the directories of this stage that are left, newest first."""
        index = self._load_index().over
        if self.position.stage == "index":
            listed = [path for path, over in index.items() if not over]
        else:
            listed = [path for path in _dirs_on_disk() if path not in index]
        listed.sort(key=_newest_first, reverse=True)
        after = self.position.after
        if after is None:
            return listed
        return [path for path in listed if _newest_first(path) < _newest_first(after)]

    def _load_index(self) -> _Index:
        if self._index is None:
            self._index = _read_index()
        return self._index

    def _was_cut_off(self, directory: str | Path) -> bool:
        """Return whether a turn that is not over ran in one of the boots.

        A turn that does not say when it ran counts if its files are from before
        this boot. Nobody can tell what it was doing, so the user has to know.
        """
        try:
            written_at = os.stat(os.path.join(directory, "agent_meta.json")).st_mtime
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            written_at = None
        if written_at is not None and written_at < self._written_after:
            return False
        records = read_turn_records(directory)
        if records.has_other_owner or records.ended:
            return False
        if records.boot_id is not None:
            return records.boot_id in self._boot_ids
        return written_at is None or written_at < self._ended_before

    def _launch_was_cut_off(self, directory: Path) -> bool:
        """Return whether a claim was made for a runner that never said a word."""
        try:
            made_at = directory.stat().st_mtime
        except OSError:
            return False
        records = read_turn_records(directory)
        return (
            records.meta == {}
            and not records.ended
            and self._written_after <= made_at < self._ended_before
        )

    def _relatives(self, directory: str) -> Iterable[str]:
        """Return the turns that the process of *directory* ran before or after.

        An agent's process can go on with a follow-up turn in a directory of its
        own. Each of those names the turn that the process was launched for.
        """
        from sase.core.agent_artifact_paths import (
            ACE_RUN_WORKFLOW_DIR,
            parse_agent_artifact_path,
            resolve_agent_artifact_timestamp_path,
        )
        from sase.core.paths import sase_projects_dir

        records = read_turn_records(directory)
        place = parse_agent_artifact_path(
            directory, projects_root=sase_projects_dir().resolve()
        )
        if place is None or records.boot_id is None:
            return
        launched = records.text("parent_timestamp")
        related = []
        if launched is not None:
            related.append(
                resolve_agent_artifact_timestamp_path(
                    place.project_name, ACE_RUN_WORKFLOW_DIR, launched
                )
            )
        children = self._load_index().children
        for timestamp in filter(None, (launched, place.timestamp)):
            related += map(Path, children.get((place.project_name, timestamp), ()))
        for path in related:
            if records.is_same_process(read_turn_records(path)):
                yield str(path)

    # --- Position -----------------------------------------------------------

    def _add(self, directories: Iterable[str]) -> None:
        # One turn must not be found twice through two spellings of its path.
        canonical = (str(Path(directory).resolve()) for directory in directories)
        found = dict.fromkeys((*self.position.found, *canonical))
        self.position = replace(self.position, found=tuple(found))

    def _add_gap(self, gap: str) -> None:
        gaps = dict.fromkeys((*self.position.gaps, gap))
        self.position = replace(self.position, gaps=tuple(gaps))

    def _next_stage(self) -> None:
        stage = _STAGES[_STAGES.index(self.position.stage) + 1]
        self.position = replace(self.position, stage=stage, after=None)
        self._rows = None


def group_by_process(
    directories: Iterable[str | TurnRecords],
) -> list[list[TurnRecords]]:
    """Return the turns in *directories*, those of one process together.

    The turns of a process come in the order in which it ran them. A turn whose
    process is unknown stays alone.
    """
    groups: list[list[TurnRecords]] = []
    known: dict[tuple[int, str], list[TurnRecords]] = {}
    turns = (
        read_turn_records(item) if isinstance(item, str) else item
        for item in directories
    )
    for records in sorted(turns, key=lambda turn: _newest_first(turn.directory)):
        key = records.process_key
        if key is not None and key in known:
            known[key].append(records)
            continue
        groups.append([records])
        if key is not None:
            known[key] = groups[-1]
    return groups


def _read_index(*, hints_only: bool = False) -> _Index:
    """Read the artifact index. Without a usable one, the disk has to do."""
    from sase.core.agent_artifact_paths import (
        ACE_RUN_WORKFLOW_DIR,
        parse_agent_artifact_path,
    )
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        load_agent_artifact_index_projection,
    )
    from sase.core.agent_scan_wire import AGENT_ARTIFACT_INDEX_SCHEMA_VERSION
    from sase.core.paths import sase_projects_dir

    path = default_agent_artifact_index_path()
    if not path.is_file():
        return _Index({})
    try:
        # Even a read-only WAL connection can create -shm and -wal files.
        # Preview can use the last checkpoint as a hint because it checks
        # candidate directories against disk, including unindexed launches.
        source = path.absolute().as_uri() + "?immutable=1" if hints_only else path
        payload = load_agent_artifact_index_projection(source, _INDEX_COLUMNS)
        if payload["schema_version"] != AGENT_ARTIFACT_INDEX_SCHEMA_VERSION:
            return _Index({})
        rows = list(payload["rows"])
    except Exception:  # noqa: BLE001 - every turn is looked at on disk instead.
        return _Index({})
    root = os.path.join(sase_projects_dir(), "")
    over: dict[str, bool] = {}
    children: dict[tuple[str, str], list[str]] = {}
    for directory, workflow_dir, has_result, parent in rows:
        if workflow_dir != ACE_RUN_WORKFLOW_DIR or not directory.startswith(root):
            continue
        over[directory] = bool(has_result)
        if parent and not hints_only:
            place = parse_agent_artifact_path(directory)
            if place is not None:
                siblings = children.setdefault((place.project_name, parent), [])
                siblings.append(directory)
    return _Index(over, {key: tuple(paths) for key, paths in children.items()})


def indexed_turns() -> Mapping[str, bool]:
    """Return read-only hints about which local turn directories have a result."""
    return _read_index(hints_only=True).over


def _projects() -> list[str]:
    from sase.core.paths import sase_projects_dir

    try:
        return sorted(p.name for p in sase_projects_dir().iterdir() if p.is_dir())
    except FileNotFoundError:
        return []


def _dirs_on_disk() -> list[str]:
    from sase.core.agent_artifact_paths import iter_agent_artifact_dirs

    found = (
        str(path) for name in _projects() for path in iter_agent_artifact_dirs(name)
    )
    return list(dict.fromkeys(found))


def _newest_first(directory: str) -> tuple[str, str]:
    """Order directories by the time in their name, which starts with the year."""
    return os.path.basename(directory), directory


def _are_texts(value: object) -> bool:
    return isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value)


__all__ = ["SearchPosition", "group_by_process", "indexed_turns", "search_for_turns"]
