---
title: Automation
description:
  Reference pages for SASE notifications, scheduling, monitors, tools, mentors, and sudo
  requests.
---

# Automation

This section is the lookup home for SASE notifications, scheduling, monitors, named
tools, mentors, and sudo requests.

## Notifications

- [Notifications](notifications.md) — view and manage notifications.
- [Notification types](notification-types.md) — notification payloads and fields.
- [Notification tags](notification-tags.md) — notification tab tags and presentation.
- [Notification CLI](notification-cli.md) — notification commands.
- [Command-backed interaction gates](notification-gates.md) — gate behavior and
  lifecycle.
- [Gate Debug](gate-debug.md) — inspect a gate bundle, hashes, and execution errors.
- [Notification storage](notification-storage.md) — how notifications are stored.

## Scheduler

- [Scheduler](scheduler.md) — scheduler lifecycle, CLI, and host integration.
- [Default scheduler routines](scheduler-default-routines.md) — built-in routine
  behavior.
- [Reboot recovery](reboot-recovery.md) — interrupted agents, paused workspaces, and
  monitor follow-ups.
- [Scheduler housekeeping](scheduler-housekeeping.md) — housekeeping routine details.
- [Scheduler configuration](scheduler-configuration.md) — global and routine settings.
- [Scheduler description grammar](scheduler-description-grammar.md) — routine
  descriptions.
- [Scheduler jobs](scheduler-jobs.md) — script jobs, runs, and service views.

## Other automation

- [Monitors](monitors.md) — start a supervised command and follow its result.
- [Monitor operations](monitor-operations.md) — inspect, stop, hijack, and recover
  monitors in the TUI.
- [Named tools and ToolRuns](tools.md) — declare and run named tools.
- [Mentors](mentors.md) — automated code review for Patches.
- [Sudo requests](sudo.md) — request and review privileged commands.

## Related

- [Reference](../index.md) — the product reference hub.
- [Automation migration notes](../upgrading/automation.md) — scheduler naming and other
  upgrade notes.
