"""Contract checks for the thin agent-index change cursor facade."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from sase.core import agent_artifact_index_cursor as cursor_facade


def test_changes_since_checks_schema_and_rehydrates_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[Any, ...]] = []

    def require_binding(name: str) -> Any:
        if name == "changes_since_wire_schema_version":
            return lambda: 1

        def query(*args: Any) -> dict[str, Any]:
            calls.append(args)
            return {
                "schema_version": 1,
                "epoch": "epoch-2",
                "head": 15,
                "artifact_dirs": ["~/projects/demo/artifacts/run-a"],
                "deleted_dirs": ["/tmp/projects/demo/artifacts/run-b"],
                "dismissed_changed": False,
                "overflow": False,
            }

        return query

    monkeypatch.setattr(cursor_facade, "require_rust_binding", require_binding)
    monkeypatch.setattr(
        cursor_facade, "agent_artifact_index_operation_lock", nullcontext
    )
    result = cursor_facade.query_agent_artifact_index_changes_since(
        cursor_facade.AgentArtifactIndexChangeCursor("epoch-1", 12),
        index_path=tmp_path / "index.sqlite",
    )

    assert calls == [(str(tmp_path / "index.sqlite"), "epoch-1", 12, 257)]
    assert result.cursor == cursor_facade.AgentArtifactIndexChangeCursor("epoch-2", 15)
    assert result.artifact_dirs == (
        Path("~/projects/demo/artifacts/run-a").expanduser(),
    )
    assert result.deleted_dirs == (Path("/tmp/projects/demo/artifacts/run-b"),)
    assert not result.dismissed_changed
    assert not result.overflow


def test_changes_since_rejects_a_stale_binding_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cursor_facade,
        "require_rust_binding",
        lambda name: (lambda: 2) if name.endswith("wire_schema_version") else None,
    )
    monkeypatch.setattr(
        cursor_facade, "agent_artifact_index_operation_lock", nullcontext
    )

    with pytest.raises(RuntimeError, match="wire schema mismatch"):
        cursor_facade.query_agent_artifact_index_changes_since(None)
