---
keyword: Releases Ship A Frozen Commit
aliases: [frozen-commit-releases, frozen commit, release freeze]
summary:
  A sase release tests and publishes one frozen commit, and only its version bump is
  copied back to master.
metadata:
  status: accepted
  decided: 2026-12-27
---

**Claim.** A sase release ships one frozen commit. `tools/release_cut` pushes the
release PR head, plus any repair it needs, as `release/vX.Y.Z`. CI rehearses exactly
that commit, a person approves it, and the tag goes on the same SHA. `master` stays open
the whole time. An ordinary commit then copies the version bump back and moves
`last-release-sha` to the frozen base. The release PR is never merged, and the tag never
moves. Releases are weekly.

**Why.** `master` moves faster than a release can be tested. The release train built in
October shipped `master` and had published nothing by late December. Freezing let 0.20.0
reach PyPI from a commit that stayed the same through three rehearsals, while 45 newer
commits landed. Rejected alternatives: pausing `master` for a release, which stops every
agent; a long-lived dev branch or PR-only mode, which changes all daily work to solve a
release problem; and merging the release PR, which drops every commit made before the
bump from the next notes.

**Cost.** Each release leaves out the newest commits. A repair to the release workflow
has to be picked into the frozen commit, because a tag runs its own copy, and that
repair then appears in the next notes too. Forgetting the copy-back breaks the next
release, so `release_cut` refuses until it lands. A person approves every publish.

**Reopens when.** A full rehearsal takes less time than the gap between commits, so
`master` itself can be tested. Two smaller parts reopen on their own: the weekly pace,
when PyPI grants more `sase-core-rs` storage, and the human approval, after two releases
have shipped this way.

**Evidence.** Plan `plan:202612/release_train_frozen_commit.md`, research
`research:202612/sase_release_train_frozen_commit/sase_release_train_frozen_commit__final.md`,
and the 0.20.0 proof attached to `sase-264`.
