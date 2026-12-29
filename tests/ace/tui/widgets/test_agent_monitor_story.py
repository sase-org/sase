"""The monitor story: what it is, why it runs, what is next, and honest gaps."""

from __future__ import annotations

from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from rich.console import Console, Group
from rich.text import Text

from sase.ace.tui.models._session_turn_detail import (
    TURN_DETAIL_UNAVAILABLE,
    TurnDetail,
    retain_turn_details,
    turn_detail_requests,
)
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.fold_scale import AGENT_FOLD_SCALE, AGENT_SESSION_FOLD_SCALE
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.util.renderable_digest import (
    renderable_cheap_token,
    renderable_content_digest,
)
from sase.ace.tui.widgets.prompt_panel._agent_monitor_section import (
    build_monitor_phase,
    build_monitor_section,
    monitor_phase_text,
)
from sase.ace.tui.widgets.prompt_panel._agent_monitor_story import build_monitor_story
from sase.monitor.unwrapped_log import format_unwrapped_log_line
from tests.ace.tui.widgets._agent_display_helpers import FakePromptPanel, plain_of
from tests.ace.tui.widgets.test_agent_prompt_panel_monitor import (
    _agent_session_with_monitor,
    _monitor_agent,
)

_COMMAND = (
    'until ssh -o BatchMode=yes -o ConnectTimeout=15 athena "test -f '
    '/mnt/hercules/backup/home/hourly/backup.txt"; do\n'
    "  sleep 60\n"
    "done\n"
    "ls -l /mnt/hercules/backup/home/hourly/backup.txt\n"
    "echo ready\n"
)
_NEXT_ACTION = "Continue approved plan plan:202612/quiet_hourly_backup_overlap.md\n" + (
    "\n".join(f"{step}. Verify step {step}" for step in range(1, 30))
)


@pytest.fixture(autouse=True)
def _pinned_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.core.time.local_now", lambda: datetime(2026, 8, 12, 9, 7, 53)
    )


def _backup_wait(**overrides: Any) -> Agent:
    """Return the running wait from the screenshot that prompted this panel."""
    values: dict[str, Any] = {
        "monitor_label": "athena hourly backup",
        "monitor_start_status": "WAITING BACKUP",
        "monitor_stop_status": "BACKUP DONE",
        "monitor_command": _COMMAND,
        "monitor_reason": (
            "Wait for athena's first scheduled hourly backup after the root-cron "
            "install to finish"
        ),
        "monitor_next_action": _NEXT_ACTION,
        "monitor_next_model": "opus@high",
        "monitor_timeout_seconds": 10800.0,
        "monitor_idle_timeout_seconds": 0.0,
    }
    return _monitor_agent(**(values | overrides))


def _lines(parts: list[object], *, width: int = 82) -> list[str]:
    stream = StringIO()
    console = Console(file=stream, width=width, color_system=None)
    console.print(Group(*parts), end="")  # type: ignore[arg-type]
    return stream.getvalue().splitlines()


def test_preview_answers_the_five_questions_in_order() -> None:
    assert _lines(build_monitor_phase(_backup_wait())) == [
        "─── ⚙ MONITOR TURN ─── 09:00:00 ──────────────────",
        "",
        "  athena hourly backup  ● WAITING BACKUP",
        "",
        "  Why      Wait for athena's first scheduled hourly backup after the root-cron",
        "           install to finish",
        "  Now      Running for 7m53s · gives up after 3h, at 12:00",
        "  Then     Planned follow-up on opus@high",
        "           Continue approved plan plan:202612/quiet_hourly_backup_overlap.md",
        "           1. Verify step 1",
        "           2. Verify step 2",
        "           +27 more lines (zz to show)",
        '  Command  until ssh -o BatchMode=yes -o ConnectTimeout=15 athena "test -f',
        '           /mnt/hercules/backup/home/hourly/backup.txt"; do',
        "             sleep 60",
        "           done",
        "           +2 more lines (zz to show)",
        "  Output   No output yet.",
        "  Id       m123ab · sase monitor show m123ab --follow",
    ]


@pytest.mark.parametrize("width", [40, 62, 110])
@pytest.mark.parametrize("level", [FoldLevel.COLLAPSED, FoldLevel.EXPANDED])
def test_values_wrap_in_their_own_column(width: int, level: FoldLevel) -> None:
    parts = build_monitor_phase(_backup_wait(), panel_level=level)
    lines = _lines(parts[1:], width=width)

    assert all(cell_len(line) <= width for line in lines)
    labels = ("Why", "Now", "Then", "Command", "Output", "Id")
    for line in lines[2 : lines.index("  Details") if "  Details" in lines else None]:
        if line:
            assert line[:11].split() == [] or line[:11].strip() in labels, line


def test_narrow_panels_stack_labels_over_their_values() -> None:
    lines = _lines(build_monitor_phase(_backup_wait())[1:2], width=18)

    assert "  Why" in lines
    assert all(cell_len(line) <= 18 for line in lines)
    assert "    Wait for" in lines


@pytest.mark.parametrize(
    ("scale", "level", "full"),
    [
        (AGENT_FOLD_SCALE, FoldLevel.COLLAPSED, False),
        (AGENT_FOLD_SCALE, FoldLevel.EXPANDED, True),
        (AGENT_FOLD_SCALE, FoldLevel.FULLY_EXPANDED, True),
        # The same level is a session's resting position.
        (AGENT_SESSION_FOLD_SCALE, FoldLevel.EXPANDED, False),
        (AGENT_SESSION_FOLD_SCALE, FoldLevel.FULLY_EXPANDED, True),
    ],
)
def test_only_the_first_position_of_a_scale_previews(
    scale: tuple[FoldLevel, ...], level: FoldLevel, full: bool
) -> None:
    lines = _lines(
        build_monitor_section(_backup_wait(), panel_level=level, scale=scale)
    )

    assert ("           29. Verify step 29" in lines) is full
    assert ("           echo ready" in lines) is full
    assert ("  Details" in lines) is full
    assert any("(zz to show)" in line for line in lines) is not full


def test_session_reply_follows_the_monitor_section_override(tmp_path: Path) -> None:
    root = _agent_session_with_monitor(tmp_path)
    for overrides, shown in (
        ({}, False),
        ({"monitor": FoldLevel.FULLY_EXPANDED}, True),
    ):
        panel = FakePromptPanel()
        panel._update_agent_session_display(
            root,
            Text(),
            None,
            panel_level=FoldLevel.EXPANDED,
            section_fold_overrides=overrides,
        )
        assert ("  Details" in plain_of(panel.captured[-1])) is shown


def test_limit_turns_amber_near_the_end_and_dates_a_later_day() -> None:
    def now_style(agent: Agent) -> tuple[str, str]:
        logical = build_monitor_story(agent, expanded=False).logical_text
        start = logical.plain.index("Running for")
        [style] = {str(span.style) for span in logical.spans if span.start == start}
        return logical.plain[start:].split("\n", 1)[0], style

    calm, calm_style = now_style(_backup_wait(monitor_timeout_seconds=600.0))
    near, near_style = now_style(_backup_wait(monitor_timeout_seconds=590.0))
    late, _ = now_style(_backup_wait(monitor_timeout_seconds=86400.0))

    assert calm.endswith("after 10m, at 09:10")
    assert near.endswith("after 9m50s, at 09:09")
    assert calm_style != near_style
    assert late.endswith("after 1d, at Aug 13 09:00")


def test_unknown_start_leaves_out_elapsed_and_deadline() -> None:
    agent = _backup_wait(run_start_time=None)

    assert "  Now      Running · gives up after 3h\n" in plain_of(
        build_monitor_story(agent, expanded=False)
    )


@pytest.mark.parametrize(
    ("overrides", "headline", "has_command_row"),
    [
        ({"monitor_label": "just"}, "  just check-full  ● TESTING", False),
        ({"monitor_label": None}, "  just check-full  ● TESTING", False),
        ({"monitor_label": "lint gate"}, "  lint gate  ● TESTING", True),
        (
            {"monitor_label": None, "monitor_command": "set -e\njust check"},
            "  set -e …  ● TESTING",
            True,
        ),
        (
            {"monitor_label": None, "monitor_command": None},
            "  alpha--mon  ● TESTING",
            False,
        ),
        (
            {"monitor_label": None, "monitor_command": None, "agent_name": None},
            "  m123ab  ● TESTING",
            False,
        ),
    ],
)
def test_headline_names_the_monitor(
    overrides: dict[str, Any], headline: str, has_command_row: bool
) -> None:
    lines = _lines(build_monitor_phase(_monitor_agent(**overrides)))

    assert lines[2] == headline
    assert any(line.startswith("  Command") for line in lines) is has_command_row


def test_a_label_that_does_not_fit_moves_its_status_below() -> None:
    agent = _backup_wait(monitor_label="athena first hourly backup after install")

    lines = _lines(build_monitor_phase(agent)[1:2], width=36)

    assert lines[:4] == [
        "  athena first hourly backup after",
        "  install",
        "  ● WAITING BACKUP",
        "",
    ]


def test_long_one_line_script_keeps_the_status_visible() -> None:
    script = "python -c 'print(1)' && " * 20 + "true"
    agent = _monitor_agent(monitor_label=None, monitor_command=script)

    lines = _lines(build_monitor_phase(agent), width=62)

    assert lines[2].endswith("…  ● TESTING")
    assert cell_len(lines[2]) == 62
    # The headline cut the command short, so its own row stays.
    assert any(line.startswith("  Command  python") for line in lines)


@pytest.mark.parametrize(
    ("overrides", "status", "progress", "then"),
    [
        (
            {"monitor_state": "staged"},
            "○ TESTING",
            "Now      Waiting to start.",
            "Planned follow-up on the inherited model",
        ),
        (
            {"monitor_state": "held"},
            "‖ NOT ADOPTED",
            "Now      Never ran. The handoff needs re-adoption.",
            "On hold until the handoff is adopted",
        ),
        (
            {"monitor_state": "completed", "monitor_followup_agent": "alpha--2"},
            "✓ TESTED",
            "Result   Finished in 12m (limit 45m)",
            "Continued by alpha--2",
        ),
        (
            {
                "monitor_state": "timeout",
                "monitor_followup_outcome": "not-launchable",
                "monitor_followup_error": "workspace missing",
            },
            "⧖ TESTED",
            "Result   Timed out after 12m",
            "Needs attention: workspace missing",
        ),
        (
            {"monitor_state": "stopped", "monitor_followup_outcome": "suppressed"},
            "⊘ TESTED",
            "Result   Stopped by request after 12m",
            "No follow-up started",
        ),
        (
            {"monitor_state": "lost", "monitor_followup_agent": "alpha--2"},
            "⚠ TESTED",
            "Result   Lost after 12m. The result is unknown.",
            "Continued by alpha--2",
        ),
        (
            {"monitor_state": "completed", "monitor_settling": True},
            "✓ TESTED",
            "Result   Finished in 12m (limit 45m)",
            "Deciding what happens next",
        ),
        (
            {"monitor_state": "paused"},
            "TESTING",
            "Now      Reported state: paused",
            "Planned follow-up on the inherited model",
        ),
    ],
)
def test_every_state_reads_as_sentences(
    overrides: dict[str, Any], status: str, progress: str, then: str
) -> None:
    agent = _monitor_agent(stop_time=datetime(2026, 8, 12, 9, 12, 0), **overrides)

    text = "\n".join(_lines(build_monitor_phase(agent)))

    assert f"  just check  {status}\n" in text
    assert f"  {progress}\n" in text
    assert f"  Then     {then}" in text


def _compact(**overrides: Any) -> Agent:
    """Return the backup wait as the list projection leaves it."""
    values: dict[str, Any] = {
        "record_shape": "list",
        "index_record_dir": "/tmp/demo/artifacts/mon",
        "monitor_command": None,
        "monitor_cwd": None,
        "monitor_reason": None,
        "monitor_next_action": None,
        "monitor_next_model": None,
        "monitor_timeout_seconds": None,
        "monitor_idle_timeout_seconds": None,
    }
    return _backup_wait(**(values | overrides))


def test_absent_detail_is_never_reported_as_not_recorded() -> None:
    loading = _lines(build_monitor_phase(_compact()))
    assert loading[2] == "  athena hourly backup  ● WAITING BACKUP"
    assert "  Now      Running for 7m53s" in loading
    assert "           Loading details…" in loading

    unavailable = _lines(build_monitor_phase(_compact(index_record_dir=None)))
    assert "           Details unavailable here" in unavailable
    assert unavailable[-1].startswith("  Id")

    for lines in (loading, unavailable):
        text = "\n".join(lines)
        for label in ("  Why", "  Then", "  Command", "No follow-up", "No reason"):
            assert label not in text


def test_remote_rows_show_supplied_facts_without_local_lookups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_lookup(_agent: Agent) -> str:
        raise AssertionError("a remote monitor has no local log")

    monkeypatch.setattr(Agent, "get_live_reply_content", no_lookup)
    agent = _backup_wait(
        fleet_origin_alias="apollo", monitor_reason=None, monitor_next_action=None
    )

    text = "\n".join(_lines(build_monitor_phase(agent)))

    assert "  athena hourly backup  ● WAITING BACKUP\n" in text
    assert "  Command  until ssh" in text
    assert "           Details are on apollo\n" in text
    assert "  Output   Output is on apollo" in text
    assert "  Then" not in text
    assert "  Why" not in text
    assert "sase monitor show" not in text


def test_session_panel_answers_from_retained_detail(tmp_path: Path) -> None:
    """Rebuild the screenshot: a selected session whose monitor row is compact."""
    root = _agent_session_with_monitor(tmp_path)
    monitor = _compact(status="WAITING BACKUP")
    root.followup_agents = [monitor]
    root.runtime_children = [monitor]
    monitor.agent_session_container = root
    source = _backup_wait()

    def shown() -> str:
        panel = FakePromptPanel()
        panel.update_display(root)
        return plain_of(panel.captured[-1])

    before = shown()
    assert "Loading details…" in before
    assert "No follow-up" not in before
    # The turn lane already has a name.
    assert "⚙ athena hourly backup" in before

    [request] = turn_detail_requests(root)
    names = (
        "monitor_command",
        "monitor_reason",
        "monitor_next_action",
        "monitor_next_model",
        "monitor_timeout_seconds",
    )
    detail = TurnDetail(tuple((name, getattr(source, name)) for name in names))
    assert retain_turn_details(root, [(request, detail)])
    after = shown()

    assert "Loading details…" not in after
    assert "Why      Wait for athena's first scheduled hourly backup" in after
    assert "gives up after 3h, at 12:00" in after
    assert "Planned follow-up on opus@high" in after
    assert "↳ Wait for athena's first" in after
    assert monitor.monitor_reason is None


def test_wrapper_notice_is_detail_and_never_output(tmp_path: Path) -> None:
    notice = format_unwrapped_log_line("no verify profile")
    log = tmp_path / "live_reply.md"

    def text(output: str, *, state: str, level: FoldLevel) -> str:
        log.write_text(output, encoding="utf-8")
        agent = _monitor_agent(artifacts_dir=str(tmp_path), monitor_state=state)
        return "\n".join(_lines(build_monitor_phase(agent, panel_level=level)))

    running = text(notice, state="running", level=FoldLevel.COLLAPSED)
    assert "  Output   No output yet." in running
    assert "running unwrapped" not in running
    settled = text(notice, state="completed", level=FoldLevel.EXPANDED)
    assert "  Output   No output.\n" in settled
    assert "  Wrapper:      sase: running unwrapped (no verify profile)\n" in settled

    real = text(
        f"{notice}first line\n{notice}", state="completed", level=FoldLevel.COLLAPSED
    )
    assert "  Output\nfirst line\n" in real
    assert real.count("running unwrapped") == 1


@pytest.mark.parametrize("key", [renderable_cheap_token, renderable_content_digest])
def test_render_keys_see_folds_and_late_text(key: Any) -> None:
    long_action = "x" * 4000
    agent = _monitor_agent(monitor_next_action=long_action + " end")

    def story(shown: Agent, *, expanded: bool = False) -> object:
        return key(build_monitor_story(shown, expanded=expanded))

    assert story(agent) == story(agent)
    assert story(agent) != story(agent, expanded=True)
    changed = _monitor_agent(monitor_next_action=long_action + " END")
    assert story(agent) != story(changed)


def test_fold_state_alone_changes_both_render_keys() -> None:
    """A repaint must not depend on the fold changing the source text."""
    story = build_monitor_story(_compact(), expanded=False)
    expanded = build_monitor_story(_compact(), expanded=True)

    assert story.plain == expanded.plain
    assert renderable_cheap_token(story) != renderable_cheap_token(expanded)
    assert renderable_content_digest(story) != renderable_content_digest(expanded)


def test_hint_text_is_complete_and_numbers_paths_down_the_page(tmp_path: Path) -> None:
    (tmp_path / "live_reply.md").write_text("wrote out.txt\n", encoding="utf-8")
    seen: list[str] = []

    def annotate(content: str | Text) -> Text:
        text = content if isinstance(content, Text) else Text(content)
        seen.append(text.plain)
        return Text(f"[{len(seen)}] ").append_text(text)

    agent = _backup_wait(artifacts_dir=str(tmp_path))
    text = monitor_phase_text(agent, annotate=annotate).plain

    assert [value.split()[0] for value in seen] == ["Continue", "until", "wrote"]
    assert text.index("[1] ") < text.index("[2] ") < text.index("[3] ")
    assert "29. Verify step 29" in text
    assert "  Details\n" in text
    assert "(zz to show)" not in text
    assert text.endswith("  Id       m123ab · sase monitor show m123ab --follow\n")


def test_hint_documents_refresh_when_detail_arrives(tmp_path: Path) -> None:
    from sase.ace.tui.widgets.prompt_panel._agent_display_hint_cache import (
        agent_hint_render_cache_key,
    )

    root = _agent_session_with_monitor(tmp_path)
    monitor = _compact()
    root.followup_agents = [monitor]
    root.runtime_children = [monitor]
    panel = FakePromptPanel()
    [request] = turn_detail_requests(root)
    keys = [agent_hint_render_cache_key(panel, root)]
    for detail in (
        TURN_DETAIL_UNAVAILABLE,
        TurnDetail((("monitor_reason", "one"),)),
        TurnDetail((("monitor_reason", "two"),)),
    ):
        assert retain_turn_details(root, [(request, detail)])
        keys.append(agent_hint_render_cache_key(panel, root))

    assert len({key.agent_state_digest for key in keys}) == len(keys)
