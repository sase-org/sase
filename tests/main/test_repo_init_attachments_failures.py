"""Regression coverage for attachments-verification refusal and failure modes."""

from __future__ import annotations

import argparse
from io import StringIO
import json
from pathlib import Path
import time
from typing import Any

import pytest

from sase.main.init_onboarding import (
    _run_init_onboarding_result,
    run_init_onboarding_all,
)
from sase.main.init_project_scope import InitProjectTarget
from sase.main.init_registry import InitCommandSpec
from sase.main.repo_init_handler import plan_repo_init, run_repo_init
from sase.sdd._sidecar_init import SidecarInitSpec
from sase.sdd._store_records import read_sdd_store_record, write_sdd_store_record
from sase.sdd._store_types import (
    SDD_STORAGE_SIDECAR_REPOS,
    SddSidecar,
    SddStoreRecord,
)
from tests.main._repo_init_attachments_helpers import (
    http_error,
    init_project,
    install_fake_http,
    install_hosted_provider,
    prompt_answers,
    public_except_private_attachments,
)
from tests.main._repo_init_handler_creation_helpers import Tty, make_args
from tests.main.init_onboarding_helpers import _args as _onboarding_args
from tests.main.init_onboarding_helpers import _reject_prompt


def test_disabled_beads_with_stale_record_cannot_authorize_attachments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, _ = init_project(
        tmp_path,
        monkeypatch,
        config_text=(
            "is_sase_managed: true\n"
            "repos:\n"
            "  sidecar:\n"
            "    builtin:\n"
            "      beads:\n"
            "        disabled: true\n"
            "      attachments:\n"
            "        disabled: false\n"
        ),
    )
    stale = SddStoreRecord(
        schema_version=3,
        storage=SDD_STORAGE_SIDECAR_REPOS,
        provider="github",
        host="github.com",
        discovery="found",
        sidecars={
            "plans": SddSidecar(
                "acme/widget--plans", "git@github.com:acme/widget--plans.git"
            ),
            "beads": SddSidecar(
                "acme/widget--beads", "git@github.com:acme/widget--beads.git"
            ),
        },
    )
    write_sdd_store_record(project, stale)
    probed = install_fake_http(monkeypatch, public_except_private_attachments)
    _, create_calls = install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "research", "agents", "attachments-private"},
    )
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = lambda _p: pytest.fail("must not prompt without beads")

    assert run_repo_init(args) == 0
    assert [c for c in create_calls if c["sdd_sidecar_suffix"] == "attachments"] == []
    assert all("widget--beads" not in url for url in probed)
    err = capsys.readouterr().err
    assert "attachments sidecar creation skipped" in err
    assert "not enabled" in err
    assert "visibility: private" not in err


def test_absent_beads_spec_with_stale_record_cannot_authorize_attachments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.main._repo_init_sidecars import run_configured_sidecars

    project, _ = init_project(tmp_path, monkeypatch)
    stale = SddStoreRecord(
        schema_version=3,
        storage=SDD_STORAGE_SIDECAR_REPOS,
        provider="github",
        host="github.com",
        discovery="found",
        sidecars={
            "plans": SddSidecar(
                "acme/widget--plans", "git@github.com:acme/widget--plans.git"
            ),
            "beads": SddSidecar(
                "acme/widget--beads", "git@github.com:acme/widget--beads.git"
            ),
        },
    )
    write_sdd_store_record(project, stale)
    probed = install_fake_http(
        monkeypatch,
        lambda _url: (200, "application/x-git-upload-pack-advertisement"),
    )
    _, create_calls = install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans"},
    )
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = lambda _p: pytest.fail("must not prompt without beads")

    specs = (
        SidecarInitSpec("plans", repo="acme/widget--plans", visibility="public"),
        SidecarInitSpec(
            "attachments", repo="acme/widget--attachments", visibility="public"
        ),
    )
    assert run_configured_sidecars(args, project, specs) == 0
    assert [c for c in create_calls if c["sdd_sidecar_suffix"] == "attachments"] == []
    assert probed == []
    err = capsys.readouterr().err
    assert "attachments sidecar creation skipped" in err
    assert "not enabled" in err
    assert "visibility: private" not in err


def test_attachments_only_spec_skips_empty_initial_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.main._repo_init_sidecars import run_configured_sidecars

    project, _ = init_project(tmp_path, monkeypatch)
    install_hosted_provider(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "sase.sdd._sidecar_init.initialize_sidecars",
        lambda *_args, **_kwargs: pytest.fail(
            "must skip empty initial initialize_sidecars call"
        ),
    )
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = lambda _p: pytest.fail("must not prompt without beads")

    specs = (
        SidecarInitSpec(
            "attachments", repo="acme/widget--attachments", visibility="public"
        ),
    )
    assert run_configured_sidecars(args, project, specs) == 0
    assert "attachments sidecar creation skipped" in capsys.readouterr().err


def test_private_beads_override_reports_private_setting_without_attachments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, _ = init_project(
        tmp_path,
        monkeypatch,
        config_text=(
            "is_sase_managed: true\n"
            "repos:\n"
            "  sidecar:\n"
            "    builtin:\n"
            "      beads:\n"
            "        visibility: private\n"
            "      attachments:\n"
            "        disabled: false\n"
        ),
    )
    install_fake_http(monkeypatch, public_except_private_attachments)
    _, create_calls = install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "beads", "research", "agents", "attachments-private"},
    )
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = lambda _p: pytest.fail("must not prompt when beads private")

    assert run_repo_init(args) == 0
    assert [c for c in create_calls if c["sdd_sidecar_suffix"] == "attachments"] == []
    err = capsys.readouterr().err
    assert "repos.sidecar.builtin.beads.visibility: private" in err


@pytest.mark.parametrize("primary_http", [404, 403])
def test_private_or_unverifiable_primary_never_creates_public_attachments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    primary_http: int,
) -> None:
    project, _ = init_project(tmp_path, monkeypatch)
    install_fake_http(monkeypatch, lambda url: http_error(url, primary_http))
    _, create_calls = install_hosted_provider(tmp_path, monkeypatch)
    answer, prompts = prompt_answers({})
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 0
    assert all(c["sdd_sidecar_suffix"] != "attachments" for c in create_calls)
    assert all("attachments sidecar repository" not in p for p in prompts)
    beads_create = next(c for c in create_calls if c["sdd_sidecar_suffix"] == "beads")
    assert beads_create["sdd_visibility"] == "private"


@pytest.mark.parametrize(
    ("beads_http", "prime_public_cache", "expected_snippet"),
    [
        (404, False, "denied anonymous access"),
        (403, False, "unavailable or inconclusive"),
        (403, True, "unavailable or inconclusive"),
    ],
)
def test_inaccessible_or_unknown_beads_never_blames_yaml_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    beads_http: int,
    prime_public_cache: bool,
    expected_snippet: str,
) -> None:
    project, state_root = init_project(tmp_path, monkeypatch)
    if prime_public_cache:
        cache_file = state_root / "remote_visibility_cache.json"
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps(
                {
                    "https://github.com/acme/widget--beads/info/refs?service=git-upload-pack": {
                        "visibility": "public",
                        "expires_at": time.time() + 3600,
                    }
                }
            ),
            encoding="utf-8",
        )

    def http_responder(url: str) -> Any:
        if "acme/widget/" in url:
            return (200, "application/x-git-upload-pack-advertisement")
        return http_error(url, beads_http)

    install_fake_http(monkeypatch, http_responder)
    _, create_calls = install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "beads", "research", "agents", "attachments-private"},
    )
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = lambda _p: pytest.fail("must not prompt on failed check")

    assert run_repo_init(args) == 0
    assert [c for c in create_calls if c["sdd_sidecar_suffix"] == "attachments"] == []
    err = capsys.readouterr().err
    assert "attachments sidecar creation skipped" in err
    assert expected_snippet in err
    assert "sase repo init" in err
    assert "visibility: private" not in err


def test_optional_decline_and_provider_failure_leave_roles_intact_for_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, _ = init_project(tmp_path, monkeypatch)
    install_fake_http(monkeypatch, public_except_private_attachments)
    install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "beads", "research", "agents", "attachments-private"},
        fail_create_roles={"attachments"},
    )

    decline_args = make_args(project)
    decline_args._init_stdin = Tty()
    decline_args._init_input_func, _ = prompt_answers({"attachments sidecar": "n"})
    assert run_repo_init(decline_args) == 0
    assert "attachments sidecar creation declined" in capsys.readouterr().err
    record = read_sdd_store_record(project)
    assert record is not None and record.beads is not None
    assert record.sidecar_for_kind("attachments") is None

    fail_args = make_args(project)
    fail_args._init_stdin = Tty()
    fail_args._init_input_func, _ = prompt_answers({"attachments sidecar": "y"})
    assert run_repo_init(fail_args) == 1
    assert (
        "provider failed creating acme/widget--attachments" in capsys.readouterr().err
    )
    assert read_sdd_store_record(project) is not None

    install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "beads", "research", "agents", "attachments-private"},
    )
    retry_args = make_args(project)
    retry_args._init_stdin = Tty()
    retry_args._init_input_func, _ = prompt_answers({"attachments sidecar": "y"})
    assert run_repo_init(retry_args) == 0
    final_record = read_sdd_store_record(project)
    assert final_record is not None
    assert final_record.sidecar_for_kind("attachments") is not None


def test_first_call_materialization_failure_stops_before_attachments_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, _ = init_project(tmp_path, monkeypatch)

    def http_responder(url: str) -> Any:
        if "widget--beads" in url:
            pytest.fail(f"must not probe beads after materialization failure: {url}")
        return public_except_private_attachments(url)

    install_fake_http(monkeypatch, http_responder)
    install_hosted_provider(tmp_path, monkeypatch, fail_create_roles={"beads"})
    answer, prompts = prompt_answers({"attachments sidecar": "y"})
    args = make_args(project)
    args._init_stdin = Tty()
    args._init_input_func = answer

    assert run_repo_init(args) == 1
    assert all("attachments sidecar repository" not in p for p in prompts)
    assert "provider failed creating acme/widget--beads" in capsys.readouterr().err


def test_no_commit_non_tty_onboarding_and_check_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, _ = init_project(tmp_path, monkeypatch)
    probed = install_fake_http(monkeypatch, public_except_private_attachments)
    install_hosted_provider(
        tmp_path,
        monkeypatch,
        existing_roles={"plans", "beads", "research", "agents", "attachments-private"},
    )

    plan = plan_repo_init(make_args(project, check=True))
    assert plan.requires_tty is True
    assert any("attachments sidecar repository" in a.detail for a in plan.actions)
    assert all("widget--beads" not in url for url in probed)

    non_tty_args = make_args(project, yes=True)
    non_tty_args._init_stdin = StringIO()
    assert run_repo_init(non_tty_args) == 0
    assert "interactive confirmation is required" in capsys.readouterr().err
    assert all("widget--beads" not in url for url in probed)

    project_file = tmp_path / "widget-batch.sase"
    project_file.write_text("NAME: widget\n", encoding="utf-8")
    target = InitProjectTarget(
        project_name="widget",
        display_name="widget",
        project_file=project_file,
        workspace_dir=project,
    )
    repo_spec = InitCommandSpec("repo", "Repos", plan_repo_init, run_repo_init)
    onboard_args = _onboarding_args(yes=True, project=["widget"])
    onboard_args.no_commit = True
    assert (
        run_init_onboarding_all(
            onboard_args,
            specs=(repo_spec,),
            stdin=StringIO(),
            input_func=_reject_prompt,
            targets=(target,),
        )
        == 1
    )
    monkeypatch.chdir(project)
    bare_args = argparse.Namespace(
        all=False,
        check=False,
        diff=False,
        enable_project_memory=False,
        no_commit=True,
        path=str(project),
        yes=True,
    )
    bare_result = _run_init_onboarding_result(
        bare_args, specs=(repo_spec,), stdin=StringIO()
    )
    assert bare_result.exit_code == 0
    assert bare_result.status == "needs_attention"

    publish_flags: list[bool] = []
    from sase.sdd import _sidecar_init as sidecar_init_mod

    real_init = sidecar_init_mod.initialize_sidecars

    def spy_init(
        workspace_dir: str | Path,
        workspace_num: int,
        sidecar_specs: tuple[SidecarInitSpec, ...],
        *,
        creation_authorized: dict[str, bool] | None = None,
        publish_sidecar_changes: bool = True,
    ) -> Any:
        publish_flags.append(publish_sidecar_changes)
        return real_init(
            workspace_dir,
            workspace_num,
            sidecar_specs,
            creation_authorized=creation_authorized,
            publish_sidecar_changes=publish_sidecar_changes,
        )

    monkeypatch.setattr("sase.sdd._sidecar_init.initialize_sidecars", spy_init)
    nc_args = make_args(project, no_commit=True)
    nc_args._init_stdin = Tty()
    nc_args._init_input_func, _ = prompt_answers({"attachments sidecar": "y"})
    assert run_repo_init(nc_args) == 0
    assert publish_flags == [False, False]
