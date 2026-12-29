"""Implementation of ``sase artifact doctor``."""

from __future__ import annotations

import argparse

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from sase.artifact_cli.link_health import (
    ArtifactLinkHealthReport,
    inspect_artifact_link_health,
)
from sase.sdd.artifact_link_drift import (
    ArtifactLinkDiffRow,
    ArtifactLinkDiffSide,
)
from sase.core.artifact_file_facade import (
    ArtifactFileBackfillReport,
    ArtifactFileIndexInspection,
    ArtifactFileVerifyReport,
    backfill_artifact_file_index,
    inspect_artifact_file_index,
    verify_artifact_file_index,
)


def handle_doctor(args: argparse.Namespace) -> int:
    """Inspect, optionally repair, and optionally verify the artifact index."""

    backfill = (
        backfill_artifact_file_index() if bool(getattr(args, "fix", False)) else None
    )
    inspection = inspect_artifact_file_index()
    verification = (
        verify_artifact_file_index() if bool(getattr(args, "verify", False)) else None
    )
    try:
        link_report = inspect_artifact_link_health(
            fix=bool(getattr(args, "fix", False))
        )
    except Exception as exc:  # noqa: BLE001 - doctor still reports the file index
        link_report = ArtifactLinkHealthReport(skipped=False, errors=(str(exc),))
    healthy = (
        _inspection_healthy(inspection)
        and (verification is None or _verification_healthy(verification))
        and link_report.healthy
    )
    _print_report(
        inspection,
        backfill=backfill,
        verification=verification,
        link_report=link_report,
        healthy=healthy,
    )
    return 0 if healthy else 1


def _inspection_healthy(report: ArtifactFileIndexInspection) -> bool:
    return not any(
        (
            report.missing_enrichment_ids,
            report.missing_stored_path_ids,
            report.vcs_provenance_incomplete_ids,
            report.duplicate_ids,
            report.unrecognized_schema_versions,
            report.malformed_rows,
        )
    )


def _verification_healthy(report: ArtifactFileVerifyReport) -> bool:
    return not any(
        (
            report.missing_sha256_ids,
            report.missing_stored_path_ids,
            report.unresolvable_vcs_ids,
            report.mismatches,
            report.unrecognized_schema_versions,
        )
    )


def _print_report(
    inspection: ArtifactFileIndexInspection,
    *,
    backfill: ArtifactFileBackfillReport | None,
    verification: ArtifactFileVerifyReport | None,
    link_report: ArtifactLinkHealthReport,
    healthy: bool,
) -> None:
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column("Check", style="bold")
    table.add_column("Result")
    table.add_row(
        "Status", "[green]healthy[/green]" if healthy else "[red]unhealthy[/red]"
    )
    table.add_row("Rows", str(inspection.total_rows))
    table.add_row("Supported rows", str(inspection.supported_rows))
    table.add_row("VCS reference rows", str(inspection.vcs_reference_rows))
    _add_ids(table, "Missing enrichment", inspection.missing_enrichment_ids)
    _add_ids(table, "Missing stored files", inspection.missing_stored_path_ids)
    _add_ids(
        table,
        "Incomplete VCS provenance",
        inspection.vcs_provenance_incomplete_ids,
    )
    _add_ids(
        table,
        "Missing source files (informational)",
        inspection.missing_source_path_ids,
        healthy=True,
    )
    _add_ids(table, "Duplicate ids", inspection.duplicate_ids)
    _add_values(
        table,
        "Unsupported schema versions",
        inspection.unrecognized_schema_versions,
    )
    table.add_row(
        "Malformed rows",
        _count_markup(
            inspection.malformed_rows, healthy=inspection.malformed_rows == 0
        ),
    )
    if backfill is not None:
        _add_ids(table, "Backfilled ids", backfill.updated_ids, healthy=True)
    if verification is not None:
        _add_ids(table, "Verified ids", verification.verified_ids, healthy=True)
        _add_ids(
            table,
            "Missing verification digests",
            verification.missing_sha256_ids,
        )
        _add_ids(
            table,
            "Verification missing files",
            verification.missing_stored_path_ids,
        )
        _add_ids(
            table,
            "Unresolvable VCS references",
            verification.unresolvable_vcs_ids,
        )
        _add_ids(
            table,
            "Digest mismatches",
            tuple(mismatch.id for mismatch in verification.mismatches),
        )
    if link_report.skipped:
        table.add_row("Artifact links", "[dim]skipped (no store)[/dim]")
    else:
        _add_ids(table, "Artifact link errors", link_report.errors)
        _add_ids(table, "Dangling link refs", link_report.dangling)
        _add_ids(
            table,
            "Unpublished agent refs",
            link_report.unpublished_agent_refs,
            healthy=True,
        )
        _add_ids(table, "Stale Links tables", link_report.stale_tables)
        _add_ids(table, "Missing companions", link_report.missing_companions)
        _add_ids(table, "Orphaned links/ indexes", link_report.orphaned_companions)
        _add_ids(
            table,
            "Rendered block missing links/ JSON in HEAD",
            link_report.missing_head_indexes,
        )
        table.add_row(
            "Link event objects",
            _counter_pair(
                link_report.event_objects,
                "durable",
                link_report.event_pending,
                "pending",
            ),
        )
        _add_ids(
            table,
            "Link event validation failures",
            link_report.event_validation_failures,
        )
        _add_ids(
            table,
            "Link event reduction errors",
            link_report.event_reduction_errors,
        )
        _add_ids(
            table,
            "Orphaned link-event tombstones",
            link_report.event_orphaned_tombstones,
        )
        _add_ids(
            table,
            "Link event quarantine",
            link_report.event_quarantine_findings,
        )
        table.add_row("Recorded reads", str(link_report.read_events))
        table.add_row(
            "Sidecar vs aggregate links",
            _counter_pair(
                link_report.durable_sidecar_rows,
                "durable",
                link_report.aggregate_rows,
                "aggregate",
            ),
        )
        table.add_row(
            "Store vs index links",
            _counter_pair(
                link_report.durable_store_rows,
                "store",
                link_report.aggregate_rows,
                "index",
            ),
        )
        if link_report.aggregate_drift.has_drift:
            _add_drift_side(
                table,
                "Index missing",
                link_report.aggregate_drift.missing,
            )
            _add_drift_side(table, "Index extra", link_report.aggregate_drift.extra)
        table.add_row(
            "Read events vs durable rows",
            _counter_pair(
                link_report.recorded_read_events,
                "recorded",
                link_report.durable_read_rows,
                "durable",
            ),
        )
        table.add_row(
            "Read-link outbox",
            _outbox_summary(
                link_report.outbox_entries,
                link_report.outbox_event_entries,
                link_report.outbox_legacy_entries,
                link_report.outbox_invalid_entries,
                link_report.outbox_oldest_age_seconds,
                link_report.outbox_p95_age_seconds,
            ),
        )
        table.add_row("Read-link outbox dropped", str(link_report.outbox_dropped))
        table.add_row("Read-link outbox parked", str(link_report.outbox_parked))
        if link_report.former_project_diagnostics:
            _add_ids(
                table,
                "Former project link state",
                link_report.former_project_diagnostics,
                healthy=True,
            )
        _add_ids(
            table,
            "Artifact-link publications pending",
            link_report.publication_pending,
            healthy=True,
        )
        _add_ids(
            table,
            "Artifact-link publications aged",
            link_report.publication_aged,
        )
        _add_ids(
            table,
            "Artifact-link publication diagnostics",
            link_report.publication_diagnostics,
        )
        table.add_row("Artifact-link cutover", link_report.cutover_state)
        _add_ids(table, "Artifact-link cutover errors", link_report.cutover_errors)
        _add_ids(
            table,
            "Artifact-link cutover stragglers",
            link_report.cutover_stragglers,
        )
        if link_report.coverage.populations:
            for population in link_report.coverage.populations:
                table.add_row(
                    f"Derived coverage: {population.name}",
                    _coverage_fraction(population.linked, population.total),
                )
        else:
            table.add_row("Derived coverage", "[dim]none[/dim]")
        table.add_row(
            "Rows by origin",
            _count_pairs(link_report.coverage.rows_by_origin),
        )
        table.add_row(
            "Rows by relation",
            _count_pairs(link_report.coverage.rows_by_relation),
        )
        if link_report.rebuilt:
            table.add_row("Link aggregate", "[green]rebuilt[/green]")
        if link_report.repaired_renames:
            table.add_row(
                "Renamed link refs repaired",
                f"[green]{link_report.repaired_renames}[/green]",
            )

    Console().print(
        Panel(
            table,
            title="Artifact Index Doctor",
            border_style="green" if healthy else "red",
        )
    )


def _add_ids(
    table: Table,
    label: str,
    values: tuple[str, ...],
    *,
    healthy: bool | None = None,
) -> None:
    if healthy is None:
        healthy = not values
    rendered = ", ".join(values) if values else "none"
    style = "green" if healthy else "red"
    table.add_row(label, f"[{style}]{rendered}[/{style}]")


def _add_values(
    table: Table,
    label: str,
    values: tuple[int, ...],
) -> None:
    _add_ids(table, label, tuple(str(value) for value in values))


def _count_markup(value: int, *, healthy: bool) -> str:
    style = "green" if healthy else "red"
    return f"[{style}]{value}[/{style}]"


def _counter_pair(left: int, left_label: str, right: int, right_label: str) -> str:
    return f"{left} {left_label} / {right} {right_label} (delta {right - left:+d})"


def _outbox_summary(
    entries: int,
    event_entries: int,
    legacy_entries: int,
    invalid_entries: int,
    oldest_age_seconds: float,
    p95_age_seconds: float,
) -> str:
    if entries <= 0 and legacy_entries <= 0 and invalid_entries <= 0:
        return "0"
    return (
        f"{entries} queued / {event_entries} events / "
        f"{legacy_entries} legacy / {invalid_entries} invalid; "
        f"oldest {round(oldest_age_seconds)}s; p95 {round(p95_age_seconds)}s"
    )


def _coverage_fraction(linked: int, total: int) -> str:
    percent = 0 if total == 0 else round((linked / total) * 100)
    return f"{linked} linked / {total} candidates ({percent}%)"


def _count_pairs(values: tuple[tuple[str, int], ...]) -> str:
    if not values:
        return "[dim]none[/dim]"
    return ", ".join(f"{name}: {count}" for name, count in values)


def _add_drift_side(table: Table, label: str, side: ArtifactLinkDiffSide) -> None:
    table.add_row(f"{label} rows", _count_markup(side.total, healthy=side.total == 0))
    if not side.total:
        return
    table.add_row(f"{label} by relation", _count_pairs(side.by_relation))
    table.add_row(f"{label} by origin", _count_pairs(side.by_origin))
    table.add_row(f"{label} by endpoint", _count_pairs(side.by_endpoint_kind))
    table.add_row(f"{label} examples", _diff_rows(side.rows))


def _diff_rows(rows: tuple[ArtifactLinkDiffRow, ...]) -> str:
    if not rows:
        return "[dim]none[/dim]"
    return "; ".join(
        f"{row.source_ref} {row.relation} {row.target_ref} ({row.origin})"
        for row in rows
    )


__all__ = ["handle_doctor"]
