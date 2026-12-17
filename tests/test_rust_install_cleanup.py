"""Tests for local Rust-extension install and cleanup helpers."""

from __future__ import annotations

import runpy
import os
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any


import pytest

pytestmark = pytest.mark.contract

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TOOL_PATH = _REPO_ROOT / "tools" / "purge_sase_core_rs_extensions"
_DEV_INSTALL_PATH = _REPO_ROOT / "tools" / "dev_install_sase_core_rs"


def _load_tool() -> dict[str, Any]:
    return runpy.run_path(str(_TOOL_PATH), run_name="purge_sase_core_rs_extensions")


def test_purge_sase_core_rs_extensions_removes_shadowing_native_artifacts(
    tmp_path: Path,
) -> None:
    site_packages = tmp_path / "site-packages"
    package_dir = site_packages / "sase_core_rs"
    package_dir.mkdir(parents=True)

    stale_tagged = package_dir / "sase_core_rs.cpython-314-x86_64-linux-gnu.so"
    abi3 = package_dir / "sase_core_rs.abi3.so"
    flat = site_packages / "sase_core_rs.cpython-313-x86_64-linux-gnu.so"
    keep_init = package_dir / "__init__.py"
    keep_python = package_dir / "sase_core_rs.py"
    keep_unrelated = package_dir / "other_extension.so"

    for path in (
        stale_tagged,
        abi3,
        flat,
        keep_init,
        keep_python,
        keep_unrelated,
    ):
        path.write_bytes(b"placeholder")

    tool = _load_tool()
    removed = tool["purge_sase_core_rs_extensions"]([site_packages])

    assert removed == sorted([flat, abi3, stale_tagged])
    assert not stale_tagged.exists()
    assert not abi3.exists()
    assert not flat.exists()
    assert keep_init.exists()
    assert keep_python.exists()
    assert keep_unrelated.exists()


def test_purge_sase_core_rs_extensions_keeps_artifacts_newer_than_marker(
    tmp_path: Path,
) -> None:
    site_packages = tmp_path / "site-packages"
    package_dir = site_packages / "sase_core_rs"
    package_dir.mkdir(parents=True)
    stale = package_dir / "sase_core_rs.cpython-314-x86_64-linux-gnu.so"
    fresh = package_dir / "sase_core_rs.abi3.so"
    marker = tmp_path / "marker"
    for path in (stale, fresh, marker):
        path.write_bytes(b"placeholder")

    os.utime(stale, (100.0, 100.0))
    os.utime(marker, (200.0, 200.0))
    os.utime(fresh, (300.0, 300.0))

    tool = _load_tool()
    removed = tool["purge_sase_core_rs_extensions"](
        [site_packages],
        exclude_newer_than=marker,
    )

    assert removed == [stale]
    assert not stale.exists()
    assert fresh.exists()


class _FakeDevInstall:
    """Run ``dev_install`` in-process with maturin and uv replaced by a stub.

    ``tests/dev_update/test_swap_repro_native.py`` covers the same tool end to
    end; this keeps a fast guard in the always-selected contract set.
    """

    def __init__(self, root: Path) -> None:
        self.tool = runpy.run_path(str(_DEV_INSTALL_PATH), run_name="dev_install")
        # ``run_path`` returns a copy, so patch the functions' own globals.
        self.tool["dev_install"].__globals__["_run"] = self._run
        self.core = root.resolve() / "sase-core"
        self.live = (
            self.core / "crates/sase_core_py/python/sase_core_rs/sase_core_rs.abi3.so"
        )
        self.live.parent.mkdir(parents=True)
        self.site = root / "site-packages"
        self.site.mkdir()
        self.scripts = root / "bin"
        self.scripts.mkdir()
        self.calls: list[str] = []
        self.extension: bytes | None = b"new"

    def _run(self, command: Sequence[str | Path], *, cwd: Path | None = None) -> None:
        self.calls.append(f"{command[0]} {command[1]}")
        if command[0] == "uv":
            with zipfile.ZipFile(command[-1]) as archive:
                archive.extractall(self.site)
            return
        assert self.live.read_bytes() == b"old"
        if self.extension is None:
            raise self.tool["InstallError"]("maturin exited 101")
        out = Path(command[command.index("--out") + 1])
        out.mkdir()
        with zipfile.ZipFile(out / "sase_core_rs-1.0-py3-none-any.whl", "w") as wheel:
            wheel.writestr("sase_core_rs/sase_core_rs.abi3.so", self.extension)
            wheel.writestr("sase_core_rs-1.0.dist-info/METADATA", "Version: 1.0\n")

    def install(self) -> None:
        self.live.write_bytes(b"old")
        self.tool["dev_install"](
            core_dir=self.core,
            maturin=Path("maturin"),
            profile="dev-update",
            target=self.tool["Target"](
                python=Path("python"), site_packages=self.site, scripts=self.scripts
            ),
        )


def test_dev_install_renames_the_extension_and_registers_only_once(
    tmp_path: Path,
) -> None:
    fake = _FakeDevInstall(tmp_path)

    fake.install()
    assert fake.calls == ["maturin build", "uv pip"]
    assert fake.live.read_bytes() == b"new"
    assert os.listdir(fake.live.parent) == [fake.live.name]
    assert (fake.site / "sase_core_rs.pth").read_text() == str(
        fake.core / "crates/sase_core_py/python"
    )
    assert sorted(path.name for path in fake.site.glob("*.pth")) == ["sase_core_rs.pth"]

    fake.calls.clear()
    fake.live.write_bytes(b"old")
    with fake.live.open("rb") as mapped:
        fake.install()
        assert mapped.read() == b"old"
    assert fake.calls == ["maturin build"]
    assert fake.live.read_bytes() == b"new"


def test_dev_install_changes_nothing_when_the_build_fails(tmp_path: Path) -> None:
    fake = _FakeDevInstall(tmp_path)
    fake.extension = None

    with pytest.raises(RuntimeError, match="maturin exited 101"):
        fake.install()

    assert fake.live.read_bytes() == b"old"
    assert os.listdir(fake.live.parent) == [fake.live.name]
    assert list(fake.site.iterdir()) == []


def test_dev_install_over_wheel_atomically_clears_shadow_before_uv(
    tmp_path: Path,
) -> None:
    fake = _FakeDevInstall(tmp_path)
    wheel_pkg = fake.site / "sase_core_rs"
    wheel_pkg.mkdir()
    (wheel_pkg / "__init__.py").write_text("PAYLOAD = 'wheel'\n", encoding="utf-8")
    (wheel_pkg / "sase_core_rs.abi3.so").write_bytes(b"wheel")
    observed_during_uv: dict[str, object] = {}

    orig_run = fake._run

    def _spy_run(command: Sequence[str | Path], *, cwd: Path | None = None) -> None:
        if command[0] == "uv":
            bridge = fake.site / "_sase_core_rs_swap.pth"
            observed_during_uv["bridge_exists"] = bridge.is_file()
            observed_during_uv["bridge_text"] = (
                bridge.read_text(encoding="utf-8") if bridge.is_file() else ""
            )
            observed_during_uv["shadow_exists"] = wheel_pkg.exists()
        orig_run(command, cwd=cwd)

    fake.tool["dev_install"].__globals__["_run"] = _spy_run

    fake.install()

    assert observed_during_uv["bridge_exists"] is True
    assert "sys.path.insert(0," in str(observed_during_uv["bridge_text"])
    assert observed_during_uv["shadow_exists"] is False
    assert not wheel_pkg.exists()
    assert sorted(path.name for path in fake.site.glob("*.pth")) == ["sase_core_rs.pth"]
