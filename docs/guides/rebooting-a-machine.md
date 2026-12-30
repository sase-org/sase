---
title: Rebooting a machine
description:
  Restart a Linux machine without losing agent work, continue paused runs, and bypass
  SASE if it is broken.
---

# Rebooting a machine

This guide restarts a Linux machine without losing active or queued agent work, and
explains what to do with paused agents after any restart. For agents interrupted by a
live software update instead of a reboot, see
[Recover an interrupted agent](recover-interrupted-agent.md).

## Before you start

You need a Linux host with:

- The [service host](../reference/agents/service-host.md) installed and enabled to start
  at boot (`sase service init`), with user lingering enabled (`loginctl enable-linger`).
- `sudo` access on this machine (only a person can start a reboot; `sase reboot` refuses
  inside an agent or monitor).
- Unattended Git credentials for the service host if agents push or read beads after
  boot; see
  [Service host initialization](../reference/agents/service-host.md#service-host).

## 1. Preview and start the restart

Preview what will happen to every local agent before touching anything:

```bash
sase reboot -n
```

When the preview looks right, start the planned restart:

```bash
sase reboot
```

SASE prompts for confirmation, asks for your `sudo` password before touching any agent,
waits up to 3 minutes for committing or finishing agents, pauses working agents with
verified workspace snapshots, and then restarts the machine. To give working agents time
to finish naturally first, pass a wait budget such as `sase reboot -w 30m`.

You can start the same flow from the TUI: press `Q` then `4` (or `b`), or choose
**Reboot** from the command palette. Press `y` to start now, `w` to wait for working
agents, or `Esc` to cancel. Until the final reboot order goes out, `Esc` or `Ctrl-C`
cancels the restart and continues paused agents in place.

## 2. Check what came back

SASE recovers agents after any restart — whether you ran `sase reboot`, a plain
`reboot`, or lost power. Check the result after boot:

```bash
sase reboot status
```

On the [Agents tab](../reference/tui/agents-tab.md#after-a-restart), the status line
above the list tracks the same recovery and `,b` opens Details.

| Agent state at shutdown                       | After `sase reboot`                                                 | After a plain `reboot`, crash, or power cut         |
| --------------------------------------------- | ------------------------------------------------------------------- | --------------------------------------------------- |
| Waiting or queued                             | Returns automatically in its place once the machine is ready        | Returns automatically in its place                  |
| Working                                       | Continues automatically in the same workspace as a new turn         | Stays paused (`⏻ PAUSED · reboot`) until you resume |
| Committing or finishing                       | Finishes first (up to 3 minutes), then SASE asks if slow            | Stays paused for review                             |
| Monitoring a command                          | Saved result stands; unknown result starts follow-up with a warning | Same                                                |
| Monitoring a check that commits on success    | Never commits on an unknown result; held for review                 | Same                                                |
| Waiting on an approval or question            | Unchanged (no process is running)                                   | Unchanged                                           |
| Stopped by a person, or its bead was canceled | Stays stopped                                                       | Stays stopped                                       |

Waiting agents and follow-ups stay paused with a reason until network access, Git
authentication, and their provider are ready, then start on their own. If the machine
restarts twice within 10 minutes, SASE holds automatic launches and lists affected
agents for review. See
[Reboot recovery](../reference/automation/reboot-recovery.md#what-becomes-of-each-agent)
for every rule and exception.

## 3. Continue paused agents

An agent paused by a restart appears under **Stopped** as `⏻ PAUSED · reboot` with its
workspace reserved (14 days by default, with a warning before expiry).

- **From the Agents tab:** press `b` (footer **bring back N**) to continue every
  eligible paused agent on this machine that has no warnings. Press `Enter` on an
  individual paused row to inspect its diff, continue it, or dismiss it.
- **From a shell:** check `sase reboot status` for any unfinished-commit or unsaved-work
  warnings first, then continue one agent or all eligible agents:

```bash
sase reboot resume NAME
sase reboot resume --all
```

`b` in the TUI skips agents with warnings about unfinished commits or unsaved work so
you can inspect them first; `sase reboot resume --all` requests every eligible pause,
including warned ones.

## 4. Adjust the reboot settings

Two settings in `~/.sase/sase.yml` control post-restart recovery:

```yaml
reboot:
  recover_agents: true
  continue_after_unplanned: false
```

- [`reboot.recover_agents`](../reference/config/runtime.md#reboot-recover_agents)
  (default `true`) — master switch for automatic post-restart recovery. Set it to
  `false` to stop new automatic launches and whole-epic relaunches after restarts.
- [`reboot.continue_after_unplanned`](../reference/config/runtime.md#reboot-continue_after_unplanned)
  (default `false`) — keeps working agents paused after an unexpected restart until you
  confirm. Set it to `true` to continue verified workspaces automatically after crashes
  or plain reboots too; interrupted commits and failed snapshots always wait for review.

## If it goes wrong

**SASE is broken and you need to reboot now.** Bypass `sase reboot` and call the system
reboot directly:

```bash
sudo reboot
```

On machines where `reboot` invokes `sase reboot`, `sudo reboot` still runs the system
command directly (as does `sudo systemctl reboot`). Recovery still handles the shutdown
after the machine comes back: waiting agents return once SASE is working again, and
working agents stay paused in their workspaces for review.

**Agents are not returning after boot.** Check the service host and recovery state
without starting anything:

```bash
sase service status
sase axe job run reboot_recovery -n
```

Look for offline network access, missing provider logins, or a refused SSH credential in
`sase service status`; restoring access lets the recovery job proceed on its next pass.
To pause all automatic recovery while troubleshooting, set
`reboot.recover_agents: false` in `~/.sase/sase.yml` and run
[Diagnose problems with sase doctor](diagnose-with-doctor.md).

## Related

- [Reboot recovery](../reference/automation/reboot-recovery.md) — full lifecycle,
  prerequisites, cancellation, and summary commands.
- [`sase reboot`](../reference/cli/reboot.md) — CLI flags, subcommands, and exit codes.
- [Service host initialization](../reference/agents/service-host.md) — boot startup,
  lingering, and unattended Git credentials.
- [Monitor operations](../reference/automation/monitor-operations.md#after-a-reboot) —
  what happens to watched commands after a restart.
- [Recover an interrupted agent](recover-interrupted-agent.md) — live-update recovery,
  retries, and reviving dismissed agents.
