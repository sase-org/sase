"""Shared prompts and fixture for the prompt input collection launch tests.

Not a conftest so files opt in by importing the helpers directly. Names are
public so the ``test_prompt_input_collection_launch*`` split modules can share
them without importing ``_``-prefixed names across files.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

import sase.history.prompt_placeholders as placeholder_store

REQUIRED_PROMPT = "---\ninput:\n  service: word\n---\nRefactor {{ service }}"
OPTIONAL_PROMPT = "---\ninput:\n  dry_run:\n    type: bool\n    default: false\n---\nrun={{ dry_run }}"


@pytest.fixture(name="recorded_placeholder_texts", autouse=True)
def record_placeholder_texts_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[str]]:
    """Capture common-placeholder recording instead of touching ``~/.sase``."""
    recorded: list[str] = []
    monkeypatch.setattr(
        placeholder_store, "record_prompt_placeholders", recorded.append
    )
    yield recorded
