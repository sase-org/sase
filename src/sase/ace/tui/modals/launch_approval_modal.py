"""Launch approval modal for sase's TUI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Container, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from sase.notification_gates.debug import GateDebugContext

from ..util.frontmatter_syntax import markdown_document_syntax
from .base import CopyModeForwardingMixin
from .copy_panel_mixin import CopyPanelMixin


def _tag_styled_preview(content: str) -> Text | str:
    """Return launch preview with tagified refs and accent tag overlays (D5/D6).

    Humanizes first so ``#<wf>:<key>`` refs display as ``+<name>``; the
    Markdown syntax highlight provides the document styling and only the
    ``+tag`` substrings gain the chip accent overlay. Fail-open: any
    highlighting failure returns the plain (tagified) content.
    """
    try:
        from sase.project_display_names import humanize_vcs_refs_in_text

        humanized = humanize_vcs_refs_in_text(content)
    except Exception:
        humanized = content
    try:
        syntax = markdown_document_syntax(humanized)
        highlighted = syntax.highlight(humanized)
    except Exception:
        return humanized
    if "+" in humanized:
        try:
            from sase.ace.tui.util.macro_syntax import stylize_project_tags

            stylize_project_tags(highlighted, humanized)
        except Exception:
            pass
    return highlighted


@dataclass
class LaunchApprovalResult:
    """Result from the launch approval modal."""

    action: str
    feedback: str | None = None


class LaunchApprovalModal(
    CopyModeForwardingMixin,
    CopyPanelMixin,
    ModalScreen[LaunchApprovalResult | None],
):
    """Modal for reviewing and approving/rejecting an agent launch request."""

    COPY_TASK_NAME = "sase-copy-launch-preview"

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("q", "cancel", "Cancel"),
        ("d", "debug_view", "Debug"),
        ("enter", "approve", "Approve"),
        ("a", "approve", "Approve"),
        ("r", "reject", "Reject"),
        ("y", "copy_preview", "Copy preview"),
        ("ctrl+d", "scroll_down", "Scroll down"),
        ("ctrl+u", "scroll_up", "Scroll up"),
        ("g", "scroll_to_top", "Top"),
        ("G", "scroll_to_bottom", "Bottom"),
    ]

    def __init__(
        self,
        *,
        preview_file: str | None,
        request_id: str | None,
        debug_context: GateDebugContext | None = None,
    ) -> None:
        super().__init__()
        self._preview_file = preview_file
        self._request_id = request_id
        self._debug_context = debug_context
        self._exact_preview: str | None = None
        self._copy_missing_reason = "The launch preview is empty"

    def compose(self) -> ComposeResult:
        hints = (
            "[green]Enter/a[/green]=Approve  [red]r[/red]=Reject  "
            "[cyan]y[/cyan]=Copy  [cyan]d[/cyan]=Debug  [dim]q[/dim]=Cancel  |  "
            "Ctrl+D/U / g / G to scroll"
        )
        with Container(id="launch-approval-container"):
            yield Static(self._title_markup(), id="launch-approval-title")

            with VerticalScroll(id="launch-approval-scroll"):
                yield Static(
                    _tag_styled_preview(self._read_preview()),
                    id="launch-approval-content",
                )

            yield Static(hints, id="launch-approval-footer")

    def action_approve(self) -> None:
        self.dismiss(LaunchApprovalResult(action="approve"))

    def action_reject(self) -> None:
        self.dismiss(LaunchApprovalResult(action="reject"))

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_copy_preview(self) -> None:
        """Copy the preview file as written, not as humanized for display."""
        self._copy_document(
            self._exact_preview, "launch preview", missing=self._copy_missing_reason
        )

    def action_debug_view(self) -> None:
        from .gate_debug_modal import show_gate_debug

        show_gate_debug(self, self._debug_context)

    def action_scroll_down(self) -> None:
        scroll = self.query_one("#launch-approval-scroll", VerticalScroll)
        height = scroll.scrollable_content_region.height
        scroll.scroll_relative(y=height // 2, animate=False)

    def action_scroll_up(self) -> None:
        scroll = self.query_one("#launch-approval-scroll", VerticalScroll)
        height = scroll.scrollable_content_region.height
        scroll.scroll_relative(y=-(height // 2), animate=False)

    def action_scroll_to_top(self) -> None:
        scroll = self.query_one("#launch-approval-scroll", VerticalScroll)
        scroll.scroll_home(animate=False)

    def action_scroll_to_bottom(self) -> None:
        scroll = self.query_one("#launch-approval-scroll", VerticalScroll)
        scroll.scroll_end(animate=False)

    def _title_markup(self) -> str:
        request = self._request_id or "(unknown request)"
        return f"[bold cyan]Launch Review[/bold cyan]  [dim]{request}[/dim]"

    def _read_preview(self) -> str:
        """Return the text to show, and keep the file's exact text for ``y``."""
        if not self._preview_file:
            self._copy_missing_reason = "No launch preview file was attached"
            return "No launch preview file was attached."
        try:
            content = Path(self._preview_file).expanduser().read_bytes()
        except OSError as exc:
            self._copy_missing_reason = "The launch preview could not be read"
            return f"[Error reading launch preview: {exc}]"
        try:
            self._exact_preview = content.decode("utf-8")
        except UnicodeDecodeError:
            self._copy_missing_reason = "The launch preview contains invalid UTF-8"
        shown = content.decode("utf-8", errors="replace")
        return shown.replace("\r\n", "\n").replace("\r", "\n")
