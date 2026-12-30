---
title: "Release train"
description:
  "Every sase release is a sealed candidate built once at its tag: the wheel and sdist
  plus an exact sase-core-rs with its full file set and digests."
---

# Release train

Every sase release is a sealed candidate built once at its tag: the wheel and sdist plus
an exact `sase-core-rs==X.Y.Z` with its full file set and digests. It is qualified
against the published core, exercised on Linux and macOS, published from the retained
bytes with digest-checked resume, and confirmed from PyPI before it is un-drafted.

A release ships one frozen commit, never whatever `master` holds that day. `master`
stays open the whole time, and only the version bump comes back to it.

## Cut a release

```text
plan ─▶ freeze ─▶ rehearse ─▶ [a person approves] ─▶ tag ─▶ copy-back, proof
                     │ red: no tag, nothing used up
                     └─▶ fix master, freeze again
```

Release **once a week**. Every release pins an exact `sase-core-rs` version, which then
can never be deleted from PyPI, and that project is short of storage. The pace can go up
when PyPI grants more.

`tools/release_cut` does each step. Every command only prints its plan unless
`--execute` is given. For `freeze` and `tag`, which change GitHub, `--execute` belongs
inside a gate that a person approves. `copy-back` and `proof` write only local files.

```bash
.venv/bin/python tools/release_cut plan
.venv/bin/python tools/release_cut freeze --expect <sha> --execute
gh workflow run release.yml --ref release/vX.Y.Z -f mode=rehearse
gh workflow disable release-steward.yml
.venv/bin/python tools/release_cut tag --commit <sha> --execute
.venv/bin/python tools/release_cut copy-back --tag vX.Y.Z --execute
.venv/bin/python tools/release_cut proof --tag vX.Y.Z --execute
gh workflow enable release-steward.yml
```

1. **Plan.** The candidate is the head of the release PR. `plan` shows its base on
   `master`, its core, the commits it leaves out, and everything that blocks it. A tag
   keeps its own copy of the workflows, so `plan` also warns when `master` has newer
   ones. Add such a repair with `--pick <sha>`.
2. **Freeze.** This pushes the exact commit that `plan` printed as `release/vX.Y.Z`. A
   second try becomes `release/vX.Y.Z-2`.
3. **Rehearse** on that branch, not on `master`. A rehearsal cannot publish, so anyone
   may start one. Judge the `qualify` and `exercise` jobs, not the color of the run: the
   screenshot test is advisory and can turn it red.
4. **Tag.** Disable the steward first, because it can start its own release when a tag
   appears. `tag` pushes the tag, creates the draft release from the changelog, and
   starts `mode=release`. Approval of this step should also cover retries at the same
   tag.
5. **Copy back.** `copy-back` applies the six version files to a `master` checkout and
   moves `last-release-sha` in `release-please-config.json` to the frozen base. Commit
   that as an ordinary commit. Once a dev checkout has both the copy-back commit and the
   new tag, its dev version label moves to the new release.
6. **Prove it.** `proof` checks PyPI, the digests, the provenance, the release run and a
   fresh install, then writes one evidence file. A rehearsal, a tag or a draft release
   is not proof.
7. **Enable the steward** once `tools/release_watch --once` proposes no action.

**Never merge the release PR.** It is only the source of the version files. Merging it,
or the tag, drops every commit made before the bump from the next release notes.

**`last-release-sha` must move with every release**, including one that burned.
release-please starts the next notes right after it. A repair that was picked into the
frozen commit is newer than the base, so it also appears in the next notes.

### What blocks a release

`freeze` and `tag` refuse when:

- more than 500 commits are unreleased. release-please reads only 500, so the notes
  would be incomplete;
- the core pin is not in a published core. Wait for a core release, or start from an
  older release commit with `--commit`;
- the version files disagree, or `last-release-sha` did not move with the last release;
- the candidate holds a change that is not on `master`, outside the six version files
  that `copy-back` returns. Land it on `master` first, then add it with `--pick`. A
  repair rewritten by hand must still match a clean pick. If `--pick` reports conflicts,
  also pick what the repair builds on, or start from a newer release PR head. For a
  merge with three or more parents, Git skips the comparison. Rebuild the candidate from
  the PR head with `--pick`.
- the tag, the GitHub release or the PyPI version already exists.

`tag` also refuses when no green rehearsal exists for that exact commit, or when the
steward is enabled or running.

### When something fails

| What happened                                             | What to do                                                       |
| --------------------------------------------------------- | ---------------------------------------------------------------- |
| Rehearsal: a flaky test, or no macOS runner               | Start a new rehearsal on the same commit                         |
| Rehearsal: a real bug                                     | Fix it on `master`, then freeze again, with `--pick` if needed   |
| Release: `build` failed, so nothing was sealed            | Start `mode=release` again                                       |
| Release: tests failed after sealing, nothing uploaded     | `mode=release` with `rebuild: true`                              |
| Release: PyPI refused the upload                          | Correct the trusted publisher on PyPI, then `mode=resume`        |
| Release: files uploaded, but `confirm` failed             | `mode=resume`                                                    |
| `release.yml` is broken at the tag, or `PUBLISH_CONFLICT` | The version is burned. Keep the tag, copy back, cut the next one |

A red test after tagging does not use up the version. `rebuild: true` makes a new
candidate at the same tag, and it must qualify again.

Prefer a new run to `gh run rerun --failed`. The one failed-jobs rerun during 0.20.0
lost the evidence of the jobs that it carried over.

## Topology

`release.yml` runs the whole train. Its jobs are `identity`, `build`, `stash`,
`qualify`, `exercise`, `publish` and `confirm`. `publish` needs `qualify` and
`exercise`. Concurrency is `release-${{ github.ref }}` with no cancel; the qualify call
uses `qualify-<sha>`, never cancelled.

`tools/release_candidate` owns the candidate manifest: `seal` writes the immutable
sealed fields, `observe` appends one observation asset, `verify` rechecks a sealed
manifest, `evaluate` runs the promotion predicate, `show` prints a manifest, `download`
resolves an asset locator, `containment` proves tag `v<core>` contains the source pin,
`core-files` fetches the core PyPI file list and cross-checks `uv.lock`, `core-suffixes`
parses the completeness set from sase-core's `release-plz.yml`, `publish-plan` diffs the
sealed dist set against PyPI for a digest-checked upload plan, and `confirm` verifies
every sealed file is listed on PyPI with a matching SHA-256 and nothing extra.

## Modes

| Mode       | Dispatched at                    | Stores evidence in       | Publishes                       |
| ---------- | -------------------------------- | ------------------------ | ------------------------------- |
| `release`  | a `v*` tag                       | the draft GitHub release | yes, once qualified             |
| `resume`   | a `v*` tag with passing evidence | the draft GitHub release | only `publish` + `confirm`      |
| `rehearse` | the `release/vX.Y.Z` branch      | workflow artifacts       | never; `publish` is verify-only |

`rehearse` accepts a `core_version` override, sealed into the manifest as `override`.
The override is refused outside `rehearse` mode. An override must still contain the
source pin: seal-time containment runs against the selected `core_version` either way.

## Identity rule

In `release` and `resume` modes the tag, the peeled tag SHA, `GITHUB_SHA`,
`pyproject.toml`'s version and `__version__` must all agree. In `rehearse` mode the
branch ref SHA, the checkout SHA, `pyproject.toml` and `__version__` must all agree. Any
mismatch refuses.

## Manifest schema

Sealed at build and immutable: the repository, version, tag (or the rehearsal ref),
peeled SHA and tree; the candidate ID and build generation; the builder workflow
revision, run ID and attempt; the core source pin (a full 40-hex SHA from
`sase-core-revision.txt`); the containment record (`pin`, `core_version`, `tag`,
`compare_status`, `tag_sha`) proving tag `v<core>` contains that pin; the exact core
version with its full file set and PyPI digests; and every dist's filename, size and
SHA-256 plus its asset locator. Schema version 2 adds the containment record to the
sealed key set.

The candidate ID derives only from sealed fields: it is stable across observations and
changes with the generation. A rebuild at the same tag is a new generation that must be
qualified again, and it requires the `rebuild: true` input so a duplicate dispatch can
never double-build.

Observations are append-only, each its own asset named by generation, kind, run ID and
attempt. The kinds are `qualification`, `exercise`, `publication`, `confirmation`,
`abandoned` and `veto`.

## Build

The `build` job reads `sase-core-revision.txt` as the core source pin, resolves the
exact `sase-core-rs` version, and runs `tools/release_candidate containment` against
that version before `seal`. GitHub compare `ahead` or `identical` (with the local-git
fallback) is the proof; a non-containing tag refuses with typed
`CORE_LAG(pin=…, core=…)`. `seal` and `evaluate` refuse without a record that proves
exactly that pin by exactly the sealed core version. `verify` rechecks the record.

## Exercise

The `exercise-legs` job installs the sealed wheel and sdist into clean environments and
proves the candidate works from its exact files. The matrix is `os` (`ubuntu-latest`,
`macos-latest`) by `artifact` (`wheel`, `sdist`) with `fail-fast: false`, so one red
platform never hides the other. Each leg downloads the sealed build, verifies its
SHA-256 against the manifest before installing anything, then runs
`tools/exercise_release run-leg`:

1. Install the exact file with `uv tool install --python 3.12`, with dependencies from
   public PyPI, into an isolated home (`HOME`, `SASE_HOME`, `XDG_*`, `UV_TOOL_DIR`,
   `UV_TOOL_BIN_DIR`) with `UV_NO_CACHE=1`. The tool scrubs caller-session `SASE_*`
   leaks and seeds the smallest owner identity a clean home needs.
2. Assert the installed `sase-core-rs` equals the manifest's exact pin
   (`sase version -j`).
3. Create durable work with a real fakey agent launch (`sase run %model:fakey-large`),
   wait for it, then reload its record in a new process.
4. Prove the host/worker crossing from the durable record (fakey provider, worker
   invocation records, terminal `done.json`).
5. Render one frame through `sase screenshot`, the visual-snapshot tooling.
6. Run `uv pip check` and `sase core health --json` against the install.
7. On `wheel` legs only, install the newest still-installable PyPI release at or below
   the candidate (strictly older at real tags; the released same-version bytes in
   version-equals-last-release rehearsals, since retention deletes old cores and an
   uninstallable newest-older is skipped, never forced), create durable state with it,
   upgrade to the candidate wheel, then reload the state and rerun health.

Each leg uploads `exercise-<os>-<artifact>.json` with the verdict, the first failed step
and its reason. The `exercise` summary job merges the four legs into one `exercise`
observation: all green means pass, while any red, missing or unreadable leg yields
`EXERCISE_RED(<os>)`, which withholds publication. In `release` mode the observation is
stashed on the draft release; in `rehearse` mode it is a workflow artifact.

The rehearse-only `probe` input injects faults: `break-macos` deletes one imported
module from the installed package on the macOS legs only, so those legs must go red and
the merge must report `EXERCISE_RED(macos)`. Probes are refused in `release` and
`resume` modes.

## Qualify

The `qualify-prepare` job downloads the current run's `candidate-build` artifact and
binds the sealed manifest: candidate ID, generation, SHA, core version and inventory
digest. `qualify-ci` then calls the reusable `.github/workflows/ci.yml` at the exact
identity SHA with `core-source` `published`, so the blocking jobs run against the sealed
published core instead of a source build. `qualify` reads the completed `qualify-ci`
jobs through paginated Actions API requests under the exact `qualify-ci` call scope and
evaluates them with `tools/release_candidate qualify`: missing, skipped, cancelled,
stale or unreadable evidence is a typed `QUALIFY_RED` outcome, never a pass.

Only the inventory (`.github/release-qualification.json`) decides what blocks: the
evaluator loads it, the steward and metrics import its loader, and this page does not
restate the list. One failed-job rerun with `gh run rerun --failed` is eligible only
after a first attempt whose every failing blocker is classified `tests`; collection,
missing, zero, harness and second-attempt failures are never rerun-eligible. The retry
carries unchanged successful executions forward by job ID and needs new evidence for
every rerun job. Advisory jobs stay visible in the observation but can never veto the
verdict.

The rehearse-only `probe_core_version` input tests an older core without resealing the
manifest: the tested version is recorded next to the intended one, and a probe run stays
red even when the evaluator would otherwise pass. Probes are refused outside `rehearse`
mode.

## Publish and confirm

The `publish` job depends on the `qualify` verdict and `exercise`, never on the
`qualify-ci` aggregate, so its status condition passes through required verdicts even
when an advisory ancestor failed. It runs the promotion predicate
(`tools/release_candidate evaluate`) over the generation's `qualification` and
`exercise` observations — workflow artifacts in `rehearse` mode, draft-release assets in
`release` and `resume` modes — and refuses on any red clause, so a red exercise leg
withholds publication. In `resume` mode it additionally refuses without passing evidence
for the generation; it never rebuilds or reruns qualification.

Before any upload it re-verifies every staged digest against the sealed manifest, then
runs `tools/release_candidate publish-plan` against the PyPI file list for the version:

- an identical file already on PyPI is skipped as `already-present`;
- a missing file is planned as `upload`;
- an existing filename with a different digest refuses with `PUBLISH_CONFLICT`;
- a PyPI file that is not in the manifest refuses with `PUBLISH_CONFLICT`;
- a missing stashed asset refuses with `PUBLISH_MISSING_ASSET`.

Only the planned `upload` subset is published with
`pypa/gh-action-pypi-publish@release/v1` and `skip-existing: false`, keeping the default
attestations on. An interrupted upload resumes by re-dispatching with `mode: resume` at
the same tag: identical files are skipped and the rest are uploaded. Two concurrent
resumes for one tag serialize through the `publish-<ref>` concurrency group. A
`publication` observation records each file as uploaded or already present. In
`rehearse` mode `publish` runs the predicate and the plan only, with no environment and
no upload — a rehearsal at `master` whose version equals the last release must report
`PUBLISH_CONFLICT` for every file, which is the live proof of the different-hash
refusal.

The `confirm-install` matrix installs `sase==<version>` from public PyPI into isolated
tool directories on Linux and macOS, then requires `sase version -j` to report the
manifest's core and `sase core health --json` to pass. The `confirm` finalizer polls the
PyPI JSON with a bounded wait for CDN lag until every manifest file is listed with a
matching SHA-256 and nothing extra: a missing file is `PUBLISH_PARTIAL` and retries,
while a mismatch or an extra file is `PUBLISH_CONFLICT` and refuses at once. It then
runs the family canary with the exact rule
(`tools/check_family_install --mode exact --expect sase==<version>`), un-drafts with
`gh release edit v<version> --draft=false --latest`, and records a `confirmation`
observation. Un-drafting happens only after every check passes; `confirm` never runs in
`rehearse` mode.

## Tag-frozen workflow rule

A workflow dispatched at a tag runs that tag's own workflow files. A tag cut before
`release.yml` existed can never run it, and a `release.yml` fix reaches only later tags.
Rehearse on the frozen `release/vX.Y.Z` branch, so the rehearsal runs the same workflow
files as the tag. A candidate broken by its own `release.yml` is burned, never patched
in place.

## Promotion predicate

One implementation, `tools/release_candidate evaluate`, used by the `publish` job and
the steward:

```text
publishable(candidate) =
    source_and_version_identity_match
    AND exact_expected_files_retained_and_hashed
    AND every_required_check_has_acceptable_evidence_for_this_candidate
    AND public_dependency_contract_satisfied
    AND no_confirmed_release_veto
```

Missing evidence is red. Skipped, cancelled, missing, stale, zero-collected or
unreadable evidence never satisfies a gate.

## Inspecting the release steward

`tools/release_watch` reads GitHub and PyPI facts, asks the Rust core for a decision,
and reports its state, evidence, proposed train action, and escalation. Run it from the
repository's Python environment with `sase_core_rs` built from `sase-core-revision.txt`
and authenticated `gh` access; GitHub reads retry up to three times with bounded backoff
after HTTP 5xx responses or command timeouts:

```bash
.venv/bin/python tools/release_watch --once
.venv/bin/python tools/release_watch --tick --json
.venv/bin/python tools/release_watch --until-released --poll 5m --deadline 12h
```

| Mode                         | Behavior                                                                        |
| ---------------------------- | ------------------------------------------------------------------------------- |
| `--once` (default)           | One read-only decision                                                          |
| `--tick`                     | One decision, with proposed actions reported but not executed                   |
| `--tick --live`              | Permit the proposed train action and escalation after their precondition checks |
| `--until-released [VERSION]` | Repeat read-only snapshots until the selected version is confirmed              |

Without an explicit version, the wait selects the single in-flight release, or a newly
confirmed version if there is no single in-flight release to select. Once selected, the
target stays fixed. A version already confirmed when this automatic wait starts does not
satisfy it; an explicitly named version can return immediately if already confirmed.
Polling defaults to five minutes with a twelve-hour deadline. The poll and deadline
options apply only to this waiting mode. Waiting observes the train; it does not execute
the actions needed to advance it.

The scheduled `release-steward.yml` workflow runs every fifteen minutes, live: each tick
executes the proposed train action and escalation after their precondition checks. A
manual dispatch stays observe-only unless its `live` input is explicitly true. Merge
authority is separately controlled by `RELEASE_STEWARD_MERGE_ENABLED`: only the literal
value `true` enables it. The workflow builds or restores the core wheel for the exact
`sase-core-revision.txt` pin before running the decision.

A well-formed blocked state exits `0`; read the reported state to assess release
readiness. `watcher_broken` and an expired wait deadline exit `1`; invalid arguments
exit `2`. With `--json`, the final report goes to stdout and diagnostics go to stderr.
Waiting prints progress to stderr and emits one final report when it stops. GitHub
Actions also receives a step summary.

## The steward

Until two frozen-commit releases have shipped, treat the steward as a **watcher**. It
reports the state of a release, and people ship it with `tools/release_cut`. Its merge
switch stays off.

One stateless steward decides release merges and the core cut. Each tick reads GitHub
and PyPI facts, asks the Rust core for one typed decision, and executes at most one
train action plus the escalation. The decision names a primary state, the evidence
behind it, the proposed or executed action, and the escalation:

| State                    | Meaning                                                               |
| ------------------------ | --------------------------------------------------------------------- |
| `nothing_to_release`     | no release PR and no in-flight train                                  |
| `waiting`                | held for metadata refresh, cadence, a fresh-tag dispatch, or another  |
|                          | precondition                                                          |
| `releasable`             | the release PR is eligible; the merge waits on merge authority        |
| `released`               | the train confirmed and un-drafted the version                        |
| `gate_red`               | Master Gate is red at HEAD, or a required PR check is red             |
| `qualify_red`            | qualification failed against the published core                       |
| `exercise_red`           | the Linux or macOS exercise leg failed                                |
| `core_lag`               | no complete published core contains the source pin yet; the steward   |
|                          | dispatches at most one core cut per UTC day, only with merge          |
|                          | authority on                                                          |
| `core_cut_red`           | the newest completed merge-capable sase-core cut failed (push and     |
|                          | heal runs never merge the release PR, so they are not cuts)           |
| `core_ci_red`            | the core side is red                                                  |
| `core_incompatible`      | the published core does not satisfy the dependency contract           |
| `install_broken`         | the family install canary is red (never blocks a qualified candidate) |
| `publish_partial`        | some sealed files are already on PyPI; resume finishes the rest       |
| `publish_conflict`       | PyPI holds files the manifest did not seal; a human untangles it      |
| `dependency_unpublished` | a required file is missing from PyPI                                  |
| `vetoed`                 | a human veto stands against the candidate                             |
| `ambiguous_trains`       | more than one in-flight train; a human picks one                      |
| `watcher_broken`         | facts, policy, or execution failed; the remedy names the fix          |

A blocked state names its typed reason and its owner action in the mirrored issue: rerun
the named check, cut the named core, resume the named tag with
`release.yml -f mode=resume`, or yank and fix forward per
[release safety](release-safety.md). The steward never merges when
`RELEASE_STEWARD_MERGE_ENABLED` is anything but the literal `true`: a releasable release
PR is then reported with its merge action suppressed until a human flips the switch.
ci_watch never merges a `sase` release PR; the steward is the single decider.

The release-PR merge gate comes from the versioned N1 inventory
(`.github/release-qualification.json`, `merge_gate.required_checks`), read from the
steward's own master checkout — never from branch protection, whose absence is simply
not a source. Master Gate is judged on its own jobs (every job `success`, with skipped,
cancelled and missing jobs red), not on the PR's check list. The steward asks for a
metadata refresh only for a stale PR head or a changed source pin, while the PR's exact
core pin is checked against core-ensure's pick. The release-metadata sync also
regenerates the docs release line. A fresh tag with an unsealed draft is its own train
fact: newer than the newest confirmed release, with a peeled SHA equal to the merged
release PR's head, backed by a draft release, and with no `sase` file on PyPI for that
version. The steward dispatches `release.yml mode=release` exactly once at the fresh
tag, suppressed while a matching run is in flight. A sealed, publishable generation with
no PyPI files resumes with `mode=resume` instead: a second `mode=release` run would hit
the stash refusal. If a matching run completed without stashing a manifest, the workflow
is broken at that tag: the version is burned through the abandonment path (observation
plus the `[ABANDONED]` draft-title prefix), never with PyPI files present, and the next
release comes from release-please.

The steward's own rule still allows one release merge per UTC day, after the daily core
cut, and a burned candidate frees the slot. That rule has no effect while its merge
switch is off; the [weekly pace](#cut-a-release) applies. Actions and escalation run on
the schedule; only merges wait on the authority switch.

## Release evidence and metrics

`tools/release_metrics` reports read-only release history over a default 28-day window.
Each metric includes its numerator, denominator, and window; empty samples appear as
`n/a (0 of 0)`. Blocking checks come from `.github/release-qualification.json`, the same
inventory used by release qualification.

```bash
.venv/bin/python tools/release_metrics
.venv/bin/python tools/release_metrics --window 28 --json
.venv/bin/python tools/release_metrics green <full-commit-sha>
```

The `green` subcommand emits JSON for one exact SHA, including `release_green`, the
Master gate and Full CI evidence, blocking-job evidence, and missing evidence. Inspect
the JSON verdict: a successfully generated report exits `0` even when its verdict is
false. This inspection does not publish or promote a candidate.

### Waiting for one commit

`release_green` needs a successful Master Gate run, a successful Full CI run, and every
blocking check in the inventory, all for the same SHA. The release exercise is one of
those checks and comes from `release.yml`, so a green Full CI alone leaves
`release_green` false. Two other questions have their own answers: `ci_watch` asks
whether _some_ recent Full CI run is green, and a sealed candidate is judged by
[Qualify](#qualify) against the published core.

A manual Full CI run counts exactly like a scheduled one for the commit it tested, so
there is no need to wait for the next scheduled run. To wait for one commit:

1. Pin the full SHA once and keep it, however far master moves:

   ```bash
   sha="$(git rev-parse origin/master)"
   gh run list --repo sase-org/sase --workflow full.yml --limit 100 \
     --json databaseId,event,headSha,status,conclusion,url \
     --jq ".[] | select(.headSha == \"$sha\")"
   ```

   If a run for it succeeded, go to step 4. If one is queued or in progress, set
   `run_id` to it and go to step 3.

2. Otherwise dispatch one on a branch or tag that points at the pin. GitHub tests the
   commit the ref names when it receives the request, so check the ref first:

   ```bash
   ref=master
   test "$(gh api "repos/sase-org/sase/commits/$ref" --jq .sha)" = "$sha" &&
     run_id="$(gh api --method POST -H 'X-GitHub-Api-Version: 2026-03-10' \
       repos/sase-org/sase/actions/workflows/full.yml/dispatches \
       -f ref="$ref" --jq .workflow_run_id)"
   ```

   If master has moved, use a stable ref that still points at the pin. If none exists,
   ask a maintainer or the authorized host to create one. Never move a release tag, and
   never switch to the new tip.

3. Confirm the run is the one you meant, then wait for it through `/sase_monitor`:

   ```bash
   gh api "repos/sase-org/sase/actions/runs/$run_id" \
     --jq '[.path, .event, .head_sha, .status, .conclusion, .html_url] | @tsv'
   gh run watch "$run_id" --repo sase-org/sase --exit-status
   ```

   The path must be `.github/workflows/full.yml` and `head_sha` must equal the pin,
   before and after the wait. Full CI runs one at a time and keeps only the newest
   queued run, so a later one can replace yours while it waits. If yours was cancelled,
   start again from step 1 with the same SHA.

4. Read the verdict and the jobs behind it:

   ```bash
   .venv/bin/python tools/release_metrics green "$sha"
   gh run view "$run_id" --repo sase-org/sase --json conclusion,jobs \
     --jq '.conclusion, (.jobs[] | [.conclusion, .name] | @tsv)'
   ```

   Read the JSON, not the exit code. `evidence.full_ci` lists the green Full CI runs for
   the SHA, and `missing` names what `release_green` still lacks.

If a `test (3.x)` job is red, its log names the failing shard and tests. Do not rerun
only the failed jobs: the merge needs every shard from one attempt, so dispatch a fresh
run for the same SHA.

### Daily metrics block

The steward's report carries a fresh metrics block once a day: the 09:00 UTC ticks run
`tools/release_metrics` and append its Markdown under a `Release metrics` heading in the
same step summary. The block is informational only; it never gates the train.

## Related

- [Release safety and recovery](release-safety.md) — broken releases and installation
  checks.
- [Rust backend](rust-backend.md) — the core dependency and source pin.
