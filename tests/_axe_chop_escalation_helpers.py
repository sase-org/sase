"""Shared monkeypatch helpers for the escalation chop tests."""

from __future__ import annotations

import pytest

import sase.scripts._escalation_chop_reconcile as reconcile_mod


def patch_member_facts(monkeypatch: pytest.MonkeyPatch, **facts: object) -> None:
    """Give a mocked successor settled agent-turn facts (real ones live elsewhere)."""
    values: dict[str, object] = {"turn_kind": "agent", "lifecycle": "done", **facts}
    monkeypatch.setattr(reconcile_mod, "read_chain_member_facts", lambda _dir: values)
