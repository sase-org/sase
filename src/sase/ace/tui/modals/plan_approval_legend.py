"""Legend review summary formatting and off-thread research preview loading."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rich.text import Text

from sase.ace.tui.widgets._prompt_preview_target import PreviewPayload
from sase.sdd.plan_summary import decode_plan_counts, plan_counts_summary
from sase.sdd.plan_tiers import parse_plan_frontmatter
from sase.sdd.plan_validate import validate_plan

_LEGEND_GLYPH = "✵"
_LEGEND_STYLE = "bold #FF8700"
_RESEARCH_GLYPH = "∴"

_EXTENSION_LEXERS: dict[str, str] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".json": "json",
    ".py": "python",
    ".rs": "rust",
    ".sh": "bash",
    ".toml": "toml",
}


@dataclass(frozen=True, slots=True)
class LegendReviewSummary:
    """Compact summary metadata displayed by the Legend Review modal."""

    research_refs: tuple[str, ...] = ()
    research_count: int = 0
    epic_phase_count: int = 0
    support_phase_count: int = 0
    wave_count: int | None = None
    child_epic_policy: Literal["auto", "ask"] | None = None
    child_epic_profile: str | None = None

    @property
    def primary_research(self) -> str | None:
        return self.research_refs[0] if self.research_refs else None

    @property
    def effective_research_count(self) -> int:
        return max(len(self.research_refs), self.research_count)


def extract_research_refs_from_content(plan_content: str | None) -> tuple[str, ...]:
    """Return declared ``research:`` locators from in-memory plan frontmatter."""
    if not plan_content:
        return ()
    frontmatter, error = parse_plan_frontmatter(plan_content)
    if error is not None or not frontmatter:
        return ()
    return _normalize_research_field(frontmatter.get("research"))


def _normalize_research_field(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        stripped = value.strip()
        return (stripped,) if stripped else ()
    if isinstance(value, (list, tuple)):
        return tuple(
            item.strip() for item in value if isinstance(item, str) and item.strip()
        )
    return ()


def _epic_phase_child_policy() -> tuple[Literal["auto", "ask"], str]:
    """Read effective ``autonomy.roles.epic_phase`` child-epic policy and profile."""
    from sase.autonomy.record import (
        auto_applies,
        profiles_catalog,
        resolve_selection,
    )
    from sase.autonomy.roles import DEFAULT_ROLE_PROFILE, EPIC_PHASE_ROLE, role_profile

    assignment = role_profile(EPIC_PHASE_ROLE)
    profile = assignment["profile"]
    try:
        catalog = profiles_catalog()
        entry = next(
            (
                item
                for item in catalog
                if isinstance(item, dict) and item.get("name") == profile
            ),
            None,
        )
        selection = "" if entry and entry.get("kind") == "default" else profile
        record = resolve_selection(selection, source="prompt", surface="launch")
        policy: Literal["auto", "ask"] = (
            "auto" if auto_applies(record, "epic_plan") else "ask"
        )
        return policy, profile
    except Exception:
        return "ask", profile or DEFAULT_ROLE_PROFILE


def build_legend_review_summary(
    *,
    plan_content: str | None = None,
    action_data: Mapping[str, str] | None = None,
    include_autonomy: bool = True,
) -> LegendReviewSummary:
    """Derive legend counts, research refs, and autonomy policy without touching files."""
    research_refs = extract_research_refs_from_content(plan_content)
    research_count = len(research_refs)
    epic_phase_count = 0
    support_phase_count = 0
    wave_count: int | None = None

    if plan_content:
        try:
            validation = validate_plan(plan_content, "legend", mode="launch")
            counts = plan_counts_summary(validation, tier="legend")
        except Exception:
            counts = None
        if counts is not None:
            epic_phase_count = counts.epic_phase_count
            support_phase_count = counts.support_phase_count
            wave_count = counts.wave_count
            if validation.plan is not None and validation.plan.research:
                research_refs = tuple(validation.plan.research)
                research_count = len(research_refs)

    if action_data and (epic_phase_count == 0 and support_phase_count == 0):
        decoded = decode_plan_counts(action_data)
        if decoded is not None:
            epic_phase_count = decoded.epic_phase_count
            support_phase_count = decoded.support_phase_count
            if wave_count is None:
                wave_count = decoded.wave_count
            if not research_refs and decoded.primary_research:
                research_refs = (decoded.primary_research,)
            if decoded.research_count > research_count:
                research_count = decoded.research_count

    policy: Literal["auto", "ask"] | None = None
    profile: str | None = None
    if include_autonomy:
        policy, profile = _epic_phase_child_policy()

    return LegendReviewSummary(
        research_refs=research_refs,
        research_count=research_count,
        epic_phase_count=epic_phase_count,
        support_phase_count=support_phase_count,
        wave_count=wave_count,
        child_epic_policy=policy,
        child_epic_profile=profile,
    )


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def format_legend_subheader_text(summary: LegendReviewSummary) -> Text:
    """Render the compact subheader for ``✵ Legend Review``."""
    text = Text()
    if summary.primary_research is not None:
        text.append(f"{_RESEARCH_GLYPH} Research: ", style=_LEGEND_STYLE)
        text.append(summary.primary_research, style="#87D7FF")
        extra = summary.effective_research_count - 1
        if extra > 0:
            text.append(f" +{extra} more", style="dim")
        text.append("\n")

    shape_parts: list[str] = [
        f"{_plural(summary.epic_phase_count, 'epic', 'epics')} (XL)",
        _plural(summary.support_phase_count, "support phase", "support phases"),
    ]
    if summary.wave_count is not None:
        shape_parts.append(_plural(summary.wave_count, "wave", "waves"))
    text.append(" · ".join(shape_parts), style="dim")

    if summary.child_epic_policy and summary.child_epic_profile:
        text.append(" · ", style="dim")
        text.append("Child epics: ", style="dim")
        policy_style = (
            "bold #5FD7AF" if summary.child_epic_policy == "auto" else "bold #FFAF00"
        )
        text.append(summary.child_epic_policy, style=policy_style)
        text.append(f" ({summary.child_epic_profile})", style="dim")
    return text


def format_legend_verdict_prefix(summary: LegendReviewSummary | None) -> str:
    """Return the verdict prefix shown below GateBranchControls for legends."""
    if summary is None or (
        summary.epic_phase_count == 0 and summary.support_phase_count == 0
    ):
        return "Launch legend"
    epics_label = f"{_plural(summary.epic_phase_count, 'epic', 'epics')} (XL)"
    support_label = _plural(
        summary.support_phase_count, "support phase", "support phases"
    )
    return f"Launch legend · {epics_label} + {support_label}"


def resolve_research_preview_payload(
    locator: str,
    *,
    plan_file: str,
    total_refs: int = 1,
) -> PreviewPayload | None:
    """Resolve one research locator (artifact ref or path) into a ``PreviewPayload``.

    Intended to run off the UI thread via ``asyncio.to_thread``.
    """
    resolved_path, canonical_ref = _resolve_research_locator(locator, plan_file)
    if resolved_path is None:
        return None
    try:
        if not resolved_path.is_file():
            return None
        content = resolved_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    lexer = _EXTENSION_LEXERS.get(resolved_path.suffix.lower(), "text")
    title = resolved_path.name
    if total_refs > 1:
        title = f"{title} (1/{total_refs})"
    return PreviewPayload(
        content=content,
        lexer=lexer,
        title=title,
        kind_label="research",
        icon=_RESEARCH_GLYPH,
        source_path=str(resolved_path),
        reference=canonical_ref,
        default_view="rendered" if lexer == "markdown" else "source",
    )


def _resolve_research_locator(
    locator: str, plan_file: str
) -> tuple[Path | None, str | None]:
    stripped = locator.strip()
    if not stripped:
        return None, None

    if ":" in stripped and not stripped.startswith(("/", "~", "./", "../")):
        try:
            from sase.artifact_cli.references import resolve_cli_reference

            resolved = resolve_cli_reference(stripped)
            candidate = resolved.resolution.resolved_path
            if candidate is not None and candidate.is_file():
                return candidate, resolved.canonical_reference
        except Exception:
            pass

    raw_path = Path(stripped).expanduser()
    if raw_path.is_absolute():
        return (raw_path if raw_path.is_file() else None), stripped

    for root in _candidate_research_roots(plan_file):
        candidate = (root / stripped).resolve()
        if candidate.is_file():
            return candidate, stripped
    return None, None


def _candidate_research_roots(plan_file: str) -> tuple[Path, ...]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def _add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)

    plan_path = Path(plan_file).expanduser()
    for parent in plan_path.parents:
        if (parent / ".git").exists() or (parent / "pyproject.toml").exists():
            _add(parent)
            break
    if plan_path.parent:
        _add(plan_path.parent)
    try:
        _add(Path.cwd())
    except OSError:
        pass
    return tuple(roots)


__all__ = [
    "LegendReviewSummary",
    "build_legend_review_summary",
    "extract_research_refs_from_content",
    "format_legend_subheader_text",
    "format_legend_verdict_prefix",
    "resolve_research_preview_payload",
]
