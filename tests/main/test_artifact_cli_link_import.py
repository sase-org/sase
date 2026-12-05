"""Tests for ``sase artifact link import-indexes`` and ``migrate-notes``.

Split from ``test_artifact_cli_link``; the original module re-exports these
tests so its import path keeps working.
"""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest

from sase.artifact_cli.link_import import handle_link_import_indexes
from sase.artifact_cli.link_migrate import handle_link_migrate_notes


def test_import_indexes_apply_requires_matching_attestation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker = object()
    report = SimpleNamespace(
        plan=SimpleNamespace(fenced_marker=marker),
        to_json_dict=lambda: {
            "applied": False,
            "plan": {"project_key": "gh_sase-org__sase"},
        },
    )
    calls: list[bool] = []
    monkeypatch.setattr(
        "sase.artifact_cli.link_import.resolve_artifact_link_store",
        lambda *, cwd: SimpleNamespace(project_key="gh_sase-org__sase"),
    )
    monkeypatch.setattr(
        "sase.artifact_cli.link_import.resolve_machine_artifact_link_store",
        lambda _project_key, _cwd: object(),
    )
    monkeypatch.setattr(
        "sase.artifact_cli.link_import.artifact_link_cutover_attestation",
        lambda _marker: "fleet-capable-goodtoken",
    )

    def _fake_import(_store: object, *, apply: bool) -> object:
        calls.append(apply)
        return report

    monkeypatch.setattr(
        "sase.artifact_cli.link_import.import_artifact_link_indexes",
        _fake_import,
    )

    rc = handle_link_import_indexes(
        argparse.Namespace(apply=True, attestation="wrong-token", json=True)
    )

    captured = capsys.readouterr()
    assert rc == 1
    assert calls == [False]
    assert json.loads(captured.out)["applied"] is False
    assert "fleet-capable-goodtoken" in captured.err


def test_import_indexes_preview_already_imported_prints_state(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = SimpleNamespace(
        plan=SimpleNamespace(
            fenced_marker=object(),
            roles=[],
            project_key="gh_sase-org__sase",
            unique_rows=0,
            duplicate_rows=0,
            baseline_event={"path": "link-events/v1/aa/aa.json"},
        ),
        to_json_dict=lambda: {
            "applied": False,
            "already_imported": True,
            "aggregate_rows": 1,
            "queued_legacy_outbox_entries": 0,
            "queued_invalid_outbox_entries": 0,
            "converted_outbox_entries": 0,
            "covered_outbox_entries": 0,
            "event_paths": [],
            "fenced_markers_changed": [],
            "imported_markers_changed": [],
            "outbox_conversion_diagnostics": [],
            "skip_diagnostics": [],
            "publication_error": None,
            "plan": {
                "project_key": "gh_sase-org__sase",
                "roles": [],
                "unique_rows": 0,
                "duplicate_rows": 0,
                "baseline_event": {"path": "link-events/v1/aa/aa.json"},
            },
        },
    )
    monkeypatch.setattr(
        "sase.artifact_cli.link_import.resolve_artifact_link_store",
        lambda *, cwd: SimpleNamespace(project_key="gh_sase-org__sase"),
    )
    monkeypatch.setattr(
        "sase.artifact_cli.link_import.resolve_machine_artifact_link_store",
        lambda _project_key, _cwd: object(),
    )
    monkeypatch.setattr(
        "sase.artifact_cli.link_import.artifact_link_cutover_attestation",
        lambda _marker: "fleet-capable-token",
    )
    monkeypatch.setattr(
        "sase.artifact_cli.link_import.import_artifact_link_indexes",
        lambda _store, *, apply: report,
    )

    rc = handle_link_import_indexes(argparse.Namespace(apply=False, json=False))

    assert rc == 0
    out = capsys.readouterr().out
    assert "state: already imported; nothing to apply" in out
    assert "rerun with" not in out


def test_migrate_notes_apply_and_dry_run_succeed(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _View:
        def __enter__(self) -> _View:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def list_issues(self) -> tuple[object, ...]:
            return ()

    class _Mutation:
        project = SimpleNamespace(mutation_changed=False)

        def __enter__(self) -> _Mutation:
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def commit(self, _message: str) -> None:
            raise AssertionError("empty migration should not commit")

    monkeypatch.setattr("sase.bead.cli_common.get_read_view", lambda: _View())
    monkeypatch.setattr("sase.bead.cli_common.bead_store_mutation", lambda: _Mutation())
    assert handle_link_migrate_notes(argparse.Namespace(apply=True, json=False)) == 0
    assert "RELATED: migration (applied)" in capsys.readouterr().out
    assert handle_link_migrate_notes(argparse.Namespace(apply=False, json=True)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry_run"
    assert payload["converted"] == []
    assert payload["worklist"] == []
