"""Bind launch prompts to offline catalog rows, then prepare the entire batch."""

from __future__ import annotations

import sys
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.core.agent_launch_wire import LaunchPlanWire
    from sase.project_onboarding.configured import ConfiguredProject
    from sase.project_tags import ProjectTagCatalog
    from sase.workspace_provider._hookspec import ResolvedRef


@dataclass
class _Submission:
    """Keep the original bindings across CLI rewrites and recursive fan-out."""

    catalog: ProjectTagCatalog | None = None
    tags: dict[str, list[str]] = field(default_factory=dict)
    resolved: dict[str, ResolvedRef] = field(default_factory=dict)
    reviewed: object = None


_submission: ContextVar[_Submission | None] = ContextVar(
    "launch_projects", default=None
)


@contextmanager
def launch_project_scope() -> Iterator[None]:
    """Share verified primary checkouts only within this synchronous submission."""
    if _submission.get() is not None:
        yield
        return
    token = _submission.set(_Submission())
    try:
        yield
    finally:
        _submission.reset(token)


def launch_catalog() -> ProjectTagCatalog:
    from sase.project_tags.catalog import load_project_tag_catalog

    state = _submission.get()
    if state is None:
        return load_project_tag_catalog()
    if state.catalog is None:
        state.catalog = load_project_tag_catalog()
    return state.catalog


def remember_launch_targets(prompt: str) -> None:
    """Keep the submitted spelling even when the prompt becomes a VCS ref."""
    from sase.project_tags import scan_project_tags_with_catalog
    from sase.project_tags.tags import spell_out_tag_branches

    if "+" not in prompt and "#" not in prompt:
        return
    catalog = launch_catalog()
    if not catalog.configured:
        return
    if "#" in prompt and catalog.errors:
        # A local display name can hide a conflicting declaration when it
        # gets rewritten to the local project's directory key.
        from sase.macro._parsing_vcs_refs import live_ref_match
        from sase.macro._parsing_vcs_tags import split_frontmatter_block
        from sase.macro.alt_inspect import branch_texts
        from sase.agent.multi_prompt import split_segments_protecting_fences
        from sase.project_tags import ProjectTagError
        from sase.workspace_provider import get_ref_patterns

        _, body = split_frontmatter_block(prompt)
        for segment in split_segments_protecting_fences(body):
            for text in (segment, *branch_texts(segment)):
                for workflow, pattern in get_ref_patterns().items():
                    match = live_ref_match(pattern, text)
                    if match:
                        ref = match.group(1) or match.group(2)
                        project = configured_ref(workflow, ref, catalog)
                        if project and project.error:
                            raise ProjectTagError(project.error)
    state = _submission.get()
    if state is None or "+" not in prompt:
        return
    for tag in scan_project_tags_with_catalog(spell_out_tag_branches(prompt), catalog):
        resolution = tag["resolution"]
        if isinstance(resolution, dict) and resolution["kind"] == "resolved":
            target = catalog.target(resolution["target_index"])
            names = state.tags.setdefault(target.key, [])
            name = str(tag["name"])
            if name not in names:
                names.append(name)


def configured_ref(
    workflow: str | None, ref: str, catalog: ProjectTagCatalog | None = None
) -> ConfiguredProject | None:
    """Bind a provider ref or a typed proc's project to its matched row."""
    if not ref or ref == "home" or ref.startswith("@"):
        return None
    catalog = catalog or launch_catalog()
    projects = catalog.configured
    if not projects:
        return None
    from sase.project_onboarding.configured import (
        configured_by_name,
        configured_by_target,
    )

    if "/" in ref:
        from sase.config._sources import load_project_config, provider_config
        from sase.workspace_provider import parse_repo_ref

        # Typed proc payloads keep owner/repo without the workflow prefix.
        with provider_config(load_project_config()[0]):
            parsed = parse_repo_ref(workflow or "gh", ref)
        return configured_by_target(projects, vars(parsed)) if parsed else None

    project = configured_by_name(projects, ref)
    if project is None:
        folded = ref.casefold()
        keys = {
            t.key
            for t in catalog.targets
            if any(folded == name.casefold() for name in (t.name, *t.aliases))
        }
        project = next(
            (
                p
                for p in projects
                if p.project_key.casefold() == folded or p.project_key in keys
            ),
            None,
        )
    if (
        project
        and workflow
        and project.parsed
        and project.parsed.workflow_type != workflow
    ):
        return None
    return project


def prompt_projects(prompts: Iterable[str]) -> Iterator[ConfiguredProject]:
    """Read only live workspace refs in the actual expanded prompts."""
    from sase.agent.multi_prompt_vcs import extract_vcs_ref

    if not launch_catalog().configured:
        return
    for prompt in prompts:
        ref = extract_vcs_ref(prompt)
        if ref and (project := configured_ref(*ref)):
            yield project


def typed_projects(
    plan: LaunchPlanWire, *, remote: bool = False
) -> Iterator[ConfiguredProject]:
    """Read the validated units, including each process's own project."""
    from sase.core.agent_launch_wire import AgentUnitWire, ProcUnitWire
    from sase.core.agent_launch_facade import agent_unit_dispatch_prompt

    if not launch_catalog().configured:
        return
    for unit in plan.units:
        payload = unit.payload
        if remote != bool(
            isinstance(payload, AgentUnitWire) and payload.dispatch_target
        ):
            continue
        if isinstance(payload, AgentUnitWire):
            if payload.workspace_reference:
                yield from prompt_projects([payload.workspace_reference])
                continue
            from sase.agent.launch_slots import plan_segment_slots
            from sase.macro.read_only import read_only_expansion

            with read_only_expansion():
                slots = plan_segment_slots(
                    agent_unit_dispatch_prompt(payload), sole=True
                )
            yield from prompt_projects(slot.prompt for slot in slots)
            if not remote and unit.condition is None:
                continue
        selected = plan.selected_project
        if isinstance(payload, ProcUnitWire):
            selected = payload.selected_project or selected
        if selected:
            if selected.startswith("#"):
                yield from prompt_projects([selected])
            elif project := configured_ref(None, selected):
                yield project


def _distinct_projects(rows: Iterable[ConfiguredProject]) -> list[ConfiguredProject]:
    """Deduplicate by provider identity in first-use order."""
    from sase.project_tags import ProjectTagError

    projects: dict[tuple[str, str], ConfiguredProject] = {}
    for project in rows:
        if project.error or not project.parsed:
            raise ProjectTagError(project.error or f"Invalid project +{project.name}")
        identity = (project.parsed.workflow_type, project.parsed.identity_key)
        projects.setdefault(identity, project)
    return list(projects.values())


def _bindings(projects: Iterable[ConfiguredProject]) -> list[dict[str, str]]:
    from sase.project_tags import ProjectTagError

    bindings = []
    for project in projects:
        if project.error or not project.parsed:
            raise ProjectTagError(project.error or f"Invalid project +{project.name}")
        bindings.append(
            {
                "name": project.name,
                "repo": project.repo,
                "key": project.project_key,
                "workflow": project.parsed.workflow_type,
                "identity": project.parsed.identity_key,
            }
        )
    return bindings


def review_projects(request: dict[str, Any], prompts: Iterable[str]) -> None:
    """Keep the review evidence alongside the plan, outside its digest."""
    from sase.core.agent_launch_wire import launch_plan_from_dict

    remote = []
    if request.get("typed_plan"):
        plan = launch_plan_from_dict(request["typed_plan"])
        projects = _distinct_projects(typed_projects(plan))
        remote = _distinct_projects(typed_projects(plan, remote=True))
    else:
        projects = _distinct_projects(prompt_projects(prompts))
    request["configured_projects"] = _bindings(projects)
    if remote:
        request["remote_configured_projects"] = _bindings(remote)
    state = _submission.get()
    if state:
        request["configured_tags"] = {
            p.project_key: state.tags[p.project_key]
            for p in projects + remote
            if p.project_key in state.tags
        }
    request["project_setups"] = [
        f"+{p.name} ({p.repo})" for p in projects if p.status != "ready"
    ] + [f"+{p.name} ({p.repo}) on the receiving machine if needed" for p in remote]


def check_reviewed_projects(data: Mapping[str, Any]) -> None:
    """Reject a changed or removed target before any reviewed work runs."""
    from sase.project_tags import ProjectTagError

    state = _submission.get()
    assert state is not None
    reviewed = data.get("configured_projects")
    if reviewed is None:
        return
    state.reviewed = reviewed
    catalog = launch_catalog()
    current = {p.name: p for p in catalog.configured}
    for key, tags in data.get("configured_tags", {}).items():
        for tag in tags:
            target = configured_ref(None, tag, catalog)
            if target is None or target.project_key != key or target.error:
                raise ProjectTagError(f"+{tag} changed. Request a new review.")
        state.tags[key] = list(tags)
    for binding in [*reviewed, *data.get("remote_configured_projects", ())]:
        project = current.get(binding["name"])
        if not project or project.error or _bindings([project])[0] != binding:
            raise ProjectTagError(
                f"Configured project +{binding['name']} changed. Request a new review."
            )


def _check_project(project: ConfiguredProject) -> ConfiguredProject:
    """Reuse automatic-add policy without a probe, journal write or apply."""
    from sase.project_onboarding.setup import AutomaticAdd
    from sase.project_tags import ProjectTagError

    if project.error or not project.parsed:
        raise ProjectTagError(project.error or f"Invalid project +{project.name}")
    state = _submission.get()
    tags = state.tags.get(project.project_key, []) if state else []
    expected = AutomaticAdd(
        project.name, project.project_key, project.parsed, project.name
    )
    current = expected.check()
    expected.check_journal()
    expected.check_tag(current)
    for tag in tags:
        if tag != project.name:
            replace(expected, tag=tag).check_tag(current)
    return current


def _progress(event: dict[str, Any]) -> None:
    from sase.project_onboarding.render import print_apply_event

    if event.get("event") == "step":
        print_apply_event(event, file=sys.stderr)


def preflight_projects(rows: Iterable[ConfiguredProject]) -> None:
    """Check all targets, then set up and resolve each primary before any spawn."""
    from sase.project_tags import ProjectTagError

    state = _submission.get()
    projects = _distinct_projects(rows)
    if state and state.reviewed is not None and state.reviewed != _bindings(projects):
        raise ProjectTagError("Launch projects changed. Request a new review.")
    if state:
        # A recursive repeat or typed dispatch only carries its own subset.
        state.reviewed = None
    if not projects:
        return

    from sase.ace.tui.actions.agent_workflow._ref_resolution import (
        resolve_ref_from_prompt,
    )
    from sase.project_onboarding import setup_configured_project

    try:
        pending = []
        for project in projects:
            if not state or project.project_key not in state.resolved:
                pending.append(_check_project(project))
        for project in pending:
            assert project.parsed
            if project.status != "ready":
                tags = state.tags.get(project.project_key, []) if state else []
                print(f"Setting up +{project.name} on this machine", file=sys.stderr)
                setup_configured_project(
                    project, requested_tag=tags[0] if tags else None, emit=_progress
                )
            workflow = project.parsed.workflow_type
            resolved = resolve_ref_from_prompt(
                f"#{workflow}:{project.project_key}", workflow, skip_workspace=True
            )
            if not resolved or resolved[1] != project.project_key:
                raise ProjectTagError(f"Could not resolve +{project.name} after setup.")
            if project.status != "ready":
                print(f"+{project.name} is ready", file=sys.stderr)
    except Exception as exc:
        raise ProjectTagError(
            f"{exc}\nNothing was launched. Fix the problem and launch again, "
            f"or run `sase project add {project.name}`."
        ) from exc


def resolve_configured_ref(project: ConfiguredProject) -> ResolvedRef:
    """Keep creating resolvers away from unregistered or unusable targets."""
    from sase.project_onboarding.configured import normalized_path
    from sase.project_tags import ProjectTagError
    from sase.workspace_provider import resolve_ref

    state = _submission.get()
    key = project.project_key
    if state and key in state.resolved:
        return state.resolved[key]
    try:
        current = _check_project(project)
        if current.status != "ready" or not current.parsed:
            raise ProjectTagError(f"+{project.name} is not set up on this machine.")
        # Resolving the verified key avoids an owner/repo clone or a bare init.
        resolved = resolve_ref(key, current.parsed.workflow_type)
        if resolved.project_name != key or normalized_path(
            resolved.primary_workspace_dir
        ) != normalized_path(current.parsed.checkout_dir):
            raise ProjectTagError(f"Wrong workspace returned for +{project.name}.")
    except Exception as exc:
        raise ProjectTagError(f"Could not resolve +{project.name}: {exc}") from exc
    if state:
        state.resolved[key] = resolved
    return resolved
