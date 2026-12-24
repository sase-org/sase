---
keyword: Canceling A Bead Stops Its Agents
aliases: [canceled-bead-stops-agents, cancel stops agents, keep-agents]
summary:
  When a person cancels a bead, every agent launched for it is stopped with its work
  saved, and nothing new starts for it.
metadata:
  status: accepted
  decided: 2026-12-24
---

**Claim.** When a person cancels a bead, every agent launched for that bead or for one
below it stops, and nothing new starts for them. The canceled bead is the only stop
order: it is closed first, the agents are stopped second, and any later pass can finish
a stop that broke off. A cancel counts as a person's by the origin on its close event,
`human` or `bridge`, never by who seems to have run the command. Four limits hold. An
agent that is already finishing may finish. A turn that a person hijacked, or launched
after the cancel, is left alone. Closing as `done` or `superseded` stops nobody.
`--keep-agents` is saved on the close event, so no later pass overrules it. This
supersedes [[decisions/live-bead-not-snapshot]] for a person's cancel only.

**Why.** Reading the cancel was not enough. The agent kept its workspace and its budget
until its next `sase` command, its monitor ran to the end, and a waiting swarm member or
retry still started work that nobody wanted. That also reverses the choice in `sase-23l`
to leave a canceled bead's monitor running. Rejected alternatives: letting every cancel
stop agents, because agents cancel beads as routine cleanup and would stop each other; a
separate stop request, which can disagree with the bead after a crash or a reopen;
killing at once, which can leave a commit half pushed and loses unsaved work; and
matching agents by name, because names are reused. The rule itself lives in `sase-core`
([[decisions/rust-core-required]]). Finishing turns stay with the host
([[decisions/host-owned-completion]]).

**Cost.** Every agent records the bead it was launched for, and every automatic start
asks about that bead first. A mistaken cancel ends the run: the work is in a snapshot,
but the conversation is over. Canceling takes a few seconds longer, because the command
waits for the agents. An agent on another machine stops only after that machine syncs
its beads.

**Reopens when.** People often reopen a bead right after canceling it, or restore the
snapshots of stopped agents. Either would mean that the stop comes too fast. It also
reopens if superseded work regularly leaves agents behind that nobody needs.

**Evidence.** Plan `plan:202612/canceled_bead_stops_agents.md` and research
`research:202612/canceled_task_stops_agents/canceled_task_stops_agents__final.md`.
