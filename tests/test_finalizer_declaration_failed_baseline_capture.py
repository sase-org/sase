"""Deferrals and provenance when a repo's own open captured no baseline."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase._linked_repo_markers import opened_repo_records, record_opened_linked_repo
from sase.finalizers.declaration import (
    FinalizerDeclarationError,
    publish_final_context,
    submit_final_manifest,
)
from sase.llm_provider.commit_finalizer_types import DirtyRepo, DirtyState

from .finalizer_declaration_channel_test_helpers import (
    add_deferral,
    prepare_dirty_declaration,
    valid_manifest,
    write_run_start_baseline,
)

_REASONS = ("foreign_work", "belongs_to_another_turn")


@pytest.fixture
def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Open a dirty linked checkout whose baseline write fails."""
    repo = tmp_path / "core"
    repo.mkdir()
    dirty = DirtyState(
        project_dir=str(tmp_path),
        repos=(
            DirtyRepo(
                name="core",
                path=str(repo),
                changed_files=("src/app.py",),
                kind="sibling",
            ),
        ),
        details="dirty",
    )
    prepare_dirty_declaration(monkeypatch, tmp_path, collect=lambda _root: dirty)

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("no space left on device")

    with monkeypatch.context() as failing:
        failing.setattr(
            "sase.llm_provider.commit_finalizer_baseline"
            "._write_finalizer_baseline_payload",
            fail_write,
        )
        record_opened_linked_repo("core", str(repo))
    assert "no space left" in opened_repo_records(tmp_path)["core"]["baseline_error"]
    return repo


def _provenance(payload: dict[str, object]) -> str:
    evidence = payload["commit_declaration"]["repository_evidence"]  # type: ignore[index]
    return evidence[0]["paths"][0]["provenance"]


def _submit_deferral(reason: str) -> None:
    publication = publish_final_context()
    manifest = valid_manifest(publication)
    add_deferral(
        manifest, publication.context.obligations[0].obligation_id, reason=reason
    )
    submit_final_manifest(manifest)


@pytest.mark.parametrize("other_baseline", [True, False])
def test_context_reports_unknown_provenance(
    tmp_path: Path, core: Path, other_baseline: bool
) -> None:
    del core
    if other_baseline:
        write_run_start_baseline(tmp_path, tmp_path, fingerprints={})

    assert _provenance(publish_final_context().payload) == "provenance_unknown"


@pytest.mark.parametrize("reason", _REASONS)
@pytest.mark.parametrize("other_baseline", [True, False])
def test_ownership_deferral_is_rejected_as_unverifiable(
    tmp_path: Path, core: Path, reason: str, other_baseline: bool
) -> None:
    del core
    if other_baseline:
        write_run_start_baseline(tmp_path, tmp_path, fingerprints={})

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        _submit_deferral(reason)

    assert exc_info.value.code == "commit_deferral_rejected"
    message = str(exc_info.value)
    assert "no space left on device" in message
    assert "cannot verify who changed src/app.py" in message
    assert "run-start baseline shows" not in message


@pytest.mark.parametrize("reason", _REASONS)
def test_ownership_deferral_cites_direct_writes_when_present(
    tmp_path: Path, core: Path, reason: str
) -> None:
    write_run_start_baseline(tmp_path, tmp_path, fingerprints={})
    row = {
        "event": "ToolUse",
        "tool_name": "Edit",
        "tool_input_summary": {"file_path": str(core / "src/app.py")},
    }
    (tmp_path / "tool_calls.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        _submit_deferral(reason)

    assert exc_info.value.code == "commit_deferral_rejected"
    message = str(exc_info.value)
    assert "write/edit tool calls named src/app.py" in message
    assert "run-start baseline shows" not in message


def test_empty_fingerprints_for_the_checkout_win_over_a_stale_error(
    tmp_path: Path, core: Path
) -> None:
    write_run_start_baseline(tmp_path, core, fingerprints={})

    assert _provenance(publish_final_context().payload) == "new_since_run_start"
    with pytest.raises(FinalizerDeclarationError) as exc_info:
        _submit_deferral("foreign_work")
    assert "new or changed after this run began" in str(exc_info.value)
