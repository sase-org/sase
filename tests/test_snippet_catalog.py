"""Tests for the project-aware Snipstop snippet catalog loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.core.project_lifecycle_wire import (
    PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
    ProjectRecordWire,
)
from sase.snippet.catalog import load_snippet_catalog
from sase.snippet.lookup import SnippetLookupError, lookup_snippet
from sase.macro import glossary_catalog as catalog_mod
from sase.macro.models import Macro


def _record(
    project_name: str, workspace: Path, *, display_name: str
) -> ProjectRecordWire:
    return ProjectRecordWire(
        schema_version=PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
        project_name=project_name,
        project_dir=f"/tmp/projects/{project_name}",
        project_file=f"/tmp/projects/{project_name}/{project_name}.sase",
        archive_file=None,
        workspace_dir=str(workspace),
        state="enabled",
        state_explicit=False,
        system_managed=False,
        active_claim_count=0,
        launchable=True,
        aliases=["demo"],
        warnings=[],
        parse_warnings=[],
        display_name=display_name,
    )


def _install_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    snipstop_yaml: str = "snippets: {}\n",
    project_overlay_yaml: str | None = None,
    key: str = "gh_demo__app",
    display_name: str = "demo",
) -> tuple[Path, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    snipstop_path = tmp_path / "snipstop" / "snippets.yml"
    snipstop_path.parent.mkdir(parents=True, exist_ok=True)
    snipstop_path.write_text(snipstop_yaml, encoding="utf-8")
    monkeypatch.setenv("SNIPSTOP_CONFIG", str(snipstop_path))
    if project_overlay_yaml is not None:
        (workspace / ".snipstop.yml").write_text(project_overlay_yaml, encoding="utf-8")
    monkeypatch.setattr(
        catalog_mod,
        "list_project_records",
        lambda *_a, **_k: [_record(key, workspace, display_name=display_name)],
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    return snipstop_path, workspace


def test_catalog_loads_named_project_without_changing_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snipstop_path, workspace = _install_project(
        tmp_path,
        monkeypatch,
        snipstop_yaml="snippets:\n  base: base$0\n",
        project_overlay_yaml="snippets:\n  todo: |-\n    TODO($1)$0\n",
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: {},
    )

    catalog = load_snippet_catalog("demo")

    assert Path.cwd() == tmp_path / "elsewhere"
    assert catalog.context.name == "demo"
    assert catalog.config_path == str(snipstop_path)
    assert catalog.project_overlay_path == str(workspace / ".snipstop.yml")
    todo = catalog.entry_for("todo")
    assert todo is not None
    assert todo.origin.kind == "project"
    assert todo.origin.path == str(workspace / ".snipstop.yml")
    assert "project_snipstop" in catalog.layer_names
    assert str(workspace / ".snipstop.yml") in catalog.layer_paths
    assert catalog.composed_templates["todo"].startswith("TODO")
    assert catalog.composed.alias_provenance["Todo"] == "todo"
    assert todo.capture_eligible is True
    assert todo.capture_field_count == 1


def test_catalog_ignores_untracked_cwd_project_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_cfg = tmp_path / "snipstop" / "snippets.yml"
    user_cfg.parent.mkdir(parents=True)
    user_cfg.write_text("snippets:\n  user: hi\n", encoding="utf-8")
    monkeypatch.setenv("SNIPSTOP_CONFIG", str(user_cfg))
    untracked = tmp_path / "untracked"
    untracked.mkdir()
    (untracked / ".snipstop.yml").write_text(
        "snippets:\n  secret: leaked\n", encoding="utf-8"
    )
    monkeypatch.chdir(untracked)
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})
    monkeypatch.setattr(catalog_mod, "list_project_records", lambda *_a, **_k: [])

    catalog = load_snippet_catalog()

    assert catalog.entry_for("user") is not None
    assert catalog.entry_for("secret") is None


def test_config_overrides_macro_and_keeps_shadowed_contribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(
        tmp_path,
        monkeypatch,
        project_overlay_yaml="snippets:\n  shared: |-\n    from config$0\n",
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: {
            "shared": Macro(
                name="shared",
                content="from xprompt",
                snippet=True,
                source_path="xprompts/shared.md",
            )
        },
    )

    catalog = load_snippet_catalog("demo")
    entry = catalog.entry_for("shared")

    assert entry is not None
    assert entry.raw_template == "from config$0"
    assert entry.origin.kind == "project"
    assert entry.contributions[0].kind == "macro"
    assert entry.contributions[0].shadowed_by == str(entry.origin.path)
    assert entry.contributions[-1].shadowed_by is None


def test_invalid_snipstop_layer_is_diagnostic_not_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(
        tmp_path,
        monkeypatch,
        snipstop_yaml="ace:\n  snippets:\n    bad: legacy\n",
    )
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})

    catalog = load_snippet_catalog("demo")

    assert catalog.entries == ()
    assert any("unknown field" in item.message for item in catalog.layer_diagnostics)


def test_suffix_trigger_and_capitalize_false_are_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(
        tmp_path,
        monkeypatch,
        snipstop_yaml=(
            "snippets:\n"
            '  "--":\n'
            '    body: "—"\n'
            "    match: suffix\n"
            "    capitalize: false\n"
            "  quiet:\n"
            "    body: hello\n"
            "    capitalize: false\n"
            "scopes:\n"
            "  sase:\n"
            "    sase_only: '%m:codex hi'\n"
        ),
    )
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})

    catalog = load_snippet_catalog("demo")

    dash = catalog.entry_for("--")
    quiet = catalog.entry_for("quiet")
    sase_only = catalog.entry_for("sase_only")
    assert dash is not None
    assert dash.match_mode == "suffix"
    assert dash.composed_template == "—"
    assert dash.aliases == ()
    assert quiet is not None
    assert quiet.aliases == ()
    assert "Quiet" not in catalog.composed_templates
    assert sase_only is not None
    assert sase_only.scope == "sase"
    assert sase_only.capture_eligible is False
    assert sase_only.capture_omission_reason == "scoped"


def test_lookup_exact_alias_and_unique_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(
        tmp_path,
        monkeypatch,
        snipstop_yaml=(
            "snippets:\n  helper: |\n    help$0\n  wrap: |\n    #[helper]$0\n"
        ),
    )
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})
    catalog = load_snippet_catalog("demo")

    assert lookup_snippet(catalog, "helper").trigger == "helper"
    assert lookup_snippet(catalog, "Helper").trigger == "helper"
    assert lookup_snippet(catalog, "wr").trigger == "wrap"
    with pytest.raises(SnippetLookupError, match="unknown snippet trigger"):
        lookup_snippet(catalog, "missing")


def test_lookup_ambiguous_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(
        tmp_path,
        monkeypatch,
        snipstop_yaml="snippets:\n  foo: |\n    F$0\n  food: |\n    D$0\n",
    )
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})
    catalog = load_snippet_catalog("demo")

    with pytest.raises(SnippetLookupError, match="did you mean"):
        lookup_snippet(catalog, "fo")


def test_relations_and_cycle_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(
        tmp_path,
        monkeypatch,
        snipstop_yaml=(
            "snippets:\n  outer: |\n    #[missing]$0\n  selfish: |\n    #[selfish]$0\n"
        ),
    )
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})
    catalog = load_snippet_catalog("demo")
    outer = catalog.entry_for("outer")
    selfish = catalog.entry_for("selfish")

    assert outer is not None
    assert outer.relations.calls[0].status == "missing"
    assert selfish is not None
    assert selfish.relations.calls[0].status == "cycle"
    codes = {item.code for item in catalog.composed.diagnostics}
    assert "missing_target" in codes
    assert "direct_cycle" in codes


def test_macro_overlay_respects_snipstop_alias_policy_and_scope_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(
        tmp_path,
        monkeypatch,
        snipstop_yaml=(
            "settings: {capitalize_aliases: false}\n"
            "snippets:\n  todo: '#[greet]'\n  '--': {match: suffix, body: '—'}\n"
            "scopes:\n  sase:\n    greet: hello\n"
        ),
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: {"demo": Macro(name="demo", content="test", snippet=True)},
    )
    catalog = load_snippet_catalog("demo")
    assert set(catalog.composed_templates) == {"--", "todo", "demo", "greet"}
    assert [d.code for d in catalog.composed.diagnostics] == ["scope_violation"]


def test_no_parent_overlay_or_invalid_spelling_in_editor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.snippet.catalog import editor_helper_entries

    (tmp_path / ".sase").mkdir()
    (tmp_path / ".snipstop.yml").write_text("snippets:\n  todo: parent\n")
    child = tmp_path / "child"
    child.mkdir()
    config = tmp_path / "snippets.yml"
    config.write_text("snippets:\n  bad-trigger: invalid\n  demo: valid\n")
    monkeypatch.setenv("SNIPSTOP_CONFIG", str(config))
    monkeypatch.setattr(catalog_mod, "list_project_records", lambda *_a, **_k: [])
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})
    catalog = load_snippet_catalog(launch_workspace=child)
    assert {row["trigger"] for row in editor_helper_entries(catalog)} == {
        "demo",
        "Demo",
    }
    assert catalog.project_overlay_path is None
    assert load_snippet_catalog(launch_workspace=tmp_path).entry_for("todo") is not None


def test_compose_hybrid_catalog_preserves_unguarded_variable() -> None:
    from sase.core._snippet_wire_common import SnippetDiagnostic
    from sase.core.snipstop_facade import SnipstopCatalogResult, SnipstopSettings
    from sase.snippet._catalog_build import _compose_hybrid_catalog

    snipstop = SnipstopCatalogResult(
        schema_version=1,
        config_path="snippets.yml",
        config_exists=True,
        project_overlay_path=None,
        revision_digest="r",
        config_digest="c",
        project_overlay_digest=None,
        settings=SnipstopSettings(
            capitalize_aliases=True, chezmoi=False, capture_tab_mode="tab"
        ),
        entries=(),
        composed_templates={},
        alias_provenance={},
        diagnostics=(
            SnippetDiagnostic(code="unguarded_variable", message="m", trigger="t"),
            SnippetDiagnostic(code="scope_violation", message="m", trigger="t"),
            SnippetDiagnostic(code="missing_target", message="m", trigger="t"),
        ),
    )
    hybrid = _compose_hybrid_catalog(
        explicit={},
        by_trigger={},
        snipstop=snipstop,
        snipstop_by_trigger={},
    )
    assert [d.code for d in hybrid.diagnostics] == [
        "unguarded_variable",
        "scope_violation",
    ]
