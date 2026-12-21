"""Disk primitives for prompt-bar snippet saves."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.ace.tui.widgets.prompt_stack import SourceFingerprint
    from sase.snippet.models import SnippetMutationOutcome


@dataclass(frozen=True, slots=True)
class SnippetSaveDiskState:
    existing_body: str | None
    changed_on_disk: bool
    current_fingerprint: SourceFingerprint | None
    source_digest: str = ""
    source_scope: str | None = None


def existing_snippet_names(config_path: str) -> set[str]:
    """Return the snippet triggers defined in *config_path* only."""
    from sase.macro.snippet_targets import existing_snippet_names as load_names

    return load_names(config_path)


def write_snippet_sync(
    config_path: str,
    name: str,
    body: str,
    *,
    scope: str = "global",
    expected_digest: str | None = None,
    expected_write_path: str | None = None,
    expected_apply_target: str | None = None,
    expected_via_chezmoi: bool | None = None,
    original_scope: str | None = None,
) -> SnippetMutationOutcome:
    from sase.core.snipstop_facade import snipstop_content_digest
    from sase.macro.snippet_targets import resolve_snippet_save_target
    from sase.snippet.models import SnippetMutationOutcome
    from sase.snippet.mutation import add_snippet, move_snippet, update_snippet

    writable = scope if scope in {"global", "sase"} else "global"
    selected = resolve_snippet_save_target(config_path)
    if selected.fallback_reason is not None:
        raise ValueError(f"invalid snippet destination: {selected.fallback_reason}")
    physical_path = str(selected.write_path)
    if expected_write_path is not None and not _same_physical_path(
        physical_path, expected_write_path
    ):
        raise ValueError("selected snippet destination changed; reopen the save panel")
    selected_apply = (
        None if selected.apply_target is None else str(selected.apply_target)
    )
    if expected_write_path is not None:
        apply_matches = (selected_apply is None) == (expected_apply_target is None)
        if selected_apply is not None and expected_apply_target is not None:
            apply_matches = _same_physical_path(selected_apply, expected_apply_target)
        if not apply_matches:
            raise ValueError(
                "selected snippet apply target changed; reopen the save panel"
            )
    if (
        expected_via_chezmoi is not None
        and selected.via_chezmoi != expected_via_chezmoi
    ):
        raise ValueError("selected snippet write mode changed; reopen the save panel")
    if not expected_digest:
        try:
            current_bytes = Path(physical_path).read_bytes()
        except FileNotFoundError:
            current_bytes = b""
        expected_digest = snipstop_content_digest(current_bytes)

    if original_scope in {"global", "sase"} and original_scope != writable:
        moved = move_snippet(
            None,
            name,
            from_scope=original_scope,  # type: ignore[arg-type]
            to_scope=writable,  # type: ignore[arg-type]
            target=config_path,
            force=False,
            expected_digest=expected_digest,
        )
        if moved.template == body:
            return moved
        return update_snippet(
            None,
            name,
            body,
            scope=writable,  # type: ignore[arg-type]
            target=config_path,
            expected_digest=moved.content_digest,
        )

    return add_snippet(
        None,
        name,
        body,
        scope=writable,  # type: ignore[arg-type]
        target=config_path,
        force=True,
        expected_digest=expected_digest,
    )


def _same_physical_path(left: str, right: str) -> bool:
    return Path(left).expanduser().resolve(strict=False) == Path(
        right
    ).expanduser().resolve(strict=False)


def read_snippet_disk_snapshot(path: str | Path, trigger: str) -> SnippetSaveDiskState:
    """Read a stable file digest, fingerprint, body, and scope as one snapshot."""
    from sase.ace.tui.widgets.prompt_stack import SourceFingerprint
    from sase.core.snipstop_facade import snipstop_content_digest
    from sase.core.snippet_catalog_facade import load_snipstop_catalog

    file_path = Path(path).expanduser()
    for _attempt in range(3):
        try:
            before_stat = file_path.stat()
            before_bytes = file_path.read_bytes()
        except FileNotFoundError:
            try:
                file_path.stat()
            except FileNotFoundError:
                return SnippetSaveDiskState(
                    existing_body=None,
                    changed_on_disk=True,
                    current_fingerprint=None,
                    source_digest=snipstop_content_digest(b""),
                )
            continue

        catalog = load_snipstop_catalog(config_path=file_path)
        entry = next(
            (
                candidate
                for candidate in catalog.entries
                if candidate.trigger == trigger
            ),
            None,
        )
        try:
            after_bytes = file_path.read_bytes()
            after_stat = file_path.stat()
        except OSError:
            continue
        if before_bytes != after_bytes or (
            before_stat.st_mtime_ns,
            before_stat.st_size,
        ) != (after_stat.st_mtime_ns, after_stat.st_size):
            continue
        return SnippetSaveDiskState(
            existing_body=None if entry is None else entry.raw_template,
            changed_on_disk=False,
            current_fingerprint=SourceFingerprint(
                mtime_ns=after_stat.st_mtime_ns,
                size=after_stat.st_size,
                content_hash=hashlib.sha256(after_bytes).hexdigest(),
            ),
            source_digest=snipstop_content_digest(after_bytes),
            source_scope=None if entry is None else entry.scope,
        )
    raise OSError(f"{file_path} changed while reading snippet save state")


__all__ = [
    "SnippetSaveDiskState",
    "existing_snippet_names",
    "read_snippet_disk_snapshot",
    "write_snippet_sync",
]
