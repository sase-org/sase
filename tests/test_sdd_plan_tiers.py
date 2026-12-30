"""Canonical plan-file tier classification and validation tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sase.sdd.links import _list_sdd_files, validate_sdd_tree
from sase.sdd.plan_tiers import (
    PLAN_TIERS,
    cached_plan_headline,
    cached_plan_tier,
    classify_plan_file,
    is_multi_phase_tier,
    normalize_plan_tier,
    read_plan_tier,
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_plan_tiers_include_legend() -> None:
    assert PLAN_TIERS == ("tale", "epic", "legend")
    assert normalize_plan_tier(" LEGEND ") == "legend"
    assert is_multi_phase_tier("epic")
    assert is_multi_phase_tier("legend")
    assert is_multi_phase_tier(" Legend ")
    assert not is_multi_phase_tier("tale")
    assert not is_multi_phase_tier(None)
    assert not is_multi_phase_tier("bogus")


def test_tier_classification_uses_frontmatter(tmp_path: Path) -> None:
    plan = _write(
        tmp_path / "sdd" / "plans" / "202607" / "declared_epic.md",
        "---\ntier: ' EPIC '\n---\n# Plan\n",
    )

    assert read_plan_tier(plan) == "epic"
    assert classify_plan_file(plan) == "epic"


def test_legend_tier_classification_uses_frontmatter(tmp_path: Path) -> None:
    plan = _write(
        tmp_path / "sdd" / "plans" / "202612" / "declared_legend.md",
        "---\ntier: ' Legend '\n---\n# Plan\n",
    )

    assert read_plan_tier(plan) == "legend"
    assert classify_plan_file(plan) == "legend"


def test_cached_plan_tier_invalidates_on_rewrite(tmp_path: Path) -> None:
    plan = _write(tmp_path / "plan.md", "---\ntier: tale\n---\n# Plan\n")
    original_mtime = plan.stat().st_mtime_ns

    assert cached_plan_tier(plan) == "tale"

    plan.write_text("---\ntier: epic\n---\n# Plan\n", encoding="utf-8")
    os.utime(plan, ns=(original_mtime + 1_000_000, original_mtime + 1_000_000))

    assert cached_plan_tier(plan) == "epic"


def test_cached_plan_tier_rechecks_hot_same_signature_rewrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.sdd import plan_tiers

    plan = _write(tmp_path / "plan.md", "---\ntier: tale\n---\n# Plan\n")
    original_mtime = plan.stat().st_mtime_ns

    assert cached_plan_tier(plan) == "tale"

    plan.write_text("---\ntier: epic\n---\n# Plan\n", encoding="utf-8")
    os.utime(plan, ns=(original_mtime, original_mtime))
    monkeypatch.setattr(plan_tiers, "time_ns", lambda: original_mtime)

    assert cached_plan_tier(plan) == "epic"


def test_tier_and_research_share_one_file_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write(
        tmp_path / "plan.md",
        "---\ntier: epic\nresearch:\n  - ref: research:a.md\n    why: Sets it\n---\n",
    )
    old = plan.stat().st_mtime_ns - 10_000_000_000
    os.utime(plan, ns=(old, old))
    reads: list[Path] = []
    read_text = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda path, **kwargs: reads.append(path) or read_text(path, **kwargs),
    )

    assert cached_plan_tier(plan) == "epic"
    assert cached_plan_headline(plan) == ("epic", (("research:a.md", "Sets it"),))
    assert reads == [plan]


def test_cached_plan_tier_recovers_when_missing_file_appears(tmp_path: Path) -> None:
    plan = tmp_path / "late.md"

    assert cached_plan_tier(plan) is None

    _write(plan, "---\ntier: tale\n---\n# Plan\n")

    assert cached_plan_tier(plan) == "tale"


def test_list_and_validate_canonical_plan_files(tmp_path: Path) -> None:
    root = tmp_path / "sdd"
    _write(
        root / "plans" / "202607" / "epic.md",
        "---\ntier: epic\n---\n# Epic\n",
    )
    _write(root / "plans" / "202607" / "missing.md", "# Missing tier\n")

    assert [file.name for file in _list_sdd_files(root, kind="epics")] == ["epic"]
    assert [file.name for file in _list_sdd_files(root, kind="tales")] == ["missing"]
    assert len(_list_sdd_files(root, kind="plans")) == 2

    validation = validate_sdd_tree(str(root))
    assert any(issue.code == "plan-tier" for issue in validation.errors)
