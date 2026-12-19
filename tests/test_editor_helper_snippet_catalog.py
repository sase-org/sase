from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import pytest
import yaml

from sase.integrations.editor_helpers import handle_editor_helper_bridge
from sase.main.parser import create_parser
from sase.macro.models import UNSET, InputArg, Macro


def _install_snippet_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    macros: dict[str, Macro],
    snippets: dict[str, str],
) -> None:
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: macros,
    )
    config = tmp_path / ".config" / "snipstop" / "snippets.yml"
    config.parent.mkdir(parents=True)
    config.write_text(
        yaml.safe_dump({"version": 1, "snippets": snippets}), encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SNIPSTOP_CONFIG", str(config))


def test_parser_accepts_editor_helper_bridge_snippet_catalog() -> None:
    args = create_parser().parse_args(["editor", "helper-bridge", "snippet-catalog"])

    assert args.command == "editor"
    assert args.editor_subcommand == "helper-bridge"
    assert args.editor_helper_bridge_subcommand == "snippet-catalog"


def test_editor_helper_bridge_snippet_catalog_merges_macro_and_snipstop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    macros = {
        "helper": Macro(
            name="helper",
            content="Help with {{ topic }}",
            inputs=[InputArg(name="topic", default=UNSET)],
            source_path="macros/helper.md",
            snippet=True,
            description="Helper prompt",
        )
    }
    _install_snippet_sources(tmp_path, monkeypatch, macros, {"user_snip": "User $1$0"})

    stdout = io.StringIO()
    stderr = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="snippet-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 2})),
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert code == 0
    assert stderr.getvalue() == ""
    assert data["schema_version"] == 2
    assert data["result"]["status"] == "success"
    assert data["result"]["message"] == "loaded 4 snippet(s)"
    assert data["context"] == {"project": None, "scope": "all_known"}
    assert data["stats"] == {"total_count": 4}
    entries = {entry["trigger"]: entry for entry in data["entries"]}
    assert entries["Helper"] == {
        "trigger": "Helper",
        "template": "Help with $1$0",
        "source": "macro",
        "macro_name": "helper",
        "description": "Helper prompt",
        "source_path_display": "macros/helper.md",
        "match_mode": "word",
        "scope": None,
    }
    assert entries["User_snip"] == {
        "trigger": "User_snip",
        "template": "User $1$0",
        "source": "snipstop",
        "macro_name": None,
        "description": None,
        "source_path_display": "~/.config/snipstop/snippets.yml",
        "match_mode": "word",
        "scope": "global",
    }
    assert entries["user_snip"]["source"] == "snipstop"
    assert entries["user_snip"]["match_mode"] == "word"
    assert entries["user_snip"]["scope"] == "global"


def test_editor_helper_bridge_snippet_catalog_user_overrides_macro(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    macros = {
        "shared": Macro(
            name="shared",
            content="from macro",
            source_path="macros/shared.md",
            snippet=True,
        )
    }
    _install_snippet_sources(
        tmp_path,
        monkeypatch,
        macros,
        {
            "shared": "from user",
            "Shared": "authored capital",
            "bad-trigger": "no",
        },
    )

    stdout = io.StringIO()
    stderr = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="snippet-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 2})),
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    entries = {entry["trigger"]: entry for entry in data["entries"]}
    assert code == 0
    assert stderr.getvalue() == ""
    assert list(entries) == ["Shared", "shared"]
    assert data["stats"] == {"total_count": 2}
    assert entries["Shared"]["template"] == "authored capital"
    assert entries["Shared"]["source"] == "snipstop"
    assert entries["shared"]["template"] == "from user"
    assert entries["shared"]["source"] == "snipstop"


def test_editor_helper_bridge_snippet_catalog_composes_nested_macros(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    macros = {
        "leaf": Macro(name="leaf", content="leaf text", snippet=None),
        "outer": Macro(name="outer", content="outer #leaf", snippet=True),
    }
    _install_snippet_sources(tmp_path, monkeypatch, macros, {})

    stdout = io.StringIO()
    stderr = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="snippet-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 2})),
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert code == 0
    assert stderr.getvalue() == ""
    assert data["entries"] == [
        {
            "trigger": "Outer",
            "template": "Outer leaf text$0",
            "source": "macro",
            "macro_name": "outer",
            "description": None,
            "source_path_display": None,
            "match_mode": "word",
            "scope": None,
        },
        {
            "trigger": "outer",
            "template": "outer leaf text$0",
            "source": "macro",
            "macro_name": "outer",
            "description": None,
            "source_path_display": None,
            "match_mode": "word",
            "scope": None,
        },
    ]


def test_editor_helper_bridge_snippet_catalog_resolves_snippet_references(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    macros = {
        "helper": Macro(
            name="helper",
            content="Help {{ topic }}",
            inputs=[InputArg(name="topic", default=UNSET)],
            snippet=True,
        ),
        "outer": Macro(
            name="outer",
            content="#[user_snip] {{ topic }}",
            inputs=[InputArg(name="topic", default=UNSET)],
            snippet=True,
        ),
    }
    _install_snippet_sources(
        tmp_path,
        monkeypatch,
        macros,
        {"user_snip": "User $1$0", "wrap": "#[helper(World)] $1$0"},
    )

    stdout = io.StringIO()
    stderr = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="snippet-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 2})),
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    entries = {entry["trigger"]: entry for entry in data["entries"]}
    assert code == 0
    assert stderr.getvalue() == ""
    assert entries["outer"]["template"] == "User $1 $2$0"
    assert entries["wrap"]["template"] == "Help World $1$0"


def test_editor_helper_bridge_snippet_aliases_keep_provenance_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    macros = {
        "foo": Macro(
            name="foo",
            content="foo {{ topic }}",
            inputs=[InputArg(name="topic", default=UNSET)],
            source_path="macros/foo.md",
            snippet=True,
            description="Foo source",
        )
    }
    _install_snippet_sources(
        tmp_path,
        monkeypatch,
        macros,
        {
            "wrap": "#[Foo] tail $1$0",
            "bad-trigger": "filtered before composition",
        },
    )

    stdout = io.StringIO()
    stderr = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="snippet-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 2})),
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert code == 0
    assert stderr.getvalue() == ""
    assert data["result"]["message"] == "loaded 4 snippet(s)"
    assert data["stats"] == {"total_count": 4}
    assert [entry["trigger"] for entry in data["entries"]] == [
        "Foo",
        "Wrap",
        "foo",
        "wrap",
    ]
    entries = {entry["trigger"]: entry for entry in data["entries"]}
    assert entries["Foo"] == {
        "trigger": "Foo",
        "template": "Foo $1$0",
        "source": "macro",
        "macro_name": "foo",
        "description": "Foo source",
        "source_path_display": "macros/foo.md",
        "match_mode": "word",
        "scope": None,
    }
    assert entries["Wrap"] == {
        "trigger": "Wrap",
        "template": "Foo $1 tail $2$0",
        "source": "snipstop",
        "macro_name": None,
        "description": None,
        "source_path_display": "~/.config/snipstop/snippets.yml",
        "match_mode": "word",
        "scope": "global",
    }
    assert entries["foo"]["template"] == "foo $1$0"
    assert entries["wrap"]["template"] == "Foo $1 tail $2$0"
    assert "bad-trigger" not in entries
