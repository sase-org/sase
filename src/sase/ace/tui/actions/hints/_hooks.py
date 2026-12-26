"""Hook editing methods for sase's TUI app."""

from __future__ import annotations

from ....patch import Patch
from ....hint_types import EditHooksResult
from ....hooks import get_failed_hooks_file_path
from ...widgets import PatchDetail, HintInputBar
from ._types import HintMixinBase


class HookEditingMixin(HintMixinBase):
    """Mixin providing hook editing actions."""

    def action_edit_hooks(self) -> None:
        """Edit hooks for the current Patch."""
        if getattr(self, "current_tab", None) == "agents":
            from ..agents._archive_actions import archive_ui_active

            if archive_ui_active(self):
                # F forks the archived run; the fork entry point owns the
                # Archive branch and its no-run warnings.
                self.action_fork_agent()  # type: ignore[attr-defined]
                return
            from ..agents._archive_actions import guard_archive_live_action

            if guard_archive_live_action(self, "edit_hooks"):
                return
        if self._refocus_existing_hint_bar():
            return

        if getattr(self, "current_tab", None) == "agents":
            self.action_fork_agent()  # type: ignore[attr-defined]
            return

        if getattr(self, "current_tab", None) != "artifacts":
            return

        if not self.patches:
            return

        patch = self.patches[self.current_idx]

        # Re-render detail with hints for hooks_latest_only
        detail_widget = self.query_one("#detail-panel", PatchDetail)  # type: ignore[attr-defined]
        query_str = self.canonical_query_string  # type: ignore[attr-defined]
        hint_mappings, hook_hint_to_idx, hint_to_entry_id, mentor_hint_to_info = (
            detail_widget.update_display_with_hints(
                patch,
                query_str,
                hints_for="hooks_latest_only",
                hooks_collapsed=self.hooks_collapsed,  # type: ignore[attr-defined]
                stitches_collapsed=self.stitches_collapsed,  # type: ignore[attr-defined]
                mentors_collapsed=self.mentors_collapsed,  # type: ignore[attr-defined]
                timestamps_collapsed=self.timestamps_collapsed,  # type: ignore[attr-defined]
                deltas_collapsed=self.deltas_collapsed,  # type: ignore[attr-defined]
            )
        )

        # Store state for later processing
        self._hint_mode_active = True
        self._hint_mode_hints_for = "hooks_latest_only"
        self._hint_mappings = hint_mappings
        self._hook_hint_to_idx = hook_hint_to_idx
        self._hint_to_entry_id = hint_to_entry_id
        self._mentor_hint_to_info = mentor_hint_to_info
        self._hint_patch_name = patch.name
        self._hint_patch_name = patch.name  # type: ignore[attr-defined]

        # Mount the hint input bar
        detail_container = self.query_one("#detail-container")  # type: ignore[attr-defined]
        if not detail_container.is_attached:
            return
        hint_bar = HintInputBar(mode="hooks", id="hint-input-bar")
        detail_container.mount(hint_bar)

    def action_hooks_from_failed(self) -> None:
        """Add hooks from a failed targets file (from TAP metahook)."""
        if self._refocus_existing_hint_bar():
            return

        if not self.patches:
            return

        patch = self.patches[self.current_idx]

        # Get the failed hooks file path
        file_path = get_failed_hooks_file_path(patch)
        if not file_path:
            self.notify("No failed hooks file found", severity="warning")  # type: ignore[attr-defined]
            return

        # Read and parse the file
        try:
            with open(file_path) as f:
                lines = f.readlines()
        except OSError as e:
            self.notify(f"Cannot read file: {e}", severity="error")  # type: ignore[attr-defined]
            return

        # Extract lines starting with // (test targets)
        targets: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("//"):
                targets.append(stripped)

        if not targets:
            self.notify("No test targets found in file", severity="warning")  # type: ignore[attr-defined]
            return

        # Store state for later processing
        self._failed_hooks_targets = targets
        self._failed_hooks_file_path = file_path
        self._hint_mode_active = True
        self._hint_patch_name = patch.name
        self._hint_patch_name = patch.name  # type: ignore[attr-defined]

        # Update detail panel to show numbered targets
        detail_widget = self.query_one("#detail-panel", PatchDetail)  # type: ignore[attr-defined]
        detail_widget.show_failed_hooks_targets(targets, file_path)

        # Mount the hint input bar
        detail_container = self.query_one("#detail-container")  # type: ignore[attr-defined]
        if not detail_container.is_attached:
            return
        hint_bar = HintInputBar(mode="failed_hooks", id="hint-input-bar")
        detail_container.mount(hint_bar)

    def _apply_hook_changes(
        self,
        patch: Patch,
        result: EditHooksResult,
        hook_hint_to_idx: dict[int, int],
    ) -> bool:
        """Apply hook changes based on modal result."""
        if result.action_type == "rerun_delete":
            return self._handle_rerun_delete_hooks(patch, result, hook_hint_to_idx)
        elif result.action_type == "test_targets":
            return self._add_test_target_hooks(patch, result.test_targets)
        else:
            return self._add_custom_hook(patch, result.hook_command)

    def _handle_rerun_delete_hooks(
        self,
        patch: Patch,
        result: EditHooksResult,
        hook_hint_to_idx: dict[int, int],
    ) -> bool:
        """Handle rerun/delete hook commands based on hint numbers."""
        from ....hooks import (
            kill_running_processes_for_hooks,
            rerun_delete_hooks_by_command,
        )
        from ....mentors import clear_mentor_status_lines

        # Get mentor hint mapping (may not be set if not available)
        mentor_hint_to_info: dict[int, tuple[str, str]] = getattr(
            self, "_mentor_hint_to_info", {}
        )

        # Identify command-level hook hints (no visible status lines - delete only)
        command_level_hints = {
            h for h in hook_hint_to_idx if h not in self._hint_to_entry_id
        }

        # Separate hook hints from mentor hints
        # Command-level hints entered without @ are treated as deletes
        hook_hints_to_rerun = [
            h
            for h in result.hints_to_rerun
            if h in hook_hint_to_idx and h not in command_level_hints
        ]
        hook_hints_to_delete = [
            h for h in result.hints_to_delete if h in hook_hint_to_idx
        ]
        hook_hints_to_delete.extend(
            h for h in result.hints_to_rerun if h in command_level_hints
        )
        mentor_hints_to_rerun = [
            h for h in result.hints_to_rerun if h in mentor_hint_to_info
        ]
        mentor_hints_to_delete = [
            h for h in result.hints_to_delete if h in mentor_hint_to_info
        ]

        # Warn if user tries to delete mentor entries
        if mentor_hints_to_delete:
            self.notify("Cannot delete mentor entries, only rerun", severity="warning")  # type: ignore[attr-defined]

        # Check if there's anything to do
        if (
            not hook_hints_to_rerun
            and not hook_hints_to_delete
            and not mentor_hints_to_rerun
        ):
            self.notify(  # type: ignore[attr-defined]
                "No hooks or mentors with status lines to rerun", severity="warning"
            )
            return False

        success = True
        messages: list[str] = []

        # Process hook hints
        if hook_hints_to_rerun or hook_hints_to_delete:
            # Get the hook indices for each action
            hook_indices_to_rerun = {hook_hint_to_idx[h] for h in hook_hints_to_rerun}
            hook_indices_to_delete = {hook_hint_to_idx[h] for h in hook_hints_to_delete}

            # Collect the specific entry IDs to clear for rerun hints
            entry_ids_to_clear = {
                self._hint_to_entry_id[h] for h in hook_hints_to_rerun
            }

            # Kill any running processes/agents for hooks being rerun or deleted
            all_affected_indices = hook_indices_to_rerun | hook_indices_to_delete
            killed_count = kill_running_processes_for_hooks(
                patch.hooks, all_affected_indices, project_file=patch.file_path
            )
            if killed_count > 0:
                self.notify(f"Killed {killed_count} running process(es)")  # type: ignore[attr-defined]

            # Extract command strings from in-memory hooks (may be stale, but just
            # using for identification - actual hooks will be re-read from disk)
            hooks_list = patch.hooks or []
            commands_to_rerun: set[str] = set()
            commands_to_delete: set[str] = set()
            for idx in hook_indices_to_rerun:
                if idx < len(hooks_list):
                    commands_to_rerun.add(hooks_list[idx].command)
            for idx in hook_indices_to_delete:
                if idx < len(hooks_list):
                    commands_to_delete.add(hooks_list[idx].command)

            # Use the new function that re-reads fresh state from disk
            hook_success = rerun_delete_hooks_by_command(
                patch.file_path,
                patch.name,
                commands_to_rerun,
                commands_to_delete,
                entry_ids_to_clear,
            )

            if hook_success:
                if hook_hints_to_rerun:
                    messages.append(
                        f"Cleared status for {len(hook_hints_to_rerun)} hook(s)"
                    )
                if hook_hints_to_delete:
                    messages.append(f"Deleted {len(hook_hints_to_delete)} hook(s)")
            else:
                self.notify("Error updating hooks", severity="error")  # type: ignore[attr-defined]
                success = False

        # Process mentor hints (rerun only - clear status lines)
        if mentor_hints_to_rerun:
            # Collect mentor info to clear, grouped by entry_id
            mentors_to_clear_by_entry: dict[str, set[tuple[str, str]]] = {}
            for hint in mentor_hints_to_rerun:
                entry_id = self._hint_to_entry_id[hint]
                mentor_name, profile_name = mentor_hint_to_info[hint]
                if entry_id not in mentors_to_clear_by_entry:
                    mentors_to_clear_by_entry[entry_id] = set()
                mentors_to_clear_by_entry[entry_id].add((mentor_name, profile_name))

            mentor_success = clear_mentor_status_lines(
                patch.file_path,
                patch.name,
                mentors_to_clear_by_entry,
            )

            if mentor_success:
                messages.append(
                    f"Cleared status for {len(mentor_hints_to_rerun)} mentor(s)"
                )
            else:
                self.notify("Error clearing mentor status", severity="error")  # type: ignore[attr-defined]
                success = False

        if messages:
            self.notify("; ".join(messages))  # type: ignore[attr-defined]

        return success

    def _add_test_target_hooks(self, patch: Patch, test_targets: list[str]) -> bool:
        """Add bb_rabbit_test hooks for each test target."""
        from ....hooks import add_test_target_hooks_to_patch

        # Use add_test_target_hooks_to_patch which handles multiple targets
        # correctly by adding all hooks in a single write operation
        success = add_test_target_hooks_to_patch(
            patch.file_path,
            patch.name,
            test_targets,
            None,  # Re-read fresh from disk to avoid overwriting concurrent changes
        )

        if success:
            self.notify(f"Added {len(test_targets)} test hook(s)")  # type: ignore[attr-defined]
            return True
        else:
            self.notify("Error adding hooks", severity="error")  # type: ignore[attr-defined]
            return False

    def _add_custom_hook(self, patch: Patch, hook_command: str | None) -> bool:
        """Add a custom hook command."""
        from ....hooks import add_hook_to_patch

        if not hook_command:
            return False

        success = add_hook_to_patch(
            patch.file_path,
            patch.name,
            hook_command,
            None,  # Re-read fresh from disk to avoid overwriting concurrent changes
        )

        if success:
            from sase.history.hook import add_or_update_hook

            add_or_update_hook(hook_command)
            self.notify(f"Added hook: {hook_command}")  # type: ignore[attr-defined]
        else:
            self.notify("Error adding hook", severity="error")  # type: ignore[attr-defined]

        return success
