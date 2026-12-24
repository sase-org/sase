"""Tests for consuming completed Rust prebuild sets."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from sase.dev_update import prebuild
from tests.dev_update._prebuild_helpers import COMMIT, FakeRunner


def _provenance(
    core_root: Path,
    runner: FakeRunner,
) -> prebuild._RustPrebuildProvenance:  # noqa: SLF001
    value = prebuild._current_provenance(  # noqa: SLF001
        core_root,
        core_commit=COMMIT,
        target_python=runner.python,
        profile="dev-update",
        run=runner,
    )
    assert value is not None
    return value


def _write_completed_set(
    root: Path,
    provenance: prebuild._RustPrebuildProvenance,  # noqa: SLF001
    *,
    key: str = "set",
    extension_bytes: bytes = b"extension",
    lsp_bytes: bytes = b"lsp",
) -> Path:
    set_dir = root / "sets" / key
    artifacts = set_dir / "artifacts"
    artifacts.mkdir(parents=True)
    extension = artifacts / prebuild.EXTENSION_FILENAME
    lsp = artifacts / prebuild.LSP_BINARY_NAME
    extension.write_bytes(extension_bytes)
    lsp.write_bytes(lsp_bytes)
    lsp.chmod(0o755)
    stamp = {
        "schema_version": prebuild.SCHEMA_VERSION,
        **provenance.__dict__,
        "artifacts": {
            "extension": {
                "path": str(extension.relative_to(set_dir)),
                "sha256": prebuild._sha256_file(extension),  # noqa: SLF001
            },
            "lsp": {
                "path": str(lsp.relative_to(set_dir)),
                "sha256": prebuild._sha256_file(lsp),  # noqa: SLF001
            },
        },
    }
    (set_dir / "stamp.json").write_text(json.dumps(stamp), encoding="utf-8")
    return set_dir


def test_consume_matching_set_installs_artifacts_atomically(tmp_path: Path) -> None:
    core = tmp_path / "sase-core"
    host = tmp_path / "sase"
    core_dest = core / "crates/sase_core_py/python/sase_core_rs"
    core_dest.mkdir(parents=True)
    (core / "Cargo.lock").write_text("lock", encoding="utf-8")
    (host / "tools").mkdir(parents=True)
    python = str(tmp_path / "tool/bin/python")
    Path(python).parent.mkdir(parents=True)
    runner = FakeRunner(core_root=core, python=python)
    provenance = _provenance(core, runner)
    cache = tmp_path / "cache"
    _write_completed_set(cache, provenance)
    replacements: list[tuple[Path, Path]] = []

    def replace_file(src: Path, dest: Path) -> None:
        assert src.name.startswith(".")
        replacements.append((src, dest))
        os.replace(src, dest)

    outcome = prebuild._consume_prebuild(  # noqa: SLF001
        core_root=core,
        host_root=host,
        target_python=python,
        root=cache,
        config={"ace": {"updates": {"prebuild_rust": True}}},
        run=runner,
        replace_file=replace_file,
    )

    assert outcome.hit is True
    assert (core_dest / prebuild.EXTENSION_FILENAME).read_bytes() == b"extension"
    lsp = Path(python).parent / prebuild.LSP_BINARY_NAME
    assert lsp.read_bytes() == b"lsp"
    assert lsp.stat().st_mode & stat.S_IXUSR
    assert [dest.name for _src, dest in replacements] == [
        prebuild.EXTENSION_FILENAME,
        prebuild.LSP_BINARY_NAME,
    ]


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("core_commit", "commit-mismatch"),
        ("cargo_lock_sha256", "lockfile-mismatch"),
        ("rustc_version", "rustc-mismatch"),
        ("profile", "profile-mismatch"),
        ("target_interpreter", "interpreter-mismatch"),
        ("python_abi", "abi-mismatch"),
    ],
)
def test_consume_reports_exact_provenance_mismatch(
    tmp_path: Path,
    field: str,
    reason: str,
) -> None:
    core = tmp_path / "sase-core"
    host = tmp_path / "sase"
    core.mkdir()
    host.mkdir()
    (core / "Cargo.lock").write_text("lock", encoding="utf-8")
    python = "/tool/bin/python"
    runner = FakeRunner(core_root=core, python=python)
    provenance = _provenance(core, runner)
    changed = prebuild._RustPrebuildProvenance(  # noqa: SLF001
        **{**provenance.__dict__, field: "different"}
    )
    cache = tmp_path / "cache"
    _write_completed_set(cache, changed)

    outcome = prebuild._consume_prebuild(  # noqa: SLF001
        core_root=core,
        host_root=host,
        target_python=python,
        root=cache,
        config={"ace": {"updates": {"prebuild_rust": True}}},
        run=runner,
    )

    assert outcome.hit is False
    assert outcome.reason == reason


def test_consume_digest_mismatch_happens_before_copy(tmp_path: Path) -> None:
    core = tmp_path / "sase-core"
    host = tmp_path / "sase"
    core.mkdir()
    host.mkdir()
    (core / "Cargo.lock").write_text("lock", encoding="utf-8")
    python = "/tool/bin/python"
    runner = FakeRunner(core_root=core, python=python)
    provenance = _provenance(core, runner)
    set_dir = _write_completed_set(tmp_path / "cache", provenance)
    (set_dir / "artifacts" / prebuild.EXTENSION_FILENAME).write_bytes(b"changed")

    outcome = prebuild._consume_prebuild(  # noqa: SLF001
        core_root=core,
        host_root=host,
        target_python=python,
        root=tmp_path / "cache",
        config={"ace": {"updates": {"prebuild_rust": True}}},
        run=runner,
        replace_file=lambda _src, _dest: pytest.fail("copy must not start"),
    )

    assert outcome.hit is False
    assert outcome.reason == "digest-mismatch"


def test_consume_disabled_config_misses_without_probing(tmp_path: Path) -> None:
    core = tmp_path / "sase-core"
    core.mkdir()
    runner = FakeRunner(core_root=core)

    outcome = prebuild._consume_prebuild(  # noqa: SLF001
        core_root=core,
        host_root=tmp_path,
        target_python=runner.python,
        root=tmp_path / "cache",
        config={"ace": {"updates": {"prebuild_rust": False}}},
        run=runner,
    )

    assert outcome.reason == "disabled"
    assert runner.calls == []


def test_consume_copy_failure_is_an_error_reason(tmp_path: Path) -> None:
    core = tmp_path / "sase-core"
    host = tmp_path / "sase"
    core_dest = core / "crates/sase_core_py/python/sase_core_rs"
    core_dest.mkdir(parents=True)
    (core / "Cargo.lock").write_text("lock", encoding="utf-8")
    (host / "tools").mkdir(parents=True)
    python = str(tmp_path / "tool/bin/python")
    Path(python).parent.mkdir(parents=True)
    runner = FakeRunner(core_root=core, python=python)
    provenance = _provenance(core, runner)
    cache = tmp_path / "cache"
    _write_completed_set(cache, provenance)

    def replace_file(_src: Path, _dest: Path) -> None:
        raise OSError("disk full")

    outcome = prebuild._consume_prebuild(  # noqa: SLF001
        core_root=core,
        host_root=host,
        target_python=python,
        root=cache,
        config={"ace": {"updates": {"prebuild_rust": True}}},
        run=runner,
        replace_file=replace_file,
    )

    assert outcome.hit is False
    assert outcome.reason == "copy-failure"
    assert prebuild._consume_exit_code(outcome) == 1  # noqa: SLF001


def test_consume_health_check_failure_is_an_error_reason(tmp_path: Path) -> None:
    core = tmp_path / "sase-core"
    host = tmp_path / "sase"
    core_dest = core / "crates/sase_core_py/python/sase_core_rs"
    core_dest.mkdir(parents=True)
    (core / "Cargo.lock").write_text("lock", encoding="utf-8")
    (host / "tools").mkdir(parents=True)
    python = str(tmp_path / "tool/bin/python")
    Path(python).parent.mkdir(parents=True)
    runner = FakeRunner(core_root=core, python=python)
    runner.probe_ok = False
    provenance = _provenance(core, runner)
    cache = tmp_path / "cache"
    _write_completed_set(cache, provenance)

    outcome = prebuild._consume_prebuild(  # noqa: SLF001
        core_root=core,
        host_root=host,
        target_python=python,
        root=cache,
        config={"ace": {"updates": {"prebuild_rust": True}}},
        run=runner,
    )

    assert outcome.hit is False
    assert outcome.reason == "health-check-failed"
    assert prebuild._consume_exit_code(outcome) == 1  # noqa: SLF001


@pytest.mark.parametrize(
    ("hit", "reason", "exit_code"),
    [
        (True, "hit", 0),
        (False, "commit-mismatch", 0),
        (False, "stamp-missing", 0),
        (False, "copy-failure", 1),
        (False, "health-check-failed", 1),
    ],
)
def test_consume_main_exit_code_matches_outcome(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    hit: bool,
    reason: str,
    exit_code: int,
) -> None:
    outcome = prebuild._RustPrebuildConsumeOutcome(  # noqa: SLF001
        hit,
        reason,
        set_key="cache-key" if hit else None,
    )
    monkeypatch.setattr(prebuild, "_consume_prebuild", lambda **_kwargs: outcome)

    code = prebuild.main(
        [
            "consume",
            "--core-root",
            "/core",
            "--host-root",
            "/host",
            "--python",
            "/tool/bin/python",
        ]
    )

    captured = capsys.readouterr()
    assert code == exit_code
    assert f'"hit": {str(hit).lower()}' in captured.out
    assert f'"reason": "{reason}"' in captured.out
