"""Capture a Git proposal without publishing a commit or discarding other work."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from sase.git_lock_retry import run_with_git_lock_retry
from sase.workspace_provider.utils import non_interactive_git_env


def _git(
    cwd: str, *args: str, index: Path | None = None, data: bytes | None = None
) -> bytes:
    env = non_interactive_git_env()
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    # The usual text runner normalizes CRLF and cannot represent arbitrary
    # bytes in text hunks. Keep the patch byte-exact through verification.
    command = ["git", *args]
    result, _ = run_with_git_lock_retry(
        lambda: subprocess.run(
            command, cwd=cwd, env=env, input=data, capture_output=True, timeout=300
        ),
        cwd=cwd,
        argv=command,
        env=env,
    )
    if result.returncode:
        raise RuntimeError(
            f"git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}"
        )
    return result.stdout


def _capture(cwd: str, paths: list[str]) -> bytes:
    with TemporaryDirectory() as directory:
        index = Path(directory) / "index"
        # Seed from the real index so even force-added ignored files survive.
        tree = _git(cwd, "write-tree").decode().strip()
        _git(cwd, "read-tree", tree, index=index)
        _git(cwd, "add", "-A", "--", *paths, index=index)
        return _git(
            cwd,
            "diff",
            "--cached",
            "--binary",
            "--full-index",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "HEAD",
            "--",
            *paths,
            index=index,
        )


def save_git_proposal(payload: dict, cwd: str) -> tuple[bool, str | None]:
    """Record the verified patch before cleaning only its own paths."""
    from sase.finalizers.commit_repair_markers import (
        load_commit_results,
        verified_proposal,
    )
    from sase.workflows.commit.commit_tracking import write_result_marker
    from sase.workflows.commit_utils.workspace import save_diff_bytes
    from sase.workspace_provider.snapshot import snapshot_git_repo

    paths = [f":(literal){path}" for path in payload.get("files") or []] or [":/"]
    paths.extend(
        f":(top,exclude,literal){path}" for path in payload.get("exclude") or []
    )
    try:
        artifacts = os.environ.get("SASE_ARTIFACTS_DIR")
        prior = None
        if artifacts:
            prior = verified_proposal(
                load_commit_results(Path(artifacts)),
                cwd=cwd,
                run_id=os.environ.get("SASE_AGENT_TIMESTAMP") or Path(artifacts).name,
                repo_name=os.environ.get("SASE_PROPOSAL_REPO") or Path(cwd).name,
                repository_digest=os.environ.get("SASE_PROPOSAL_DIGEST"),
            )
        patch = _capture(cwd, paths)
        if not patch:
            if prior is None:
                return False, "No changes to save as proposal diff"
            payload["_diff_sha256"] = prior["diff_sha256"]
            return True, str(prior["diff_path"])

        digest = hashlib.sha256(patch).hexdigest()
        if prior is not None and prior["diff_sha256"] == digest:
            path = Path(prior["diff_path"])
        else:
            name = (
                payload.get("name")
                or payload.get("_cl_name")
                or os.environ.get("SASE_AGENT_CL_NAME")
                or Path(cwd).name
            )
            path = save_diff_bytes(name, patch)
        if path.read_bytes() != patch:
            return False, f"Proposal diff failed read-back verification: {path}"

        snapshot_git_repo(
            cwd,
            workspace_dir=cwd,
            workspace_num=1,
            label="proposal",
            reason="preserve index and worktree before proposal cleanup",
            notify=False,
        )
        if _capture(cwd, paths) != patch:
            return False, f"Workspace changed while saving proposal: {path}"
        payload["_diff_sha256"] = digest
        if artifacts and not write_result_marker(
            "create_proposal", payload, str(path), str(path), None, commit_cwd=cwd
        ):
            return False, f"Could not record verified proposal: {path}"

        # Reverse the exact hunks instead of resetting the whole checkout.
        # This also removes new files, while preserving excluded paths.
        _git(cwd, "apply", "--reverse", "--whitespace=nowarn", data=patch)
        _git(cwd, "reset", "-q", "HEAD", "--", *paths)
        return True, str(path)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return False, f"Could not save or clean proposal: {exc}"
