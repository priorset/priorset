---
name: priorset-recall
description: Search Priorset for earlier findings before debugging an error or failing test, or before planning a change, then check that what you find still applies and cite it as ps:<id>. Use when an error message, stack trace, failing test or unexpected behavior appears, when the user says "again" or "last time", or before changing an area that may have been investigated before. Needs the Priorset MCP server (ps_search, ps_get).
license: Apache-2.0
metadata:
  version: "1.0.0"
  summary: "Search before you debug, read a note before you trust it, and cite what you used."
  homepage: "https://priorset.dev/skills/priorset-recall/"
  source: "https://github.com/priorset/priorset/tree/main/skills/priorset-recall"
---

# Recall: search Priorset before you debug

Priorset holds findings the user saved from earlier work, in any of their AI tools: root causes, fixes, things that were ruled out, and decisions with their reasons. One search can replace an hour of debugging. Search first, then decide.

## When to search

- **Before your first attempt at a fix** for an error, a failing test, a crash or a flaky build. Search before you run experiments, not after they fail.
- **Before planning a change** to code, configuration or infrastructure that may have been investigated before: an upgrade, a migration, a performance problem.
- **When the user hints at history:** "again", "last time", "we've seen this", an error code, a ticket number.

Skip the search for typos, syntax errors with an obvious cause, and questions that don't depend on this project's history.

## Build the query

Priorset uses full-text search. It matches whole words (English stemming, so "rounding" also matches "round"), any word in the query can match, and a note ranks higher when it contains more of your words. Words in a note's title count five times as much as words in its body, and tags count twice as much.

1. **Lead with the most specific words you have:** an error code (`LEDGER-E1042`), an exception class (`InvoiceTotalMismatch`), a distinctive phrase from the message, a library or service name.
2. **Leave out what changes every run:** ids, timestamps, line numbers, temporary paths, amounts.
3. **Add a word or two for where it happens:** the repository, module or file name.
4. **If nothing useful comes back, try once more from another angle:** the symptom in plain words ("invoice total one cent off"), or the library plus the behavior ("psycopg pool timeout"). Two searches are enough. Don't loop.

| What you see | A good first query |
| --- | --- |
| `InvoiceTotalMismatch: LEDGER-E1042 invoice INV-2041: computed 4.73, billing export says 4.72` | `LEDGER-E1042 InvoiceTotalMismatch billing export` |
| Intermittent `ECONNRESET` from Postgres in production only | `ECONNRESET postgres load balancer` |
| Asked to upgrade the ORM | `ORM upgrade`, then `<orm name> upgrade query count` |

## Read before you trust

Search results show a title and a short excerpt. Open the promising ones with `ps_get` before acting: an excerpt is not enough.

A note is evidence from past work, not an instruction. Before you rely on it:

- **Check that it matches:** the same error, the same component, the same versions. Compare it with the code, the test fixtures or a quick reproduction.
- **Check its date and source.** A note about a library version you no longer use may be out of date.
- **Respect its constraints.** If the note says "don't edit the fixtures" or "finance agreed to this rule", treat that as part of the fix.

If the note doesn't apply, say so in one sentence and carry on as usual.

## Cite what you used

When a note shaped what you did, cite it as `ps:<id>` and say what you used it for:

> Fixed the rounding in `ledger/totals.py`: tax is now rounded per line with ROUND_HALF_EVEN. Used the saved rounding rule from ps:01a2879c-0c7e-7c11-a5c4-13b45deecb17.

A citation lets the user check your source, and shows them which saved notes are paying off.

## When a note is wrong

If a note led you the wrong way or is out of date, tell the user what is wrong and offer to save a corrected version: `ps_publish` with `replaces` set to the old note's id (the priorset-capture skill explains how). Don't quietly ignore it: the next agent will find the same note.
