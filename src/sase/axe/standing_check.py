"""Run the check of a standing job and say what is false now. Starts nothing."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sase.core.axe_chop_facade import parse_chop_result
from sase.notification_gates.durability import file_lock

from . import state
from .chop_policy import evaluate_chop_preflight
from .chop_script_context import prepare_chop_run_context
from .chop_script_env import script_job_env
from .chop_script_runner import discover_chop_script, stream_chop_script
from .chop_swap_guard import probe_writer
from .config import AxeConfig, ChopConfig


@dataclass(frozen=True)
class StandingCheck:
    """What a check found out."""

    findings: list[dict[str, Any]] | None
    """Everything that is false now, or ``None`` if the check cannot tell."""

    reason: str
    """Why the check cannot tell, or why it looked no further."""

    itemized: bool = True
    """The job names its findings. Otherwise the project is the only one."""

    undecided: bool = False
    """The check ran well, and only time can tell. Nothing is wrong with it."""


def without_threshold(chop: ChopConfig) -> ChopConfig:
    """Return the job with a trigger that fires on the smallest change."""
    if "threshold" not in chop.trigger:
        return chop
    return replace(chop, trigger={**chop.trigger, "threshold": 1})


def run_standing_check(
    lumberjack_name: str,
    chop: ChopConfig,
    axe_config: AxeConfig,
    *,
    project: str,
    context_file: str,
    timeout: int | None,
    code_swap_writer_holder_fn: Callable[[], str | None] | None = None,
) -> StandingCheck:
    """Check the statement as a scheduled tick would, with a dry run of the script.

    The job's guards are left out: they say when agents may start, not what is
    true. No checkpoint, dedupe key or run history changes.
    """

    def cannot_tell(reason: str) -> StandingCheck:
        return StandingCheck(None, reason)

    preflight = evaluate_chop_preflight(
        lumberjack_name=lumberjack_name,
        chop=replace(chop, inhibit_if=[]),
        context_file=context_file,
        scheduled=True,
    )
    if preflight.outcome == "check_error":
        return cannot_tell(preflight.reason)
    if preflight.outcome == "skip":
        return StandingCheck([], preflight.reason, itemized=False)
    if (holder := probe_writer(code_swap_writer_holder_fn)) is not None:
        return cannot_tell(f"a code swap is in progress ({holder})")
    script = discover_chop_script(chop.script_name, axe_config.chop_script_dirs)
    if script is None:
        return cannot_tell(f"the job script {chop.script_name} was not found")

    # One set of files per job, from the newest check, for whoever asks why.
    scratch = _scratch_dir(lumberjack_name, chop.name)
    scratch.mkdir(parents=True, exist_ok=True)
    result_path = scratch / "result.json"
    log_path = scratch / "output.log"
    # A person can check while the scheduler does. Each reads its own result.
    with file_lock(scratch / "check.lock"):
        for path in (result_path, log_path):
            path.unlink(missing_ok=True)
        try:
            env = script_job_env(
                lumberjack_name,
                chop,
                run_id=state.generate_chop_run_id(),
                result_path=result_path,
                source="scheduled",
                dry_run=True,
                verbose=axe_config.verbose_lumberjack_diagnostics,
            )
            context = prepare_chop_run_context(
                context_file,
                result_file=str(result_path),
                destination=str(scratch / "context.json"),
                dry_run=True,
                target=chop.target,
                vars=chop.vars,
                set_aside=[],
            )
            ran = stream_chop_script(
                script,
                context,
                log_path=log_path,
                timeout=timeout,
                env=env,
                cwd=str(state.ensure_lumberjack_dirs(lumberjack_name)),
            )
        except Exception as exc:  # noqa: BLE001 - whatever failed, nothing is known.
            return cannot_tell(f"the check could not run: {exc}")
        if ran.timed_out:
            return cannot_tell(f"the check timed out after {timeout}s")
        if ran.returncode != 0:
            return cannot_tell(f"the check failed with exit code {ran.returncode}")
        return _read_result(result_path, project=project)


def newest_check_is_undecided(routine: str, job: str) -> bool:
    """Return whether the newest check here worked, but could not tell yet."""
    result = state.read_json(_scratch_dir(routine, job) / "result.json")
    return isinstance(result, dict) and result.get("status") == "undecided"


def _scratch_dir(routine: str, job: str) -> Path:
    return state.chop_runs_dir(routine, job).parent / "standing_check"


def _read_result(path: Path, *, project: str) -> StandingCheck:
    try:
        result = parse_chop_result(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return StandingCheck([], "the check reported nothing", itemized=False)
    except (OSError, RuntimeError, ValueError) as exc:
        return StandingCheck(None, f"the result of the check is unusable: {exc}")
    said = str(result.get("reason") or result.get("summary") or "").strip()
    if result["status"] == "check_error":
        return StandingCheck(None, said or "the job could not check")
    if result["status"] == "undecided":
        return StandingCheck(None, said, undecided=True)
    proposed = result.get("proposed_launches") or []
    return StandingCheck(
        findings_of(result, project=project, proposed=len(proposed)),
        said,
        itemized=isinstance(result.get("findings"), list),
    )


def findings_of(
    result: Mapping[str, Any], *, project: str, proposed: int
) -> list[dict[str, Any]]:
    """Return what *result* says is false.

    A job without findings has one whenever it proposes a launch: the project.
    """
    reported = result.get("findings")
    if isinstance(reported, list):
        return [dict(finding) for finding in reported]
    if not proposed:
        return []
    said = str(result.get("summary") or "").strip()
    return [{"item": project, "evidence": said or f"proposed {proposed} launch(es)"}]


def title_of(findings: Sequence[Mapping[str, Any]]) -> str:
    """Return the title of a run that works on *findings*."""
    first = str(findings[0].get("title") or findings[0]["item"])
    return first if len(findings) == 1 else f"{first} and {len(findings) - 1} more"


def evidence_of(findings: Sequence[Mapping[str, Any]]) -> str:
    """Return the evidence that a run on *findings* keeps."""
    if len(findings) == 1:
        return str(findings[0]["evidence"])
    return "\n".join(f"{item['item']}: {item['evidence']}" for item in findings)


def proposed_items(
    result: Mapping[str, Any], items: Sequence[str | None]
) -> list[str] | None:
    """Return the *items* of the proposals for the core, if they mean anything.

    ``None`` stands for all findings. It is the answer for a job that names no
    items, in its findings or in its proposals.
    """
    named = [item for item in items if item is not None]
    return named if named and isinstance(result.get("findings"), list) else None


__all__ = [
    "StandingCheck",
    "evidence_of",
    "findings_of",
    "newest_check_is_undecided",
    "proposed_items",
    "run_standing_check",
    "title_of",
    "without_threshold",
]
