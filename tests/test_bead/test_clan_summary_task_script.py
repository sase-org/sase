"""Tests for the task-card clan summary script."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from rich.cells import cell_len
from rich.text import Text

from sase.ace.tui.widgets.prompt_panel._agent_clan_summary_text import (
    clan_summary_markup_text,
)
from sase.bead.config import load_config
from sase.bead.model import (
    BeadNote,
    BeadNoteAttachment,
    Issue,
    IssueType,
    PhaseSize,
    TaskPlusOneEvidence,
)
from sase.bead.project import BeadProject
from sase.scripts import sase_clan_summary_task as card
from tests.ace.tui._bead_section_fixtures import (
    INSTRUCTIONS,
    REDO_TITLE,
    WORKER_RULES,
    bob_issue,
    install_bob_task_type,
)

OWNER = "owner@example.com"
PAGE_URL = "https://github.com/acme/demo--beads/blob/main/pages/bob-cli-120/README.md"
SASE_BLOCK = "#research_swarm(plan=true)::\nCompare `[the]` options."
DIGEST = "ab" * 32


@pytest.fixture(autouse=True)
def _bob_task_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install_bob_task_type(monkeypatch)


def _issue(**kwargs: object) -> Issue:
    issue = bob_issue(**kwargs)  # type: ignore[arg-type]
    issue.owner = OWNER
    issue.task_type_fields["sase_block"] = SASE_BLOCK
    return issue


def _note(number: int, text: str, **kwargs: object) -> BeadNote:
    values: dict[str, object] = {
        "id": f"note-{number}",
        "timestamp": f"2026-07-0{number}T15:00:00Z",
        "author": OWNER,
        "text": text,
    }
    values.update(kwargs)
    return BeadNote(**values)  # type: ignore[arg-type]


def _attachment(name: str, **kwargs: object) -> BeadNoteAttachment:
    values: dict[str, object] = {
        "name": name,
        "sha256": DIGEST,
        "size_bytes": 2048,
        "mime_type": "image/png",
        "image": (640, 480),
        "visibility": "public",
    }
    values.update(kwargs)
    return BeadNoteAttachment(**values)  # type: ignore[arg-type]


def _report(number: int, note: str, **kwargs: object) -> TaskPlusOneEvidence:
    return TaskPlusOneEvidence(
        timestamp=f"2026-07-0{number}T15:00:00Z",
        reporter=f"agent-{number}",
        note=note,
        **kwargs,  # type: ignore[arg-type]
    )


def _markup(issue: Issue, *, page_url: str | None = PAGE_URL) -> str:
    return card._render_task_summary(issue, tribe="research", page_url=page_url)


def _lines(issue: Issue, *, page_url: str | None = PAGE_URL) -> list[str]:
    parsed = clan_summary_markup_text(_markup(issue, page_url=page_url))
    return parsed.plain.split("\n")


def _assert_fits(markup: str) -> Text:
    """Check the byte budget, valid markup, and the wrap width; return the text."""
    assert len(markup.encode("utf-8")) < 30 * 1024
    parsed = Text.from_markup(markup)
    for line in parsed.plain.split("\n"):
        assert cell_len(line) <= 76 or line.lstrip().startswith("Page: ")
    return parsed


def test_redo_card_shows_every_part_in_order() -> None:
    issue = _issue()
    issue.notes = [
        _note(
            1,
            "Attachments mirrored from the Bob task.\n\n@attachment:image-1.png",
            attachments=(_attachment("image-1.png"),),
        )
    ]

    parsed = _assert_fits(_markup(issue))
    lines = parsed.plain.split("\n")

    assert lines[:4] == [
        "◆ RESEARCH TASK bob-cli-120",
        REDO_TITLE,
        "",
        " large   ◈ bob   ⧖ 2026-07-03",
    ]
    order = [lines.index(label) for label in ("BOB TASK", "FEEDBACK", "NOTES · 1")]
    assert order == sorted(order)
    # The section repeats the title, which the card already shows.
    assert lines[order[0] + 1].startswith("│ Task: bob.md#^no-clean-chore-type-expand")
    assert parsed.plain.count(REDO_TITLE) == 1
    assert "│   1.1. [ ] Keep `feat` and `fix` leads working" in parsed.plain
    assert "│ lead_types: [clean, chore]" in lines
    assert "│ The alias is still there. Drop it completely." in lines
    for heading in ("The Goal:", "what's next, once this lands?:"):
        start = parsed.plain.index(f"│ {heading}\n") + len("│ ")
        assert any(
            span.start <= start < span.end and str(span.style) == "bold"
            for span in parsed.spans
        )
    assert lines[order[2] + 1 :] == [
        "#1 2026-07-01",
        "   Attachments mirrored from the Bob task.",
        "   🌐 image-1.png · 640×480 · 2 KiB",
        "",
        "      Swarm: #research_swarm(plan=true)::",
        "             Compare `[the]` options.",
        "Description: 4 lines of worker rules, on the bead page",
        f"       Page: {PAGE_URL}",
    ]
    assert WORKER_RULES.split("\n")[0] not in parsed.plain
    links = [span for span in parsed.spans if str(span.style) == f"link {PAGE_URL}"]
    assert [parsed.plain[span.start : span.end] for span in links] == [PAGE_URL]


def test_bob_task_without_feedback_or_page_names_the_bead() -> None:
    issue = _issue(fields={"bob_task": "Only the request."})

    lines = _lines(issue, page_url=None)

    assert "FEEDBACK" not in lines
    assert "│ Only the request." in lines
    assert lines[-1] == "Description: 4 lines of worker rules, in bead bob-cli-120"
    assert not any("Page" in line for line in lines)


def test_followable_section_comes_after_the_quoted_ones() -> None:
    parsed = _assert_fits(_markup(_issue(instructions=INSTRUCTIONS)))
    lines = parsed.plain.split("\n")

    order = [lines.index(label) for label in ("BOB TASK", "FEEDBACK", "INSTRUCTIONS")]
    assert order == sorted(order)
    shown = lines[order[2] + 1 :]
    assert shown[: shown.index("")] == [
        f"│ {line}".rstrip() for line in INSTRUCTIONS.split("\n")
    ]
    heading = parsed.plain.index("From sase_bob:")
    assert any(
        span.start <= heading < span.end and "bold" in str(span.style)
        for span in parsed.spans
    )


@pytest.mark.parametrize("fields", [{}, {"bob_task": " \n"}])
def test_task_without_sections_shows_its_description_once(
    fields: dict[str, str],
) -> None:
    lines = _lines(_issue(fields=fields))

    assert lines.count("DESCRIPTION") == 1
    assert sum("Never edit vault files" in line for line in lines) == 1
    assert not any(line.startswith("Description:") for line in lines)
    assert "Swarm: #research_swarm(plan=true)::" in lines


def test_uninstalled_type_shows_raw_fields_even_below_a_long_description() -> None:
    issue = _issue(
        task_type="gone",
        description="\n".join(f"rule {number}" for number in range(100)),
        fields={"request": "Water the plants."},
    )

    lines = _lines(issue)

    assert "│ rule 59" in lines
    assert "│ rule 60" not in lines
    assert "+40 more lines, on the bead page" in lines
    assert "GONE FIELDS" in lines
    assert "│ - **request:** Water the plants." in lines
    # The raw fields already hold the block, so the footer does not repeat it.
    assert sum("#research_swarm" in line for line in lines) == 1
    assert not any("Swarm: " in line for line in lines)


def test_uninstalled_type_keeps_the_swarm_line_when_the_fields_are_cut() -> None:
    issue = _issue(task_type="gone", fields={"request": "\n".join("abc" * 40)})

    lines = _lines(issue)

    assert "      Swarm: #research_swarm(plan=true)::".lstrip() in [
        line.lstrip() for line in lines
    ]


def test_absent_facts_leave_no_empty_chips_or_labels() -> None:
    issue = Issue(id="demo-1", title="Bare task", issue_type=IssueType.TASK)

    markup = card._render_task_summary(issue, tribe="", page_url=None)

    assert Text.from_markup(markup).plain == "◆ TASK demo-1\nBare task"


def test_notes_keep_their_numbers_and_name_only_other_authors() -> None:
    issue = _issue()
    issue.notes = [_note(number, f"note {number}") for number in range(1, 5)]
    issue.notes[2] = replace(issue.notes[2], author="research.lead")
    issue.notes[3] = replace(
        issue.notes[3], text="\n".join(f"line {number}" for number in range(9))
    )

    lines = _lines(issue)
    notes = lines[lines.index("NOTES · 4") + 1 :]

    assert notes[: notes.index("")] == [
        "#2 2026-07-02",
        "   note 2",
        "#3 2026-07-03 · research.lead",
        "   note 3",
        "#4 2026-07-04",
        *(f"   line {number}" for number in range(6)),
        "   +3 more lines, on the bead page",
        "+1 earlier note, on the bead page",
    ]


def test_attachments_show_audience_and_size_but_never_digests_or_paths() -> None:
    issue = _issue()
    issue.notes = [
        _note(
            1,
            "See @attachment:notes.txt and @attachment:gone.png first.",
            attachments=(
                _attachment("notes.txt", visibility=None, image=None),
                _attachment("private.png", visibility="private"),
                _attachment("x" * 90 + ".png", image=None),
                _attachment("fourth.png"),
            ),
        )
    ]

    markup = _markup(issue)
    lines = _assert_fits(markup).plain.split("\n")
    start = lines.index("#1 2026-07-01")

    assert lines[start + 1 : start + 4] == [
        "   See [notes.txt] and [gone.png] first.",
        "   🔒 notes.txt · 2 KiB",
        "   🔒 private.png · 640×480 · 2 KiB",
    ]
    assert lines[start + 4].startswith("   🌐 xxx")
    assert lines[start + 4].endswith("… · 2 KiB")
    assert lines[start + 5] == "   +1 more attachment, on the bead page"
    assert DIGEST[:8] not in markup
    assert "/.sase/" not in markup
    assert "@attachment:" not in markup


def test_reports_are_counted_and_the_newest_three_are_shortened() -> None:
    issue = _issue()
    issue.plus_one_evidence = [
        _report(number, f"seen {number}") for number in range(1, 5)
    ]
    issue.plus_one_evidence[3] = _report(
        4,
        "\n".join(f"line {number}" for number in range(8)),
        attachments=(_attachment("log.txt", image=None),),
    )

    lines = _lines(issue)
    reports = lines[lines.index("+1 EVIDENCE · 4") + 1 :]

    assert " large   ◈ bob   +4   ⧖ 2026-07-03" in lines
    assert reports[: reports.index("")] == [
        "+1 agent-2 · 2026-07-02",
        "   seen 2",
        "+1 agent-3 · 2026-07-03",
        "   seen 3",
        "+1 agent-4 · 2026-07-04",
        "   line 0",
        "   line 1",
        "   line 2",
        "   +5 more lines, on the bead page",
        "   🌐 log.txt · 2 KiB",
        "+1 earlier report, on the bead page",
    ]


def test_long_request_and_swarm_blocks_count_their_hidden_lines() -> None:
    issue = _issue(
        fields={"bob_task": "\n".join(f"step {number}" for number in range(75))}
    )
    issue.task_type_fields["sase_block"] = "\n".join(
        f"option {number}" for number in range(20)
    )

    lines = _lines(issue)

    assert "│ step 59" in lines and "│ step 60" not in lines
    assert "+15 more lines, on the bead page" in lines
    assert "             option 7" in lines
    assert "             +12 more lines, on the bead page" in lines


def test_a_shrinking_budget_drops_optional_parts_then_cuts_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    issue = _issue()
    issue.notes = [_note(1, "a note")]
    issue.plus_one_evidence = [_report(1, "a report")]
    full = len(_markup(issue).encode("utf-8"))
    # In the order the card gives them up; the request goes last.
    parts = {
        "Description": "Description: 4 lines",
        "Swarm": "Swarm: #research_swarm",
        "+1 evidence": "+1 EVIDENCE",
        "notes": "NOTES · 1",
        "request": "│ - Drop the alias from the docs",
    }
    dropped_counts: list[int] = []

    for budget in range(full + 1, 0, -10):
        monkeypatch.setattr(card, "_SUMMARY_MAX_UTF8_BYTES", budget)
        markup = _markup(issue)
        assert len(markup.encode("utf-8")) < budget
        plain = Text.from_markup(markup).plain
        assert f"\n{REDO_TITLE}\n" in plain
        assert plain.endswith(f"Page: {PAGE_URL}")
        dropped = [name for name, label in parts.items() if label not in plain]
        assert dropped == list(parts)[: len(dropped)]
        dropped_counts.append(len(dropped))
        if "request" in dropped:
            break

    assert dropped_counts == sorted(dropped_counts)
    assert {0, 4, 5} <= set(dropped_counts)
    assert "+1 more line, on the bead page" in plain
    assert (
        "… Description, Swarm, +1 evidence and notes omitted to fit the summary size;"
        in " ".join(plain.split())
    )


@pytest.mark.parametrize("page_url", [PAGE_URL, None])
@pytest.mark.parametrize(
    ("title", "request_lines"),
    [
        ("界" * 40_000, 1),
        ("Short title", 0),
        ("界 " * 9_000, 200),
        ("e" + "\u0301" * 20_000, 3),
    ],
    ids=["title", "many-sections", "both", "zero-width"],
)
def test_oversized_text_is_shortened_at_complete_lines(
    title: str,
    request_lines: int,
    page_url: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    issue = _issue(title=title, fields={"bob_task": "請求\n" * request_lines})
    issue.notes = [_note(1, "a note")]
    if not request_lines:
        from sase.bead.section_presentation import BeadSectionSummary

        sections = tuple(
            BeadSectionSummary(f"Part {number}", ("界" * 37,) * 60, "#D7AFFF")
            for number in range(8)
        )
        monkeypatch.setattr(card, "resolve_bead_sections", lambda _issue: sections)

    markup = _markup(issue, page_url=page_url)
    parsed = _assert_fits(markup)

    assert parsed.plain.startswith("◆ RESEARCH TASK bob-cli-120\n")
    assert " ◈ bob " in parsed.plain
    where = "on the bead page" if page_url else "in bead bob-cli-120"
    assert where in " ".join(parsed.plain.split())
    assert " omitted to fit the summary size" in " ".join(parsed.plain.split())
    if request_lines:
        assert "│ 請求" in parsed.plain
    else:
        assert parsed.plain.count("PART ") == 8
    links = [
        parsed.plain[span.start : span.end]
        for span in parsed.spans
        if str(span.style).startswith("link ")
    ]
    assert links == ([PAGE_URL] if page_url else [])


def test_hostile_text_reaches_the_panel_unchanged() -> None:
    hostile = "[bold] [[x]] ]]) [@file:x] :bug: \\[y] trailing \\"
    issue = _issue(title=f"Fix {hostile}", fields={"bob_task": f"Do {hostile}"})
    issue.task_type_fields["sase_block"] = f"#go:: {hostile}"
    issue.notes = [_note(1, f"Saw {hostile}")]

    parsed = clan_summary_markup_text(_markup(issue))
    lines = parsed.plain.split("\n")

    assert f"Fix {hostile}" in lines
    assert f"│ Do {hostile}" in lines
    assert f"   Saw {hostile}" in lines
    assert f"      Swarm: #go:: {hostile}" in lines


def _create_task(project_dir: Path, title: str) -> str:
    with BeadProject(project_dir) as project:
        return project.create(
            title,
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.SMALL,
            task_type_fields={"bob_task": f"{title}\nThe request."},
        ).id


@pytest.mark.parametrize("ambient", [None, "other"])
def test_the_argument_beats_an_absent_or_conflicting_environment_bead(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ambient: str | None,
) -> None:
    wanted = _create_task(project_dir, "Wanted task")
    if ambient is None:
        monkeypatch.delenv("SASE_BEAD_ID", raising=False)
    else:
        monkeypatch.setenv("SASE_BEAD_ID", _create_task(project_dir, "Other task"))
    monkeypatch.setenv("SASE_CLAN_TRIBE", "research")

    assert card.main([wanted]) == 0

    captured = capsys.readouterr()
    lines = Text.from_markup(captured.out).plain.split("\n")
    assert lines[:2] == [f"◆ RESEARCH TASK {wanted}", "Wanted task"]
    assert "│ The request." in lines
    assert captured.err == ""


def test_the_environment_bead_is_used_without_an_argument(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = _create_task(project_dir, "Ambient task")
    monkeypatch.setenv("SASE_BEAD_ID", task_id)
    monkeypatch.delenv("SASE_CLAN_TRIBE", raising=False)

    assert card.main([]) == 0

    assert Text.from_markup(capsys.readouterr().out).plain.startswith(
        f"◆ TASK {task_id}\nAmbient task\n"
    )


def test_a_missing_bead_is_found_after_one_refresh(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    prefix = load_config(project_dir / "sdd/beads")["issue_prefix"]
    refreshes: list[str] = []
    monkeypatch.setattr(card, "bead_refresh_mode", lambda: "background")
    monkeypatch.setattr(
        card,
        "refresh_current_bead_store",
        lambda: refreshes.append(_create_task(project_dir, "Fresh task")),
    )

    assert card.main([f"{prefix}-1"]) == 0

    assert "Fresh task" in Text.from_markup(capsys.readouterr().out).plain
    assert refreshes == [f"{prefix}-1"]


@pytest.mark.parametrize("problem", ["missing", "not-a-task", "no-id"])
def test_unusable_beads_print_a_fallback_without_refreshing(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    problem: str,
) -> None:
    def unexpected_refresh() -> None:
        raise AssertionError("nothing here may refresh the store")

    monkeypatch.setattr(card, "bead_refresh_mode", lambda: "off")
    monkeypatch.setattr(card, "refresh_current_bead_store", unexpected_refresh)
    monkeypatch.setattr(
        card,
        "resolve_bead_page_url_from_cwd",
        lambda bead_id: PAGE_URL if bead_id else None,
    )
    monkeypatch.setenv("SASE_CLAN_TRIBE", "research")
    monkeypatch.delenv("SASE_BEAD_ID", raising=False)
    bead_id = "gone-1"
    if problem == "not-a-task":
        monkeypatch.setattr(card, "bead_refresh_mode", lambda: "background")
        with BeadProject(project_dir) as project:
            bead_id = project.create("A plan", IssueType.PLAN).id

    assert card.main([] if problem == "no-id" else [bead_id]) == 0

    captured = capsys.readouterr()
    plain = Text.from_markup(captured.out).plain
    if problem == "no-id":
        assert plain == "◆ RESEARCH TASK ?\n"
    else:
        assert plain == f"◆ RESEARCH TASK {bead_id}\n\nPage: {PAGE_URL}\n"
    assert "Unable to load task clan summary" in captured.err
    assert "Traceback (most recent call last):" in captured.err


def test_the_script_never_loads_the_tui() -> None:
    probe = (
        "import sys, sase.scripts.sase_clan_summary_task\n"
        "print([name for name in sys.modules "
        "if name.split('.')[0] == 'textual' or name.startswith('sase.ace.tui')])"
    )

    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )

    assert result.stdout.strip() == "[]"


def test_console_entry_point_is_registered() -> None:
    import tomllib

    pyproject = Path(__file__).parents[2] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]

    assert scripts["sase_clan_summary_task"] == (
        "sase.scripts.sase_clan_summary_task:main"
    )
