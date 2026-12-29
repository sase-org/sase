"""Change tokens and invalidation for ACE memory history.

One section of :class:`sase.ace.tui.memory_history.AceMemoryHistory`:
the stat-only change tokens (no git subprocess, no core query), the
quiet-time drift probe, and explicit invalidation. Import from
:mod:`sase.ace.tui.memory_history`, not from here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.ace.tui._memory_history_base import HistoryQueryBase
from sase.ace.tui.util.imported_revision import common_git_dir, resolve_git_dir


def stat_token(path: Path) -> tuple[int, int, int] | None:
    """Return ``(mtime_ns, ctime_ns, size)``, or ``None`` when unreadable."""
    try:
        stat = path.stat()
    except (OSError, ValueError):
        return None
    return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


def _head_ref_name(git_dir: Path) -> str | None:
    """Return the ref file ``HEAD`` names (``refs/heads/x``), if any."""
    try:
        text = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if text.startswith("ref:"):
        ref = text[len("ref:") :].strip()
        if ref and ".." not in ref and not ref.startswith("/"):
            return ref
    return None


class TokenQueries(HistoryQueryBase):
    """Stat-only change tokens, drift probes, and invalidation."""

    @staticmethod
    def _worktree_path(scope: Any, path: str | Path) -> Path:
        """Return *path* inside the scope's checkout (absolute paths stand)."""
        return Path(str(getattr(scope, "repo_root", "") or "")) / path

    def _git_dirs_for_scope(self, scope: Any) -> tuple[Path, Path] | None:
        """Return the checkout's ``(git dir, common dir)``, resolved once.

        They differ in a linked worktree: ``HEAD`` and the index are its
        own, while branches and ``packed-refs`` live in the common dir.
        """
        repo_root = str(getattr(scope, "repo_root", "") or "")
        with self._lock:
            found = self._git_dirs.get(repo_root)
        if found is not None:
            return found
        try:
            git_dir = resolve_git_dir(Path(repo_root))
        except (OSError, ValueError):
            return None
        if git_dir is None:
            return None
        found = (git_dir, common_git_dir(git_dir))
        with self._lock:
            self._git_dirs[repo_root] = found
        return found

    def head_token(self, scope: Any) -> tuple[Any, ...] | None:
        """Return a token that changes whenever the checkout's HEAD moves.

        Covers ``HEAD`` and the branch it names. A branch with no loose
        ref file lives in ``packed-refs`` or a reftable, so those count
        only then: other branches rewrite them. Returns ``None`` when
        HEAD cannot be read. No git subprocess.
        """
        dirs = self._git_dirs_for_scope(scope)
        if dirs is None:
            return None
        git_dir, common = dirs
        head = stat_token(git_dir / "HEAD")
        if head is None:
            return None
        ref = _head_ref_name(git_dir)
        if ref is None:
            return (head,)
        bases = (common,) if git_dir == common else (git_dir, common)
        loose = tuple(stat_token(base / ref) for base in bases)
        if any(token is not None for token in loose):
            return (head, ref, loose)
        return (
            head,
            ref,
            stat_token(common / "packed-refs"),
            *(stat_token(base / "reftable" / "tables.list") for base in bases),
        )

    def change_token(
        self, scope: Any, subject: str | Path | None = None
    ) -> tuple[Any, ...]:
        """Return a stat-only change token for a scope (plus subject file).

        Covers the scope repo's HEAD file, the ref it names,
        ``packed-refs``, and the index, plus the selected subject's
        worktree file when given. Pure stat calls:
        no git subprocess, no core query.
        """
        parts: list[Any] = []
        dirs = self._git_dirs_for_scope(scope)
        if dirs is not None:
            git_dir, common = dirs
            parts.append(stat_token(git_dir / "HEAD"))
            ref = _head_ref_name(git_dir)
            parts.append(stat_token(common / ref) if ref else None)
            parts.append(stat_token(common / "packed-refs"))
            parts.append(stat_token(git_dir / "index"))
        else:
            parts.append(None)
        if subject is not None:
            parts.append(stat_token(self._worktree_path(scope, subject)))
        return tuple(parts)

    def _subject_file(self, scope: Any, selector: str) -> Path | None:
        """Return the subject's worktree file when *selector* is a path."""
        try:
            candidate = self._worktree_path(scope, selector)
            return candidate if candidate.is_file() else None
        except OSError:
            return None

    def poll_changed(self, scope: Any, selector: str) -> bool:
        """Return whether the scope/subject drifted since the last poll.

        The token covers the scope git state plus the selected
        subject's worktree file whenever the selector names one. The
        first poll establishes the baseline and returns False, so the
        quiet-time probe never fires spuriously on startup.
        """
        scope_key = str(getattr(scope, "scope_key", "") or "")
        key = (scope_key, str(selector))
        token = self.change_token(scope, self._subject_file(scope, str(selector)))
        with self._lock:
            seen = self._seen_tokens.get(key)
            self._seen_tokens[key] = token
            if seen is None:
                return False
            return seen != token

    def invalidate_subject(self, scope_key: str, selector: str) -> None:
        """Drop a subject's memoized entries and refetch on next use."""
        with self._lock:
            for key in [
                key for key in self._timeline_memo if key[:2] == (scope_key, selector)
            ]:
                del self._timeline_memo[key]
            for blob_key in [
                key for key in self._blob_memo if key[:2] == (scope_key, selector)
            ]:
                del self._blob_memo[blob_key]
            self._seen_tokens.pop((scope_key, selector), None)
            for memo_key in [
                key for key in self._known_blobs if key[:2] == (scope_key, selector)
            ]:
                del self._known_blobs[memo_key]
            self._subjects_memo.pop(scope_key, None)
            for feed_key in [key for key in self._feed_memo if scope_key in key]:
                del self._feed_memo[feed_key]

    def invalidate_scope(self, scope_key: str) -> None:
        """Drop every memoized entry for a scope key."""
        with self._lock:
            for key in [key for key in self._timeline_memo if key[0] == scope_key]:
                del self._timeline_memo[key]
            for blob_key in [key for key in self._blob_memo if key[0] == scope_key]:
                del self._blob_memo[blob_key]
            for memo_key in [key for key in self._known_blobs if key[0] == scope_key]:
                del self._known_blobs[memo_key]
            self._seen_tokens = {
                key: token
                for key, token in self._seen_tokens.items()
                if key[0] != scope_key
            }
            self._subjects_memo.pop(scope_key, None)
            for feed_key in [key for key in self._feed_memo if scope_key in key]:
                del self._feed_memo[feed_key]
