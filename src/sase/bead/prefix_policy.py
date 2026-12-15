"""Issue-prefix derivation policy for bead stores.

The owning project is resolved in this order:

1. The process CWD. Sidecar bead stores materialize under ``~/.sase/...``,
   whose path says nothing about the owning project, while cwd-based
   project inference still resolves the invoking checkout's project. Do not
   "fix" this to use ``root_dir``-based inference instead: the cwd step must
   stay first.
2. The store path itself, only when the cwd names no project. Gate, bundle,
   and host processes often run from a cwd outside every checkout, yet a
   store under ``<workspace>/sase/repos/beads`` still sits inside the owning
   project's workspace. This is a fallback, not a replacement: a hidden
   ``~/.sase/...`` store resolves nothing here.
3. The store's git remote repo name, but only when it is a safe prefix. A
   sidecar remote such as ``dev--beads`` is rejected rather than trimmed:
   labels come from ``PROJECT_NAME``, never from provider naming
   conventions.
4. The store directory name.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from sase.bead.project_name import infer_project_name_from_cwd


def _is_safe_bead_prefix(prefix: str) -> bool:
    """Return whether *prefix* is safe to use as a bead issue prefix.

    Bead IDs must keep matching ``^[^\\s.]+-[0-9a-z]+(?:\\.\\d+)*$`` so agent
    names launched by ``sase bead work`` still resolve back to their bead, and
    ``--`` is the reserved agent-session separator, so a prefix containing it
    would make bead-named agents parse as agent-session members.
    """
    if not prefix:
        return False
    if any(char.isspace() for char in prefix):
        return False
    if "." in prefix or "/" in prefix or "\\" in prefix:
        return False
    if "--" in prefix:
        return False
    if prefix.endswith("-"):
        return False
    return True


def _owning_project_key(store_path: Path) -> str | None:
    """Return the ProjectSpec key that owns the bead store at *store_path*.

    The process cwd wins; the store path is consulted only when the cwd
    names no project (see the module docstring for why the order matters).
    """
    key = infer_project_name_from_cwd()
    if key:
        return key
    return infer_project_name_from_cwd(str(store_path))


def default_issue_prefix(root_dir: Path) -> str:
    """Return the default issue prefix for a bead store rooted at *root_dir*."""
    key = _owning_project_key(root_dir)
    if key:
        from sase.project_display_names import project_display_name_for

        label = project_display_name_for(key)
        if _is_safe_bead_prefix(label):
            return label
        if _is_safe_bead_prefix(key):
            return key

    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=False,
            cwd=root_dir,
        )
        if result.returncode == 0 and result.stdout.strip():
            url = result.stdout.strip()
            # Extract repo name from URL (handles both HTTPS and SSH)
            name = url.rstrip("/").rsplit("/", 1)[-1]
            if name.endswith(".git"):
                name = name[:-4]
            if _is_safe_bead_prefix(name):
                return name
    except FileNotFoundError:
        pass
    return root_dir.resolve().name


def stale_key_prefix_report(beads_dir: Path) -> tuple[str, str] | None:
    """Return ``(stored_prefix, corrected_prefix)`` for a key-leaked store.

    Returns ``None`` in every other case, including a deliberately customized
    prefix (``beads``, ``gold``, a legacy name): it cannot be distinguished
    from an intentional choice, so it must not be flagged.
    """
    from sase.bead.config import load_config

    stored = load_config(beads_dir).get("issue_prefix")
    if not isinstance(stored, str) or not stored:
        return None

    key = _owning_project_key(beads_dir)
    if key is None or stored != key:
        return None

    from sase.project_display_names import project_display_name_for

    label = project_display_name_for(key)
    if label == key or not _is_safe_bead_prefix(label):
        return None

    return stored, label


def repair_stale_key_prefix(beads_dir: Path) -> tuple[str, str] | None:
    """Rewrite a key-leaked issue prefix in place; return the repair tuple."""
    report = stale_key_prefix_report(beads_dir)
    if report is None:
        return None

    from sase.bead.config import load_config, save_config

    _stored, corrected = report
    config = load_config(beads_dir)
    config["issue_prefix"] = corrected
    save_config(beads_dir, config)
    return report
