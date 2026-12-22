"""Fake artifact-index snapshots for host-completion tests."""

from __future__ import annotations

from types import SimpleNamespace


def snapshot(*, records: list[object], complete: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        records=records,
        stats=SimpleNamespace(json_decode_errors=0, os_errors=0),
        index_completeness=SimpleNamespace(
            complete_history=complete,
            source_reconciled=True,
        ),
    )
