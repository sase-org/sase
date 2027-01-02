"""What the error of a failed turn says: one line, and whether its provider failed.

Works on a ``done.json``, and on the less that is left of one after a dismissal.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

#: Says what :func:`provider_failed` found, where the facts behind it are gone.
PROVIDER_FAILED_FIELD = "provider_failed"

_MAX_CHARS = 160
#: What SASE puts in front of the error that says what happened.
_WRAPPERS = re.compile(
    r"^(?:WorkflowExecutionError: |Step '[^']*' failed: |LLMInvocationError: |Error: )+"
)
_PROVIDER_ERRORS = frozenset({"LLMInvocationError", "ProviderTemporarilyDisabledError"})
#: With one of these as its cause, a provider error is about the provider's program.
_PROGRAM_ERRORS = frozenset(
    {"CalledProcessError", "FileNotFoundError", "PermissionError", "OSError"}
)
_PROVIDER_TEXT = re.compile(
    r"Error running LLM provider command"
    r"|LLMInvocationError: (?!Error: )"
    r"|LLMInvocationError: Error: \[Errno "
    r"|ProviderTemporarilyDisabledError: "
)


def error_line(done: Mapping[str, Any]) -> str:
    """Return the first line of the turn's error, without secrets or wrappers."""
    from sase.sudo.models import redact_credential_shaped_text

    lines = str(done.get("error") or "").strip().splitlines()
    text = " ".join(_WRAPPERS.sub("", lines[0]).split()) if lines else ""
    text = redact_credential_shaped_text(text)
    if len(text) <= _MAX_CHARS:
        return text
    return f"{text[: _MAX_CHARS - 1].rstrip()}…"


def provider_failed(done: Mapping[str, Any]) -> bool:
    """Return whether the error came from the provider and not from SASE itself.

    SASE wraps its own errors in a provider error, too, if they happen while it
    prepares the call.
    """
    known = done.get(PROVIDER_FAILED_FIELD)
    if isinstance(known, bool):
        return known
    facts = done.get("failure_facts")
    chain = facts.get("exception_chain") if isinstance(facts, Mapping) else None
    types = [str(link.get("type")) for link in chain or () if isinstance(link, Mapping)]
    if not types:
        return _PROVIDER_TEXT.search(str(done.get("error") or "")) is not None
    at = next((i for i, name in enumerate(types) if name in _PROVIDER_ERRORS), None)
    if at is None:
        return False
    causes = types[at + 1 :]
    return not causes or causes[0] in _PROGRAM_ERRORS | _PROVIDER_ERRORS


__all__ = ["PROVIDER_FAILED_FIELD", "error_line", "provider_failed"]
