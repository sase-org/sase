"""Requested hoods filter indexed and dismissed records before hydration."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.agents_sync import inventory_scope, inventory_sources
from tests.agents_sync._inventory_scope_helpers import IDENTITY
from tests.agents_sync.inventory_fixtures import make_target


def test_dismissed_summaries_are_filtered_before_json_hydration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selected_path = tmp_path / "foo.json"
    unrelated_path = tmp_path / "other.json"
    selected_path.write_text(json.dumps({"agent_name": "foo.old", "raw_suffix": "1"}))
    unrelated_path.write_text(
        json.dumps({"agent_name": "other.dismissed", "raw_suffix": "2"})
    )
    reads: list[str] = []
    queries: list[dict[str, object]] = []
    real = inventory_sources._read_json_object

    def spy(path: Path, required: bool = True) -> dict[str, object] | None:
        reads.append(str(path))
        return real(path, required=required)

    monkeypatch.setattr(inventory_sources, "_read_json_object", spy)
    monkeypatch.setattr(
        inventory_sources,
        "load_dismissed_bundle_summaries",
        lambda **kwargs: (
            queries.append(kwargs)
            or [
                SimpleNamespace(
                    bundle_path=str(selected_path),
                    agent_name="foo.old",
                    cl_name="foo.old",
                    agent_session=None,
                ),
                SimpleNamespace(
                    bundle_path=str(unrelated_path),
                    agent_name="other.dismissed",
                    cl_name="other.dismissed",
                    agent_session=None,
                ),
            ]
        ),
    )
    loaded = inventory_sources.dismissed_records(
        make_target(tmp_path),
        identity=IDENTITY,
        requested_hoods=frozenset({"foo"}),
    )

    assert [source for _raw, source in loaded] == [str(selected_path)]
    assert len(queries) == 1
    query = queries[0]
    assert query["project_name"] == "proj"
    assert query["agent_names"] == {"foo", "athena.foo", "alice.athena.foo"}
    assert query["identity_prefixes"] == {
        "foo",
        "foo.",
        "foo--",
        "athena.foo",
        "athena.foo.",
        "athena.foo--",
        "alice.athena.foo",
        "alice.athena.foo.",
        "alice.athena.foo--",
    }
    assert query["limit"] is None
    assert str(selected_path) in reads
    assert str(unrelated_path) not in reads


def test_artifact_index_query_pushes_requested_hood_candidates_before_hydration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = make_target(tmp_path)
    index_path = tmp_path / "agent-artifacts.sqlite"
    index_path.touch()
    captured: dict[str, object] = {}
    monkeypatch.setattr(inventory_sources, "sase_projects_dir", lambda: tmp_path)
    monkeypatch.setattr(
        inventory_sources,
        "default_agent_artifact_index_path",
        lambda: index_path,
    )

    def query(_index, _projects, query_wire, _options):
        captured["query"] = query_wire
        return SimpleNamespace(
            records=(),
            stats=SimpleNamespace(json_decode_errors=0, os_errors=0),
        )

    monkeypatch.setattr(inventory_sources, "query_agent_artifact_index", query)

    records, diagnostics = inventory_sources.indexed_records(
        target,
        identity=IDENTITY,
        requested_hoods=frozenset({"foo"}),
    )

    assert records == ()
    assert diagnostics == []
    query_wire = captured["query"]
    assert query_wire.candidate_filter == inventory_sources._hood_candidate_filter(
        frozenset({"foo"}), IDENTITY
    )
    filters = query_wire.candidate_filter["filters"]
    assert {item["value"] for item in filters} >= {
        "foo",
        "foo.",
        "foo--",
        "athena.foo",
        "alice.athena.foo",
    }


def test_indexed_and_dismissed_scope_helpers_cover_fallbacks_and_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_dir = tmp_path / "run-disk"
    artifact_dir.mkdir()
    (artifact_dir / "done.json").write_text(
        json.dumps({"name": "alice.athena.research.9o.disk"}),
        encoding="utf-8",
    )
    wire_whitespace = SimpleNamespace(
        artifact_dir=str(artifact_dir),
        agent_meta=SimpleNamespace(name="   "),
        done=None,
    )
    assert (
        inventory_scope.indexed_record_in_requested_hoods(
            wire_whitespace, {"research.9o"}, IDENTITY
        )
        is True
    )
    assert (
        inventory_scope.indexed_record_in_requested_hoods(
            wire_whitespace, {"research"}, IDENTITY
        )
        is False
    )

    empty_summary = SimpleNamespace(agent_name="", cl_name=None, agent_session=None)
    assert (
        inventory_scope.dismissed_summary_in_requested_hoods(
            empty_summary, {"research.9o"}, IDENTITY
        )
        is None
    )
    mismatch_summary = SimpleNamespace(
        agent_name="research.9o--code.sub",
        cl_name="proj",
        agent_session=None,
    )
    assert (
        inventory_scope.dismissed_summary_in_requested_hoods(
            mismatch_summary, {"research.9o"}, IDENTITY
        )
        is False
    )
    assert (
        inventory_scope.dismissed_summary_in_requested_hoods(
            mismatch_summary, {"research"}, IDENTITY
        )
        is True
    )
    assert (
        inventory_scope.dismissed_payload_in_requested_hoods(
            {"patch_name": "athena.research.9o.patch"},
            {"research.9o"},
            IDENTITY,
        )
        is True
    )
    assert (
        inventory_scope.dismissed_payload_in_requested_hoods(
            {},
            {"research.9o"},
            IDENTITY,
        )
        is None
    )

    # Bounded classification reuse stays capped at 8192 and hits on repeated names.
    inventory_scope._cached_publication_hood.cache_clear()
    calls: list[str] = []
    real_pub_hood = inventory_scope.publication_hood

    def spy_pub_hood(name: str) -> str:
        calls.append(name)
        return real_pub_hood(name)

    monkeypatch.setattr(inventory_scope, "publication_hood", spy_pub_hood)
    assert inventory_scope._local_name_in_requested_hoods(
        "research.9o.reuse", {"research.9o"}, IDENTITY
    )
    assert (
        inventory_scope._local_name_in_requested_hoods(
            "research.9o.reuse", {"research.other"}, IDENTITY
        )
        is False
    )
    assert calls == ["research.9o.reuse"]
    info = inventory_scope._cached_publication_hood.cache_info()
    assert info.maxsize == 8192
    assert info.hits >= 1


def test_dismissed_records_pushes_research_prefixes_before_hydration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hit_path = tmp_path / "hit.json"
    similar_path = tmp_path / "similar.json"
    fallback_path = tmp_path / "fallback.json"
    hit_path.write_text(
        json.dumps({"agent_name": "alice.athena.research.9o.final", "raw_suffix": "1"})
    )
    similar_path.write_text(
        json.dumps({"agent_name": "research.9o2.other", "raw_suffix": "2"})
    )
    fallback_path.write_text(
        json.dumps({"agent_name": "research.9o--code.sub", "raw_suffix": "3"})
    )
    reads: list[str] = []
    real = inventory_sources._read_json_object

    def spy(path: Path, required: bool = True):
        reads.append(str(path))
        return real(path, required=required)

    monkeypatch.setattr(inventory_sources, "_read_json_object", spy)
    monkeypatch.setattr(
        inventory_sources,
        "load_dismissed_bundle_summaries",
        lambda **_kwargs: [
            SimpleNamespace(
                bundle_path=str(hit_path),
                agent_name="alice.athena.research.9o.final",
                cl_name="proj",
                agent_session=None,
            ),
            SimpleNamespace(
                bundle_path=str(similar_path),
                agent_name="research.9o2.other",
                cl_name="proj",
                agent_session=None,
            ),
            SimpleNamespace(
                bundle_path=str(fallback_path),
                agent_name="research.9o--code.sub",
                cl_name="proj",
                agent_session=None,
            ),
        ],
    )

    loaded = inventory_sources.dismissed_records(
        make_target(tmp_path),
        identity=IDENTITY,
        requested_hoods=frozenset({"research.9o"}),
    )

    assert [source for _raw, source in loaded] == [str(hit_path)]
    assert reads == [str(hit_path)]
