"""Build ``wait.results``: one record per agent the reader depends on.

:func:`run_results` gives the same records for agents whose run directories
the caller already knows.

Everything here reads durable run records. A record that is missing or
unreadable leaves its field empty, so a prompt can always be rendered.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
from typing import Any

from sase.agent.names._lookup_artifacts import read_json_dict

_COMMIT_SHA_RE = re.compile(r"[0-9a-f]{7,64}", re.IGNORECASE)
_HUNK_RE = re.compile(rb"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
# The host's own bookkeeping in sidecars (bead events, plan archives), which
# nearly every run makes. Listing it would hide whether the agent committed.
_BOOKKEEPING_METHOD = "sdd_commit"
_PROPOSAL_METHOD = "create_proposal"
_PRIMARY_REPO = "main"


def _print_warning(message: str) -> None:
    from sase.output import print_status

    print_status(f"wait.results: {message}", "warning")


@dataclass(frozen=True)
class _Turn:
    """One artifact directory of a dependency."""

    artifacts_dir: Path
    timestamp: str
    outcome: str | None
    has_answer: bool
    stood_down: bool
    meta: Mapping[str, Any]


@dataclass(frozen=True)
class _Dependency:
    """One agent session, or one agent that never became a session."""

    name: str
    turns: tuple[_Turn, ...]
    warn: Callable[[str], None] = _print_warning
    """Where to report a record that cannot be read."""

    @property
    def artifact_dirs(self) -> frozenset[Path]:
        return frozenset(turn.artifacts_dir for turn in self.turns)

    @property
    def answered(self) -> list[_Turn]:
        return [turn for turn in self.turns if turn.has_answer]

    @property
    def launch_order(self) -> tuple[str, str]:
        return self.turns[0].timestamp, self.name

    def launch_keys(self) -> set[tuple[str, ...]]:
        return {key for turn in self.turns for key in _launch_keys(turn.meta)}


def build_wait_results(
    wait_names: Sequence[str],
    *,
    reader_artifacts_dir: str | None = None,
) -> list[dict[str, Any]]:
    """Describe every agent the reader waits for, directly or indirectly.

    Direct dependencies always appear. Their own waits are followed only while
    both ends belong to the reader's launch, so an agent from earlier work does
    not pull in that work's history.
    """
    return [
        _result(dependency)
        for dependency in _collect_dependencies(wait_names, reader_artifacts_dir)
    ]


def run_results(
    runs: Mapping[str, Sequence[str | Path]], *, warn: Callable[[str], None]
) -> dict[str, dict[str, Any]]:
    """Describe each agent in *runs* from its turns' directories, oldest first.

    Needs no name lookup, and prints nothing: *warn* gets each problem. Every
    artifact query loads the whole index, so all agents share one.
    """
    agents = [
        _Dependency(name, tuple(_turn_for_dir(_resolved(path)) for path in paths), warn)
        for name, paths in runs.items()
        if paths
    ]
    artifacts: dict[str, list[dict[str, Any]]] = {agent.name: [] for agent in agents}
    try:
        for row in _query_artifacts(agents):
            artifacts[row["wait_name"]].append(row)
    except Exception as exc:  # noqa: BLE001 - an unreadable index is empty.
        warn(f"cannot read artifacts ({exc})")
    return {agent.name: _result(agent, artifacts[agent.name]) for agent in agents}


def recorded_wait_targets(artifacts_dir: str | Path) -> list[str | Path]:
    """Return the agents one run waited for, by name or artifact directory."""
    return list(_recorded_targets(_read_meta(_resolved(artifacts_dir))))


def _collect_dependencies(
    wait_names: Sequence[str], reader_artifacts_dir: str | None
) -> list[_Dependency]:
    reader_dir = _resolved(reader_artifacts_dir) if reader_artifacts_dir else None
    reader_meta = _read_meta(reader_dir) if reader_dir is not None else {}
    reader_launch = _launch_keys(reader_meta)
    reader_session = _session_name(reader_meta)

    found: dict[Path, _Dependency] = {}
    resolved_targets: set[str | Path] = set()

    def add(target: str | Path, *, direct: bool) -> list[_Dependency]:
        if target in resolved_targets:
            return []
        resolved_targets.add(target)
        added = []
        for dependency in _resolve_target(target):
            turns = tuple(
                turn for turn in dependency.turns if turn.artifacts_dir != reader_dir
            )
            if not turns or any(turn.artifacts_dir in found for turn in turns):
                continue
            dependency = _Dependency(dependency.name, turns)
            if not direct and not reader_launch & dependency.launch_keys():
                continue
            for artifacts_dir in dependency.artifact_dirs:
                found[artifacts_dir] = dependency
            added.append(dependency)
        return added

    pending: list[_Dependency] = []
    for name in wait_names:
        pending.extend(add(name, direct=True))
    for target in _recorded_targets(reader_meta):
        # A later turn resumes its own session; that is not a dependency.
        if not _is_session_turn(target, reader_session):
            pending.extend(add(target, direct=True))
    while pending:
        dependency = pending.pop()
        if not reader_launch & dependency.launch_keys():
            continue
        for turn in dependency.turns:
            for target in _recorded_targets(turn.meta):
                if not _is_session_turn(target, reader_session):
                    pending.extend(add(target, direct=False))

    unique = {id(dependency): dependency for dependency in found.values()}
    return sorted(unique.values(), key=lambda dependency: dependency.launch_order)


def _launch_keys(meta: Mapping[str, Any]) -> set[tuple[str, ...]]:
    """Return what identifies a run's launch.

    One launch stamps every slot with the same submission time. A member that
    was relaunched later has a new stamp but keeps its clan generation.
    """
    from sase.agent.launch_submission import LEGACY_NO_SUBMISSION_STAMP

    keys: set[tuple[str, ...]] = set()
    submitted_at = _text(meta.get("launch_submitted_at"))
    if submitted_at and submitted_at != LEGACY_NO_SUBMISSION_STAMP:
        keys.add(("submitted", submitted_at))
    clan = _text(meta.get("agent_clan"))
    generation = _text(meta.get("agent_clan_generation"))
    if clan and generation:
        keys.add(("clan", clan, generation))
    return keys


def _recorded_targets(meta: Mapping[str, Any]) -> Iterator[str | Path]:
    """Yield the agents a run waited for, by name or exact artifact directory."""
    names = meta.get("wait_for")
    if isinstance(names, list):
        yield from (name for name in names if _text(name))
    for field in ("wait_for_artifacts", "wait_for_fork_sources"):
        records = meta.get(field)
        if not isinstance(records, list):
            continue
        for record in records:
            if not isinstance(record, Mapping):
                continue
            artifacts_dir = _text(record.get("artifact_dir"))
            if artifacts_dir:
                yield _resolved(artifacts_dir)
            elif name := _text(record.get("name")):
                yield name


def _is_session_turn(target: str | Path, session_name: str | None) -> bool:
    if session_name is None:
        return False
    if isinstance(target, Path):
        return _session_name(_read_meta(target)) == session_name
    from sase.plan_chain import agent_session_base

    return session_name in {target, agent_session_base(target)}


def _resolve_target(target: str | Path) -> list[_Dependency]:
    from sase.output import print_status

    try:
        dependencies = (
            [_dependency_for_dir(target)]
            if isinstance(target, Path)
            else _resolve_name(target)
        )
    except Exception as exc:  # noqa: BLE001 - a result list never fails a prompt.
        print_status(f"wait.results: cannot look up '{target}' ({exc})", "warning")
        return []
    if not dependencies:
        print_status(f"wait.results: no agent found for '{target}'", "warning")
    return dependencies


def _resolve_name(wait_name: str) -> list[_Dependency]:
    from sase.agent.names import (
        find_agent_clan,
        find_agent_session,
        find_named_agent,
        is_agent_name_template,
        resolve_agent_name_template_reference,
    )

    name = resolve_agent_name_template_reference(wait_name)
    if not is_agent_name_template(wait_name):
        clan = find_agent_clan(name)
        if clan is not None:
            return _clan_dependencies(clan.members)
        session = find_agent_session(name)
        if session is not None:
            return [_session_dependency(session.base_name, session.members)]
    agent = find_named_agent(name, only_done=True) or find_named_agent(
        name, include_dead=True
    )
    if agent is None:
        return []
    return [
        _dependency_for_dir(
            _resolved(agent.artifacts_dir), name=agent.name, outcome=agent.outcome
        )
    ]


def _clan_dependencies(members: Iterable[Any]) -> list[_Dependency]:
    """Return one dependency per clan agent, joining the turns of a session."""
    dependencies = []
    seen: set[Path] = set()
    # Newest first: a session's first turn may predate its session record.
    for member in sorted(members, key=lambda item: item.timestamp, reverse=True):
        if _resolved(member.artifacts_dir) in seen:
            continue
        dependency = _dependency_for_dir(
            _resolved(member.artifacts_dir), name=member.name, outcome=member.outcome
        )
        seen |= dependency.artifact_dirs
        dependencies.append(dependency)
    return dependencies


def _dependency_for_dir(
    artifacts_dir: Path, *, name: str | None = None, outcome: str | None = None
) -> _Dependency:
    from sase.agent.names import find_agent_session_by_member_artifact_dir
    from sase.core.agent_identity_facade import present_agent_name

    turn = _turn_for_dir(artifacts_dir, outcome)
    if _session_name(turn.meta) is not None:
        located = find_agent_session_by_member_artifact_dir(artifacts_dir)
        if located is not None:
            return _session_dependency(located[0].base_name, located[0].members)
    resolved_name = _text(turn.meta.get("name")) or name or artifacts_dir.name
    return _Dependency(present_agent_name(resolved_name), (turn,))


def _turn_for_dir(artifacts_dir: Path, outcome: str | None = None) -> _Turn:
    """Read one turn; *outcome* stands in when its directory records none."""
    from sase.agent.names._lookup_artifacts import (
        done_outcome,
        is_success_outcome,
        strand_stood_down,
    )

    resolved_outcome = done_outcome(artifacts_dir) or outcome
    stood_down = strand_stood_down(artifacts_dir)
    return _Turn(
        artifacts_dir=artifacts_dir,
        timestamp=artifacts_dir.name,
        outcome=resolved_outcome,
        has_answer=is_success_outcome(resolved_outcome) and not stood_down,
        stood_down=stood_down,
        meta=_read_meta(artifacts_dir),
    )


def _session_dependency(base_name: str, members: Iterable[Any]) -> _Dependency:
    from sase.core.agent_identity_facade import present_agent_name

    turns = [
        _Turn(
            artifacts_dir=_resolved(member.artifacts_dir),
            timestamp=member.timestamp,
            outcome=member.outcome,
            has_answer=member.has_answer,
            stood_down=member.strand_stood_down,
            meta=_read_meta(_resolved(member.artifacts_dir)),
        )
        for member in members
    ]
    turns.sort(key=lambda turn: turn.timestamp)
    return _Dependency(present_agent_name(base_name), tuple(turns))


def _result(
    dependency: _Dependency, artifacts: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Describe *dependency*, looking up its *artifacts* unless they are given."""
    from sase.core.dismissed_agent_completion import GATE_OUTCOME, MONITOR_OUTCOME

    ended = [
        turn
        for turn in dependency.turns
        if turn.outcome
        and not turn.stood_down
        and turn.outcome not in {GATE_OUTCOME, MONITOR_OUTCOME}
    ]
    answered = dependency.answered
    # A failed agent may still have left a reply worth reading.
    final = (answered or ended or list(dependency.turns))[-1]
    variables: dict[str, Any] = _field(
        dependency, "vars", lambda: _variables(dependency), dict
    )
    found: list[dict[str, Any]] = (
        _field(dependency, "artifacts", lambda: _query_artifacts([dependency]), list)
        if artifacts is None
        else artifacts
    )
    return {
        "name": dependency.name,
        "model": _text(final.meta.get("model")) or "",
        "outcome": (ended[-1].outcome if ended else None) or "",
        "reply_path": _field(
            dependency, "reply_path", lambda: _reply_path(final.artifacts_dir), str
        ),
        "artifacts": found,
        "commits": _field(dependency, "commits", lambda: _commits(dependency), list),
        "diffs": _field(dependency, "diffs", lambda: _diffs(dependency), list),
        "plan_file": _field(
            dependency,
            "plan_file",
            lambda: _plan_file(dependency, variables, found),
            str,
        ),
        "vars": variables,
    }


def _field[T](
    dependency: _Dependency, field: str, read: Callable[[], T], empty: Callable[[], T]
) -> T:
    try:
        return read()
    except Exception as exc:  # noqa: BLE001 - an unreadable record is empty.
        dependency.warn(f"cannot read {field} of '{dependency.name}' ({exc})")
        return empty()


def _reply_path(artifacts_dir: Path) -> str:
    done = read_json_dict(artifacts_dir / "done.json") or {}
    path = _text(done.get("response_path"))
    return os.path.expanduser(path) if path else ""


def _query_artifacts(agents: Sequence[_Dependency]) -> list[dict[str, Any]]:
    """Return what the agents' answered turns registered, in one query."""
    from sase.core.artifact_context_query_facade import (
        ArtifactContextProducerGroup,
        query_artifact_context,
    )

    groups = [
        ArtifactContextProducerGroup(
            agent.name, tuple(str(turn.artifacts_dir) for turn in agent.answered)
        )
        for agent in agents
        if agent.answered
    ]
    return query_artifact_context(groups) if groups else []


def _variables(dependency: _Dependency) -> dict[str, Any]:
    from sase.agent.output_variable_context import read_jinja_output_variables

    first, *later = dependency.turns
    variables = read_jinja_output_variables(str(first.artifacts_dir))
    for turn in later:
        variables.update(read_jinja_output_variables(str(turn.artifacts_dir)))
    return variables


def _plan_file(
    dependency: _Dependency,
    variables: Mapping[str, Any],
    artifacts: Sequence[Mapping[str, Any]],
) -> str:
    """Return the plan the agent named, proposed, or registered, in that order."""
    if path := _text(variables.get("plan_file")):
        return path
    for turn in reversed(dependency.turns):
        marker = read_json_dict(turn.artifacts_dir / "plan_path.json") or {}
        path = _text(marker.get("plan_path")) or _text(turn.meta.get("plan_path"))
        if path:
            return os.path.expanduser(path)
    for artifact in reversed(artifacts):
        if artifact.get("kind") == "plan":
            path = _text(artifact.get("path")) or _text(artifact.get("source_path"))
            if path:
                return path
    return ""


def _commits(dependency: _Dependency) -> list[dict[str, str]]:
    commits: dict[tuple[str, str], dict[str, str]] = {}
    for turn, marker in _commit_markers(dependency):
        # A superseded row names a commit that a rebase has replaced.
        if marker.get("method") in {_PROPOSAL_METHOD, _BOOKKEEPING_METHOD} or (
            marker.get("superseded_by")
        ):
            continue
        sha = next(
            (
                value
                for value in (
                    _text(marker.get("commit_sha")),
                    _text(marker.get("result")),
                )
                if value and _COMMIT_SHA_RE.fullmatch(value)
            ),
            None,
        )
        if sha is None:
            continue
        repo = _repository(marker, turn.meta)
        message = _text(marker.get("message")) or ""
        commits[repo, sha] = {
            "repo": repo,
            "sha": sha,
            "subject": message.partition("\n")[0].strip(),
        }
    return list(commits.values())


def _diffs(dependency: _Dependency) -> list[dict[str, Any]]:
    """Return saved diffs whose bytes still match what the host recorded."""
    diffs: dict[tuple[str, str], dict[str, Any]] = {}
    for turn, marker in _commit_markers(dependency):
        if marker.get("method") != _PROPOSAL_METHOD:
            continue
        recorded = _text(marker.get("diff_path")) or _text(marker.get("result"))
        if recorded is None:
            continue
        path = Path(recorded).expanduser()
        try:
            content = path.read_bytes()
        except OSError as exc:
            dependency.warn(f"saved diff is unreadable ({exc})")
            continue
        digest = hashlib.sha256(content).hexdigest()
        expected = _text(marker.get("diff_sha256"))
        if expected is not None and expected != digest:
            dependency.warn(f"saved diff changed after it was recorded: {path}")
            continue
        repo = _repository(marker, turn.meta)
        added, removed = _changed_line_counts(content)
        diffs[repo, digest] = {
            "repo": repo,
            "path": str(path),
            "added": added,
            "removed": removed,
        }
    return list(diffs.values())


def _commit_markers(
    dependency: _Dependency,
) -> Iterator[tuple[_Turn, Mapping[str, Any]]]:
    from sase.agents_sync.repository_inspection import commit_markers

    for turn in dependency.turns:
        for marker in commit_markers(turn.artifacts_dir):
            yield turn, marker


def _repository(marker: Mapping[str, Any], meta: Mapping[str, Any]) -> str:
    """Name a repository the way the host does: ``main`` or its opened name."""
    if name := _text(marker.get("repo_name")):
        return name
    from sase.linked_repos import LINKED_REPO_CLONES_SUBDIR

    cwd = _text(marker.get("cwd"))
    if cwd is None:
        return ""
    repo_dir = _resolved(cwd)
    workspace = _text(meta.get("workspace_dir"))
    if workspace is not None:
        workspace_dir = _resolved(workspace)
        if repo_dir == workspace_dir:
            return _PRIMARY_REPO
        linked_root = workspace_dir.joinpath(*LINKED_REPO_CLONES_SUBDIR)
        if repo_dir.is_relative_to(linked_root) and repo_dir != linked_root:
            return repo_dir.relative_to(linked_root).parts[0]
    return repo_dir.name


def _changed_line_counts(patch: bytes) -> tuple[int, int]:
    """Count added and removed lines inside the hunks of a unified diff.

    Hunk headers bound the count, so changed text that itself looks like a
    ``+++`` or ``---`` file header is still counted.
    """
    added = removed = old_left = new_left = 0
    for line in patch.split(b"\n"):
        if old_left > 0 or new_left > 0:
            if line.startswith(b"+"):
                added += 1
                new_left -= 1
            elif line.startswith(b"-"):
                removed += 1
                old_left -= 1
            elif not line.startswith(b"\\"):
                old_left -= 1
                new_left -= 1
        elif match := _HUNK_RE.match(line):
            old_left, new_left = (int(count or 1) for count in match.groups())
    return added, removed


def _session_name(meta: Mapping[str, Any]) -> str | None:
    from sase.plan_chain import agent_session_value

    return _text(agent_session_value(meta))


def _read_meta(artifacts_dir: Path) -> dict[str, Any]:
    return read_json_dict(artifacts_dir / "agent_meta.json") or {}


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


__all__ = ["build_wait_results", "recorded_wait_targets", "run_results"]
