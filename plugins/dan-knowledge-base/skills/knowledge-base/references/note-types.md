# Note types

Four kinds of note need different behaviour on sync, and getting the kind
wrong is what makes a knowledge base expensive to maintain rather than merely
imperfect. The kind is declared in the note's own frontmatter, so adding a note
never means editing a list elsewhere.

## Accumulator — the default

Every note is an accumulator unless it says otherwise: enriched incrementally,
never replaced wholesale. New information goes into the relevant section, and
information now known to be wrong is corrected in place. No frontmatter opts
in — the default has to be the kind that is safe when nobody thought about it,
and losing content is worse than accumulating it.

## Snapshot — replaced whole

```
---
note-type: snapshot
---
```

Rewritten entirely each sync, with `Last updated: YYYY-MM-DD` at the top. **It
describes only what is true now.**

That constraint is the one most often violated by accident. A snapshot carries
no dated update-chains (`**Update (7/27):** …`), no "new this week / carried
forward" scaffolding, and no struck-through resolved items. All of that is
chronology, and a snapshot that accumulates it grows without bound, so every
sync pays to read the entire history in order to amend a few lines.

So: when a fact changes, **overwrite it**. When an item stops being current,
**delete it**.

Individual facts still carry their source and date. Attribution is not
chronology: "confirmed by <person>, <date>" is a property of the fact as it
stands now; "was X, became Y on the 14th" is a history, and only the first
belongs here.

## Log — append-only

```
---
note-type: log
---
```

New entries go at the top, newest first, and an entry is never revised once
written. A log **is never read in order to be written** — a new entry is
inserted without loading what came before, so its cost per sync is constant —
and nothing in it rots, because every entry is a timestamped statement of what
was true when written.

## Mirror — a copy of a document edited elsewhere

```
---
note-type: mirror
mirror-of: <the source document's address>
mirrored: YYYY-MM-DD
---
```

A copy of a document people edit somewhere else, such as a shared page the team
maintains, kept here so it is greppable beside the rest. `mirror-of` names the
one document it copies, by a URL or whatever address a reader can open, so the
copy never has to be traced back to its source by its title. `mirrored` is the
day the copy was taken, so a reader weighing it against a newer note knows its
age.

**Nothing writes a mirror but a replacement of the whole copy, which a sync
makes when the source document has changed and a person may ask for at any
time.** Nothing adds to the copy, neither a sync with what it learned nor a
session asked to edit it by hand: the change belongs in the source document,
and the session says so. The source is the one
people read and change, so an edit made only to the copy is lost the next time
the copy is replaced, and one the copy alone carries is a fork nobody else
sees. One rule outranks this one: a mirror found holding anything that must
never enter the repository has it removed at once, or the note deleted, and the
session tells the person. That edit is to the repository's benefit, not a
change to the document.

A mirror changes nothing about where a sync's knowledge goes: a fact lands in
the note that owns its subject, exactly as it would if the
mirror were not there, so nothing waits on the mirror to be recorded. When that
fact is one the source document should also carry, the sync's report says so;
the person changes the document.

**A sync keeps every mirror current.** After distilling its intake, it lists
the mirrors with the plugin's `scripts/mirrors.py`, run in the knowledge base's
root: one line per mirror, its path, its `mirror-of` and its `mirrored`, with
`-` for a key that is absent or, for `mirrored`, not a date. For each mirror the
session asks the source when the document last changed, by the day. A document
changed on or after the `mirrored` day is replaced whole, the same day counting
as changed, and so is a mirror with no `mirrored`. One whose source reports no
change since before that day is left alone, at the cost of no read of the
document. A source that cannot say cheaply when a document last changed is not
read to find out: that mirror is replaced only when the person asks, and the
sync's report names it as unchecked. A mirror without `mirror-of` is not
replaced; the report names it and asks for its source. A sync asked for some
sources replaces only the mirrors whose source document belongs to one of them,
and its report names the rest as left. In a fan-out no reader owns a mirror:
the orchestrating session replaces it, after the readers, from the source
document and never from intake.

A replacement reads a source, whether a sync makes it or a person asks for it.
The test is whether a sync in this session could read that document directly;
where it could not, the copy is not replaced and the session says why, in the
sync's report when a sync was refreshing it. So
whatever the sync procedure puts before and around a read of that source holds
here unchanged: the source's kit is loaded and its checks run before the first
call, a source whose kit is missing is not read, a source a covered gate
stands in front of is never read, and where the register requires a session
(`session.required_variable`), only that session reads it.
Taking the first copy is a replacement like any other, and the session
writes `mirror-of` and `mirrored` as part of it. The source is the document `mirror-of`
names; a mirror without one is not replaced until the person names its source
and the key records it. The copy is the whole document as it stands, never
the changes since `mirrored`: a tool that reports changes is read from before
the document existed, or not used, and a document that cannot be read whole is
not mirrored. A read that says it left part of the document out is not a whole
read, whatever its exit status: the page-changes tool reads a page listed
under `newest_first_pages` only from the top, so it cannot copy one. The copy replaces everything below the frontmatter and
sets `mirrored` to the day it was taken; the rest of the frontmatter stays as
it was, so the note is still a mirror of the same document afterwards. It is a
note like any other: a version holding anything that must never enter the
repository (an individual whose case it records, a credential, a third party's
numbers) is not copied.

## The snapshot/log pair

The standard answer to "where does this go":

- a **snapshot** for current state — who is on what, which workstreams are
  live, the present configuration
- a **log** beside it for chronology — what happened, what was decided, what
  shipped, what got resolved

On a sync, **append the dated entry to the log, then correct the snapshot in
place**, deleting whatever the new information retires. The log is why the
snapshot is allowed to forget.

The session writes the snapshot itself, from the log entries dated since the
snapshot's own last-updated line. Where the snapshot is too long to rewrite in
the session's own context, it launches the plugin's `snapshot-writer` agent,
one at a time and with a named model, its brief naming that one note and those
entries by file and heading. The agent edits only that note, refuses one whose
frontmatter is not `note-type: snapshot`, and returns what it changed in each
section and every statement it was unsure the entries retire, which the session
settles or names in its report.

## Queue — a companion to an expensive document

A queue is a companion note to a higher-effort output document. Incoming
points accumulate in a **Pending points** section; a dedicated synthesis
session folds the relevant ones into the output document and clears the
section. A leading **Standing orders** section — audience, framing constraints
— persists across clears.

Use one when updating the output document is expensive enough that inputs need
to batch: a document reserved for the most capable model, a generated deck,
anything with a build step or a human review gate. Record the pairing in the
register — which queue folds into which document — since neither file can be
understood alone.
