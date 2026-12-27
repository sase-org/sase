"""Guarded command execution for native lifecycle operations."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from time import monotonic, sleep

from sase.core.state_write_guard import pytest_context_detected
from sase.service.platform_models import (
    SERVICE_LIFECYCLE_TEST_BLOCK_MESSAGE,
    SERVICE_LIFECYCLE_TEST_OVERRIDE_ENV,
    CommandResult,
    CommandRunner,
)

DEFAULT_COMMAND_TIMEOUT_SECONDS = 10.0


class LifecycleDeadline:
    """One monotonic time limit shared by every step of a lifecycle action."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self._expires_at = monotonic() + timeout

    @property
    def expired(self) -> bool:
        return self.remaining() <= 0

    def remaining(self) -> float:
        return max(0.0, self._expires_at - monotonic())

    def pause(self, seconds: float) -> None:
        """Sleep for ``seconds``, or for the time left when that is shorter."""
        sleep(min(seconds, self.remaining()))

    def limit(
        self,
        runner: Callable[..., CommandResult],
        *,
        command_timeout: float | None = None,
    ) -> CommandRunner:
        """Cap each command of a ``timeout=``-taking runner by the time left."""

        def run(argv: Sequence[str]) -> CommandResult:
            timeout = self.remaining()
            if command_timeout is not None:
                timeout = min(timeout, command_timeout)
            return runner(argv, timeout=timeout)

        return run


def service_lifecycle_blocked_in_tests(
    environ: Mapping[str, str] | None = None,
) -> bool:
    effective_environ = os.environ if environ is None else environ
    if effective_environ.get(SERVICE_LIFECYCLE_TEST_OVERRIDE_ENV) == "1":
        return False
    return pytest_context_detected(effective_environ)


def default_runner(
    argv: Sequence[str], *, timeout: float = DEFAULT_COMMAND_TIMEOUT_SECONDS
) -> CommandResult:
    if service_lifecycle_blocked_in_tests():
        return CommandResult(
            returncode=125,
            stderr=SERVICE_LIFECYCLE_TEST_BLOCK_MESSAGE,
        )
    try:
        result = subprocess.run(
            list(argv),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except OSError as exc:
        return CommandResult(returncode=127, stderr=str(exc))
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            returncode=124,
            stdout=_process_output_text(exc.stdout),
            stderr=_process_output_text(exc.stderr) or "timed out",
        )
    return CommandResult(result.returncode, result.stdout, result.stderr)


def require_ok(result: CommandResult, action: str) -> None:
    if result.returncode == 0:
        return
    detail = (result.stderr or result.stdout or "").strip()
    if detail:
        raise RuntimeError(f"{action} failed: {detail}")
    raise RuntimeError(f"{action} failed with exit {result.returncode}")


def _process_output_text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value
