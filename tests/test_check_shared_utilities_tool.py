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


SDD_OLD = (
    "import json\n"
    "def save_record(record_path, record):\n"
    '    temp_path = record_path.with_name(f".{record_path.name}.tmp")\n'
    '    temp_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\\n")\n'
    "    temp_path.replace(record_path)\n"
)

CHECKPOINT_OLD = (
    "import json, os\n"
    "def save_cp(cp, target):\n"
    '    tmp = target + ".tmp"\n'
    '    with open(tmp, "w") as f:\n'
    "        json.dump(cp, f)\n"
    "    os.replace(tmp, target)\n"
)

DECLARATION_OLD = (
    "import os\n"
    "def save_decl(path, text):\n"
    '    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")\n'
    '    with tmp_path.open("w") as handle:\n'
    "        handle.write(text)\n"
    "    os.replace(tmp_path, path)\n"
)

HOOK_OLD = (
    "import json, os\n"
    "def save_batch(path, payload):\n"
    '    temp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")\n'
    '    with temp_path.open("w") as stream:\n'
    "        json.dump(payload, stream, indent=2, sort_keys=True)\n"
    "    os.replace(temp_path, path)\n"
)


@pytest.mark.parametrize(
    "source",
    [SDD_OLD, CHECKPOINT_OLD, DECLARATION_OLD, HOOK_OLD],
    ids=[
        "sdd-fixed-with-name",
        "checkpoint-plus-tmp",
        "declaration-pid-with-name",
        "hook-pid-with-suffix",
    ],
)
def test_four_old_atomic_shapes_are_rejected(tmp_path: Path, source: str) -> None:
    (kind,) = [k for _, _, k in _findings(tmp_path, source)]
    assert kind == "fixed-tmp-copy"


def test_renamed_copy_is_rejected(tmp_path: Path) -> None:
    source = (
        "import os\n"
        "def my_writer(dest, text):\n"
        '    scratch = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")\n'
        '    with scratch.open("w") as h:\n'
        "        h.write(text)\n"
        "    os.replace(scratch, dest)\n"
    )
    assert _findings(tmp_path, source) == [("module.py", 3, "fixed-tmp-copy")]


def test_retired_atomic_tmp_name_is_rejected(tmp_path: Path) -> None:
    source = "def _atomic_tmp_path(path):\n    return path\n"
    assert _findings(tmp_path, source) == [("module.py", 1, "retired-name")]


@pytest.mark.parametrize(
    "name", ["write_text_atomic", "write_json_atomic", "_atomic_write_json"]
)
def test_legal_shared_names_are_allowed(tmp_path: Path, name: str) -> None:
    source = (
        "from sase.core.atomic_json import write_text_atomic as _shared\n"
        f"def {name}(path, payload):\n"
        "    _shared(path, payload)\n"
    )
    assert _findings(tmp_path, source) == []


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "import tempfile, os\n"
            "def save(path, text):\n"
            '    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".x.", suffix=".tmp")\n'
            '    with os.fdopen(fd, "w") as h:\n'
            "        h.write(text)\n"
            "    os.replace(tmp, path)\n",
            id="mkstemp",
        ),
        pytest.param(
            "import uuid, os\n"
            "def save(path, text):\n"
            '    tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")\n'
            "    tmp_path.write_text(text)\n"
            "    os.replace(tmp_path, path)\n",
            id="uuid",
        ),
        pytest.param(
            "import os, time\n"
            "def save(path, text):\n"
            '    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")\n'
            "    tmp_path.write_text(text)\n"
            "    os.replace(tmp_path, path)\n",
            id="time-ns",
        ),
    ],
)
def test_unique_temps_are_allowed(tmp_path: Path, source: str) -> None:
    assert _findings(tmp_path, source) == []


def test_unrelated_replacements_are_allowed(tmp_path: Path) -> None:
    source = (
        "import os\n"
        "def move(a, b, c):\n"
        '    tmp = a.with_name(".x.tmp")\n'
        '    tmp.write_text("hi")\n'
        "    os.replace(tmp, c)\n"
    )
    # dest mismatch: tmp derived from a, replaced onto c.
    assert _findings(tmp_path, source) == []
    source2 = "import os\ndef move(a, b):\n    os.replace(a, b)\n"
    assert _findings(tmp_path, source2) == []


def test_tmp_prefilter_skips_clean_files(tmp_path: Path) -> None:
    (tmp_path / "clean.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    assert _load_tool().find_private_copies((tmp_path,)) == []
    (tmp_path / "has_tmp.py").write_text('x = ".tmp"\n', encoding="utf-8")
    assert _load_tool().find_private_copies((tmp_path,)) == []


def test_fixed_tmp_pragma_with_reason_is_allowed(tmp_path: Path) -> None:
    source = DECLARATION_OLD.replace(
        "def save_decl(path, text):",
        "def save_decl(path, text):  # sase-shared-utility: long-tail deferred",
    )
    assert _findings(tmp_path, source) == []


def test_fixed_tmp_pragma_without_reason_is_rejected(tmp_path: Path) -> None:
    source = DECLARATION_OLD.replace(
        "def save_decl(path, text):",
        "def save_decl(path, text):  # sase-shared-utility:",
    )
    assert _findings(tmp_path, source) == [("module.py", 2, "empty-pragma")]


def test_fixed_tmp_backlog_extra_fails_even_in_listed_file(tmp_path: Path) -> None:
    tool = _load_tool()
    listed = next(iter(tool.FIXED_TMP_BACKLOG))
    rel, func, shape = listed
    # Same shape in an unlisted file still fails.
    assert _findings(tmp_path, DECLARATION_OLD) != []


def _listed_tmp_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> tuple[ModuleType, list]:
    tool = _load_tool()
    monkeypatch.setattr(tool, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        tool, "FIXED_TMP_BACKLOG", {("legacy.py", "save", "pid-with-name"): 1}
    )
    source_path = tmp_path / "legacy.py"
    source_path.write_text(source, encoding="utf-8")
    return tool, tool.find_private_copies((tmp_path,))


_LISTED_PID_TMP = (
    "import os\n"
    "def save(target):\n"
    '    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")\n'
    '    tmp.write_text("payload")\n'
    "    os.replace(tmp, target)\n"
)


def test_fixed_tmp_one_listed_assignment_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, findings = _listed_tmp_tool(tmp_path, monkeypatch, _LISTED_PID_TMP)
    assert findings == []


def test_fixed_tmp_second_assignment_in_listed_function_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _LISTED_PID_TMP.replace(
        "    os.replace(tmp, target)\n",
        "    if target.exists():\n"
        "        os.replace(tmp, target)\n"
        "    else:\n"
        "        tmp.replace(target)\n"
        '    other = target.with_name(f"{target.name}.{os.getpid()}.tmp")\n'
        '    other.write_text("payload")\n'
        "    os.replace(other, target)\n",
    )
    _, findings = _listed_tmp_tool(tmp_path, monkeypatch, source)
    copies = [f for f in findings if f.kind == "fixed-tmp-copy"]
    assert len(copies) == 1
    assert copies[0].line_number == 9


def test_fixed_tmp_other_shape_in_listed_function_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _LISTED_PID_TMP.replace(
        "    os.replace(tmp, target)\n",
        "    os.replace(tmp, target)\n"
        '    other = target.with_suffix(target.suffix + ".tmp")\n'
        '    other.write_text("payload")\n'
        "    os.replace(other, target)\n",
    )
    _, findings = _listed_tmp_tool(tmp_path, monkeypatch, source)
    assert [(f.kind, f.line_number) for f in findings] == [("fixed-tmp-copy", 6)]


def test_fixed_tmp_removed_listed_assignment_is_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool, findings = _listed_tmp_tool(
        tmp_path, monkeypatch, "def save(target):\n    return target\n"
    )
    assert any(f.kind == "stale-backlog" for f in findings)


def test_fixed_tmp_backlog_stale_entry_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = _load_tool()
    (tmp_path / "clean.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    monkeypatch.setattr(
        tool,
        "FIXED_TMP_BACKLOG",
        {("clean.py", "f", "pid-with-name"): 1},
    )
    monkeypatch.setattr(tool, "REPO_ROOT", tmp_path)
    findings = tool.find_private_copies((tmp_path,))
    assert [(f.kind, f.detail) for f in findings] != []
    assert any(f.kind == "stale-backlog" for f in findings)


def test_fixed_tmp_diagnostic_is_actionable(tmp_path: Path) -> None:
    findings = _load_tool()._file_findings(
        (lambda p: (p.write_text(DECLARATION_OLD, encoding="utf-8"), p)[1])(
            tmp_path / "m.py"
        )
    )
    assert findings and findings[0].kind == "fixed-tmp-copy"
    assert "sase.core.atomic_json" in findings[0].detail
    assert "pid-with-name" in findings[0].detail
