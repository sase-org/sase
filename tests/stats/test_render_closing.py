"""Status and runtime lines, and the marks on totals they explain."""

from __future__ import annotations

from dataclasses import replace

import pytest
from rich.console import Group
from rich.text import Text

from sase.stats.project.models import ProjectStatsFreshness, ProjectStatsTiming
from sase.stats.project.view import ProjectStatsView
from sase.stats.render import render_project_stats, render_project_stats_markdown
from sase.stats.render.closing import closing_lines, render_closing
from tests.stats._project_render_fixtures import (
    all_projects_view,
    empty_range_view,
    one_project_view,
    render_context,
    repo_edge_view,
    with_freshness,
)
from tests.stats.test_render_project import _assert_golden, _export

_TIMING = ProjectStatsTiming.from_offsets(setup_end=2.6, check_end=3.7, total=8.4)
_UNCHECKED = ProjectStatsTiming.from_offsets(setup_end=2.6, check_end=None, total=7.3)


def _lines(view: ProjectStatsView, *, unicode: bool = True) -> list[str]:
    return closing_lines(view, None, render_context(width=120, unicode=unicode))


def _full_report(
    view: ProjectStatsView,
    group_by: str,
    timing: ProjectStatsTiming,
    *,
    width: int,
    unicode: bool = True,
) -> str:
    ctx = render_context(width=width, unicode=unicode)
    report = render_project_stats(view, group_by, ctx)  # type: ignore[arg-type]
    return _export(Group(report, Text(), render_closing(view, timing, ctx)), ctx)


def _partial(view: ProjectStatsView, **kwargs: str) -> ProjectStatsView:
    return with_freshness(view, "partial", failed={"sase-core": "timed out"}, **kwargs)  # type: ignore[arg-type]


def test_closing_goldens() -> None:
    confirmed = with_freshness(
        all_projects_view(), "confirmed", updated=("sase", "bob-cli")
    )
    skipped = with_freshness(one_project_view(), "skipped", mode="skip")
    cases = [
        ("closing_confirmed_120.txt", confirmed, "project", _TIMING, 120, True),
        (
            "closing_partial_120.txt",
            _partial(one_project_view()),
            "repo",
            _TIMING,
            120,
            True,
        ),
        (
            "closing_partial_60.txt",
            _partial(all_projects_view()),
            "project",
            _TIMING,
            60,
            True,
        ),
        (
            "closing_offline_ascii_120.txt",
            with_freshness(all_projects_view(), "offline"),
            "repo",
            _TIMING,
            120,
            False,
        ),
        ("closing_no_fetch_120.txt", skipped, "model", _UNCHECKED, 120, True),
    ]
    for name, view, group_by, timing, width, unicode in cases:
        _assert_golden(
            name, _full_report(view, group_by, timing, width=width, unicode=unicode)
        )


def test_closing_markdown_golden() -> None:
    markdown = render_project_stats_markdown(
        _partial(one_project_view()),
        "model",
        command_line="sase stats project -p sase -f markdown",
        versions={"sase": "test", "sase_core": "test"},
        ctx=render_context(width=120),
        timing=_TIMING,
    )
    _assert_golden("closing_partial.md", markdown)
    assert markdown.endswith("Took 8.4s · setup 2.6s · check 1.1s · measure 4.7s\n")


def test_confirmed_names_at_most_three_updated_repos() -> None:
    view = one_project_view()
    names = tuple(check.repo_id.partition(":")[2] for check in view.repo_checks)
    assert len(names) > 4

    [line] = _lines(with_freshness(view, "confirmed", updated=names[:5]))
    assert line == (
        f"✓ Commits match origin · {len(names)} repos checked"
        f" · new commits in {', '.join(names[:3])}, +2 more"
    )
    [plain] = _lines(with_freshness(view, "confirmed"), unicode=False)
    assert plain == f"OK Commits match origin · {len(names)} repos checked"


def test_several_failures_are_counted_and_named_with_reasons() -> None:
    failed = {
        "sase": "access denied",
        "sase-core": "fetch failed",
        "sase-nvim": "check failed",
        "sase-listen": "no default branch",
    }
    [line] = _lines(with_freshness(one_project_view(), "partial", failed=failed))

    assert line.startswith("⚠ Commit counts may be low · 4 repos not checked: ")
    assert "sase (access denied)" in line
    assert line.count("(") == 3
    assert "+1 more · last checked 2 h ago" in line


@pytest.mark.parametrize(
    ("reason", "mode", "hinted"),
    [
        ("timed out", "check", True),
        ("timed out", "fetch", False),
        ("fetch timed out", "check", False),
        ("access denied", "check", False),
    ],
)
def test_hint_appears_only_when_waiting_longer_can_help(
    reason: str, mode: str, hinted: bool
) -> None:
    view = with_freshness(
        one_project_view(), "partial", mode=mode, failed={"sase": reason}
    )

    assert ("Run again, or use -F to wait longer" in _lines(view)) is hinted


def test_ages_are_dropped_when_no_repo_was_ever_dated() -> None:
    view = with_freshness(one_project_view(), "skipped", mode="skip")
    assert view.freshness is not None
    undated = tuple(replace(row, last_checked_at=None) for row in view.freshness.repos)
    view = replace(view, freshness=replace(view.freshness, repos=undated))

    assert _lines(view) == ["Not checked (-N) · counts come from local copies"]


def test_displayed_age_is_the_oldest_of_the_repos_described() -> None:
    view = with_freshness(one_project_view(), "offline")
    assert view.freshness is not None
    first, *rest = view.freshness.repos
    assert first.last_checked_at is not None
    old = replace(first, last_checked_at=first.last_checked_at - 7 * 3600)
    view = replace(view, freshness=replace(view.freshness, repos=(old, *rest)))

    expected = "⚠ Offline · counts come from local copies, last checked 9 h ago"
    assert _lines(view) == [expected]


def test_report_without_any_origin_says_so() -> None:
    view = replace(
        one_project_view(), freshness=ProjectStatsFreshness("confirmed", "check")
    )

    assert _lines(view) == ["✓ No repos to check against origin"]


@pytest.mark.parametrize(
    ("offsets", "line"),
    [
        ((2.64, 3.68, 8.41), "Took 8.4s · setup 2.6s · check 1.1s · measure 4.7s"),
        ((2.6, 7.9, 12.6), "Took 12.6s · setup 2.6s · check 5.3s · measure 4.7s"),
        ((0.04, 0.05, 0.14), "Took 0.1s · setup 0.0s · check 0.0s · measure 0.1s"),
        ((2.6, None, 7.3), "Took 7.3s · setup 2.6s · measure 4.7s"),
        ((2.0, 5.0, 95.0), "Took 1m35s · setup 2.0s · check 3.0s · measure 1m30s"),
    ],
)
def test_runtime_line(offsets: tuple[float, float | None, float], line: str) -> None:
    setup, check, total = offsets
    timing = ProjectStatsTiming.from_offsets(
        setup_end=setup, check_end=check, total=total
    )

    ctx = render_context(width=120)
    assert closing_lines(one_project_view(), timing, ctx) == [line]


def test_printed_parts_always_add_up() -> None:
    for step in range(400):
        setup = step * 0.0377
        check = setup + step * 0.0191
        total = check + step * 0.0533
        timing = ProjectStatsTiming.from_offsets(
            setup_end=setup, check_end=check, total=total
        )
        parts = timing.setup_tenths + (timing.check_tenths or 0) + timing.measure_tenths
        assert parts == timing.total_tenths == round(total * 10)


def test_narrow_terminal_shortens_the_runtime_but_not_the_status() -> None:
    ctx = render_context(width=79)
    text = _export(render_closing(_partial(one_project_view()), _TIMING, ctx), ctx)

    assert "sase-core not checked (timed out)" in text
    assert text.splitlines()[-1].strip() == "Took 8.4s"


@pytest.mark.parametrize("group_by", ["project", "repo", "model"])
def test_partial_marks_only_totals_that_include_the_repo(group_by: str) -> None:
    ctx = render_context(width=120)
    marked = _export(
        render_project_stats(_partial(all_projects_view()), group_by, ctx),  # type: ignore[arg-type]
        ctx,
    )
    plain = _export(render_project_stats(all_projects_view(), group_by, ctx), ctx)  # type: ignore[arg-type]

    assert "≥501 commits" in marked
    assert "≥" not in plain
    # Headline, plus: project and total rows, project and repo rows, or the total.
    assert marked.count("≥") == {"project": 3, "repo": 3, "model": 2}[group_by]
    assert not [
        line for line in marked.splitlines() if "bob-cli" in line and "≥" in line
    ]


@pytest.mark.parametrize("group_by", ["project", "repo", "model"])
def test_markdown_marks_the_same_totals(group_by: str) -> None:
    markdown = render_project_stats_markdown(
        _partial(all_projects_view()),
        group_by,  # type: ignore[arg-type]
        command_line="sase stats project",
        versions={},
        ctx=render_context(width=120),
    )

    assert markdown.count("≥") == {"project": 3, "repo": 3, "model": 2}[group_by]


def test_card_marks_hidden_and_quiet_repos_and_stacked_cards() -> None:
    ctx = render_context(width=120)
    hidden = with_freshness(
        repo_edge_view(), "partial", failed={"widgets-extra": "fetch failed"}
    )
    text = _export(render_project_stats(hidden, "model", ctx), ctx)
    assert "+4 more repos" in text
    assert "≥21" in text

    quiet = with_freshness(empty_range_view(), "partial", failed={"sase": "timed out"})
    text = _export(render_project_stats(quiet, "model", ctx), ctx)
    assert "no commits in range: sase (≥0), " in text

    narrow = render_context(width=50)
    text = _export(
        render_project_stats(_partial(all_projects_view()), "project", narrow), narrow
    )
    assert "│ ≥412 commits" in text


def test_partial_history_mark_has_an_ascii_fallback() -> None:
    ctx = render_context(width=120, unicode=False)
    text = _export(render_project_stats(repo_edge_view(), "repo", ctx), ctx)

    assert "≥" not in text
    assert text.count(">=32") == 2


def test_view_without_a_check_dates_its_local_copies() -> None:
    ctx = render_context(width=120)
    view = one_project_view()
    source = "Commits: code repos' default branches, by commit time"

    dated = _export(render_project_stats(view, "model", ctx), ctx)
    assert f"{source} · local copies, last checked 2 h ago" in dated
    undated = replace(view, repo_checks=())
    text = _export(render_project_stats(undated, "model", ctx), ctx)
    assert f"{source} · local copies\n" in text.replace(" \n", "\n").replace("  ", "")
    checked = with_freshness(view, "confirmed")
    text = _export(render_project_stats(checked, "model", ctx), ctx)
    assert "local copies" not in text
