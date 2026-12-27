"""Whether an agent could do its work now, before anything is started for it.

Right after a boot the network can be down, and a login can still be locked. An
agent that starts then would fail and be lost for good, so it stays down with the
reason and is asked about again later.

Every answer is ``None`` if nothing is in the way, and otherwise the reason in
words. No question waits for a person or takes longer than its time limit. What
cannot be found out about the network, a Git login or a bead store is in the way
as well. One :class:`Readiness` asks everything once, for as long as one pass of
a caller takes.
"""

from __future__ import annotations

import errno
import logging
import os
import socket
import subprocess
import sys
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

_GIT_SECONDS = 15.0
_GITHUB_HOST = "github.com"
#: Addresses that are reserved for documentation, so nobody has them.
_FAR_AWAY = (
    (socket.AF_INET, "192.0.2.1"),
    (socket.AF_INET6, "2001:db8::1"),
)

type _Blocker = str | None


class Readiness:
    """What work needs from outside this machine, as this process sees it.

    The service runs the jobs and starts the agents, so the environment of a job
    is the one that the agents get.
    """

    def __init__(self) -> None:
        self._network = cache(_network_blocker)
        self._remotes = cache(_remote_blocker)
        self._providers = cache(_provider_blocker)
        self._beads = cache(_bead_store_blocker)

    def of_git(self, *checkouts: str | Path | None) -> _Blocker:
        """Ask the remote of the first of *checkouts* that is there.

        A checkout without a hosted remote needs nothing.
        """
        for checkout in checkouts:
            if checkout is not None and Path(checkout).is_dir():
                remote = _origin_of(checkout)
                if remote is None:
                    return None
                return self._network() or self._remotes(remote)
        return None

    def of_provider(self, provider: str) -> _Blocker:
        """Ask whether *provider* is installed here and has a login.

        A limit on its use is not asked about, because the agent waits for that
        by itself.
        """
        if (blocker := self._providers(provider)) is not None:
            return blocker
        return self._network() if _needs_login(provider) else None

    def of_beads(self, project: str) -> _Blocker:
        """Bring the beads of *project* up to date, as a reader here sees them."""
        return self._beads(project)


# --- Network and Git --------------------------------------------------------


def _network_blocker() -> _Blocker:
    """Ask the kernel for a way out. This sends nothing."""
    for family, address in _FAR_AWAY:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.connect((address, 9))
            return None
        except OSError as error:
            if error.errno in {errno.EPERM, errno.EACCES}:
                # A rule about this address says nothing about others.
                return None
    return "the network is down"


def _origin_of(checkout: str | Path) -> str | None:
    """Return the URL that Git uses for ``origin``, if that is another host."""
    from sase._git_remote import parse_hosted_git_remote

    result = _git("-C", str(checkout), "remote", "get-url", "origin")
    url = "" if result is None or result.returncode else result.stdout.strip()
    return url if url and parse_hosted_git_remote(url) is not None else None


def _remote_blocker(url: str) -> _Blocker:
    from sase._git_remote import is_http_git_remote, parse_hosted_git_remote
    from sase.service import ssh_agent

    remote = parse_hosted_git_remote(url)
    host = url if remote is None else remote.host
    if host == _GITHUB_HOST and not is_http_git_remote(url):
        answer = ssh_agent.probe_git_remote_auth(os.environ)
        if answer == "ready":
            return None
        if answer == "denied":
            return f"{host} refuses the Git login of the SASE service"
        return f"{host} cannot be reached"
    result = _git("ls-remote", "--quiet", url, "HEAD")
    if result is not None and result.returncode == 0:
        return None
    return f"Git cannot read from {host}"


def _git(*arguments: str) -> subprocess.CompletedProcess[str] | None:
    """Run Git without a prompt. ``None`` means that there was no answer."""
    from sase.workspace_provider.utils import non_interactive_git_env

    try:
        return subprocess.run(
            ["git", *arguments],
            env=non_interactive_git_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_GIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


# --- The provider -----------------------------------------------------------


def _provider_blocker(provider: str) -> _Blocker:
    from sase.llm_provider.registry import provider_routing_facts

    facts = provider_routing_facts(provider)
    if not (facts["registered"] and facts["cli_available"]):
        return f"{provider} is not installed where the SASE service looks for it"
    if _needs_login(provider) and _has_login(provider) is False:
        return f"{provider} is not logged in"
    return None


def _needs_login(provider: str) -> bool:
    return not _login_metadata(provider)["auth_not_required"]


def _has_login(provider: str) -> bool | None:
    """Return whether there is a login for *provider*, or ``None`` if that does
    not show."""
    from sase.llm_provider.auth_evidence import expand_evidence_path

    login = _login_metadata(provider)
    if any(os.environ.get(name, "").strip() for name in login["api_key_env_vars"]):
        return True
    paths = [
        path
        for pattern in login["credential_paths"]
        if (path := expand_evidence_path(pattern, env=os.environ)) is not None
    ]
    try:
        if any(path.exists() for path in paths):
            return True
    except OSError:
        return None
    # A login can be in the keychain of a Mac, or a provider names no file.
    return None if not paths or sys.platform == "darwin" else False


def _login_metadata(provider: str) -> dict[str, Any]:
    from sase.llm_provider.auth_evidence import normalize_auth_evidence_metadata
    from sase.llm_provider.registry import get_llm_metadata_payload

    metadata = get_llm_metadata_payload().get("providers", {}).get(provider) or {}
    return normalize_auth_evidence_metadata(metadata.get("auth_evidence"))


# --- Beads ------------------------------------------------------------------


def _bead_store_blocker(project: str) -> _Blocker:
    try:
        problem = _refresh_beads(project)
    except Exception as error:  # noqa: BLE001 - whatever it was, nothing is known.
        _log.warning("Cannot refresh the beads of %s", project, exc_info=True)
        problem = str(error) or type(error).__name__
    if problem is None:
        return None
    return f"the beads of {project} cannot be brought up to date: {problem}"


def _refresh_beads(project: str) -> str | None:
    """Fetch what others changed. Return why it did not arrive, if it did not."""
    from sase._sidecar_auto_sync import sync_primary_sidecar_role
    from sase.bead._sync_diagnostics import is_in_tree_beads_dir
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.bead.sync import bead_refresh_mode, bead_store_git_root
    from sase.sdd._store_types import BEADS_SIDECAR_ROLE
    from sase.version._git import classify_git_upstream, fetch_git_upstream

    if bead_refresh_mode() == "off":
        return None
    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None or is_in_tree_beads_dir(beads_dir):
        # Without a store of its own, there is nothing to fetch for the beads.
        return None
    root = bead_store_git_root(beads_dir)
    if root is None:
        return None
    status = classify_git_upstream(root)
    if not status.has_upstream and not status.detached:
        return None
    try:
        fetch_git_upstream(status, run_git_fn=_within(_GIT_SECONDS))
    except subprocess.TimeoutExpired:
        return "Git gave no answer"
    except (OSError, subprocess.CalledProcessError):
        return "Git cannot fetch them"
    # The sync does not say if a fetch failed, so it only gets to move the clone.
    synced = sync_primary_sidecar_role(
        project, BEADS_SIDECAR_ROLE, require_auto_sync_opt_in=False
    )
    if synced.status == "not_configured":
        # SASE never moves this clone, so everybody here reads it as it is. The
        # agent would wait forever otherwise.
        return None
    return None if classify_git_upstream(root).behind == 0 else synced.detail


def _within(seconds: float) -> Callable[..., str]:
    from sase.version._git import run_git

    def run(root: Path, *arguments: str, **_options: object) -> str:
        return run_git(root, *arguments, timeout=seconds)

    return run


__all__ = ["Readiness"]
