"""Shared destination-project setup and assertions for task-image import tests.

Not a conftest so files opt in by importing the helpers directly. Import
``isolated_attachment_caches`` to give a module the autouse cache isolation.
Names are public so the ``test_task_image_import_*`` modules and
``test_task_attachment_import`` can share them without importing
``_``-prefixed names across files.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from sase.bead.attachments import (
    TaskImageSourceProvenance,
    set_remote_visibility_prober,
)
from sase.bead.cross_project import BeadStoreOrigin
from sase.bead.project import BeadProject
from sase.core.paths import sase_projects_dir
from sase.sdd._sidecar_bare import (
    ensure_attachments_bare_clone,
    ensure_attachments_private_bare_clone,
)

_GIT_TIMEOUT = 60.0


def run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )


def png_bytes(
    width: int = 12, height: int = 8, color: tuple[int, int, int] = (20, 120, 220)
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _init_bare_remote(parent: Path, name: str) -> Path:
    remote = parent / name
    run_git(parent, "init", "--bare", "-b", "main", name)
    run_git(remote, "config", "uploadpack.allowFilter", "true")
    run_git(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
    return remote


def remote_ls_tree(remote: Path, branch: str = "main") -> list[str]:
    res = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", branch],
        cwd=remote,
        check=False,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


@pytest.fixture(autouse=True)
def isolated_attachment_caches(monkeypatch: pytest.MonkeyPatch) -> Any:
    from sase.bead.attachments.git_store import reads as reads_mod
    from sase.bead.attachments.git_store import writes as writes_mod
    from sase.bead.attachments.upload import discovery as disc_mod

    monkeypatch.setattr(reads_mod, "_FETCHED_REPOS", set())
    monkeypatch.setattr(writes_mod, "_VERIFIED_PRIVATE_CLONES", {})
    monkeypatch.setattr(disc_mod, "_PUBLIC_MATERIALIZATION_ATTEMPTED", set())
    set_remote_visibility_prober(None)
    yield
    set_remote_visibility_prober(None)


def setup_destination_project(
    tmp_path: Path,
    *,
    project_name: str = "destproj",
    configure_public: bool = True,
    configure_private: bool = True,
    public_disabled: bool = False,
    private_disabled: bool = False,
    public_max_bytes: int | None = None,
    sensitive_patterns: tuple[str, ...] = (),
) -> dict[str, Any]:
    project_root = tmp_path / project_name
    project_root.mkdir(parents=True, exist_ok=True)
    run_git(project_root, "init", "-b", "main")
    run_git(project_root, "config", "user.name", "Tests")
    run_git(project_root, "config", "user.email", "tests@example.test")

    remotes_root = tmp_path / "remotes"
    remotes_root.mkdir(parents=True, exist_ok=True)
    public_remote = (
        _init_bare_remote(remotes_root, f"{project_name}-attachments.git")
        if configure_public
        else None
    )
    private_remote = (
        _init_bare_remote(remotes_root, f"{project_name}-attachments-private.git")
        if configure_private
        else None
    )
    plans_remote = _init_bare_remote(remotes_root, f"{project_name}-plans.git")
    beads_remote = _init_bare_remote(remotes_root, f"{project_name}-beads.git")

    sase_yml_lines: list[str] = ["vcs_provider: bare_git"]
    if public_max_bytes is not None or sensitive_patterns:
        sase_yml_lines.append("bead:")
        sase_yml_lines.append("  attachments:")
        if public_max_bytes is not None:
            sase_yml_lines.append(f"    public_max_bytes: {public_max_bytes}")
        if sensitive_patterns:
            sase_yml_lines.append("    sensitive_patterns:")
            for pat in sensitive_patterns:
                sase_yml_lines.append(f"      - {json.dumps(pat)}")
    sase_yml_lines.append("repos:")
    sase_yml_lines.append("  sidecar:")
    sase_yml_lines.append("    builtin:")
    sase_yml_lines.append("      plans:")
    sase_yml_lines.append(f"        remote_url: file://{plans_remote}")
    sase_yml_lines.append("      beads:")
    sase_yml_lines.append(f"        remote_url: file://{beads_remote}")
    if public_remote is not None or private_remote is not None:
        sase_yml_lines.append("    custom:")
    if public_remote is not None:
        sase_yml_lines.append("      attachments:")
        sase_yml_lines.append(f"        remote_url: file://{public_remote}")
        if public_disabled:
            sase_yml_lines.append("        disabled: true")
    if private_remote is not None:
        sase_yml_lines.append("      attachments-private:")
        sase_yml_lines.append(f"        remote_url: file://{private_remote}")
        if private_disabled:
            sase_yml_lines.append("        disabled: true")

    (project_root / "sase").mkdir(parents=True, exist_ok=True)
    (project_root / "sase" / "sase.yml").write_text(
        "\n".join(sase_yml_lines) + "\n", encoding="utf-8"
    )

    beads_proj = BeadProject.init(project_root, beads_dirname="sase/repos/beads")

    proj_dir = sase_projects_dir() / project_name
    proj_dir.mkdir(parents=True, exist_ok=True)
    spec_file = proj_dir / f"{project_name}.sase"
    spec_file.write_text(
        f"WORKSPACE_DIR: {project_root}/\n",
        encoding="utf-8",
    )

    sdd_sidecars: dict[str, Any] = {
        "plans": {
            "repo": f"{project_name}-plans",
            "remote_url": f"file://{plans_remote}",
        },
        "beads": {
            "repo": f"{project_name}-beads",
            "remote_url": f"file://{beads_remote}",
        },
    }
    if public_remote is not None:
        sdd_sidecars["attachments"] = {
            "repo": f"{project_name}-attachments",
            "remote_url": f"file://{public_remote}",
        }
        pub_clone = proj_dir / "repos" / "attachments"
        ensure_attachments_bare_clone(
            pub_clone, f"file://{public_remote}", role="attachments"
        )
    if private_remote is not None:
        sdd_sidecars["attachments-private"] = {
            "repo": f"{project_name}-attachments-private",
            "remote_url": f"file://{private_remote}",
        }
        priv_clone = proj_dir / "repos" / "attachments-private"
        ensure_attachments_private_bare_clone(priv_clone, f"file://{private_remote}")

    (project_root / ".sase").mkdir(parents=True, exist_ok=True)
    (project_root / ".sase" / "sdd-store.json").write_text(
        json.dumps(
            {
                "schema_version": 3,
                "storage": "sidecar_repos",
                "sidecars": sdd_sidecars,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    set_remote_visibility_prober(
        lambda url: (
            "public"
            if url and "attachments.git" in url and "private" not in url
            else ("private" if url and "private" in url else "unknown")
        )
    )

    origin = BeadStoreOrigin(
        project_key=project_name,
        project_label=project_name,
        primary_workspace=project_root,
        beads_dir=beads_proj.beads_dir,
    )
    return {
        "project_root": project_root,
        "beads_project": beads_proj,
        "beads_dir": beads_proj.beads_dir,
        "public_remote": public_remote,
        "private_remote": private_remote,
        "beads_remote": beads_remote,
        "proj_dir": proj_dir,
        "origin": origin,
    }


def provenance(**overrides: Any) -> TaskImageSourceProvenance:
    defaults: dict[str, Any] = {
        "caller": "host",
        "writer": "bob-dispatch",
        "owner_authorized": True,
        "candidate_name": "shot.png",
        "source_path": None,
        "destination": None,
        "existing_attachments": (),
    }
    defaults.update(overrides)
    return TaskImageSourceProvenance(**defaults)


def assert_safe_error_text(message: str, *forbidden: str) -> None:
    lowered = message.lower()
    for token in forbidden:
        if token:
            assert token.lower() not in lowered
