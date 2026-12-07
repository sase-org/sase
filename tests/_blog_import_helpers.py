"""Shared support for the split blog import tests."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "blog_import"
FIXTURE_NOTE = ROOT / "tests" / "fixtures" / "blog_import" / "essay.md"


def load_tool() -> ModuleType:
    loader = SourceFileLoader("blog_import_tool", str(TOOL_PATH))
    spec = importlib.util.spec_from_file_location(
        "blog_import_tool", TOOL_PATH, loader=loader
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["blog_import_tool"] = module
    spec.loader.exec_module(module)
    return module


def vault(tmp_path: Path, body: str, *, name: str = "note.md") -> Path:
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / ".obsidian" / "app.json").write_text("{}\n", encoding="utf-8")
    note = vault / name
    note.write_text(body, encoding="utf-8")
    return note


def make_docs(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    (docs / "blog" / "posts").mkdir(parents=True)
    (docs / "images" / "blog").mkdir(parents=True)
    return docs


def convert(
    tool: ModuleType,
    note: Path,
    docs: Path,
    *,
    mode: str = "publish",
    prettier: bool = False,
    publish_date: dt.date | None = None,
) -> object:
    return tool.convert_note(
        note,
        docs_dir=docs,
        mode=mode,
        repo_root=ROOT,
        publish_date=publish_date or dt.date(2026, 12, 6),
        prettier=prettier,
    )


def issue_text(issues: list[object]) -> str:
    return "\n".join(issue.render() for issue in issues)
