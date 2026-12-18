from __future__ import annotations

from pathlib import Path

import pytest

from sase.artifact_links.derive import DerivableDocument, derive_plan_research


def test_plan_research_derives_canonical_refs_and_skips_duplicates_and_locators(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "legend.md"
    path.write_text(
        "---\n"
        "tier: legend\n"
        "research:\n"
        "  - research:202612/report.md\n"
        "  - research:202612/report.md\n"
        "  - attachment:202612/appendix.pdf\n"
        "  - docs/research/notes.md\n"
        "  - https://example.test/report.md\n"
        "  - invalid:bad\n"
        "links:\n"
        "  - ref: research:202612/report.md\n"
        "    relation: derives-from\n"
        "    description: authored link owns this row\n"
        "---\n",
        encoding="utf-8",
    )

    def canonicalize(value: str) -> str:
        if value.startswith(("research:", "attachment:")):
            return value
        raise ValueError("not a canonical artifact ref")

    monkeypatch.setattr(
        "sase.sdd.artifact_link_store.canonicalize_artifact_link_ref",
        canonicalize,
    )
    document = DerivableDocument(ref="plan:202612/legend.md", path=path)

    candidates = derive_plan_research(document)

    assert [(candidate.relation, candidate.target_ref) for candidate in candidates] == [
        ("derives-from", "attachment:202612/appendix.pdf")
    ]
    assert candidates[0].source_ref == document.ref
    assert candidates[0].description == (
        "derived from the plan's `research:` frontmatter field"
    )
