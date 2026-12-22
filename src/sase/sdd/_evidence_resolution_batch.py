"""Deadline, cached project state, and probes shared by one evidence batch."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
import subprocess
import time
from typing import Any

from sase.project_display_names import ProjectRefDisplaySnapshot
from sase.repo_inventory import RepoRecord
from sase.sdd._evidence_resolution_fetches import DeferredFetch, EvidenceFetches
from sase.sdd._evidence_resolution_types import EvidenceProject
from sase.sdd.evidence_resolution_commits import CommitCheck, check_project_commit
from sase.sdd.evidence_resolution_documents import DocumentCheck, check_document
from sase.sdd.evidence_resolution_git import EvidenceGitRunner, run_checked_git
from sase.sdd.hosted_links import HostedLinkResolver
from sase.sdd.store import SddStore
from sase.workspace_provider.store import PRIMARY_WORKSPACE_NUM


class EvidenceBatch:
    """Probe existing project records and clones under one shared deadline."""

    def __init__(
        self,
        projects: Mapping[str, EvidenceProject],
        display: ProjectRefDisplaySnapshot,
        *,
        timeout: float,
        git_runner: EvidenceGitRunner,
        store_loader: Callable[[Path, int], SddStore],
        inventory_loader: Callable[..., Any],
    ) -> None:
        self.projects = dict(projects)
        self.display = display
        self.deadline = time.monotonic() + timeout
        self.git_runner = git_runner
        self.store_loader = store_loader
        self.inventory_loader = inventory_loader
        self._fetches = EvidenceFetches()
        self._stores: dict[str, SddStore | None] = {}
        self._hosted_links: dict[str, HostedLinkResolver | None] = {}
        self._inventories: dict[str, tuple[RepoRecord, ...] | None] = {}

    def fetch_deferred(
        self, project: EvidenceProject, defer: list[DeferredFetch]
    ) -> None:
        """Fetch the clones one resolution round deferred, run project first."""
        self._fetches.fetch_deferred(
            project.key,
            defer,
            git_runner=self.git_runner,
            remaining_timeout=self._remaining,
        )

    def check_document(
        self,
        project: EvidenceProject,
        kind: str,
        path: str,
        reference: str,
        defer: list[DeferredFetch] | None = None,
    ) -> DocumentCheck:
        """Verify one document against one project's recorded store."""
        return check_document(
            self.store(project),
            kind,
            path,
            current_url=self.hosted_link(project, reference),
            git_runner=self.git_runner,
            remaining_timeout=self._remaining,
            fetched_clones=self._fetches.fetched_documents,
            failed_clones=self._fetches.failed_documents,
            defer=defer,
            project_key=project.key,
        )

    def check_commit(
        self,
        project: EvidenceProject,
        sha: str,
        repo_name: str | None,
        defer: list[DeferredFetch] | None = None,
    ) -> CommitCheck:
        """Look for one commit in one project's inventoried repositories."""
        inventory_error = False
        if project.key not in self._inventories:
            try:
                inventory = self.inventory_loader(project=project.key)
                self._inventories[project.key] = tuple(inventory.records)
            except Exception:
                self._inventories[project.key] = None
                inventory_error = True
        records = self._inventories[project.key]
        return check_project_commit(
            project.key,
            sha,
            repo_name,
            records=records,
            inventory_error=inventory_error or records is None,
            git_runner=self.git_runner,
            remaining_timeout=self._remaining,
            fetched_repos=self._fetches.fetched_commits,
            failed_fetches=self._fetches.failed_commits,
            defer=defer,
        )

    def commit_owner_records(self, project: EvidenceProject) -> tuple[RepoRecord, ...]:
        """Return a project's inventory, reloading one cached as empty or failed."""
        records = self._inventories.get(project.key)
        if not records:
            try:
                inventory = self.inventory_loader(project=project.key)
                records = tuple(inventory.records)
            except Exception:
                records = ()
            self._inventories[project.key] = records
        return records

    def store(self, project: EvidenceProject) -> SddStore | None:
        """Load and cache the project's SDD store, or ``None`` if unavailable."""
        if project.key not in self._stores:
            if project.workspace is None:
                self._stores[project.key] = None
            else:
                try:
                    self._stores[project.key] = self.store_loader(
                        project.workspace,
                        PRIMARY_WORKSPACE_NUM,
                    )
                except Exception:
                    self._stores[project.key] = None
        return self._stores[project.key]

    def hosted_link(self, project: EvidenceProject, reference: str) -> str | None:
        """Return the unpinned hosted URL for a reference, if one exists."""
        if project.key not in self._hosted_links:
            store = self.store(project)
            if store is None:
                self._hosted_links[project.key] = None
            else:
                try:
                    self._hosted_links[project.key] = HostedLinkResolver(
                        store,
                        project=project.key,
                        primary_root=project.workspace,
                        git_runner=self._run_hosted_link_git,
                    )
                except Exception:
                    self._hosted_links[project.key] = None
        links = self._hosted_links[project.key]
        if links is None:
            return None
        try:
            return links.artifact_url(reference)
        except Exception:
            return None

    def _run_hosted_link_git(
        self,
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[str]:
        return run_checked_git(
            self.git_runner,
            cwd,
            args,
            network=network,
            op=op,
            remaining_timeout=self._remaining,
        )

    def _remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())


__all__ = ["EvidenceBatch"]
