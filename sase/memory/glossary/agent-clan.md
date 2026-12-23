---
keyword: Agent Clan
---

An agent clan is a named, rootless container for related agents whose members may run in
parallel or in clan waves derived from their `%wait` edges ([[glossary:clan-wave]]).
Every member is named inside the clan's hood (`<clan>.<suffix>`) and declares
`%clan:<clan>`; the clan name is reserved and is never itself an agent.

An agent clan node's status aggregates its member agent nodes, except that a clan with
exactly one stopped member and no other input request shows exactly that node's status —
its label, styling, and row overlays — even while others run or have failed. A lone
running member (`STARTING` included) sets the status the same way, `FINALIZING`
included, only when no member needs input or has failed.
