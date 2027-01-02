"""The list of standing tasks and their log as lines of styled text.

Every line fits into the given width. Paths lose their start and other text its
end, but IDs and commands always stay whole. Glyphs, words and colors come from
:mod:`sase.bead.run_presentation` and :mod:`sase.bead.standing`.
"""

from __future__ import annotations

import textwrap
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING, Any

from rich.cells import cell_len
from rich.text import Text

from sase.bead.run_presentation import (
    LOG_AGENT_STATES,
    LOG_RUN_STATES,
    count_label,
    log_agent_name,
    log_attempt_label,
    log_commit_label,
    log_counts_label,
    log_day_label,
    log_elapsed_label,
    log_evidence_label,
)
from sase.bead.standing import STANDING_STATE_STYLES
from sase.bead_time_presentation import bead_age_label
from sase.core import time as core_time

if TYPE_CHECKING:
    from sase.axe.standing_rows import StandingRow

type Wire = Mapping[str, Any]

_ID_STYLE = "bold blue"
_GAP = "  "
#: Wider lines are harder to follow than short ones.
MAX_WIDTH = 110
_MIN_TITLE = 24
_MIN_ITEM = 20
_MAX_EVIDENCE = 26
#: The least room beside the IDs of tasks for what a run works on and found.
_ROOM_FOR_TASKS = 50
_MAX_AGENT = 24
_MAX_AGENT_NARROW = 16
_NARROW = 100
_STATE_WORDS = {
    "set_aside": "set aside",
    "in_review": "in review",
    "not_due": "not due",
}
_PERIODS = {
    "newest": "NEWEST",
    "today": "TODAY",
    "yesterday": "YESTERDAY",
    "earlier_this_week": "EARLIER THIS WEEK",
}


# --- All tasks --------------------------------------------------------------------


def standing_list_lines(rows: Sequence[StandingRow], *, width: int) -> list[Text]:
    """Return one line per task, and a second one where there is a reason."""
    width = min(width, MAX_WIDTH)
    tasks = len({row.id for row in rows if row.id and row.state != "closed"})
    heading = Text(f"Standing tasks · {tasks} open", style="bold")
    if waiting := sum(bool(row.needs_you) for row in rows):
        heading.append(
            f" · {waiting} {'needs' if waiting == 1 else 'need'} you", "yellow"
        )
    if not rows:
        hint = "Give a job a standing key, and then run sase standing new."
        return [heading, Text(""), Text(f"  {hint}", style="dim")]
    states = [_row_state(row) for row in rows]
    titles = [_clean(row.title or row.job or "Bead store") for row in rows]
    state_width = _widest(state.plain for state in states)
    project_width = _widest(row.project for row in rows)
    id_width = _widest(row.id or "" for row in rows)
    marks_width = max(len(row.results) for row in rows)
    used = 2 + state_width + 2 + project_width + 2 + 2 + id_width
    room = width - used - (marks_width + 2 if marks_width else 0)
    if room < _MIN_TITLE:
        # The marks say the least that the log can't say, too.
        room, marks_width = width - used, 0
    title_width = max(min(room, _widest(titles)), 8)
    lines = [heading, Text("")]
    for row, state, title in zip(rows, states, titles, strict=True):
        line = Text("  ")
        line.append_text(_cell(state, state_width)).append(_GAP)
        line.append_text(_cell(Text(row.project, style="bold"), project_width))
        line.append(_GAP)
        line.append_text(_cell(Text(title), title_width)).append(_GAP)
        line.append_text(_cell(Text(row.id or "", style=_ID_STYLE), id_width))
        if marks_width:
            line.append(_GAP)
            for result in row.results:
                mark, _ = LOG_RUN_STATES[result["state"]]
                line.append(mark.glyph, style=mark.rich_color)
        line.rstrip()
        lines.append(line)
        lines.extend(_reason_lines(row.reason, row.needs_you, width, indent=6))
    lines += [Text(""), Text("  Runs: sase standing log [ID]", style="dim")]
    return lines


def _row_state(row: StandingRow) -> Text:
    check = row.last_check
    return _state_text(
        row.state,
        answer=check.answer if check else None,
        since=row.since,
        until=row.until,
        true_since=check.at if check else None,
    )


def _state_text(
    state: str,
    *,
    answer: str | None,
    since: str | None,
    until: str | None,
    true_since: str | None = None,
) -> Text:
    """Return the glyph and the words for the state of a task."""
    if state == "open" and answer == "not_due":
        state = "not_due"
    glyph, style = STANDING_STATE_STYLES[state]
    words = _STATE_WORDS.get(state, state)
    if state == "paused" and since:
        words += f" since {log_day_label(since)}"
    elif since and (age := bead_age_label(since)) and age != "now":
        words += f" {age}"
    if until:
        words += f" until {log_day_label(until)}"
    if state == "true" and true_since:
        words += f" · checked {_moment(true_since)}"
    return Text(f"{glyph} {words}", style=style)


def _reason_lines(
    reason: str | None, needs: Sequence[Wire], width: int, *, indent: int
) -> list[Text]:
    """Return why a task is in its state, and what a person can do about it."""
    told = [(need["reason"], need["command"]) for need in needs]
    if reason and reason not in {why for why, _ in told}:
        told.insert(0, (reason, ""))
    margin = " " * indent
    lines = []
    for why, command in told:
        text = _clean(why)
        if command and cell_len(f"{margin}{text} · {command}") <= width:
            lines.append(
                Text(f"{margin}{text} · ", style="dim").append(command, "default")
            )
            continue
        lines += [
            Text(f"{margin}{line}", style="dim")
            for line in textwrap.wrap(text, max(width - indent, 20), max_lines=3)
        ]
        if command:
            lines.append(Text(f"{margin}{command}"))
    return lines


# --- The log ----------------------------------------------------------------------


def standing_log_lines(
    log: Wire, *, width: int, before: str | None = None
) -> list[Text]:
    """Return the log of one task or of all, as the core answered it."""
    width = min(width, MAX_WIDTH)
    is_all = log["mode"] == "all"
    titles = {task["task_id"]: task["title"] for task in log["tasks"]}
    entries = [
        *({"type": "run", **run} for run in (*log["now"], *log["unsolved"])),
        *(entry for period in log["periods"] for entry in period["entries"]),
    ]
    table = _Table(entries, titles if is_all else None, width)
    lines = _all_heading(log) if is_all else _task_heading_lines(log["tasks"][0], width)
    for name, runs in (("NOW", log["now"]), ("UNSOLVED", log["unsolved"])):
        if runs:
            lines += [Text(""), Text(name, style="bold cyan")]
            for run in runs:
                lines += table.run(run)
    for period in log["periods"]:
        lines += [Text(""), _period_heading(period)]
        for entry in period["entries"]:
            lines += table.entry(entry, clock=period["kind"] in {"today", "yesterday"})
        if period["left_out"] and period["kind"] != "month":
            more = count_label(period["left_out"], "more run")
            lines.append(Text(f"  … {more}", style="dim"))
    if not (log["now"] or log["unsolved"] or log["periods"]):
        nothing = (
            "No run today or yesterday."
            if is_all
            else f"No run is older than {before}."
            if before
            else "No runs yet."
        )
        lines += [Text(""), Text(nothing)]
    return [*lines, *_footer(log, is_all)]


def _task_heading_lines(task: Wire, width: int) -> list[Text]:
    """Return what a task is doing now, in two lines or a few more."""
    title = Text(f"⟳ {_clean(task['title'])}", style="bold")
    task_id = Text(task["task_id"], style=_ID_STYLE)
    room = width - cell_len(task["task_id"]) - 2
    lines = [_cell(title, room).append(_GAP).append_text(task_id)]
    check = task["checked"]
    state = _state_text(
        task["state"],
        answer=check["answer"] if check else None,
        since=task["since"],
        until=task["until"],
    )
    facts = []
    if check and check["answer"] == "false":
        items = check["items"]
        facts.append(
            "the check still fails"
            if items == [task["project"]]
            else f"{count_label(len(items), 'item')} still found"
        )
    if today := task["today"]:
        started, limit = today["started"], today["per_day"]
        facts.append(
            f"{count_label(started, 'run')} today"
            if limit is None
            else f"{started} of {count_label(limit, 'run')} today"
        )
    facts.append(
        f"checked {_moment(check['at'])} on {_clean(check['machine'])}"
        if check
        else "no check known on this machine"
    )
    line = Text("  ").append_text(state)
    for fact in facts:
        if line.cell_len + cell_len(fact) + 3 > width:
            lines.append(line)
            line = Text(f"    {fact}")
        else:
            line.append(f" · {fact}")
    lines.append(line)
    return lines + _reason_lines(task["reason"], task["needs_you"], width, indent=4)


def _all_heading(log: Wire) -> list[Text]:
    tasks = count_label(len(log["tasks"]), "task")
    heading = Text("Standing log", style="bold")
    heading.append(f" · today and yesterday · {tasks}", "not bold")
    lines = [heading]
    if waiting := sum(bool(task["needs_you"]) for task in log["tasks"]):
        needs = f"{waiting} {'needs' if waiting == 1 else 'need'} you"
        lines.append(Text(f"  {needs}: sase standing", style="yellow"))
    for row in log["unavailable"]:
        glyph, style = STANDING_STATE_STYLES["unavailable"]
        name = " ".join(filter(None, (row["project"], row["task_id"])))
        lines.append(Text(f"  {glyph} {name}: {_clean(row['error'])}", style=style))
    return lines


def _footer(log: Wire, is_all: bool) -> list[Text]:
    if is_all:
        quiet = log["quiet_tasks"]
        said = (
            f"{count_label(quiet, 'task')} had no run since yesterday. "
            if quiet
            else ""
        )
        return [
            Text(""),
            Text(f"{said}One task's runs: sase standing log <ID>", style="dim"),
        ]
    if log["cursor"] is None:
        return []
    command = f"sase standing log {log['tasks'][0]['task_id']} -b {log['cursor']}"
    return [Text(""), Text(f"Older runs: {command}", style="dim")]


def _period_heading(period: Wire) -> Text:
    name = _PERIODS.get(period["kind"])
    if name is None:
        name = f"{date.fromisoformat(period['from']):%B %Y}".upper()
    heading = Text(name, style="bold cyan")
    if period["counts"]["runs"]:
        heading.append(f"  {log_counts_label(period['counts'])}", "not bold default")
    return heading


class _Table:
    """Puts the runs of one log into columns that line up in all its parts."""

    def __init__(
        self, entries: Sequence[Wire], titles: Mapping[str, str] | None, width: int
    ) -> None:
        self._titles = titles
        """The titles of the tasks, in a log across several."""
        self._width = width
        runs = [entry for entry in entries if entry["type"] == "run"]
        self._when = max([5, *(cell_len(_when(run["started_at"])) for run in runs)])
        self._state = max(
            [11, *(cell_len(LOG_RUN_STATES[run["state"]][1]) for run in runs)]
        )
        self._names_tasks = titles is not None
        self._id = _widest(self._id_of(entry).plain for entry in entries)
        room = width - self._margin - self._state - 2 - self._id - 2
        if self._names_tasks and room < _ROOM_FOR_TASKS:
            # What a run works on says more than the ID of its task.
            self._names_tasks = False
            self._id = _widest(self._id_of(entry).plain for entry in entries)
            room = width - self._margin - self._state - 2 - self._id - 2
        evidence = _widest(map(log_evidence_label, runs))
        self._evidence = min(evidence, _MAX_EVIDENCE, max(room - _MIN_ITEM - 2, 0))
        room -= self._evidence + 2 if self._evidence else 0
        wanted = _widest(f"{self._item(run)}{_marks(run)}" for run in runs)
        self._item_width = max(min(room, wanted), 8)
        agents = [
            _clean(log_agent_name(agent))
            for run in runs
            if run["detail"] == "full"
            for agent in run["agents"]
        ]
        self._agent = min(
            _widest(agents), _MAX_AGENT if width >= _NARROW else _MAX_AGENT_NARROW
        )

    @property
    def _margin(self) -> int:
        """Where the state starts, and every line below it."""
        return 2 + self._when + 2

    def entry(self, entry: Wire, *, clock: bool) -> list[Text]:
        if entry["type"] == "run":
            return self.run(entry, clock=clock)
        return self._event(entry, clock=clock)

    def run(self, run: Wire, *, clock: bool = False) -> list[Text]:
        mark, word = LOG_RUN_STATES[run["state"]]
        when = _time(run["started_at"]) if clock else _when(run["started_at"])
        line = Text(f"{mark.glyph} ", style=mark.rich_color)
        line.append(when.ljust(self._when), "default").append(_GAP)
        line.append(word.ljust(self._state)).append(_GAP)
        item_name = self._item(run)
        marks = _marks(run)
        if cell_len(f"{item_name}{marks}") > self._item_width:
            marks = _marks(run, short=True)
        name = _fit_path(item_name, self._item_width - cell_len(marks))
        item = Text(name).append(marks, "yellow")
        line.append_text(_cell(item, self._item_width))
        cause = run["cause"]
        said = _clean(cause["text"]) if cause else ""
        tail = log_evidence_label(run)
        room = self._width - line.cell_len - 2 - self._id - 2
        is_line = run["detail"] == "line"
        if is_line and said and cell_len(said) <= room:
            tail, said = said, ""
        self._finish(line, tail, self._id_of(run))
        if is_line:
            return [line, *([self._below(said, "yellow")] if said else [])]
        below, told = self._agent_lines(run)
        if said and said not in told:
            below.append(self._below(said, "yellow"))
        return [line, *below]

    def _agent_lines(self, run: Wire) -> tuple[list[Text], set[str]]:
        """Return a line per agent and wait, and the causes that they name."""
        lines: list[Text] = []
        told: set[str] = set()
        waits = [self._below(wait, "dim") for wait in run["waits_for"]]
        for agent in run["agents"]:
            if agent["state"] == "queued" and waits:
                # What it waits for names it already.
                continue
            line = Text(" " * self._margin)
            line.append_text(
                _cell(Text(_clean(log_agent_name(agent)), style="cyan"), self._agent)
            ).append(_GAP)
            facts = (
                agent["model"] or "",
                log_elapsed_label(agent["seconds"]),
                f"{agent['tries']} tries" if agent["tries"] > 1 else "",
            )
            line.append(" ".join(filter(None, facts)).ljust(11), "dim").append(_GAP)
            if commit := log_commit_label(agent):
                line.append(commit.ljust(7), "yellow").append(_GAP)
            cause = agent["cause"]
            below = None
            if cause:
                text = _clean(cause["text"])
                detail = _clean(cause["detail"] or "")
                told.add(text)
                reason = Text(text, style="yellow")
                if detail and detail not in text:
                    reason.append(f" · {detail}", "dim")
                if line.cell_len + cell_len(text) <= self._width:
                    line.append_text(reason)
                else:
                    # A cause must not be cut off, so it gets its own line.
                    line.append(LOG_AGENT_STATES[agent["state"]][1], "yellow")
                    below = Text(" " * self._margin).append_text(reason)
            else:
                mark, word = LOG_AGENT_STATES[agent["state"]]
                done = agent["state"] == "done"
                said = _clean(agent["summary"] or "") if done else ""
                line.append(said or word, "default" if said else mark.rich_color)
            for row in (line, below):
                if row is not None:
                    row.truncate(self._width, overflow="ellipsis")
                    lines.append(row)
        return lines + waits, told

    def _event(self, entry: Wire, *, clock: bool) -> list[Text]:
        """Return what a pause, a resume or a set-aside says."""
        kind = entry["type"]
        if kind == "pause":
            (glyph, style), word = STANDING_STATE_STYLES["paused"], "paused"
            said = _clean(entry["reason"])
            if entry["automatic"]:
                said = f"by SASE: {said}"
        elif kind == "resume":
            glyph, style, word = "▸", "green", "resumed"
            said = "" if entry["was_paused"] else "Counts misses from here on"
        else:
            (glyph, style), word = STANDING_STATE_STYLES["set_aside"], "set aside"
            items = ", ".join(map(_clean, entry["items"]))
            said = f"until {log_day_label(entry['until'])}: {items}"
        when = _time(entry["at"]) if clock else _when(entry["at"])
        line = Text(f"{glyph} ", style=style)
        line.append(when.ljust(self._when), "default").append(_GAP)
        line.append(word.ljust(self._state)).append(_GAP)
        self._finish(line, said, self._id_of(entry), gap="")
        return [line]

    def _finish(self, line: Text, tail: str, run_id: Text, *, gap: str = _GAP) -> None:
        """Add *tail* in the room that is left, and the ID at the right edge."""
        room = self._width - line.cell_len - len(gap) - self._id - 2
        line.append(gap)
        line.append_text(_cell(Text(tail, style="default"), max(room, 0)))
        line.append(_GAP).append_text(run_id)
        line.rstrip()

    def _below(self, text: str, style: str) -> Text:
        line = Text(" " * self._margin).append(_clean(text), style)
        line.truncate(self._width, overflow="ellipsis")
        return line

    def _item(self, run: Wire) -> str:
        """Return what *run* works on."""
        items = run["items"]
        if run["agents_finished_only"] or not items:
            title = (self._titles or {}).get(run["task_id"], run["title"])
            return _clean(title)
        more = f" + {len(items) - 1} more" if len(items) > 1 else ""
        return f"{_clean(items[0]['item'])}{more}"

    def _id_of(self, entry: Wire) -> Text:
        """Return the ID of a run, after that of its task if there are several."""
        run_id = entry.get("run_id")
        ids = [entry["task_id"]] if self._names_tasks else []
        if run_id:
            ids.append(run_id)
        elif self._titles is not None:
            ids = [entry["task_id"]]
        return Text(" → ").join(Text(name, style=_ID_STYLE) for name in ids)


def _marks(run: Wire, *, short: bool = False) -> str:
    reviewed = run["reviewed"] and not short
    marks = [log_attempt_label(run), "reviewed" if reviewed else ""]
    said = " · ".join(filter(None, marks))
    return f"  {said}" if said else ""


def _time(value: str) -> str:
    moment = core_time.parse_local(value)
    return f"{moment:%H:%M}" if moment else ""


def _when(value: str) -> str:
    """Return the time of a moment of today, and the day of any other one."""
    moment = core_time.parse_local(value)
    if moment is None:
        return ""
    is_today = core_time.to_local(moment).date() == core_time.local_now().date()
    return _time(value) if is_today else log_day_label(value)


def _moment(value: str) -> str:
    """Return a time, after its day unless that is today."""
    when = _when(value)
    return when if ":" in when else f"{when} {_time(value)}".strip()


def _fit_path(text: str, width: int) -> str:
    """Shorten *text* from its start, so that the file name stays."""
    if cell_len(text) <= width:
        return text
    if "/" not in text:
        return _shorten(text, width)
    parts = text.split("/")
    for start in range(1, len(parts)):
        shorter = f"…/{'/'.join(parts[start:])}"
        if cell_len(shorter) <= width:
            return shorter
    return f"…{parts[-1][-max(width - 1, 1) :]}"


def _shorten(text: str, width: int) -> str:
    return text if cell_len(text) <= width else f"{text[: max(width - 1, 0)]}…"


def _cell(text: Text, width: int) -> Text:
    """Return *text* in exactly *width* cells."""
    text.truncate(width, overflow="ellipsis", pad=True)
    return text


def _clean(text: str) -> str:
    """Return *text* as one line that can't restyle the terminal."""
    line = " ".join(str(text).split())
    return "".join(char for char in line if char.isprintable())


def _widest(texts: Iterable[str]) -> int:
    return max(map(cell_len, texts), default=0)


__all__ = ["standing_list_lines", "standing_log_lines"]
