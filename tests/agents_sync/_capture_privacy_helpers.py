"""Builders for the prompt-capture privacy tests."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path

import pytest
import sase_core_rs

from sase.agents_sync.models import ProjectTarget, TargetSelection
from sase.agents_sync.prompt_archive.publish import (
    PromptArchivePublicationOutcome,
    publish_prompt_archive,
)
from sase.artifact_ref_context_models import ArtifactRefFileRoot
from sase.artifact_refs import process_artifact_references
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from sase.core.agent_identity_facade import AgentOwnerIdentity
from tests.agents_sync._prompt_archive_helpers import HostedLinks
from tests.agents_sync.commit_publication_fixtures import git, setup_target
from tests.artifact_refs.helpers import context as make_context

PUBLIC_ORIGIN = "git@github.com:example/widgets.git"
PUBLIC_ORIGIN_HTTPS = "https://github.com/example/widgets"
PRIVATE_ORIGIN = "git@github.com:example/diary.git"
PROMPT_RELPATH = "prompts/202608/alice.athena.worker.md"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def object_relpath(data: bytes) -> str:
    return str(sase_core_rs.artifact_object_relpath(sha256(data)))


def install_prober(
    *, destination: str, sources: Mapping[str, str] | None = None
) -> list[str]:
    """Answer *destination* for the sidecar remote; return every probed URL."""

    known = {
        "example/widgets": "public",
        "example/diary": "private",
        **(sources or {}),
    }
    probed: list[str] = []

    def probe(url: str) -> str:
        probed.append(url)
        for repo, visibility in known.items():
            if repo in url:
                return visibility
        return destination

    set_remote_visibility_prober(probe)
    return probed


def make_source_repo(
    root: Path, files: Mapping[str, bytes], *, origin: str = PUBLIC_ORIGIN
) -> Path:
    """Commit *files*, push them, and then claim *origin* as the remote URL."""

    bare = root.with_name(f"{root.name}-origin.git")
    bare.mkdir(parents=True)
    git(bare, "init", "--bare", "-b", "main")
    root.mkdir(parents=True)
    git(root, "init", "-b", "main")
    for relpath, data in files.items():
        path = root / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(root, "add", "--all")
    git(root, "commit", "-m", "source")
    git(root, "remote", "add", "origin", str(bare))
    git(root, "push", "-u", "origin", "main")
    git(root, "remote", "set-url", "origin", origin)
    return root


@dataclass(frozen=True)
class CaptureEnv:
    """One launched run whose prompt archive can be published."""

    tmp_path: Path
    target: ProjectTarget
    remote: Path
    artifacts_dir: Path

    @property
    def state(self) -> Path:
        return self.tmp_path / "state"

    @property
    def workspace(self) -> Path:
        return self.target.primary_checkout

    def write_prompt(self, prompt: str) -> None:
        (self.artifacts_dir / "raw_prompt.md").write_text(prompt, encoding="utf-8")

    def launch(self, prompt: str, *, roots: Mapping[str, Path]) -> str:
        """Preprocess *prompt* the way a launch does, pooling its files."""

        self.write_prompt(prompt)
        context = replace(
            make_context(self.tmp_path),
            file_roots=tuple(
                ArtifactRefFileRoot(name, root) for name, root in roots.items()
            ),
            home_dir=self.tmp_path,
        )
        return process_artifact_references(prompt, context=context)

    def manifest_rows(self) -> list[dict[str, object]]:
        manifest = self.workspace / ".sase/artifacts/prompt-artifacts.jsonl"
        return list(sase_core_rs.prompt_artifact_manifest_parse(manifest.read_bytes()))

    def publish(self) -> PromptArchivePublicationOutcome:
        return publish_prompt_archive(
            "worker",
            "a" * 40,
            project="Project",
            commit_cwd=self.workspace,
            agent_artifacts_dir=self.artifacts_dir,
        )

    def fresh_clone(self, name: str = "verify") -> Path:
        clone = self.tmp_path / name
        git(self.tmp_path, "clone", str(self.remote), str(clone))
        return clone


def make_capture_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CaptureEnv:
    """Build a sidecar target plus one run directory, and enter its workspace."""

    from sase.agents_sync.prompt_archive import publish as archive_publish

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    target, remote = setup_target(tmp_path)
    artifacts_dir = tmp_path / "runs/20260801130000"
    artifacts_dir.mkdir(parents=True)
    (artifacts_dir / "agent_meta.json").write_text(
        json.dumps({"workspace_dir": str(target.primary_checkout)})
    )
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    monkeypatch.chdir(target.primary_checkout)
    monkeypatch.setattr(
        archive_publish,
        "resolve_sync_targets",
        lambda _projects: TargetSelection((target,), ()),
    )
    monkeypatch.setattr(
        archive_publish,
        "require_agent_owner_identity",
        lambda: AgentOwnerIdentity("alice", "athena"),
    )
    monkeypatch.setattr(
        archive_publish, "_hosted_resolver", lambda *_args: HostedLinks()
    )
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda text: text)
    return CaptureEnv(tmp_path, target, remote, artifacts_dir)
