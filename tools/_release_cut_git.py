#!/usr/bin/env python3
"""Local git work for ``tools/release_cut``: build a candidate, copy it back.

Nothing here talks to GitHub or PyPI. A frozen commit is built with
``git merge-tree`` and ``git commit-tree``, so no working tree or clone is
touched and the same inputs always give the same commit ID. That lets a person
approve an exact SHA that the dry run printed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


PYPI_INDEX = "https://pypi.org/simple/"
CONFIG_FILE = "release-please-config.json"
MANIFEST_FILE = ".release-please-manifest.json"
ANNOUNCE_FILE = "docs/overrides/generated/release_announce.html"
LOCK_FILE = "uv.lock"
PYPROJECT_FILE = "pyproject.toml"
INIT_FILE = "src/sase/__init__.py"
CHANGELOG_FILE = "CHANGELOG.md"

#: The files a release commit changes. ``copy-back`` applies exactly these.
VERSION_FILES = (
    MANIFEST_FILE,
    CHANGELOG_FILE,
    ANNOUNCE_FILE,
    PYPROJECT_FILE,
    INIT_FILE,
    LOCK_FILE,
)
#: Rebuilt by their own tools after the merge, so a conflict is harmless.
GENERATED_FILES = (ANNOUNCE_FILE, LOCK_FILE)

_GIT_LOCATION_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)
_LAST_SHA_RE = re.compile(r'("last-release-sha"\s*:\s*")[^"]*(")')
_BOOTSTRAP_RE = re.compile(r'^(\s*)"bootstrap-sha"\s*:\s*"[^"]*",\n', re.MULTILINE)
_CHERRY_PICKED_RE = re.compile(
    r"^\(cherry picked from commit ([0-9a-fA-F]{40,64})\)[ \t\r]*$",
    re.MULTILINE,
)

RunTool = Callable[[Sequence[str], Path, Mapping[str, str]], str]


class CutRefused(Exception):
    """A release rule says no. Nothing was changed."""


class CutError(Exception):
    """A command or a read failed, so the answer is unknown."""


class Repo:
    """One local checkout and its remote."""

    def __init__(self, root: Path, remote: str = "origin") -> None:
        self.root = root
        self.remote = remote

    def run(
        self,
        *args: str,
        env: Mapping[str, str] | None = None,
        ok_codes: Sequence[int] = (0,),
    ) -> subprocess.CompletedProcess[bytes]:
        """Run git without hooks, prompts or an inherited repository."""
        merged = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
        merged.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
        merged.update(env or {})
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "color.ui=false", *args],
            cwd=self.root,
            env=merged,
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode not in ok_codes:
            detail = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
            raise CutError(f"git {args[0]} failed: {detail or result.returncode}")
        return result

    def text(self, *args: str, env: Mapping[str, str] | None = None) -> str:
        return self.run(*args, env=env).stdout.decode("utf-8").strip()

    def lines(self, *args: str) -> list[str]:
        return [line for line in self.text(*args).splitlines() if line]

    def fetch(self) -> None:
        """Refresh master, the release branches and the release tags."""
        tracking = f"refs/remotes/{self.remote}"
        self.run(
            "fetch",
            "--quiet",
            "--no-tags",
            self.remote,
            f"+refs/heads/master:{tracking}/master",
            f"+refs/heads/release/*:{tracking}/release/*",
            f"+refs/heads/release-please--*:{tracking}/release-please--*",
            "refs/tags/v*:refs/tags/v*",
        )

    def remote_refs(self, *patterns: str) -> dict[str, str]:
        """Live refs on the remote, by full name."""
        found = self.lines("ls-remote", "--refs", self.remote, *patterns)
        pairs = (line.split("\t", 1) for line in found)
        return {name: sha for sha, name in pairs}

    def resolve(self, revision: str) -> str | None:
        """Full commit SHA for *revision*, or ``None`` when it is unknown."""
        result = self.run(
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{revision}^{{commit}}",
            ok_codes=(0, 1, 128),
        )
        return result.stdout.decode().strip() or None

    def require_commit(self, revision: str) -> str:
        sha = self.resolve(revision)
        if sha is None:
            raise CutRefused(f"{revision} is not a commit in this checkout")
        return sha

    def merge_base(self, left: str, right: str) -> str:
        result = self.run("merge-base", left, right, ok_codes=(0, 1))
        base = result.stdout.decode().strip()
        if not base:
            raise CutRefused(f"{left} and {right} share no history")
        return base

    def is_ancestor(self, older: str, newer: str) -> bool:
        result = self.run("merge-base", "--is-ancestor", older, newer, ok_codes=(0, 1))
        return result.returncode == 0

    def show(self, commit: str, path: str) -> bytes:
        return self.run("show", f"{commit}:{path}").stdout

    def show_text(self, commit: str, path: str) -> str:
        return self.show(commit, path).decode("utf-8")

    def count(self, older: str, newer: str) -> int:
        return int(self.text("rev-list", "--count", f"{older}..{newer}"))

    def missing_commits(self, candidate: str, master: str) -> list[str]:
        """Commits on *master* whose change is not in *candidate*, oldest first."""
        return [
            line[2:]
            for line in self.lines("cherry", candidate, master)
            if line.startswith("+ ")
        ]

    def subjects(self, commits: Sequence[str]) -> list[str]:
        if not commits:
            return []
        return self.lines("log", "--no-walk=unsorted", "--format=%h %s", *commits)

    def differs(self, left: str, right: str, paths: Sequence[str]) -> list[str]:
        return self.lines("diff", "--name-only", left, right, "--", *paths)

    def own_files(self, commit: str) -> list[str]:
        """Paths changed by *commit* itself, keeping both sides of a rename."""
        raw = self.run(
            "show",
            "--format=",
            "--name-only",
            "--no-renames",
            "--remerge-diff",
            "-z",
            commit,
        ).stdout
        return [os.fsdecode(part) for part in raw.split(b"\0") if part]

    def push_new_ref(self, sha: str, ref: str) -> None:
        """Create *ref* at *sha*, and fail if it already exists."""
        self.run(
            "push",
            "--porcelain",
            "--no-follow-tags",
            f"--force-with-lease={ref}:",
            self.remote,
            f"{sha}:{ref}",
        )
        actual = self.remote_refs(ref).get(ref)
        if actual != sha:
            raise CutError(f"{ref} is at {actual} after the push, expected {sha}")

    def _pick_tree(self, onto: str, commit: str) -> str:
        """Replay one-parent *commit* onto *onto* and return the resulting tree ID."""
        parents = self.text("show", "-s", "--format=%P", commit).split()
        if len(parents) != 1:
            raise CutRefused(f"cannot pick {commit}: it is not a one-parent commit")
        merged = self.run(
            "merge-tree",
            "--write-tree",
            "--name-only",
            f"--merge-base={parents[0]}",
            onto,
            commit,
            ok_codes=(0, 1),
        )
        output = merged.stdout.decode("utf-8", "replace").splitlines()
        if merged.returncode == 1:
            names = output[1 : output.index("")] if "" in output else output[1:]
            raise CutRefused(
                f"{commit[:10]} does not apply to {onto[:10]}: conflicts in "
                f"{', '.join(names)}"
            )
        return output[0]

    def is_clean_pick(self, commit: str, parent: str, master: str, path: str) -> bool:
        """True when *commit* matches a clean replay of a commit on *master*."""
        target = self.text("rev-parse", f"{commit}^{{tree}}")
        tried: set[str] = set()

        def matches(original: str) -> bool:
            if original in tried:
                return False
            tried.add(original)
            try:
                return self._pick_tree(parent, original) == target
            except CutRefused:
                return False

        message = self.text("show", "-s", "--format=%B", commit)
        for hint in _CHERRY_PICKED_RE.findall(message):
            original = self.resolve(hint)
            if original is not None and self.is_ancestor(original, master):
                if matches(original):
                    return True

        candidates = self.lines(
            "rev-list",
            "--full-history",
            "--no-merges",
            f"{parent}..{master}",
            "--",
            f":(literal){path}",
        )
        return any(matches(original) for original in candidates)

    def pick(self, onto: str, commit: str) -> str:
        """Cherry-pick *commit* onto *onto* and return the new commit."""
        tree = self._pick_tree(onto, commit)
        fields = self.text(
            "show",
            "-s",
            "--format=%an%x00%ae%x00%ad%x00%cn%x00%ce%x00%cd",
            "--date=raw",
            commit,
        ).split("\0")
        keys = [
            f"GIT_{role}_{part}"
            for role in ("AUTHOR", "COMMITTER")
            for part in ("NAME", "EMAIL", "DATE")
        ]
        message = self.text("show", "-s", "--format=%B", commit)
        # Reusing the original dates keeps the new commit ID reproducible.
        return self.text(
            "commit-tree",
            tree,
            "-p",
            onto,
            "-m",
            f"{message}\n\n(cherry picked from commit {commit})",
            env=dict(zip(keys, fields, strict=True)),
        )


def dependency_version(pyproject_text: str) -> str | None:
    """The exact ``sase-core-rs`` pin, or ``None`` when it is not exact."""
    match = re.search(r'"sase-core-rs==(\d+(?:\.\d+)*)"', pyproject_text)
    return match.group(1) if match else None


def manifest_version(text: str) -> str:
    version = json.loads(text).get(".")
    if not isinstance(version, str) or not re.fullmatch(r"\d+(\.\d+)*", version):
        raise CutError(f"{MANIFEST_FILE} has no '.' version")
    return version


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def last_release_sha(config_text: str) -> str | None:
    value = json.loads(config_text).get("last-release-sha")
    return value if isinstance(value, str) and value else None


def set_last_release_sha(config_text: str, sha: str) -> str:
    """Set the key without reformatting the rest of the file."""
    if last_release_sha(config_text) is not None:
        updated = _LAST_SHA_RE.sub(rf"\g<1>{sha}\g<2>", config_text, count=1)
    else:
        updated = _BOOTSTRAP_RE.sub(
            rf'\g<0>\g<1>"last-release-sha": "{sha}",' + "\n", config_text, count=1
        )
    if last_release_sha(updated) != sha:
        raise CutRefused(f"cannot find where to set last-release-sha in {CONFIG_FILE}")
    return updated


@dataclass(frozen=True)
class CopyBack:
    """The seven files as they will be after ``copy-back``."""

    version: str
    frozen: str
    base: str
    contents: dict[str, bytes]
    changed: tuple[str, ...]
    regenerated: tuple[str, ...]
    kept: tuple[str, ...]


def plan_copy_back(repo: Repo, tag: str) -> CopyBack:
    """Merge the frozen commit's version files into the working tree's copies.

    Every file is merged in memory first, so a refusal leaves the tree alone.
    """
    frozen = repo.require_commit(f"refs/tags/{tag}")
    base = repo.merge_base(frozen, "HEAD")
    if base == frozen:
        raise CutRefused(f"{tag} is already in this branch's history; nothing to copy")
    version = manifest_version(repo.show_text(frozen, MANIFEST_FILE))
    if tag != f"v{version}":
        raise CutRefused(f"{tag} holds version {version}")
    current = manifest_version((repo.root / MANIFEST_FILE).read_text("utf-8"))
    if version_key(current) >= version_key(version):
        raise CutRefused(f"the working tree is already at {current}")
    touched = (*VERSION_FILES, CONFIG_FILE)
    dirty = repo.lines("status", "--porcelain", "--", *touched)
    if dirty:
        raise CutRefused(f"uncommitted changes in the version files: {dirty}")

    contents: dict[str, bytes] = {}
    kept: list[str] = []
    conflicts: list[str] = []
    for path in VERSION_FILES:
        ours = (repo.root / path).read_bytes()
        original, theirs = repo.show(base, path), repo.show(frozen, path)
        if ours == original:
            contents[path] = theirs
            continue
        merged, clean = _merge_file(repo, ours, original, theirs)
        if not clean and path in GENERATED_FILES:
            merged = ours
        elif not clean and path == PYPROJECT_FILE:
            # master may have moved a dependency on; its newer line wins.
            merged, clean = _merge_file(repo, ours, original, theirs, "--ours")
            kept.append(path)
        elif not clean:
            conflicts.append(path)
        contents[path] = merged
    if conflicts:
        raise CutRefused(f"master changed the same lines in {', '.join(conflicts)}")
    if f'\nversion = "{version}"\n'.encode() not in contents[PYPROJECT_FILE]:
        raise CutRefused(f"{PYPROJECT_FILE} would not end up at version {version}")
    config = (repo.root / CONFIG_FILE).read_text("utf-8")
    contents[CONFIG_FILE] = set_last_release_sha(config, base).encode()
    changed = tuple(p for p in touched if contents[p] != (repo.root / p).read_bytes())
    return CopyBack(
        version, frozen, base, contents, changed, GENERATED_FILES, tuple(kept)
    )


def apply_copy_back(repo: Repo, plan: CopyBack, run_tool: RunTool) -> None:
    """Write the files, then let uv and the docs renderer finish theirs."""
    for path in plan.changed:
        (repo.root / path).write_bytes(plan.contents[path])
    # The public index keeps mirror URLs out of the lock file.
    run_tool(["uv", "lock"], repo.root, {"UV_DEFAULT_INDEX": PYPI_INDEX})
    renderer = str(repo.root / "tools" / "render_applicability")
    run_tool([sys.executable, renderer], repo.root, {})


def _merge_file(
    repo: Repo, ours: bytes, original: bytes, theirs: bytes, *flags: str
) -> tuple[bytes, bool]:
    with tempfile.TemporaryDirectory(prefix="release-cut-") as tmp:
        paths = [Path(tmp) / name for name in ("ours", "base", "theirs")]
        for path, data in zip(paths, (ours, original, theirs), strict=True):
            path.write_bytes(data)
        # The exit code is the number of conflicts, capped at 127.
        result = repo.run(
            "merge-file", "-p", *flags, *map(str, paths), ok_codes=range(128)
        )
    return result.stdout, result.returncode == 0
