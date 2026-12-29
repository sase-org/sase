"""Render only the display-safe parts of the reboot protocol."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from rich.text import Text

from sase.reboot.operation_models import Outcome, Question, RebootResult, Stage, Step
from sase.reboot.presentation import (
    GROUP_LABELS,
    format_question_body,
    format_remaining,
    question_labels,
)
from sase.reboot.preview import preview_exceptions
from sase.reboot.preview_models import PreviewRow, RebootPreview


def _keys(*items: tuple[str, str]) -> Text:
    text = Text()
    for key, label in items:
        if text:
            text.append("    ")
        text.append(key, "bold cyan")
        text.append(f" {label}")
    return text


def close_keys() -> Text:
    return _keys(("esc", "Close"))


def preview_text(preview: RebootPreview) -> tuple[Text, Text]:
    body = Text()
    counts = Counter(row.group for row in preview.rows)
    if preview.recover_agents is False:
        body.append(
            "Automatic recovery is off (reboot.recover_agents).\n\n", "bold yellow"
        )
    if preview.recover_agents is not None and not preview.inventory_complete:
        body.append("The list of local work is incomplete.\n", "yellow")
    elif preview.inventory_complete and not preview.rows:
        body.append("No agents are working or waiting.")
    for group, symbol, title, detail in (
        ("pause", "●", "working", "pause, then continue where they were"),
        ("keep_place", "◌", "waiting", "keep their place in line"),
        ("finish_first", "◆", "committing", "finish first, usually within 3 minutes"),
    ):
        if count := counts[group]:
            body.append(f"{symbol}  {count} {title}".ljust(20), "bold cyan")
            if group == "finish_first" or preview.recover_agents:
                body.append(detail)
            body.append("\n")

    # Put risks first so they stay above the fold on a small terminal.
    for title, rows in reversed(list(preview_exceptions(preview))):
        if rows[0].group == "needs_user":
            body.append(f"\n▲  {title}\n", "bold yellow")
        else:
            body.append(f"\n{title}\n", "bold")
        for row in rows:
            body.append(row.name, "bold")
            body.append(f" — {row.text}\n")
    if counts["hand_over"] and preview.recover_agents:
        body.append("\nWatched commands to hand over\n", "bold")
        for row in preview.rows:
            if row.group == "hand_over":
                body.append(f"  {row.name} — {row.text}\n")
        body.append("SASE never commits on an unknown result.\n", "dim")

    if count := counts["approval"]:
        body.append(f"\n{count} approval{' stays' if count == 1 else 's stay'} open.\n")
    if preview.problems:
        problems = Text().append("Cannot restart\n", "bold red")
        problems.append("\n".join(preview.problems))
        if body:
            problems.append("\n\n").append(body)
        problems.rstrip()
        return problems, close_keys()
    body.rstrip()
    keys = [("y", f"Reboot {preview.host}")]
    if counts["pause"]:
        keys.append(("w", "Let agents finish"))
    return body, _keys(*keys, ("esc", "Cancel"))


@dataclass
class Checklist:
    """Keep changes visible across steps, including a later pause round."""

    step: Step = field(default_factory=lambda: Step(Stage.AUTHENTICATING))
    changed: list[PreviewRow] = field(default_factory=list)
    unsaved: list[PreviewRow] = field(default_factory=list)

    def advance(self, step: Step) -> None:
        if step.stage is Stage.CHANGED:
            self.changed.extend(step.rows)
            return
        if step.stage is Stage.PAUSING:
            self.unsaved.clear()
        if step.stage is Stage.NOT_SAVED:
            self.unsaved.extend(step.rows)
        self.step = step

    def render(self, question: Question | None, canceled: bool) -> tuple[Text, Text]:
        step = self.step
        stage = step.stage
        if stage is Stage.CANCELING or (canceled and stage is not Stage.REBOOTING):
            return Text(
                "Calling off the restart and continuing paused agents…", "yellow"
            ), Text()
        active = 2
        if stage is Stage.REBOOTING:
            active = 3
        elif stage is Stage.WAITING or (
            stage is Stage.AUTHENTICATING and (question or self.changed)
        ):
            active = 1
        elif stage is Stage.AUTHENTICATING:
            active = 0

        body = Text()
        for index, title in enumerate(
            ("Password", "Commits finished", "Pausing agents", "Rebooting")
        ):
            if index == 1 and active == 1:
                title = "Waiting for agents"
            if index < active:
                body.append("✓  ", "bold green").append(title)
            elif index == active:
                body.append(f"●  {title}", "bold cyan")
                if stage is Stage.WAITING and question is None:
                    body.append(f"    up to {format_remaining(step.seconds)} left")
                elif active == 2 and step.total:
                    body.append(f"    {step.done} of {step.total} saved")
            else:
                body.append(f"○  {title}", "dim")
            body.append("\n")

        keys = _keys(("esc", "Cancel and continue everyone"))
        if stage is Stage.REBOOTING:
            keys = Text("Reboot ordered. It cannot be canceled now.", "bold yellow")
        if question:
            body.append("\n").append(format_question_body(question), "bold yellow")
            keys = Text("\n".join(question_labels(question)), "bold cyan")
        elif stage is Stage.WAITING:
            for row in step.rows:
                body.append(f"  {row.name} — {row.text}\n")
        elif self.unsaved and active == 2:
            for row in self.unsaved:
                body.append(f"  Not saved — {row.name} — {row.text}\n", "yellow")
        if self.changed:
            body.append("\nLocal work changed since preview\n", "bold yellow")
            for row in self.changed:
                label = GROUP_LABELS.get(row.group, row.group)
                body.append(f"  {row.name} ({label}) — {row.text}\n")
        body.rstrip()
        return body, keys


def result_text(result: RebootResult) -> Text:
    if result.outcome is Outcome.RESTARTED:
        return Text(result.reason or "The machine restarted.", "bold green")
    canceled = result.outcome in {Outcome.DECLINED, Outcome.CANCELED}
    heading = "Reboot canceled" if canceled else "Reboot failed"
    if result.outcome is Outcome.REFUSED:
        heading = "Cannot restart"
    body = Text().append(heading, "bold yellow" if canceled else "bold red")
    for line in (result.reason, *result.problems):
        if line:
            body.append(f"\n{line}", "default")
    if not result.started:
        return body

    rollback = result.rollback
    if rollback is not None:
        counts = Counter(item.outcome for item in rollback.results)
        # A deferred result can also have a waiting reason for the same turn.
        waiting = set(rollback.waiting)
        for item in rollback.results:
            if item.outcome in {"deferred", "not_started"}:
                waiting.add(item.turn_dir)
            else:
                waiting.discard(item.turn_dir)
        parts = [
            f"{count} {label}"
            for count, label in (
                (counts["back"], "continued"),
                (counts["starting"], "queued"),
                (len(waiting), "still waiting"),
                (
                    counts["left"],
                    "needs review" if counts["left"] == 1 else "need review",
                ),
            )
            if count
        ]
        if parts:
            body.append("\n\nPaused agents\n", "bold").append(
                " · ".join(parts), "default"
            )
        if rollback.warnings:
            body.append("\nCheck sase reboot status for warnings.", "yellow")
    if result.settled:
        body.append("\n\nAll paused work is accounted for.", "green")
    else:
        body.append(
            "\n\nRecovery continues in the background. Check sase reboot status.",
            "yellow",
        )
    return body
