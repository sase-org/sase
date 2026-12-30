---
keyword: A Stop Needs A Request
aliases: [stop-needs-a-request, cut off, stop request]
summary:
  SASE believes that an agent or watched command was stopped only when someone asked for
  it; an exit with no saved request counts as cut off, so it can come back.
metadata:
  status: accepted
  decided: 2026-12-26
---

**Claim.** SASE believes a stop only when someone asked for it. Whoever stops an agent
or a watched command on purpose saves the request before the signal goes out. A process
that is told to exit and finds no request was cut off: it leaves its records and claims
as they are, so that the next boot can see what it was doing and bring it back. If the
machine stayed up, the stale-running sweep ends the agent as killed from outside. Three
limits hold. A person's stop goes ahead even if its request cannot be saved, and says
so. A hijack stops nothing in that case. Cleaning up leftover processes is not a
request, because nobody asked for those stops.

**Why.** A shutdown and a person's kill send the same signal, so the signal cannot tell
them apart. Treating every signal as a stop erased the evidence: a waiting agent deleted
its wait on the way out, and nothing could find it after a reboot. Rejected
alternatives: asking the system whether it is shutting down, which misses crashes, power
cuts and a manual `kill`; letting each process describe its own end, which a power cut
never allows; and bringing back everything that has no result, which would revive agents
that someone had stopped. What comes back is decided in `sase-core`
([[decisions/rust-core-required]]), and it comes back as a new turn
([[decisions/single-turn-agents]]). A canceled bead still keeps its agents down
([[decisions/canceled-bead-stops-agents]]).

**Cost.** Every place that sends a signal has to save a request first. One that forgets
brings its agent back after the next reboot, so `tests/test_stop_senders.py` lists all
of them and fails on a new one. An agent killed from outside in a running machine keeps
its workspace for about half a minute longer.

**Reopens when.** Agents that someone had stopped come back after a restart, or an
operating system says reliably, before the signal, that the machine is going down.

**Evidence.** Plan `plan:202612/seamless_reboots.md` and research
`research:202612/seamless_reboots/seamless_reboots__final.md`.
