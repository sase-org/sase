"""Tests for boot-aware process identity helpers."""

from __future__ import annotations

import time
from pathlib import Path

from sase.core import process_identity


def _write_proc_entry(
    root: Path,
    pid: int,
    *,
    boot_id: str = "boot-a",
    start_ticks: int = 123,
    tgid: int | None = None,
) -> None:
    (root / "sys/kernel/random").mkdir(parents=True, exist_ok=True)
    (root / "sys/kernel/random/boot_id").write_text(boot_id, encoding="utf-8")
    proc_dir = root / str(pid)
    proc_dir.mkdir(parents=True, exist_ok=True)
    stat_tail = ["S", *["0"] * 18, str(start_ticks)]
    (proc_dir / "stat").write_text(
        f"{pid} (python) {' '.join(stat_tail)}\n",
        encoding="utf-8",
    )
    (proc_dir / "status").write_text(
        "\n".join(
            (
                "Name:\tdconf worker",
                f"Tgid:\t{pid if tgid is None else tgid}",
                f"Pid:\t{pid}",
            )
        ),
        encoding="utf-8",
    )


def test_pid_is_thread_detects_observed_thread_shape(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "proc"
    _write_proc_entry(root, 17549, tgid=17441)
    monkeypatch.setattr(process_identity, "_PROC_ROOT", root)

    assert process_identity.pid_is_thread(17549)


def test_process_identity_matches_rejects_different_live_token(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "proc"
    _write_proc_entry(root, 1234, boot_id="boot-b", start_ticks=222)
    monkeypatch.setattr(process_identity, "_PROC_ROOT", root)

    assert not process_identity.process_identity_matches(1234, "boot-a:111")


def test_process_identity_matches_accepts_matching_live_token(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "proc"
    _write_proc_entry(root, 1234, boot_id="boot-a", start_ticks=111)
    monkeypatch.setattr(process_identity, "_PROC_ROOT", root)

    assert process_identity.process_identity_matches(1234, "boot-a:111")


def test_absent_proc_keeps_legacy_process_identity_match(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(process_identity, "_PROC_ROOT", tmp_path / "missing-proc")

    assert process_identity.process_identity_token(1234) == ""
    assert process_identity.process_identity_matches(1234, "boot-a:111")
    assert not process_identity.pid_is_thread(1234)


def test_identity_from_previous_boot_compares_recorded_boot_id(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "proc"
    _write_proc_entry(root, 1234, boot_id="boot-b")
    monkeypatch.setattr(process_identity, "_PROC_ROOT", root)

    assert process_identity.identity_from_previous_boot("boot-a:111")
    assert not process_identity.identity_from_previous_boot("boot-b:111")


def test_current_boot_id_reads_the_kernel_boot_id(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "proc"
    _write_proc_entry(root, 1234, boot_id="boot-b\n")
    monkeypatch.setattr(process_identity, "_PROC_ROOT", root)

    assert process_identity.current_boot_id() == "boot-b"
    assert process_identity.process_identity_token(1234) == "boot-b:123"


def test_identity_boot_id_returns_the_recorded_boot_component() -> None:
    assert process_identity.identity_boot_id("boot-a:111") == "boot-a"
    # The legacy shape recorded start ticks with no readable boot ID.
    assert process_identity.identity_boot_id(":111") is None
    for malformed in (None, "", "boot-a", "boot-a:ticks", 42):
        assert process_identity.identity_boot_id(malformed) is None


def test_a_linux_token_gives_the_start_time(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "proc"
    _write_proc_entry(root, 1234)
    (root / "uptime").write_text("100.00 50.00\n", encoding="utf-8")
    monkeypatch.setattr(process_identity, "_PROC_ROOT", root)
    monkeypatch.setattr(process_identity.os, "sysconf", lambda _name: 100)

    started = process_identity.process_started_at_unix("boot-a:5000")

    assert started is not None
    assert abs(started - (time.time() - 50)) < 5


def test_a_macos_token_holds_the_start_time_itself() -> None:
    assert process_identity.process_started_at_unix("darwin-1:1700") == 1700.0


def test_a_malformed_token_has_no_start_time() -> None:
    for malformed in ("", "boot-a", "boot-a:ticks"):
        assert process_identity.process_started_at_unix(malformed) is None


def test_linux_environment_entries_must_match_exactly(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "proc"
    (root / "7").mkdir(parents=True)
    (root / "7/environ").write_bytes(b"NAME=gateway\0DIR=/a b/c\0NAMES=x\0")
    (root / "8").mkdir()
    (root / "8/environ").write_bytes(b"")
    monkeypatch.setattr(process_identity, "_PROC_ROOT", root)
    has = process_identity.process_environment_has

    assert has(7, {"NAME": "gateway", "DIR": "/a b/c"}) is True
    assert has(7, {"NAME": "gate"}) is False
    assert has(7, {"NAME": "gateway", "OTHER": "x"}) is False
    # An empty or missing environment proves nothing.
    assert has(8, {"NAME": "gateway"}) is None
    assert has(9, {"NAME": "gateway"}) is None


def _fake_ps(monkeypatch, *, command: str, full: str | None) -> None:
    def run(argv: list[str]) -> tuple[int, str] | None:
        assert argv[0] == "ps" and argv[-2:] == ["-o", "command="]
        if argv[1] == "-ww":
            return 0, f"{command}\n"
        assert argv[1] == "eww"
        return None if full is None else (0, f"{full}\n")

    monkeypatch.setattr(process_identity, "_can_use_darwin_fallback", lambda: True)
    monkeypatch.setattr(process_identity, "_PROC_ROOT", Path("/nonexistent"))
    monkeypatch.setattr(process_identity, "_run_text_command", run)


def test_macos_environment_entries_are_read_after_the_command(monkeypatch) -> None:
    command = "sase_gateway --port 7629"
    _fake_ps(
        monkeypatch,
        command=command,
        full=f"{command} HOME=/Users/b NAME=gateway DIR=/x/procs/gateway",
    )
    has = process_identity.process_environment_has

    assert has(7, {"NAME": "gateway", "DIR": "/x/procs/gateway"}) is True
    assert has(7, {"NAME": "gate"}) is False
    assert has(7, {"DIR": "/x/procs"}) is False


def test_macos_arguments_cannot_pass_for_the_environment(monkeypatch) -> None:
    command = "grep NAME=gateway DIR=/x"
    has = process_identity.process_environment_has
    wanted = {"NAME": "gateway", "DIR": "/x"}

    _fake_ps(monkeypatch, command=command, full=f"{command} HOME=/Users/b")
    assert has(7, wanted) is False
    # macOS hides the environment of some processes.
    _fake_ps(monkeypatch, command=command, full=command)
    assert has(7, wanted) is None
    # The process changed between the two looks.
    _fake_ps(monkeypatch, command="other", full=f"{command} HOME=/Users/b")
    assert has(7, wanted) is None
    _fake_ps(monkeypatch, command=command, full=None)
    assert has(7, wanted) is None
