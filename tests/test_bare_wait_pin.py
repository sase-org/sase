"""Pin tests for immutable bare ``%wait`` records."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

from sase.agent.batch_predecessor import (
    SASE_AGENT_PREDECESSOR_CONTEXT_ENV,
    batch_predecessor_context,
    encode_batch_predecessor_context,
)
from tests._agent_names_extract_fixtures import run_extract


def _latest_named_record(
    name: str = "orig",
    artifact_dir: str = "/fake/test/20260101120000",
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "rule": "latest_named",
        "name": name,
        "artifact_dir": artifact_dir,
        "project_name": "test",
        "timestamp": "260101_120000",
    }


def test_latest_named_bare_wait_pinned_across_refresh(tmp_path: Path) -> None:
    """A refresh re-exec keeps the original bare-wait target."""
    first_record = _latest_named_record(name="orig")
    with patch(
        "sase.agent.bare_wait.resolve_latest_named_bare_wait",
        return_value=dict(first_record),
    ):
        first = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%wait\nDo work",
        )

    assert first["info"].wait_names == ["orig"]
    assert first["meta"]["wait_for"] == ["orig"]
    assert first["meta"]["bare_wait"]["rule"] == "latest_named"
    assert first["meta"]["bare_wait"]["name"] == "orig"
    assert first["meta"]["bare_wait"]["artifact_dir"] == first_record["artifact_dir"]

    newer_record = _latest_named_record(
        name="newer",
        artifact_dir="/fake/test/20260201120000",
    )
    with (
        patch(
            "sase.agent.bare_wait.resolve_latest_named_bare_wait",
            return_value=dict(newer_record),
        ),
        patch(
            "sase.agent.names.get_most_recent_agent_name",
            side_effect=AssertionError("refresh must not re-resolve bare wait"),
        ),
        patch(
            "sase.agent.names._lookup_named.get_most_recent_agent_ref",
            side_effect=AssertionError("refresh must not re-resolve bare wait"),
        ),
    ):
        second = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%wait\nDo work",
        )

    assert second["info"].wait_names == ["orig"]
    assert second["meta"]["wait_for"] == ["orig"]
    assert second["meta"]["bare_wait"]["name"] == "orig"
    assert second["meta"]["bare_wait"]["artifact_dir"] == first_record["artifact_dir"]


def test_latest_named_excludes_waiter_dir(tmp_path: Path) -> None:
    """The single-launch lookup never selects the waiter's own directory."""
    seen: dict[str, object] = {}
    waiter_dir = str(tmp_path / "artifacts")

    def _fake_resolve(*, exclude_artifacts_dir: object = None) -> dict[str, object]:
        seen["exclude"] = exclude_artifacts_dir
        return _latest_named_record()

    with patch(
        "sase.agent.bare_wait.resolve_latest_named_bare_wait",
        side_effect=_fake_resolve,
    ):
        run_extract(tmp_path, env_auto_dismiss=True, prompt="%wait\nDo work")

    assert seen["exclude"] == waiter_dir


def test_previous_prompt_bare_wait_recorded(tmp_path: Path) -> None:
    """A batch-predecessor bare wait records the previous-prompt rule."""
    context = batch_predecessor_context(
        project_name="test",
        timestamp="260501_120000",
        artifact_dir=str(tmp_path / "previous_artifacts"),
        name="builder",
    )
    with (
        patch.dict(
            os.environ,
            {
                SASE_AGENT_PREDECESSOR_CONTEXT_ENV: encode_batch_predecessor_context(
                    context
                )
            },
            clear=False,
        ),
        patch(
            "sase.agent.names.get_most_recent_agent_name",
            side_effect=AssertionError("predecessor binding must win"),
        ),
    ):
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%wait\nReview",
        )

    assert result["info"].wait_names == ["builder"]
    assert result["meta"]["bare_wait"]["rule"] == "previous_prompt"
    assert result["meta"]["bare_wait"]["name"] == "builder"
    assert result["meta"]["bare_wait"]["artifact_dir"] == str(
        tmp_path / "previous_artifacts"
    )


def test_previous_prompt_reads_missing_name_without_waiting(tmp_path: Path) -> None:
    """An unnamed predecessor context falls back to one meta read."""
    predecessor_dir = tmp_path / "previous_artifacts"
    predecessor_dir.mkdir(parents=True, exist_ok=True)
    (predecessor_dir / "agent_meta.json").write_text(
        json.dumps({"name": "late-name"}), encoding="utf-8"
    )
    context = batch_predecessor_context(
        project_name="test",
        timestamp="260501_120000",
        artifact_dir=str(predecessor_dir),
        name=None,
    )
    with patch.dict(
        os.environ,
        {SASE_AGENT_PREDECESSOR_CONTEXT_ENV: encode_batch_predecessor_context(context)},
        clear=False,
    ):
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%wait\nReview",
        )

    assert result["meta"]["bare_wait"]["rule"] == "previous_prompt"
    assert result["meta"]["bare_wait"]["name"] == "late-name"
    assert result["meta"]["bare_wait"]["artifact_dir"] == str(predecessor_dir)
