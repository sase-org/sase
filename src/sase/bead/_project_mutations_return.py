"""Return-record mutation operations for :class:`sase.bead.project.BeadProject`."""

from __future__ import annotations

import getpass
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.model import Issue, ReturnOutcome

if TYPE_CHECKING:
    from collections.abc import Callable


class BeadProjectMutationReturnMixin:
    """Rust-backed return-record methods for ``BeadProject``."""

    beads_dir: Path
    _current_time: Callable[[], str]
    _record_mutation_outcome: Callable[[dict[str, object]], None]
    _refresh_config_after_mutation: Callable[[], None]

    if TYPE_CHECKING:

        @property
        def owner(self) -> str: ...

    def record_return(
        self,
        issue_id: str,
        *,
        outcome: ReturnOutcome | str,
        summary: str,
        verify: str,
        evidence: Sequence[str] = (),
        no_evidence: str | None = None,
        answer_digest: str | None = None,
    ) -> Issue:
        """Record (or replace) a return on an open bead.

        Actor and run come from the same agent identity and host-run
        provenance used for closes. Outside a run, the store owner (or the
        local user) is the actor and ``run`` is omitted. Core stamps
        ``recorded_at``. Recording never changes status. *answer_digest* is
        the receipt for a bead that requires an answer; leaving it out keeps
        the receipt of the return this one replaces.
        """
        from sase.agent.identity import discover_agent_identity
        from sase.bead.close_provenance import host_run_close_provenance
        from sase.core import bead_mutation_facade as rust_beads

        identity = discover_agent_identity()
        recorded_by = (
            (identity.name if identity is not None else "")
            or self.owner.strip()
            or getpass.getuser()
        )
        provenance = host_run_close_provenance()
        run = None
        if provenance is not None:
            run_id = str(provenance.get("run_id") or "").strip()
            run = run_id or None
        outcome_value = outcome.value if isinstance(outcome, ReturnOutcome) else outcome
        issue, payload = rust_beads.record_return(
            self.beads_dir,
            issue_id,
            outcome=outcome_value,
            summary=summary,
            verify=verify,
            evidence=list(evidence),
            no_evidence=no_evidence,
            answer_digest=answer_digest,
            recorded_by=recorded_by,
            run=run,
            now=self._current_time(),
        )
        self._record_mutation_outcome(payload)
        self._refresh_config_after_mutation()
        return issue
