#!/usr/bin/env python3
"""Release rules for ``tools/release_cut``: read the facts, name what blocks.

Reads go through the release steward's bounded, retrying transports. Every rule
returns plain sentences, so ``plan`` can list all of them at once and ``freeze``
and ``tag`` can refuse on the same list.
"""

from __future__ import annotations

import os
import re
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import _release_core as core
from _release_cut_git import (
    CHANGELOG_FILE,
    CONFIG_FILE,
    INIT_FILE,
    LOCK_FILE,
    MANIFEST_FILE,
    PYPROJECT_FILE,
    VERSION_FILES,
    CutError,
    CutRefused,
    Repo,
    dependency_version,
    last_release_sha,
    manifest_version,
)
from _release_watch_transport import (
    GithubTransport,
    PypiTransport,
    ReleaseTransportError,
    run_process,
)


DEFAULT_REPO = "sase-org/sase"
RELEASE_PR_BRANCH = "release-please--branches--master"
RELEASE_WORKFLOW = "release.yml"
STEWARD_WORKFLOW = "release-steward.yml"
CORE_PIN_FILE = "sase-core-revision.txt"
#: release-please reads this many commits; more would silently drop notes.
MAX_UNRELEASED = 500
#: A tag runs its own copy of these, so an old copy cannot be repaired later.
WORKFLOW_FILES = (
    ".github/workflows/release.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/build-core.yml",
)
REHEARSAL_JOBS = ("qualify", "exercise")
ACTIVE_RUN_STATES = ("in_progress", "queued", "requested", "waiting", "pending")
WRITE_TIMEOUT_SECONDS = 60.0

CoreCheck = Callable[[str, str], str]


@dataclass
class Services:
    """Everything outside the checkout. Tests replace these."""

    repo_name: str = DEFAULT_REPO
    github: Any = None
    pypi: Any = None
    urlopen: Callable[..., Any] = urllib.request.urlopen
    runner: Callable[..., Any] = run_process
    check_core: CoreCheck | None = None

    def __post_init__(self) -> None:
        self.github = self.github or GithubTransport(self.repo_name, runner=self.runner)
        self.pypi = self.pypi or PypiTransport(opener=self.urlopen)
        self.check_core = self.check_core or core_problem

    def get(self, path: str, **params: object) -> dict[str, Any]:
        payload = self.github.json(f"repos/{self.repo_name}/{path}", params=params)
        if not isinstance(payload, dict):
            raise CutError(f"GitHub {path} did not return an object")
        return payload

    def pages(self, path: str) -> list[Any]:
        return self.github.pages(f"repos/{self.repo_name}/{path}")

    def find(self, path: str) -> dict[str, Any] | None:
        """Like ``get``, but a 404 means the thing does not exist."""
        try:
            return self.get(path)
        except ReleaseTransportError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise

    def write(self, *args: str) -> str:
        """Run one ``gh`` command that changes GitHub. Never retried."""
        env = {"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_REPO": self.repo_name}
        result = self.runner(["gh", *args], timeout=WRITE_TIMEOUT_SECONDS, env=env)
        if result.returncode:
            detail = (result.stderr or result.stdout or "").strip()
            raise CutError(f"gh {' '.join(args[:2])} failed: {detail}")
        return result.stdout or ""


@dataclass(frozen=True)
class Candidate:
    """One commit that could become a release."""

    sha: str
    source: str
    base: str
    version: str
    previous: str
    core_version: str | None
    core_pin: str
    unreleased: int | None
    left_out: tuple[str, ...]
    picked: tuple[str, ...]
    problems: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass
class Report:
    """What one command found, and what it did or would do."""

    command: str
    fields: dict[str, Any] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)
    lists: dict[str, list[str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    following: list[str] = field(default_factory=list)
    executed: bool = False


def build_candidate(
    repo: Repo,
    services: Services,
    commit: str | None = None,
    picks: Sequence[str] = (),
) -> Candidate:
    """Read the release PR head (or *commit*), plus any picked repairs."""
    if commit is None:
        source = "release PR head"
        if picks:
            source += " plus picked repairs"
        start = repo.resolve(f"refs/remotes/{repo.remote}/{RELEASE_PR_BRANCH}")
        if start is None:
            raise CutRefused("there is no open release PR branch; pass --commit")
    else:
        source, start = f"--commit {commit[:10]}", repo.require_commit(commit)
    master = repo.require_commit(f"refs/remotes/{repo.remote}/master")
    base = repo.merge_base(start, master)

    sha, picked = start, []
    for pick in picks:
        original = repo.require_commit(pick)
        if not repo.is_ancestor(original, master):
            raise CutRefused(f"{pick} is not on master; land the repair there first")
        if original in repo.missing_commits(sha, original):
            sha = repo.pick(sha, original)
            picked.append(original)

    pyproject = repo.show_text(sha, PYPROJECT_FILE)
    version = manifest_version(repo.show_text(sha, MANIFEST_FILE))
    previous = manifest_version(repo.show_text(base, MANIFEST_FILE))
    core_version = dependency_version(pyproject)
    core_pin = repo.show_text(sha, CORE_PIN_FILE).strip()

    problems = _version_problems(repo, sha, version, previous, core_version)
    unreleased, start_problem = _unreleased(repo, base, previous)
    if start_problem:
        problems.append(start_problem)
    problems += _unlanded_problems(repo, sha, master)
    if unreleased is not None and unreleased > MAX_UNRELEASED:
        problems.append(
            f"{unreleased} commits are unreleased. release-please reads only "
            f"{MAX_UNRELEASED}, so the notes would be incomplete"
        )
    if core_version is not None:
        assert services.check_core is not None
        core_issue = services.check_core(core_pin, core_version)
        if core_issue:
            problems.append(core_issue)

    warnings = [
        f"master has a different {path}. The tag would keep this older copy; "
        "check whether it needs --pick"
        for path in repo.differs(sha, master, WORKFLOW_FILES)
    ]
    return Candidate(
        sha=sha,
        source=source,
        base=base,
        version=version,
        previous=previous,
        core_version=core_version,
        core_pin=core_pin,
        unreleased=unreleased,
        left_out=tuple(repo.subjects(repo.missing_commits(sha, master))),
        picked=tuple(picked),
        problems=tuple(problems),
        warnings=tuple(warnings),
    )


def _version_problems(
    repo: Repo, sha: str, version: str, previous: str, core_version: str | None
) -> list[str]:
    problems = []
    if version == previous:
        problems.append(f"{sha[:10]} has no version bump; it is still {version}")
    lock = {
        str(package.get("name")): str(package.get("version"))
        for package in tomllib.loads(repo.show_text(sha, LOCK_FILE)).get("package", [])
    }
    init = re.search(r'__version__ = "([^"]+)"', repo.show_text(sha, INIT_FILE))
    found = {
        PYPROJECT_FILE: tomllib.loads(repo.show_text(sha, PYPROJECT_FILE))["project"][
            "version"
        ],
        INIT_FILE: init.group(1) if init else None,
        LOCK_FILE: lock.get("sase"),
    }
    problems += [
        f"{path} says {value}, but the release is {version}"
        for path, value in found.items()
        if value != version
    ]
    if core_version is None:
        problems.append(f"{PYPROJECT_FILE} does not pin sase-core-rs to one version")
    elif lock.get("sase-core-rs") != core_version:
        problems.append(
            f"{LOCK_FILE} has sase-core-rs {lock.get('sase-core-rs')}, but "
            f"{PYPROJECT_FILE} pins {core_version}"
        )
    return problems


def _unlanded_problems(repo: Repo, sha: str, master: str) -> list[str]:
    """Commits in *sha* absent from *master* that change non-version files."""
    allowed = frozenset(VERSION_FILES)
    problems: list[str] = []
    for line in repo.lines("rev-list", "--reverse", "--parents", f"{master}..{sha}"):
        commit, *parents = line.split()
        if len(parents) >= 3:
            label = repo.subjects([commit])[0]
            problems.append(
                f"{label} is a merge with {len(parents)} parents, which Git cannot "
                "verify with --remerge-diff; rebuild the candidate from the release "
                "PR head with --pick"
            )
            continue
        extra = [path for path in repo.own_files(commit) if path not in allowed]
        if not extra:
            continue
        if len(parents) == 1 and repo.is_clean_pick(
            commit, parents[0], master, extra[0]
        ):
            continue
        label = repo.subjects([commit])[0]
        paths = ", ".join(extra)
        problems.append(
            f"{label} is not on master and changes {paths}, which copy-back would "
            "omit; land the repair on master first, then add it with --pick"
        )
    return problems


def _unreleased(repo: Repo, base: str, previous: str) -> tuple[int | None, str]:
    """Commits the next notes must cover, and any fault in where they start."""
    recorded = last_release_sha(repo.show_text(base, CONFIG_FILE))
    tagged = repo.resolve(f"refs/tags/v{previous}")
    expected = repo.merge_base(tagged, base) if tagged else recorded
    if expected is None:
        return None, f"cannot tell where {previous} was frozen: no tag, no record"
    count = repo.count(expected, base)
    if recorded != expected:
        return count, (
            f"last-release-sha is {(recorded or 'unset')[:10]}, but v{previous} was "
            f"frozen from {expected[:10]}; land its copy-back first"
        )
    return count, ""


def core_problem(pin: str, version: str) -> str:
    """Why the published core *version* cannot back a release, or ``""``.

    Same proof as the ``build`` job: the core tag contains the source pin, and
    PyPI has every file that tag promises.
    """
    try:
        core.prove_containment(pin, version)
        files = core.fetch_pypi_metadata().get("releases")
        suffixes = core.parse_expected_suffixes(core.github_workflow_text(version))
        published = files.get(version) if isinstance(files, Mapping) else None
        if core.complete_files_for_version(version, published, suffixes) is None:
            return f"sase-core-rs {version} is not completely published on PyPI"
    except core.ContainmentLag as exc:
        return f"the core pin is not in a published core: {exc.typed()}"
    except core.CoreEnsureError as exc:
        raise CutError(str(exc)) from exc
    return ""


def pypi_has_version(services: Services, version: str) -> bool:
    """Ask PyPI for one version. Only a clean 404 counts as absent."""
    url = f"https://pypi.org/pypi/sase/{version}/json"
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    try:
        with services.urlopen(request, timeout=20):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise CutError(f"cannot read {url}: HTTP {exc.code}") from exc
    except OSError as exc:
        raise CutError(f"cannot read {url}: {exc}") from exc


def existing_release_problems(
    repo: Repo, services: Services, version: str
) -> list[str]:
    """A version can be used once: tag, GitHub release and PyPI must be free."""
    tag, problems = f"v{version}", []
    if repo.remote_refs(f"refs/tags/{tag}"):
        problems.append(f"tag {tag} already exists")
    if any(item.get("tag_name") == tag for item in services.pages("releases")):
        problems.append(f"GitHub already has a release for {tag}")
    if pypi_has_version(services, version):
        problems.append(f"PyPI already has sase {version}")
    return problems


def steward_problems(services: Services) -> list[str]:
    """The steward may start its own release when it sees a new tag."""
    path = f"actions/workflows/{STEWARD_WORKFLOW}"
    state, problems = services.get(path).get("state"), []
    if not str(state).startswith("disabled"):
        problems.append(
            f"the release steward is {state}. Disable it first: "
            f"gh workflow disable {STEWARD_WORKFLOW}"
        )
    for status in ACTIVE_RUN_STATES:
        runs = services.get(f"{path}/runs", status=status, per_page=1)
        if runs.get("total_count") != 0:
            problems.append(f"a release steward run is {status}")
    return problems


def release_branches(repo: Repo, version: str) -> dict[str, str]:
    """Frozen branches for *version*: ``release/vX.Y.Z`` and its ``-N`` retries."""
    prefix = "refs/heads/"
    shape = re.compile(rf"release/v{re.escape(version)}(-\d+)?")
    refs = repo.remote_refs(f"{prefix}release/v{version}*")
    names = {name.removeprefix(prefix): sha for name, sha in refs.items()}
    return {name: sha for name, sha in names.items() if shape.fullmatch(name)}


def free_branch(branches: Mapping[str, str], version: str) -> str:
    name, retry = f"release/v{version}", 1
    while name in branches:
        retry += 1
        name = f"release/v{version}-{retry}"
    return name


def find_rehearsal(
    services: Services, sha: str, branches: Sequence[str]
) -> dict[str, Any] | None:
    """The newest run on *branches* whose required verdicts are green for *sha*.

    The run's own color is ignored: an advisory screenshot test can turn a good
    rehearsal red.
    """
    pages = services.pages(
        f"actions/workflows/{RELEASE_WORKFLOW}/runs?head_sha={quote(sha)}"
        "&event=workflow_dispatch"
    )
    for run in flatten(pages, "workflow_runs"):
        if run.get("head_sha") != sha or run.get("head_branch") not in branches:
            continue
        jobs = run_jobs(services, run["id"])
        if all(_green(jobs, name, sha) for name in REHEARSAL_JOBS):
            return run
    return None


def run_jobs(services: Services, run_id: int) -> list[dict[str, Any]]:
    """Jobs from a run's latest attempt."""
    return flatten(services.pages(f"actions/runs/{run_id}/jobs?filter=latest"), "jobs")


def flatten(pages: Sequence[Any], key: str) -> list[dict[str, Any]]:
    """Flatten object pages such as ``{"jobs": [...]}``."""
    return [item for page in pages for item in page.get(key, [])]


def _green(jobs: Sequence[Mapping[str, Any]], name: str, sha: str) -> bool:
    matches = [job for job in jobs if job.get("name") == name]
    return len(matches) == 1 and all(
        job.get("conclusion") == "success" and job.get("head_sha") == sha
        for job in matches
    )


def release_notes(repo: Repo, sha: str, version: str) -> str:
    """The changelog section for *version* at the frozen commit."""
    text = repo.show_text(sha, CHANGELOG_FILE)
    match = re.search(
        rf"^## \[{re.escape(version)}\].*?(?=^## \[|\Z)", text, re.MULTILINE | re.DOTALL
    )
    if match is None:
        raise CutRefused(f"{CHANGELOG_FILE} has no section for {version}")
    return match.group(0).strip() + "\n"


def repo_root(value: str | None) -> Path:
    root = Path(value or os.getcwd()).resolve()
    if not (root / CONFIG_FILE).is_file():
        raise CutRefused(f"{root} is not the root of a sase checkout")
    return root
