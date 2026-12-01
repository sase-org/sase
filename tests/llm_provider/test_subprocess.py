"""Tests for LLM provider subprocess helpers."""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from sase.llm_provider._subprocess import stream_process_output


def test_stream_process_output_stderr() -> None:
    """Test streaming of process stderr."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stderr.write('error message\\n')"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    stdout, stderr, return_code = stream_process_output(process, suppress_output=True)

    assert stdout == ""
    assert "error message" in stderr
    assert return_code == 0


def test_stream_process_output_burst_reaches_live_reply_before_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A one-write multi-line burst is dispatched while the child still runs.

    Regression test: the old ``select()`` plus buffered ``readline()`` loop
    dispatched only the first line of a burst and left the rest stranded in
    Python's buffer — where ``select`` cannot see them — until the next OS
    write or exit.
    """
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    script = "import os, sys\nos.write(1, b'a\\nb\\nc\\n')\nsys.stdin.readline()\n"
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    results: list[tuple[str, str, int]] = []
    failures: list[BaseException] = []

    def run() -> None:
        try:
            results.append(stream_process_output(process, suppress_output=True))
        except BaseException as exc:  # propagate reader-thread failures
            failures.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        live_reply = tmp_path / "live_reply.md"
        for _ in range(500):
            if (
                live_reply.exists()
                and live_reply.read_text(encoding="utf-8") == "a\nb\nc\n"
            ):
                break
            if failures:
                raise failures[0]
            threading.Event().wait(0.01)
        assert live_reply.read_text(encoding="utf-8") == "a\nb\nc\n"
        assert process.poll() is None

        assert process.stdin is not None
        process.stdin.write("release\n")
        process.stdin.flush()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert not failures
        assert results[0][0] == "a\nb\nc\n"
        assert results[0][2] == 0
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        thread.join(timeout=5)


def test_stream_process_output_flushes_unterminated_final_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A final line without a trailing newline still reaches the artifacts."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    process = subprocess.Popen(
        [sys.executable, "-c", "import os; os.write(1, b'no-newline')"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    stdout, _stderr, return_code = stream_process_output(process, suppress_output=True)

    assert return_code == 0
    assert stdout == "no-newline"
    assert (tmp_path / "live_reply.md").read_text(encoding="utf-8") == "no-newline"
