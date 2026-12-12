---
name: recall
description: Retrieve relevant Prometheus memory before substantive repository work or when prior decisions, people, or project context matter.
---

# Recall

Answer from the brain with citations, and say plainly what the brain does *not* know. Retrieval is
grep-based hybrid search plus graph hops over wikilinks — `remember`'s
`references/brain-schema.md` is authoritative for the brain location, layout, freshness rule, and
the ranked search recipe. Never answer memory questions from general knowledge when a brain
exists: look first.

## Rules

- **Freshness:** Follow the retrieval rule in `../remember/references/brain-schema.md`.
  For read-only requests, search the local snapshot and report that upstream freshness is unverified.
- **Cite pages.** Every claim sourced from the brain names its page path; quote the dated log line
  when the timeline matters.
- **Separate memory from inference.** "The brain says X (page); I'd additionally guess Y" — never
  blend the two silently.
- **Report gaps honestly.** If the brain has nothing (or only stale/`needs-review` pages), say so;
  offer a `remember` capture to fill the gap rather than fabricating.
- **Page edits.** Do not author page changes during lookup. If a pull advances HEAD, report that
  the local checkout was updated. Report contradictions or duplicates and offer to run `digest`.

## Flow

1. Resolve the brain root (schema §Locating). No brain → say so; offer `remember` to start one.
2. Freshen per the rule above.
3. Extract the entities and question from the request.
4. Search cheapest-first per schema §Retrieval: slug match → tags/frontmatter → full-text →
   graph hops (wikilinks out; backlinks via `rg -l '\[\[<slug>\]\]'`). Stop when marginal hits
   stop changing the answer.
5. Read the top pages fully (they are small by design); pull the dated log lines relevant to the
   question.
6. Answer: direct answer first · supporting log lines with page paths · related pages worth a look
   (one hop out) · **gaps** — what the question needed that no page holds.

## Task preflight (proactive use)

Before substantive work on any repo, read `config/owner.md` for cross-project preferences. Apply
its current instructions alongside the project rules. Search `lessons/` and `projects/`
for the repo/surface at hand (`rg -il '<repo|topic>' lessons/ projects/`). A ten-second lookup
that surfaces a prior gotcha pays for itself; this is the read-side twin of `land`'s lessons
write-back.

Read `INDEX.md`'s `## Open follow-ups` ledger (schema §Follow-ups) in the same pass and report any
entry whose page matches the repo or surface at hand. Deferred prevention work is exactly what a
new task on the same surface should know about, and an entry tagged `no-trigger` is the one most
likely to have rotted.

## Related

`remember` (write side, owns the schema) · `digest` (fixes what recall finds broken).
