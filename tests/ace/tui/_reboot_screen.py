"""Display fixtures shared by the reboot screen tests and PNG captures."""

from __future__ import annotations

from textual.app import App
from textual.widgets import Static

from sase.ace.tui.actions.axe_quit import AxeQuitMixin
from sase.reboot.operation_models import Choice, Question, Topic
from sase.reboot.preview_models import PreviewRow, RebootPreview


def preview(*, narrow: bool = False) -> RebootPreview:
    name = "notes-cleanup"
    if narrow:
        name += "-in-a-very-long-project-with-a-very-long-session-name--second-attempt"
    return RebootPreview(
        "athena",
        "boot",
        (),
        True,
        (
            *(PreviewRow(f"worker-{i}", "pause", "working") for i in range(5)),
            *(PreviewRow(f"waiter-{i}", "keep_place", "queued") for i in range(8)),
            PreviewRow("merge", "finish_first", "committing"),
            PreviewRow("checks", "hand_over", "follow-up gets an unknown result"),
            PreviewRow(name, "needs_user", "has no workspace to keep"),
            PreviewRow("docs", "stay_stopped", "stopped by request"),
            PreviewRow("remote", "unchanged", "runs on another machine"),
            *(PreviewRow(f"gate-{i}", "approval", "open") for i in range(3)),
        ),
        inventory_complete=True,
    )


def question(topic: Topic) -> Question:
    choices = [Choice.RETRY, Choice.PROCEED, Choice.CANCEL]
    if topic is Topic.RISKS:
        choices.remove(Choice.RETRY)
    if topic is Topic.CHURN:
        choices.remove(Choice.PROCEED)
    return Question(
        topic,
        (PreviewRow("update-tests", "unsaved", "the workspace snapshot failed"),),
        tuple(choices),
    )


class ScreenApp(AxeQuitMixin, App[None]):
    BINDINGS = [("Q", "stop_axe_and_quit", "Quit options")]
    draft_saved = False
    fail_save = False

    def __init__(self) -> None:
        super().__init__()
        self.acknowledged: list[str] = []

    def acknowledge_reboot(self, restart_id: str) -> None:
        self.acknowledged.append(restart_id)

    async def stash_reboot_draft(self) -> None:
        if self.fail_save:
            raise OSError("private draft contents")
        self.draft_saved = True

    def body(self) -> str:
        return (
            str(self.screen.query_one("#reboot-body", Static).content)
            if self.screen.query("#reboot-body")
            else ""
        )

    def keys(self) -> str:
        return str(self.screen.query_one("#reboot-keys", Static).content)
