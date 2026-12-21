---
title: SASE disk cleanup
description: Inspect SASE-created bytes and delegate cleanup to the owning subsystem.
---

# SASE disk cleanup

This page describes disk inventory and cleanup ownership for SASE-managed storage.

## `sase disk`

Disk commands inspect SASE-created bytes by owner and delegate cleanup back to those
owners. With no subcommand, `sase disk` defaults to `sase disk list`.

<a id="cli-options-27"></a> Moved to [sase disk](disk-cleanup.md#sase-disk).

<a id="command-behavior-16"></a> Moved to
[SASE disk cleanup](disk-cleanup.md#command-behavior-16).

## Command behavior {#command-behavior-16}

Unowned Cargo-shaped strays are listed for human action and are never deleted by
`sase disk reap`.

The `sase disk list` table shows each row's owner, section, size, coverage, horizon, and
path. Managed-temp rows cover every registered root writers actually used, not only the
effective one. Workspace checkouts get one row per project plus sub-rows for
`.git/objects`, `.pytest_cache` (including `sase-visual`), `sase/repos`, `.venv`, and
in-tree `target/`, sized before the generic stray walk so budget exhaustion can only
clip that walk. Unowned rows are highlighted; a row whose coverage is `partial` or
`unresolved` means the owner could not account for every byte. A size of `unmeasured`
means the shared scan budget ran out before that owner was sized; `≥X` is a lower bound
from a truncated `du` fallback. Neither is an exact `0 B` with complete coverage. When
coverage is partial or the filesystem is under pressure, an `unattributed` row reports
filesystem used minus attributed bytes on the filesystem holding `SASE_HOME`. If owners
are unmeasured, that residual is labeled as space outside measured rows and names those
owners instead of treating their unknown bytes as unattributed. When rows share physical
storage (for example workspaces that borrow primary Git objects), the size cell also
shows the exclusively counted bytes, and the footer reports the physical total (or a
lower-bound attributed total plus the unmeasured-owner count), the logical row total
when it differs, the overall coverage status, and any partial-scan diagnostics. `--json`
carries `size_state` on each row plus `unmeasured_owners` and `totals_are_lower_bound`
on the report.

The SASE-home inventory includes `cache/project_stats`, owned by `project_stats_cache`,
under `~/.sase/cache/project_stats/` or `$SASE_HOME/cache/project_stats/`. This
statistics cache is rebuildable from source repositories. Its row reports its size and
rebuildable status without offering a reclaim command; it is not one of the
`sase disk reap` cleanup passes.

`sase disk reap` previews the owner passes; `--apply` runs them. Their order is
managed-temp reaping, proc runtime cleanup, orphan proc log-lock sweeping, stale
registry temp-file sweeping, [tool run](glossary.md#tool-run) retention, ACE-run
artifact retention (the same owner as `sase artifact prune-runs`), workspace Git object
compaction, and Git mirror cache eviction. The mirror owner reports allocated and
hardlink-exclusive bytes separately. It applies the host's mirror byte cap and idle TTL,
then uses exclusive bytes to reclaim space up to the filesystem pressure target. Busy
mirror keys are skipped under their per-key lock, and cache directories are moved aside
before removal. Project-scoped reaps skip the host-wide cache. Reaping never waits on
inventory completeness: `sase disk reap`, the hourly `managed_tmp_reap` job, the hourly
`state_retention` job, and the hourly `disk_pressure` job all invoke owner passes
without collecting `sase disk list` first. `state_retention` applies tool-run retention
on that schedule even when the filesystem is not under pressure, removes emptied run
directories under `~/.sase/tools/logs`, and reaps the proc log-lock and registry
temp-file backlogs. Deleting a proc's logs also removes its lock file; orphaned
`.log.lock` files are only reaped when no log sibling remains, no proc row references
the id, and the lock is older than `procs.log_lock_orphan_horizon_seconds` (default 1
day). The registry writer sweeps its own stale temp files under the mutation lock before
every write. Agent-index `*.bak` backups are never deleted automatically: they get a
report-only inventory row marked for human action, which the disk-pressure notice names
among the largest unreaped owners. `disk_pressure` reaps before a fail-open inventory,
names unmeasured owners in its episode-scoped notice, and upserts a distinct
missed-target escalation when available space stays below the recovery target. See
[Scheduler housekeeping](automation/scheduler-housekeeping.md#housekeeping-1-hour-interval).
`sase disk reap` exits `1` when any owner step is blocked, fails, or cannot report a
trustworthy result, and `0` otherwise. The artifact-run step remains blocked under
`--apply` because unattended run pruning is refused. Reviewed run cleanup uses
[`sase artifact prune-runs`](artifact-references.md#run-directory-retention) to move
runs into restorable trash. The hourly `artifact_run_prune` job puts a prune preview in
the inbox only when the selection reaches
`artifacts.retention.run_prune_notify_min_bytes` (default 1 GiB) or the filesystem is
under disk pressure; see
[Scheduler housekeeping](automation/scheduler-housekeeping.md#housekeeping-1-hour-interval).

Indexed artifact-file retention is a separate owner from ACE-run directory preview. The
hourly `artifact_retention` housekeeping job enforces `artifacts.retention` against the
indexed store at most once every 6 hours and writes `~/.sase/artifact_retention.json`
after every completed pass. Agent finalization only runs that pass when the stamp is
missing or older than 24 hours, and skips immediately if another pass holds the lock.
See
[Scheduler housekeeping](automation/scheduler-housekeeping.md#housekeeping-1-hour-interval)
and [Store Lifecycle](agent-attachments.md#store-lifecycle).

## Related

- [Disk CLI reference](cli/disk.md) — inventory and cleanup options.
- [Workspace maintenance](agents/workspaces.md#workspace-maintenance) — workspace
  cleanup, recovery, and retention.
