"""Workspace plugin manager that delegates to pluggy hooks."""

import pluggy

from ._hookspec import (
    ExternalRepoCloneResult,
    LocalRepoCandidates,
    ParsedRepoRef,
    RepoCreateResult,
    RepoCreationForm,
    RepoProbe,
    ResolvedRef,
    SddSidecarPreflight,
    VcsRefNamespaces,
    VcsRepoCandidates,
    WorkflowMetadata,
)


class WorkspacePluginManager:
    """Wraps a :class:`pluggy.PluginManager` and delegates to workspace hooks.

    Unlike the VCS plugin manager (which wraps a single plugin), this
    manager has ALL workspace plugins registered.  Pluggy's
    ``firstresult=True`` semantics ensure the first plugin that returns
    a non-``None`` value wins.
    """

    def __init__(self, pm: pluggy.PluginManager) -> None:
        self._pm = pm

    def get_workflow_metadata(self) -> list[WorkflowMetadata]:
        results: list[WorkflowMetadata | None] = (
            self._pm.hook.ws_get_workflow_metadata()
        )
        return [r for r in results if r is not None]

    def detect_workflow_type(self, project_file: str) -> str | None:
        return self._pm.hook.ws_detect_workflow_type(  # type: ignore[no-any-return]
            project_file=project_file
        )

    def get_change_label(self, project_file: str) -> str | None:
        return self._pm.hook.ws_get_change_label(  # type: ignore[no-any-return]
            project_file=project_file
        )

    def resolve_ref(self, ref: str, workflow_type: str) -> ResolvedRef | None:
        return self._pm.hook.ws_resolve_ref(  # type: ignore[no-any-return]
            ref=ref, workflow_type=workflow_type
        )

    def clone_external_repo(
        self,
        scheme: str,
        ref: str,
        dest_dir: str,
    ) -> ExternalRepoCloneResult | None:
        return self._pm.hook.ws_clone_external_repo(  # type: ignore[no-any-return]
            scheme=scheme,
            ref=ref,
            dest_dir=dest_dir,
        )

    def external_git_source(
        self,
        scheme: str,
        ref: str,
    ) -> dict[str, object] | None:
        return self._pm.hook.ws_external_git_source(  # type: ignore[no-any-return]
            scheme=scheme,
            ref=ref,
        )

    def peek_ref(self, ref: str, workflow_type: str) -> ResolvedRef | None:
        return self._pm.hook.ws_peek_ref(  # type: ignore[no-any-return]
            ref=ref, workflow_type=workflow_type
        )

    def list_repo_candidates(
        self, workflow_type: str, namespace: str
    ) -> VcsRepoCandidates | None:
        return self._pm.hook.ws_list_repo_candidates(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
            namespace=namespace,
        )

    def list_ref_namespaces(self, workflow_type: str) -> VcsRefNamespaces | None:
        return self._pm.hook.ws_list_ref_namespaces(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
        )

    def parse_repo_ref(self, workflow_type: str, text: str) -> ParsedRepoRef | None:
        return self._pm.hook.ws_parse_repo_ref(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
            text=text,
        )

    def list_local_repo_candidates(
        self, workflow_type: str
    ) -> LocalRepoCandidates | None:
        return self._pm.hook.ws_list_local_repo_candidates(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
        )

    def probe_repo(self, workflow_type: str, ref: str) -> RepoProbe | None:
        return self._pm.hook.ws_probe_repo(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
            ref=ref,
        )

    def describe_repo_creation(
        self, workflow_type: str, namespace: str
    ) -> RepoCreationForm | None:
        return self._pm.hook.ws_describe_repo_creation(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
            namespace=namespace,
        )

    def create_repo(
        self, workflow_type: str, ref: str, options: dict[str, str]
    ) -> RepoCreateResult | None:
        return self._pm.hook.ws_create_repo(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
            ref=ref,
            options=options,
        )

    def submit(
        self,
        # Legacy hook argument name frozen for out-of-tree plugin compatibility.
        changespec_file: str,
        changespec_name: str,
        project_basename: str,
        console: object | None = None,
    ) -> tuple[bool, str | None] | None:
        return self._pm.hook.ws_submit(  # type: ignore[no-any-return]
            # Legacy hook argument name frozen for plugin compatibility.
            changespec_file=changespec_file,
            changespec_name=changespec_name,
            project_basename=project_basename,
            console=console,
        )

    def setup_workflow(
        self,
        ref: str,
        workflow_type: str,
        n: int,
        release: bool,
    ) -> dict[str, str] | None:
        return self._pm.hook.ws_setup_workflow(  # type: ignore[no-any-return]
            ref=ref, workflow_type=workflow_type, n=n, release=release
        )

    def materialize_sdd_store(
        self,
        primary_workspace_dir: str,
        workspace_dir: str,
        options: dict[str, object],
    ) -> dict[str, object] | None:
        return self._pm.hook.ws_materialize_sdd_store(  # type: ignore[no-any-return]
            primary_workspace_dir=primary_workspace_dir,
            workspace_dir=workspace_dir,
            options=options,
        )

    def preflight_sdd_sidecar(
        self,
        primary_workspace_dir: str,
        workspace_dir: str,
        options: dict[str, object],
    ) -> SddSidecarPreflight | None:
        return self._pm.hook.ws_preflight_sdd_sidecar(  # type: ignore[no-any-return]
            primary_workspace_dir=primary_workspace_dir,
            workspace_dir=workspace_dir,
            options=options,
        )

    def create_sdd_remote(
        self,
        primary_workspace_dir: str,
        workspace_dir: str,
        options: dict[str, object],
    ) -> dict[str, object] | None:
        return self._pm.hook.ws_create_sdd_remote(  # type: ignore[no-any-return]
            primary_workspace_dir=primary_workspace_dir,
            workspace_dir=workspace_dir,
            options=options,
        )

    def extract_change_identifier(self, pr_url: str) -> tuple[str, str] | None:
        return self._pm.hook.ws_extract_change_identifier(  # type: ignore[no-any-return]
            pr_url=pr_url
        )

    def generate_submitted_check_script(
        self, identifier: str, vcs_type: str
    ) -> str | None:
        return self._pm.hook.ws_generate_submitted_check_script(  # type: ignore[no-any-return]
            identifier=identifier, vcs_type=vcs_type
        )

    def supports_reviewer_comments(self, pr_url: str) -> bool | None:
        return self._pm.hook.ws_supports_reviewer_comments(  # type: ignore[no-any-return]
            pr_url=pr_url
        )

    def generate_reviewer_comments_script(self, changespec_name: str) -> str | None:
        return self._pm.hook.ws_generate_reviewer_comments_script(  # type: ignore[no-any-return]
            changespec_name=changespec_name
        )

    def get_workspace_directory(
        self,
        workflow_type: str,
        workspace_num: int,
        project_name: str,
        primary_workspace_dir: str,
    ) -> str | None:
        return self._pm.hook.ws_get_workspace_directory(  # type: ignore[no-any-return]
            workflow_type=workflow_type,
            workspace_num=workspace_num,
            project_name=project_name,
            primary_workspace_dir=primary_workspace_dir,
        )

    def prepare_mail(
        self,
        changespec_name: str,
        # Legacy hook argument name frozen for out-of-tree plugin compatibility.
        changespec_parent: str | None,
        project_basename: str,
        project_file: str,
        target_dir: str,
        console: object | None = None,
    ) -> object | None:
        return self._pm.hook.ws_prepare_mail(  # type: ignore[no-any-return]
            changespec_name=changespec_name,
            # Legacy hook argument name frozen for plugin compatibility.
            changespec_parent=changespec_parent,
            project_basename=project_basename,
            project_file=project_file,
            target_dir=target_dir,
            console=console,
        )

    def format_commit_description(
        self,
        file_path: str,
        project: str,
        workflow_type: str,
        bug: str | None = None,
        fixed_bug: str | None = None,
    ) -> bool | None:
        return self._pm.hook.ws_format_commit_description(  # type: ignore[no-any-return]
            file_path=file_path,
            project=project,
            workflow_type=workflow_type,
            bug=bug,
            fixed_bug=fixed_bug,
        )

    def get_workspace_name(self, cwd: str) -> str | None:
        return self._pm.hook.ws_get_workspace_name(cwd=cwd)  # type: ignore[no-any-return]
