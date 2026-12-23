"""Claude native-helper channel: template path, hook settings, and probe.

On every Claude invocation cycle SASE passes a compiled helper bundle (or
this packaged static fallback) through ``--append-subagent-system-prompt-file``
(when the CLI supports it) and an inline ``--settings`` JSON blob carrying a
stdlib-only PreToolUse guard on ``Bash|Skill`` and the root's PostToolUse bead
change notice. The template flag is gated by a cached no-API capability probe.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
from importlib import resources
from pathlib import Path
from typing import Literal

log = logging.getLogger(__name__)

SubagentPromptSupport = Literal["supported", "unknown", "unsupported"]

HELPER_TEMPLATE_FIRST_LINE = "# SASE Helper Instructions"
_HELPER_TEMPLATE_RESOURCE = "templates/claude_helper_instructions.md"
_HELPER_GUARD_RESOURCE = "_claude_helper_guard.py"
_BEAD_CHANGE_HOOK_RESOURCE = "_claude_bead_change_hook.py"

_CAPABILITY_PROVIDER = "claude_helper_template"
_PROBE_TIMEOUT_SECONDS = 20.0
_HOOK_TIMEOUT_SECONDS = 10


def helper_template_path() -> Path:
    """Return the installed helper-template path (no per-run temp file)."""
    return Path(
        str(
            resources.files("sase.llm_provider").joinpath(
                *_HELPER_TEMPLATE_RESOURCE.split("/")
            )
        )
    )


def _helper_guard_path() -> Path:
    """Return the installed stdlib-only guard script path."""
    return Path(
        str(resources.files("sase.llm_provider").joinpath(_HELPER_GUARD_RESOURCE))
    )


def _bead_change_hook_path() -> Path:
    """Return the installed bead change notice script path."""
    return Path(
        str(resources.files("sase.llm_provider").joinpath(_BEAD_CHANGE_HOOK_RESOURCE))
    )


def helper_channel_settings_json() -> str:
    """Return the inline ``--settings`` JSON carrying SASE's Claude hooks."""
    return json.dumps(
        {
            "hooks": {
                "PreToolUse": [_hook_entry("Bash|Skill", _helper_guard_path())],
                "PostToolUse": [_hook_entry("*", _bead_change_hook_path())],
            }
        }
    )


def _hook_entry(matcher: str, script: Path) -> dict[str, object]:
    """Return the settings entry that runs *script* for the matching tools."""
    command = f"{shlex.quote(sys.executable)} -I {shlex.quote(os.fspath(script))}"
    return {
        "matcher": matcher,
        "hooks": [
            {
                "type": "command",
                "command": command,
                "timeout": _HOOK_TIMEOUT_SECONDS,
            }
        ],
    }


def _resolve_claude_executable(explicit: str | None = None) -> str | None:
    """Return the resolved ``claude`` executable path, if it exists."""
    candidates = [explicit] if explicit else []
    candidates.append(shutil.which("claude") or "claude")
    for candidate in candidates:
        if candidate is None:
            continue
        path = Path(candidate)
        if path.is_file():
            return str(path)
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def probe_subagent_prompt_uncached(
    executable: str | None = None,
    *,
    timeout: float = _PROBE_TIMEOUT_SECONDS,
) -> tuple[SubagentPromptSupport, str]:
    """Probe ``--append-subagent-system-prompt-file`` support without an API call.

    Runs ``claude -p --append-subagent-system-prompt-file <nonexistent>``
    with empty stdin: ``file not found`` means the flag parses (supported),
    ``unknown option`` means it does not (unsupported), and anything else —
    including timeouts and missing binaries — is unknown.
    """
    command = executable or _resolve_claude_executable()
    if not command:
        return "unknown", "claude executable was not found on PATH"
    probe_target = "/nonexistent/sase-helper-probe.md"
    try:
        result = subprocess.run(
            [command, "-p", "--append-subagent-system-prompt-file", probe_target],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "unknown", f"probe timed out after {timeout:g}s"
    except OSError as exc:
        return "unknown", f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # noqa: BLE001 - the probe must never break invoke.
        return "unknown", f"{type(exc).__name__}: {exc}"
    combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
    if "unknown option" in combined:
        return "unsupported", _first_line(result.stdout, result.stderr)
    if "not found" in combined:
        return "supported", _first_line(result.stdout, result.stderr)
    return "unknown", _first_line(result.stdout, result.stderr) or (
        f"exited {result.returncode}"
    )


def _first_line(stdout: str | None, stderr: str | None) -> str:
    """Return the first non-empty output line of a probe run."""
    for text in (stdout or "", stderr or ""):
        for line in text.splitlines():
            if line.strip():
                return line.strip()
    return ""


def subagent_prompt_supported(executable: str | None = None) -> bool:
    """Return whether the hidden subagent flag parses, using the cache.

    The result is cached by resolved executable path plus its mtime and size
    (the usage-preflight cache pattern under a dedicated provider key so the
    usage probe entry is never clobbered). Cache failures degrade to a live
    probe, never to a channel failure.
    """
    from sase.llm_provider.usage._capability_cache import (
        executable_fingerprint,
        read_probe_capability,
        write_probe_capability,
    )

    command = executable or _resolve_claude_executable()
    fingerprint = executable_fingerprint(command)
    if fingerprint is not None:
        try:
            cached = read_probe_capability(_CAPABILITY_PROVIDER, fingerprint)
        except Exception:  # noqa: BLE001 - cache failures degrade to a miss.
            cached = None
        if isinstance(cached, dict) and cached.get("outcome") in (
            "supported",
            "unsupported",
            "unknown",
        ):
            return cached["outcome"] == "supported"
    outcome, _ = probe_subagent_prompt_uncached(command)
    if fingerprint is not None:
        try:
            write_probe_capability(
                _CAPABILITY_PROVIDER, fingerprint, {"outcome": outcome}
            )
        except Exception:  # noqa: BLE001 - never let caching break invoke.
            log.debug("Claude helper channel capability cache write failed")
    return outcome == "supported"


__all__ = [
    "HELPER_TEMPLATE_FIRST_LINE",
    "SubagentPromptSupport",
    "helper_channel_settings_json",
    "helper_template_path",
    "probe_subagent_prompt_uncached",
    "subagent_prompt_supported",
]
