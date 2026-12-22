"""Legend counts across the plan list, show, search, and stats CLI (sase-208.8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.plan_validation_helpers import (
    SASE_1YX_LEGEND_PLAN,
    SASE_1YX_LEGEND_RESEARCH,
)


def test_cli_list_show_search_and_stats_count_legend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import os
    import subprocess

    from sase.core.project_stats_facade import query_project_stats
    from sase.main.plan_inventory import build_plan_inventory, plan_inventory_to_json
    from sase.main.plan_list_handler import handle_plan_list_command
    from sase.main.plan_search_handler import handle_plan_search_command
    from sase.main.plan_show_handler import handle_plan_show_command
    from sase.plan_search import facade
    from sase.project_display_names import ProjectDisplaySnapshot
    from sase.stats.project import ProjectStatsQuery
    from sase.stats.project.view import build_project_stats_view
    from sase.stats.ranges import StatsRange
    from tests._plan_inventory_helpers import archived_plan, set_plan_tier
    from tests.main.parser_cli_helpers import parse_sase_args

    legend = archived_plan("sase_1yx.md", minutes_ago=2)
    legend.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    tale = archived_plan("single_tale.md", minutes_ago=3)
    set_plan_tier(tale, "tale")

    payload = plan_inventory_to_json(build_plan_inventory(tiers=("legend",)))
    assert payload["summary"]["tier_filter"] == ["legend"]
    assert payload["summary"]["by_tier"]["legend"] >= 1
    handle_plan_list_command(
        parse_sase_args(["plan", "list", "--tier", "legend", "--json"])
    )
    listed = json.loads(capsys.readouterr().out)
    assert listed["summary"]["tier_filter"] == ["legend"]

    show_path = tmp_path / "sase_1yx.md"
    show_path.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    exit_code = handle_plan_show_command(
        parse_sase_args(["plan", "show", str(show_path), "--color", "never"])
    )
    shown = capsys.readouterr().out
    assert exit_code == 0
    assert "legend" in shown.lower()
    assert SASE_1YX_LEGEND_RESEARCH in shown
    assert "4 epics" in shown
    assert "7 support" in shown

    repo = tmp_path / "repo"
    local = tmp_path / "local"
    repo.mkdir()
    (repo / "sdd" / "plans" / "202612").mkdir(parents=True)
    (repo / "sdd" / "plans" / "202612" / "sase_1yx.md").write_text(
        SASE_1YX_LEGEND_PLAN, encoding="utf-8"
    )
    (repo / "sdd" / "plans" / "202612" / "single_epic.md").write_text(
        "---\ntier: epic\ntitle: One epic\ngoal: G\nphases:\n"
        "  - id: a\n    title: A\n    depends_on: []\n    size: small\n---\n# Epic\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    bare = tmp_path / "repo.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", str(bare)],
        cwd=repo,
        check=True,
    )
    matches = facade.search(
        source=facade.SOURCE_REPO,
        kinds=["legend"],
        repo_root=repo / "sdd",
        local_dir=local,
    )
    assert [match.plan.name for match in matches] == ["sase_1yx"]
    monkeypatch.chdir(repo)
    monkeypatch.setenv("SASE_HOME", str(local))
    handle_plan_search_command(
        parse_sase_args(
            [
                "plan",
                "search",
                "--kind",
                "legend",
                "--source",
                "repo",
                "--format",
                "json",
                "--color",
                "never",
            ]
        )
    )
    searched = json.loads(capsys.readouterr().out)
    names = [result["plan"]["name"] for result in searched["results"]]
    assert names == ["sase_1yx"]

    stats_repo = tmp_path / "stats-repo"
    stats_repo.mkdir()
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(stats_repo), *args],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (stats_repo / "sase_1yx.md").write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "feat: add a legend\n\nSASE_AGENT=test\nSASE_MODEL=openai/gpt")
    request = {
        "schema_version": 1,
        "start_ts": 0,
        "end_ts": 4_000_000_000,
        "now_ts": 4_000_000_000,
        "timezone": "UTC",
        "facets": ["output"],
        "cache_dir": str(tmp_path / "cache"),
        "projects": [
            {
                "key": "alpha",
                "label": "Alpha Project",
                "state": "enabled",
                "code_repos": [
                    {
                        "id": "primary",
                        "name": "alpha",
                        "kind": "primary",
                        "path": str(stats_repo),
                        "ref_candidates": ["HEAD"],
                    }
                ],
                "plan_store": {
                    "storage": "sidecar_repos",
                    "repo_path": str(stats_repo),
                    "plans_dir": ".",
                },
            }
        ],
    }
    cold = query_project_stats(request)
    view = build_project_stats_view(
        cold,
        ProjectStatsQuery(range=StatsRange(0, 4_000_000_000, "all", "All")),
        machine="test",
        generated_at="fixed",
        timezone="UTC",
        facets={"output"},
        display_snapshot=ProjectDisplaySnapshot(),
    )
    output = view.projects[0].output
    assert output is not None
    assert output.plans_legend == 1
    assert output.plans_committed == 1
