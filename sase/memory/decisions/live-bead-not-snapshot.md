---
keyword: Running Agents Follow The Live Bead
aliases: [live-bead-not-snapshot, live bead, bead change enforcement]
summary:
  A running agent is judged against its bead as it is now, not as it was at launch; it
  must read each change before it finishes.
metadata:
  status: superseded-in-part
  decided: 2026-12-22
  superseded_by: decisions/canceled-bead-stops-agents
---

> _Superseded in part:_ a bead that a person cancels no longer waits for its agent to
> read the change. Its agents are stopped, monitors included. Every other change, and a
> cancel made by an agent, still has to be read as described here. See
> [[decisions/canceled-bead-stops-agents]].

**Claim.** A bead is the live statement of its agent's work, so an agent answers for
what the bead says now and not for the text it was launched with. When someone else adds
or edits a note, changes the title, description, design or task-type fields, or closes,
cancels or reopens the bead, the agent has to read that before it can finish. What
counts is whether the agent read the change, compared by event ID. Three limits keep
this fair: a change that arrives after finishing starts is too late and never fails the
run; reading always clears a refusal; and a problem in the tracking itself never holds
an agent back.

**Why.** The delegation design judged a task edited mid-run against its launch snapshot
and let the result land, with the drift flagged afterwards. That lands work its owner
has already corrected, and the only other way to reach the agent was to hijack it.
Rejected alternatives: a separate message channel, which splits the scope across two
places; restarting the agent on every edit, which throws away good work; live input
through one provider, which leaves out the others; and quoting the note in the reminder,
which makes the audited read look optional. The refusals and the one retry follow
[[decisions/host-owned-completion]] and [[decisions/single-turn-agents]]: the host
checks at the end of a turn and never waits inside one.

**Cost.** Every bead event carries an origin, and every agent session keeps a local
record of what it has seen, so a bead worked on another machine shows only that a change
was saved. "Read" proves that SASE displayed the change, not that the agent agreed with
it. An agent can spend one extra turn on a change that needs no work.

**Reopens when.** The `would_fail` log shows that the retry often misses or that agents
are held to changes that did not matter. It also reopens if a kind of work needs a fixed
scope, such as an audit of exactly what was asked; that work would need a snapshot of
its own.

**Evidence.** Plan `plan:202612/bead_change_messages.md` and research
`research:202612/talking_to_running_agents_through_beads/talking_to_running_agents_through_beads__final.md`,
which reverses the "Task edited mid-run" row of
`research:202612/bob_sase_delegation_design/bob_sase_delegation_design.md`.
