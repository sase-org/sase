"""Tell the next agent of a bead where the work of its predecessor went.

The cleanup of a launch saves what an earlier agent left unfinished. Its bead
gets a note with the way back, in the same commit that publishes the launch. A
launch that ends before that saves the note by itself. Where no bead can keep it,
the location is printed to stderr, so it is never lost silently.
"""

from __future__ import annotations

import json
import shlex
import socket
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.changes.origin import bead_event_origin

if TYPE_CHECKING:
    from sase.agent.names._wipe_attempt import WipeSavedWork
    from sase.bead.cli_work_cleanup_loop import CleanupRun
    from sase.bead.project import BeadProject


class SavedWorkNotes:
    """The notes that one launch owes for the work it saved."""

    def __init__(
        self,
        proj: BeadProject,
        run: CleanupRun,
        *,
        no_push: bool,
        resume_command: str,
        may_vanish: bool = False,
    ) -> None:
        """*may_vanish* says that a failed launch can delete the beads again."""
        self._proj = proj
        self._run = run
        self._no_push = no_push
        self._resume_command = resume_command
        self._may_vanish = may_vanish
        self._handled: set[str] = set()

    def add_to_launch(self) -> None:
        """Write the notes, so that the launch checkpoint includes them."""
        self._write()

    @contextmanager
    def kept(self) -> Iterator[SavedWorkNotes]:
        """Make sure that the work is on record however the launch ends."""
        try:
            yield self
        except BaseException:
            self._finish()
            if self._may_vanish:
                for work in self._run.attempt.saved:
                    _print_location(work)
            raise
        self._finish()

    def _finish(self) -> None:
        for warning in self._run.attempt.warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        if not self._pending():
            return
        from sase.bead.sync import (
            PUBLICATION_WORKER_LOCK_WAIT_SECONDS,
            bead_state_is_clean,
            commit_saved_work_note,
            push_bead_work_launch,
        )

        beads_dir = self._proj.beads_dir
        try:
            clean = bead_state_is_clean(beads_dir)
        except Exception:  # noqa: BLE001 - then it is safer to print it.
            clean = False
        if not clean:
            # A commit would publish what the launch did not get to finish.
            for work in self._pending():
                self._handled.add(work.manifest)
                _print_location(work)
            return
        noted = self._write()
        if not noted:
            return
        try:
            committed = commit_saved_work_note(beads_dir, noted)
            if committed and not self._no_push:
                outcome = push_bead_work_launch(
                    beads_dir, worker_lock_wait=PUBLICATION_WORKER_LOCK_WAIT_SECONDS
                )
                if outcome.error is not None:
                    raise RuntimeError(outcome.error)
        except Exception as exc:  # noqa: BLE001 - the note is there, just not shared.
            print(
                f"Warning: the saved-work note on {', '.join(noted)} could not be "
                f"published: {exc}",
                file=sys.stderr,
            )

    def _pending(self) -> list[WipeSavedWork]:
        return [
            work
            for work in self._run.attempt.saved
            if work.manifest not in self._handled
        ]

    def _write(self) -> list[str]:
        """Write one note per turn. Return the beads that have a new one."""
        by_turn: dict[str, list[WipeSavedWork]] = {}
        for work in self._pending():
            by_turn.setdefault(work.artifacts_dir, []).append(work)
        noted: list[str] = []
        for turn_dir, saved in by_turn.items():
            self._handled.update(work.manifest for work in saved)
            key = str(Path(turn_dir).expanduser().resolve(strict=False))
            bead_id = self._run.bead_by_dir.get(key)
            try:
                if bead_id is None:
                    raise KeyError("no bead is known for it")
                if self._append(bead_id, saved):
                    noted.append(bead_id)
            except Exception as exc:  # noqa: BLE001 - never stops the launch.
                print(
                    f"Warning: could not note the saved work on "
                    f"{bead_id or 'its bead'}: {exc}",
                    file=sys.stderr,
                )
                for work in saved:
                    _print_location(work)
                continue
            first = saved[0]
            print(
                f"Saved the unfinished work of {first.agent_name} "
                f"(workspace #{first.workspace_num})."
            )
            for work in saved:
                print(f"  Noted on {bead_id}: {_short_dir(work)}")
        return list(dict.fromkeys(noted))

    def _append(self, bead_id: str, saved: list[WipeSavedWork]) -> bool:
        """Add the note, unless an earlier attempt already named the snapshots."""
        from sase.bead._store_contention import retry_bead_store_mutation

        notes = self._proj.show(bead_id).notes_text
        new = [work for work in saved if work.manifest not in notes]
        if not new:
            return False
        text = _saved_work_note(new)
        with bead_event_origin("host"):
            retry_bead_store_mutation(
                lambda: self._proj.append_note(bead_id, text),
                beads_dir=self._proj.beads_dir,
                what=f"note the saved work on {bead_id}",
                resume_command=self._resume_command,
            )
        return True


def _saved_work_note(saved: list[WipeSavedWork]) -> str:
    """Return the note for what one turn left behind."""
    first, host = saved[0], _host()
    lines = [
        f"SAVED WORK: {first.agent_name} left unfinished changes in workspace "
        f"#{first.workspace_num} on {host}.",
        "SASE saved them during cleanup. Look at them before you redo that work.",
    ]
    if any(work.partial for work in saved):
        lines.append(
            "This is only a part of them: something else in that workspace could "
            "not be saved."
        )
    for work in saved:
        lines += ["", *_restore_steps(work, host)]
    return "\n".join(lines)


def _restore_steps(work: WipeSavedWork, host: str) -> Iterator[str]:
    from sase.workspace_provider._rescue_store import RESCUE_ENTRY_RETENTION_DAYS
    from sase.workspace_provider._snapshot_model import SNAPSHOT_PACK_NAME

    manifest_path = Path(work.manifest)
    about = (
        f"{manifest_path} describes the snapshot. SASE deletes it after "
        f"{RESCUE_ENTRY_RETENTION_DAYS} days."
    )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    base, tree = _only_boundary(manifest), manifest.get("worktree_tree")
    if base is None or not tree:
        yield f"The changes in {work.repo} are in a snapshot on {host}."
        yield about
        return
    pack = shlex.quote(str(manifest_path.with_name(SNAPSHOT_PACK_NAME)))
    yield f"In a clean checkout of {_repo_name(manifest, work.repo)} on {host}:"
    yield f"    git fetch origin && git unpack-objects -q < {pack}"
    yield f"    git diff --binary {base} {tree} | git apply --3way"
    yield ""
    if _needs_full_restore(manifest):
        yield (
            "These commands leave out a part of the Git state (staged versions, "
            "conflicts or an unfinished operation). `restore_git_snapshot` in "
            "`sase.workspace_provider.snapshot` recovers all of it. Use it only in "
            "a disposable checkout, because it replaces HEAD, the index and the "
            "worktree."
        )
    yield about


def _only_boundary(manifest: Mapping[str, Any]) -> str | None:
    base = manifest.get("base")
    commits = base.get("boundary_commits") if isinstance(base, dict) else None
    if not isinstance(commits, list) or len(commits) != 1:
        return None
    return str(commits[0])


def _needs_full_restore(manifest: Mapping[str, Any]) -> bool:
    return (
        bool(manifest.get("unmerged"))
        or bool(manifest.get("operation_markers"))
        or manifest.get("index_tree")
        not in (manifest.get("base_tree"), manifest.get("worktree_tree"))
    )


def _repo_name(manifest: Mapping[str, Any], repo: str) -> str:
    """Return the repository's own name instead of that of the workspace."""
    base = manifest.get("base")
    remotes = base.get("remotes") if isinstance(base, dict) else None
    for remote in remotes if isinstance(remotes, list) else ():
        url = remote.get("fetch_url") if isinstance(remote, dict) else None
        if isinstance(url, str) and url:
            name = url.rstrip("/").replace(":", "/").rsplit("/", 1)[-1]
            return name.removesuffix(".git") or Path(repo).name
    return Path(repo).name


def _host() -> str:
    return socket.gethostname().split(".", 1)[0] or "this machine"


def _short_dir(work: WipeSavedWork) -> str:
    directory = Path(work.manifest).parent
    try:
        return f"~/{directory.relative_to(Path.home())}/"
    except ValueError:
        return f"{directory}/"


def _print_location(work: WipeSavedWork) -> None:
    print(
        f"The unfinished work of {work.agent_name} in {work.repo} was saved: "
        f"{work.manifest}",
        file=sys.stderr,
    )


__all__ = ["SavedWorkNotes"]
