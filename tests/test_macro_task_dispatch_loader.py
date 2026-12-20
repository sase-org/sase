"""Loader-level task_dispatch discovery, shadowing, and load-issue tests."""

from __future__ import annotations

import importlib
import sys
from contextlib import ExitStack, contextmanager
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

from sase.macro._loader_sources_common import namespace_macro
from sase.macro.load_issues import collect_macro_load_issues
from sase.macro.loader import get_all_macros, load_macros_from_plugins
from sase.macro.loader_sources import load_macro_from_file

_PARENT_PLAN_MACRO = """\
---
name: research_swarm
input:
  prompt: text
  bead_id:
    type: word
    default: null
  plan:
    type: bool
    default: false
  linker:
    type: bool
    default: false
  image:
    type: bool
    default: false
  diagrams:
    type: bool
    default: null
  audio:
    type: bool
    default: false
task_dispatch:
  prompt_input: prompt
  bead_input: bead_id
  delivery_kind: research
  output_stores: [research, agents]
  plan_arg: plan
  linker_args: [linker, image, diagrams, audio]
---
Investigate {{ prompt }}
"""

_NO_DISPATCH_MACRO = """\
---
name: research_swarm
input:
  prompt: text
---
Plain body
"""

_MALFORMED_MACRO = """\
---
name: research_swarm
input:
  prompt: text
  bead_id:
    type: word
    default: null
  plan:
    type: bool
    default: false
  linker:
    type: bool
    default: false
task_dispatch:
  prompt_input: prompt
  bead_input: bead_id
  delivery_kind: agents
  output_stores: [research]
  plan_arg: plan
  linker_args: [linker]
---
Bad delivery
"""


def _write_plugin(
    tmp_path: Path, monkeypatch, *, content: str, package: str | None = None
) -> object:
    if package is None:
        package = f"dispatch_plugin_{tmp_path.name.replace('-', '_')}"
    package_dir = tmp_path / package
    macros_dir = package_dir / "macros"
    macros_dir.mkdir(parents=True)
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    (macros_dir / "research_swarm.md").write_text(content, encoding="utf-8")
    sys.modules.pop(package, None)
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module(package)


@contextmanager
def _empty_catalog(*, plugins: dict, files: dict) -> Iterator[None]:
    patches = (
        patch("sase.macro.loader.load_macros_from_internal", return_value={}),
        patch("sase.macro.loader.load_macros_from_default_files", return_value={}),
        patch("sase.macro.loader.load_macros_from_plugins", return_value=plugins),
        patch("sase.macro.loader.load_macros_from_config", return_value={}),
        patch("sase.macro.loader.load_macros_from_project", return_value={}),
        patch("sase.macro.loader._load_registered_project_macros", return_value={}),
        patch("sase.macro.loader._load_contextual_memory_macros", return_value={}),
        patch("sase.macro.loader.load_skills_from_package", return_value={}),
        patch("sase.macro.loader.load_skills_from_plugins", return_value={}),
        patch("sase.macro.loader.load_skills_from_files", return_value={}),
        patch("sase.macro.loader.detect_project", return_value=None),
        patch("sase.macro.loader.load_macros_from_files", return_value=files),
    )
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        yield


def test_plugin_macro_is_discovered_with_task_dispatch(
    tmp_path: Path, monkeypatch
) -> None:
    module = _write_plugin(tmp_path, monkeypatch, content=_PARENT_PLAN_MACRO)
    with (
        patch(
            "sase.macro.loader_sources_plugins.discover_macro_plugin_modules",
            return_value=[module],
        ),
        patch(
            "sase.macro.loader_sources_plugins.macro_plugins_disabled",
            return_value=False,
        ),
    ):
        result = load_macros_from_plugins()

    macro = result["research_swarm"]
    assert macro.task_dispatch is not None
    assert macro.task_dispatch.prompt_input == "prompt"
    assert macro.task_dispatch.bead_input == "bead_id"
    assert macro.task_dispatch.output_stores == ("research", "agents")
    assert macro.task_dispatch.linker_args == (
        "linker",
        "image",
        "diagrams",
        "audio",
    )


def test_macro_without_task_dispatch_loads_as_none(tmp_path: Path) -> None:
    path = tmp_path / "plain.md"
    path.write_text(_NO_DISPATCH_MACRO, encoding="utf-8")
    macro = load_macro_from_file(path)
    assert macro is not None
    assert macro.task_dispatch is None


def test_malformed_task_dispatch_is_recorded_load_issue(tmp_path: Path) -> None:
    path = tmp_path / "bad.md"
    path.write_text(_MALFORMED_MACRO, encoding="utf-8")
    with collect_macro_load_issues() as issues:
        macro = load_macro_from_file(path)
    assert macro is None
    assert issues
    assert issues[0].source == str(path)
    assert issues[0].kind == "input_type"
    assert "task_dispatch.delivery_kind" in issues[0].error
    assert "expected `research`" in issues[0].error


def test_file_shadow_keeps_winner_without_dispatch(tmp_path: Path, monkeypatch) -> None:
    module = _write_plugin(tmp_path, monkeypatch, content=_PARENT_PLAN_MACRO)
    with (
        patch(
            "sase.macro.loader_sources_plugins.discover_macro_plugin_modules",
            return_value=[module],
        ),
        patch(
            "sase.macro.loader_sources_plugins.macro_plugins_disabled",
            return_value=False,
        ),
    ):
        plugin_macros = load_macros_from_plugins()
    assert plugin_macros["research_swarm"].task_dispatch is not None

    path = tmp_path / "research_swarm.md"
    path.write_text(_NO_DISPATCH_MACRO, encoding="utf-8")
    winner = load_macro_from_file(path)
    assert winner is not None
    assert winner.task_dispatch is None

    with _empty_catalog(plugins=plugin_macros, files={winner.name: winner}):
        catalog = get_all_macros(project=None)
    assert catalog["research_swarm"].task_dispatch is None


def test_file_shadow_keeps_winner_declaration(tmp_path: Path, monkeypatch) -> None:
    module = _write_plugin(
        tmp_path, monkeypatch, content=_NO_DISPATCH_MACRO, package="plain_plugin"
    )
    with (
        patch(
            "sase.macro.loader_sources_plugins.discover_macro_plugin_modules",
            return_value=[module],
        ),
        patch(
            "sase.macro.loader_sources_plugins.macro_plugins_disabled",
            return_value=False,
        ),
    ):
        plugin_macros = load_macros_from_plugins()
    assert plugin_macros["research_swarm"].task_dispatch is None

    path = tmp_path / "research_swarm.md"
    path.write_text(_PARENT_PLAN_MACRO, encoding="utf-8")
    winner = load_macro_from_file(path)
    assert winner is not None
    assert winner.task_dispatch is not None

    with _empty_catalog(plugins=plugin_macros, files={winner.name: winner}):
        catalog = get_all_macros(project=None)
    assert catalog["research_swarm"].task_dispatch is not None
    assert catalog["research_swarm"].task_dispatch.to_mapping()["plan_arg"] == "plan"


def test_namespaced_loader_copy_keeps_declaration(tmp_path: Path, monkeypatch) -> None:
    module = _write_plugin(tmp_path, monkeypatch, content=_PARENT_PLAN_MACRO)
    with (
        patch(
            "sase.macro.loader_sources_plugins.discover_macro_plugin_modules",
            return_value=[module],
        ),
        patch(
            "sase.macro.loader_sources_plugins.macro_plugins_disabled",
            return_value=False,
        ),
    ):
        plugin_macros = load_macros_from_plugins()
    original = plugin_macros["research_swarm"]
    namespaced = namespace_macro("dev", original)
    assert namespaced.name == "dev/research_swarm"
    assert namespaced.task_dispatch == original.task_dispatch
