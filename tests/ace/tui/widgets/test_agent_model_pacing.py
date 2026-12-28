"""Only saved reservation and admission facts belong on an agent's Context card."""

from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment_filesystem import (
    enrich_agent_from_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment_wire import (
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel._agent_display_header import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_display_header_summary import (
    build_detail_header_summary,
    cache_detail_header_summary,
    should_refresh_detail_header_summary,
)
from sase.core.agent_scan_list_conversion import agent_artifact_list_scan_wire_from_dict
from sase.core.agent_scan_wire_conversion import agent_artifact_records_from_dicts


def _agent(tmp_path):
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo",
        project_file=str(tmp_path / "demo.sase"),
        status="QUEUED",
        start_time=datetime(2026, 12, 27, 15),
        artifacts_dir=str(tmp_path),
        model="gpt-6.3-astra",
        llm_provider="codex",
        model_alias="medium",
        reasoning_effort="xhigh",
    )


def test_entering_queue_rechecks_reservation_once(tmp_path):
    widget = SimpleNamespace()
    agent = _agent(tmp_path)
    lanes = frozenset({"wait-beads"})
    agent.status = "STARTING"
    cache_detail_header_summary(
        widget, agent, build_detail_header_summary(agent, lanes=lanes)
    )
    assert "wait-beads" not in should_refresh_detail_header_summary(widget, agent)
    agent.status = "QUEUED"
    assert "wait-beads" in should_refresh_detail_header_summary(widget, agent)
    cache_detail_header_summary(
        widget, agent, build_detail_header_summary(agent, lanes=lanes)
    )
    assert "wait-beads" not in should_refresh_detail_header_summary(widget, agent)


@pytest.mark.parametrize("loader", ["compact", "full", "filesystem"])
def test_context_changes_from_provisional_to_saved_reason(tmp_path, loader):
    agent = _agent(tmp_path)
    meta = tmp_path / "agent_meta.json"
    meta.write_text(
        json.dumps(
            {
                "model_alias_reservation": {
                    "alias": "medium",
                    "paced": True,
                    "provisional": True,
                }
            }
        )
    )
    summary = build_detail_header_summary(agent, lanes=frozenset({"wait-beads"}))
    preview, _ = build_header_text(agent, summary=summary, detach_identity=True)
    assert (
        "CODEX(gpt-6.3-astra) @ xhigh ← @medium · likely, decided at start"
        in preview.plain
    )
    assert "Why:" not in preview.plain

    sentence = "claude has 3 points to spare, so @medium steps up to its @large model."
    data = {
        "model": "opus",
        "llm_provider": "claude",
        "reasoning_effort": "high",
        "model_alias": "medium",
        "model_pacing": {"size": "medium", "sentence": sentence},
    }
    meta.write_text(json.dumps(data))
    record = {
        "project_name": "demo",
        "project_dir": str(tmp_path),
        "project_file": agent.project_file,
        "workflow_dir_name": "run",
        "artifact_dir": str(tmp_path),
        "timestamp": "20261227150000",
    }
    agent.status = "RUNNING"
    if loader == "compact":
        snapshot = agent_artifact_list_scan_wire_from_dict(
            {
                "schema_version": 1,
                "projects_root": str(tmp_path),
                "records": [{**record, "meta": data}],
            }
        )
        enrich_agent_from_compact_meta(agent, snapshot.records[0].meta, None)
    elif loader == "full":
        full = agent_artifact_records_from_dicts([{**record, "agent_meta": data}])[0]
        enrich_agent_from_meta_wire(agent, full.agent_meta, None)
    else:
        enrich_agent_from_meta(agent, str(tmp_path))
    meta.unlink()
    for detached in (False, True):
        header, _ = build_header_text(agent, summary=summary, detach_identity=detached)
        assert "CLAUDE(opus) @ high ← @medium · paced" in header.plain
        assert "Why:   " + sentence in header.plain
        assert "likely" not in header.plain
        assert header.plain.count("Model:") == 1


@pytest.mark.parametrize(
    "reservation", [None, {"alias": "medium"}, {"provisional": False}]
)
def test_ordinary_queued_alias_has_no_pacing_annotation(tmp_path, reservation):
    agent = _agent(tmp_path)
    (tmp_path / "agent_meta.json").write_text(
        json.dumps({"model_alias_reservation": reservation})
    )
    summary = build_detail_header_summary(agent, lanes=frozenset({"wait-beads"}))
    header, _ = build_header_text(agent, summary=summary)
    assert "← @medium\n" in header.plain
    assert "Why:" not in header.plain
