"""A scheduled job with a standing task, on a real temporary bead store."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.axe import standing_store
from sase.axe._config_types import StandingRunsConfig
from sase.axe.chop_runner_script import run_script_chop_once
from sase.axe.chop_runner_types import ChopRunOutcome
from sase.axe.config import ChopConfig
from sase.bead.background_store import WritableBeadStore
from sase.bead.changes.origin import bead_event_origin
from sase.bead.model import Issue, IssueType
from sase.core.bead_read_facade import run_page, show
from tests._axe_chop_proposal_launch_helpers import config, known_project_resolver
from tests._bead_cancel_helpers import PROJECT, CancelWorld
from tests.axe_chop_runner_helpers import make_script
from tests.workspace_lease_helpers import fake_operational_lease

ROUTINE = "daily"
LARGE = {"item": "large.py", "evidence": "900 lines", "title": "Split large.py"}


def proposal(name: str, *, item: str | None = None, **fields: Any) -> dict[str, Any]:
    return {
        "id": name,
        "prompt": f"Work on {name}.",
        "workspace": f"git:{PROJECT}",
        "agent_name": name,
        **({} if item is None else {"item": item}),
        **fields,
    }


@dataclass
class StandingWorld:
    """One job, its standing task, and launchers that only take notes."""

    cancel: CancelWorld
    tmp_path: Path
    chop: ChopConfig
    launched: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    during_launch: Callable[[str], None] = lambda _name: None
    start_agent: Callable[[str, dict[str, str]], dict[str, Any]] | None = None
    """Starts an agent for a launch and returns what the launcher knows of it."""

    @property
    def beads_dir(self) -> Path:
        return Path(self.cancel.store.beads_dir)

    @property
    def names(self) -> list[str]:
        return [name for name, _env in self.launched]

    def task(self, key: str = "file-size") -> Issue:
        return self.cancel.store.create(
            "Files stay within 700 lines",
            IssueType.TASK,
            size="small",
            task_type="standing",
            external_ref=f"standing:{key}",
            creation_reason="Test the scheduler",
        )

    def bead(self, bead_id: str) -> Issue:
        return show(self.beads_dir, bead_id)

    def runs(self, task: Issue) -> list[Issue]:
        return run_page(self.beads_dir, task.id)[1]

    def reports(
        self,
        *proposals: dict[str, Any],
        findings: list[dict[str, str]] | None = None,
        status: str = "ok",
        reason: str | None = None,
    ) -> None:
        """Set what the job script reports from now on."""
        document: dict[str, Any] = {
            "schema_version": 1,
            "status": status,
            "summary": "checked",
            "proposed_launches": list(proposals),
        }
        if findings is not None:
            document["findings"] = findings
        if reason is not None:
            document["reason"] = reason
        (self.tmp_path / "result.json").write_text(json.dumps(document))

    @property
    def checks(self) -> int:
        """How often the job script ran."""
        try:
            return len((self.tmp_path / "checks").read_text().splitlines())
        except FileNotFoundError:
            return 0

    def tick(self, **options: Any) -> ChopRunOutcome:
        return run_script_chop_once(
            lumberjack_name=ROUTINE,
            chop=self.chop,
            axe_config=config(self.tmp_path),
            chop_timeout_default=None,
            wait_runners_default=None,
            context_file=None,
            started_by=None,
            build_context_fn=lambda *_args: str(self.tmp_path / "context.json"),
            launch_agent_from_cwd_fn=self._launch,
            launch_agents_from_cwd_fn=self._launch_many,
            **{"source": "scheduled", **options},
        )

    def _launch_many(self, prompt: str, **kwargs: Any) -> list[SimpleNamespace]:
        segments = kwargs.pop("segment_extra_env", None)
        if segments is None:
            return [self._launch(prompt, **kwargs)]
        return [
            self._launch(f"%id(member-{index})", extra_env=env)
            for index, env in enumerate(segments)
        ]

    def _launch(
        self,
        prompt: str,
        *,
        extra_env: dict[str, str],
        before_agent_spawn: Any = None,
        on_agent_launch_recorded: Any = None,
        origin: object = None,
        **_kwargs: Any,
    ) -> SimpleNamespace:
        del origin
        name = next(
            line.split("(", 1)[1].split(",", 1)[0].rstrip(")")
            for line in prompt.splitlines()
            if line.startswith("%id(")
        )
        request = SimpleNamespace(
            name_reservation=SimpleNamespace(agent_name=name), extra_env=extra_env
        )
        # The real launcher refuses a canceled bead, and so does this one.
        from sase.agent.bead_cancel import refuse_canceled_spawn

        refuse_canceled_spawn(PROJECT, extra_env, None)
        self.during_launch(name)
        if before_agent_spawn is not None:
            before_agent_spawn(0, 0, request, None)
        self.launched.append((name, extra_env))
        result = SimpleNamespace(
            pid=2**22 + len(self.launched),
            agent_name=name,
            timestamp="261228_120000",
            workspace_num=2,
            workspace_dir=str(self.tmp_path),
            project_name=PROJECT,
            workflow_name="ace(run)-261228_120000",
            cl_name=PROJECT,
            artifacts_dir=str(self.tmp_path / "artifacts" / name),
        )
        if self.start_agent is not None:
            result.__dict__.update(self.start_agent(name, extra_env))
        if on_agent_launch_recorded is not None:
            record = SimpleNamespace(
                slot=SimpleNamespace(slot_index=0), request=request, result=result
            )
            on_agent_launch_recorded(0, 0, record, None)
        return result

    def past_run(self, task: Issue, number: int, verdict: str | None = None) -> str:
        """Record a run of today as the scheduler would, and maybe its verdict."""
        store = standing_store.bead_mutation_facade
        now = datetime.now(UTC).isoformat()
        with bead_event_origin("host"):
            run, _ = store.start_standing_run(
                self.beads_dir,
                {
                    "standing_id": task.id,
                    "external_ref": f"job-run:{ROUTINE}/other/{number}",
                    "title": f"Run {number}",
                    "size": "small",
                    "item": "large.py",
                    "evidence": "900 lines",
                    "now": now,
                },
            )
            if verdict is not None:
                store.settle_standing_run(
                    self.beads_dir,
                    run.id,
                    {
                        "verdict": verdict,
                        "summary": "Checked",
                        "verify": "Check again",
                        "no_evidence": "A test",
                        "now": now,
                    },
                )
        return run.id


@pytest.fixture(name="standing")
def standing_world(
    world: CancelWorld,
    temp_state_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> StandingWorld:
    del temp_state_dir
    lease = fake_operational_lease(tmp_path, project=PROJECT)

    @contextmanager
    def leased(project: str, **_kwargs: Any) -> Iterator[WritableBeadStore]:
        assert project == PROJECT
        yield WritableBeadStore(
            PROJECT, Path(world.store.beads_dir), lease.context, False
        )

    monkeypatch.setattr(
        "sase.bead.background_store.writable_bead_store_for_machine", leased
    )
    resolver = known_project_resolver(tmp_path)
    resolver.ref = PROJECT  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "sase.agent.launch_cwd_common.resolve_known_project_vcs_launch_ref",
        lambda _prompt: resolver,
    )
    make_script(
        tmp_path,
        "check_files",
        f"echo x >> {tmp_path}/checks\n"
        f'cp "$2" {tmp_path}/seen-context.json 2>/dev/null\n'
        f'cp {tmp_path}/result.json "$SASE_CHOP_RESULT_FILE"\n',
    )
    (tmp_path / "context.json").write_text(json.dumps({"lumberjack_name": ROUTINE}))
    result = StandingWorld(
        world,
        tmp_path,
        ChopConfig(
            name="files",
            description="Check files",
            script="check_files",
            standing="file-size",
            runs=StandingRunsConfig(),
            target={"project": PROJECT},
        ),
    )
    result.reports(proposal("split", item="large.py"), findings=[LARGE])
    return result
