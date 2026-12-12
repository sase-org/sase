"""Update-overlap reproducer: native code mapped across a file replacement.

Loading a real extension is impractical here (uv-managed Pythons build most
stdlib extensions in statically), so each child maps a plain data file the
way the dynamic loader maps ``sase_core_rs.abi3.so``. Every replacement runs
under the real code-swap writer lock on a sandbox lock file.

How the real install paths replace files (read-only survey, 2026-11-20):

* ``uv tool install --force --reinstall`` (``just install`` and
  ``just install-dev``) deletes and recreates the whole tool environment:
  every file is a new inode, and scripts and modules are briefly missing.
* Plain ``uv tool install`` (``sase dev update``) uninstalls, then installs,
  each changed distribution: new inodes, a shorter missing window.
* ``maturin develop`` removes the previously built module, then copies the new
  one into a new inode at the final path. The install recipes no longer run it.
* ``rust-dev-install*``, the source-build fallback of ``rust-install``, the
  prebuild consumer, and the LSP install write a temp file and rename it.
* ``git`` fast-forwards (``sase dev update``) unlink and recreate files.

None of them rewrites a live inode in place, which is the one mode below
that SIGBUSes a process that already mapped the file.

The recipe tests at the end run the real Justfile recipes with fake compilers
while fresh processes import the extension in a loop.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from sase.dev_update.native_swap import copy_atomic
from tests.dev_update._rust_install_harness import (
    ImportResult,
    RustInstallSandbox,
    make_rust_install_sandbox,
)
from tests.dev_update._swap_harness import (
    HARNESS_TIMEOUT_SECONDS,
    SwapSandbox,
    make_sandbox,
    mapped_payload,
    write_file,
)

_PAGE = 4096


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SwapSandbox:
    return make_sandbox(tmp_path, monkeypatch)


@pytest.fixture
def mapped(sandbox: SwapSandbox) -> Path:
    path = sandbox.root / "native" / "sase_core_rs.abi3.so"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mapped_payload("v1"))
    return path


def _finish(sandbox: SwapSandbox, proc: subprocess.Popen[str]) -> tuple[int, str]:
    sandbox.release()
    stdout, _ = proc.communicate(timeout=HARNESS_TIMEOUT_SECONDS)
    return proc.returncode, stdout.strip()


# -- (e) in place versus by rename -------------------------------------------


def test_in_place_truncation_sigbuses_a_process_that_mapped_the_file(
    sandbox: SwapSandbox, mapped: Path
) -> None:
    """``cp new.so live.so`` opens with O_TRUNC: the mapping loses its pages."""
    reader = sandbox.start_mapped_reader(mapped)
    with sandbox.writer():
        os.truncate(mapped, 0)
        returncode, _ = _finish(sandbox, reader)

    assert returncode == -signal.SIGBUS


def test_completed_in_place_rewrite_changes_bytes_under_a_live_mapping(
    sandbox: SwapSandbox, mapped: Path
) -> None:
    """Even a finished in-place rewrite swaps the code under a live process."""
    reader = sandbox.start_mapped_reader(mapped)
    with sandbox.writer():
        write_file(mapped, mapped_payload("v2"), mode="in_place")
    returncode, stdout = _finish(sandbox, reader)

    assert returncode == 0
    assert stdout.startswith("mapped v2 ")


@pytest.mark.parametrize("mode", ["rename", "unlink_copy"])
def test_replacing_with_a_new_inode_preserves_a_live_mapping(
    sandbox: SwapSandbox, mapped: Path, mode: str
) -> None:
    """Rename (prebuild consumer) and unlink-then-copy (maturin, uv) are safe."""
    reader = sandbox.start_mapped_reader(mapped)
    with sandbox.writer():
        write_file(mapped, mapped_payload("v2"), mode=mode)
    returncode, stdout = _finish(sandbox, reader)

    assert returncode == 0
    assert stdout.startswith("mapped v1 ")
    assert mapped.read_bytes()[:2] == b"v2"


def test_shared_atomic_copy_preserves_a_live_mapping(
    sandbox: SwapSandbox, mapped: Path
) -> None:
    """The helper behind both real installers replaces the extension atomically."""
    prebuilt = sandbox.root / "prebuild" / mapped.name
    prebuilt.parent.mkdir(parents=True)
    prebuilt.write_bytes(mapped_payload("v2"))
    reader = sandbox.start_mapped_reader(mapped)
    with sandbox.writer():
        copy_atomic(prebuilt, mapped)
    returncode, stdout = _finish(sandbox, reader)

    assert returncode == 0
    assert stdout.startswith("mapped v1 ")
    assert mapped.read_bytes()[:2] == b"v2"


@pytest.mark.skipif(sys.platform != "linux", reason="models the glibc loader")
def test_mapping_a_partially_copied_file_sigbuses_past_its_end(
    sandbox: SwapSandbox,
) -> None:
    """Models a process that loads the binding while it is still being copied.

    ``maturin develop`` removes the old module, then copies the new one into
    place, so a process that starts mid-copy finds either no module
    (``ModuleNotFoundError``) or a short file. The loader maps segments by the
    sizes in the ELF headers, not the file's current size; touching a page
    past the end of the short file raises SIGBUS. ``mmap.mmap`` refuses to
    map past EOF, so the child calls libc ``mmap`` directly.
    """
    partial = sandbox.root / "native" / "partial.abi3.so"
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(mapped_payload("v2")[:_PAGE])
    child = sandbox.root / "map_partial.py"
    child.write_text(
        "import ctypes, mmap, os\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "libc.mmap.restype = ctypes.c_void_p\n"
        "libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,"
        " ctypes.c_int, ctypes.c_int, ctypes.c_long]\n"
        f"fd = os.open({str(partial)!r}, os.O_RDONLY)\n"
        f"addr = libc.mmap(None, {4 * _PAGE}, mmap.PROT_READ, mmap.MAP_PRIVATE,"
        " fd, 0)\n"
        "assert addr not in (None, ctypes.c_void_p(-1).value)\n"
        "print('first page', ctypes.string_at(addr, 2).decode(), flush=True)\n"
        f"ctypes.string_at(addr + {3 * _PAGE}, 1)\n"
        "print('read past the end', flush=True)\n",
        encoding="utf-8",
    )
    with sandbox.writer():
        completed = subprocess.run(
            [sys.executable, "-I", "-S", str(child)],
            capture_output=True,
            text=True,
            timeout=HARNESS_TIMEOUT_SECONDS,
            check=False,
        )

    assert completed.stdout.strip() == "first page v2", completed.stderr
    assert completed.returncode == -signal.SIGBUS


# -- the real install recipes under concurrent imports ------------------------


@pytest.fixture
def rust_install(tmp_path: Path) -> RustInstallSandbox:
    return make_rust_install_sandbox(tmp_path)


def _registration(sandbox: RustInstallSandbox) -> dict[str, object]:
    path = sandbox.dist_info() / "direct_url.json"
    loaded: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


@pytest.mark.parametrize("recipe", ["rust-dev-install", "rust-install"])
def test_importers_always_load_a_whole_extension_while_a_recipe_swaps_it(
    rust_install: RustInstallSandbox, recipe: str
) -> None:
    """The sase-1ud regression: no SIGBUS and no missing module mid-install."""
    rust_install.set_build("v1")
    rust_install.install(recipe)

    with rust_install.importers() as imports:
        for payload in ("v2", "v3", "v4"):
            rust_install.set_build(payload)
            rust_install.install(recipe)
            imports.wait_for_payload(payload)

    assert imports.failures == set()
    assert imports.payloads == {"v1", "v2", "v3", "v4"}
    assert rust_install.import_once() == ImportResult(0, "v4", "")


def test_first_dev_install_registers_the_checkout(
    rust_install: RustInstallSandbox,
) -> None:
    """An empty venv gets an editable distribution, its scripts, and a stamp."""
    rust_install.set_build("v1")
    rust_install.install()

    assert rust_install.import_once() == ImportResult(0, "v1", "")
    assert _registration(rust_install) == {
        "dir_info": {"editable": True},
        "url": rust_install.crate.as_uri(),
    }
    assert (rust_install.venv / "bin" / "sase_gateway").is_file()
    assert (rust_install.venv / "bin" / "sase-macro-lsp").read_bytes() == b"lsp"
    assert rust_install.stamp.is_file()
    assert [path.name for path in rust_install.site_packages.glob("*.pth")] == [
        "sase_core_rs.pth"
    ]


@pytest.mark.parametrize(
    "broken", [{"fails": True}, {"ships_extension": False}], ids=["compile", "wheel"]
)
def test_failed_build_leaves_the_old_extension_and_stamp_untouched(
    rust_install: RustInstallSandbox, broken: dict[str, bool]
) -> None:
    rust_install.set_build("v1")
    rust_install.install()
    extension = rust_install.extension.stat()
    stamp = rust_install.stamp.read_bytes()
    lsp = (rust_install.venv / "bin" / "sase-macro-lsp").stat()

    rust_install.set_build("v2", **broken)
    completed = rust_install.run()

    assert completed.returncode != 0
    assert rust_install.extension.stat() == extension
    assert rust_install.stamp.read_bytes() == stamp
    assert (rust_install.venv / "bin" / "sase-macro-lsp").stat() == lsp
    assert rust_install.import_once() == ImportResult(0, "v1", "")
    assert sorted(
        path.name for path in rust_install.package.glob("*sase_core_rs*")
    ) == ["sase_core_rs.abi3.so"]


def test_version_bump_reregisters_without_hiding_the_module(
    rust_install: RustInstallSandbox,
) -> None:
    """Replacing the distribution metadata never drops the import path."""
    rust_install.set_build("v1", version="1.0.0", scripts=("sase_gateway",))
    rust_install.install()

    with rust_install.importers() as imports:
        rust_install.set_build("v2", version="1.1.0", scripts=("sase_sudo_runner",))
        rust_install.install()
        rust_install.set_build("v3", version="1.2.0", scripts=("sase_sudo_runner",))
        rust_install.install()

    assert imports.failures == set()
    assert rust_install.import_once() == ImportResult(0, "v3", "")
    assert [path.name for path in rust_install.site_packages.glob("*.dist-info")] == [
        "sase_core_rs-1.2.0.dist-info"
    ]
    assert not (rust_install.venv / "bin" / "sase_gateway").exists()
    assert (rust_install.venv / "bin" / "sase_sudo_runner").is_file()


def test_dev_install_over_a_regular_wheel_never_hides_the_module(
    rust_install: RustInstallSandbox,
) -> None:
    """``rust-install`` can leave a cached wheel that the dev build replaces."""
    rust_install.set_build("wheel")
    rust_install.install_wheel()
    shadow = rust_install.site_packages / "sase_core_rs"
    assert (shadow / "sase_core_rs.abi3.so").is_file()

    with rust_install.importers() as imports:
        rust_install.set_build("v1")
        rust_install.install()

    assert imports.failures == set()
    assert rust_install.import_once() == ImportResult(0, "v1", "")
    assert not shadow.exists()
    assert _registration(rust_install)["dir_info"] == {"editable": True}


def test_failed_registration_keeps_the_module_importable_until_a_retry(
    rust_install: RustInstallSandbox,
) -> None:
    """uv can fail after it removed the old distribution; imports survive it."""
    rust_install.set_build("wheel")
    rust_install.install_wheel()
    rust_install.set_build("v1")

    with rust_install.broken_uv():
        assert rust_install.run().returncode != 0
    assert rust_install.import_once() == ImportResult(0, "v1", "")
    assert not rust_install.stamp.exists()

    rust_install.install()
    assert rust_install.import_once() == ImportResult(0, "v1", "")
    assert rust_install.stamp.is_file()
    assert [path.name for path in rust_install.site_packages.glob("*.pth")] == [
        "sase_core_rs.pth"
    ]
