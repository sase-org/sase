"""Regression coverage for post-creation beads verification in ``sase repo init``."""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

import pytest

from sase.main.repo_init_handler import plan_repo_init, run_repo_init
from sase.sdd._sidecar_init import SidecarInitSpec
from sase.sdd._store_records import read_sdd_store_record
from sase.workspace_provider import SddSidecarPreflight
from tests.main._repo_init_attachments_helpers import (
    bare_remote,
    git,
    http_error,
    init_project,
    install_fake_http,
    install_hosted_provider,
    prompt_answers,
    public_except_private_attachments,
)
from tests.main._repo_init_handler_creation_helpers import Tty, make_args


def test_public_primary_both_missing_verifies_beads_after_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, state_root = init_project(tmp_path, monkeypatch)
    events: list[tuple[Any, ...]] = []
    created_roles: set[str] = set()

    def http_responder(url: str) -> Any:
        if "acme/widget/info/refs" in url:
            return (200, "application/x-git-upload-pack-advertisement")
        if "acme/widget--beads/info/refs" in url:
            if "beads" in created_roles:
                return (200, "application/x-git-upload-pack-advertisement")
            return http_error(url, 404)
        return http_error(url, 404)

    install_fake_http(monkeypatch, http_responder, events)
    _, create_calls = install_hosted_provider(tmp_path, monkeypatch, events=events)

    orig_create = __import__(
        "sase.workspace_provider", fromlist=["create_sdd_remote"]
    ).create_sdd_remote

    def tracking_create(
        primary: str, workspace: str, options: dict[str, object]
    ) -> dict[str, object]:
        result = orig_create(primary, workspace, options)
        created_roles.add(str(options["sdd_sidecar_suffix"]))
        return result

    monkeypatch.setattr("sase.workspace_provider.create_sdd_remote", tracking_create)
    answer, prompts = prompt_answers({"attachments sidecar": ""}, events)
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 0

    beads_creates = [c for c in create_calls if c["sdd_sidecar_suffix"] == "beads"]
    assert len(beads_creates) == 1
    assert beads_creates[0]["sdd_visibility"] == "public"

    attachments_creates = [
        c for c in create_calls if c["sdd_sidecar_suffix"] == "attachments"
    ]
    assert len(attachments_creates) == 1
    assert attachments_creates[0]["sdd_visibility"] == "public"
    assert attachments_creates[0]["sdd_secret_scanning"] is True

    beads_probe_url = (
        "https://github.com/acme/widget--beads/info/refs?service=git-upload-pack"
    )
    beads_create_idx = next(
        i for i, ev in enumerate(events) if ev[:2] == ("create", "beads")
    )
    beads_probe_indices = [
        i for i, ev in enumerate(events) if ev == ("http", beads_probe_url)
    ]
    assert beads_probe_indices == [beads_probe_indices[0]]
    assert beads_probe_indices[0] > beads_create_idx

    attachments_prompts = [
        (i, ev[1])
        for i, ev in enumerate(events)
        if ev[0] == "prompt" and "attachments sidecar" in ev[1]
    ]
    assert len(attachments_prompts) == 1
    assert attachments_prompts[0][0] > beads_probe_indices[0]
    assert "Repository visibility: PUBLIC." in attachments_prompts[0][1]
    assert "[Y/n]" in attachments_prompts[0][1]

    attachments_create_idx = next(
        i for i, ev in enumerate(events) if ev[:2] == ("create", "attachments")
    )
    assert attachments_create_idx > attachments_prompts[0][0]

    sase_yml = (project / "sase" / "sase.yml").read_text(encoding="utf-8")
    assert "visibility: private" not in sase_yml
    captured = capsys.readouterr()
    assert "warning:" not in captured.err
    attachments_path = str(
        state_root / "projects" / "gh_acme__widget" / "repos" / "attachments"
    )
    assert captured.out.splitlines().count(attachments_path) == 1
    assert len(prompts) >= 5


def test_reversed_role_order_confirms_and_initializes_before_attachments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _ = init_project(tmp_path, monkeypatch)
    events: list[tuple[Any, ...]] = []
    install_fake_http(
        monkeypatch,
        lambda _url: (200, "application/x-git-upload-pack-advertisement"),
        events,
    )
    install_hosted_provider(tmp_path, monkeypatch, events=events)
    reversed_specs = (
        SidecarInitSpec(
            "attachments", repo="acme/widget--attachments", visibility="public"
        ),
        SidecarInitSpec("beads", repo="acme/widget--beads", visibility="public"),
        SidecarInitSpec("plans", repo="acme/widget--plans", visibility="public"),
    )
    monkeypatch.setattr(
        "sase.main.repo_init_handler._configured_sidecar_specs",
        lambda _root, **_kwargs: reversed_specs,
    )
    answer, _ = prompt_answers({}, events)
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 0

    beads_create_idx = next(
        i for i, ev in enumerate(events) if ev[:2] == ("create", "beads")
    )
    beads_probe_idx = next(
        i
        for i, ev in enumerate(events)
        if ev
        == (
            "http",
            "https://github.com/acme/widget--beads/info/refs?service=git-upload-pack",
        )
    )
    attachments_prompt_idx = next(
        i
        for i, ev in enumerate(events)
        if ev[0] == "prompt" and "attachments sidecar" in ev[1]
    )
    assert beads_create_idx < beads_probe_idx < attachments_prompt_idx


def test_required_refusal_aborts_before_any_creation_with_reversed_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _ = init_project(tmp_path, monkeypatch)
    probed = install_fake_http(
        monkeypatch,
        lambda _url: (200, "application/x-git-upload-pack-advertisement"),
    )
    _, create_calls = install_hosted_provider(tmp_path, monkeypatch)
    reversed_specs = (
        SidecarInitSpec(
            "attachments", repo="acme/widget--attachments", visibility="public"
        ),
        SidecarInitSpec("plans", repo="acme/widget--plans", visibility="public"),
        SidecarInitSpec("beads", repo="acme/widget--beads", visibility="public"),
    )
    monkeypatch.setattr(
        "sase.main.repo_init_handler._configured_sidecar_specs",
        lambda _root, **_kwargs: reversed_specs,
    )
    answer, prompts = prompt_answers({"widget--plans": "n"})
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 1
    assert create_calls == []
    assert all("widget--beads" not in url for url in probed)
    assert all("attachments" not in prompt for prompt in prompts)


def test_screenshot_found_beads_refreshes_stale_negative_cache_and_rerun_is_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, state_root = init_project(
        tmp_path,
        monkeypatch,
        name="snipstop",
        repo="acme/snipstop",
        project_key="gh_acme__snipstop",
    )
    beads_probe = (
        "https://github.com/acme/snipstop--beads/info/refs?service=git-upload-pack"
    )
    unrelated_probe = (
        "https://github.com/acme/other--beads/info/refs?service=git-upload-pack"
    )
    cache_file = state_root / "remote_visibility_cache.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps(
            {
                beads_probe: {
                    "visibility": "private",
                    "expires_at": time.time() + 1800,
                },
                unrelated_probe: {
                    "visibility": "private",
                    "expires_at": time.time() + 1800,
                },
            }
        ),
        encoding="utf-8",
    )
    install_fake_http(monkeypatch, public_except_private_attachments)
    _, create_calls = install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "beads", "research", "agents", "attachments-private"},
    )
    answer, prompts = prompt_answers({"attachments sidecar": ""})
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 0
    assert len(prompts) == 1
    assert "Repository visibility: PUBLIC." in prompts[0]
    assert [
        c["sdd_sidecar_suffix"]
        for c in create_calls
        if c["sdd_creation_authorized"] is True
    ] == ["attachments"]

    refreshed = json.loads(cache_file.read_text(encoding="utf-8"))
    assert refreshed[beads_probe]["visibility"] == "public"
    assert refreshed[unrelated_probe]["visibility"] == "private"
    assert "warning:" not in capsys.readouterr().err

    assert plan_repo_init(make_args(project)).actions == ()
    rerun_args = make_args(project)
    rerun_args._init_stdin = Tty()
    rerun_args._init_input_func = lambda _p: pytest.fail("must not prompt on rerun")
    assert run_repo_init(rerun_args) == 0
    assert "warning:" not in capsys.readouterr().err


def test_pinned_remote_and_different_cwd_uses_target_project_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cwd_project, _ = init_project(
        tmp_path,
        monkeypatch,
        name="cwd-proj",
        repo="acme/cwd-proj",
        project_key="gh_acme__cwd-proj",
    )
    target_project, _ = init_project(
        tmp_path,
        monkeypatch,
        name="target-proj",
        repo="acme/target-proj",
        project_key="gh_acme__target-proj",
        config_text=(
            "is_sase_managed: true\n"
            "repos:\n"
            "  sidecar:\n"
            "    builtin:\n"
            "      beads:\n"
            "        repo: partner/pinned-beads\n"
        ),
    )
    monkeypatch.chdir(cwd_project)

    def http_responder(url: str) -> Any:
        if "cwd-proj" in url:
            pytest.fail(f"unexpected probe for cwd project: {url}")
        if "attachments-private" in url:
            return http_error(url, 404)
        if "partner/pinned-beads" in url or "acme/target-proj/" in url:
            return (200, "application/x-git-upload-pack-advertisement")
        return http_error(url, 404)

    probed = install_fake_http(monkeypatch, http_responder)
    _, create_calls = install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "beads", "research", "agents", "attachments-private"},
    )
    answer, _ = prompt_answers({"attachments sidecar": "y"})
    args = make_args(target_project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 0
    assert (
        "https://github.com/partner/pinned-beads/info/refs?service=git-upload-pack"
        in probed
    )
    assert [
        c["sdd_sidecar_suffix"]
        for c in create_calls
        if c["sdd_creation_authorized"] is True
    ] == ["attachments"]


def test_plans_disabled_verifies_beads_origin_via_git_remote_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, _ = init_project(
        tmp_path,
        monkeypatch,
        config_text=(
            "is_sase_managed: true\n"
            "repos:\n"
            "  sidecar:\n"
            "    builtin:\n"
            "      plans:\n"
            "        disabled: true\n"
        ),
    )
    probed = install_fake_http(monkeypatch, public_except_private_attachments)
    _, create_calls = install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"beads", "research", "agents", "attachments-private"},
    )
    answer, prompts = prompt_answers({"attachments sidecar": "y"})
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 0
    assert prompts
    assert read_sdd_store_record(project) is None
    assert (
        "https://github.com/acme/widget--beads/info/refs?service=git-upload-pack"
        in probed
    )
    assert [
        c["sdd_sidecar_suffix"]
        for c in create_calls
        if c["sdd_creation_authorized"] is True
    ] == ["attachments"]


def test_split_store_two_call_preserves_roles_with_single_adoption_and_no_repush(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for key, value in {
        "GIT_AUTHOR_EMAIL": "sase@example.test",
        "GIT_AUTHOR_NAME": "SASE Tests",
        "GIT_COMMITTER_EMAIL": "sase@example.test",
        "GIT_COMMITTER_NAME": "SASE Tests",
    }.items():
        monkeypatch.setenv(key, value)

    project, state_root = init_project(tmp_path, monkeypatch)
    git(project, "remote", "remove", "origin")
    git(project, "add", "sase/sase.yml")
    git(project, "commit", "-q", "-m", "chore: seed managed config")

    roles = (
        "plans",
        "beads",
        "research",
        "agents",
        "attachments",
        "attachments-private",
    )
    remotes = {role: bare_remote(tmp_path, f"widget--{role}") for role in roles}

    seed_plans = tmp_path / "seed-plans"
    git(tmp_path, "clone", "-q", str(remotes["plans"]), str(seed_plans))
    (seed_plans / "beads" / "events").mkdir(parents=True)
    (seed_plans / "beads" / "events" / "seed.jsonl").write_text(
        '{"id":"widget-1"}\n', encoding="utf-8"
    )
    git(seed_plans, "add", "beads")
    git(seed_plans, "commit", "-q", "-m", "seed bead store")
    git(seed_plans, "push", "-q", "origin", "main")

    def preflight(
        _primary: str, _workspace: str, options: dict[str, object]
    ) -> SddSidecarPreflight:
        role = str(options["sdd_sidecar_suffix"])
        return SddSidecarPreflight(
            status="not_found",
            provider="GitHub",
            host="github.com",
            repo=f"acme/widget--{role}",
            visibility=str(options.get("sdd_visibility") or "public"),
        )

    def create_remote(
        _primary: str, _workspace: str, options: dict[str, object]
    ) -> dict[str, object]:
        role = str(options["sdd_sidecar_suffix"])
        return {
            "schema_version": 1,
            "storage": "separate_repo",
            "provider": "github",
            "host": "github.com",
            "repo": f"acme/widget--{role}",
            "remote_url": f"file://{remotes[role]}",
            "discovery": "found",
            "created": True,
        }

    monkeypatch.setattr(
        "sase.main.repo_init_handler._project_provider_sdd_policy",
        lambda _root: "separate_repo",
    )
    monkeypatch.setattr("sase.workspace_provider.preflight_sdd_sidecar", preflight)
    monkeypatch.setattr("sase.workspace_provider.create_sdd_remote", create_remote)

    from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
    from sase.sdd import _bead_adoption as bead_adoption_mod
    from sase.sdd import _sidecar_init as sidecar_init_mod

    adopt_calls: list[Path] = []
    cleanup_calls: list[Path] = []
    push_calls: list[Path] = []
    orig_adopt = sidecar_init_mod.adopt_bead_state
    orig_cleanup = sidecar_init_mod.cleanup_plans_bead_state
    orig_push = sidecar_init_mod.push_sidecar
    assert orig_push is bead_adoption_mod.push_sidecar

    def spy_adopt(*args: Any, **kwargs: Any) -> Any:
        adopt_calls.append(Path(args[1]))
        return orig_adopt(*args, **kwargs)

    def spy_cleanup(*args: Any, **kwargs: Any) -> Any:
        cleanup_calls.append(Path(args[0]))
        return orig_cleanup(*args, **kwargs)

    def spy_push(root: Path, *args: Any, **kwargs: Any) -> Any:
        push_calls.append(Path(root))
        return orig_push(root, *args, **kwargs)

    monkeypatch.setattr("sase.sdd._sidecar_init.adopt_bead_state", spy_adopt)
    monkeypatch.setattr("sase.sdd._sidecar_init.cleanup_plans_bead_state", spy_cleanup)
    monkeypatch.setattr("sase.sdd._sidecar_init.push_sidecar", spy_push)
    monkeypatch.setattr("sase.sdd._bead_adoption.push_sidecar", spy_push)
    set_remote_visibility_prober(
        lambda url: "public" if "widget--beads" in url else "private"
    )
    pushes_at_prompt: list[int] = []
    answer, _ = prompt_answers({})

    def tracking_answer(prompt: str) -> str:
        if "attachments sidecar" in prompt:
            pushes_at_prompt.append(len(push_calls))
        return answer(prompt)

    try:
        args = make_args(project, no_commit=False)
        args._init_stdin = Tty()
        args._init_input_func = tracking_answer
        assert run_repo_init(args) == 0
    finally:
        set_remote_visibility_prober(None)

    assert len(adopt_calls) == 1
    assert len(cleanup_calls) == 1
    assert len(pushes_at_prompt) == 1
    assert push_calls.count(project / "sase" / "repos" / "plans") == 2
    assert push_calls.count(project / "sase" / "repos" / "beads") == 2
    assert push_calls.count(project / "sase" / "repos" / "research") == 1
    assert (
        push_calls.count(
            state_root / "projects" / "gh_acme__widget" / "repos" / "agents"
        )
        == 1
    )
    earlier_roots = {
        project / "sase" / "repos" / "plans",
        project / "sase" / "repos" / "beads",
        project / "sase" / "repos" / "research",
        state_root / "projects" / "gh_acme__widget" / "repos" / "agents",
    }
    assert all(path not in earlier_roots for path in push_calls[pushes_at_prompt[0] :])

    record = read_sdd_store_record(project)
    assert record is not None
    assert record.schema_version == 3
    assert set(record.sidecars) == set(roles)
    assert not (project / "sase" / "repos" / "plans" / "beads").exists()
    assert (project / "sase" / "repos" / "beads" / "events" / "seed.jsonl").is_file()

    out_lines = capsys.readouterr().out.splitlines()
    assert (
        out_lines.count(
            str(state_root / "projects" / "gh_acme__widget" / "repos" / "attachments")
        )
        == 1
    )
    assert out_lines.count(str(project / "sase" / "repos" / "beads" / "README.md")) == 1
