"""One hosted-page URL for every artifact ref a Links table renders.

Every managed Links / Referenced By renderer (plan and research Markdown,
companion pages, bead pages, and ``sase artifact doctor --fix``) resolves its
Artifact cell through :meth:`HostedLinkResolver.artifact_url`, which delegates
to :class:`HostedArtifactLinks` here. Keeping one dispatch is what makes the
same row render the same bytes from any workspace or machine.

Like the rest of the resolver this never raises (``TimeoutError`` excepted),
memoizes per resolver instance, and returns ``None`` instead of guessing.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sase._git_remote import git_remotes_match, github_blob_url
from sase.sdd._store_types import (
    BEADS_SIDECAR_ROLE,
    PLANS_SIDECAR_ROLE,
    document_sidecar_roles,
)
from sase.sdd.hosted_links import resolve_hosted_branch
from sase.sdd.plan_refs import PLAN_REFERENCE_KIND

if TYPE_CHECKING:
    from sase.agents_sync.git import GitRunner
    from sase.artifact_ref_models import ArtifactRefContext
    from sase.bead.cross_project import RecordedBeadsRepository
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.sdd.hosted_links import HostedLinkResolver
    from sase.sdd.store import SddStore

# GitHub serves ``HEAD`` as the repository's default branch. Sidecar document
# links and other projects' bead pages always use it so the rendered URL never
# depends on whether, or on which branch, this machine cloned that sidecar.
SIDECAR_DOCUMENT_BRANCH = "HEAD"

_PLAN_KINDS = frozenset({PLAN_REFERENCE_KIND, PLANS_SIDECAR_ROLE})


class HostedArtifactLinks:
    """Per-resolver dispatch from artifact refs to hosted page URLs."""

    def __init__(
        self,
        links: HostedLinkResolver,
        store: SddStore,
        *,
        git_runner: GitRunner,
    ) -> None:
        self._links = links
        self._store = store
        self._git_runner = git_runner
        self._urls: dict[str, str | None] = {}
        self._branches: dict[Path, str | None] = {}
        self._context: ArtifactRefContext | None = None
        self._context_resolved = False
        self._local_bead_prefix: str | None = None
        self._local_bead_prefix_resolved = False
        self._beads_repositories: dict[str, RecordedBeadsRepository | None] = {}

    def url(self, artifact_ref: str) -> str | None:
        """Return *artifact_ref*'s hosted page URL, or ``None`` when it has none."""

        key = artifact_ref.strip()
        if key not in self._urls:
            try:
                self._urls[key] = self._resolve(key)
            except TimeoutError:
                raise
            except Exception:
                self._urls[key] = None
        return self._urls[key]

    def _resolve(self, artifact_ref: str) -> str | None:
        from sase.artifact_ref_operations import parse_artifact_ref

        # A fragment never changes which page hosts the artifact.
        base = artifact_ref.partition("#")[0].strip()
        if not base:
            return None
        parsed = parse_artifact_ref(base)
        payload = parsed.payload
        if parsed.kind_type == "document":
            return self._document_url(parsed.kind, payload.path or "")
        if parsed.kind_type == "bead":
            return self._bead_url(payload.id) if payload.id else None
        if parsed.kind_type == "agent":
            return self._links.agent_url(payload.name) if payload.name else None
        if parsed.kind_type in {"stitch", "commit"}:
            return self._commit_url(payload.repo, payload.sha)
        # ``file:``, patch, goal, chat, and bug refs have no hosted page.
        return None

    def _bead_url(self, bead_id: str) -> str | None:
        """Return the page in the beads repository of the project that owns it.

        An ID no enabled project claims stays unlinked: a page in this
        project's repository would be a dead link.
        """

        from sase.bead.cross_project import bead_id_prefix
        from sase.bead_pages.paths import bead_page_path

        prefix = bead_id_prefix(bead_id)
        # Only a full ID can name another project's bead.
        if prefix is None or prefix == self._local_prefix():
            return self._links.bead_url(bead_id)
        repository = self._beads_repository(prefix)
        if repository is None:
            return None
        # This project's earlier names still lead to its own pages.
        local_remote = self._store.beads_remote_url
        if local_remote and git_remotes_match(repository.remote_url, local_remote):
            return self._links.bead_url(bead_id)
        return github_blob_url(
            repository.remote_url,
            provider=repository.provider,
            branch=SIDECAR_DOCUMENT_BRANCH,
            path=bead_page_path(bead_id),
        )

    def _local_prefix(self) -> str | None:
        """Return the prefix this project's own bead store records."""

        if not self._local_bead_prefix_resolved:
            from sase.bead.cross_project import stored_issue_prefix

            self._local_bead_prefix_resolved = True
            self._local_bead_prefix = stored_issue_prefix(
                self._store.kind_root(BEADS_SIDECAR_ROLE)
            )
        return self._local_bead_prefix

    def _beads_repository(self, prefix: str) -> RecordedBeadsRepository | None:
        """Look up each prefix's owning project once per resolver."""

        if prefix not in self._beads_repositories:
            from sase.bead.cross_project import recorded_beads_repository_for_prefix

            try:
                repository = recorded_beads_repository_for_prefix(prefix)
            except TimeoutError:
                raise
            except Exception:
                repository = None
            self._beads_repositories[prefix] = repository
        return self._beads_repositories[prefix]

    def _document_url(self, kind: str, path: str) -> str | None:
        if not path:
            return None
        if kind in _PLAN_KINDS:
            return self._links.plan_url(f"{kind}:{path}")
        if not document_sidecar_roles((kind,)):
            return None
        if self._store.is_sidecar_storage:
            return self._sidecar_document_url(kind, path)
        return self._checkout_document_url(kind, path)

    def _sidecar_document_url(self, kind: str, path: str) -> str | None:
        store = self._store
        # Only a recorded role has a sidecar; ``job:`` and other unrecorded
        # kinds therefore stay unlinked.
        if kind not in store.sidecar_remote_urls:
            return None
        remote_url = store.remote_url_for_kind(kind)
        if not remote_url:
            return None
        # A sidecar role's documents live at its repository root, so the ref
        # path is already repository-relative and no local clone is needed.
        return github_blob_url(
            remote_url,
            provider=store.provider,
            branch=SIDECAR_DOCUMENT_BRANCH,
            path=path,
        )

    def _checkout_document_url(self, kind: str, path: str) -> str | None:
        store = self._store
        kind_root = store.kind_root(kind).expanduser().resolve(strict=False)
        repo_root = store.repo_root_for_kind(kind).expanduser().resolve(strict=False)
        # Without a recorded sidecar, the role is one this checkout stores.
        if not kind_root.is_dir() or not kind_root.is_relative_to(repo_root):
            return None
        relpath = (kind_root / path).relative_to(repo_root).as_posix()
        branch = self._branch(repo_root)
        if branch is None:
            return None
        return self._links.blob_url_for_repository(repo_root, branch, relpath)

    def _branch(self, repo_root: Path) -> str | None:
        if repo_root not in self._branches:
            self._branches[repo_root] = resolve_hosted_branch(
                repo_root,
                git_runner=self._git_runner,
            )
        return self._branches[repo_root]

    def _commit_url(self, repo: str | None, sha: str | None) -> str | None:
        if not sha:
            return None
        if not repo:
            return self._links.commit_url(sha)
        checkout = self._repository_checkout(repo)
        if checkout is None:
            return None
        return self._links.commit_url_for_repository(checkout, sha)

    def _repository_checkout(self, repo: str) -> Path | None:
        """Resolve *repo* through the inventory ``@stitch`` prompt refs use."""

        from sase.artifact_ref_prompt_resolution import repository_for_ref

        context = self._repository_context()
        if context is None:
            return None
        repository = repository_for_ref(repo, context)
        if repository is None:
            return None
        if repository.checkout_path is not None:
            return repository.checkout_path
        return next(
            (path for path in repository.checkout_paths if path.exists()),
            None,
        )

    def _repository_context(self) -> ArtifactRefContext | None:
        if not self._context_resolved:
            from sase.artifact_ref_context import launch_artifact_ref_context

            self._context_resolved = True
            try:
                self._context = launch_artifact_ref_context(is_home_mode=False)
            except TimeoutError:
                raise
            except Exception:
                self._context = None
        return self._context


def foreign_agent_page_path(
    agent_name: str,
    snapshot: AgentIdentitySnapshot,
    *,
    agents_sidecar: Path | None,
) -> str | None:
    """Return the agents-sidecar page path for an agent another machine owns.

    Only names under a *known* foreign owner root resolve; any other name
    returns ``None``. Candidates follow the same order as current-owner
    agents: an agent-session page, then a legacy family redirect, whichever
    exists in the local agents-sidecar clone, else the agent link target.
    """

    from sase.core.agent_identity_facade import (
        AgentOwnerIdentity,
        AgentSessionNameKind,
        agent_link_target,
        foreign_agent_owner_root,
        globalize_agent_name,
        parse_agent_session_name,
    )
    from sase.sase_agent import (
        agent_session_page_path,
        legacy_agent_family_redirect_path,
    )

    current = snapshot.owner
    if current is None:
        return None
    root = foreign_agent_owner_root(agent_name, snapshot)
    if root is None or not agent_name.startswith(f"{root}."):
        return None
    local_name = agent_name[len(root) + 1 :]
    if not local_name:
        return None
    username, separator, machine = root.partition(".")
    # A bare machine root is a sibling machine of the current user.
    owner = (
        AgentOwnerIdentity(username, machine)
        if separator
        else AgentOwnerIdentity(current.username, root)
    )
    target = agent_link_target(local_name, owner, snapshot).path
    if agents_sidecar is None:
        return target
    if parse_agent_session_name(local_name, snapshot).kind is (
        AgentSessionNameKind.MEMBER
    ):
        return target
    global_name = globalize_agent_name(local_name, owner)
    for candidate in (
        agent_session_page_path(global_name),
        legacy_agent_family_redirect_path(global_name),
    ):
        if (agents_sidecar / candidate).is_file():
            return candidate
    return target


__all__ = [
    "SIDECAR_DOCUMENT_BRANCH",
    "HostedArtifactLinks",
    "foreign_agent_page_path",
]
