---
title: Reboot recovery
description:
  What becomes of agents and watched commands that a reboot or a loss of power cut off,
  and how to bring back the rest.
---

# Reboot recovery

This reference describes what SASE does with agents that a restart of the machine cut
off: who comes back alone, who needs you, and which command helps. It covers planned
restarts, ordinary reboots, and a loss of power. Restarting only the SASE service cuts
no agent off.

## What becomes of each agent

| When the machine went down, the agent               | What SASE does                                                      |
| --------------------------------------------------- | ------------------------------------------------------------------- |
| Waited for agents, beads, or a time, or was queued  | Starts it again in its place                                        |
| Was working                                         | Leaves it to you. It would begin again from its prompt              |
| Was finishing                                       | Leaves it to you. Look for an unfinished commit first               |
| Waited, but was launched by an older SASE           | Leaves it to you, or [relaunches its whole epic](#epics)            |
| Had a [monitor](monitors.md) watch a command        | Starts its follow-up agent, which is told the result is unknown     |
| Had a monitor watch a check that commits            | Leaves it to you. Nothing is ever committed on an unknown result    |
| Was stopped or hijacked, or its bead was canceled   | Leaves it stopped, also if that happened while the machine was down |
| Has records that are damaged or do not fit together | Leaves it to you, with the reason                                   |

[Commands](monitor-operations.md#a-command-with-an-unknown-result) without a follow-up,
policies that decide for themselves, and plain `sleep` waits are covered with the
monitors. Questions and approvals run no process, so a restart does not touch them.

An agent that comes back is the same agent. It keeps its name, artifacts, session, clan,
bead, workspace, model, and submission time. Only its process is new.

- **Waits.** Time counts while the machine is down, so a timer that ran out releases its
  agent at once. Other waits go on where they were.
- **Queue.** A queued agent keeps its place, and waits for a
  [runner slot](../runner-slots.md) like everybody else.
- **Log.** The new output follows what the agent wrote before the restart.

Until a restart is dealt with, no cleanup frees the workspace or the bead of an agent
that can come back, and nothing else takes its place.

## When it happens

1. **The service host starts.** Before it starts any child, it looks for the agents that
   were cut off. This takes at most 10 seconds, uses no network, and starts nobody. If
   it fails or runs out of time, the host starts anyway and the job goes on from there.
2. **The `reboot_recovery` job runs** in the
   [`waits` routine](scheduler-default-routines.md#waits-10-second-interval). It settles
   launches that were interrupted, finishes the search, and starts each waiting agent
   once. It runs again at the next tick after it changed something, and otherwise once a
   minute.
3. **You get one summary**, once nobody is left to start.

The first time the service runs on a machine, it only notes the running boot. Agents
that were cut off before that do not come back. A machine that does not name its boots
recovers nobody.

### What an agent needs first

Right after a boot, the network can be down or a login still locked. An agent starts
only when everything it needs is there:

- the network, if its Git remote or its provider needs it;
- the Git login that the service uses for the remote of the project;
- the provider's CLI, with a login;
- the newest beads, if the agent works on one. So a cancel from another machine counts.

Until then the agent stays down and keeps what it holds. SASE asks again on later ticks,
without a time limit. The job's output says what is missing, for example
`2 agent(s) wait: the network is down`. After a login, there is nothing else to do.

### When a launch fails

A launch that fails before the agent began is repeated. After three of them the agent is
left to you. If SASE cannot tell whether an agent began, it does not start it again.

### Two restarts in a row

If the machine restarts within 10 minutes of a recovery, the recovery itself may be the
cause. SASE then starts nobody and lists every agent for you.

## The summary

One [notification](notification-types.md) from `reboot_recovery` covers each restart. It
says who is back, who needs you and why, and what to run. There is none if the restart
changed nothing for you.

| Situation                        | Command                     |
| -------------------------------- | --------------------------- |
| An agent that belongs to no epic | `sase agent restart <name>` |
| Agents of an epic                | `sase bead work <epic>`     |
| A command that was cut off       | `sase monitor resume <id>`  |

The first two start agents over from their prompt. An agent that was working may have
left changes or commits, so look at those first. `sase agent restart` deletes the
artifacts of the earlier run and keeps the chat. `sase bead work` also replaces agents
of the epic that are still waiting, including those that just came back. They had not
started, so no work is lost.

An agent whose prompt was not kept cannot be started over. The summary then names
`sase agent show <name>`.

## Epics

The waiting agents of an epic come back one by one, even while another phase needs you.
They go on waiting for that phase.

[`epic_rearm`](scheduler-default-routines.md#epic-rearm) is the fallback for epics whose
waiting agents were all launched by an older SASE, which did not save how to start them
again. It relaunches the whole epic once the restart is dealt with. If the restart
brought back, held, or stopped any agent of the epic, the fallback leaves the epic alone
and the summary names the command.

## Turn it off

```yaml
reboot:
  recover_agents: false
```

With [`reboot.recover_agents`](../config/runtime.md#reboot-recover_agents) off, SASE
starts nobody after a restart, also not through `epic_rearm`, and frees the workspaces
and beads of the waiting agents. An agent that is being started at that moment still
comes back. Restarts that happen while the setting is off count as dealt with, so
turning it on later brings nobody back from them.

## Look at it

`sase axe job run reboot_recovery -n` prints what is left and changes nothing:

| Counter        | Meaning                                              |
| -------------- | ---------------------------------------------------- |
| `boots_left`   | Ended boots whose agents are not all accounted for   |
| `pending`      | Agents and follow-ups that still have to start       |
| `starting`     | Agents that were launched and have not reported back |
| `notices_left` | Summaries that could not be posted yet               |

Without `-n` the command does the work of one tick. The state is in
`~/.sase/reboot/<host>.json`.

## Related

- [Default scheduler routines](scheduler-default-routines.md) — the jobs around this
  one.
- [Notification types](notification-types.md) — all senders.
- [Service host](../agents/service-host.md) — logins that survive a reboot.
- [Monitor operations](monitor-operations.md#after-a-reboot) — commands and waits after
  a reboot.
