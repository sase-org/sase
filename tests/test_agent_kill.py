"""Tests for kill agent functionality."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

# --- Kill Agent Tests ---


def test_kill_process_group_process_already_dead() -> None:
    """Test _kill_process_group handles ProcessLookupError."""
    from sase.ace.tui.actions.agents import AgentsMixin

    class MockApp(AgentsMixin):
        def __init__(self) -> None:
            self._notifications: list[tuple[str, str]] = []

        def notify(self, msg: str, severity: str = "information") -> None:
            self._notifications.append((msg, severity))

    app = MockApp()

    with patch(
        "sase.ace.tui.actions.agents._killing.os.killpg", side_effect=ProcessLookupError
    ):
        result = app._kill_process_group(12345)
        assert result == "signalled"  # Already-stopped remains a successful outcome.


def test_kill_process_group_permission_error() -> None:
    """Test _kill_process_group handles PermissionError."""
    from sase.ace.tui.actions.agents import AgentsMixin

    class MockApp(AgentsMixin):
        def __init__(self) -> None:
            self._notifications: list[tuple[str, str]] = []

        def notify(self, msg: str, severity: str = "information") -> None:
            self._notifications.append((msg, severity))

    app = MockApp()

    with patch(
        "sase.ace.tui.actions.agents._killing.os.killpg", side_effect=PermissionError
    ):
        result = app._kill_process_group(12345)
        assert result == "failed"
        assert len(app._notifications) == 1
        assert "Permission denied" in app._notifications[0][0]
        assert app._notifications[0][1] == "error"


def test_kill_process_group_uses_user_kill_helper() -> None:
    """The TUI kill path delegates signalling to the shared user-kill helper."""
    from sase.ace.tui.actions.agents import AgentsMixin

    class MockApp(AgentsMixin):
        def __init__(self) -> None:
            self._notifications: list[tuple[str, str]] = []

        def notify(self, msg: str, severity: str = "information") -> None:
            self._notifications.append((msg, severity))

    app = MockApp()

    with (
        patch(
            "sase.ace.tui.actions.agents._killing.os.killpg",
            side_effect=AssertionError("raw killpg should be delegated"),
        ),
        patch(
            "sase.ace.tui.actions.agents._killing.request_user_kill",
            return_value=SimpleNamespace(
                success=True, status="killed", request_saved=True
            ),
        ) as request,
    ):
        assert app._kill_process_group(12345) == "signalled"

    request.assert_called_once()


def test_kill_process_group_reports_a_gate_protected_pid_as_a_skip() -> None:
    """A gate-owned pid is skipped with a warning, not reported as a failure."""
    from sase.ace.tui.actions.agents import AgentsMixin

    class MockApp(AgentsMixin):
        def __init__(self) -> None:
            self._notifications: list[tuple[str, str]] = []

        def notify(self, msg: str, severity: str = "information") -> None:
            self._notifications.append((msg, severity))

    app = MockApp()

    with patch(
        "sase.ace.tui.actions.agents._killing.request_user_kill",
        return_value=SimpleNamespace(
            success=True, status="gate_protected", request_saved=True
        ),
    ):
        assert app._kill_process_group(12345) == "skipped"

    assert app._notifications == [
        ("Skipped PID 12345: it belongs to a running gate decision", "warning")
    ]


def test_kill_process_group_says_that_its_request_was_not_saved() -> None:
    """The kill still counts, but the person learns what may happen later."""
    from sase.ace.tui.actions.agents import AgentsMixin
    from sase.core.stop_notes import UNSAVED_STOP_NOTE

    class MockApp(AgentsMixin):
        def __init__(self) -> None:
            self._notifications: list[tuple[str, str]] = []

        def notify(self, msg: str, severity: str = "information") -> None:
            self._notifications.append((msg, severity))

    app = MockApp()

    with patch(
        "sase.ace.tui.actions.agents._killing.request_user_kill",
        return_value=SimpleNamespace(
            success=True, status="killed", request_saved=False
        ),
    ):
        assert app._kill_process_group(12345) == "signalled"

    assert app._notifications == [(UNSAVED_STOP_NOTE, "warning")]


def test_no_legacy_sync_kill_handlers_referenced() -> None:
    """Removed per-type kill methods are unreachable from AgentKillingMixin's MRO."""
    from sase.ace.tui.actions.agents._killing import AgentKillingMixin

    removed_names = {
        "_kill_running_agent",
        "_kill_hook_agent",
        "_kill_mentor_agent",
        "_kill_crs_agent",
        "_kill_workflow_agent",
    }

    mro_attrs: set[str] = set()
    for cls in AgentKillingMixin.mro():
        mro_attrs.update(vars(cls).keys())

    leaked = removed_names & mro_attrs
    assert not leaked, f"Legacy synchronous kill handlers still reachable: {leaked}"
