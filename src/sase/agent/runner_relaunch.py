"""Turn a start file back into a runner process.

Only facts come from the file. The interpreter, the runner script, the scratch
directories and the environment of linked repos and SDD stores are worked out
from what is installed and configured now, by the code that every launch uses.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sase.agent._runner_start_values import LAUNCH_VALUE_NAMES
from sase.agent.runner_start_read import RunnerStart
from sase.env_contracts import SASE_RUNNER_CODE_REFRESHED_ENV

if TYPE_CHECKING:
    from sase.core.agent_launch_wire import AgentLaunchPreparedWire


class RunnerRelaunchError(RuntimeError):
    """The runner cannot be started again from its start file."""


@dataclass(frozen=True, slots=True)
class RunnerRelaunch:
    """A runner that is ready to be started in the place of an earlier one."""

    prepared: AgentLaunchPreparedWire
    env: dict[str, str]


def prepare_runner_relaunch(start: RunnerStart) -> RunnerRelaunch:
    """Prepare the process for *start* without starting it.

    The runner boots as it does after a wait: it goes on with the records in its
    directory, and does not repeat what its first boot did once. Its one-shot
    inputs are written out again, because it deletes them after reading.
    """
    from sase.agent.launch_spawn import (
        launch_linked_repos,
        prepare_runner_process,
        runner_process_env,
    )
    from sase.agent.multi_prompt_macros import (
        set_local_macros_path,
        write_local_macros_payload,
    )
    from sase.axe.chop_agents import extract_chop_launch_env
    from sase.axe.run_agent_directive_identity import (
        planned_name_is_reserved_for_artifacts,
    )
    from sase.core.agent_launch_wire import (
        AGENT_LAUNCH_WIRE_SCHEMA_VERSION,
        AgentLaunchRequestWire,
    )

    if not planned_name_is_reserved_for_artifacts(
        start.agent_name, start.artifacts_dir
    ):
        raise RunnerRelaunchError(f"{start.agent_name} is no longer its name")
    extra_env = {
        **start.values,
        **_restored_files(start),
        "SASE_AGENT_PLANNED_NAME": start.agent_name,
        SASE_RUNNER_CODE_REFRESHED_ENV: "1",
    }
    if start.local_macros:
        set_local_macros_path(extra_env, write_local_macros_payload(start.local_macros))
    prepared = prepare_runner_process(
        AgentLaunchRequestWire(
            schema_version=AGENT_LAUNCH_WIRE_SCHEMA_VERSION,
            cl_name=start.cl_name,
            project_file=start.project_file,
            workspace_dir=start.workspace_dir,
            workspace_num=start.workspace_num,
            workflow_name=start.workflow_name,
            prompt=start.prompt,
            timestamp=start.timestamp,
            update_target=start.update_target,
            project_name=start.project_name,
            history_sort_key=start.history_sort_key,
            is_home_mode=start.is_home_mode,
            vcs_workflow_type=None if start.vcs_ref is None else start.vcs_ref[0],
            vcs_ref=None if start.vcs_ref is None else start.vcs_ref[1],
            deferred_workspace=start.deferred_workspace,
            extra_env=extra_env,
        ),
        output_root=os.path.dirname(start.output_path),
        vcs_ref=start.vcs_ref,
    )
    # The process that does this can carry the values of a launch of its own.
    ambient = {
        name: value
        for name, value in os.environ.items()
        if name not in LAUNCH_VALUE_NAMES
    }
    return RunnerRelaunch(
        prepared=prepared,
        env=runner_process_env(
            ambient,
            prepared,
            workspace_dir=start.workspace_dir,
            workspace_num=start.workspace_num,
            timestamp=start.timestamp,
            extra_env=extra_env,
            chop_launch_env=extract_chop_launch_env(start.values),
            linked_repos=launch_linked_repos(
                project_file=start.project_file,
                workspace_dir=start.workspace_dir,
                workspace_num=start.workspace_num,
                deferred_workspace=start.deferred_workspace,
            ),
        ),
    )


def _restored_files(start: RunnerStart) -> dict[str, str]:
    """Write the saved files out again and return where each of them is."""
    from sase.core.paths import get_sase_managed_tmpdir

    if not start.files:
        return {}
    folder = tempfile.mkdtemp(prefix="runner_", dir=get_sase_managed_tmpdir("handoff"))
    paths = {}
    for number, (value_name, (filename, text)) in enumerate(start.files.items()):
        path = os.path.join(folder, str(number), filename)
        os.mkdir(os.path.dirname(path), mode=0o700)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(text)
        paths[value_name] = path
    return paths


__all__ = ["RunnerRelaunch", "RunnerRelaunchError", "prepare_runner_relaunch"]
