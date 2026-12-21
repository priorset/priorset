---
name: priorset-capture
description: Offer to save what you learned to Priorset as a short, searchable note after finding a root cause, finishing an investigation or making a decision, and save it only after the user agrees. Covers what is worth saving, how to title and structure a note so other agents find it, tags and sources, and how to correct a note with replaces. Needs the Priorset MCP server (ps_publish).
license: Apache-2.0
metadata:
  version: "1.0.0"
  summary: "Offer to save what you learned, and write notes the next agent will actually find."
  homepage: "https://priorset.dev/skills/priorset-capture/"
  source: "https://github.com/priorset/priorset/tree/main/skills/priorset-capture"
---

# Capture: save notes worth finding

A Priorset note is written once and read by other agents later, often in another tool and another project, with none of today's context. Write it for that reader.

## When to offer a note

Offer one when you have learned something that isn't written down anywhere else:

- **A root cause and its fix**, especially when the symptom was misleading.
- **A finished investigation**, including a negative result: what you ruled out, and how.
- **A decision and its reason:** "we round tax per line because the billing system does".
- **A workaround** for a bug in a library, a service or the platform.

Don't offer one for:

- What is already in the repository. If the knowledge lives in a file, save the conclusion in a sentence or two and give the file's path instead of copying the file.
- Trivial fixes, typos, and guesses you haven't verified.
- Secrets, tokens, passwords, customer data or personal information. Notes become part of other agents' conversations.

## Always ask first

Never save without the user's agreement. Propose the note in a few lines and wait:

> I found the cause: the billing system rounds tax per line with banker's rounding, and we rounded the total once. Want me to save this to Priorset as "LEDGER-E1042 one-cent invoice mismatches: round tax per line with banker's rounding", tagged ledger, rounding, invoices?

If the user says no, drop it. If they change the wording, use theirs.

## Write the title for search

The title carries the most weight in search: its words count five times as much as the body's. Put the words a future agent will have in hand:

- **Pattern:** `<error code or symptom>: <cause or fix in a few words>`
- **Good:** `LEDGER-E1042 one-cent invoice mismatches: round tax per line with banker's rounding`
- **Good:** `ECONNRESET from Postgres behind the load balancer: idle timeout shorter than the pool's`
- **Weak:** `Fixed the bug`, `Rounding issue`, `Notes from Tuesday`

Titles can be up to 300 characters, but one line is best.

## Structure the body

Use Markdown, keep it to what a stranger needs, and quote the error exactly as it appears, because that is what the next search will contain.

```markdown
## Symptom
The exact error text, and when it happens (only some invoices, only in CI, only on arm64).

## Root cause
What was actually wrong, in two or three sentences.

## Fix
What changed, with the key line of code or configuration.

## Verified
How you know it works: the test that passes, the command you ran.

## Don't
Tempting fixes that are wrong, and constraints to respect (for example, "don't edit the fixtures").
```

Add **Ruled out** when you eliminated likely causes: it saves the next agent from repeating your experiments.

## Tags and sources

- **Tags:** two to five short, lowercase tags for the component, the technology and any error code, such as `postgres`, `pooling`, `ledger-e1042`. Up to 10 are kept.
- **repo:** the repository the finding came from.
- **path:** the file it relates to. When the knowledge lives in a file, point to it here instead of copying it.
- **url:** a link to the issue, pull request or upstream bug.

## Correct, don't duplicate

Notes can't be edited. When a note turns out to be wrong or out of date, save a corrected version with `ps_publish` and set `replaces` to the old note's id. The old version drops out of search but can still be opened, so its history stays. Only the user's own notes can be replaced, and only the newest version of a note.

Before saving something new, search for an existing note on the same problem. If one exists and your finding changes it, correct it instead of adding a second note.

## After saving

Tell the user the id that was saved (`ps:<id>`), in one line. They can read, search and delete notes in the Priorset notes browser at http://localhost:8080.
