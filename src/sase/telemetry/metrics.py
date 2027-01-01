"""Module-level metric singletons.

All variables start as stubs.  ``init_telemetry()`` replaces them with in-house
accumulators when telemetry is enabled.

Consumers import from here::

    from sase.telemetry.metrics import AGENT_RUNS
    AGENT_RUNS.labels(llm_provider="claude", status="ok", workflow="").inc()
"""

from __future__ import annotations

from sase.telemetry._stubs import StubCounter, StubGauge, StubHistogram

# ---------------------------------------------------------------------------
# Agent Lifecycle
# ---------------------------------------------------------------------------
AGENT_RUNS: StubCounter = StubCounter()
AGENT_RUN_DURATION: StubHistogram = StubHistogram()
AGENT_ACTIVE: StubGauge = StubGauge()
AGENT_SPAWNS: StubCounter = StubCounter()
AGENT_KILLS: StubCounter = StubCounter()

# ---------------------------------------------------------------------------
# LLM Provider
# ---------------------------------------------------------------------------
LLM_INVOCATIONS: StubCounter = StubCounter()
LLM_INVOCATION_DURATION: StubHistogram = StubHistogram()
LLM_ERRORS: StubCounter = StubCounter()
LLM_RETRIES: StubCounter = StubCounter()
LLM_PROVIDER_AUTO_DISABLES: StubCounter = StubCounter()
RETRY_SPAWNS_TOTAL: StubCounter = StubCounter()
LLM_INPUT_TOKENS: StubCounter = StubCounter()
LLM_OUTPUT_TOKENS: StubCounter = StubCounter()
LLM_CACHE_READ_TOKENS: StubCounter = StubCounter()

# ---------------------------------------------------------------------------
# Axe Orchestrator
# ---------------------------------------------------------------------------
AXE_CYCLES: StubCounter = StubCounter()
AXE_CYCLE_DURATION: StubHistogram = StubHistogram()
AXE_LUMBERJACKS_ACTIVE: StubGauge = StubGauge()
AXE_LUMBERJACK_RESTARTS: StubCounter = StubCounter()
AXE_ERRORS: StubCounter = StubCounter()

# ---------------------------------------------------------------------------
# Machine Capacity
#
# Never incremented here: ``sase.axe.capacity_intervals`` writes each measured
# interval straight to the store, dated by when it was measured.
# ---------------------------------------------------------------------------
CAPACITY_USED_UNIT_SECONDS: StubCounter = StubCounter()
CAPACITY_LIMIT_UNIT_SECONDS: StubCounter = StubCounter()
CAPACITY_MEASURED_SECONDS: StubCounter = StubCounter()

# ---------------------------------------------------------------------------
# Hooks / Mentors / Workflows
# ---------------------------------------------------------------------------
HOOK_EXECUTIONS: StubCounter = StubCounter()
HOOK_DURATION: StubHistogram = StubHistogram()
HOOK_RETRIES: StubCounter = StubCounter()
MENTOR_EXECUTIONS: StubCounter = StubCounter()
WORKFLOW_EXECUTIONS: StubCounter = StubCounter()
WORKFLOW_DURATION: StubHistogram = StubHistogram()
ZOMBIE_DETECTIONS: StubCounter = StubCounter()

# ---------------------------------------------------------------------------
# VCS / Workspace
# ---------------------------------------------------------------------------
VCS_OPERATIONS: StubCounter = StubCounter()
WORKSPACE_ACTIVE: StubGauge = StubGauge()

# ---------------------------------------------------------------------------
# Finalizers
# ---------------------------------------------------------------------------
FINALIZER_SELECTED: StubCounter = StubCounter()
FINALIZER_ATTEMPTS: StubCounter = StubCounter()
FINALIZER_DURATION: StubHistogram = StubHistogram()
FINALIZER_RECOVERIES: StubCounter = StubCounter()
FINALIZER_SUBMISSIONS: StubCounter = StubCounter()
FINALIZER_SHARED_CLONE: StubCounter = StubCounter()
FINALIZER_DEFERRALS: StubCounter = StubCounter()

# ---------------------------------------------------------------------------
# Gate Turn
# ---------------------------------------------------------------------------
GATE_TURN_LOOKUP_DURATION: StubHistogram = StubHistogram()
GATE_TURN_LOOKUP_FALLBACKS: StubCounter = StubCounter()

# ---------------------------------------------------------------------------
# Tool Runs
# ---------------------------------------------------------------------------
TOOL_RUN_ATTEMPTS: StubCounter = StubCounter()
TOOL_RUN_RECORDING_ERRORS: StubCounter = StubCounter()
TOOL_RUN_SETTLEMENTS: StubCounter = StubCounter()
TOOL_RUN_ADMISSIONS: StubCounter = StubCounter()
TOOL_RUN_ADMISSION_WAIT: StubHistogram = StubHistogram()


# ---------------------------------------------------------------------------
# Metric definitions used by _registry.init_telemetry() to create real
# accumulators.  Each entry is (module_attr, kind, name,
# documentation, label_names, extra_kwargs).
# ---------------------------------------------------------------------------
METRIC_DEFS: list[tuple[str, str, str, str, list[str], dict]] = [
    # -- Agent Lifecycle --
    (
        "AGENT_RUNS",
        "counter",
        "sase_agent_runs_total",
        "Total agent runs",
        ["llm_provider", "status", "workflow"],
        {},
    ),
    (
        "AGENT_RUN_DURATION",
        "histogram",
        "sase_agent_run_duration_seconds",
        "Agent run duration",
        ["llm_provider", "workflow"],
        {"buckets": [10, 30, 60, 120, 300, 600, 1800, 3600]},
    ),
    (
        "AGENT_ACTIVE",
        "gauge",
        "sase_agent_active",
        "Currently active agents",
        ["llm_provider", "project"],
        {},
    ),
    (
        "AGENT_SPAWNS",
        "counter",
        "sase_agent_spawns_total",
        "Total agent spawns",
        ["llm_provider", "project"],
        {},
    ),
    (
        "AGENT_KILLS",
        "counter",
        "sase_agent_kills_total",
        "Total agent kills (reason=user for explicit user kills; reason=external for SIGTERM with no user-kill intent or handoff marker; reason=error for unhandled exceptions)",
        ["reason"],
        {},
    ),
    # -- LLM Provider --
    (
        "LLM_INVOCATIONS",
        "counter",
        "sase_llm_invocations_total",
        "Total LLM invocations",
        ["provider", "status"],
        {},
    ),
    (
        "LLM_INVOCATION_DURATION",
        "histogram",
        "sase_llm_invocation_duration_seconds",
        "LLM invocation duration",
        ["provider"],
        {},
    ),
    (
        "LLM_ERRORS",
        "counter",
        "sase_llm_errors_total",
        "Total LLM errors",
        ["provider", "error_type"],
        {},
    ),
    (
        "LLM_RETRIES",
        "counter",
        "sase_llm_retries_total",
        "Total LLM retries",
        ["provider"],
        {},
    ),
    (
        "LLM_PROVIDER_AUTO_DISABLES",
        "counter",
        "sase_llm_provider_auto_disables_total",
        "Total automatic provider disables written after a detected usage-limit error",
        ["provider"],
        {},
    ),
    (
        "RETRY_SPAWNS_TOTAL",
        "counter",
        "sase_llm_retry_spawns_total",
        "Total cross-process retry spawns (parent agent failed; spawned a fresh detached child to retry)",
        ["outcome"],
        {},
    ),
    (
        "LLM_INPUT_TOKENS",
        "counter",
        "sase_llm_input_tokens_total",
        "Total LLM input tokens",
        ["provider"],
        {},
    ),
    (
        "LLM_OUTPUT_TOKENS",
        "counter",
        "sase_llm_output_tokens_total",
        "Total LLM output tokens",
        ["provider"],
        {},
    ),
    (
        "LLM_CACHE_READ_TOKENS",
        "counter",
        "sase_llm_cache_read_tokens_total",
        "Total LLM cache read tokens",
        ["provider"],
        {},
    ),
    # -- Axe Orchestrator --
    (
        "AXE_CYCLES",
        "counter",
        "sase_axe_cycles_total",
        "Total axe cycles",
        ["cycle_type"],
        {},
    ),
    (
        "AXE_CYCLE_DURATION",
        "histogram",
        "sase_axe_cycle_duration_seconds",
        "Axe cycle duration",
        ["cycle_type"],
        {},
    ),
    (
        "AXE_LUMBERJACKS_ACTIVE",
        "gauge",
        "sase_axe_lumberjacks_active",
        "Currently active lumberjacks",
        [],
        {},
    ),
    (
        "AXE_LUMBERJACK_RESTARTS",
        "counter",
        "sase_axe_lumberjack_restarts_total",
        "Total lumberjack restarts",
        [],
        {},
    ),
    (
        "AXE_ERRORS",
        "counter",
        "sase_axe_errors_total",
        "Total axe errors",
        ["error_type"],
        {},
    ),
    # -- Machine Capacity --
    (
        "CAPACITY_USED_UNIT_SECONDS",
        "counter",
        "sase_capacity_used_unit_seconds_total",
        "Agent capacity units in use, times the seconds they were in use",
        [],
        {},
    ),
    (
        "CAPACITY_LIMIT_UNIT_SECONDS",
        "counter",
        "sase_capacity_limit_unit_seconds_total",
        "Agent capacity limit in units, times the seconds it was in force",
        [],
        {},
    ),
    (
        "CAPACITY_MEASURED_SECONDS",
        "counter",
        "sase_capacity_measured_seconds_total",
        "Seconds for which agent capacity was measured",
        [],
        {},
    ),
    # -- Hooks / Mentors / Workflows --
    (
        "HOOK_EXECUTIONS",
        "counter",
        "sase_hook_executions_total",
        "Total hook executions",
        ["hook_type", "status"],
        {},
    ),
    (
        "HOOK_DURATION",
        "histogram",
        "sase_hook_duration_seconds",
        "Hook execution duration",
        ["hook_type"],
        {},
    ),
    (
        "HOOK_RETRIES",
        "counter",
        "sase_hook_retries_total",
        "Total hook retries",
        ["hook_type"],
        {},
    ),
    (
        "MENTOR_EXECUTIONS",
        "counter",
        "sase_mentor_executions_total",
        "Total mentor executions",
        ["status"],
        {},
    ),
    (
        "WORKFLOW_EXECUTIONS",
        "counter",
        "sase_workflow_executions_total",
        "Total workflow executions",
        ["workflow", "status"],
        {},
    ),
    (
        "WORKFLOW_DURATION",
        "histogram",
        "sase_workflow_duration_seconds",
        "Workflow execution duration",
        ["workflow"],
        {},
    ),
    (
        "ZOMBIE_DETECTIONS",
        "counter",
        "sase_zombie_detections_total",
        "Total zombie detections",
        [],
        {},
    ),
    # -- VCS / Workspace --
    (
        "VCS_OPERATIONS",
        "counter",
        "sase_vcs_operations_total",
        "Total VCS operations",
        ["provider", "operation", "status"],
        {},
    ),
    (
        "WORKSPACE_ACTIVE",
        "gauge",
        "sase_workspace_active",
        "Currently active workspaces",
        ["project"],
        {},
    ),
    # -- Finalizers --
    (
        "FINALIZER_SELECTED",
        "counter",
        "sase_finalizer_selected_total",
        "Total selected finalizer instances by provider, instance, and trigger",
        ["provider", "instance", "trigger"],
        {},
    ),
    (
        "FINALIZER_ATTEMPTS",
        "counter",
        "sase_finalizer_attempts_total",
        "Total finalizer executor attempts by provider, instance, and result",
        ["provider", "instance", "result"],
        {},
    ),
    (
        "FINALIZER_DURATION",
        "histogram",
        "sase_finalizer_duration_seconds",
        "Finalizer instance execution duration",
        ["provider", "instance", "result"],
        {"buckets": [0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600]},
    ),
    (
        "FINALIZER_RECOVERIES",
        "counter",
        "sase_finalizer_recoveries_total",
        "Total finalizer recovery turns by recovery kind and result",
        ["kind", "result"],
        {},
    ),
    (
        "FINALIZER_SUBMISSIONS",
        "counter",
        "sase_finalizer_submissions_total",
        "Total finalizer declaration submissions by result and diagnostic code",
        ["result", "code"],
        {},
    ),
    (
        "FINALIZER_SHARED_CLONE",
        "counter",
        "sase_finalizer_shared_clone_total",
        "Commit finalizer shared-clone dirty-work classifications",
        ["repo_kind", "attribution_class", "classification", "upstream_ahead"],
        {},
    ),
    (
        "FINALIZER_DEFERRALS",
        "counter",
        "sase_finalizer_deferrals_total",
        "Total commit finalizer deferral decisions by typed reason and outcome",
        ["reason", "outcome"],
        {},
    ),
    (
        "GATE_TURN_LOOKUP_DURATION",
        "histogram",
        "sase_gate_turn_lookup_duration_seconds",
        "find_gate_turn_by_gate_id lookup duration, by resolution path",
        ["path"],
        {"buckets": [0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5]},
    ),
    (
        "GATE_TURN_LOOKUP_FALLBACKS",
        "counter",
        "sase_gate_turn_lookup_fallbacks_total",
        "Gate-turn lookups that fell back to the full-history scan because "
        "the indexed lookup itself could not run",
        [],
        {},
    ),
    (
        "TOOL_RUN_ATTEMPTS",
        "counter",
        "sase_tool_run_attempts_total",
        "Foreground ToolRun recording attempts (recorded vs fail-open unrecorded)",
        ["result"],
        {},
    ),
    (
        "TOOL_RUN_RECORDING_ERRORS",
        "counter",
        "sase_tool_run_recording_errors_total",
        "ToolRun ledger write failures by operation; run ids are never labels",
        ["op"],
        {},
    ),
    (
        "TOOL_RUN_SETTLEMENTS",
        "counter",
        "sase_tool_run_settlements_total",
        "Terminal ToolRun outcomes recorded by the native inline executor",
        ["state"],
        {},
    ),
    (
        "TOOL_RUN_ADMISSIONS",
        "counter",
        "sase_tool_run_admissions_total",
        "Host admission gate outcomes for capped named ToolRuns",
        ["outcome"],
        {},
    ),
    (
        "TOOL_RUN_ADMISSION_WAIT",
        "histogram",
        "sase_tool_run_admission_wait_seconds",
        "Seconds a capped named ToolRun waited for a slot before its command "
        "started or the wait ended",
        ["outcome"],
        {"buckets": [1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600, 7200]},
    ),
]


# Keep the original stub instances stable.  Instrumented modules import these
# objects before telemetry initializes; restoring the same instances in tests
# preserves forwarding for those early imports.
_INITIAL_STUBS = {attr: globals()[attr] for attr, *_ in METRIC_DEFS}


def restore_metric_stubs() -> None:
    """Restore and disconnect all module-level stub singletons."""
    for attr, stub in _INITIAL_STUBS.items():
        stub._real = None
        globals()[attr] = stub
