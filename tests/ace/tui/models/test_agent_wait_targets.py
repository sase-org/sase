"""Tests for the shared named and artifact-identity wait projection."""

from __future__ import annotations

from sase.ace.tui.agent_completion import (
    collect_agent_wait_status_maps,
    missing_wait_dependency_names,
    wait_dependencies_satisfied,
    wait_dependency_status_counts,
)
from sase.ace.tui.models.agent_wait_targets import agent_wait_target_views
from sase.core.agent_scan_wire_markers_wait_identity import (
    BareWaitWire,
    WaitIdentityTargetWire,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent


def test_identity_record_enriches_one_named_target_and_keeps_bare_origin() -> None:
    artifact_dir = "/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205348"
    waiter = make_agent(
        status="WAITING",
        waiting_for=["1ks"],
        wait_identity_targets=[
            WaitIdentityTargetWire(
                artifact_dir=artifact_dir,
                name="1ks",
                project_name="tailnet",
                timestamp="261206_205348",
            )
        ],
        bare_wait=BareWaitWire(
            rule="latest_named",
            name="1ks",
            artifact_dir=artifact_dir,
            project_name="tailnet",
            timestamp="261206_205348",
        ),
    )
    target = make_agent(
        agent_name="1ks",
        artifacts_dir=artifact_dir,
        project_file="/tmp/tailnet/tailnet.sase",
        raw_suffix="20261206205348",
        status="RUNNING",
    )

    maps = collect_agent_wait_status_maps([waiter, target])
    views = agent_wait_target_views(waiter, maps)

    assert len(views) == 1
    assert views[0].label == "1ks"
    assert views[0].bucket == "Running"
    assert views[0].identity == target.identity
    assert views[0].origin == "bare_latest_named"


def test_session_scoped_identity_presents_and_buckets_as_its_session() -> None:
    member = make_agent(
        agent_name="batch--code",
        project_file="/tmp/tailnet/tailnet.sase",
        raw_suffix="20261206205348",
        status="DONE",
        agent_session_role="member",
    )
    session = make_agent(
        agent_name="batch",
        agent_session="batch",
        agent_session_role="root",
        plan_chain_root=True,
        project_file="/tmp/tailnet/tailnet.sase",
        raw_suffix="20261206205200",
        status="RUNNING",
        followup_agents=[member],
    )
    member.agent_session_container = session
    waiter = make_agent(
        status="WAITING",
        wait_identity_targets=[
            WaitIdentityTargetWire(
                artifact_dir="/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205348",
                project_name="tailnet",
                timestamp="261206_205348",
            )
        ],
    )

    maps = collect_agent_wait_status_maps([waiter, session, member])
    view = agent_wait_target_views(waiter, maps)[0]

    assert view.label == "batch"
    assert view.bucket == "Running"
    assert view.identity == session.identity


def test_unresolved_identity_uses_project_display_label_and_launch_time() -> None:
    waiter = make_agent(
        status="WAITING",
        project_file="/tmp/tailnet/tailnet.sase",
        project_display_name="Tailnet",
        wait_identity_targets=[
            WaitIdentityTargetWire(
                artifact_dir="/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205348",
                project_name="tailnet",
                timestamp="261206_205348",
            )
        ],
    )

    maps = collect_agent_wait_status_maps([waiter])
    view = agent_wait_target_views(waiter, maps)[0]

    assert view.label == "Tailnet 20:53:48"
    assert view.bucket is None
    assert missing_wait_dependency_names(waiter, maps.buckets, maps) == (
        "Tailnet 20:53:48",
    )
    assert wait_dependency_status_counts(waiter, maps).agents.unknown == 1
    assert (
        wait_dependencies_satisfied(
            waiter,
            maps.buckets,
            maps.tribe_bindings,
            maps,
        )
        is False
    )


def test_unresolved_identity_does_not_use_project_path_as_a_label() -> None:
    waiter = make_agent(
        status="WAITING",
        project_file="/tmp/private-project/private-project.sase",
        wait_identity_targets=[
            WaitIdentityTargetWire(
                artifact_dir="/tmp/private-project/artifacts/ace-run/2026/12/06/20261206205348",
                project_name="private-project",
                timestamp="261206_205348",
            )
        ],
    )

    maps = collect_agent_wait_status_maps([waiter])
    view = agent_wait_target_views(waiter, maps)[0]

    assert view.label == "20:53:48"


def test_identity_only_done_target_satisfies_the_wait() -> None:
    waiter = make_agent(
        status="WAITING",
        wait_identity_targets=[
            WaitIdentityTargetWire(
                artifact_dir="/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205348",
                project_name="tailnet",
                timestamp="261206_205348",
            )
        ],
    )
    target = make_agent(
        project_file="/tmp/tailnet/tailnet.sase",
        raw_suffix="20261206205348",
        status="RUNNING",
        status_bucket="Done",
    )
    maps = collect_agent_wait_status_maps([waiter, target])

    assert wait_dependency_status_counts(waiter, maps).agents.done == 1
    assert (
        wait_dependencies_satisfied(
            waiter,
            maps.buckets,
            maps.tribe_bindings,
            maps,
        )
        is True
    )


def test_waited_on_by_indexes_waiting_waiters_by_target_identity() -> None:
    artifact_dir = "/tmp/tailnet/artifacts/ace-run/2026/12/06/20261206205348"
    waiter = make_agent(
        agent_name="1kt",
        status="WAITING",
        wait_identity_targets=[
            WaitIdentityTargetWire(
                artifact_dir=artifact_dir,
                project_name="tailnet",
                timestamp="261206_205348",
            )
        ],
    )
    target = make_agent(
        agent_name="1ks",
        artifacts_dir=artifact_dir,
        project_file="/tmp/tailnet/tailnet.sase",
        raw_suffix="20261206205348",
        status="RUNNING",
    )
    maps = collect_agent_wait_status_maps([waiter, target])

    waiters = maps.waited_on_by[target.identity]
    assert len(waiters) == 1
    assert waiters[0].identity == waiter.identity
    assert waiters[0].label == "1kt"
    assert waiter.identity not in maps.waited_on_by
