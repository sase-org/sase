"""Shared fakes and patches for host-completion tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.agent import _host_completion_history, host_completion


def patch_projects_root(monkeypatch: pytest.MonkeyPatch, root: str | Path) -> None:
    """Point both the session scan and the history query at *root*."""
    for module in (host_completion, _host_completion_history):
        monkeypatch.setattr(module, "projects_root", lambda: root)


def snapshot(*, records: list[object], complete: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        records=records,
        stats=SimpleNamespace(json_decode_errors=0, os_errors=0),
        index_completeness=SimpleNamespace(
            complete_history=complete,
            source_reconciled=True,
        ),
    )
