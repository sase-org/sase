"""Record the VCS macro MRU entries of launched ``sase run`` prompts."""


def record_launched_vcs_macro_usage(query: str) -> None:
    """Record the VCS MRU entries of each launched multi-prompt segment.

    Entries are recorded in launch order so the last-launched segment ends up
    at the MRU head; a single-segment query keeps today's behavior. A segment
    that leads with tags side by side records every project, the first one last
    so it becomes the current project.
    """
    from sase.agent.multi_prompt import parse_multi_prompt
    from sase.history.vcs_macro_mru import record_vcs_macro_usage

    segments = parse_multi_prompt(query).segments
    for segment in segments:
        for prefix in reversed(_launched_vcs_macro_prefixes(segment)):
            record_vcs_macro_usage(prefix)


def _launched_vcs_macro_prefixes(segment: str) -> tuple[str, ...]:
    """Return the prefix of every project *segment* leads with, in typed order."""
    from sase.project_tags import (
        ensure_project_tag_catalog,
        find_project_tag_clusters,
        leading_project_tag_cluster,
    )

    if find_project_tag_clusters(segment):
        cluster = leading_project_tag_cluster(segment, ensure_project_tag_catalog())
        if cluster is not None:
            return cluster.refs
    prefix = _launched_vcs_macro_prefix(segment)
    return () if prefix is None else (prefix,)


def _launched_vcs_macro_prefix(segment: str) -> str | None:
    """Return ``#<workflow>:<ref>`` for *segment*'s leading VCS tag, if any.

    Uses the launcher's own leading-tag semantics (skips a ``%directive``
    prefix, matches only at the start of the segment) instead of a
    registry-ordered search, so this agrees with what actually launched.
    """
    from sase.macro._parsing import (
        extract_project_from_vcs_tag,
        extract_vcs_workflow_tag,
    )

    tag = extract_vcs_workflow_tag(segment.strip() + " ")
    if tag is None:
        return None
    ref = extract_project_from_vcs_tag(tag)
    if not ref:
        return None
    workflow_type = _vcs_workflow_type_from_tag(tag)
    if not workflow_type:
        return None
    return f"#{workflow_type}:{ref}"


def _vcs_workflow_type_from_tag(tag: str) -> str | None:
    """Return the workflow-type prefix (e.g. ``"gh"``) of a leading VCS tag."""
    body = tag.strip()
    if not body.startswith("#"):
        return None
    body = body[1:]

    for suffix in ("!!", "??"):
        idx = body.find(suffix)
        if idx != -1:
            body = body[:idx] + body[idx + len(suffix) :]
            break

    for sep in ("(", ":", "_", "+"):
        idx = body.find(sep)
        if idx != -1:
            return body[:idx] or None
    return body or None
