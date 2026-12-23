"""A failed built-in summary script must not replace a saved clan summary."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.text import Text

from sase.axe.clan_summary_script import (
    CLAN_HAS_SUMMARY_ENV,
    resolve_clan_summary_script,
)
from sase.core.agent_clan_record import (
    clan_attribute_update,
    clan_records_dir,
    record_clan_attributes,
)
from sase.scripts import (
    sase_clan_summary_epic,
    sase_clan_summary_plan,
    sase_clan_summary_task,
)
from tests._clan_summary_persistence_helpers import write_script

CLAN = "research.gone-1"
GENERATION = "20260601120000"

_SCRIPTS: dict[str, tuple[Callable[[], int], str]] = {
    "epic": (sase_clan_summary_epic.main, f"EPIC {CLAN}"),
    "plan": (lambda: sase_clan_summary_plan.main(["gone.md"]), "PLAN gone.md"),
    "task": (
        lambda: sase_clan_summary_task.main(["gone-1"]),
        "◆ RESEARCH TASK gone-1",
    ),
}


@pytest.fixture(autouse=True)
def _failing_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run in an empty directory, where no script can load its source."""

    def fail(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("the bead store is unreadable")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_CLAN_NAME", CLAN)
    monkeypatch.setenv("SASE_CLAN_GENERATION", GENERATION)
    monkeypatch.setenv("SASE_CLAN_TRIBE", "research")
    for name in (CLAN_HAS_SUMMARY_ENV, "SASE_EPIC_PLAN_REF", "SASE_BEAD_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sase_clan_summary_epic, "get_read_view", fail)
    monkeypatch.setattr(sase_clan_summary_task, "get_read_view", fail)
    monkeypatch.setattr(
        sase_clan_summary_task, "resolve_bead_page_url_from_cwd", lambda _bead_id: None
    )


def _save_summary(text: str | None, *, generation: str = GENERATION) -> None:
    outcome = record_clan_attributes(
        {
            "clan": CLAN,
            "generation": generation,
            "summary": clan_attribute_update(text, "script", source_identity="test"),
        },
        strict=True,
    )
    assert outcome is not None and outcome["changed"] is True


@pytest.mark.parametrize("script", sorted(_SCRIPTS))
@pytest.mark.parametrize(
    "saved", ["nothing", "other-generation", "tribe-only", "corrupt-record"]
)
def test_first_failure_prints_the_fallback(
    script: str, saved: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if saved == "other-generation":
        _save_summary("an older card", generation="20250101000000")
    elif saved == "tribe-only":
        record_clan_attributes(
            {
                "clan": CLAN,
                "generation": GENERATION,
                "tribe": clan_attribute_update("research", "declared"),
            },
            strict=True,
        )
    elif saved == "corrupt-record":
        _save_summary("soon unreadable")
        [record] = clan_records_dir().glob("*.json")
        record.write_text("{", encoding="utf-8")
    run, fallback = _SCRIPTS[script]

    assert run() == 0

    captured = capsys.readouterr()
    assert Text.from_markup(captured.out).plain == f"{fallback}\n"
    assert "Unable to load" in captured.err


@pytest.mark.parametrize("script", sorted(_SCRIPTS))
@pytest.mark.parametrize("evidence", ["record", "caller"])
def test_failure_with_saved_text_prints_nothing_and_fails(
    script: str,
    evidence: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if evidence == "record":
        _save_summary("the good card")
    else:
        monkeypatch.setenv(CLAN_HAS_SUMMARY_ENV, "1")

    assert _SCRIPTS[script][0]() == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Unable to load" in captured.err
    assert "Keeping the clan summary that is already saved." in captured.err


@pytest.mark.parametrize(
    ("saved_summary", "expected"),
    [(None, None), ("", None), (" \n", None), ("the good card", "1")],
    ids=["none", "empty", "blank", "text"],
)
def test_runner_sets_the_hint_only_for_text_it_keeps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    saved_summary: str | None,
    expected: str | None,
) -> None:
    write_script(
        tmp_path / "probe",
        "import json, os\n"
        "print(json.dumps([os.environ.get('SASE_CLAN_HAS_SUMMARY'), "
        "'the good card' in str(os.environ)]))",
    )
    monkeypatch.setenv(CLAN_HAS_SUMMARY_ENV, "1")

    output = resolve_clan_summary_script(
        "./probe",
        workspace_dir=str(tmp_path),
        clan_name=CLAN,
        clan_generation=GENERATION,
        clan_tribe=None,
        environment=dict(os.environ),
        saved_summary=saved_summary,
    )

    assert output is not None
    assert json.loads(output) == [expected, False]
