"""The Standing section of the Beads pane: its rows, folds, keys and filters."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from sase.ace.query_profile import compiled_profile_for_builtin_pane
from sase.ace.testing import AcePage
from sase.ace.tui.actions.agents._bead_note import can_add_bead_note
from sase.ace.tui.actions.clipboard._artifact_reference_resolution import (
    reference_items_for_targets,
)
from sase.ace.tui.relations.link_subject import ref_for_target
from sase.ace.tui.widgets.artifacts import beads_delivery
from sase.ace.tui.widgets.artifacts.beads_data import BeadsSnapshot
from sase.ace.tui.widgets.artifacts.beads_data_models import (
    StandingFacts,
)
from sase.ace.tui.widgets.artifacts.beads_filtering import without_implied_agents
from sase.ace.tui.widgets.artifacts.beads_list import build_bead_options
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.beads_rendering import build_beads_status
from sase.ace.tui.widgets.artifacts.beads_standing import (
    run_notes,
    run_row_text,
)
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.ace.tui.widgets.artifacts.query_rows import build_beads_query_index
from sase.bead.model import Status
from sase.core.query_profile_corpus_facade import evaluate_artifact_query_many
from tests.ace.tui._artifacts_beads_helpers import pinned_clock, snapshot  # noqa: F401
from tests.ace.tui._standing_task_helpers import (
    run_issue,
    standing_snapshot,
)

pytestmark = pytest.mark.usefixtures("pinned_clock")

S1 = ("alpha", "alpha-s1")


def _rows(
    value: BeadsSnapshot,
    *,
    expanded: set[tuple[str, str]] | None = None,
    matched: set[str] | None = None,
) -> list[str]:
    options, _rows = build_bead_options(
        value,
        project_scope="alpha",
        loading=False,
        expanded_epics=expanded or set(),
        matched_option_ids=None if matched is None else frozenset(matched),
    )
    return [str(option.prompt) for option in options]


def _lines_with(rows: list[str], token: str) -> list[str]:
    return [row for row in rows if token in row]


def _section(rows: list[str], name: str) -> list[str]:
    """Return the rows of one section, without its heading."""
    start = next(i for i, row in enumerate(rows) if row.startswith(f"── {name} "))
    rest = rows[start + 1 :]
    end = next((i for i, row in enumerate(rest) if row.startswith("── ")), len(rest))
    return rest[:end]


def test_the_section_comes_first_and_shows_what_needs_you_first(tmp_path: Path) -> None:
    rows = _rows(standing_snapshot(tmp_path))

    assert rows[0].startswith("── Standing (4) · 2 need you ─")
    assert _section(rows, "Standing") == [
        "▸ ⟳ alpha-s2 The daily release keeps landing\n"
        "    ‖ paused since Jul 6  3 misses in a row",
        "▸ ⟳ alpha-s4 Every page has a description\n"
        "    ⊘ set aside until Jul 13  ◐◐  SASE crashed in both tries",
        "▸ ⟳ alpha-s1 Python files stay within 700 lines\n    ● running 1d  ✓✓◐✓✓◐✓✓◐●",
        "▸ ⟳ alpha-s3 Docs match the code\n    ✓ true · checked Jul 6 09:46",
    ]
    # They are in neither the rows nor the count of the ordinary tasks.
    assert any(row.startswith("── Tasks (2) ") for row in rows)
    assert not _lines_with(_section(rows, "Tasks"), "alpha-s")


def test_without_standing_tasks_there_is_no_section(tmp_path: Path) -> None:
    rows = _rows(snapshot(tmp_path))
    assert rows[0].startswith("── Tasks (2)") and not _lines_with(rows, "Standing")


def test_the_status_counts_standing_tasks_apart(tmp_path: Path) -> None:
    value = standing_snapshot(tmp_path)
    assert "4 standing  ·  2 tasks" in build_beads_status(
        value, loading=False, load_error=None
    )
    assert "standing" not in build_beads_status(
        snapshot(tmp_path), loading=False, load_error=None
    )


def test_unfolding_shows_the_newest_runs_and_counts_the_rest(tmp_path: Path) -> None:
    value = standing_snapshot(tmp_path)
    rows = _rows(value, expanded={S1, ("alpha", "alpha-s2")})
    runs = _lines_with(rows, "alpha-s1r")

    assert len(runs) == 20
    assert runs[0].startswith("  ▸ ● alpha-s1r22  running")
    assert "file_22.py · 737 lines" in runs[0]
    assert (
        "◐ alpha-s1r21  missed" in runs[1] and "file_21.py · 737 → 739 lines" in runs[1]
    )
    assert (
        "✓ alpha-s1r20  fixed" in runs[2] and "file_20.py · 737 lines → ok" in runs[2]
    )
    assert "    … 3 older runs" in rows and "    No runs yet" in rows

    # Newer requests must not push the run that is going on out of sight.
    requests = [
        replace(run_issue("alpha-s1", number), status=Status.READY)
        for number in range(30, 52)
    ]
    group = replace(
        value.standing[S1], runs=(*reversed(requests), run_issue("alpha-s1", 22))
    )
    crowded = replace(value, standing={**value.standing, S1: group})
    runs = _lines_with(_rows(crowded, expanded={S1}), "alpha-s1r")
    assert len(runs) == 21 and "alpha-s1r22" in runs[-1]


def test_a_run_unfolds_to_its_agents_and_says_why_it_was_not_fixed(
    tmp_path: Path,
) -> None:
    value = standing_snapshot(tmp_path)
    opened = {S1, *(("alpha", f"alpha-s1r{number}") for number in (22, 21, 20))}
    rows = _section(_rows(value, expanded=opened), "Standing")
    assert rows[3:9] == [
        "  ▾ ● alpha-s1r22  running 1d  file_22.py · 737 lines",
        "      ● split-22  opus 25m  working",
        "  ▾ ◐ alpha-s1r21  missed · Jul 6  file_21.py · 737 → 739 lines",
        "      ✗ split-21  opus 35s  SASE crashed before the agent replied",
        "  ▾ ✓ alpha-s1r20  fixed · Jul 6  file_20.py · 737 lines → ok",
        "      ✓ split-20  opus 1h51m  19a7254  split file_20.py by topic",
    ]


def _run_notes(**logged: Any) -> list[str]:
    run = run_issue("alpha-s1", 1)
    entry = {"state": "waiting", "agents": [], "cause": None, "waits_for": [], **logged}
    return run_notes(run, StandingFacts(runs={run.id: entry}))


def test_a_run_without_agents_says_what_is_known() -> None:
    assert _run_notes() == ["No agents known"]
    assert _run_notes(waits_for=["split waits for a slot"]) == [
        "split waits for a slot"
    ]
    cause = {"kind": "no_agent", "text": "No agent started", "detail": None}
    assert _run_notes(cause=cause) == ["No agent started"]
    # Only the newest runs are read with their agents.
    assert run_notes(run_issue("alpha-s1", 1), StandingFacts()) == [
        "Its agents: sase bead show alpha-s1r1"
    ]


def test_a_run_without_items_shows_its_title_and_never_says_ok() -> None:
    """The item of such a run is the directory key of the project."""
    run = run_issue("alpha-s1", 1, verdict="fixed")
    logged = {
        "title": "Docs match the code in Alpha",
        "state": "fixed",
        "items": [{"item": "Alpha", "before": "", "after": None, "gone": True}],
        "agents_finished_only": True,
    }
    facts = StandingFacts(runs={run.id: logged})
    row = run_row_text(run, facts, expanded=False, triage=False).plain
    assert row.endswith("  Docs match the code in Alpha · agents finished")

    several = {**logged, "agents_finished_only": False}
    several["items"] = [{**logged["items"][0], "item": f"a/{n}.py"} for n in "xyz"]
    facts = StandingFacts(runs={run.id: several})
    row = run_row_text(run, facts, expanded=False, triage=False).plain
    assert row.endswith("  x.py + 2 more · 3 of 3 ok")


def test_the_log_decides_the_state_of_a_run(tmp_path: Path) -> None:
    value = standing_snapshot(tmp_path)
    group = value.standing[S1]
    run_id = "alpha-s1r22"
    logged = {**group.facts.runs[run_id], "state": "waiting"}
    facts = replace(group.facts, runs={**group.facts.runs, run_id: logged})
    waiting = replace(
        value, standing={**value.standing, S1: replace(group, facts=facts)}
    )
    [row] = _lines_with(_rows(waiting, expanded={S1}), f"{run_id} ")
    assert "◌ alpha-s1r22  waiting" in row


def test_a_filter_keeps_the_history_of_a_matching_task(tmp_path: Path) -> None:
    value = standing_snapshot(tmp_path)

    # The default filter hides closed beads. The history is still there to unfold.
    rows = _rows(value, expanded={S1}, matched={"task:alpha-s1", "task:alpha-s1r22"})
    assert rows[0].startswith("── Standing (1/4) ─")
    assert len(_lines_with(rows, "alpha-s1r")) == 20

    # A run that matches alone brings its task along and is the only one shown.
    rows = _rows(value, matched={"task:alpha-s1r1"})
    assert _lines_with(rows, "alpha-s1 ")[0].startswith("▾ ⟳ alpha-s1")
    assert len(_lines_with(rows, "alpha-s1r")) == 1

    # So does an agent, with its run unfolded.
    rows = _rows(value, matched={"agent:alpha-s1r20:split-20"})
    assert [row.split("\n")[0] for row in _section(rows, "Standing")] == [
        "▾ ⟳ alpha-s1 Python files stay within 700 lines",
        "  ▾ ✓ alpha-s1r20  fixed · Jul 6  file_20.py · 737 lines → ok",
        "      ✓ split-20  opus 1h51m  19a7254  split file_20.py by topic",
    ]

    rows = _rows(value, matched={"task:alpha-open"})
    assert rows[0].startswith("── Standing (0/4) ─")
    assert rows[1] == "  No matching standing tasks"


def _found(value: BeadsSnapshot, query: str) -> list[str]:
    """Return the option IDs that *query* leaves, as the pane does."""
    filter_index, query_index = build_beads_query_index(
        value,
        pane_id="beads",
        generation=1,
        profile=compiled_profile_for_builtin_pane("beads"),
    )
    found = set(evaluate_artifact_query_many(query, query_index).matched_row_ids)
    return [
        record.option_id
        for record in without_implied_agents(
            [record for record in filter_index if record.option_id in found]
        )
    ]


def test_a_query_finds_an_agent_apart_from_its_run(tmp_path: Path) -> None:
    value = standing_snapshot(tmp_path)

    assert _found(value, "split-20") == ["agent:alpha-s1r20:split-20"]
    assert _found(value, "file_20.py split-20") == ["agent:alpha-s1r20:split-20"]
    # A run that is found itself stays folded, whatever its agents say.
    assert _found(value, "alpha-s1r20") == ["task:alpha-s1r20"]
    assert not _found(value, "split-20 -file_20.py")
    # Standing tasks come first, in the order of the section, so a limit keeps them.
    assert _found(value, "-status:closed")[:5] == [
        "task:alpha-s2",
        "task:alpha-s4",
        "task:alpha-s1",
        "task:alpha-s3",
        "task:alpha-ready",
    ]


async def test_folding_and_links_in_the_live_pane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    value = replace(standing_snapshot(tmp_path), project=None)
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_pane.load_beads_snapshot",
        lambda _project, **_kwargs: value,
    )
    monkeypatch.setattr(beads_delivery, "_load_standing", lambda *_args: None)

    def target(bead_id: str) -> ArtifactEntryTarget:
        return ArtifactEntryTarget("beads", ("alpha", "task", bead_id))

    async with AcePage(initial_tab="patches") as page:
        await page.press(page.artifacts_digit("beads"))
        pane = page.query_one_widget("#artifacts-beads-pane", ArtifactsBeadsPane)
        await page.wait_for(lambda _state: pane.snapshot is value)
        assert pane.select_entry_target(target("alpha-s1"))
        assert not pane.select_entry_target(target("alpha-s1r21"))

        await page.press("l")
        assert pane.select_entry_target(target("alpha-s1r21"))
        await page.press("l")
        agent = ArtifactEntryTarget(
            "beads", ("alpha", "agent", "alpha-s1r21", "split-21")
        )
        assert pane.select_entry_target(agent)
        assert pane.conditional_footer_entries() == (
            ("beads_view_selected", "go to agent"),
        )

        # Enter goes to the agent, and no bead action takes it for its run.
        followed = Mock()
        monkeypatch.setattr(page.app, "_follow_agent_ref_to_agents_tab", followed)
        await page.press("enter")
        name, origin = followed.call_args.args
        assert name == "split-21" and origin.origin == agent
        assert ref_for_target(agent) == "agent:split-21"
        assert page.app._selected_bead() is None
        assert not can_add_bead_note(page.app)
        [copied] = reference_items_for_targets("beads", pane, (agent,))
        assert copied.kind_label == "agent" and copied.label == "split-21"

        # Each h folds one level, and lands on what it folded.
        for folded in ("alpha-s1r21", "alpha-s1"):
            await page.press("h")
            assert pane.selected_entry_target() == target(folded)
        assert not pane.select_entry_target(target("alpha-s1r21"))

        # A link to a folded run, or the way back to an agent, opens the folds.
        pane.request_entry_target(target("alpha-s1r20"))
        assert pane.selected_entry_target() == target("alpha-s1r20")
        await page.press("h")
        pane.request_entry_target(agent)
        assert pane.selected_entry_target() == agent
