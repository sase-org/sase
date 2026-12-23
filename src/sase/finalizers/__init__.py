"""Host-owned finalizer foundation.

The public names resolve on first use. Light siblings such as
``sase.finalizers.view_vocabulary`` are imported during TUI startup, so an eager
re-export here would put the whole controller and plan closure on that path.
"""

from typing import TYPE_CHECKING

from sase._lazy_exports import lazy_dir, lazy_getattr

__all__ = [
    "FINALIZER_PLAN_AUTHORITY_FILENAME",
    "FINALIZER_PLAN_FILENAME",
    "FinalizerPlanError",
    "FinalizerPlanIntegrityError",
    "ResolvedFinalizerPlan",
    "authenticate_resolved_finalizer_plan",
    "resolve_and_persist_finalizer_plan",
    "run_finalizers",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "FINALIZER_PLAN_AUTHORITY_FILENAME": (
        "sase.finalizers.plan",
        "FINALIZER_PLAN_AUTHORITY_FILENAME",
    ),
    "FINALIZER_PLAN_FILENAME": ("sase.finalizers.plan", "FINALIZER_PLAN_FILENAME"),
    "FinalizerPlanError": ("sase.finalizers.plan", "FinalizerPlanError"),
    "FinalizerPlanIntegrityError": (
        "sase.finalizers.plan",
        "FinalizerPlanIntegrityError",
    ),
    "ResolvedFinalizerPlan": ("sase.finalizers.plan", "ResolvedFinalizerPlan"),
    "authenticate_resolved_finalizer_plan": (
        "sase.finalizers.plan",
        "authenticate_resolved_finalizer_plan",
    ),
    "resolve_and_persist_finalizer_plan": (
        "sase.finalizers.plan",
        "resolve_and_persist_finalizer_plan",
    ),
    "run_finalizers": ("sase.finalizers.controller", "run_finalizers"),
}

if TYPE_CHECKING:
    from sase.finalizers.controller import run_finalizers
    from sase.finalizers.plan import (
        FINALIZER_PLAN_AUTHORITY_FILENAME,
        FINALIZER_PLAN_FILENAME,
        FinalizerPlanError,
        FinalizerPlanIntegrityError,
        ResolvedFinalizerPlan,
        authenticate_resolved_finalizer_plan,
        resolve_and_persist_finalizer_plan,
    )


def __getattr__(name: str) -> object:
    """Resolve finalizer re-exports without importing the controller up front."""
    return lazy_getattr(__name__, globals(), _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return lazy_dir(globals(), _LAZY_EXPORTS)


# PEP 562 entry points are called by Python, not by normal in-file code.
_PEP562_HOOKS = (__getattr__, __dir__)
_PACKAGE_GETATTR = __getattr__
_PACKAGE_DIR = __dir__
