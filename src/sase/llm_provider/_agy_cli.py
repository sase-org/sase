"""Shared Antigravity CLI constants and executable discovery.

:mod:`sase.llm_provider._agy_provider` and
:mod:`sase.llm_provider._agy_invocation` import the public names below; no
``_``-prefixed name is imported across modules.
"""

from __future__ import annotations

import os

_AGY_PATH_ENV = "SASE_AGY_PATH"
AGY_CLI_NAME = "agy"
AGY_PRINT_MODE_DIRECTIVE = """SASE Antigravity print-mode instructions:
- You are running non-interactively with --dangerously-skip-permissions; never ask the user to approve commands or tool calls.
- Run commands synchronously and wait for their output. Do not start background or async tasks; print mode has no follow-up event loop to receive notifications.
- Do not end with only a plan, "I will", "waiting", "pausing", or "will be notified" message. Use your tools now and complete the task.
- Put the final user-facing answer directly in stdout."""


def resolve_agy_executable() -> str:
    """Return the Antigravity CLI executable SASE should launch."""
    return os.environ.get(_AGY_PATH_ENV, AGY_CLI_NAME)
