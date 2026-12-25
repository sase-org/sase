"""Core-lag windows count uncontained pin time and unverifiable pins."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests._release_metrics_helpers import (
    metrics_fixture,  # registers the metrics fixture
)


def test_core_lag_sums_uncontained_pin_time_and_uses_complete_release_boundary(
    metrics, monkeypatch
) -> None:
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=UTC)
    start = now - timedelta(hours=6)
    release_a = start + timedelta(hours=1)
    release_b = start + timedelta(hours=5)

    class Facts:
        def read_commits(self, **_kwargs):
            return []

        def read_ref_sha(self, _ref):
            return "c" * 40

        def read_source_pin(self, sha):
            return "d" * 40 if sha.startswith("d") else "b" * 40

    class Health:
        @staticmethod
        def _core_compare(pin, version):
            del pin
            if version == "0.1.0":
                return "behind"
            if version == "0.2.0":
                return "ahead"
            return "behind"

        @staticmethod
        def _core_workflow_text(_version):
            return "  EXPECTED_DIST_SUFFIXES: |\n    .tar.gz\n"

    def fake_ensure(pin, *, pypi_metadata, **_kwargs):
        versions = set(pypi_metadata["releases"])
        if "0.2.0" in versions:
            return metrics.Pinned("0.2.0", ())
        return metrics.CoreLag(pin, None)

    monkeypatch.setattr(metrics, "ensure_core", fake_ensure)
    core_payload = {
        "releases": {
            "0.1.0": [
                {
                    "filename": "sase_core_rs-0.1.0.tar.gz",
                    "yanked": False,
                }
            ],
            "0.2.0": [
                {
                    "filename": "sase_core_rs-0.2.0.tar.gz",
                    "yanked": False,
                }
            ],
        }
    }
    files = [
        {
            "filename": "sase_core_rs-0.1.0.tar.gz",
            "version": "0.1.0",
            "uploaded_at": release_a.isoformat().replace("+00:00", "Z"),
            "yanked": False,
        },
        {
            "filename": "sase_core_rs-0.2.0.tar.gz",
            "version": "0.2.0",
            "uploaded_at": release_b.isoformat().replace("+00:00", "Z"),
            "yanked": False,
        },
    ]
    seconds, intervals, unverifiable, unverifiable_pins = metrics._core_lag_for_window(
        Facts(),
        Health(),
        start=start,
        end=now,
        core_payload=core_payload,
        core_files=files,
    )
    assert seconds == pytest.approx(5 * 3600)
    assert intervals == 1
    assert unverifiable == []
    assert unverifiable_pins == []


def test_core_lag_treats_legacy_tags_without_completeness_contract_as_unknown(
    metrics,
) -> None:
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=UTC)
    start = now - timedelta(days=2)

    class Facts:
        @staticmethod
        def read_commits(**_kwargs):
            return []

        @staticmethod
        def read_ref_sha(_ref):
            return "a" * 40

        @staticmethod
        def read_source_pin(_sha):
            return "b" * 40

    class Health:
        workflow_reads: list[str] = []

        @staticmethod
        def _core_workflow_text(version):
            Health.workflow_reads.append(version)
            return "jobs:\n  release:\n    steps: []\n"

    seconds, intervals, unverifiable, unverifiable_pins = metrics._core_lag_for_window(
        Facts(),
        Health(),
        start=start,
        end=now,
        core_payload={"releases": {"0.1.0": [], "0.2.0": []}},
        core_files=[],
    )
    assert seconds == pytest.approx(timedelta(days=2).total_seconds())
    assert intervals == 1
    assert "0.1.0" in unverifiable or "0.2.0" in unverifiable
    assert Health.workflow_reads
    assert unverifiable_pins == []


def test_core_lag_counts_unreadable_pins_and_reports_them(metrics, monkeypatch) -> None:
    now = datetime(2026, 10, 20, 12, 0, 0, tzinfo=UTC)
    start = now - timedelta(days=1)
    published = start + timedelta(hours=1)

    class Facts:
        @staticmethod
        def read_commits(**_kwargs):
            return []

        @staticmethod
        def read_ref_sha(_ref):
            return "a" * 40

        @staticmethod
        def read_source_pin(_sha):
            return "b" * 40

    class Health:
        @staticmethod
        def _core_workflow_text(_version):
            return "  EXPECTED_DIST_SUFFIXES: |\n    .tar.gz\n"

        @staticmethod
        def _core_compare(_pin, _version):
            raise metrics.CoreEnsureError("unreadable compare")

    monkeypatch.setattr(
        metrics,
        "ensure_core",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            metrics.CoreEnsureError("unreadable compare")
        ),
    )
    seconds, intervals, versions, pins = metrics._core_lag_for_window(
        Facts(),
        Health(),
        start=start,
        end=now,
        core_payload={
            "releases": {
                "0.1.0": [
                    {
                        "filename": "sase_core_rs-0.1.0.tar.gz",
                        "yanked": False,
                    }
                ]
            }
        },
        core_files=[
            {
                "filename": "sase_core_rs-0.1.0.tar.gz",
                "version": "0.1.0",
                "uploaded_at": published.isoformat().replace("+00:00", "Z"),
                "yanked": False,
            }
        ],
    )
    assert seconds == pytest.approx(timedelta(days=1).total_seconds())
    assert intervals == 1
    assert versions == []
    assert pins == [
        {
            "pin": "b" * 40,
            "reason": "unreadable compare",
        }
    ]
