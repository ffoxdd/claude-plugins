---
name: knowledge-base
description: Working in a knowledge-base repo — one that distills live sources (meeting recaps, task trackers, wikis, chat, git history) into committed notes. Carries the intake lifecycle, watermark discipline, the note types that decide how each file gets updated, and the sync procedure. Use when asked to sync, refresh, or integrate intake; when writing into such a repo; or when setting one up.
---

# The knowledge-base pattern

A git repo and its intake directory: **raw intake, never committed**, and
**distilled notes, committed**. Nearly everything below follows from that split.

The payoff is organizational knowledge that is greppable and reviewable: "what
do we know about X" is one `grep` over local files, how the answer changed is
in `git log`, and a claim traces to the source and date that produced it.

**This skill does not know your sources.** Which systems feed a knowledge base,
how each is queried, and the traps each hides belong in the repo's own
`CLAUDE.md`, as a register of sources, beside `.knowledge-base.json` for the
values scripts read. `references/adding-a-source.md` is how to interrogate a
new source before trusting it; `references/configuring-sources.md` is the
contract between the two files. Everything in this file is the part that is the
same everywhere.

If the repo doesn't exist yet, `/dan-knowledge-base:init` scaffolds one.

## Layout

```
<intake>/                             raw intake — outside the repository
<intake>/<source>.<adapter>.run.json  an adapter run's receipt, until its batches are integrated
<intake>/digests/                     what a covered gate wrote from raw intake
<intake>/processed/                   intake already distilled
notes/                                distilled knowledge — committed
notes/.sync-state                     per-source watermarks — committed
```

**`<intake>` lives outside every repository**, in one per-user intake home:
`$XDG_STATE_HOME/knowledge-base/` when that is set, else
`~/.local/state/knowledge-base/` (`%LOCALAPPDATA%\knowledge-base\` on
Windows), one folder per knowledge base, named by the register's
`layout.intake_name` and claimed by a marker holding the repository root's path,
never committed, so two knowledge bases never share one and every clone writes
the same register. The register declares it
with `"intake": "state"`. Nothing working inside a project reaches it by a
relative path or a recursive search. `python3 <SKILL_DIR>/scripts/raw_directory.py`
prints it for the knowledge base around the working directory.

A register without `"intake": "state"` keeps intake in the repository instead, at
`layout.inbox` (`inbox/`, its processed folder `inbox/processed/`), git-ignored.
Such a knowledge base moves out by itself at session start, which says where
intake went and to commit `.knowledge-base.json` (commit it), unless
its layout declares `"intake": "repository"`, which keeps it in the repository.
The plugin's `scripts/migrate_intake.py` does the same by hand, from inside it: it
rewrites the register, claims the folder and renames every entry across
without opening one, and running it again, or the next session start, finishes
a move that stopped part-way. It refuses a folder another repository claimed:
`--intake-name` chooses another, and `--adopt` claims it for this repository
when it is the same knowledge base, moved or renamed. A migrated file's description is gone from its
name (`20260301_migrated-7.md`), so the covered gate reads the file to say what
it is.

**Intake is flat, and in the intake home a file's name carries no content.**
There a file is named by the source's own id and a date, never by a title,
subject, channel topic or person: `YYYYMMDD_<source>-<id>.ext`, with what it is
written into its own first line (a heading) or into an index file in its
source's folder. So listing the intake home reveals nothing, and nothing guards
a listing. The adapters follow this rule themselves (`references/` and each
adapter's own docstring say what its names are made of), and an export a sync
names is `<intake>/<source>-<watermark date>.md`. In an in-repository intake a
name may still carry the organization, `YYYYMMDD_description.ext`. Per-source
subdirectories fragment the unprocessed queue, which is the one thing you need
to see whole.

**The unprocessed queue is a set difference** — in `<intake>/`, not in
`<intake>/processed/`. Moving a file after distilling it is what marks it done;
there is no status field to drift.

**A subdirectory of `<intake>/` other than `processed/` is working space, not
intake.** An adapter writes raw text to `<intake>/<source>/`, one file per
batch: the intake directory joined with the source's name, as in
`<intake>/chat/`, `<intake>/notion-covered/` or `<intake>/fathom/`. A covered gate
writes each batch's digest to `<intake>/digests/<source>/<batch>.md`, the batch
named as its raw file is. An adapter refuses to run, before any request, when its
folder already holds files: those are a previous run's, so finish its digests or
move them to processed; and, in either layout, when its folder is in a git work
tree that does not ignore it, or git cannot judge it. These files never join the
queue; they move to `<intake>/processed/` once integrated.

**A finished adapter run leaves a receipt**,
`<intake>/<source>.<adapter>.run.json`, the adapter being `chat`, `fathom`,
`notion`, `notion-sweep` or `email`, so two adapters reading one source (the
sweep and the export against one Notion entry) each keep their own. It is
written last and only by a run that wrote something to digest and printed a new
watermark (not by `--count-only`, by `Nothing to digest`, or by a run whose gaps
withhold the watermark). It holds ids, counts, times and paths relative to the
intake directory: the source, the adapter, when the run finished, the exact
watermark it printed, its output file, and its batches, each a name, a kind
(`chat`, `meeting`, `pages`, `mail`) and its raw files. A batch's digest goes to
`<intake>/digests/<source>/<batch name>.md`, a folder two adapters of one
source share, so a run whose batch name another waiting receipt for its source
already lists is refused. The receipt records what an advanced ledger has
already marked handled, so **while it is there its adapter refuses to start for
that source**, before any request or ledger, saying which receipt holds it back;
another adapter's receipt holds nothing back. It sits in the queue like any intake file but is not one to
distil: it moves to `<intake>/processed/` with its run's batches once every one
of them is integrated, and that lifts the refusal.

**Raw intake is never committed.** It is an order of magnitude larger than what
it yields, it rots, and it is the material most likely to carry what must never
enter a repo — personal data, a pasted credential, a third party's numbers.
Keeping the whole intake tree out of the repository, or git-ignored inside it,
is what makes pulling *anything* in safe, because the pull stops being a
publication decision.

**Everything an adapter fetches lands under the intake directory, and nowhere
else.** An adapter refuses an output path outside it, or one git does not
ignore, and creates what it writes readable by its owner alone. Where a covered
gate is in force the session reads only the digests it releases (below), so
never choose an output path outside intake to get around that. One item fetched
by id is the exception, written only where the covered runner points it (see
"Reading one item").

**`layout.retention_days`**, when the register sets it, deletes processed intake
older than that many days at session start, and reports the count in one line.
For an in-repository intake it deletes nothing unless the processed directory
is inside the intake directory, git-ignored, and reached through no symbolic
link; for a state intake, unless it is exactly `<intake home>/<intake_name>/processed/`,
claimed by this knowledge base and reached through no link below the home.

## Self-authored capture is an input, not a section

A journal, daily log, or other raw personal capture is a **source** like
anything from outside, and lives outside `notes/`: a grep for what the
organization knows should not read half-thoughts and todos. When an entry turns
out to be durable, **promote** it into the note that owns the subject rather
than copying it. Whether to keep such capture at all is a personal practice this
pattern has no opinion about.

## Note types decide how a note is updated

Every note in `notes/` is an **accumulator by default** — enriched in place,
never replaced wholesale. Three other kinds declare themselves in the note's own
frontmatter: `note-type: snapshot` (rewritten whole each sync, describing only
what is true now), `note-type: log` (append-only, newest first, entries never
revised) and `note-type: mirror` (a copy of the document its `mirror-of` key
names, edited elsewhere: replaced whole by a sync when that document has
changed, or when asked, and otherwise never written, by a sync or by hand,
except to remove what must never be in the repository). Check the frontmatter
of the note in front of you; there is no central list to maintain. Full semantics, the snapshot/log pair, and
the queue pattern for expensive output documents: `references/note-types.md`.

## Watermark discipline

Four rules, each preventing a silent failure.

1. **Read the clock before you query, and make that reading the next
   watermark** — not the newest returned item's timestamp. Compact projections
   often omit timestamps, and an item modified between clock and query is then
   re-reported next sync (cheap, visible) instead of skipped (neither). The
   exception the shipped adapters take: a source that stamps every item with a
   reliable time and returns them in order lets the high-water-mark of processed
   items be the watermark — tighter and deterministic, and safer against a
   late-indexed item than the clock, which would advance past it.

2. **Establish whether the source's boundary is inclusive.** Many APIs treat a
   watermark as `>=` and re-deliver the boundary item on every sync forever.
   Filter with a strict `>` yourself. The exception is a source whose timestamps
   are coarser than the clock: Notion stamps edits to the minute, so a strict `>`
   against a seconds-precision watermark loses an edit made in the query's own
   minute. There, floor the watermark to the source's granularity and compare
   inclusively, accepting a duplicate in exchange for never missing an edit.

3. **Advance the watermark even when nothing changed, and write down why.** A
   quiet source and a broken query look identical in a file of timestamps.
   "Nothing above the prior watermark; asserted by re-running with an older one,
   which returned the known items" is evidence; a bare timestamp is not.

4. **A source deliberately skipped gets a note too**, so the next sync can tell
   a decision from an omission.

## The sync procedure

A request starts a sync — "sync the knowledge base", "pull in what's new",
"integrate the inbox" — and this skill is the whole workflow it runs. Asked how
to run one, say the phrase and what it does: distills the new material into
notes, advances the watermarks, commits, and leaves the push.

1. **Read the repo's source register** (its `CLAUDE.md`) for which sources
   exist, how each is queried, and each watermark's format.
2. **Load the skill of every knowledge-base kit the register's sources come
   from, and run every check it names**, before the first adapter runs or any
   intake is opened. A kit, the plugin carrying one organization's sources,
   knows their traps, which this skill cannot; a check run any later guards
   material already fetched or read. An entry names its kit's skill under
   `requires.skills`; a skill named there and absent from this session is a
   prerequisite missing, and so is a server named under `requires.mcp` whose
   tools this session lacks: that source is skipped and the skip recorded, as
   under "When an adapter cannot run". Where the missing thing is a kit, whose
   checks guard what is read, that source's files already in the queue stay
   there unopened, and so does every queue file whose name does not say its
   source (one an intake migration renamed, say), since it may be that
   source's; the report names them. A missing server stops only the fetching.
3. **List pending runs first**, with `pending_runs.py` (see "Running the
   shipped adapters"): each is an adapter run an earlier session finished but
   did not integrate. Its batches are this sync's first work, before that
   adapter runs again for that source (it refuses until the receipt moves), and
   **its receipt's watermark is the one to write for that source and adapter**
   once they are
   integrated: it was printed once, to a session that may be gone. Then list
   the unprocessed queue — in `<intake>/`, not in `<intake>/processed/`.
4. **Read `notes/.sync-state`.** Anything older than roughly a day is worth
   syncing.
5. **Record the wall clock now, per source, before querying it** (rule 1).
6. **Sweep for what changed, cheaply** — `references/sweep-economics.md`. Then
   fetch in full only the items the sweep says are substantive.
7. **Distill each item into the right note(s)** — where a covered gate exists,
   each item is a released digest, never the raw file — per each note's type: insert a
   dated entry at the top of a log without reading the rest; rewrite a snapshot
   whole, deleting what the new information retires; add to or correct the
   relevant section of an accumulator; never write a mirror. A batch too large
   for one session is read by several agents as
   `references/distilling-at-scale.md` lays out.
8. **Refresh the mirrors from their source documents**, never from intake.
   The plugin's `scripts/mirrors.py`, run in the knowledge base's root, lists
   every mirror with its `mirror-of` and `mirrored`; the session replaces each
   one whose source changed on or after its `mirrored` day, or that has no
   `mirrored`, and its report names each mirror it left unchecked or
   unreplaced, and why, as `references/note-types.md` lays out.
9. **Move each processed intake file to `<intake>/processed/`**, and a run's
   receipt with them once every batch it lists is integrated.
10. **Write the new watermarks**, with a per-source note — including the
   no-change and the skipped ones. Where an adapter's run left a receipt, write
   the receipt's watermark on that adapter's line for the source.
11. **Commit without asking. Push only when asked.** A sync is routine and its
   whole output is a reviewable diff, so a wrong commit costs an amend, while a
   confirmation prompt on every sync costs more than the mistakes it prevents.
   Pushing is what makes a mistake expensive to undo, so that stays a request.

**A sync asked for some sources is that sync and no more.** It runs only their
adapters and distills only their intake. Every other file in the queue stays
where it is, a file an intake migration left included, since moving one to
processed marks it distilled. It advances only their watermarks: another
source's line still states truly what was last read, and the next sync covers
the window from it. It replaces only the mirrors whose source document
belongs to one of those sources. Its report names what it left, the other
mirrors included. A note's type still decides
how the notes its items reach are written, a snapshot included, because the
distill step ties every rewrite to the new information; a note no item reaches
is left alone. An every-sync obligation the repository's own register adds
gives this skill no basis to decide, so the session asks.

## Reading one item

A question about one meeting or one page ("pull the transcript of the meeting I
just had") is not a sync. `knowledge-base-item`, which this plugin puts on PATH,
reads one item of a source whose adapter has an item mode: `fathom`, `notion`
and `notion-sweep`. Any other source is refused by name.

```
knowledge-base-item list --source <name> --since <ISO-8601 UTC> [--until <ISO-8601 UTC>]
```

prints one line per item, `<id>\t<time>`, oldest first, then
`<n> item(s) listed`, with `, <m> excluded` when the source's standing
exclusions left some out: a meeting with an excluded invitee, or a page the
other Notion source owns. It prints no title and writes nothing, and does not
apply the register's session requirement, so the session runs it directly to
find the id. The item itself goes through the covered runner's item door, whose
own instructions give its form; it runs

```
knowledge-base-item fetch --source <name> --item <id> --to <path>
```

into a directory of its own, and only a released digest leaves. `fetch` writes
the whole item's raw text (a meeting's summary, action items and transcript; a
Notion page whole) only to a new `.md` file directly inside the directory
`KNOWLEDGE_BASE_ITEM_DIRECTORY` names. It is one item read whole, which a
sync's output for the same item may not be. It skips the
register's session requirement because its caller is the covered runner. Where
the organization's command guard is installed, it refuses `fetch` in any other
session; where it is not, the directory rule is the only guard, and any caller
can set that variable, so never run `fetch` from a session yourself. A Fathom
meeting is looked for among those created in the seven days up to `--until`
(now when it is not given) unless `--since` says otherwise, within the source's
`max_lookback_days`, which `list` also keeps to; its transcript is always
requested, and one with an excluded invitee is refused before its transcript is
asked for. A Notion page is rendered by id wherever it sits.

**It works from any project.** The source is read from
`KNOWLEDGE_BASE_CONFIG_FILE` when that is set; otherwise from the one register
at or above the working directory that declares it (several are refused, by
path); otherwise from the machine's source definitions, a file of `sources`
alone that a setup step writes under the configuration home
(`references/configuring-sources.md`). When none declares it, the command says
so: `no knowledge base at or above <directory>, nor the machine's source
definitions, declares the <name> source`.

**An item read this way is not marked processed.** No ledger, watermark or
intake file moves, so the next sync still exports it and distills it.

## Notes name no individual whose case they record

A note records what the organization knows, not about whom: aggregates, counts,
mechanics, and people in their business roles. No note carries the name of, an
identifier for, or the particulars of one person's case — dates finer than the
year, an age, family make-up, life events — for anyone whose own situation is
the subject. A described case is identifying without a name, so write the
pattern ("two members whose dependents were missing"), never the case.

## Provenance is per-fact, and not optional

When a fact enters a note, record where it came from and when — the person and
date who confirmed it, or the source and its date. Without it a note degrades
into undated assertions nobody can re-check or age out, and the first
contradiction between two is unresolvable.

Provenance is attribution, not chronology. A snapshot carries the first and must
not accumulate the second; `references/note-types.md` covers why.

## Navigation is the directory tree, not cross-links

Organize notes into folders with filenames clear enough to browse. No
hand-written index and no dense web of inter-note links: both rot silently, and
both turn moving one note into edits across many. Cross-link only for a
genuinely non-obvious relationship, at most once per note per target.

## Searching notes/

One case-insensitive multi-pattern call rather than one per term:

```
grep -rn -i -e pattern-one -e pattern-two notes/
```

**A search returning nothing is not evidence the topic is absent.** Company,
product, and person names are routinely misspelled by whatever captured them —
a transcription pass renders an unfamiliar name phonetically. Try the spellings
speech-to-text would produce before concluding the knowledge base lacks it.

## Sources that mix durable content with personal records

Some sources carry both in one body: an operations log with standing policy
between per-person rows, a support channel where the useful pattern is
surrounded by the cases that revealed it. Reading one directly pulls those
records into the session for content that was only ever going to be committed
as aggregates.

**A register may require a session variable** (`session.required_variable`).
Then the whole sync — adapters, reading raw intake, distilling, committing —
happens in the session that sets it, which reads raw intake directly because it
is itself the covered side; the gate procedure below does not apply. In any
other session the adapters refuse and session start says so: stop and say that
the sync must run there, rather than look for another route. What such a session
writes into notes is what leaves the covered side, so the rule above on
individuals is the boundary. One person may waive the requirement on their own
machine, for a register on the state layout, with an uncommitted
`<configuration home>/<intake_name>.json` holding `{"session": {"required": false}}`
(`$XDG_CONFIG_HOME/knowledge-base/`, else `~/.config/knowledge-base/`,
`%APPDATA%\knowledge-base\` on Windows); session start then names that file, and
the sync runs in that session by the sync procedure, its kit checks first, with
raw intake crossing by the gate procedure below and no raw intake file opened.
A waiver with no covered gate in the session permits nothing: stop and say that
the sync needs the gate or the required session.

**A covered gate exists where your organization's covered-endpoint plugin is
installed**, and its own instructions say so in the session. Without one, the
session reads raw intake directly and distils it like any other. With one, raw
intake never crosses the gate:

1. **A script does the mechanical half** — fetch, dedupe, group — writing raw
   text under the intake directory, one file per batch, and printing ids and
   counts only, and leaves a receipt naming each batch. The session runs it
   itself, covered or not.
2. **The session never opens a raw intake file.** It may list the intake
   directory, since the names there carry nothing, and move files within it.
   Each batch goes to the gate with the raw file paths, the digest path, and
   `references/digest-brief.md`,
   the knowledge-base half of the gate's brief (with
   `references/transcripts.md` for a meeting). `gate_prompts.py` (see "Running
   the shipped adapters") assembles that prompt for every batch a receipt lists
   as awaiting its digest, from the gate's own brief and the organization's
   reading notes, and prints one line per batch; **the session runs the gate
   once per printed line**, in the form the gate's own instructions give. The
   gate's instructions also carry what a digest must leave out, and state the
   size of batch it accepts.
3. **A batch is one conversation, one meeting, or one group of pages** where it
   fits within the gate's limits; a larger one is split.
4. **The session reads a digest only once the gate releases it.** A `revise`
   line is the gate rewriting a digest that named someone or broke a size or
   wording limit: not a failure, and nothing for the session to act on. A
   digest the gate finally refuses is produced again by a fresh gate run from
   the raw files; the session never edits a digest toward release.
5. **`undistilled <path>: <kind>` beside `released <path>`** means the source is
   of a kind the gate's configuration holds out whole. The session writes no
   note from it, moves it to processed like any other, and reports the count by
   kind in its report and the watermark note. A run over several sources does
   not say which one the marker covers, so each is rerun on its own, and only
   one whose own run returns the marker is treated this way. The several-source
   run's own digest is then superseded: no note is written from it, and the
   others' notes come from their own reruns.
6. **Readers read digests only**, the session and any sub-agent alike. A reader
   that meets content about an individual in a digest stops reading it, carries
   nothing from it, and reports it, by filename, as an exposure. Nothing else
   depends on this tripwire; it exists to catch what the gate let through.
7. **Once a digest is integrated into notes**, its raw files, the digest and the
   run's export move to `<intake>/processed/`, where retention deletes them.

`references/chat-sources.md` covers chat, the hardest instance.

## Running the shipped adapters

Five adapters ship in the `scripts/` directory **beside this file**. Invoke them
by absolute path built from the directory this skill was loaded from — written
below as `<SKILL_DIR>`. Never hardcode or remember that path: it carries a
version that changes on every plugin update.

**Run every adapter and tool below with `uv run`, never a bare `python3`.** Each declares
the Python it needs in its own inline metadata, and `uv run` honours that, while
`python3` is whatever PATH holds: on macOS that is a 3.9 whose TLS library some
hosts refuse, which an adapter can only report as a failed request. A networked
adapter refuses such an interpreter by name before its first request; that
refusal is fixed by running it under `uv`, not by retrying.

An adapter reads the register itself, from the working directory, so a sync
gives it only the watermark and where to write, a path under the intake
directory; one item outside a sync is `knowledge-base-item`'s (see "Reading one
item"). The chat, Notion and Fathom adapters also write raw text to the
source's folder there (see Layout); `--count-only` writes none, and says what
that leaves undone.

**Everything an adapter writes is raw intake, its output file included** — the
email recaps, the sweep's manifest and page changes, the chat index. Where a
covered gate exists, each is a batch for the gate like any other raw intake;
where the register requires a session variable, that session reads it
directly; where neither, the session reads it as it reads any intake.

**Email** — recap mail from the senders the register whitelists:

```
uv run <SKILL_DIR>/scripts/email_sweep.py <watermark> <output>
```

**Chat** — every conversation you are a member of, one raw file per
conversation with new messages, listed on stdout by id:

```
uv run <SKILL_DIR>/scripts/chat_export.py <watermark> <output>
```

**Fathom** — the meetings a Fathom API key can see, created since the
watermark: each one's summary and action items and, when the source sets
`"transcripts": true`, its verbatim transcript, written as one meeting file per
meeting:

```
uv run <SKILL_DIR>/scripts/fathom_export.py <watermark> <output>
```

The meeting files go to `<intake>/fathom/`, one per meeting.
It lists from the watermark less the source's `lookback_hours` (72 by default),
because Fathom writes a summary some time after it creates the meeting, and the
source's `ledger` of recording ids keeps the overlap from being exported twice.
A meeting whose summary is still empty is counted as not ready, named by
recording id, and left out of the ledger, so the next run within the lookback
exports it. A meeting with any calendar invitee at one of the source's
`excluded_invitee_domains`, or a subdomain of one, is counted, written nowhere,
and has no transcript requested: that list is where a client contract forbidding
AI use of its meetings is recorded, and the source must name it, as `[]` when
there is none. A transcript that comes back empty or not found is written as
`Transcript unavailable.`, and the meeting is exported and named by recording
id. A watermark older than `max_lookback_days` (90 by default) is refused unless
`--allow-backfill` is passed. The key comes from `FATHOM_API_KEY`, or else the
file `credential.key_file` names (`~/.config/fathom/api-key` by default), which
a person stores by running `scripts/fathom_credential.py` from the plugin root
in a terminal.

```
"ledger": "notes/.fathom-ledger",
"lookback_hours": 72,
"excluded_invitee_domains": ["<a client whose contract forbids AI use>"],
"transcripts": true
```

**Notion** — the pages under record-dense locations the register lists as
`covered_locations`, changed since the watermark, and, when the same source lists
`open_locations`, every changed page under neither list:

```
uv run <SKILL_DIR>/scripts/notion_export.py <watermark> <output>
```

It finds the changed pages by search, a few requests for the whole workspace.
Notion's search index is eventually consistent, so an edit can surface hours
after it was made; both search adapters, this one and the sweep below, search
from the watermark less the source's `index_lag_hours` (72 by default) to catch
it, and print the same watermark as ever. The lookback costs a few more search
pages and placement requests; what it finds again is not exported or read twice
when the source names a `ledger`: a small committed file of page ids and the
edit times already processed, so a page already exported or read at its current
edit time is skipped. Give each Notion source its own:

```
"ledger": "notes/.notion-covered-ledger",
"index_lag_hours": 72
```

A source with no ledger processes the whole lookback again every run, and the
adapter says so on stderr. The ledger, like the watermark, is written only by a
run without gaps, and holds ids and times only, never a title.

Add `--walk` to visit every page under every location instead. It costs a
request per block that has children, not per page, since finding child pages
means listing every toggle, list item and column on the way: minutes on a large
location, up to an hour on deeply nested progress logs. It names each location
on stderr as it starts, and each page as its blocks are listed, by position, id,
`children` requests and seconds, never by title. With the lookback catching an
edit the index shows late, the walk remains only the check for an item the index
never shows at all. Run it about monthly, and say in the watermark note when it
last ran.

**Notion sweep** — everything else in the workspace changed since the watermark:
a manifest of id, kind, edit time and title, then **what changed in each listed
page**, read by the page-changes walk below and written into the same file:

```
uv run <SKILL_DIR>/scripts/notion_sweep.py <watermark> <output>
```

It reads every block of every changed page, because Notion moves no edit time on
a block for an edit nested inside it, so no branch can be skipped. That takes
minutes when the changed pages are long. **Run it in the background, never under
a time limit**; the one file it writes is raw intake (above). It names each page on stderr by
position, id and reading mode as it starts, and its block count and seconds as it
ends, never by title. A page it could not read fully is a gap, like any other.
Each page's blocks are read from the earliest moment an edit to it could have
gone unreported: the minute after the edit time its ledger record holds, or the
start of the lookback without one. A page the index showed late would otherwise
print nothing of its late edit, since a block's own edit time predates the
watermark.

The register shapes the walk four ways. A long page that grows by inserting
each new section above the last goes under `newest_first_pages`, with the number
of top-level `blocks` still being edited, and the walk reads only those, saying
in the output how many older ones it left unread:

```
"newest_first_pages": [{"name": "Weekly reviews", "id": "<page id>", "blocks": 2}]
```

Flat pages — a CRM database whose rows are hundreds of top-level paragraphs —
go under `shallow_locations` by the database or parent page they sit in. Every
page at or under it, at any depth, walks only the top-level blocks edited since
the watermark. Notion moves no edit time on a parent for a nested change, which
is what the full walk is for; a flat page keeps everything at the top level,
where the edit times are reliable. An edit or comment nested under an unchanged
block goes unseen, so keep it to pages that are flat:

```
"shallow_locations": [{"name": "CRM", "id": "<database id>"}]
```

And a location whose pages are touched often but never yield anything goes under
`skipped_locations`. Its changed pages stay in the manifest and are named in a
skipped section, but are not read; a skip is not a gap:

```
"skipped_locations": [{"name": "Recruiting", "id": "<page id>"}]
```

Comments are read only where the register asks for them. A comment moves no edit
time, not even its block's, so finding one means asking every walked block, a
request a block, which more than doubles the walk; and comments rarely carry
anything durable. Notion's page-level comment list leaves out most comments
anchored to blocks, so it cannot stand in for the per-block requests. A page
under `comment_pages`, or at or under a listed page or database, at any depth,
has every walked block and the page itself asked for comments. Every other page
makes no comment request, and its section says so in one line. With no
`comment_pages`, comments are read nowhere:

```
"comment_pages": [{"name": "Design reviews", "id": "<page id>"}]
```

A skip beats all three others: a skipped page is not read, comments included. A
page's own `newest_first_pages` entry beats a shallow location above it.
`comment_pages` combines with either: it decides whether comments are asked
for, and they are asked of the blocks those rules walk.
Only readable pages are shaped by any of this.

**A register can make the sweep default-deny.** Beside `covered_locations`, the
covered source may list `open_locations` in the same shape. Then only a page
under an open location is read; a page under neither list is named by id, never
read, and exported by the `notion` adapter for the gate. The nearest
listed ancestor decides. A page whose ancestry the integration cannot see is
unplaceable, a gap named by id, when open locations are listed or a covered one
cannot be fetched, until the page the integration is shared at is listed.

All five print the output path, then counts, then the new watermark, and send gaps
to stderr. Neither stream carries content, a title, a subject or a person's name:
ids and counts only, with anything worth naming written into the output file.
That is what makes them safe to run from this session directly. A run that wrote
something to digest also leaves its receipt (see Layout), and none of them
starts while its own receipt for the source is there.

Add `--source <name>` when the register calls a source something other than
`email`, `chat`, `fathom` or `notion`.

**Pending runs** — every receipt in the intake directory, so a sync starts from
what an earlier one left:

```
uv run <SKILL_DIR>/scripts/pending_runs.py [--json]
```

One line per run, `source<TAB>adapter<TAB>watermark<TAB>output`, then one per batch,
`  batch<TAB>kind<TAB>status<TAB>digest path`, where the status is
`awaiting-digest`, `digested` once the digest is there, or `moved` once none of
the batch's raw files is left where the run wrote it. `no pending runs` when
there are none; `--json` gives the same as JSON. Session start says how many
runs and batches are waiting, and nothing when none are.

**Gate prompts** — under a covered gate, one prompt per batch awaiting its
digest:

```
uv run <SKILL_DIR>/scripts/gate_prompts.py --brief <the gate's brief> [--notes <file>]... [--source <name>]
```

Each prompt is the batch's raw file paths, its digest path,
`references/digest-brief.md`, `references/transcripts.md` for a meeting, each
`--notes` file and then the brief, in that order. The brief is the gate's own,
which the organization's gate plugin ships, and the notes its reading notes;
this script knows nothing of either. It prints, per batch, the prompt path, the
digest path and each raw file, tab-separated and absolute, and the session runs
the gate once per line. Prompts go to an owner-only folder under the system's
temporary directory, outside intake and every repository; a folder there that is
a link or another user's is refused, and so is a batch whose prompt path would
hold a character outside `[A-Za-z0-9_./:=,@+-]`, by name. Running it again
rewrites the same prompts.

**Notion page changes** — the walk the sweep runs on each page, for reading one
page by hand, such as a page someone points at outside a sync:

```
uv run <SKILL_DIR>/scripts/notion_page_changes.py <page id> <watermark>
```

It prints the blocks edited since the watermark, each unchanged ancestor as one
marked line of context, and, on a page `comment_pages` covers, any comment left
since the watermark under the block it sits on, with images and files named rather than linked. A page that
has been appended to weekly for a year comes back as its newest section. Unlike
the adapters its stdout is content, so it reads the register and **refuses a
page under a covered location**, one under no open location when the register
lists them, or one it cannot place, before printing anything; those stay the
`notion` adapter's. Prefer it to fetching a page
through the MCP server, whose markdown carries every block the page has ever
held and a few hundred characters of signed URL per image. It exits 3 when a
comment request failed or blocks nested too deep to read, and names them on
stderr.

**Writing a block** — for an edit the MCP server cannot send. Its
`update-a-block` tool nests the update under a `type` parameter, so Notion never
sees a `table_row` or `paragraph` key and refuses the call; a table row has no
other route. Write the `PATCH /v1/blocks/{id}` body to a file and send it with
the same credential the readers use:

```
uv run <SKILL_DIR>/scripts/notion_update_block.py <block id> <body.json>
```

A table row's update replaces every cell, so list the table's children first and
carry over any cell being left alone. It prints only text lengths.

**Comments are a deliberate blind spot.** On a page outside `comment_pages` a
comment is not asked for, and a comment left on a page nobody edited moves no
edit time, so no search returns the page, listed or not. List a page under
`comment_pages` where its comments are the content — a review thread, a page
whose decisions are made in the margin — and say when a sync's completeness
rests on comments elsewhere; only Notion's webhooks report those.

### What each adapter's run leaves for the gate

Its receipt lists the batches below, each named as its digest will be. The
sweep's and the mail adapter's output file is the one batch of their run, of
kind `pages` and `mail`.

**Chat** writes one raw file per conversation, each one batch, named by the
conversation's id. When it reports
`0 conversation(s) with new messages` it prints `skip the gate`.

**Notion** writes one side file per changed page, and its export holds only a
placeholder per page naming it by id and edit time, since a title can be a
person's name. A batch is the pages of one location, named by the location's
id, and the pages under no listed location are one batch, `unlisted`. When
nothing changed it
prints `Nothing to digest: skip the gate.`, writes nothing to its folder, and a
quiet window costs Notion API calls and no model tokens. Its watermark is
**inclusive at the minute**, because Notion stamps edits to the minute (rule 2's
exception). **A gap withholds the watermark.** An unreadable location, a
database that couldn't be queried, a page that couldn't be rendered, a search
result that couldn't be placed, or a walked tree deeper than `max_depth` makes
the run exit 3 without printing a new watermark. Keep the old watermark, record
the gap in the watermark note, and let the next run re-cover the window. This is
rule 3 applied correctly: the watermark advances when nothing *changed*, not
when something went unread.

The adapter covers only the listed locations. **The rest of the workspace is the
sweep adapter's**, and it runs as a script for the same reason. A sweep paged
through the MCP server shares one result stream with the record-dense locations,
so a guard withholding their results also stalls the pagination running through
them, and a retry after the refusal reads as a workaround. The sweep searches
over the REST API instead and places each result by its parent chain. A result
under a covered location is only counted, and one under no open location in a
default-deny register only named by id, since the export adapter reads both;
everything else lands in the manifest and is read into the same file. It takes its
exclusions from the covered source it names with `covered_by`, so the register
lists them once. It shares the export's minute-inclusive watermark, and a result
it cannot place withholds the watermark, since it might be record-dense.

**Fathom** writes one meeting file per meeting, each one batch named as its
file is, with the
transcript **verbatim** beside the recap; `references/transcripts.md` has the
measurements and how to read one. The export holds a placeholder per meeting
naming its file, recording id and recorded date. When nothing is ready it prints
`Nothing to digest: skip the gate.` and writes no meeting files. With
`--count-only` the meetings are only counted, no transcript is requested, and
neither the ledger nor the watermark advances. A listing page that could not be
read withholds the watermark and the ledger, like a Notion gap. A transcript that
could not be read, other than one not found, is a gap that takes the run back:
the meeting files it wrote are removed, no export is written, and the next run
re-covers the window. Fathom keeps the original, so a later question re-fetches
one meeting by recording id ("Reading one item") rather than relying on a pile
at rest.

### When an adapter cannot run

Its prerequisites are reported at session start and by
`/dan-knowledge-base:setup`. Do not work around a missing one — skip that
source, finish the rest of the sync, and **record the skip in the watermark
note** (rule 4). Distinguish two cases, because they have different remedies: no
credential at all means setup was never done; a credential present and rejected
means it expired and needs a fresh sign-in.

## References

- `references/note-types.md` — accumulators, snapshots, logs, mirrors, queues
- `references/sweep-economics.md` — why the sweep costs more than the writing
- `references/distilling-at-scale.md` — one writer per note when several agents distill
- `references/adding-a-source.md` — interrogating a new source before trusting it
- `references/configuring-sources.md` — where per-repo configuration lives
- `references/chat-sources.md` — chat, and the split that makes it safe
- `references/digest-brief.md` — what a digest keeps, passed to the covered gate
- `references/transcripts.md` — reading a meeting transcript when distilling
