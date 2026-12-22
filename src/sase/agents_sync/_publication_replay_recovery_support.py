"""Shared git and filesystem helpers for stale-replay recovery."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sase.agents_sync.git import GitBytesRunner, GitRunner
from sase.agents_sync.git_sync_ops import agents_git_error
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.publication_hoods import sharded_hood_root
from sase.agents_sync.v2_models import V2RunRecord
from sase.agents_sync.v2_snapshot_io import (
    MAX_SNAPSHOT_READ_BYTES,
    decode_hood_snapshot_bytes,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity


@dataclass(frozen=True, slots=True)
class ReplayBaseRun:
    """One merge-base run and the bytes referenced by its owner snapshot."""

    record: V2RunRecord
    payloads: dict[str, bytes]


def git_text(repo: Path, git_runner: GitRunner, args: list[str], op: str) -> str:
    result = git_runner(repo, args, op=f"agents_sync.{op}")
    if result.returncode != 0:
        raise AgentsSyncFormatError(
            agents_git_error(f"git {' '.join(args)} failed", result)
        )
    return result.stdout.strip()


def file_bytes(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    return path.read_bytes()


def optional_text(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def git_optional_bytes(
    repo: Path, git_runner: GitBytesRunner, args: list[str], op: str
) -> bytes | None:
    result = git_runner(repo, args, op=f"agents_sync.{op}")
    if result.returncode != 0:
        return None
    return result.stdout


def _git_blob_bytes(
    repo: Path,
    git_runner: GitBytesRunner,
    revision: str,
    relative: str,
    op: str,
) -> bytes | None:
    return git_optional_bytes(repo, git_runner, ["show", f"{revision}:{relative}"], op)


def replay_value_bytes(value: object) -> bytes:
    """Encode replayable JSON metadata deterministically for the core policy."""

    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def replay_run_field(run: object, field: str) -> object:
    value = getattr(run, field)
    if field == "metadata":
        return dict(value)
    if field == "commits":
        return [item.to_json_dict() for item in value]
    return value


def read_merge_base_runs(
    repo: Path,
    owner: AgentOwnerIdentity,
    hoods: tuple[str, ...],
    merge_base: str | None,
    git_runner: GitBytesRunner,
) -> dict[str, ReplayBaseRun]:
    """Read same-run fields and payloads from the recorded merge-base."""

    if merge_base is None:
        return {}
    runs: dict[str, ReplayBaseRun] = {}
    selected_hoods = set(hoods)
    listed_research_hoods: set[str] = set()
    if any(sharded_hood_root(hood) == "research" for hood in selected_hoods):
        listed_research_hoods.update(
            _revision_research_hoods(repo, owner, merge_base, git_runner)
        )
        selected_hoods.update(listed_research_hoods)
    for hood in sorted(selected_hoods):
        snapshot_bytes = _git_blob_bytes(
            repo,
            git_runner,
            merge_base,
            snapshot_path(owner, hood),
            "replay_merge_base_snapshot",
        )
        if snapshot_bytes is None:
            if hood in listed_research_hoods:
                raise AgentsSyncFormatError(
                    f"could not read listed merge-base research snapshot {hood!r}"
                )
            continue
        if len(snapshot_bytes) > MAX_SNAPSHOT_READ_BYTES:
            raise AgentsSyncFormatError(
                f"merge-base snapshot {hood!r} exceeds the byte limit "
                f"({MAX_SNAPSHOT_READ_BYTES} bytes)"
            )
        try:
            snapshot = decode_hood_snapshot_bytes(
                snapshot_bytes, label=f"merge-base snapshot {hood!r}"
            )
        except (UnicodeDecodeError, AgentsSyncFormatError, ValueError) as exc:
            raise AgentsSyncFormatError(
                f"could not decode merge-base snapshot {hood!r}: {exc}"
            ) from exc
        for record in snapshot.runs:
            payloads: dict[str, bytes] = {}
            for kind, reference in record.files:
                content = _git_blob_bytes(
                    repo,
                    git_runner,
                    merge_base,
                    reference.path,
                    "replay_merge_base_payload",
                )
                if content is not None:
                    payloads[kind] = content
            runs[record.global_name] = ReplayBaseRun(record, payloads)
    return runs


def _revision_research_hoods(
    repo: Path,
    owner: AgentOwnerIdentity,
    revision: str,
    git_runner: GitBytesRunner,
) -> tuple[str, ...]:
    root = f"users/{owner.username}/machines/{owner.machine_name}/hoods"
    listing = git_optional_bytes(
        repo,
        git_runner,
        ["ls-tree", "-r", "--name-only", revision, "--", root],
        "replay_research_layout",
    )
    if listing is None:
        raise AgentsSyncFormatError(
            "could not enumerate the research layout at the merge base; "
            "refusing ambiguous mixed-layout replay"
        )
    hoods: set[str] = set()
    for raw_path in listing.decode("utf-8", errors="replace").splitlines():
        parts = Path(raw_path).parts
        if (
            len(parts) == 7
            and parts[:5]
            == ("users", owner.username, "machines", owner.machine_name, "hoods")
            and parts[6] == "snapshot.json"
            and sharded_hood_root(parts[5]) == "research"
        ):
            hoods.add(parts[5])
    return tuple(sorted(hoods))
