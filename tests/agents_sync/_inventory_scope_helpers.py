"""Git probes and record builders shared by the inventory-scope tests."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess

import pytest

from sase.agents_sync import inventory
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests.agents_sync.inventory_fixtures import make_record

OWNER = AgentOwnerIdentity("alice", "athena")
IDENTITY = AgentIdentitySnapshot(OWNER)
EXTRA_SHA = "ab" * 20
UNRELATED_SHA = "cc" * 20


@dataclass
class _GitProbe:
    runner: Callable[..., subprocess.CompletedProcess[str]]
    counts: Counter[str]
    commit_lookups: list[str]


def git_probe(
    primary: Path,
    log: str,
    *,
    extra_commits: dict[str, tuple[int, str]] | None = None,
) -> _GitProbe:
    counts: Counter[str] = Counter()
    commit_lookups: list[str] = []
    known = extra_commits or {}
    primary_root = primary.resolve(strict=False)

    def runner(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network
        counts[op] += 1
        if args[0] == "log":
            return subprocess.CompletedProcess(args, 0, log, "")
        if args[0] == "config":
            return subprocess.CompletedProcess(args, 1, "", "")
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            resolved = cwd.expanduser().resolve(strict=False)
            if resolved == primary_root:
                return subprocess.CompletedProcess(args, 0, f"{primary_root}\n", "")
            return subprocess.CompletedProcess(args, 1, "", "not a repo")
        if args[0] == "show":
            sha = args[-1].strip().lower()
            commit_lookups.append(sha)
            if sha in known:
                committed_at, subject = known[sha]
                return subprocess.CompletedProcess(
                    args, 0, f"{committed_at}\x00{subject}", ""
                )
            return subprocess.CompletedProcess(args, 1, "", "missing")
        if args[0] == "rev-parse" and "--verify" in args:
            sha = args[-1].replace("^{commit}", "").strip().lower()
            commit_lookups.append(f"verify:{sha}")
            if sha in known or len(sha) == 40:
                return subprocess.CompletedProcess(args, 0, f"{sha}\n", "")
            return subprocess.CompletedProcess(args, 1, "", "missing")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    return _GitProbe(runner, counts, commit_lookups)


def attach_payloads(
    artifact: Path,
    *,
    chat_path: Path | None = None,
    commit_sha: str | None = None,
    cwd: Path | None = None,
) -> None:
    if chat_path is not None:
        meta = json.loads((artifact / "agent_meta.json").read_text(encoding="utf-8"))
        meta["chat_path"] = str(chat_path)
        (artifact / "agent_meta.json").write_text(json.dumps(meta))
        (artifact / "done.json").write_text(
            json.dumps(
                {
                    **json.loads((artifact / "done.json").read_text(encoding="utf-8")),
                    "response_path": str(chat_path),
                }
            )
        )
    if commit_sha is not None and cwd is not None:
        (artifact / "commit_results.json").write_text(
            json.dumps([{"result": commit_sha, "cwd": str(cwd)}])
        )


def install_records(
    monkeypatch: pytest.MonkeyPatch,
    artifacts: tuple[Path, ...],
    dismissed: tuple[tuple[dict[str, object], str], ...] = (),
) -> None:
    monkeypatch.setattr(
        inventory,
        "_indexed_records",
        lambda _target: (
            tuple(make_record(path, path.name) for path in artifacts),
            [],
        ),
    )
    monkeypatch.setattr(
        inventory, "_dismissed_records", lambda _target, **_kwargs: dismissed
    )
