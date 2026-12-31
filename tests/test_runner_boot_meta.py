"""Boot-meta keys survive directive extraction and runner-side re-stamps."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_bead import launch_bead_env
from sase.agent.launch_unit import launch_unit_env
from sase.agent.runner_start import RUNNER_START_ID_ENV
from sase.axe import run_agent_markers
from sase.axe._run_agent_runner_bootstrap_meta import write_bootstrap_agent_meta
from sase.axe.runner_boot_meta import RUNNER_BOOT_META_KEYS
from sase.env_contracts import SASE_LAUNCH_SCRATCH_KEY_ENV
from tests._agent_names_extract_fixtures import run_extract


def test_preserved_agent_metadata_keeps_runner_boot_keys(tmp_path: Path) -> None:
    from sase.axe.run_agent_directive_metadata import preserved_agent_metadata

    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    (artifacts_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "runner_capabilities": ["hijack"],
                "code_identity": {"schema_version": 1, "roots": []},
                "booted_at": "2026-11-06T12:00:00+00:00",
                "launch_scratch_key": "agent-ws3-fixture",
                "prompt_origin": "human",
                "prompt_source_surface": "cli",
                "escalation_lineage": {
                    "incident_id": "incident-1",
                    "trigger": "question",
                    "from_rung": "@medium",
                    "to_rung": "@xlarge",
                    "predecessor": "worker-0",
                },
                "launch_bead_id": "sase-9",
                "launch_bead_close_event": "sase-9:000002:issue_closed",
                "swarm_owner": "sase-9.pick",
                "follows": ["sase-9"],
                "launch_unit": "req/unit-1/abc",
                "runner_start_id": "0123abcd",
            }
        ),
        encoding="utf-8",
    )

    preserved = preserved_agent_metadata(str(artifacts_dir))

    for key in RUNNER_BOOT_META_KEYS:
        assert key in preserved, key
    assert preserved["runner_capabilities"] == ["hijack"]
    assert preserved["launch_scratch_key"] == "agent-ws3-fixture"
    assert preserved["swarm_owner"] == "sase-9.pick"
    assert preserved["follows"] == ["sase-9"]
    assert preserved["escalation_lineage"]["to_rung"] == "@xlarge"


def test_bootstrap_then_directive_extract_keeps_runner_boot_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, "agent-ws3-invariant")
    launch_env = {
        **launch_bead_env(
            "sase-9", "event-1", swarm_owner="sase-9.pick", follows=["sase-9"]
        ),
        **launch_unit_env("req", "unit-1", "abc"),
        RUNNER_START_ID_ENV: "0123abcd",
    }
    for name, value in launch_env.items():
        monkeypatch.setenv(name, value)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_bootstrap_agent_meta(str(artifacts), output_path="out.log", refreshed=False)
    boot = json.loads((artifacts / "agent_meta.json").read_text(encoding="utf-8"))
    boot["escalation_lineage"] = {
        "incident_id": "incident-1",
        "trigger": "question",
        "from_rung": "@medium",
        "to_rung": "@xlarge",
        "predecessor": "worker-0",
    }
    (artifacts / "agent_meta.json").write_text(json.dumps(boot), encoding="utf-8")
    for key in RUNNER_BOOT_META_KEYS:
        if key == "launch_scratch_key":
            assert boot[key] == "agent-ws3-invariant"
        else:
            assert key in boot, key

    extracted = run_extract(
        tmp_path,
        prompt="%model:fakey/fakey-large@high\nContinue the assigned work.",
        cl_name="ace(run)-invariant",
        workspace_num=3,
    )
    meta = extracted["meta"]
    for key in RUNNER_BOOT_META_KEYS:
        assert key in meta, key
        assert meta[key] == boot[key]


def test_marker_write_restamps_hijack_capability_for_this_process(
    tmp_path: Path,
) -> None:
    meta: dict[str, Any] = {"pid": os.getpid()}
    with patch.object(run_agent_markers, "write_agent_meta_atomic"):
        run_agent_markers.write_agent_meta(str(tmp_path), meta)
    assert meta["runner_capabilities"] == ["hijack"]


def test_marker_write_does_not_restamp_hijack_capability_for_another_process(
    tmp_path: Path,
) -> None:
    meta: dict[str, Any] = {"pid": os.getpid() + 1}
    with patch.object(run_agent_markers, "write_agent_meta_atomic"):
        run_agent_markers.write_agent_meta(str(tmp_path), meta)
    assert "runner_capabilities" not in meta
