"""Shared isolated fixtures for attachments-verification repo-init tests."""

from __future__ import annotations

import email.message
from pathlib import Path
import subprocess
from typing import Any
import urllib.error
import urllib.request

import pytest

from sase._linked_repo_identity import reset_repo_identity_caches
from sase.bead.attachments import remote_visibility
from sase.workspace_provider import SddSidecarPreflight


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def bare_remote(tmp_path: Path, name: str) -> Path:
    remote = tmp_path / "remotes" / f"{name}.git"
    remote.parent.mkdir(parents=True, exist_ok=True)
    git(remote.parent, "init", "--bare", "-b", "main", remote.name)
    git(remote, "config", "uploadpack.allowFilter", "true")
    git(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
    return remote


def register_project(
    state_root: Path,
    project_key: str,
    project_root: Path,
) -> None:
    project_dir = state_root / "projects" / project_key
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / f"{project_key}.sase").write_text(
        f"WORKSPACE_DIR: {project_root}/\n",
        encoding="utf-8",
    )


def init_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str = "widget",
    repo: str = "acme/widget",
    project_key: str = "gh_acme__widget",
    config_text: str = "is_sase_managed: true\n",
) -> tuple[Path, Path]:
    state_root = tmp_path / "state"
    home_dir = tmp_path / "home"
    xdg_dir = tmp_path / "xdg"
    home_dir.mkdir(parents=True, exist_ok=True)
    xdg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SASE_HOME", str(state_root))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    monkeypatch.setattr(remote_visibility, "_PROBER", None)

    project = tmp_path / name
    project.mkdir(parents=True, exist_ok=True)
    git(project, "init", "-q", "-b", "main")
    git(project, "remote", "add", "origin", f"git@github.com:{repo}.git")
    sase_yml = project / "sase" / "sase.yml"
    sase_yml.parent.mkdir(parents=True, exist_ok=True)
    sase_yml.write_text(config_text, encoding="utf-8")
    register_project(state_root, project_key, project)
    reset_repo_identity_caches()
    return project, state_root


def install_fake_http(
    monkeypatch: pytest.MonkeyPatch,
    responder: Any,
    events: list[tuple[Any, ...]] | None = None,
) -> list[str]:
    probed: list[str] = []

    class FakeResponse:
        def __init__(self, status: int, content_type: str) -> None:
            self.status = status
            self.headers = {"Content-Type": content_type}

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    class FakeOpener:
        def open(
            self, request: urllib.request.Request, **_kwargs: object
        ) -> FakeResponse:
            probed.append(request.full_url)
            if events is not None:
                events.append(("http", request.full_url))
            outcome = responder(request.full_url)
            if isinstance(outcome, Exception):
                raise outcome
            status, content_type = outcome
            return FakeResponse(status, content_type)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: FakeOpener())
    return probed


def http_error(url: str, status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, status, "", email.message.Message(), None)


def public_except_private_attachments(url: str) -> Any:
    if "attachments-private" in url:
        return http_error(url, 404)
    return (200, "application/x-git-upload-pack-advertisement")


def install_hosted_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    existing_roles: set[str] | None = None,
    events: list[tuple[Any, ...]] | None = None,
    fail_create_roles: set[str] | None = None,
) -> tuple[dict[str, Path], list[dict[str, object]]]:
    remotes: dict[str, Path] = {}
    create_calls: list[dict[str, object]] = []
    found_roles = set(existing_roles or ())
    failing = set(fail_create_roles or ())

    def bare_for(repo_ref: str) -> Path:
        slug = repo_ref.replace("/", "__")
        if slug not in remotes:
            remotes[slug] = bare_remote(tmp_path, slug)
        return remotes[slug]

    def preflight(
        _primary: str, _workspace: str, options: dict[str, object]
    ) -> SddSidecarPreflight:
        role = str(options["sdd_sidecar_suffix"])
        repo = str(options.get("sdd_repo") or f"acme/widget--{role}")
        visibility = str(options.get("sdd_visibility") or "public")
        status = "found" if role in found_roles else "not_found"
        if events is not None:
            events.append(("preflight", role, status, visibility))
        return SddSidecarPreflight(
            status=status,  # type: ignore[arg-type]
            provider="GitHub",
            host="github.com",
            repo=repo,
            visibility=visibility,
        )

    def create_remote(
        _primary: str, _workspace: str, options: dict[str, object]
    ) -> dict[str, object]:
        role = str(options["sdd_sidecar_suffix"])
        repo = str(options.get("sdd_repo") or f"acme/widget--{role}")
        visibility = str(options.get("sdd_visibility") or "public")
        create_calls.append(dict(options))
        if events is not None:
            events.append(("create", role, visibility, repo))
        if role in failing:
            raise RuntimeError(f"provider failed creating {repo}")
        bare_for(repo)
        found_roles.add(role)
        return {
            "schema_version": 1,
            "storage": "separate_repo",
            "provider": "github",
            "host": "github.com",
            "repo": repo,
            "remote_url": f"git@github.com:{repo}.git",
            "discovery": "found",
            "created": True,
        }

    def fake_clone(
        clone_dir: Path,
        remote_url: str,
        **_kwargs: object,
    ) -> None:
        repo = remote_url.split(":", 1)[1].removesuffix(".git")
        bare = bare_for(repo)
        clone_dir.parent.mkdir(parents=True, exist_ok=True)
        if not (clone_dir / ".git").is_dir():
            git(clone_dir.parent, "clone", "-q", str(bare), str(clone_dir))
        git(clone_dir, "remote", "set-url", "origin", remote_url)

    def fake_bare_clone(
        clone_dir: Path,
        remote_url: str,
        *,
        role: str = "attachments-private",
    ) -> None:
        del role
        repo = remote_url.split(":", 1)[1].removesuffix(".git")
        bare = bare_for(repo)
        clone_dir.parent.mkdir(parents=True, exist_ok=True)
        if not clone_dir.exists():
            git(clone_dir.parent, "clone", "--bare", "-q", str(bare), str(clone_dir))
        git(clone_dir, "remote", "set-url", "origin", remote_url)

    monkeypatch.setattr(
        "sase.main.repo_init_handler._project_provider_sdd_policy",
        lambda _root: "separate_repo",
    )
    monkeypatch.setattr(
        "sase.workspace_provider.preflight_sdd_sidecar",
        preflight,
    )
    monkeypatch.setattr(
        "sase.workspace_provider.create_sdd_remote",
        create_remote,
    )
    monkeypatch.setattr("sase.sdd._sidecar_init.ensure_sidecar_sdd_clone", fake_clone)
    monkeypatch.setattr(
        "sase.sdd._sidecar_init.ensure_attachments_bare_clone", fake_bare_clone
    )
    monkeypatch.setattr(
        "sase.sdd._sidecar_init.ensure_attachments_private_bare_clone",
        lambda clone_dir, remote_url: fake_bare_clone(
            clone_dir, remote_url, role="attachments-private"
        ),
    )
    monkeypatch.setattr("sase.sdd._sidecar_init.push_sidecar", lambda _root: None)
    return remotes, create_calls


def prompt_answers(
    mapping: dict[str, str], events: list[tuple[Any, ...]] | None = None
) -> Any:
    prompts: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        if events is not None:
            events.append(("prompt", prompt))
        for needle, reply in mapping.items():
            if needle in prompt:
                return reply
        return "y"

    return answer, prompts
