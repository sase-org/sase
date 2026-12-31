"""Project identity of fan-out children, used to name them by project."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ._parsing_vcs_refs import normalize_vcs_underscore_refs
from ._parsing_vcs_tags import (
    extract_project_from_vcs_tag,
    find_vcs_workflow_tag_span,
)

if TYPE_CHECKING:
    from sase.project_tags import ProjectTagCatalog, ProjectTagTarget

_WORKFLOW_TYPE_RE = re.compile(r"#(\w+)")


def safe_fanout_suffix(value: str | None) -> str | None:
    """Return *value* rewritten to fit in an agent name, or ``None`` if empty."""
    if not value:
        return None
    suffix = re.sub(r"[^A-Za-z0-9_.]+", "_", value.strip().replace("-", "_"))
    suffix = re.sub(r"\.+", ".", suffix).strip("._-")
    return suffix or None


def project_fanout_suffixes(prompts: Sequence[str]) -> list[str | None]:
    """Return the agent-name suffix of the project each prompt launches in.

    A prompt launches in the project its leading workspace ref names, spelled
    as a ``+<project>`` tag or a ``#<workflow>:<ref>``. The suffix is the
    project's name, never its directory key. An entry is ``None`` when the
    prompt has no workspace ref, or its ref is a Patch or an unknown project.
    Two prompts can get the same suffix, so callers must check for clashes.

    Every entry is ``None`` when the prompts do not name at least two different
    refs: there is nothing to tell apart, so the catalog is not consulted.
    """
    from sase.project_tags import (
        ensure_project_tag_catalog,
        expand_project_tags_with_catalog,
    )

    unnamed: list[str | None] = [None] * len(prompts)
    catalog: ProjectTagCatalog | None = None
    if any("+" in prompt for prompt in prompts):
        catalog = ensure_project_tag_catalog()
        if catalog is None:
            return unnamed
        prompts = [
            expand_project_tags_with_catalog(prompt, catalog) for prompt in prompts
        ]

    tags = [leading_vcs_tag(prompt) for prompt in prompts]
    if len({tag for tag in tags if tag is not None}) < 2:
        return unnamed

    if catalog is None:
        catalog = ensure_project_tag_catalog()
        if catalog is None:
            return unnamed
    targets = [project_for_vcs_tag(tag, catalog) for tag in tags]
    return [
        safe_fanout_suffix(target.name) if target is not None else None
        for target in targets
    ]


def locate_fanout_children(prompts: Sequence[str]) -> list[str]:
    """Return *prompts*, each naming the workspace it launches in.

    The launcher adds the default ``#git:home`` before a prompt fans out, and not
    at all when some branch names a project. Children of the other branches get
    it here, so ``%{+bob-cli | nothing}`` starts one agent in each place. Tags
    that could not be expanded inside a branch, as in ``%{old=+bob-cli | ...}``,
    are expanded too. Prompts that name no workspace at all are left alone.
    """
    from sase.project_aliases import canonicalize_project_aliases_in_prompt

    from ._parsing import normalize_default_vcs_workflow_segment

    # A child with a ref has its target. Any tag left in it is only a mention.
    located = [
        canonicalize_project_aliases_in_prompt(prompt)
        if "+" in prompt and leading_vcs_tag(prompt) is None
        else prompt
        for prompt in prompts
    ]
    if all(leading_vcs_tag(prompt) is None for prompt in located):
        return located
    return [normalize_default_vcs_workflow_segment(prompt) for prompt in located]


def leading_vcs_tag(prompt: str) -> str | None:
    """Return the first live ``#<workflow>:<ref>`` in *prompt*."""
    if "#" not in prompt:
        return None
    normalized = normalize_vcs_underscore_refs(prompt)
    span = find_vcs_workflow_tag_span(normalized)
    if span is None:
        return None
    return normalized[span[0] : span[1]]


def launch_target(prompt: str) -> tuple[str | None, ProjectTagTarget | None]:
    """Return the workspace ref *prompt* names and that ref's project.

    A swarm body keeps its plain ``+<project>`` tags until it starts, so both
    spellings are read. The project is ``None`` for a Patch or an unknown ref.
    """
    from sase.project_tags import (
        ensure_project_tag_catalog,
        expand_project_tags_with_catalog,
    )

    tag = leading_vcs_tag(prompt)
    if tag is None and "+" not in prompt:
        return None, None
    catalog = ensure_project_tag_catalog()
    if catalog is None:
        return tag, None
    if tag is None:
        tag = leading_vcs_tag(expand_project_tags_with_catalog(prompt, catalog))
    return tag, project_for_vcs_tag(tag, catalog)


def project_for_vcs_tag(
    tag: str | None,
    catalog: ProjectTagCatalog,
) -> ProjectTagTarget | None:
    """Return the one project *tag* names, or ``None`` for any other ref.

    The workflow must be the project's own: ``#git:sase`` does not resolve to
    a GitHub project named ``sase``.
    """
    if tag is None:
        return None
    workflow = _WORKFLOW_TYPE_RE.match(tag)
    ref = extract_project_from_vcs_tag(tag)
    if workflow is None or not ref:
        return None
    matches = [
        target
        for target in catalog.targets
        if target.workflow_type == workflow.group(1) and _target_claims_ref(target, ref)
    ]
    return matches[0] if len(matches) == 1 else None


def _target_claims_ref(target: ProjectTagTarget, ref: str) -> bool:
    """Return whether *ref* is a key, name, alias, or ``owner/repo`` of *target*."""
    if "/" in ref:
        # Match the whole ``owner/repo``: another owner's repo with the same
        # basename is a different project.
        workspace_dir = target.workspace_dir
        return workspace_dir is not None and Path(workspace_dir).parts[-2:] == tuple(
            ref.split("/")
        )
    folded = ref.casefold()
    return any(
        candidate.casefold() == folded
        for candidate in (target.key, target.name, *target.aliases)
    )


__all__ = [
    "launch_target",
    "leading_vcs_tag",
    "locate_fanout_children",
    "project_fanout_suffixes",
    "project_for_vcs_tag",
    "safe_fanout_suffix",
]
