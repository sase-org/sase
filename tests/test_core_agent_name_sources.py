"""The Python adapter over the core's cached name-source scan."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.core.agent_name_sources import (
    AgentNameSourcesRequest,
    agent_name_sources_signature,
    scan_agent_name_sources,
)

SUFFIX = "20261201090000"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    folder = tmp_path / "projects" / "proj" / "artifacts" / "ace-run" / SUFFIX
    folder.mkdir(parents=True)
    (folder / "agent_meta.json").write_text(json.dumps({"name": "a", "other": 1}))
    (folder / "done.json").write_text("{}")
    bundles = tmp_path / "dismissed_bundles" / "202612"
    bundles.mkdir(parents=True)
    (bundles / "one.json").write_text(json.dumps({"other": 1}))
    # Python reads NaN and the core does not.
    (bundles / "two.json").write_text('{"name": NaN}')
    return tmp_path


def test_scan_reports_requested_fields_and_reuses_them(home: Path) -> None:
    request = AgentNameSourcesRequest.current(["name"], sase_home=home)

    cold = scan_agent_name_sources(request)

    [artifact] = cold["artifacts"]
    assert artifact["project_name"] == "proj"
    assert artifact["workflow_dir"] == "ace-run"
    assert artifact["meta"]["status"] == "object"
    assert artifact["meta"]["fields"] == {"name": "a"}
    # An empty object still means done.
    assert artifact["done"]["status"] == "object"
    assert artifact["done"]["nonempty"] is False
    by_name = {Path(row["path"]).name: row for row in cold["bundles"]}
    assert by_name["one.json"]["nonempty"] is True
    assert by_name["one.json"]["fields"] == {}
    assert by_name["two.json"]["status"] == "unparsed"
    assert by_name["two.json"]["version"] is not None
    assert cold["walk_errors"] == [] and cold["read_errors"] == 0

    warm = scan_agent_name_sources(request)
    assert (warm["artifacts"], warm["bundles"]) == (cold["artifacts"], cold["bundles"])


def test_signature_follows_the_sources(home: Path) -> None:
    request = AgentNameSourcesRequest.current(["name"], sase_home=home)
    scanned = scan_agent_name_sources(request)["signature"]
    assert scanned is not None
    assert agent_name_sources_signature(request) == scanned

    (home / "dismissed_bundles" / "202612" / "three.json").write_text("{}")

    assert agent_name_sources_signature(request) != scanned


def test_request_captures_current_project_aliases(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots: list[object] = []

    def load(root: object) -> dict[str, str]:
        roots.append(root)
        return {"alias": "proj"}

    monkeypatch.setattr("sase.project_aliases.load_project_alias_map", load)

    request = AgentNameSourcesRequest.current(["name"], sase_home=home)

    assert roots == [home / "projects"]
    assert request.project_aliases == {"alias": "proj"}
    assert scan_agent_name_sources(request)["artifacts"]
