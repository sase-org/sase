"""Tests for the lint tool that keeps consolidated helpers from being copied."""

from __future__ import annotations

import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "check_shared_utilities"


def _load_tool() -> ModuleType:
    loader = SourceFileLoader("check_shared_utilities_tool", str(TOOL_PATH))
    spec = importlib.util.spec_from_file_location(
        "check_shared_utilities_tool", TOOL_PATH, loader=loader
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _findings(root: Path, source: str, name: str = "module.py") -> list[tuple]:
    (root / name).write_text(source, encoding="utf-8")
    return [
        (finding.path.name, finding.line_number, finding.kind)
        for finding in _load_tool().find_private_copies((root,))
    ]


def test_tool_script_is_executable() -> None:
    assert TOOL_PATH.exists()
    assert TOOL_PATH.stat().st_mode & 0o111


@pytest.mark.parametrize("name", ["is_relative_to", "_is_relative_to"])
def test_retired_names_are_rejected_whatever_the_body(
    tmp_path: Path, name: str
) -> None:
    source = f"import os\n\n\ndef {name}(path, root):\n    return bool(path)\n"

    assert _findings(tmp_path, source) == [("module.py", 4, "retired-name")]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "    try:\n"
            "        path.relative_to(root)\n"
            "    except ValueError:\n"
            "        return False\n"
            "    return True\n",
            id="return-after-try",
        ),
        pytest.param(
            "    try:\n"
            "        path.relative_to(root)\n"
            "        return True\n"
            "    except ValueError:\n"
            "        return False\n",
            id="return-inside-try",
        ),
        pytest.param(
            "    try:\n"
            "        path.relative_to(root)\n"
            "    except ValueError:\n"
            "        return False\n"
            "    else:\n"
            "        return True\n",
            id="return-in-else",
        ),
        pytest.param(
            '    """Return whether path is below root."""\n'
            "    try:\n"
            "        resolved = root.resolve()\n"
            "        path.resolve().relative_to(resolved)\n"
            "    except OSError:\n"
            "        return False\n"
            "    except ValueError:\n"
            "        return False\n"
            "    return path != root\n",
            id="docstring-and-resolving",
        ),
    ],
)
def test_old_idiom_is_rejected_under_any_name(tmp_path: Path, body: str) -> None:
    source = f"class Paths:\n    pass\n\n\ndef _contains(path, root):\n{body}"

    assert _findings(tmp_path, source) == [("module.py", 5, "relative-to-copy")]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("    return path.is_relative_to(root)\n", id="replacement"),
        pytest.param(
            "    try:\n"
            "        relative = path.relative_to(root)\n"
            "    except ValueError:\n"
            "        return False\n"
            "    return relative.parts[0] == 'x'\n",
            id="uses-the-relative-path",
        ),
        pytest.param(
            "    try:\n"
            "        path.relative_to(root)\n"
            "    except ValueError as exc:\n"
            "        raise RuntimeError('outside') from exc\n"
            "    return True\n",
            id="handler-raises",
        ),
        pytest.param(
            "    try:\n"
            "        path.relative_to(root)\n"
            "        path.unlink()\n"
            "    except ValueError:\n"
            "        return False\n"
            "    return True\n",
            id="does-work-in-the-try",
        ),
        pytest.param(
            "    try:\n"
            "        path.relative_to(root)\n"
            "    except ValueError:\n"
            "        return False\n"
            "    path.touch()\n"
            "    return True\n",
            id="does-work-after-the-try",
        ),
        pytest.param('    """Calls path.relative_to(root) one day."""\n', id="stub"),
    ],
)
def test_similar_functions_are_allowed(tmp_path: Path, body: str) -> None:
    assert _findings(tmp_path, f"def _contains(path, root):\n{body}") == []


def test_pragma_with_a_reason_allows_both_rules(tmp_path: Path) -> None:
    source = (
        "def is_relative_to(a, b):  # sase-shared-utility: mirrors pathlib\n"
        "    return True\n"
        "\n"
        "\n"
        "def _contains(a, b):  # sase-shared-utility: teaching example\n"
        "    try:\n"
        "        a.relative_to(b)\n"
        "    except ValueError:\n"
        "        return False\n"
        "    return True\n"
    )

    assert _findings(tmp_path, source) == []


def test_pragma_without_a_reason_is_rejected(tmp_path: Path) -> None:
    source = "def is_relative_to(a, b):  # sase-shared-utility:\n    return True\n"

    assert _findings(tmp_path, source) == [("module.py", 1, "empty-pragma")]


def test_pragma_away_from_the_def_line_does_not_count(tmp_path: Path) -> None:
    source = (
        "# sase-shared-utility: wrong line\n"
        "def is_relative_to(a, b):\n"
        "    return True\n"
    )

    assert _findings(tmp_path, source) == [("module.py", 2, "retired-name")]


def test_extensionless_python_files_are_scanned(tmp_path: Path) -> None:
    source = "def is_relative_to(a, b):\n    return True\n"

    assert _findings(tmp_path, "#!/usr/bin/env python3\n" + source, "tool") == [
        ("tool", 2, "retired-name")
    ]
    assert _findings(tmp_path, "#!/bin/sh\n" + source, "tool") == []


def test_unparsable_files_are_reported_not_skipped(tmp_path: Path) -> None:
    source = "value = 1\ndef is_relative_to(a, b:\n"

    assert _findings(tmp_path, source) == [("module.py", 2, "unparsable-file")]

    (tmp_path / "module.py").write_bytes(b"# relative_to \xff\n")
    (finding,) = _load_tool().find_private_copies((tmp_path,))
    assert finding.kind == "unparsable-file"


def test_failure_names_the_replacements(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tool = _load_tool()
    (tmp_path / "copy.py").write_text(
        "def _is_relative_to(a, b):\n    return True\n", encoding="utf-8"
    )
    monkeypatch.setattr(tool, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        tool, "find_private_copies", lambda: tool._file_findings(tmp_path / "copy.py")
    )

    assert tool.main() == 1

    error = capsys.readouterr().err
    assert "copy.py:1: retired-name: _is_relative_to():" in error
    assert "Path.is_relative_to" in error
    assert "sase.core.paths.is_under" in error
    assert "is_safe_path_component" in error


def test_repository_has_no_private_copies() -> None:
    assert _load_tool().find_private_copies() == []
