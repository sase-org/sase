"""Shared environment hygiene for agent and system process boundaries."""

from collections.abc import MutableMapping


def scrub_agent_identity_env(env: MutableMapping[str, str]) -> None:
    """Remove ambient per-agent identity and behavior variables from *env*."""
    for key in list(env):
        if key == "SASE_AGENT" or key.startswith("SASE_AGENT_"):
            env.pop(key, None)
    # The synchronous kill ceiling and the soft escalation ceiling belong to
    # the starter's provider harness, never to a child agent, monitor, proc,
    # or chop script. Popped by exact key so
    # SASE_PROVIDER_TEARDOWN_GRACE_SECONDS survives.
    env.pop("SASE_PROVIDER_SYNC_CEILING_SECONDS", None)
    env.pop("SASE_PROVIDER_SYNC_SOFT_CEILING_SECONDS", None)


def scrub_chop_context_env(env: MutableMapping[str, str]) -> None:
    """Remove ambient per-chop/job context variables from *env*."""
    for key in list(env):
        if key.startswith(("SASE_CHOP_", "SASE_JOB_")):
            env.pop(key, None)


def scrub_proc_operation_env(env: MutableMapping[str, str]) -> None:
    """Remove ambient proc-operation ownership variables from *env*."""
    for key in list(env):
        if key.startswith("SASE_PROC_"):
            env.pop(key, None)


def scrub_proc_operation_sidecar_env(env: MutableMapping[str, str]) -> None:
    """Remove only the proc operation-sidecar contract from *env*.

    Narrower than :func:`scrub_proc_operation_env`: a gate command runs
    inside the answering proc's lifetime and process tree, so ``SASE_PROC_ID``,
    ``SASE_PROC_LOG_PATH``, and ``SASE_PROC_SESSION_ID`` stay accurate.
    Only the sidecar contract belongs to the proc's own command.
    """
    from sase.ops.models import OPERATION_ENV, REQUEST_ENV, RESULT_ENV

    env.pop(REQUEST_ENV, None)
    env.pop(RESULT_ENV, None)
    env.pop(OPERATION_ENV, None)


def scrub_executor_ownership_env(env: MutableMapping[str, str]) -> None:
    """Remove ambient executor-ownership variables from *env*.

    An agent is a new ownership root: nothing its shell runs was captured
    by an ancestor monitor, proc, tool run, or gate decision run. Drops
    ``SASE_TOOL_*``, ``SASE_MONITOR_*``, ``SASE_PROC_*``, and the gate-run
    marker, so a follow-up agent a gate launches is never itself gate-owned.
    The inherited bead event origin goes too: the agent writes as itself. So
    does an ancestor's launch bead and unit: this agent may be for other work.
    So do the ``SASE_RECOVERY_*`` guards of the recovery proc that launched it:
    they vouch for that one epic, and the agent's own ``sase bead work`` calls
    for any other epic would be refused.
    Kept separate from :func:`scrub_agent_identity_env`, which also runs
    inside monitor and proc supervisors where those owner variables are set
    on purpose.
    """
    from sase.agent.launch_bead import scrub_launch_bead_env
    from sase.agent.launch_unit import scrub_launch_unit_env
    from sase.env_contracts import SASE_BEAD_EVENT_ORIGIN_ENV, SASE_GATE_RUN_ID_ENV

    for key in list(env):
        if key.startswith(
            ("SASE_TOOL_", "SASE_MONITOR_", "SASE_PROC_", "SASE_RECOVERY_")
        ):
            env.pop(key, None)
    env.pop(SASE_GATE_RUN_ID_ENV, None)
    env.pop(SASE_BEAD_EVENT_ORIGIN_ENV, None)
    scrub_launch_bead_env(env)
    scrub_launch_unit_env(env)


def mark_gate_run_env(env: MutableMapping[str, str], gate_id: str) -> None:
    """Mark *env* as owned by *gate_id*'s decision run.

    The marker makes the process (and everything that inherits its
    environment) immune to kills that do not target that gate. The launch
    scratch key is dropped at the same time: a decision run must never carry
    the identity of the agent that created the gate or answered it, or that
    agent's kill would sweep it.
    """
    from sase.env_contracts import SASE_GATE_RUN_ID_ENV, SASE_LAUNCH_SCRATCH_KEY_ENV

    env[SASE_GATE_RUN_ID_ENV] = gate_id
    env.pop(SASE_LAUNCH_SCRATCH_KEY_ENV, None)
