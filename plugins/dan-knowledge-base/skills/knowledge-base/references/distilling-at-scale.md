# Distilling a large batch with several agents

A batch of a hundred meetings is more reading than one session holds, so the
reading fans out. The writing is where that goes wrong: two agents editing one
note overwrite each other, and the loss reads like an edit. Two things prevent
it. Each note has exactly one writer, and each reader edits copies of its own
notes in a directory of its own, so nothing reaches a note in the checkout
until it has been checked and copied there.

The mechanical half is a script's: the plugin's `scripts/fan_out.py` makes the
copies, checks every reader and copies the notes back, and it refuses or stops
where a rule below is broken. This page is the half that takes judgment: how
the notes are divided, what a reader is told, and what to do with each verdict.
Run the script from the knowledge base's root; it refuses anywhere else.

## Partition by note, not by source

- **Each reader owns a disjoint set of notes** and writes only those. Splitting
  by source instead puts two readers on any note both sources feed, which is
  most of them.
- **A reader reads every item that may bear on its notes** and returns what
  belongs elsewhere: items for notes it does not own (handoffs), entries for
  logs, and points for other repositories, which the session carries there or
  names in its report.
- **No reader owns a log, a snapshot or a mirror.** A log or a snapshot is
  written once, after the readers, from what they return: a log entry composed
  from fragments duplicates and contradicts itself, and a snapshot rewritten
  twice keeps only the second. A mirror is replaced by the session after the
  readers, from its source document and never from intake, as on any sync
  (`note-types.md`).
- **No reader creates or deletes a note.** A path that did not exist when the
  sets were drawn is in nobody's set, and two readers meeting the same new
  subject would each write it. What belongs in a note that does not exist yet
  is returned as a handoff.
- **A note most of the batch bears on is left unowned.** Its owner would do
  most of the reading, which is the load the fan-out exists to remove. It is
  written once after the readers, from the handoffs they return, as a log is.
- **Every item goes to every reader whose notes it may bear on.** One that
  bears on no reader's notes, its whole content a log entry, still goes to a
  reader, which returns that entry.
- **A digest no note may be written from is not in the batch:** one the gate
  marked `undistilled`, or one from a run of several sources that per-source
  reruns replaced. Only the session saw the gate's status lines, so only it
  can keep these back.

## The plan, and what happens before the readers start

The session writes the partition as a plan:

```json
{
  "items": ["<absolute path of every item in the batch>"],
  "readers": [
    {"name": "pricing", "notes": ["notes/pricing.md"], "items": ["<absolute path>"]}
  ]
}
```

Then, in order:

1. **Every adapter the sync runs has finished**, one in the background
   included. What this sync has written, a ledger an adapter just rewrote or a
   note the session edited, is committed. Anything else pending in the
   checkout is the person's: the session stops and asks.
2. **The person confirms the readers' permissions.** The session names them
   and asks: Edit and Write allowed under `scratch/readers/`, and Read allowed
   where the items are and where the rules a reader is given are, both of
   which may be outside the working directory: intake kept outside the
   repository, and this skill's own files. A missing rule then costs one question and
   not a batch of readers refused, or a run of prompts answered by approving
   everything.
3. **`fan_out.py prepare <plan>`** checks the plan and the checkout, records
   the base commit, and makes each reader's directory with a copy of each of
   its notes. Each `refused:` line names one thing to fix. Where it says
   `scratch/readers` is not ignored, the plugin's `scripts/scaffold.py`, given
   the root, adds the missing ignore block and it is committed.

From there until the notes are brought in, the session edits nothing in the
checkout, and nothing else that writes there runs.

## What each reader is given

A reader is launched as the plugin's `reader` agent, which holds file tools
and no shell, with a named model. Prefer the least capable one the reading
accepts, since the cost multiplies by the number of readers: a gate's digest
asks for care with attribution and hedges, not for synthesis. A transcript
read directly asks more, and `transcripts.md` says what a cheaper model costs
there.

Its brief holds:

- **The paths `prepare` printed for it**, each absolute: its directory, its
  note copies, its items, and its two files to write. A reader left to infer
  its scope writes outside it. Any other note it reads where the note stands
  in the checkout, which does not change while the readers run.
- **Released digests only, where a covered gate exists** — never raw intake.
  Splitting the reading changes nothing about what may be read.
- **The rules for writing a note**, which a sub-agent does not inherit from
  the session: the skill itself, or its text on accumulators (enriched in
  place, never rewritten whole), on provenance for every fact, on what never
  enters the repository, and the gate procedure's tripwire ("Readers read
  digests only"), which says when a reader stops on a digest. A reader whose
  items include a meeting read directly, with no gate's digest between, is
  given `transcripts.md` as well.
- **The notes written from what readers return, by name:** every log,
  snapshot and unowned note the batch may reach, with the instruction to
  return whatever in its items bears on each. No other reader's edit covers
  these, so what a reader does not return for one is lost, and no check can
  see it.
- **What `returned.md` holds:** each handoff, each entry for a log or a
  snapshot, and each point its brief did not settle, with the item it came
  from. Whatever the reader read, the file holds only what a note may hold,
  never an individual's case: it sits inside the knowledge base's directory.
- **What `account.json` holds**, which is what the checks read:

  ```json
  {"read": ["<item path>"], "exposed": ["<item path>"],
   "refused": [{"path": "<path>", "operation": "read"}]}
  ```

  `read` is every item read to the end, `exposed` every item it stopped on by
  the tripwire, and together they are its items exactly. `refused` is any read
  or write the permissions refused.

**What this does not confine.** A reader's tools narrow what it can do, not
where it writes: the person's permissions do that. The rule that lets a reader
write in its own directory lets it write in every other reader's, and an edit
to another reader's copy arrives as that reader's work, so readers are kept
apart by their briefs alone. Git reports nothing under `.git/` or an ignored
path, so where every edit in the working directory is approved unasked, a
write there goes unseen too.

## After the readers finish

`fan_out.py check` reads every reader's directory and account, and the
checkout, every time it is run: a pass is never kept from an earlier round,
because a later reader may report an exposure in a digest an earlier one wrote
from. It prints one verdict a reader, and the session acts on each:

- **`pass`**: nothing to do.
- **`rerun`**: the reader failed a check of its own, such as a file added to
  its directory or an item unaccounted for. `fan_out.py reset <reader>`
  discards its directory, makes it again and prints its brief; the session
  launches it again from that. No reader is started beside it for what it
  missed: a second reader on its notes would be a second writer.
- **`discard-for-exposure`**: some reader stopped on a digest this reader's
  brief holds, and this one may have written from it. Its directory is already
  deleted. `reset` and launch again; the brief no longer holds the digest. The
  digest goes to no further reader, the session's report names it, and it is
  distilled only from a fresh gate run over its raw files.
- **`replace`**: the reader failed twice. Repeating it a third time is not the
  answer; which change is, is the session's call. `fan_out.py replace <reader>
  <readers.json>` splits its set among smaller readers, and `replace <reader>`
  alone keeps the set for a more capable model. A replacement that fails is a
  stop.
- **`stop`**: something a rerun would meet again or no check can attribute:
  the checkout changed under the readers, a permission refused a read or a
  write in a reader's own directory, a replacement failed. The session stops and reports
  the line. Nothing is brought in, the readers' directories stay in
  `scratch/readers/` for the person to decide about, and the next `prepare
  --clear` removes them. A reader whose final message reports a refusal it
  could not write down is a stop as well.

After any reader has run again, `check` runs again over all of them.

## Bringing the notes in, and writing the rest

`fan_out.py bring-in` runs the checks once more and, where every reader
passes, copies each reader's own notes over the checkout's and nothing else.
The notes arrive as uncommitted changes, which is what the sync's own checks
before its commit read.

What the readers returned is then written, in the checkout, by the session or
by one agent it launches at a time with the skill's writing rules, never two
at once. Each reads every reader's `returned.md` and writes the notes it is
given, and each note is given to one of them:

- **Handoffs** go into the notes they name. A handoff for a reader's own note
  is dropped when that reader's account lists the item as read and its
  `returned.md` leaves no point from it unsettled, the owner having written
  from it already.
- **New notes** are created from the handoffs for them.
- **Each log entry and each snapshot** is written once, by its note's type. A
  snapshot too long for the writer's own context goes to the plugin's
  `snapshot-writer` agent, given that one note and the log entries since its
  last update, as `note-types.md` lays out.
- **Each point a reader left unsettled** is settled here or named in the
  session's report.

`fan_out.py finish` then removes `scratch/readers/`.
