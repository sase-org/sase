---
keyword: One Telegram Bot Per Machine
aliases: [one-telegram-bot-per-machine, telegram.group, telegram group]
summary:
  Each machine runs its own Telegram bot in one shared private group, and every bot
  applies the same rules so that exactly one machine acts on a message.
metadata:
  status: superseded-in-part
  superseded_by: decisions/all-tag-read-only-commands
  decided: 2026-12-27
---

[[decisions:all-tag-read-only-commands]] supersedes only the rule limiting `@all` to
`/list` and `/usage`.

**Claim.** Each machine runs all of `sase-telegram` with a bot of its own, and all the
bots sit in one private group with the owner. Every bot sees every message, so each
machine applies the same ordered rules and exactly one acts: the bot that was tapped or
replied to, then the machine named by a leading `@<machine>` tag, then the default
machine. `@all` reaches every machine, for `/list` and `/usage` only. Only the owner's
messages and taps count. A machine without `telegram.group`, or not listed in it, keeps
its private chat. A broken section or another machine's token stops Telegram on that
machine and never falls back to the private chat.

**Why.** Telegram lets only one process read a bot, so three machines cannot share one.
A bot per machine also shows where a message came from without a label, and each machine
keeps working when another is down. The machines need no channel between them, because
the rules are a pure function of the message and the shared config. Rejected
alternatives: one bot on athena that forwards to the others over the machine link, which
makes every machine depend on athena and on a link that can expire; a "current machine"
mode, where a forgotten switch runs work in the wrong place; and a private chat per
machine, which was the fallback if bots could not see replies to each other. The rules
belong to this one transport, so they live in the plugin and not in `sase-core`
([[decisions/rust-core-required]]).

**Cost.** Every machine needs its own bot and token, with privacy mode off, and the same
machine list. Lists that differ can make two machines act, or none. Topics must stay
off, because a thread ID without its original marks a reply to another bot. Telegram's
limit of 20 messages a minute in a group holds for each bot. A message to a sleeping
machine waits up to 24 hours, so a late launch asks first.

**Reopens when.** Telegram lets several processes read one bot, or stops showing a bot
the replies and messages these rules need. It also reopens if a second person has to use
the group, or if another chat transport needs the same rules. In that case they move to
`sase-core`.

**Evidence.** Plan `plan:202612/telegram_every_machine.md` and research
`research:202612/one_telegram_bot_per_machine/one_telegram_bot_per_machine__final.md`.
