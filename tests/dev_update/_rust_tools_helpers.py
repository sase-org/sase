"""Fake rebuild tools for restricted-PATH planner tests."""

from __future__ import annotations

from pathlib import Path

import pytest

# Mirrors the real recipe: look every tool up again and call ``just`` by its
# bare name. Only shell builtins are used, so no system directory is needed.
_JUST = """\
#!/bin/sh
if [ "$1" = nested ]; then echo "nested just ran"; exit 0; fi
for tool in just uv cargo; do
    command -v "$tool" || { echo "$tool not on PATH" >&2; exit 1; }
done
just nested
"""


def install_tools(directory: Path, *names: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        tool = directory / name
        tool.write_text(_JUST if name == "just" else "#!/bin/sh\n", encoding="utf-8")
        tool.chmod(0o755)


def restricted_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Path, Path]:
    """Use an empty home and a one-directory PATH; return PATH and cargo dirs."""
    home = tmp_path / "home"
    path_dir = tmp_path / "bin"
    home.mkdir()
    path_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(path_dir))
    return path_dir, home / ".cargo" / "bin"
