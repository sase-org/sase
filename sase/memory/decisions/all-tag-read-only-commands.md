---
keyword: The @all Tag Takes Read-Only Commands
aliases:
  - all-tag-read-only-commands
summary: >-
  Telegram's @all tag lets the owner compare machines with explicitly listed read-only
  commands.
metadata:
  status: accepted
  decided: "2026-12-30"
---

**Claim.** Each machine answers `@all` only for built-in commands explicitly listed as
read-only. Today these are `/capacity`, `/list` and `/usage`. The default machine alone
refuses other `@all` requests. The owner and reply rules in
[[decisions:one-telegram-bot-per-machine]] still apply.

**Why.** The owner uses `@all` to compare machines. A read-only request is safe to run
everywhere, even when it arrives late. Freezing the list at two commands would require a
new record for each addition. Allowing every command would let one message kill agents
or update software on every machine.

**Cost.** Each new command needs a review to decide whether it only reads. An offline
machine is silently absent from the answers.

**Reopens when.** The owner needs one command to change something on every machine at
once.

**Evidence.** Plan `plan:202612/telegram_capacity_command.md`.
