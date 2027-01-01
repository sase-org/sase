"""Find the plan file that a ``sase bead work`` target names."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

_PLAN_REF = re.compile(r"(?:plan:)?(?P<path>[0-9]{6}/[^/\\]+)")


class TaleWorkError(Exception):
    """A tale plan was not launched, and this says why."""

    def __init__(
        self, message: str, *, exit_code: int = 1, resume_command: str | None = None
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.resume_command = resume_command


@dataclass(frozen=True, slots=True)
class _PlanFileLookup:
    """The plan file that a target names, or why there is none."""

    path: Path | None = None
    problem: str = ""


def find_plan_file(target: str) -> _PlanFileLookup:
    """Return the plan file that *target* names, by path, reference or name.

    A file that exists wins. ``plan:202612/x.md`` and ``202612/x.md`` are looked up
    in this checkout's plan archive, then in those of all enabled projects, and last
    among the proposals, so a reference works from anywhere. A bare ``x.md`` names
    a proposal.
    """
    path = Path(target).expanduser()
    if path.is_file():
        return _PlanFileLookup(path.resolve(strict=False))
    ref = _PLAN_REF.fullmatch(target.strip())
    if ref is not None or target.startswith("plan:"):
        found = _by_reference(target.strip(), None if ref is None else ref["path"])
    elif "/" not in target and "\\" not in target:
        from sase.main.plan_pending_diagnosis import locate_plan_candidates

        found = locate_plan_candidates(target)
    else:
        found = ()
    if len(found) == 1:
        return _PlanFileLookup(found[0].expanduser().resolve(strict=False))
    if not found:
        return _PlanFileLookup(problem=f"no plan file matches {target}")
    listed = "\n".join(f"  {item}" for item in found)
    return _PlanFileLookup(
        problem=f"{target} matches more than one plan. Pass one of these:\n{listed}"
    )


def missing_plan_message(target: str) -> str:
    """Say why *target*, which is no file itself, launches no epic or legend."""
    found = find_plan_file(target)
    if found.path is None:
        return found.problem
    return f"{target} is {found.path}. To launch it: sase bead work {found.path}"


def _by_reference(target: str, sharded: str | None) -> tuple[Path, ...]:
    from sase.bead.cli_detail_context import plan_reference_roots
    from sase.sdd.plan_refs import resolve_plan_reference_from_roots

    suffix = "" if target.endswith(".md") else ".md"
    try:
        resolution = resolve_plan_reference_from_roots(
            f"plan:{target.removeprefix('plan:')}{suffix}",
            roots=plan_reference_roots(),
        )
    except (OSError, RuntimeError, ValueError):
        resolution = None
    if resolution is not None:
        if (found := resolution.resolved_path) is not None:
            if not _is_proposal(found) or sharded is None:
                return (found,)
            # The caller's checkout has no such archived plan, but the project of
            # the proposal may have. A reference means the archived one.
            return _in_any_archive(f"{sharded}{suffix}") or (found,)
        if resolution.status == "ambiguous":
            return resolution.candidates
    return () if sharded is None else _in_any_archive(f"{sharded}{suffix}")


def _is_proposal(plan: Path) -> bool:
    from sase.core.paths import sase_subdir

    root = sase_subdir("plans").resolve(strict=False)
    return plan.resolve(strict=False).is_relative_to(root)


def _in_any_archive(sharded: str) -> tuple[Path, ...]:
    from sase.bead.cross_project import enabled_project_store_snapshots
    from sase.bead.store_locator import canonical_plans_dir_for_project

    try:
        snapshots = enabled_project_store_snapshots()
    except (OSError, RuntimeError, ValueError):  # An unreadable project list.
        return ()
    found: dict[Path, None] = {}
    for snapshot in snapshots:
        root = canonical_plans_dir_for_project(snapshot.origin.project_key)
        if root is not None and (root / sharded).is_file():
            found[(root / sharded).resolve(strict=False)] = None
    return tuple(found)


__all__ = [
    "TaleWorkError",
    "find_plan_file",
    "missing_plan_message",
]
