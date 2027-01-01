---
title: Launching tale plans
description:
  How `sase bead work` starts the coder of a tale plan on the tale's task bead.
---

# Launching tale plans

`sase bead work <tale>` starts one coder for a tale on the task bead in its `bead:`
field. Use it when the plan is approved but its coder failed, was stopped, or never
started, or when it finished and the task is still open. The coder gets the same prompt
as from `sase plan approve`: it owns the bead, uses the plan's model and accepted
answers, and joins the planner's session if that still works. If an agent worked on the
task before, the prompt names it and asks the new coder to check what has landed.

```bash
sase bead work plan:202612/my_tale.md --dry-run   # Check and show the prompt
sase bead work plan:202612/my_tale.md             # Show a summary, ask, and launch
```

## Naming the plan

Name the plan by its path, its `plan:202612/x.md` reference (with or without `plan:`),
or its file name `x.md`. A reference works from any directory. If a name matches more
than one plan, the command lists them and launches nothing. A name without `.md` that is
no file stays a bead ID.

When a task has an approved tale, `sase bead work <task-id>` still starts a fresh task
worker, but its summary and dry run name the command that implements the plan instead.

## Tales that nobody approved yet

Such a tale is approved by the launch, with the default answer of each
[plan decision](plan-format.md#plan-decisions). The summary says so and lists the
answers. This commits and pushes the plan to the archive, so `--no-push` is refused. To
choose other answers, use `sase plan approve <plan> --decide ID=VALUE`.

## Checks before a launch

The command checks the following in this order, before it writes anything. A dry run
does the same. Each refusal names the command to use instead, if there is one.

| Situation                                                                                   | Result                                  |
| ------------------------------------------------------------------------------------------- | --------------------------------------- |
| The plan still waits for your approval                                                      | Refused: use `sase plan approve <name>` |
| The plan names no bead, or one of a phase or an epic                                        | Refused: use `sase plan approve <file>` |
| The bead is missing, or its store cannot be read                                            | Refused                                 |
| The bead is closed                                                                          | Refused, with the reason it was closed  |
| The bead is a requested standing run                                                        | Refused: use `sase bead work <run-id>`  |
| Another bead blocks the task                                                                | Refused with exit code 2                |
| It is unclear whether a live agent works on the task                                        | Refused                                 |
| An agent runs, waits, or is queued for the task                                             | No launch. Names the agent and exits 0  |
| The [takeover rule](bead-lifecycles.md#taking-over-another-agents-bead) protects its holder | Refused                                 |
| The plan was rejected, canceled, or sent back                                               | Refused                                 |
| Nothing on this machine or in the archive shows its approval                                | Refused, if it is an archived copy      |

An agent counts by the bead that it was launched for, whatever its name. After you
confirm, the command checks everything again, and it checks the task once more before
each attempt to start the coder. If something changed, it launches nothing.

## Options and JSON output

`--wait`, `--dry-run`, `--json`, `--yes`, and `--yes-to-all` work as for other targets.
`--yes` and `--yes-to-all` mean the same here, because no earlier agent is removed.
`--capacity`, `--weight`, `--parent`, `--artifacts-dir`, and `--cl-name` are refused. A
running agent can only use `--dry-run`.

With `--json`, the object has `ok`, `mode` (`"plan_file"`), `tier` (`"tale"`),
`dry_run`, `task_id`, `plan`, `project`, `agent_name`, `workspace_num`, `launched`, and
`launch_state`: `launched`, `already_running`, `dry_run`, or `declined`. An error has
`ok: false` and `error`, and `resume_command` if you can just try again.

## If the launch fails

If no coder could be started, the command says why, exits 1, and prints the command that
tries again. An approval that it made before that is kept, so the next launch only
starts the coder.

## Related

- [Starting bead work](bead-work.md)
- [Plan commands](plan-cli.md)
- [CLI workflows](cli-workflows.md)
