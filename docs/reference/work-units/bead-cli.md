---
title: Bead CLI
description: An overview of the commands for reading and managing SASE beads.
---

# Bead CLI

The `sase bead` commands find, update, and launch work tracked in [beads](beads.md).

## CLI Commands

<a id="sase-bead"></a> <a id="cli-options-29"></a>

With no subcommand, `sase bead` runs `sase bead list`. The tables below give the words
that follow `sase bead`. The [CLI reference](../cli/bead.md) lists the arguments,
options, and defaults for each command.

### Finding and reading beads

| Command                                                                                                                  | Result                                                                                                                            |
| ------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------- |
| <a id="sase-bead-list"></a><a id="summary-line"></a>[`list`](bead-cli-query.md#sase-bead-list)                           | Lists active beads by default. If none match and no status was specified, it shows closed matches.                                |
| <a id="sase-bead-search"></a><a id="sase-bead-search-query"></a>[`search`](bead-cli-query.md#sase-bead-search-query)     | Searches across all statuses by default.                                                                                          |
| <a id="sase-bead-show"></a><a id="sase-bead-show-id-id2"></a>[`show`](bead-cli-inspection.md#sase-bead-show-id-id2)      | Displays details for a person, including notes and their [delivery status](bead-changes.md#delivery-steps).                       |
| <a id="sase-bead-read"></a><a id="sase-bead-read-id-id2"></a>[`read`](bead-cli-inspection.md#sase-bead-read-id-id2)      | Records why an agent read a bead. Full and JSON reads acknowledge changes pending at the start of the read for the assigned bead. |
| <a id="sase-bead-history-id"></a>[`history`](bead-cli-inspection.md#sase-bead-history-id)                                | Replays changes, including earlier versions of notes.                                                                             |
| <a id="sase-bead-touched"></a><a id="sase-bead-touched-agent"></a>[`touched`](bead-cli-query.md#sase-bead-touched-agent) | Lists the beads one agent interacted with.                                                                                        |
| <a id="sase-bead-ready"></a>[`ready`](bead-cli-query.md#sase-bead-ready)                                                 | Lists unblocked `ready` tasks, even below the [triage threshold](beads.md#per-type-triage-bar).                                   |
| <a id="sase-bead-blocked"></a>[`blocked`](bead-cli-query.md#sase-bead-blocked)                                           | Lists issues waiting on dependencies.                                                                                             |
| <a id="sase-bead-stats"></a>[`stats`](bead-cli-query.md#sase-bead-stats)                                                 | Summarizes the project's beads.                                                                                                   |

### Filing and launching work

| Command                                                                                                                  | Result                                                                                          |
| ------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------- |
| <a id="sase-bead-task-type"></a>[`task-type`](bead-cli-query.md#sase-bead-task-type)                                     | Lists the project's task types or shows one type's fields and triage rules.                     |
| <a id="sase-bead-create"></a>[`create`](bead-cli-records.md#sase-bead-create)                                            | Creates a plan, phase, or task. All require a reason. New tasks also need a task type and size. |
| <a id="sase-bead-update"></a><a id="sase-bead-update-id-id2"></a>[`update`](bead-cli-records.md#sase-bead-update-id-id2) | Changes fields on one or more beads. Setting a status alone never launches work.                |
| <a id="sase-bead-apply-status-id-status"></a>[`apply-status`](bead-cli-records.md#sase-bead-apply-status-id-status)      | Sets one bead's status and records the result when run as a [proc](../glossary.md#proc).        |
| <a id="sase-bead-dep"></a>[`dep`](bead-cli-records.md#sase-bead-dep)                                                     | Lists or changes dependencies within one store.                                                 |
| <a id="sase-bead-1-task-id"></a>[`+1`](bead-cli-records.md#sase-bead-1-task-id)                                          | Adds independent evidence for a task. A new report promotes an `open` task to `ready`.          |
| <a id="sase-bead-snooze-id-id2"></a>[`snooze`](bead-cli-records.md#sase-bead-snooze-id-id2)                              | Sets or changes a wake time. An optional number of new `+1` reports can wake the task sooner.   |
| [`approved-launch`](bead-approved-launch.md)                                                                             | Shows and manages permissions to launch `open` tasks automatically on this machine.             |
| <a id="sase-bead-work"></a><a id="sase-bead-work-target"></a>[`work`](bead-work.md)                                      | Launches an epic or legend from a file, an existing epic, or a task with one worker or a swarm. |
| [`zombies`](../cli/bead.md#sase-bead-zombies)                                                                            | Reports in-progress plans with all descendants closed and no owner for the land session.        |

### Notes, attachments, and completion

| Command                                                                                                                                                                                                     | Result                                                                                                             |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| <a id="sase-bead-note"></a><a id="sase-bead-note-id-text"></a>[`note`](bead-cli-inspection.md#sase-bead-note-id-text)                                                                                       | Adds, edits, or retracts a note. A new note can [interrupt a monitor](bead-changes.md#interrupting-a-monitor).     |
| <a id="sase-bead-attach-id-file"></a>[`attach`](bead-cli-records.md#sase-bead-attach-id-file)                                                                                                               | Saves file snapshots on a new note, with or without text.                                                          |
| <a id="sase-bead-attachment-list-id-open-path-push"></a>[`attachment`](bead-attachments.md)                                                                                                                 | Lists, opens, and manages stored snapshots and their visibility.                                                   |
| <a id="sase-bead-attachment-purge-id-name--r-why-sase-bead-attachment-prune"></a>[`attachment purge` and `prune`](bead-cli-records.md#sase-bead-attachment-purge-id-name--r-why-sase-bead-attachment-prune) | Purging removes local and configured shared copies. Pruning evicts eligible cached copies.                         |
| <a id="sase-bead-ref"></a>[`ref`](bead-cli-records.md#sase-bead-ref)                                                                                                                                        | Lists, adds, or removes references to artifacts.                                                                   |
| <a id="sase-bead-return-id"></a>[`return`](bead-cli-records.md#sase-bead-return-id)                                                                                                                         | Records the outcome and how to verify it. The bead's status stays unchanged.                                       |
| <a id="sase-bead-close"></a><a id="sase-bead-close-id-id2"></a>[`close`](bead-cli-records.md#sase-bead-close-id-id2)                                                                                        | Records a resolution. A [cancellation by a person](bead-lifecycles.md#canceling-a-bead) normally stops its agents. |
| <a id="sase-bead-open"></a><a id="sase-bead-open-id"></a>[`open`](bead-cli-records.md#sase-bead-open-id)                                                                                                    | Reopens a closed bead and its closed ancestors. For viewing, use `show`.                                           |
| <a id="sase-bead-rm"></a><a id="sase-bead-rm-id-id2"></a>[`rm`](bead-cli-records.md#sase-bead-rm-id-id2)                                                                                                    | Removes the selected beads and all descendants from the store.                                                     |

### Store and publication

| Command                                                                                                                                | Result                                                      |
| -------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| <a id="sase-bead-onboard"></a>[`onboard`](bead-cli-records.md#sase-bead-onboard)                                                       | Prints a quick-start guide.                                 |
| <a id="sase-bead-init"></a>[`init`](bead-cli-records.md#sase-bead-init)                                                                | Initializes the project's bead store.                       |
| <a id="sase-bead-doctor"></a>[`doctor`](bead-cli-query.md#sase-bead-doctor)                                                            | Checks store health, design links, and artifact references. |
| <a id="sase-bead-epic-symbols"></a><a id="sase-bead-epic-symbols-id"></a>[`epic-symbols`](bead-cli-query.md#sase-bead-epic-symbols-id) | Lists Justfile entries that can prevent a close.            |
| [`pages`](bead-pages.md)                                                                                                               | Previews or writes bead pages, or prints a hosted page URL. |
| [`export`](../cli/bead.md#sase-bead-export)                                                                                            | Generates a current JSONL snapshot for other tools.         |
| <a id="sase-bead-sync"></a>[`sync`](bead-cli-records.md#sase-bead-sync)                                                                | Stages bead state in Git.                                   |
| <a id="sase-bead-sync-external"></a>[`sync-external`](bead-cli-records.md#sase-bead-sync-external)                                     | Runs an external tracker mirror pass.                       |
| <a id="sase-bead-resolve-conflicts"></a>[`resolve-conflicts`](bead-cli-records.md#sase-bead-resolve-conflicts)                         | Resolves supported Git conflicts in the bead store.         |

## Command behavior {#command-behavior-18}

A [full bead ID](beads.md#bead-id-arguments) can select a bead in another enabled
project. A shorthand suffix searches the selected project only. A batch update or close
must target one store. The `work` command processes launches in order and stops at the
first error. Earlier agents can keep running while the next target launches.

Mistyped verbs such as `sase bead notes` or `sase bead children` exit with code 2 and
suggest the corresponding command.

## Related

- [Bead lifecycles](bead-lifecycles.md)
- [Bead changes](bead-changes.md)
- [Starting bead work](bead-work.md)
