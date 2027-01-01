"""Reviewed marker path-passing sites in user-facing and shared read surfaces."""

from __future__ import annotations

from tests._agent_artifact_marker_audit_helpers import PathPassingReview

REVIEWED_SURFACES_CONTEXTS: dict[str, PathPassingReview] = {
    "src/sase/agents_sync/_publication_state_repair_observations_markers.py:observations_from_artifact_files": PathPassingReview(
        exemption=(
            "Read-only published-state repair: agent_meta.json, done.json, "
            "waiting.json, and pending_question.json are observed to classify "
            "one selected run; no marker is written."
        ),
    ),
    "src/sase/ace/tui/models/_loaders/_workflow_loaders.py:load_workflow_states": (
        PathPassingReview(
            exemption=(
                "Read-only workflow enrichment: agent_meta.json is read to skip "
                "dead-pid FAILED derivation for agent-session-shell members and to "
                "locate the runner output log for the TUI fallback."
            ),
        )
    ),
    "src/sase/ace/tui/models/_loaders/_meta_enrichment_filesystem_impl.py:enrich_agent_from_meta": PathPassingReview(
        exemption=(
            "Read-only model enrichment: plan_path.json and agent_meta.json are "
            "inspected only to populate display fields on an already discovered "
            "agent row."
        ),
    ),
    (
        "src/sase/ace/tui/actions/agents/_directive_persistence_update.py:"
        "_bind_new_turn_wait_records"
    ): PathPassingReview(
        exemption=(
            "Read-only bind-new-at-apply skip: agent_meta.json and waiting.json "
            "are read only to collect turn names that already have identity "
            "records; bind_wait_target builds in-memory records and live writes "
            "go through _patch_agent_meta / _write_waiting_marker."
        ),
    ),
    (
        "src/sase/ace/tui/models/_loaders/_workflow_loaders.py:"
        "_has_monitored_done_marker"
    ): PathPassingReview(
        exemption=(
            "Read-only settled agent-session-shell check: done.json is inspected only "
            "to test whether its outcome is 'monitored' or 'gated' so the "
            "workflow-state projection can skip the vestigial launch-scaffolding "
            "row."
        ),
    ),
    "src/sase/history/chat_fork/clan.py:_format_clan_member": PathPassingReview(
        exemption=(
            "Read-only clan fork context assembly: agent_meta.json and done.json "
            "are inspected only to report member model and outcome metadata."
        ),
    ),
    "src/sase/history/chat_fork/agent_session.py:_format_agent_session_member": PathPassingReview(
        exemption=(
            "Read-only agent-session fork context assembly: agent_meta.json and done.json "
            "are inspected only to report member model and outcome metadata."
        ),
    ),
    "src/sase/history/chat_fork/continuation/_load.py:load_agent_meta": (
        PathPassingReview(
            exemption=(
                "Read-only continuation replay assembly: agent_meta.json is "
                "inspected only to recover continuation parent, intent, checkpoint, "
                "workspace, and node refs, or to decide whether a proc source must "
                "stay an opaque legacy boundary."
            ),
        )
    ),
    "src/sase/ace/tui/widgets/artifacts/agents_detail.py:load_agent_detail": (
        PathPassingReview(
            exemption=(
                "Read-only Artifacts Agent pane detail lookup: agent_meta.json "
                "is read only to recover the chat_path shown in the lazy detail "
                "panel, off the shared ArtifactFileCache; no marker is written."
            ),
        )
    ),
    "src/sase/ace/tui/widgets/prompt_panel/_agent_model_pacing.py:queued_model_alias": PathPassingReview(
        exemption=(
            "Read-only Context card enrichment: agent_meta.json is read to learn "
            "whether a queued agent's model reservation is still provisional; no "
            "marker is written."
        ),
    ),
    "src/sase/ace/tui/widgets/decks/record/facts.py:_load_chat_path": (
        PathPassingReview(
            exemption=(
                "Read-only Record Provenance extras lookup: agent_meta.json is "
                "read only to recover the chat_path shown on the Provenance "
                "card, off the shared ArtifactFileCache on the worker thread; "
                "no marker is written."
            ),
        )
    ),
    "src/sase/ace/tui/modals/node_finder_preview_loader.py:_source_paths": (
        PathPassingReview(
            exemption=(
                "Read-only Node Finder preview freshness probe: agent_meta.json "
                "is listed only as an mtime/size source alongside live_reply, "
                "timestamp, and prompt files, stat'd only to detect a changed "
                "preview source; the loader never writes a marker."
            ),
        )
    ),
    "src/sase/core/agent_hold_facade.py:agent_armer_wire_for_artifacts": PathPassingReview(
        exemption=(
            "Read-only hold-armer identity lookup: agent_meta.json is read to "
            "recover the arming agent's name/pid/agent-session/clan, and done.json's "
            "path is only recorded on the wire record for a later existence "
            "check by the liveness prober; no marker is written here."
        ),
    ),
    "src/sase/main/instructions_handler.py:_latest_agent_run": PathPassingReview(
        exemption=(
            "Read-only render preview lookup: agent_meta.json is read only "
            "to return one agent's newest run record for fact derivation; "
            "no marker is written here."
        ),
    ),
    "src/sase/main/instructions_handler.py:_agent_base_facts": PathPassingReview(
        exemption=(
            "Read-only render preview facts: agent_meta.json provider fields "
            "and an optional recorded instruction manifest are read only to "
            "derive preview facts; no marker is written here."
        ),
    ),
    "src/sase/instructions/_readout_build.py:build_readout": (
        PathPassingReview(
            exemption=(
                "Read-only finalization readout: agent_meta.json is read "
                "through the readout read_json helper and done.json is only "
                "probed with is_file() to select and classify recent runs "
                "for the readout table; no marker is written."
            ),
        )
    ),
    "src/sase/instructions/_readout_classify.py:classify_artifact_dir": (
        PathPassingReview(
            exemption=(
                "Read-only readout classification: agent_meta.json is read "
                "through the readout read_json helper only when the caller "
                "supplied no meta, to classify one artifact dir's "
                "declaration and handoff evidence; no marker is written."
            ),
        )
    ),
    "src/sase/history/chat_fork/common.py:fork_source_hijack_status": PathPassingReview(
        exemption=(
            "Read-only transcript framing: done.json is inspected to classify "
            "whether the predecessor was hijacked; no marker is written."
        ),
    ),
    "src/sase/doctor/checks_agent_hijack.py:_load_agent_meta": PathPassingReview(
        exemption=(
            "Read-only doctor check: agent_meta.json is opened only to see "
            "whether the live runner stamped hijack support; no marker is "
            "written."
        ),
    ),
}
