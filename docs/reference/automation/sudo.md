---
title: "Sudo requests"
description:
  "Request, review, and recover privileged commands run on behalf of SASE agents."
---

# Sudo Requests

SASE sudo requests let an agent ask for reviewed privileged execution without ever
asking for, receiving, logging, or proxying a password. The agent submits a typed batch
of exact argv commands, SASE creates a durable `sudo` gate, and a human reviews the
request before authenticating in a real terminal with the host's normal PAM prompt.

## Overview

A sudo request moves through four steps:

1. An agent finishes all non-root preparation, then pipes one JSON request to
   `sase sudo request`. SASE validates it, snapshots the SHA-256 of every executable on
   the host that will run the commands, seals the reviewed command manifest, and creates
   a `sudo` gate backed by a
   [gate turn](notification-gates.md#gate-turns-and-continuation). The turn shows the
   `SUDO` status. With
   [staged handoffs](../agents/agent-sessions.md#handoff-completion), the command
   returns `Staged` and the root agent finishes through `/sase_final` before gate
   publication.
2. A reviewer opens the request in sase's TUI, checks the commands, and chooses which
   ones to run.
3. `sase sudo answer` authenticates through the real `sudo` prompt in a terminal. The
   dedicated `sase_sudo_runner` executes the selected commands and returns a ledger.
4. The gate settles as `SUDOED` (approved) or `DENIED`. After an approval, the request's
   `next.prompt` launches a successor in the same agent session that receives the
   ledger. A denial never launches a follow-up.

Agents learn this contract from the generated `/sase_sudo` skill.

## Enable The Workflow

Sudo requests are always available: every `sase sudo` subcommand works without any
opt-in step. When you approve from sase's TUI, its terminal handoff runs
`sase sudo answer` directly on the reviewing machine.

Approval needs the `sase_sudo_runner` entry point that ships with SASE's Rust core
package. SASE looks for it next to the running Python interpreter first, then on `PATH`.

## Agent Contract

Agents must do all non-root preparation first, then batch the root work into one
`sase sudo request` JSON object on stdin. Each command needs a stable `id`, an exact
`argv` array whose executable is an absolute path on the execution host, and a short
`why` that explains why root is needed. SASE snapshots and guards that executable on the
host that will run it, so a remote request may name binaries that exist only on the
target. For local requests, this ownership- and directory-aware guard is what keeps the
command hash-bound from review to execution. The generated gate title elides the left
side of over-long executable paths, keeping the basename and command count.

| Field                  | Default           | Meaning                                                                |
| ---------------------- | ----------------- | ---------------------------------------------------------------------- |
| `reason`               | required          | Why the batch needs root. Reviewers see it as untrusted agent text.    |
| `commands`             | required          | Non-empty array of commands, run in the listed order.                  |
| `run_as`               | `root`            | Target user.                                                           |
| `cwd`                  | current directory | Existing absolute working directory for the commands.                  |
| `env`                  | `{}`              | Reviewed string environment variables.                                 |
| `machine`              | this host         | Enrolled machine alias or SSH target; see [Remote Flow](#remote-flow). |
| `stop_on_failure`      | `true`            | Skip the remaining commands after one fails.                           |
| `output_to_agent`      | `tail`            | Command output passed to the successor: `none`, `tail`, or `full`.     |
| `gate_timeout_seconds` | `86400`           | Review window in whole seconds (at most one day).                      |
| `timeout_seconds`      | none              | Default per-command timeout.                                           |
| `next.prompt`          | none              | Prompt for the successor that receives the ledger after approval.      |

The working directory must be an existing absolute directory when the request is
created. At execution time, the runner changes the sudo child process into that
directory before invoking `/usr/bin/sudo`; it does not pass sudo's `-D` or `--chdir`
option. The directory must be accessible on the execution host to the user who is
authenticating. Normally the approved command inherits that directory, but sudoers
`CWD`/`runcwd` policy remains authoritative. SASE does not fall back to the runner's
directory or use root privileges to enter root-only directories.

The review window defaults to one day. A request nobody answers within
`gate_timeout_seconds` settles as timed out and launches no follow-up, so the agent
session ends. Set a shorter `gate_timeout_seconds` only when the commands become unsafe
to run later.

Each command accepts `id`, `argv`, `why`, and an optional `timeout_seconds` (at most one
day). Command IDs are 1–64 letters, digits, `.`, `_`, or `-`, start with a letter or
digit, and must be unique within the request. Omitting `machine`, or setting it to `""`
or `"local"`, targets the current host.

Agents must not run raw `sudo`, `doas`, `pkexec`, `su`, askpass helpers, shells, or
interactive root programs. Request validation enforces that boundary and rejects:

- nested privilege tools: `sudo`, `sudoedit`, `su`, `doas`, `pkexec`, and `run0`;
- shells and interactive programs (`sh`, `bash`, `dash`, `zsh`, `fish`, `ssh`, `vi`,
  `vim`, `nano`, `less`, `more`, `top`, and `htop`), plus any command with a bare `-c`
  argument;
- executables that are relative, missing, not a regular file, or modifiable or
  replaceable by the requesting user on the execution host (writable, owned by that
  user, or reached through a directory that user can write or owns; sticky directories
  are exempt for entries that user does not own);
- credential-shaped data: argv or environment values containing `password=`, `passwd=`,
  `passphrase=`, `secret=`, or `token=`, and environment keys containing those words;
- loader and askpass variables: `LD_*`, `DYLD_*`, `PYTHONPATH`, `PYTHONINSPECT`,
  `SUDO_ASKPASS`, and `SSH_ASKPASS`.

If output may be secret-adjacent, set `"output_to_agent": "none"` so the follow-up
prompt receives only the execution outcome.

The successor and the durable `response.json` receive a settlement-fitted ledger.
`output_to_agent: "full"` still shares one gate-input budget of about 64 KiB across
every selected command. When the combined tails would overflow that budget, SASE keeps
small outputs whole, trims the largest tails from the front with max-min water-filling,
and prefixes each trimmed tail with
`[sase sudo: <N> earlier bytes omitted to fit the settlement budget]`. Full streamed
output remains in the finalize proc log.

Example:

```json
{
  "reason": "Install the reviewed sysctl policy file and apply it now.",
  "cwd": "/",
  "commands": [
    {
      "id": "install-policy",
      "argv": [
        "/usr/bin/install",
        "-o",
        "root",
        "-g",
        "root",
        "-m",
        "0644",
        "/tmp/sase-ptrace-scope.conf",
        "/etc/sysctl.d/99-sase-ptrace-scope.conf"
      ],
      "why": "Persist the reviewed ptrace policy as a root-owned sysctl drop-in."
    },
    {
      "id": "apply-policy",
      "argv": ["/usr/sbin/sysctl", "-p", "/etc/sysctl.d/99-sase-ptrace-scope.conf"],
      "why": "Apply the reviewed ptrace policy immediately."
    }
  ],
  "next": {
    "prompt": "Verify the sudo ledger, then check sysctl kernel.yama.ptrace_scope."
  }
}
```

`sase sudo request` prints a JSON gate descriptor. Inside an agent, it then hands the
turn to the gate turn, so run it in the foreground and treat the descriptor as the only
proof that the gate exists. Use `-o/--origin-agent` to attribute a request created
outside an agent.

## Review UX

In sase's TUI, a pending request appears on the Agents tab as a gate-turn row with the
`SUDO` status and in the notification inbox as a sudo request. Its notification carries
the `sudo` and `gate` tags and no declared panel, so it lands in a `sudo` tag tab rather
than `Gates`. Selecting the notification opens the **Sudo Request** review modal:

- **Context** lists the agent's reason, the target host, run-as user, working directory,
  environment policy, requester, project, expiry, and risk badges. The reason is treated
  as untrusted text.
- **Commands** is a checklist of every reviewed command, all selected by default.
  Approval runs only the selected commands, in their reviewed order.
- **Details** (`v`) shows each command's argv and executable SHA-256, the reviewed
  environment, timeout, stop and output policies, and the manifest SHA-256.
- **Denial Feedback** holds an optional note for the requesting agent.

| Key                 | Action                                                                                |
| ------------------- | ------------------------------------------------------------------------------------- |
| `Space`             | Toggle the focused command                                                            |
| `v`                 | Show or hide details                                                                  |
| `y`                 | Pick a full command to [copy](../tui/notifications-modal.md#copy-keys-on-other-gates) |
| `Enter`             | **Authenticate & run** the selected commands                                          |
| `d`                 | Deny, sending the feedback note                                                       |
| `Ctrl+D` / `Ctrl+U` | Scroll half a page                                                                    |
| `g` / `G`           | Jump to the top / bottom                                                              |
| `q` / `Esc`         | Close without answering                                                               |

Inside this modal `d` denies the request. To open [Gate Debug](gate-debug.md), press `d`
on the notification row instead.

The approve action is **Authenticate & run**. It suspends sase's TUI, prints a banner
naming the request and the selected command IDs, and runs
`sase sudo answer <id> --run --json` (with one `--command` per selected ID) attached to
the controlling terminal. The terminal is held only for authentication by default; the
reviewed commands then run in a supervised background proc and the gate settles when
that proc validates the ledger. The only credential prompt is the real prompt printed by
`/usr/bin/sudo` or by the target host over SSH. If the installed runner or remote target
cannot detach yet, approval falls back to the foreground path with a warning. When the
handoff returns, sase's TUI shows whether execution started, completed synchronously, a
selected command failed, authentication failed, cancelled, timed out, another sudo
handoff is active, or no trusted terminal was available. Deny runs through the normal
gate path and needs no terminal because it runs no privileged command.

Only `sase sudo answer` can approve a sudo gate. Every other answer path, including
`sase gate answer`, mobile, Telegram, fleet bridges, and detached procs, is refused and
leaves the gate pending. Those surfaces can still display or deny the request, and
`sase gate show` points at `sase sudo answer <id>`.

## Terminal Commands

See the generated [`sase sudo`](../cli/sudo.md) page for flags and subcommands. Bare
`sase sudo` defaults to `sase sudo list`.

`ID` is a sudo gate ID such as `sudo-<uuid>` or a gate-turn reference. `--run` and
`--approve` both authenticate and run. Approval detaches by default after the
authentication phase; use `--no-detach` to keep command execution in the foreground.
`--detach` is accepted as an explicit spelling of the default. `--command` is repeatable
and selects a subset of the reviewed commands; without it, every command runs. Without
`--run`, `--approve`, or `--deny`, an interactive terminal asks
`Approve sudo request? [y/N]`. A non-interactive call must choose explicitly, and
approval always requires a controlling terminal.

With `--json`, a failed answer prints `status: "pending"` plus an `outcome` of
`authentication_failed`, `cancellation`, `timeout`, `lock_contention`, `missing_tty`, or
`runner_error`. It exits `2` for the first five outcomes and `1` for `runner_error`.
Successful answer JSON may include the additive `settlement` field with `settled`,
`deferred`, or `absent` when SASE settles the shell after recording the answer.

Only one sudo authentication handoff runs at a time on a host. A second attempt fails
immediately and names the request, user, and process that hold the lease. The runner
receives the sealed manifest in a private temporary file together with its expected
hash. In detached mode, the same timeout bounds the finalize proc that supervises
completion. Its overall timeout is the sum of the selected commands' timeouts (300
seconds for each command without one) plus 30 seconds.

SASE accepts the runner's ledger only when it matches the reviewed manifest hash and
contains exactly one entry per selected command. Credential-shaped keys anywhere in the
ledger, and credential-shaped values outside free-text command output and the runner
diagnostic, are refused. In those two text fields, SASE replaces each matching value
with `[REDACTED]` before fitting and storing the ledger, so output does not leave the
gate pending after commands have run.

A command that fails after authentication does not keep the gate pending. The gate still
settles as approved, the ledger records each command's status, and sase's TUI warns that
a selected command failed. With `stop_on_failure`, the remaining commands do not run.
The successor reads the sanitized ledger and decides what to do next.

## Remote Flow

For a machine-targeted request, set `machine` to an enrolled alias or an SSH target. An
enrolled alias resolves to its recorded SSH handoff target, which defaults to the alias
itself (`sase machine show ALIAS` prints it). Any other value must be a valid SSH
destination and is shown to the reviewer as an unenrolled host.

The target must be reachable over SSH, with a sase that advertises the
`executable_snapshot` capability, when the request is created. Request-time snapshot SSH
uses `BatchMode` and does not attach a TTY. If the target is offline or its sase is too
old to snapshot, `sase sudo request` fails with `remote_snapshot_unavailable`.

Review still happens on the controller. On approval, the controller:

1. re-snapshots the selected executables on the target and compares them with the hashes
   captured at request time; a mismatch or target-side snapshot error leaves the gate
   pending;
2. checks that `ssh <target>` running `sase sudo exec --contract` through the account's
   noninteractive login shell reports a compatible contract;
3. stages the sealed manifest in a private temporary file under the target's `/tmp`;
4. runs `ssh -t <target>` attached to the reviewer's `/dev/tty` with
   `sase sudo exec --detach ...` through that same login shell, so the target's own
   runner prompts for authentication on the controlling terminal even when parent
   `--json` stdout is a pipe, then starts a remote detached executor;
5. starts a local finalize proc that polls the target's JSON ledger, validates it, and
   removes the staged files after settlement.

Target-side SASE invocations — the contract probe and both synchronous and detached
`sase sudo exec` — run through the account's noninteractive login shell so tools
installed under login-profile paths such as `~/.local/bin` can be found, matching the
remote screenshot contract. Manifest staging, ledger and log reads, liveness probes,
stop signaling, and cleanup stay direct, minimal remote commands. The target needs
`sase` available in that login environment and its own `sase_sudo_runner`. The PAM
conversation stays on the reviewer's `/dev/tty` between the reviewer and the target
machine, so ACE or `--json` stdout pipes cannot swallow it. The fleet gateway never
carries that conversation.

The local gate settles from the returned ledger. If the target is unreachable, has no
compatible `sase sudo exec`, lacks a TTY, or produces no ledger, the gate remains
pending and can be retried.

If the target does not advertise detached sudo execution yet, approval falls back to the
older foreground SSH path and keeps the terminal attached until the remote ledger is
available.

Remote gates created before target-side snapshots existed have no `snapshot` marker and
skip approval-time re-verification: their stored hashes were taken on the controller.

### macOS targets and Full Disk Access

On macOS, a reviewed command can run as root and still fail with
`Operation not permitted`. That is a TCC Full Disk Access denial, not SIP and not a sase
fault. SSH sessions need System Settings → General → Sharing → Remote Login ⓘ → "Allow
full disk access for remote users". The unified log signature looks like
`System Policy: ... deny(1) file-write-create`.

SASE probes Full Disk Access by reading
`/Library/Application Support/com.apple.TCC/TCC.db`. When that probe is denied, the
request preview, review modal, and approval stderr warn before the reviewer
authenticates. After a failed command whose output contains `Operation not permitted`,
the successor ledger result includes an additive `hints` entry that names the failed
command IDs and tells the agent to ask Bryan rather than work around the denial.

A pre-flight check from any SSH session:

```bash
ssh -o BatchMode=yes <host> head -c1 '/Library/Application Support/com.apple.TCC/TCC.db'
```

`Operation not permitted` means Full Disk Access is missing.

## Policy Rationale

The sudo request flow replaces standing passwordless sudo with an explicit review and
authentication boundary. SASE records the request, selected command IDs, manifest hash,
bounded command output, and runner ledger. It never records the password, password
length, password digest, PAM transcript, attempt count, or any derived credential
material.

Commands are hash-bound from review to execution on the host that runs them. At request
time, SASE snapshots each argv0 on that host (locally, or over SSH with
`sase sudo exec --snapshot`). For local requests, the ownership- and directory-aware
executable guard is what keeps that hash binding from review to execution: it rejects an
argv[0] the requesting user could modify or replace. Staging and creation re-hash local
executables and compare; for remote requests they accept the declared 64-hex hashes
without touching the local filesystem or making an SSH call. Approval re-snapshots
remote executables on the target and compares them with the reviewed hashes before
staging a manifest. The sudo runner then verifies the sealed manifest hash before
running anything. After a batch settles, the runner invalidates the sudo timestamp so
approval does not create reusable ambient privilege.

## Recovery

A pending sudo gate can be inspected with:

```bash
sase sudo list
sase sudo show <id>
```

If a detached finalize proc fails after the runner has already written a ledger, SASE
publishes one `ViewErrorReport` notification for that gate. The note says whether the
commands already ran and how to recover. Once the answer is recorded, contention with a
concurrent gate settler is waited out and, if it persists, deferred to gate reclaim
rather than reported as a failure. If another post-answer failure still needs a
notification, it points to resuming the answered shell handoff and never to rerunning
the commands. Repeated failures update the same row; a later successful approval or
denial dismisses it.

If approval fails because authentication was cancelled, a password attempt failed, a
timeout occurred, no TTY was available, another handoff held the lease, or the runner
could not be found, the gate remains pending. Re-run:

```bash
sase sudo answer <id> --run
```

Use `--no-detach` as well if you need the approving terminal to stay attached until the
reviewed commands finish.

If a ledger shows sudo rejected `-D` or `--chdir`, the host ran an old sudo runner. The
reviewed command never reached the package manager or other target executable. Changing
or omitting `cwd` in a new request does not repair that old runner, because request
normalization always supplies a cwd and the old runner always translated it to sudo
`-D`. After installing a fixed runner, create a new reviewed sudo request for any
already-settled failed approval instead of trying to reuse the old gate.

Every approval runs the full selected command set again. If a run was interrupted
partway, for example by the runner timeout, no ledger is recorded and some commands may
already have taken effect. Check the host, then select only the commands that still need
to run:

```bash
sase sudo answer <id> --run --command apply-policy
```

`--resume` and `--restart` are accepted for parity with `sase gate answer`, but they do
not make the runner skip commands that already ran.

During host policy changes, keep an already-authenticated root escape hatch open until
the reviewed change has been applied and verified. If a lockout risk appears, use that
terminal to restore the last known-good sudoers or sysctl state, then leave the sudo
gate pending with an evidence note rather than bypassing the reviewed flow silently.

## Related

- [Command-backed interaction gates](notification-gates.md)
- [`sase sudo`](../cli/sudo.md)
- [Automation](index.md)

## `sase sudo`

`sase sudo` creates typed sudo request gates and answers them from a controlling
terminal through SASE's dedicated sudo runner; see [Sudo Requests](). With no
subcommand, `sase sudo` defaults to `sase sudo list`.

<a id="cli-options-42"></a> Moved to [sase sudo](sudo.md#sase-sudo).

<a id="command-behavior-27"></a> Moved to [Sudo Requests](sudo.md#command-behavior-27).

## Command behavior {#command-behavior-27}

`--run` and `--approve` both authenticate and run the reviewed commands; `-c/--command`
limits the run to selected reviewed command ids. Without `--run`, `--approve`, or
`--deny`, an interactive terminal asks `Approve sudo request? [y/N]`, and a
non-interactive caller gets a `tty_required` error. Approval always needs a controlling
terminal, so the gate stays pending when none is available; denial runs no privileged
command and works headlessly. For a machine-targeted request, approval runs the target's
`sase sudo exec` over `ssh -t`. `-r/--resume` and `-R/--restart` are accepted for parity
with `sase gate answer`, but both currently rerun the full selected command set; neither
skips commands that already completed. To avoid repeating one, explicitly select only
the remaining command ids with `-c/--command`. The hidden `sase sudo exec` subcommand is
the target-side runner entrypoint.
