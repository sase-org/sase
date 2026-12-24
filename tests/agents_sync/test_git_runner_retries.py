"""Tests for the agents-sync Git runner's environment and retry behavior."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from sase.agents_sync.git import _noninteractive_git_env, run_git
from sase.core.retryability_wire import (
    RETRYABILITY_VERDICT_CREDENTIAL_UNCONFIRMED,
    RETRYABILITY_VERDICT_TRANSIENT,
    RETRYABILITY_WIRE_SCHEMA_VERSION,
    RetryabilityVerdictWire,
)
from sase.git_credential_retry import CredentialRetryBudget
from sase.sdd._git_network import run_sdd_network_git_with_retries


def test_network_git_environment_is_noninteractive() -> None:
    original = {"PATH": "/bin", "GIT_TERMINAL_PROMPT": "1"}

    env = _noninteractive_git_env(original)

    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]
    assert original["GIT_TERMINAL_PROMPT"] == "1"


def test_network_git_retries_transient_classifier_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run_sdd_git(
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                ["git", *args],
                128,
                stdout="",
                stderr="fatal: unable to access remote: HTTP 502",
            )
        return subprocess.CompletedProcess(["git", *args], 0, stdout="ok", stderr="")

    monkeypatch.setattr("sase.sdd._git_network.run_sdd_git", fake_run_sdd_git)
    monkeypatch.setattr("sase.sdd._git_network.time.sleep", sleeps.append)
    monkeypatch.setattr(
        "sase.sdd._git_network.classify_failure_retryability",
        lambda *_args, **_kwargs: RetryabilityVerdictWire(
            schema_version=RETRYABILITY_WIRE_SCHEMA_VERSION,
            verdict=RETRYABILITY_VERDICT_TRANSIENT,
            reason="test transient",
            retryable=True,
            retry_after_seconds=None,
        ),
    )

    result = run_git(tmp_path, ["fetch", "origin"], network=True)

    assert result.returncode == 0
    assert result.stdout == "ok"
    assert calls == [["fetch", "origin"], ["fetch", "origin"]]
    assert sleeps == [0.25]


def test_network_git_credential_retry_does_not_consume_transient_attempts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    denial = "git@github.com: Permission denied (publickey)."

    def fake_run_once(
        args: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            return subprocess.CompletedProcess(args, 128, "", denial)
        return subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(
        "sase.sdd._git_network.classify_failure_retryability",
        lambda *_args, **_kwargs: RetryabilityVerdictWire(
            schema_version=RETRYABILITY_WIRE_SCHEMA_VERSION,
            verdict=RETRYABILITY_VERDICT_CREDENTIAL_UNCONFIRMED,
            reason="authentication: ssh publickey denied",
            retryable=False,
            retry_after_seconds=None,
        ),
    )
    monkeypatch.setattr("sase.git_credential_retry._EXHAUSTED_HOSTS", {})

    result = run_sdd_network_git_with_retries(
        fake_run_once,
        ["fetch", "origin"],
        cwd=tmp_path,
        op="test",
        check=False,
        capture_output=True,
        env={"GIT_SSH_COMMAND": "ssh shim"},
        max_attempts=1,
        credential_budget=CredentialRetryBudget("test", (0.0,)),
    )

    assert result.returncode == 0
    assert calls == [["fetch", "origin"], ["fetch", "origin"]]


def test_network_git_persistent_credential_denial_returns_original_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    denial = "git@github.com: Permission denied (publickey)."

    def fake_run_once(
        args: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(args, 128, "", denial)

    monkeypatch.setattr(
        "sase.sdd._git_network.classify_failure_retryability",
        lambda *_args, **_kwargs: RetryabilityVerdictWire(
            schema_version=RETRYABILITY_WIRE_SCHEMA_VERSION,
            verdict=RETRYABILITY_VERDICT_CREDENTIAL_UNCONFIRMED,
            reason="authentication: ssh publickey denied",
            retryable=False,
            retry_after_seconds=None,
        ),
    )
    monkeypatch.setattr("sase.git_credential_retry._EXHAUSTED_HOSTS", {})

    result = run_sdd_network_git_with_retries(
        fake_run_once,
        ["push", "origin"],
        cwd=tmp_path,
        op="test",
        check=False,
        capture_output=True,
        env={"GIT_SSH_COMMAND": "ssh shim"},
        max_attempts=1,
        credential_budget=CredentialRetryBudget("test", (0.0,)),
    )

    assert calls == 2
    assert result.returncode == 128
    assert result.stderr == denial


def test_run_git_retries_transient_local_index_lock_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_GIT_LOCK_RETRY_DELAYS", "0")
    calls: list[list[str]] = []

    def fake_run_sdd_git(
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                ["git", *args],
                128,
                stdout="",
                stderr=(
                    f"error: unable to create '{tmp_path}/.git/index.lock': "
                    "File exists."
                ),
            )
        return subprocess.CompletedProcess(["git", *args], 0, stdout="ok", stderr="")

    monkeypatch.setattr("sase.agents_sync.git.run_sdd_git", fake_run_sdd_git)

    result = run_git(tmp_path, ["status"])

    assert result.returncode == 0
    assert result.stdout == "ok"
    assert calls == [["status"], ["status"]]


def test_run_git_does_not_retry_network_index_lock_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_GIT_LOCK_RETRY_DELAYS", "0")
    calls: list[list[str]] = []

    def fake_run_sdd_network_git(
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(
            ["git", *args],
            128,
            stdout="",
            stderr=(
                f"error: unable to create '{tmp_path}/.git/index.lock': File exists."
            ),
        )

    monkeypatch.setattr(
        "sase.agents_sync.git.run_sdd_network_git", fake_run_sdd_network_git
    )

    result = run_git(tmp_path, ["push"], network=True)

    assert result.returncode == 128
    assert calls == [["push"]]
