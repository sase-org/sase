"""Error types shared by the SASE block compiler modules."""

from __future__ import annotations

from collections.abc import Iterable

MODEL_SET_TWICE = "the block sets the model twice"
FAN_OUT = "the block fans out without a declared swarm"
UNDECLARED_SWARM = "the block calls a swarm macro without task_dispatch"
UNSUPPORTED_IF = "the block uses a script guard (%if::)"
UNSUPPORTED_PROC = "the block uses %proc"

_INVALID_ARGUMENTS = "the block calls a macro with invalid arguments"
_NOT_CLOSED = "the block has a call or directive that is not closed"
_COMPETING_WORKERS = "the block names more than one worker"

#: Analyzer errors that only an edit of the block can fix. Any other code can
#: also come from the machine's projects or plugins.
_RECIPE_REASONS: dict[str, str] = {
    "multiple_models_in_sase_block": MODEL_SET_TWICE,
    "malformed_macro_call": "the block has a malformed macro call",
    "unclosed_macro_call": _NOT_CLOSED,
    "unclosed_directive": _NOT_CLOSED,
    "unclosed_alternation": _NOT_CLOSED,
    "raw_segment_separator": FAN_OUT,
    "raw_fan_out": FAN_OUT,
    "missing_task_dispatch": UNDECLARED_SWARM,
    "unsupported_if_directive": UNSUPPORTED_IF,
    "unsupported_proc_directive": UNSUPPORTED_PROC,
    "unsupported_dispatch_directive": "the block uses %dispatch",
    "unsupported_repeat_directive": "the block uses %repeat",
    "user_identity_directive": "the block names its own agent",
    "competing_workers": _COMPETING_WORKERS,
    "planner_with_dispatch_macro": "the block adds a planner to a swarm",
    "multiple_projects_in_sase_block": "the block names more than one project",
    "multiple_leading_overrides": "the block names its project twice",
    "misplaced_project_override": "the block's project is not at its start",
    "missing_required_arg": _INVALID_ARGUMENTS,
    "too_many_args": _INVALID_ARGUMENTS,
    "unknown_macro_arg": _INVALID_ARGUMENTS,
    "duplicate_macro_arg": _INVALID_ARGUMENTS,
    "invalid_macro_arg_type": _INVALID_ARGUMENTS,
    "invalid_macro_arg_choice": _INVALID_ARGUMENTS,
}


class SaseBlockCompileError(ValueError):
    """Raised when a task bead's ``sase_block`` cannot safely compile.

    ``safe_reason`` is a fixed message that may leave this machine. The
    exception's own text may quote the task, so it may not.
    """

    safe_reason = "could not compile the block on this machine"

    def __init__(self, message: str, *, safe_reason: str | None = None) -> None:
        super().__init__(message)
        if safe_reason is not None:
            self.safe_reason = safe_reason


class SaseBlockRecipeError(SaseBlockCompileError):
    """The block itself is wrong, so the same block fails every time."""

    safe_reason = "the block is not valid"


def diagnostic_compile_error(
    message: str, codes: Iterable[str]
) -> SaseBlockCompileError:
    """Return the compile error for analyzer errors with these *codes*."""
    for code in codes:
        reason = _RECIPE_REASONS.get(code)
        if reason is not None:
            return SaseBlockRecipeError(message, safe_reason=reason)
    return SaseBlockCompileError(message)


__all__ = [
    "FAN_OUT",
    "MODEL_SET_TWICE",
    "SaseBlockCompileError",
    "SaseBlockRecipeError",
    "UNDECLARED_SWARM",
    "UNSUPPORTED_IF",
    "UNSUPPORTED_PROC",
    "diagnostic_compile_error",
]
