"""Shared fixtures for hosted artifact-link URL tests."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from sase.artifact_ref_models import ArtifactRefRepository
from sase.sdd.hosted_links import HostedLinkResolver
from sase.sdd.store import SddStore

PLANS_REMOTE = "git@github.com:sase-org/sase--plans.git"
BEADS_REMOTE = "git@github.com:sase-org/sase--beads.git"
RESEARCH_REMOTE = "git@github.com:sase-org/sase--research.git"
PRIMARY_REMOTE = "git@github.com:sase-org/sase.git"
CORE_REMOTE = "git@github.com:sase-org/sase-core.git"

PLANS_BLOB = "https://github.com/sase-org/sase--plans/blob/main"
BEADS_BLOB = "https://github.com/sase-org/sase--beads/blob/main"
RESEARCH_BLOB = "https://github.com/sase-org/sase--research/blob/HEAD"
PRIMARY_COMMIT = "https://github.com/sase-org/sase/commit"
CORE_COMMIT = "https://github.com/sase-org/sase-core/commit"


class FakeGit:
    """Deterministic git boundary that records every invocation."""

    def __init__(
        self,
        *,
        branches: dict[Path, str] | None = None,
        remotes: dict[Path, str] | None = None,
    ) -> None:
        self.branches = branches or {}
        self.remotes = remotes or {}
        self.calls: list[tuple[Path, tuple[str, ...]]] = []

    def __call__(
        self,
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        self.calls.append((Path(cwd), tuple(args)))
        if args[:3] == ["symbolic-ref", "--quiet", "--short"]:
            if args[3] == "HEAD":
                branch = self.branches.get(Path(cwd))
                if branch:
                    return subprocess.CompletedProcess(args, 0, f"{branch}\n", "")
            return subprocess.CompletedProcess(args, 1, "", "")
        if args[:2] == ["remote", "get-url"]:
            remote = self.remotes.get(Path(cwd))
            if remote:
                return subprocess.CompletedProcess(args, 0, f"{remote}\n", "")
            return subprocess.CompletedProcess(args, 1, "", "")
        raise AssertionError(args)


@dataclass(frozen=True)
class HostedSidecars:
    """A sidecar store plus a resolver whose git boundary is faked."""

    store: SddStore
    resolver: HostedLinkResolver
    git: FakeGit
    primary: Path
    research: Path
    core: Path


def hosted_sidecars(
    root: Path,
    *,
    research_cloned: bool,
    research_branch: str = "main",
) -> HostedSidecars:
    """Build a hosted plans/beads/research sidecar store under *root*.

    The research sidecar is always *recorded* (remote known), but its local
    clone only exists when *research_cloned* is true — mirroring a workspace
    that never cloned that sidecar.
    """

    plans = root / "plans"
    beads = root / "beads"
    research = root / "research"
    primary = root / "primary"
    core = root / "core"
    for path in (plans, beads, primary, core):
        path.mkdir(parents=True, exist_ok=True)
    (beads / "config.json").write_text(
        json.dumps({"issue_prefix": "sase"}),
        encoding="utf-8",
    )
    (primary / ".git").mkdir(exist_ok=True)
    (core / ".git").mkdir(exist_ok=True)
    branches = {plans: "main", beads: "main"}
    remotes = {primary: PRIMARY_REMOTE, core: CORE_REMOTE}
    if research_cloned:
        (research / ".git").mkdir(parents=True, exist_ok=True)
        branches[research] = research_branch
        remotes[research] = RESEARCH_REMOTE
    store = SddStore(
        "sidecar_repos",
        plans,
        plans,
        provider="github",
        remote_url=PLANS_REMOTE,
        sidecar_dirs={"research": research},
        sidecar_remote_urls={"research": RESEARCH_REMOTE},
        beads_dir=beads,
        beads_remote_url=BEADS_REMOTE,
    )
    git = FakeGit(branches=branches, remotes=remotes)
    resolver = HostedLinkResolver(store, primary_root=primary, git_runner=git)
    return HostedSidecars(store, resolver, git, primary, research, core)


def stub_stitch_repositories(
    monkeypatch: pytest.MonkeyPatch,
    sidecars: HostedSidecars,
) -> None:
    """Make ``@stitch`` repository lookup see the primary and sase-core repos."""

    context = SimpleNamespace(
        repositories=(
            ArtifactRefRepository(
                name="sase",
                checkout_path=sidecars.primary,
                checkout_paths=(sidecars.primary,),
                kind="primary",
            ),
            ArtifactRefRepository(
                name="sase-core",
                aliases=("core",),
                checkout_path=None,
                checkout_paths=(sidecars.core,),
                kind="linked",
            ),
        )
    )
    monkeypatch.setattr(
        "sase.artifact_ref_context.launch_artifact_ref_context",
        lambda *, is_home_mode: context,
    )
