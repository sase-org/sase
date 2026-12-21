"""Layout, verdict display, and document-pane behavior for the plan modal.

This facade preserves the original public import path for
:class:`PlanApprovalViewMixin`; its implementation lives in focused private modules.
"""

from __future__ import annotations

from ._plan_approval_view_document import PlanApprovalDocumentMixin
from ._plan_approval_view_layout import PlanApprovalLayoutMixin
from ._plan_approval_view_verdict import PlanApprovalVerdictMixin

__all__ = ["PlanApprovalViewMixin"]


class PlanApprovalViewMixin(
    PlanApprovalLayoutMixin,
    PlanApprovalDocumentMixin,
    PlanApprovalVerdictMixin,
):
    """Combine the modal's layout, document, and verdict view behaviors."""
