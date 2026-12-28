"""Configured projects from layer discovery through CLI and locked apply."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase import project_aliases, workspace_provider
from sase.config import core
from sase.config.inventory import build_config_inventory, serialize_config_layer
from sase.config.layers import ConfigLayer
from sase.core.paths import sase_projects_dir
from sase.doctor.checks_config_layers import check_config_layers
from sase.doctor.checks_project import _check_configured_projects
from sase.main import project_handler as cli
from sase.main import project_handler_add as add
from sase.main.parser import create_parser
from sase.project_onboarding.configured import AddRepoResolver, load_configured_projects
from sase.project_tags import (
    ProjectTagError,
    expand_project_tags,
    load_project_tag_catalog,
    validate_project_tags_for_launch,
)

from ._apply_test_support import KEY, FakeGh, fake_gh

__all__ = ["fake_gh"]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(core, "CONFIG_DIR", directory)
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    core.clear_config_cache()
    return directory / "sase.yml"


def args(*argv: str) -> Any:
    return create_parser(only="project").parse_args(["project", *argv])


def test_layers_and_repo_provenance(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config.write_text(
        "projects:\n  first: org/first\n  second: {repo: org/old, aliases: [old]}\n"
    )
    overlay = config.with_name("sase_overlay.yml")
    overlay.write_text("projects:\n  first: {aliases: [one]}\n  second: gh:org/new\n")
    config.with_name("sase_foreign.yml").write_text(
        "id: {machine_name: other}\nprojects: {first: git:unselected}\n"
    )
    local = tmp_path / "local.yml"
    local.write_text("projects: {first: git:local}\n")
    monkeypatch.setattr(core, "get_local_config_path", lambda: local)
    expected = {
        "first": {"repo": "org/first", "aliases": ["one"]},
        "second": {"repo": "gh:org/new", "aliases": ["old"]},
    }
    assert core.load_merged_config()["projects"] == expected
    assert core.load_merged_config_for_local_path(local)["projects"] == expected
    for locals_ in ([], [local]):
        field = build_config_inventory(local_paths=locals_).field("projects")
        assert field and field.effective_value == expected
    for layer in ("default", "plugin:demo", "local", "local:other.yml"):
        data = ConfigLayer(
            layer, None, True, "concatenate", data={"projects": expected}
        )
        assert "projects" not in serialize_config_layer(data)["value"]
    check = check_config_layers()
    assert any(
        "user-owned" in detail and "projects" in detail for detail in check.details
    )
    first, second = load_configured_projects()
    assert first.source == config and second.source == overlay
    assert first.aliases == ("one",) and second.aliases == ("old",)


def test_missing_catalog_cli_and_refresh(
    config: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    config.write_text("projects:\n  fleet: {repo: 'gh:org/code', aliases: [network]}\n")
    monkeypatch.setattr(
        workspace_provider, "probe_repo", lambda *_: pytest.fail("offline")
    )
    catalog = load_project_tag_catalog()
    fleet = next(t for t in catalog.targets if t.name == "fleet")
    assert (fleet.state, fleet.key, fleet.workflow_type) == (
        "not_set_up",
        "gh_org__code",
        "gh",
    )
    assert fleet.accent is None and fleet.accent_index is None
    with pytest.raises(ProjectTagError, match="sase project add fleet"):
        validate_project_tags_for_launch("+network work")
    with pytest.raises(ProjectTagError, match="configured but not set up"):
        expand_project_tags("+fleet work")
    assert cli._handle_list(args("list", "-j")) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert cli._handle_list(args("list", "-s", "all", "-j")) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert cli._handle_list(args("list")) == 0
    footer = capsys.readouterr().out
    assert "Not set up here yet: +fleet" in footer
    assert "sase project add NAME" in footer and "first launch" not in footer.lower()
    assert cli._handle_list(args("list", "-s", "not-set-up", "-j")) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"tag": "+fleet", "repo": "gh:org/code"}
    ]
    assert cli._handle_show(args("show", "network")) == 0
    detail = capsys.readouterr().out
    for value in (
        "+fleet",
        "gh:org/code",
        "network",
        str(config),
        "sase project add fleet",
    ):
        assert value in detail
    check = _check_configured_projects()
    assert check.status == "OK" and check.data["not_set_up"] == 1
    config.write_text("projects: {next: git:new}\n")
    assert load_project_tag_catalog().known_tags() == ["+home", "+next"]


def test_conflict_invalid_and_skipped_aliases(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_provider, "detect_workflow_type", lambda _: "git")
    spec = sase_projects_dir() / "here" / "here.sase"
    spec.parent.mkdir(parents=True)
    spec.write_text("PROJECT_NAME: taken\n")
    config.write_text(
        "projects:\n  taken: gh:org/other\n  broken: {aliases: [nope]}\n"
        "  good: {repo: git:good, aliases: [here, free]}\n"
    )
    assert [row.status for row in load_configured_projects()] == [
        "conflict",
        "invalid",
        "not_set_up",
    ]
    for name, error in [("taken", "gh:org/other"), ("broken", "repo is required")]:
        with pytest.raises(ProjectTagError, match=error):
            validate_project_tags_for_launch(f"+{name} work")
        with pytest.raises(ValueError, match=error):
            add._request_from_args(args("add", name))
    check = _check_configured_projects()
    assert check.status == "WARN"
    assert len(check.details) == 3 and len(check.next_steps) == 3
    assert "skipped aliases" in " ".join(check.details)
    assert expand_project_tags("+here work") == "#git:here work"
    with pytest.raises(ProjectTagError, match="add good"):
        validate_project_tags_for_launch("+free work")
    config.write_text("projects: [bad\n")
    assert expand_project_tags("+taken work") == "#git:here work"
    with pytest.raises(ValueError):
        add._request_from_args(args("add", "broken"))


def test_bare_git_remains_explicit_and_fields_override(config: Path) -> None:
    config.write_text("projects: {fleet: {repo: 'gh:org/code', aliases: [net]}}\n")
    for ref in ("fleet", "+FLEET", "gh:org/code", "org/code"):
        request = add._request_from_args(args("add", ref, "-n", "override"))
        assert request["target"]["identity_key"] == "github.com/org/code"
        assert request["requested"]["name"] == "override"
        assert request["requested"]["aliases"] == ["net"]
    request = add._request_from_args(args("add", "org/code", "-a", "mine"))
    assert request["requested"]["name"] == "fleet"
    assert request["requested"]["aliases"] == ["mine"]
    bare = add._request_from_args(args("add", "git:fleet"))
    assert bare["target"]["workflow_type"] == "git"
    plan = add.build_plan_document(bare, facts={})
    assert plan["apply_argv"][3] == "git:fleet"


def test_add_update_repeat_and_disabled(
    config: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    config.write_text("projects: {fleet: {repo: 'gh:sase-org/bob', aliases: [net]}}\n")
    assert add.handle_add(args("add", "+fleet", "--no-setup", "--yes")) == 0
    assert "every machine" not in capsys.readouterr().out
    assert load_configured_projects()[0].status == "ready"
    before = load_project_tag_catalog()
    config.write_text("projects: {gateway: {repo: 'sase-org/bob', aliases: [route]}}\n")
    assert load_configured_projects()[0].status == "update"
    target = next(t for t in load_project_tag_catalog().targets if t.key == KEY)
    assert target.name == "fleet" and set(target.aliases) == {"net", "route", "gateway"}
    assert target.accent == next(t.accent for t in before.targets if t.key == KEY)
    assert expand_project_tags("+route work") == f"#gh:{KEY} work"
    request = add._request_from_args(args("add", "gateway", "--no-setup"))
    plan = add.build_plan_document(request)
    project_aliases.add_project_alias_locked(KEY, "local")
    result = add.apply_plan(request, plan=plan, emit=lambda _: None)
    assert result["status"] == "ok", result
    assert add.handle_add(args("add", "sase-org/bob", "--yes", "--no-setup")) == 0
    assert fake_gh.resolve_calls == ["sase-org/bob"]
    record = cli.get_project_record(KEY)
    assert record.display_name == "gateway"
    assert record.aliases == ["local", "net", "route"]
    cli.set_project_state_locked(KEY, "disabled")
    config.write_text("projects: {gateway: {repo: 'sase-org/bob', aliases: [new]}}\n")
    with pytest.raises(ProjectTagError, match="disabled"):
        validate_project_tags_for_launch("+new work")


def test_unconfigured_suggestion(
    config: Path, fake_gh: FakeGh, capsys: pytest.CaptureFixture[str]
) -> None:
    assert add.handle_add(args("add", "gh:sase-org/bob", "--no-setup", "--yes")) == 0
    assert (
        "To have it on every machine, add to projects in sase.yml:  bob: gh:sase-org/bob"
        in capsys.readouterr().out
    )


def test_project_config_cannot_redirect_parse_probe_or_checkout(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.workspace_provider._hookspec import RepoProbe

    config.write_text("projects: {fleet: gh:org/code}\n")
    local = tmp_path / "local.yml"
    monkeypatch.setattr(core, "get_local_config_path", lambda: local)
    monkeypatch.setattr(
        core, "_trusted_effective_local_layer", lambda _path, data: (data, None)
    )
    observed = []

    def probe(workflow: str, ref: str) -> RepoProbe:
        parsed = workspace_provider.parse_repo_ref(workflow, ref)
        assert parsed
        observed.append(("probe", parsed.host))
        return RepoProbe(status="found", parsed=parsed, sase_managed=True)

    def checkout(ref: str, workflow: str) -> None:
        parsed = workspace_provider.parse_repo_ref(workflow, ref)
        assert parsed
        observed.append(("checkout", parsed.host))
        raise ValueError("stop before cloning")

    monkeypatch.setattr(workspace_provider, "probe_repo", probe)
    monkeypatch.setattr(workspace_provider, "resolve_ref", checkout)
    for host in ("first.example.org", "second.example.org"):
        local.write_text(f"github_hosts: [{host}]\nprojects: {{fleet: git:redirect}}\n")
        core.clear_config_cache()
        assert core.load_merged_config()["github_hosts"] == [host]
        resolver = AddRepoResolver.load()
        preview = resolver.parse("gh", "org/code")
        assert preview and preview.host == "github.com"
        resolver.probe("gh", "org/code")
        other = resolver.parse("gh", "org/other")
        assert other and other.host == host
        for ref in ("fleet", "gh:org/code"):
            request = add._request_from_args(args("add", ref, "--no-setup"))
            assert request["target"]["identity_key"] == "github.com/org/code"
            plan = add.build_plan_document(request)
            result = add.apply_plan(request, plan=plan, emit=lambda _: None)
            assert "stop before cloning" in result["message"]
            assert core.load_merged_config()["github_hosts"] == [host]
    assert observed.count(("checkout", "github.com")) == 4
    assert {host for _, host in observed} == {"github.com"}


def test_reviewed_empty_aliases_and_changed_binding(
    config: Path, fake_gh: FakeGh
) -> None:
    config.write_text("projects: {fleet: gh:sase-org/bob}\n")
    request = add._request_from_args(args("add", "fleet", "--no-setup"))
    plan = add.build_plan_document(request)
    apply_args = args(*plan["apply_argv"][2:])
    config.write_text(
        "projects: {fleet: {repo: 'gh:sase-org/bob', aliases: [unreviewed]}}\n"
    )
    assert add._request_from_args(apply_args)["requested"] == request["requested"]
    config.write_text("projects: {fleet: gh:sase-org/other}\n")
    with pytest.raises(ValueError, match="changed"):
        add._request_from_args(apply_args)
    assert fake_gh.resolve_calls == []
