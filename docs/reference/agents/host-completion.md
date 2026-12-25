---
title: Host completion
description: Read the host-owned completion verdict for a named agent session.
---

# Host completion

Plugins that need to decide whether an agent run is ready for review should use
`sase.agent.host_completion.lookup(name)`. The host reads the session's artifact records
and returns one immutable `HostCompletion` value:

```python
from sase.agent.host_completion import lookup

completion = lookup("worker-name")
if completion is None:
    # No matching agent session exists.
    ...
elif completion.verdict == "settled":
    # Host finalizers finished and no gate is waiting.
    ...
```

To follow several agents, call `observe(names, clans=...)` instead. It answers every
name from one read of the artifact index, which costs about as much as a single
`lookup`:

```python
from sase.agent.host_completion import observe

seen = observe(["worker-a", "worker-b"], clans=["research.demo"])
seen.agents["worker-a"].completion  # what lookup("worker-a") returns
seen.clans["research.demo"]  # what lookup_research_clan("research.demo") returns
```

Each entry in `agents` also carries `agent` (the named agent, dead ones included, or
`None`), `alive` (whether its process ran at that moment), and `unavailable` (the name
index could prove neither a hit nor a miss). One unreadable session never changes the
answer for another. Older SASE versions do not have `observe`.

A `HostCompletion` carries `outcome`, `finalizer_status`, `commits`, `artifacts`,
`host`, `model`, `launched_at`, `ended_at`, `latest_turn`, `waiting`, and `recovery`
alongside `verdict`. `pending_gate_id`, `pending_notification_id`, and
`pending_gate_kind` are populated only while `verdict == "needs_you"`; every other
verdict clears them. `lookup` returns `None` only when the name is absent. An unreadable
artifact or incomplete indexed session history returns `verdict="unknown"`; plugins must
not interpret that as completion.

`recovery` is populated only for `settled` and `failed` verdicts when the latest turn
names a bead. It reports `pending` while an eligible strand recovery is owed, `active`
while recovery owns the bead, `none` when no recovery will act, and `unknown` when the
host cannot determine the recovery state. Older SASE versions may omit the field.

The verdicts are:

- `running` — the latest session turn is still running.
- `needs_you` — a pending gate or question needs a response.
- `settled` — the latest turn completed, the finalizer result and summary agree on
  successful settlement, every finalizer succeeded, and no gate is pending. A typed
  deferral from the built-in commit finalizer is allowed.
- `finalizer_failed` — the agent turn completed, but its finalizer failed or refused.
- `failed` — the host recorded `failed`, `killed`, `timeout`, or `lost` as the outcome.
- `unknown` — the available records cannot prove another verdict.

Session history includes plan-chain names such as `<name>--1` and staged monitor or gate
turns. The newest artifact timestamp determines the verdict, so an earlier `monitored`
or `gated` outcome does not hide a later successor's completion.
