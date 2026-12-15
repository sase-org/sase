"""External PR mirror sync engine coverage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sase.ace.patch.importer import project_patch_files
from sase.ace.patch.parser import parse_project_file
from sase.core.external_pr_wire import PR_ORIGIN_EXTERNAL
from sase.external_mirror.filters import PullRequestFilters
from sase.external_mirror.pr_sync import KIND, sync_external_pull_requests
from sase.external_mirror.state import (
    MirrorCursor,
    read_backoff_state,
    read_mirror_cursor,
    write_mirror_cursor,
)
from sase.vcs_provider import PullRequestWire

_DEFAULT_HEAD_REF_GLOBS = (
    "!release-please--*",
    "!release-please/*",
    "!release-plz-*",
    "!release-plz/*",
)


class _Provider:
    def __init__(self, pull_requests: list[PullRequestWire]) -> None:
        self.pull_requests = pull_requests
        self.limits: list[int] = []

    def list_pull_requests(
        self,
        cwd: str,
        state: str = "open",
        limit: int = 100,
    ) -> list[PullRequestWire]:
        del cwd, state
        self.limits.append(limit)
        return self.pull_requests if limit <= 0 else self.pull_requests[:limit]


class _FailingProvider:
    def list_pull_requests(
        self,
        cwd: str,
        state: str = "open",
        limit: int = 100,
    ) -> list[PullRequestWire]:
        del cwd, state, limit
        raise RuntimeError("auth failed")


def _pr(
    number: int,
    updated_at: str,
    *,
    merged: bool = False,
    author: str = "",
    head_ref: str = "",
    title: str | None = None,
) -> PullRequestWire:
    return PullRequestWire(
        number=number,
        title=title or f"Feature {number}",
        state="closed" if merged else "open",
        provider_id=f"PR_{number}",
        url=f"https://github.com/acme/widget/pull/{number}",
        body="Body",
        author=author,
        head_ref=head_ref,
        updated_at=updated_at,
        merged_at="2026-08-03T00:00:00Z" if merged else "",
    )


def _malformed_pr() -> PullRequestWire:
    return PullRequestWire(
        number=99,
        title="Malformed",
        state="open",
        provider_id="PR_bad",
        url="not a pull request url",
        body="Body",
        updated_at="2026-08-02T00:00:00Z",
    )


def _workspace_project(project: str) -> None:
    active_file, _ = project_patch_files(project)
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text("", encoding="utf-8")


_OWNED_PATCH_FIXTURE = (
    "NAME: proj_pr_1\nDESCRIPTION:\n  Feature 1\n"
    "PR: https://github.com/acme/widget/pull/1\n"
    "PR_ORIGIN: {pr_origin}\nSTATUS: Mailed\n"
)


def _write_owned_patch(project: str, *, pr_origin: str = "external") -> str:
    active_file, _ = project_patch_files(project)
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text(
        _OWNED_PATCH_FIXTURE.format(pr_origin=pr_origin), encoding="utf-8"
    )
    return active_file


def _spy_patch_writes(monkeypatch) -> list[str]:
    import sase.ace.patch.importer as importer_mod

    real_write_patch_atomic = importer_mod.write_patch_atomic
    writes: list[str] = []

    def spy(project_file: str, content: str, message: str = "") -> None:
        writes.append(project_file)
        real_write_patch_atomic(project_file, content, message)

    monkeypatch.setattr(importer_mod, "write_patch_atomic", spy)
    return writes


def test_budget_exhaustion_defers_without_advancing_cursor(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    _workspace_project("proj")
    provider = _Provider(
        [
            _pr(1, "2026-08-02T00:00:00Z"),
            _pr(2, "2026-08-02T00:01:00Z"),
        ]
    )

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=provider,
        now=datetime(2026, 8, 3, tzinfo=UTC),
        create_budget=1,
    )

    assert report.created == 1
    assert report.budget_exhausted == 1
    assert read_mirror_cursor(tmp_path, KIND, "proj") == MirrorCursor()


def test_batch_adoptions_update_index_and_flush_active_once(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    _workspace_project("proj")
    writes = _spy_patch_writes(monkeypatch)

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider(
            [
                _pr(1, "2026-08-02T00:00:00Z", title="Same feature"),
                _pr(2, "2026-08-02T00:01:00Z", title="Same feature"),
            ]
        ),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    active_file, _ = project_patch_files("proj")
    assert report.created == 2
    assert writes == [active_file]
    assert [patch.name for patch in parse_project_file(active_file)] == [
        "same_feature_1",
        "same_feature_2",
    ]


def test_malformed_provider_pr_defers_cursor_and_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests",
        lambda _: True,
    )
    active_file, _ = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text("", encoding="utf-8")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider([_malformed_pr()]),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.errors == 1
    assert report.error_details == ["PR_bad: invalid_pull_request_url"]
    assert Path(active_file).read_text(encoding="utf-8") == ""
    assert read_mirror_cursor(tmp_path, KIND, "proj") == MirrorCursor()


def test_provider_error_records_backoff_and_deletes_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file, _ = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text("NAME: keep\nSTATUS: WIP\n", encoding="utf-8")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_FailingProvider(),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.errors == 1
    assert "NAME: keep" in Path(active_file).read_text(encoding="utf-8")
    assert read_backoff_state(tmp_path, KIND)["proj"].last_error == "auth failed"


def test_dry_run_writes_nothing_and_does_not_advance_cursor(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file, _ = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text("", encoding="utf-8")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider([_pr(1, "2026-08-02T00:00:00Z")]),
        now=datetime(2026, 8, 3, tzinfo=UTC),
        dry_run=True,
    )

    assert report.created == 1
    assert Path(active_file).read_text(encoding="utf-8") == ""
    assert read_mirror_cursor(tmp_path, KIND, "proj") == MirrorCursor()


def test_daily_repair_scan_forces_unbounded_fetch(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    _workspace_project("proj")
    write_mirror_cursor(
        tmp_path,
        KIND,
        "proj",
        MirrorCursor(
            last_updated_at=datetime(2026, 8, 1, tzinfo=UTC),
            last_provider_id="PR_0",
            backfill_complete=True,
            last_full_scan_at=datetime(2026, 8, 1, tzinfo=UTC),
        ),
    )
    provider = _Provider([_pr(1, "2026-08-02T00:00:00Z")])

    sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=provider,
        now=datetime(2026, 8, 3, 1, tzinfo=UTC),
        fetch_limit=1,
    )

    assert provider.limits == [0]


def test_incremental_window_skips_strictly_old_records(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.pull_request_filters",
        lambda: PullRequestFilters(),
    )
    active_file, _ = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text("", encoding="utf-8")
    write_mirror_cursor(
        tmp_path,
        KIND,
        "proj",
        MirrorCursor(
            last_updated_at=datetime(2026, 8, 3, tzinfo=UTC),
            last_provider_id="PR_0",
            backfill_complete=True,
            last_full_scan_at=datetime(2026, 8, 3, tzinfo=UTC) - timedelta(hours=1),
            filters_fingerprint=PullRequestFilters().fingerprint(),
        ),
    )

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider([_pr(1, "2026-08-02T23:49:59Z")]),
        now=datetime(2026, 8, 3, 1, tzinfo=UTC),
    )

    assert report.seen == 1
    assert PR_ORIGIN_EXTERNAL not in Path(active_file).read_text(encoding="utf-8")


def test_author_globs_narrows_adoption_case_insensitively(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.pull_request_filters",
        lambda: PullRequestFilters(author_globs=("bob",)),
    )
    active_file, _ = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text("", encoding="utf-8")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider(
            [
                _pr(1, "2026-08-02T00:00:00Z", author="alice"),
                _pr(2, "2026-08-02T00:00:01Z", author="BOB"),
            ]
        ),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.fetched == 2
    assert report.unmirrored == 1
    assert report.created == 1
    body = Path(active_file).read_text(encoding="utf-8")
    assert "https://github.com/acme/widget/pull/2" in body
    assert "https://github.com/acme/widget/pull/1" not in body


def test_empty_filters_by_default_adopt_every_author(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.pull_request_filters",
        lambda: PullRequestFilters(),
    )
    _workspace_project("proj")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider(
            [
                _pr(1, "2026-08-02T00:00:00Z", author="alice"),
                _pr(2, "2026-08-02T00:00:01Z", author="bob"),
            ]
        ),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.unmirrored == 0
    assert report.created == 2


def test_default_head_ref_filters_drop_release_bot_prs(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.pull_request_filters",
        lambda: PullRequestFilters(head_ref_globs=_DEFAULT_HEAD_REF_GLOBS),
    )
    active_file, _ = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text("", encoding="utf-8")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider(
            [
                _pr(
                    1,
                    "2026-08-02T00:00:00Z",
                    author="release-please[bot]",
                    head_ref="release-please--branches--master",
                ),
                _pr(
                    2,
                    "2026-08-02T00:00:01Z",
                    author="alice",
                    head_ref="feature/human-branch",
                ),
            ]
        ),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.fetched == 2
    assert report.unmirrored == 1
    assert report.created == 1
    body = Path(active_file).read_text(encoding="utf-8")
    assert "https://github.com/acme/widget/pull/2" in body
    assert "https://github.com/acme/widget/pull/1" not in body


def test_filter_change_forces_full_pass_even_when_incremental_otherwise(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    _workspace_project("proj")
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.pull_request_filters",
        lambda: PullRequestFilters(author_globs=("alice",)),
    )
    provider = _Provider([_pr(1, "2026-08-02T00:00:00Z", author="alice")])

    # Pass 1: a fresh cursor forces a full pass regardless of filters.
    report1 = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=provider,
        now=datetime(2026, 8, 3, tzinfo=UTC),
        fetch_limit=1,
    )
    assert provider.limits[-1] == 0
    assert report1.checkpoint_advanced == 1

    # Pass 2: unchanged filters, not due for a daily repair scan -> bounded
    # incremental fetch.
    report2 = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=provider,
        now=datetime(2026, 8, 3, 0, 30, tzinfo=UTC),
        fetch_limit=1,
    )
    assert provider.limits[-1] == 1
    assert report2.checkpoint_advanced == 1

    # Pass 3: the filters changed, so the fingerprint mismatch forces a full
    # pass even though the daily repair scan still isn't due.
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.pull_request_filters",
        lambda: PullRequestFilters(author_globs=("bob",)),
    )
    sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=provider,
        now=datetime(2026, 8, 3, 1, 0, tzinfo=UTC),
        fetch_limit=1,
    )
    assert provider.limits[-1] == 0


def test_open_external_patch_becomes_submitted_and_archived_on_merge(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file = _write_owned_patch("proj")
    _, archive_file = project_patch_files("proj")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider([_pr(1, "2026-08-02T00:00:00Z", merged=True)]),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.refreshed == 1
    assert parse_project_file(active_file) == []
    archived = parse_project_file(archive_file)
    assert [patch.status for patch in archived] == ["Submitted"]
    assert archived[0].pr_origin == "external"


def test_batch_refreshes_flush_archive_then_active_once(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file, archive_file = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text(
        _OWNED_PATCH_FIXTURE.format(pr_origin="external")
        + "\n"
        + "NAME: proj_pr_2\nDESCRIPTION:\n  Feature 2\n"
        "PR: https://github.com/acme/widget/pull/2\n"
        "PR_ORIGIN: external\nSTATUS: Mailed\n",
        encoding="utf-8",
    )
    writes = _spy_patch_writes(monkeypatch)

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider(
            [
                _pr(1, "2026-08-02T00:00:00Z", merged=True),
                _pr(2, "2026-08-02T00:01:00Z", merged=True),
            ]
        ),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.refreshed == 2
    assert writes == [archive_file, active_file]
    assert parse_project_file(active_file) == []
    archived = parse_project_file(archive_file)
    assert [patch.name for patch in archived] == ["proj_pr_1", "proj_pr_2"]
    assert [patch.status for patch in archived] == ["Submitted", "Submitted"]


def test_closed_unmerged_pr_maps_local_patch_to_archived(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file = _write_owned_patch("proj")
    _, archive_file = project_patch_files("proj")
    closed_unmerged = PullRequestWire(
        number=1,
        title="Feature 1",
        state="closed",
        provider_id="PR_1",
        url="https://github.com/acme/widget/pull/1",
        body="Body",
        updated_at="2026-08-02T00:00:00Z",
    )

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider([closed_unmerged]),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.refreshed == 1
    assert parse_project_file(active_file) == []
    archived = parse_project_file(archive_file)
    assert [patch.status for patch in archived] == ["Archived"]


def test_dry_run_reports_refresh_without_writing(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file = _write_owned_patch("proj")
    _, archive_file = project_patch_files("proj")
    before = Path(active_file).read_text(encoding="utf-8")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider([_pr(1, "2026-08-02T00:00:00Z", merged=True)]),
        now=datetime(2026, 8, 3, tzinfo=UTC),
        dry_run=True,
    )

    assert report.refreshed == 1
    assert Path(active_file).read_text(encoding="utf-8") == before
    assert not Path(archive_file).exists()


def test_refresh_mutation_budget_defers_without_advancing_cursor(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file, _ = project_patch_files("proj")
    Path(active_file).parent.mkdir(parents=True, exist_ok=True)
    Path(active_file).write_text(
        _OWNED_PATCH_FIXTURE.format(pr_origin="external")
        + "\n"
        + "NAME: proj_pr_2\nDESCRIPTION:\n  Feature 2\n"
        "PR: https://github.com/acme/widget/pull/2\n"
        "PR_ORIGIN: external\nSTATUS: Mailed\n",
        encoding="utf-8",
    )

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider(
            [
                _pr(1, "2026-08-02T00:00:00Z", merged=True),
                _pr(2, "2026-08-02T00:01:00Z", merged=True),
            ]
        ),
        now=datetime(2026, 8, 3, tzinfo=UTC),
        create_budget=1,
    )

    assert report.refreshed == 1
    assert report.budget_exhausted == 1
    assert read_mirror_cursor(tmp_path, KIND, "proj") == MirrorCursor()


def test_sase_owned_patch_is_never_refreshed(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", lambda _: True
    )
    active_file = _write_owned_patch("proj", pr_origin="sase")

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir="/repo",
        state_dir=tmp_path,
        provider=_Provider([_pr(1, "2026-08-02T00:00:00Z", merged=True)]),
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.refreshed == 0
    patches = parse_project_file(active_file)
    assert [patch.status for patch in patches] == ["Mailed"]
    assert [patch.pr_origin for patch in patches] == ["sase"]


def test_workspace_without_vcs_is_unsupported_without_backoff(monkeypatch, tmp_path):
    from sase.vcs_provider import VCSProviderNotFoundError

    def _no_provider(workspace_dir: str) -> bool:
        raise VCSProviderNotFoundError(workspace_dir)

    monkeypatch.setattr(
        "sase.external_mirror.pr_sync.supports_pull_requests", _no_provider
    )
    provider = _Provider([_pr(1, "2026-08-02T00:00:00Z")])

    report = sync_external_pull_requests(
        project_key="proj",
        workspace_dir=str(tmp_path),
        state_dir=tmp_path,
        provider=provider,
        now=datetime(2026, 8, 3, tzinfo=UTC),
    )

    assert report.reason() == "pull_requests_unsupported"
    assert report.errors == 0
    assert provider.limits == []
    assert read_backoff_state(tmp_path, KIND) == {}
