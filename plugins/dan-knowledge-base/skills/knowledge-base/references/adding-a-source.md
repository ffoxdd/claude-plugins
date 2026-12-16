# Adding a live source

A source is not trustworthy because its first query returned a plausible
result. Every trap below has cost somebody real time, and each fails *quietly*
— a wrong answer that looks like a right one. Interrogate a new source against
this list before it feeds anything committed, and record what you find in the
register.

## The trap classes

**An unrecognized argument may be silently ignored.** Pass a scope filter under
the wrong parameter name and some APIs return the unscoped result, which reads
exactly like a scoped one, just larger. A surprising count is the only symptom.

> **Assert scope with a control.** Point the same query at a container you know
> holds nothing and require an empty result. A filter you cannot prove is
> applied is a filter you should assume isn't. Record the control's identifier
> in the register so the assertion can be re-run when the query changes.

**The compact projection may omit the timestamps you want to sort or watermark
by.** Sorting knobs can exist and still be useless. Hence taking the watermark
from your own clock, before the query.

**Defaults commonly exclude rows.** Completed items, sub-items, archived
containers, and deleted-but-recoverable records are all frequently excluded
unless asked for — and "what got finished" is usually the most interesting
thing a sync can report. Enumerate a query's defaults before trusting a count.

**The boundary may be inclusive.** Query with a watermark equal to a known
item's timestamp and see whether that item comes back. If it does, filter with
a strict `>` yourself.

**A single call with no pagination cursor truncates silently.** Detect the
at-limit condition — a returned count equal to the limit — and report it.

**The same event delivered twice is not the same content.** Two people's
independent summaries of one meeting emphasize different things, so a copy
arriving after an earlier one was distilled is worth reading — expect to add,
not to find a duplicate. Consequences:

- **Dedupe on the event's own date, read from its content** — never on delivery
  time. Prefer a date in the record's footer or metadata over one in its prose,
  since "ships on the 10th" would otherwise date the event to the 10th.
- **Deduplication only reaches copies inside one window.** Copies on either
  side of a watermark can't be collapsed, which is exactly the case where each
  covers a different part of the event.
- **Keep a small committed ledger of what has been delivered**, keyed the same
  way the dedup is, so a recurrence is flagged mechanically. Keep the first
  copy's details, prune old entries, commit it beside the watermarks.
- **Don't diff two such copies.** Independently generated prose differs nearly
  everywhere it agrees in substance. Compare the new copy against `notes/` —
  the only place the earlier one still exists, since intake is never committed.

**A whitelist cannot notice its source moving.** A sweep matching a sender, a
domain, or a label goes *silent* rather than loud the day the source changes
it. So:

> Scan the whole window for the **shape** of the content — its recurring
> phrases — and flag matches from unrecognized senders rather than dropping
> them. Record the observed sender as a baseline and report when it differs.

**Match a source's identity as loosely as correctness allows.** A pinned exact
address breaks when `no-reply@` becomes `notifications@`; a domain match
survives it and is no less correct.

**Some sources cannot be listed by recency at all**, so they cannot be
watermarked. Follow those **by reference**: when another source links one, pull
it then. Record the stable identifiers of the ones that recur, and mark the
source as reactive in the register rather than leaving a watermark that looks
stale forever.

**A filter's scope may resolve separately from where you set it.** A workspace
identifier passed as a server flag may not reach the individual operations,
which then fail claiming no workspace is configured. Where a source has more
than one place to say the same thing, find out which one the operations read.

## What to record in the register

For each source, in the repo's `CLAUDE.md`:

- **What it feeds** — which notes, and what is explicitly out of scope
- **How it is reached** — CLI, MCP server, or script; whether it is read-only
  and what makes it so. A read-only mode enforced by the tool turns "never
  write back" from an intention into a mechanical fact, worth noting so a later
  rewrite of the config keeps it
- **The watermark** — its format (ISO-8601, epoch milliseconds, an opaque
  cursor) and whether the boundary is inclusive
- **The exact query**, including every argument whose default would exclude rows
- **The control assertion** that proves scoping works, and its expected result
- **Traps found, dated.** A trap can be fixed upstream; the date lets a later
  reader decide whether to re-test it
- **Whether it can carry personal records**, and the route if so

Two habits keep the register useful rather than decorative:

**Write a trap down the first time it costs you.** The register is the
accumulated record of every way a source has misled someone; the second
occurrence is the one it saves, and you cannot predict which trap that will be.

**Prefer configuration read live over configuration maintained by hand.** Where
a source exposes the property you would otherwise hardcode — which conversations
you belong to, which containers are private or archived — read it at sweep
time. Hardcode only what the source will not tell you.

## An item mode

A source with a shipped adapter can also have an **item mode**: reading one
item by id outside a sync, through `knowledge-base-item` (the skill's "Reading
one item"). A source has one when `ITEM_MODES` in
`scripts/knowledge_base_item.py` has a row for its entry's `adapter`, and a row
is two functions built from that adapter's own:

- **`list_items(declared, window)`** returns each item in the window as an
  id and a time, and how many the source's standing exclusions left out. Never a
  title or anything else of the item: the listing runs in an ordinary session.
  It writes nothing.
- **`fetch_item(declared, identifier, bounds)`** returns the whole item's raw
  text, built from the adapter's own rendering: for a meeting its summary
  (saying so when it is not ready), action items and transcript, the transcript
  requested whatever the source's `transcripts` says; for a Notion item the
  whole page as the covered adapter renders one, its location line naming the
  source, since the page is not placed. It is one item read whole, which a
  sync's output for the same item may not be. It refuses an item the register excludes by
  contract before asking for any more of it; for Fathom that is before the
  transcript, since finding the meeting means reading its listing first.
  `bounds` is `--since` and `--until` as given, for a source that can find an
  item only by listing a window.

`declared` is the source's name, its entry, and every source in the file it was
read from, which may be a register or the machine's source definitions
(`configuring-sources.md`), so neither function may read a `layout` or resolve
a path against a knowledge base. Neither touches a ledger, a watermark or the
intake directory; the command writes the fetched text and checks where. A
source whose adapter has no row is refused by name.

## Credentials

A source's credential belongs in whatever store already owns it — the tool's
own config, a secret manager, the OS keychain — and **not** in the MCP server
definition or a committed file. An entry carrying no secret can be pasted into
a chat, re-created from scratch, or committed as an example. Check the
permissions of any config a tool writes for you; some are created
world-readable.
