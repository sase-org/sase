---
keyword: A Run Links To Its Bead
aliases: [run-links-to-its-bead, works_on, named bead]
summary:
  A run that works on an existing bead is a separate bead that names it in works_on and
  blocks it, never a child of it.
metadata:
  status: accepted
  decided: 2026-12-27
---

**Claim.** When an agent works on a bead that already exists, its run gets a bead of its
own, and the two are linked by two facts in the same store. The run's bead names the
other bead in `works_on`, which is set at creation and never changes. The named bead has
an ordinary dependency on the run. The run is never a child of the bead it works on.
Closing the run as `done` with a `done` return can close the named bead in the same
mutation. No other end of the run closes it.

**Why.** A task bead cannot have a parent. The rule is in the store schema, and a test
showed that one nested task stops every read of the store on a machine whose core has
the rule. A link also fits what happens: a run can be canceled, end `partial` or be
redone while the bug is still there, and one bead can have many runs over time. An
ordinary dependency already keeps other agents off the bead, also on an older core.
Rejected alternatives: nesting the run under the bead, for the reason above; a ledger
beside the bridge, because it is a file on one machine and the others would not see the
attachment; and snoozing the bead, because a snooze ends at a set time and not with the
run. The close rule lives in `sase-core` ([[decisions/rust-core-required]]).

**Cost.** Two facts have to be written one after the other, because publishing can
renumber a new bead, so whoever attaches a run must repair a missing dependency after a
crash. Every view has to find runs among the dependencies and show them apart. A close
can now close a bead that nobody asked for, so each place that acts on a close has to
look at everything the mutation closed.

**Reopens when.** Task beads can have a parent on every supported core, or people need
several runs on one bead at the same time, which one blocking dependency does not allow.

**Evidence.** Plan `plan:202612/attach_existing_bead.md` and research
`research:202612/bob_task_for_existing_bead/bob_task_for_existing_bead__final.md`.
