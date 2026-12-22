"""Tests for shared Snipstop add/update/move/delete mutations."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

from sase.core.project_lifecycle_wire import (
    PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
    ProjectRecordWire,
)
from sase.core.snippet_catalog_facade import (
    SnipstopMutationApplyResult,
    snipstop_content_digest,
)
from sase.macro import glossary_catalog as catalog_mod
from sase.macro.models import Macro
from sase.snippet.catalog import load_snippet_catalog
from sase.snippet.mutation import (
    SnippetConflictError,
    SnippetMutationError,
    SnippetReadOnlyError,
    add_snippet,
    delete_snippet,
    move_snippet,
    update_snippet,
)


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
        aliases=[],
        warnings=[],
        parse_warnings=[],
        display_name=display_name,
    )


def _install_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str | None,
    *,
    display_name: str = "demo",
) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    snipstop_path = tmp_path / "snipstop" / "snippets.yml"
    snipstop_path.parent.mkdir(parents=True, exist_ok=True)
    if body is not None:
        snipstop_path.write_text(body, encoding="utf-8")
    monkeypatch.setenv("SNIPSTOP_CONFIG", str(snipstop_path))
    monkeypatch.setattr(
        catalog_mod,
        "list_project_records",
        lambda *_a, **_k: [
            _record("gh_demo__app", workspace, display_name=display_name)
        ],
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: {},
    )
    return snipstop_path


def test_add_creates_snippet_and_preserves_unrelated_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(
        tmp_path,
        monkeypatch,
        "# keep\nversion: 1\nsnippets: {}\n",
    )

    outcome = add_snippet(
        "demo",
        "todo",
        "TODO($1)$0",
        target=str(config_path),
    )

    assert outcome.action == "created"
    assert outcome.created is True
    assert outcome.scope == "global"
    assert outcome.write_path == str(config_path)
    assert "sase snippet add" in outcome.restore_command
    assert outcome.unified_diff
    text = config_path.read_text(encoding="utf-8")
    assert "# keep" in text
    loaded = yaml.safe_load(text)
    assert loaded["snippets"]["todo"] == "TODO($1)$0"


def test_add_infers_sase_scope_for_sase_syntax_and_honors_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(tmp_path, monkeypatch, "version: 1\nsnippets: {}\n")

    sase_outcome = add_snippet(
        "demo",
        "mtest",
        "%m:codex hi",
        target=str(config_path),
    )
    forced_global = add_snippet(
        "demo",
        "rawtpl",
        "hello ${1:world}",
        scope="sase",
        target=str(config_path),
    )

    assert sase_outcome.scope == "sase"
    assert forced_global.scope == "sase"
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["scopes"]["sase"]["mtest"] == "%m:codex hi"
    assert loaded["scopes"]["sase"]["rawtpl"] == "hello ${1:world}"


def test_add_refuses_overwrite_without_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(
        tmp_path,
        monkeypatch,
        "snippets:\n  todo: OLD$0\n",
    )

    with pytest.raises(SnippetMutationError, match="already exists"):
        add_snippet("demo", "todo", "NEW$0", target=str(config_path))

    outcome = add_snippet("demo", "todo", "NEW$0", target=str(config_path), force=True)
    assert outcome.action == "replaced"
    assert (
        yaml.safe_load(config_path.read_text(encoding="utf-8"))["snippets"]["todo"]
        == "NEW$0"
    )


def test_add_refuses_macro_shadow_without_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(tmp_path, monkeypatch, "snippets: {}\n")
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: {
            "todo": Macro(name="todo", content="from xprompt", snippet=True)
        },
    )

    with pytest.raises(SnippetMutationError, match="already exists"):
        add_snippet("demo", "todo", "from config$0", target=str(config_path))

    outcome = add_snippet(
        "demo",
        "todo",
        "from config$0",
        target=str(config_path),
        force=True,
    )
    assert outcome.action == "shadowed"
    assert "-F" in outcome.restore_command


def test_dry_run_does_not_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(tmp_path, monkeypatch, "snippets: {}\n")
    original = config_path.read_text(encoding="utf-8")

    outcome = add_snippet(
        "demo",
        "todo",
        "TODO$0",
        target=str(config_path),
        dry_run=True,
    )

    assert outcome.dry_run is True
    assert outcome.unified_diff
    assert config_path.read_text(encoding="utf-8") == original


def test_stale_digest_raises_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(tmp_path, monkeypatch, "snippets: {}\n")
    stale = snipstop_content_digest(b"not-the-file")

    with pytest.raises(SnippetConflictError, match="reload and retry"):
        add_snippet(
            "demo",
            "todo",
            "TODO$0",
            target=str(config_path),
            expected_digest=stale,
        )


def test_partial_chezmoi_apply_failure_surfaces_source_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(tmp_path, monkeypatch, "snippets: {}\n")
    monkeypatch.setattr(
        "sase.snippet._mutation_upsert.apply_snipstop_upsert",
        lambda **_k: SnipstopMutationApplyResult(
            read_path=str(config_path),
            write_path=str(config_path),
            apply_target=str(config_path),
            source_saved=True,
            written_digest="a" * 64,
            via_chezmoi=True,
            chezmoi_applied=False,
            apply_error="chezmoi offline",
            conflict=None,
        ),
    )

    outcome = add_snippet("demo", "todo", "TODO$0", target=str(config_path))

    assert outcome.source_saved is True
    assert outcome.chezmoi_applied is False
    assert outcome.apply_error == "chezmoi offline"


def test_delete_reveals_shadowed_definition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(
        tmp_path,
        monkeypatch,
        "snippets:\n  todo: from config$0\n",
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: {
            "todo": Macro(
                name="todo",
                content="from xprompt",
                snippet=True,
                source_path="xprompts/todo.md",
            )
        },
    )

    outcome = delete_snippet("demo", "todo")

    assert outcome.action == "deleted"
    assert outcome.revealed is not None
    assert outcome.revealed.origin.kind == "macro"
    assert outcome.removed_paths == (str(config_path),)
    assert "-F" in outcome.restore_command
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert "todo" not in (loaded.get("snippets") or {})
    catalog = load_snippet_catalog("demo")
    assert catalog.entry_for("todo") is not None
    assert catalog.entry_for("todo").origin.kind == "macro"


def test_delete_disambiguates_multiple_scopes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(
        tmp_path,
        monkeypatch,
        "snippets:\n  dup: global\nscopes:\n  sase:\n    dup: sase\n",
    )

    with pytest.raises(SnippetMutationError, match="multiple scopes"):
        delete_snippet("demo", "dup")

    scoped = delete_snippet("demo", "dup", scope="sase")
    assert scoped.scope == "sase"
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert "dup" in loaded["snippets"]
    assert "dup" not in (loaded.get("scopes", {}).get("sase") or {})

    add_snippet("demo", "dup", "sase", scope="sase", force=True)
    both = delete_snippet("demo", "dup", all_scopes=True)
    assert both.action == "deleted"
    loaded_after = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert "dup" not in (loaded_after.get("snippets") or {})
    assert "dup" not in (loaded_after.get("scopes", {}).get("sase") or {})


def test_delete_refuses_macro_only_definition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(tmp_path, monkeypatch, "snippets: {}\n")
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: {
            "todo": Macro(name="todo", content="from xprompt", snippet=True)
        },
    )

    with pytest.raises(SnippetReadOnlyError, match="cannot delete"):
        delete_snippet("demo", "todo")


def test_delete_maps_alias_to_explicit_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(
        tmp_path,
        monkeypatch,
        "snippets:\n  helper: help$0\n",
    )

    outcome = delete_snippet("demo", "Helper")

    assert outcome.trigger == "helper"
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert not (loaded.get("snippets") or {})


def test_move_snippet_renames_and_rewrites_callers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(
        tmp_path,
        monkeypatch,
        'snippets:\n  outer: "hi #[inner]"\n  inner: "world"\n',
    )

    outcome = move_snippet(
        "demo",
        "inner",
        from_scope="global",
        to_scope="global",
        to_trigger="renamed",
    )

    assert outcome.trigger == "renamed"
    assert outcome.affected_backlinks == ("outer",)
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["snippets"]["outer"] == "hi #[renamed]"
    assert loaded["snippets"]["renamed"] == "world"
    assert "inner" not in loaded["snippets"]


def test_update_requires_existing_destination_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(tmp_path, monkeypatch, "snippets: {}\n")

    with pytest.raises(Exception, match="unknown snippet trigger"):
        update_snippet("demo", "todo", "NEW$0", target=str(config_path))


def test_add_at_config_path_writes_snippet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "custom.yml"
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: {})

    outcome = add_snippet(None, "saved", "body$0", target=str(config_path))

    assert outcome.created is True
    assert config_path.is_file()
    assert (
        yaml.safe_load(config_path.read_text(encoding="utf-8"))["snippets"]["saved"]
        == "body$0"
    )


def test_invalid_trigger_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _install_project(tmp_path, monkeypatch, "snippets: {}\n")

    with pytest.raises(SnippetMutationError, match="invalid"):
        add_snippet("demo", "bad-name!", "body$0", target=str(config_path))


def test_implicit_scope_uses_composed_body_and_honors_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_project(tmp_path, monkeypatch, "snippets:\n  demo: |-\n    one\n    two\n")
    assert add_snippet("demo", "greet", "#[demo]").scope == "sase"
    assert add_snippet("demo", "todo", "one\ntwo", scope="global").scope == "global"


@pytest.mark.parametrize("operation", ["upsert", "delete", "move"])
def test_write_rejects_change_since_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    config = _install_project(tmp_path, monkeypatch, "snippets:\n  demo: initial\n")
    original_digest = snipstop_content_digest(config.read_bytes())
    other_edit = "snippets:\n  demo: concurrent\n"
    name = f"apply_snipstop_{operation}"
    owner = importlib.import_module(f"sase.snippet._mutation_{operation}")
    apply = getattr(owner, name)

    def edit_before_apply(**kwargs):
        config.write_text(other_edit)
        return apply(**kwargs)

    monkeypatch.setattr(owner, name, edit_before_apply)
    with pytest.raises(SnippetConflictError) as conflict:
        if operation == "upsert":
            update_snippet("demo", "demo", "replacement")
        elif operation == "delete":
            delete_snippet("demo", "demo")
        else:
            move_snippet("demo", "demo", from_scope="global", to_scope="sase")
    assert conflict.value.path == str(config)
    assert conflict.value.expected == original_digest
    assert conflict.value.actual == snipstop_content_digest(other_edit)
    assert config.read_text() == other_edit


def test_invalid_explicit_target_never_writes_to_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _install_project(tmp_path, monkeypatch, "snippets: {}\n")
    with pytest.raises(SnippetMutationError, match="invalid snippet target"):
        add_snippet("demo", "demo", "test", target=str(tmp_path / "demo.txt"))
    assert config.read_text() == "snippets: {}\n"
