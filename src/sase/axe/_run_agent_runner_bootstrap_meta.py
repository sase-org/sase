"""Boot-time ``agent_meta.json`` seeding for the runner bootstrap phase."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from typing import Any

from sase.agent.launch_submission import LEGACY_NO_SUBMISSION_STAMP
from sase.axe.run_agent_runner_setup import write_agent_meta
from sase.core.process_identity import process_identity_token
from sase.env_contracts import (
    SASE_LAUNCH_SCRATCH_KEY_ENV,
    SASE_LAUNCH_SUBMITTED_AT_ENV,
)


def write_bootstrap_agent_meta(
    artifacts_dir: str,
    *,
    output_path: str,
    refreshed: bool,
) -> None:
    """Seed process metadata without erasing a refreshed run's launch identity."""
    agent_meta: dict[str, Any] = {}
    if refreshed:
        meta_path = os.path.join(artifacts_dir, "agent_meta.json")
        try:
            with open(meta_path, encoding="utf-8") as f:
                existing_meta = json.load(f)
            if isinstance(existing_meta, dict):
                agent_meta.update(existing_meta)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass

    submitted_at = os.environ.get(SASE_LAUNCH_SUBMITTED_AT_ENV)
    if submitted_at is not None and submitted_at != LEGACY_NO_SUBMISSION_STAMP:
        agent_meta["launch_submitted_at"] = submitted_at

    # Strand recovery is submitted as a durable proc. Carry its incident
    # ancestry in the process environment so the successor records it before
    # invoking the provider, including when bootstrap is refreshed.
    from sase.agent.escalation_lineage import (
        ESCALATION_LINEAGE_ENV,
        escalation_lineage_from_mapping,
    )

    lineage_json = os.environ.pop(ESCALATION_LINEAGE_ENV, None)
    if lineage_json:
        try:
            lineage_raw = json.loads(lineage_json)
        except json.JSONDecodeError as exc:
            raise RuntimeError("invalid strand escalation lineage payload") from exc
        lineage = escalation_lineage_from_mapping(lineage_raw)
        if lineage is None or lineage.trigger != "strand":
            raise RuntimeError("invalid strand escalation lineage payload")
        agent_meta["escalation_lineage"] = asdict(lineage)

    # Recorded before anything can fail, so a relaunch of a turn that died
    # while booting still knows its bead.
    from sase.agent.launch_bead import consume_launch_bead_env
    from sase.agent.launch_unit import consume_launch_unit_env
    from sase.agent.runner_start import consume_runner_start_env

    agent_meta.update(consume_launch_bead_env())
    agent_meta.update(consume_launch_unit_env())
    agent_meta.update(consume_runner_start_env())

    pid = os.getpid()
    agent_meta.update(
        {
            "pid": pid,
            "process_identity": process_identity_token(pid),
            "output_path": output_path,
        }
    )
    # Boot code identity for update-skew witnesses. A refresh re-exec is a
    # new process image, so it always records its own fresh identity here,
    # overwriting whatever the pre-refresh pass persisted.
    from sase.axe.runner_lifecycle_phase import boot_code_identity

    code_identity, booted_at, _ = boot_code_identity()
    agent_meta["code_identity"] = code_identity
    agent_meta["booted_at"] = booted_at
    # Durable human-authorship provenance. An explicit launch stamp wins;
    # a refreshed re-exec keeps its existing values; anything else is
    # unknown (legacy launches), never a guess.
    from sase.agent.launch_provenance import (
        PROMPT_ORIGIN_ENV,
        PROMPT_SOURCE_SURFACE_ENV,
        read_launch_provenance,
    )

    origin, surface = read_launch_provenance()
    if PROMPT_ORIGIN_ENV in os.environ:
        agent_meta["prompt_origin"] = origin
    if PROMPT_SOURCE_SURFACE_ENV in os.environ:
        agent_meta["prompt_source_surface"] = surface
    agent_meta.setdefault("prompt_origin", "unknown")
    agent_meta.setdefault("prompt_source_surface", "unknown")
    # Every descendant inherits the launch scratch key however it detaches, so
    # user-kill termination can find processes that left the runner's group.
    scratch_key = os.environ.get(SASE_LAUNCH_SCRATCH_KEY_ENV)
    if scratch_key:
        agent_meta["launch_scratch_key"] = scratch_key
    # Update-skew auto-restart provenance. The healer launches the
    # replacement with SASE_AUTO_RESTART_PROVENANCE in its segment env; the
    # replacement records it here so the identity header can render the
    # "Auto-restarted after sase update …" block. An explicit operator value
    # already on the row wins over the env (never clobber a live row).
    from sase.agent.auto_restart.provenance import (
        PROVENANCE_ENV,
        read_auto_restart_provenance,
    )

    try:
        provenance = read_auto_restart_provenance()
    finally:
        os.environ.pop(PROVENANCE_ENV, None)
    if provenance is not None and "auto_restart" not in agent_meta:
        agent_meta["auto_restart"] = provenance
    from sase.axe.runner_boot_meta import restamp_hijack_capability

    restamp_hijack_capability(agent_meta)
    write_agent_meta(artifacts_dir, agent_meta)
