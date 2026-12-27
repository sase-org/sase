"""Research report and research clan lookups."""

from __future__ import annotations

from types import SimpleNamespace

from sase.agent import (
    _host_completion_history,
    _host_completion_research,
    _host_completion_verdict,
    host_completion,
)
from tests._host_completion_fakes import patch_projects_root, snapshot


def test_lookup_research_report_accepts_only_explicit_canonical_reports(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        _host_completion_research,
        "find_named_agent",
        lambda name, **_k: SimpleNamespace(
            name=name, artifacts_dir=f"/projects/demo/artifacts/ace-run/{name}"
        ),
    )
    rows = [
        SimpleNamespace(
            id="explicit:canon1",
            label="research:202612/my_topic/my_topic.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path="/research/202612/my_topic/my_topic.md",
        ),
        SimpleNamespace(
            id="explicit:final_draft",
            label="research:202612/my_topic/my_topic__final.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path="/research/202612/my_topic/my_topic__final.md",
        ),
        SimpleNamespace(
            id="explicit:cdx_draft",
            label="research:202612/my_topic/my_topic__cdx.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:assets_md",
            label="research:202612/my_topic_assets/notes.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:assets_sub",
            label="research:202612/my_topic/my_topic_assets/diagram.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="default:implicit",
            label="research:202612/my_topic/my_topic.md",
            agent_name="research.sase_1.final",
            explicit=False,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:wrong_owner",
            label="research:202612/other/other.md",
            agent_name="research.sase_1.linker",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:unowned",
            label="research:202612/unowned/unowned.md",
            agent_name=None,
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:followup_canon",
            label="research:202612/second/second.md",
            agent_name="research.sase_1.final--1",
            explicit=True,
            source_path=None,
        ),
    ]
    monkeypatch.setattr(
        _host_completion_research,
        "query_artifact_file_associations",
        lambda **_k: (rows, SimpleNamespace(missing=False)),
    )

    reports = host_completion.lookup_research_report("research.sase_1.final")
    assert [r.ref for r in reports] == [
        "file:explicit:canon1",
        "file:explicit:followup_canon",
    ]
    assert reports[0].label == "research:202612/my_topic/my_topic.md"
    assert reports[0].source_path == "/research/202612/my_topic/my_topic.md"


def test_lookup_research_clan_tracks_members_waiting_and_fail_closed(
    monkeypatch,
) -> None:
    def _clan_record(name: str, *, clan: str = "research.task_1") -> SimpleNamespace:
        return SimpleNamespace(
            artifact_dir=f"/projects/demo/artifacts/ace-run/{name}",
            project_name="demo",
            agent_meta=SimpleNamespace(
                name=name,
                agent_session=None,
                agent_clan=clan,
            ),
        )

    cdx = _clan_record("research.task_1.cdx")
    lead = _clan_record("research.task_1.final")
    linker = _clan_record("research.task_1.linker")
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        _host_completion_verdict,
        "agent_scan_wire_to_json_dict",
        lambda recs: [
            {"artifact_dir": r.artifact_dir, "name": r.agent_meta.name} for r in recs
        ],
    )

    # Index read error and incomplete stats must fail closed to unknown.
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("index corrupted")),
    )
    errored = host_completion.lookup_research_clan("research.task_1")
    assert errored is not None
    assert errored.lead is not None and errored.lead.verdict == "unknown"

    bad_stats = snapshot(records=[cdx, lead], complete=True)
    bad_stats.stats.json_decode_errors = 1
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: bad_stats,
    )
    corrupted = host_completion.lookup_research_clan("research.task_1")
    assert corrupted is not None
    assert corrupted.lead is not None and corrupted.lead.verdict == "unknown"

    # Incomplete index must fail closed to lead.verdict == "unknown".
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[cdx, lead], complete=False),
    )
    degraded = host_completion.lookup_research_clan("research.task_1")
    assert degraded is not None
    assert degraded.lead_name == "research.task_1.final"
    assert degraded.lead is not None and degraded.lead.verdict == "unknown"

    # Absent clan returns None when index is complete.
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[]),
    )
    assert host_completion.lookup_research_clan("research.task_1") is None

    # Complete clan with linker rejects .final's __final.md and picks .linker canonical report.
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[cdx, lead, linker]),
    )

    def _fake_verdict(recs: list[dict[str, str]]) -> dict[str, object]:
        name = recs[0]["name"]
        if name.endswith(".cdx"):
            return {"verdict": "running", "waiting": False}
        if name.endswith(".final"):
            return {"verdict": "settled", "outcome": "completed", "waiting": False}
        return {"verdict": "running", "waiting": True}

    monkeypatch.setattr(
        _host_completion_verdict, "require_rust_binding", lambda _name: _fake_verdict
    )
    monkeypatch.setattr(
        _host_completion_research,
        "query_artifact_file_associations",
        lambda *, agent_artifacts_dir, **_k: (
            (
                [
                    SimpleNamespace(
                        id="explicit:final1",
                        label="research:202612/foo/foo__final.md",
                        agent_name="research.task_1.final",
                        explicit=True,
                        source_path=None,
                    )
                ]
                if agent_artifacts_dir.endswith(".final")
                else [
                    SimpleNamespace(
                        id="explicit:linker1",
                        label="research:202612/foo/foo.md",
                        agent_name="research.task_1.linker",
                        explicit=True,
                        source_path="/research/202612/foo/foo.md",
                    )
                ]
            ),
            SimpleNamespace(missing=False),
        ),
    )

    status = host_completion.lookup_research_clan("research.task_1")
    assert status is not None
    assert status.clan == "research.task_1"
    assert status.lead is not None and status.lead.verdict == "settled"
    assert status.linker_name == "research.task_1.linker"
    assert status.linker is not None and status.linker.waiting is True
    assert list(status.researchers) == ["research.task_1.cdx"]
    assert status.researchers["research.task_1.cdx"].verdict == "running"
    assert status.canonical_report is not None
    assert status.canonical_report.ref == "file:explicit:linker1"
    assert status.canonical_report.agent_name == "research.task_1.linker"

    # Without linker, default canonical report comes from .final.
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[cdx, lead]),
    )
    monkeypatch.setattr(
        _host_completion_research,
        "query_artifact_file_associations",
        lambda *, agent_artifacts_dir, **_k: (
            [
                SimpleNamespace(
                    id="explicit:lead_canon",
                    label="research:202612/default_rep/default_rep.md",
                    agent_name="research.task_1.final",
                    explicit=True,
                    source_path="/research/202612/default_rep/default_rep.md",
                )
            ],
            SimpleNamespace(missing=False),
        ),
    )
    default_status = host_completion.lookup_research_clan("research.task_1")
    assert default_status is not None
    assert default_status.linker_name is None
    assert default_status.linker is None
    assert default_status.canonical_report is not None
    assert default_status.canonical_report.ref == "file:explicit:lead_canon"
    assert default_status.canonical_report.agent_name == "research.task_1.final"


def _status_members(monkeypatch, *records: tuple[str, str | None]) -> list[str]:
    """Return the member names that ``sase-9``'s status counts in *records*."""
    monkeypatch.setattr(
        _host_completion_research,
        "verdict_from_records",
        lambda recs, **_k: SimpleNamespace(names=[r.agent_meta.name for r in recs]),
    )
    monkeypatch.setattr(
        _host_completion_research, "_research_reports_for_dirs", lambda *_a: ()
    )
    status = host_completion.research_clan_status(
        "sase-9",
        [
            SimpleNamespace(
                artifact_dir=f"/runs/{name}",
                project_name="demo",
                agent_meta=SimpleNamespace(
                    name=name, agent_session=None, agent_clan=clan
                ),
            )
            for name, clan in records
        ],
    )
    if status is None:
        return []
    found = [status.lead_name] if status.lead is not None else []
    found += [status.linker_name] if status.linker_name else []
    return sorted([*found, *status.researchers])


def test_research_clan_status_leaves_the_nested_epic_out(monkeypatch) -> None:
    epic = ["sase-9.1.1", "sase-9.1.1--code", "sase-9.1.land"]
    swarm = [("sase-9.cdx", "sase-9"), ("sase-9.final", "sase-9")]
    for clan in ("sase-9.1", None):
        members = _status_members(monkeypatch, *swarm, *((name, clan) for name in epic))
        assert members == ["sase-9.cdx", "sase-9.final"]
        assert _status_members(monkeypatch, *((name, clan) for name in epic)) == []
    # The phases of an epic called sase-9 itself are no researchers either.
    assert _status_members(monkeypatch, ("sase-9.1", None)) == []


def test_research_clan_status_accepts_old_records_without_a_clan(monkeypatch) -> None:
    members = _status_members(
        monkeypatch,
        ("sase-9.cdx", None),
        ("sase-9.plan", None),
        ("sase-9.final--0", None),
        ("sase-9.linker--next", None),
        ("sase-9.cld", "research.sase-9"),
    )
    assert members == ["sase-9.cdx", "sase-9.final", "sase-9.linker", "sase-9.plan"]
