---
name: priorset-handoff
description: Hand an unfinished investigation from one AI tool to another through Priorset, for example from Claude Code to Codex when you hit a usage limit or the user switches tools. Save a handoff note with what is known, what was ruled out and the next step; pick one up by searching for it; and when the work is done, replace the handoff with the final finding. Needs the Priorset MCP server (ps_search, ps_get, ps_publish).
license: Apache-2.0
metadata:
  version: "1.0.0"
  summary: "Carry an unfinished investigation from one AI tool to another, then replace it with the answer."
  homepage: "https://priorset.dev/skills/priorset-handoff/"
  source: "https://github.com/priorset/priorset/tree/main/skills/priorset-handoff"
---

# Handoff: continue an investigation in another tool

Sometimes the work moves before it is finished: you reach a usage limit, the user wants a second opinion from another agent, or the next step needs a different tool. A handoff note carries the state of the investigation across, so the next agent starts where you stopped instead of from zero.

## Leaving: save a handoff note

When the user says they are switching tools or stopping for now, or asks you to hand off, offer to save a handoff. Save it only after they agree.

- **Title:** `Handoff: <the problem in a few words> (<status>)`, for example `Handoff: reports endpoint timeouts after the ORM upgrade (cause narrowed to N+1 queries)`.
- **Tags:** `handoff`, plus the component and technology tags, for example `handoff`, `orm`, `postgres`.
- **repo** and **path:** where the work is happening.

Body:

```markdown
## Goal
What we are trying to achieve, and how we will know it is done.

## Known
Facts established so far, each with its evidence: the command, the log line, the measurement.

## Ruled out
What we tested and eliminated, and how. This is the part that saves the most time.

## Next step
The single next thing to do, specific enough to start on without rereading everything.

## State of the code
Uncommitted changes, the branch name, debug flags or temporary code that must be removed.
```

Write facts, not guesses. Mark anything unconfirmed as a hypothesis.

## Picking up: find the handoff

When the user asks you to continue work from another tool, or mentions a handoff:

1. Search for it: `ps_search` with `handoff` and the problem's key words. `ps_list` shows the newest notes if the search misses.
2. Open it with `ps_get`, and check the state of the code against **State of the code** before you change anything.
3. Tell the user, in a sentence, where you are picking up, and cite the handoff as `ps:<id>`.

Treat the handoff as evidence, like any note: confirm the key facts before building on them.

## Finishing: replace the handoff with the finding

When the investigation ends, offer to save the final finding with `ps_publish` and `replaces` set to the handoff's id. The finished note replaces the handoff in search, so later agents find the answer, not the half-way state. Its title and body follow the priorset-capture skill: symptom, root cause, fix, how it was verified.

If you hand off a second time, replace the previous handoff the same way, so there is only ever one current handoff for a problem.
