---
keyword: Usage Pacing Lets Smaller Tasks Borrow a Large Model
aliases:
  - usage pacing
summary:
  With pacing enabled, spare weekly allowance lets @medium and @small borrow an @large
  entry at its configured effort when the agent starts.
metadata:
  status: accepted
  decided: 2026-12-27
---

**Claim.** With usage pacing enabled, `@medium` can borrow an `@large` entry when its
provider is on pace or ahead of its weekly target. `@small` needs at least ten points to
spare. Both keep the entry's `@large` effort unless the caller specifies one. `@xsmall`
keeps its fast models. The runner chooses at start. The shipped aliases still follow
[[decisions:size-alias-effort-ladder]].

**Why.** Restricting each size to its own pool can leave a preferred model's allowance
unused at reset while smaller tasks run on less capable models. Requiring more room for
smaller tasks gives larger work first claim. A recent burst can skew a forecast of when
the allowance will run out. Comparing the balance with an even pace needs only the
current reading and reset time. Choosing after the queue wait also avoids rewriting
aliases or leaving a temporary override in place after the balance changes.

**Cost.** The same size can run different models an hour apart. A borrowed model can
take longer and consume allowance that larger work needs later. Concurrent launches can
see the same balance before any of their usage appears. The saved launch reason explains
the choice, and a concrete pin keeps a size predictable.

**Reopens when.** Borrowing repeatedly leaves large work without its preferred provider
before reset, or the extra latency on smaller tasks outweighs the gain in quality.
