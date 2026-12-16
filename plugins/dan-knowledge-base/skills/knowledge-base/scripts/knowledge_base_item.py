#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
# Run with `uv run`, which picks the interpreter from the block above rather than
# from PATH; `bin/knowledge-base-item` does. 3.10 is the floor for the reason
# transport_security.py gives. The code itself stays importable by 3.9, which the
# test suite may run it under.
"""List a source's items, or fetch one of them, outside a sync.

`knowledge-base-item`, the command on PATH, runs this. A sync exports
everything since a watermark; this reads one item, for a question about one
meeting or one page, and moves no ledger, no watermark and no intake.

    knowledge-base-item list --source <name> --since <time> [--until <time>]
    knowledge-base-item fetch --source <name> --item <id> --to <path>
                              [--since <time>] [--until <time>]

Times are ISO-8601 with a timezone (`2026-12-01T00:00:00Z`).

**`list`** prints one line per item, `<item id>\\t<time>`, oldest first, then
`<n> item(s) listed`, with `, <m> excluded` when the source's standing
exclusions left some out. An id and a time only: no title, name or content. It
writes nothing anywhere.

**`fetch`** writes the whole item's raw text to `--to`, owner-only: a
meeting's summary, action items and transcript (requested whatever the
source's `transcripts` says, and a summary not ready yet said so), or a Notion
page whole, its location line naming the source. It is one item read whole,
which a sync's output for the same item may not be: a sync leaves out a
meeting's transcript when the source asks, and a sweep writes only a page's
changed blocks. It prints
`fetched <id>: <n> lines`. `--to` must be a new `.md` file directly inside the
existing directory KNOWLEDGE_BASE_ITEM_DIRECTORY names; anything else is
refused before any request. That rule is the command's only guard on where raw
text goes, and any caller can set the variable, so `fetch` is for a covered
runner, which sets it to a directory of its own; where the organization's
command guard is installed, it refuses `fetch` in an uncovered session.

**The source is read from one file** (`configuration.item_source_file`):
KNOWLEDGE_BASE_CONFIG_FILE as given, when it is set, register or definitions
file alike; else the one register at or above the working directory that
declares the source, several being refused; else the machine's source
definitions, `<configuration home>/sources.json` or the file
KNOWLEDGE_BASE_SOURCES_FILE names. So one item can be read from any project,
inside a knowledge base or not. Of every file it reads, the item mode reads the
`sources` object and ignores every other key, validating nothing else; a file
that is not a readable JSON object holding one is refused, by path
(`configuration.declared_sources`). It uses no ledger.

Neither mode applies a register's session requirement: a listing is ids and
times, and a fetch writes only where its covered caller points it. Every other
refusal the adapter makes still applies: the interpreter's TLS, the
credential, the source's own settings.

Each source's item mode is the pair of functions `ITEM_MODES` holds for its
entry's `adapter`:

  * `fathom`: an item is a recording id. `list` reads the meetings created in
    the window; a meeting with an invitee at one of `excluded_invitee_domains`
    is counted as excluded. `fetch` finds the recording in the window (by
    default the seven days up to `--until`, or up to now), refuses an excluded
    meeting before requesting its transcript, and always requests the
    transcript. Both refuse a window reaching past `max_lookback_days`, as the
    sync does.
  * `notion` (a covered source) and `notion-sweep`: an item is a page id.
    `list` places each page the search finds edited in the window as the
    source's sync does, and counts as excluded what that sync leaves to the
    other: readable pages for a covered source, covered and unlisted ones for a
    sweep. `fetch` renders the page by id, with no placement, since the covered
    run is where a page under a covered location may be read; the window is
    ignored. Only a 400 or 404 on the page itself is `no item <id>`; a failure
    while rendering its blocks is `the page could not be rendered: ...`.

Any other adapter has no item mode, and both modes refuse it.

Exit status: 0 done; 1 refused or failed, with one line on stderr that carries
no item content.
"""

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, NamedTuple, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import configuration
import fathom_credential
import fathom_export
import file_modes
import notion_credential
import notion_search
from notion_api import ExportError, Gaps, Notion, floor_to_minute, format_time, parse_time
from notion_export import page_text
from transport_security import InterpreterRefused

PROGRAM = "knowledge-base-item"

DIRECTORY_VARIABLE = "KNOWLEDGE_BASE_ITEM_DIRECTORY"

ITEM_ID = re.compile(r"[A-Za-z0-9_.-]+")

DEFAULT_FATHOM_FETCH_DAYS = 7


class ItemRefused(Exception):
    """A refusal or failure, worded for the one stderr line."""


class Window(NamedTuple):
    since: datetime
    until: datetime


class Listing(NamedTuple):
    """Each listed item as (id, time), and how many the exclusions left out."""
    items: list
    excluded: int


class Bounds(NamedTuple):
    """`--since` and `--until` as given, for a fetch to read or to ignore."""
    since: Optional[str]
    until: Optional[str]


class Declared(NamedTuple):
    """The source as the file it was resolved from declares it: its name, its
    entry, and every source in that file, for an entry that names another."""
    name: str
    entry: dict
    sources: dict

    def sibling(self, name):
        return configuration.source_entry({"sources": self.sources}, name)


class ItemMode(NamedTuple):
    """A source's item mode: `list_items(declared, window)` returns a Listing,
    and `fetch_item(declared, identifier, bounds)` the item's text."""
    list_items: Callable
    fetch_item: Callable


# ---------------------------------------------------------------------------
# Fathom


def fathom_client(source):
    return fathom_export.Fathom.from_source(source, fathom_credential.api_key(source))


def meetings_in_window(fathom, window):
    """Each meeting created after `since` and at or before `until`, once, with
    its creation time."""
    seen = set()

    try:
        for meeting in fathom.meetings_created_after(window.since):
            identifier = fathom_export.recording_id(meeting)

            # A meeting can move between cursor pages while they are read.
            if identifier is not None and identifier in seen:
                continue

            seen.add(identifier)
            created = created_time(meeting)

            if created <= window.until:
                yield meeting, identifier, created

    except ExportError as error:
        raise ItemRefused(f"the meeting listing stopped part-way: {error}") from None


def created_time(meeting):
    try:
        created = parse_time(meeting.get("created_at") or "")

    except ValueError:
        created = None

    if created is None or created.tzinfo is None:
        raise ItemRefused("a listed meeting carries no readable creation time")

    return created


def within_lookback(source, window, since_given=True):
    """Refuses a window starting further back than the source's
    `max_lookback_days`, compared as the sync compares it
    (`fathom_export.days_past_lookback`, in whole days): listing it pages the
    whole account at Fathom's heavy-request rate."""
    limit = fathom_export.hours_setting(source, "max_lookback_days",
                                        fathom_export.DEFAULT_MAX_LOOKBACK_DAYS)
    days = fathom_export.days_past_lookback(window.since, limit)

    if days is None:
        return

    start = "--since is" if since_given else "the default window reaches"
    raise ItemRefused(f"{start} {days} days back, past the source's max_lookback_days of "
                      f"{limit:g}; narrow the window")


def list_fathom(declared, window):
    source = declared.entry
    within_lookback(source, window)
    excluded_domains = fathom_export.excluded_domains(source)
    items = []
    excluded = 0

    for meeting, identifier, created in meetings_in_window(fathom_client(source), window):
        if fathom_export.has_excluded_invitee(meeting, excluded_domains):
            excluded += 1

        elif identifier is None:
            raise ItemRefused("a listed meeting carries no recording id")

        else:
            items.append((identifier, created))

    return Listing(items, excluded)


def fetch_fathom(declared, identifier, bounds):
    source = declared.entry
    window = read_window(bounds, default_days=DEFAULT_FATHOM_FETCH_DAYS)
    within_lookback(source, window, since_given=bounds.since is not None)
    excluded_domains = fathom_export.excluded_domains(source)
    fathom = fathom_client(source)
    meeting = next((meeting for meeting, found, _ in meetings_in_window(fathom, window)
                    if found == identifier), None)

    if meeting is None:
        raise ItemRefused(f"no item {identifier} in the window; widen --since")

    if fathom_export.has_excluded_invitee(meeting, excluded_domains):
        raise ItemRefused(f"{identifier} is excluded by the register")

    try:
        section = fathom_export.Transcripts(fathom, requested=True).section(meeting)

    except fathom_export.TranscriptGap as error:
        raise ItemRefused(f"the transcript could not be read: {error}") from None

    return fathom_export.meeting_text(meeting, section)


# ---------------------------------------------------------------------------
# Notion


def notion_client(source):
    return Notion.from_source(source, notion_credential.authorization(source))


def notion_changes(source, covered, opened, window):
    gaps = Gaps()
    changes = notion_search.changes_since(notion_client(source), covered, floor_to_minute(window.since),
                                          gaps, open_locations=opened)

    if gaps:
        raise ItemRefused(f"the listing is incomplete: {gaps.messages[0]}")

    return changes


def pages_until(items, until):
    return [item for item in items
            if item.get("object") == "page" and parse_time(item["last_edited_time"]) <= until]


def page_listing(listed, excluded, until):
    return Listing([(item["id"], parse_time(item["last_edited_time"]))
                    for item in pages_until(listed, until)],
                   len(pages_until(excluded, until)))


def list_notion_covered(declared, window):
    """The pages a covered source's sync exports: under a covered location, and
    under none when the source names open locations."""
    source = declared.entry
    changes = notion_changes(source, notion_search.read_locations(source),
                             notion_search.open_locations(source), window)
    covered = [item for items in changes.under.values() for item in items]

    return page_listing(covered + changes.unlisted, changes.readable, window.until)


def list_notion_sweep(declared, window):
    """The pages a sweep reads: those outside every covered location, or under an
    open one when the register names them."""
    listing = notion_search.listed_locations(declared.entry, declared.sibling)
    changes = notion_changes(declared.entry, listing.covered, listing.open, window)
    covered = [item for items in changes.under.values() for item in items]

    return page_listing(changes.readable, covered + changes.unlisted, window.until)


def fetch_notion(declared, identifier, bounds):
    notion = notion_client(declared.entry)

    try:
        page = notion.page(identifier)

    except ExportError as error:
        if error.status in (400, 404):
            raise ItemRefused(f"no item {identifier}") from None

        raise ItemRefused(f"fetching {identifier} failed: {error}") from None

    try:
        return page_text(notion, declared.name, page)

    except ExportError as error:
        raise ItemRefused(f"the page could not be rendered: {error}") from None


# ---------------------------------------------------------------------------
# Dispatch


ITEM_MODES = {
    "fathom": ItemMode(list_fathom, fetch_fathom),
    "notion": ItemMode(list_notion_covered, fetch_notion),
    "notion-sweep": ItemMode(list_notion_sweep, fetch_notion),
}


def item_mode(name):
    """The source, from the file `configuration.item_source_file` resolves, and
    its item mode."""
    sources, _ = configuration.item_source_file(name)
    declared = Declared(name, configuration.source_entry({"sources": sources}, name), sources)
    mode = ITEM_MODES.get(declared.entry.get("adapter")) \
        if isinstance(declared.entry, dict) else None

    if mode is None:
        raise ItemRefused(f"the {name} source has no item mode")

    return declared, mode


def read_time(value, flag):
    try:
        moment = parse_time(value)

    except ValueError:
        raise ItemRefused(f"{flag} is not an ISO-8601 time") from None

    if moment.tzinfo is None:
        raise ItemRefused(f"{flag} has no timezone; end it with Z")

    return moment


def read_window(bounds, default_days=None):
    """The window `bounds` give; a missing `until` is now, and a missing `since`
    is `default_days` before `until`."""
    until = datetime.now(timezone.utc) if bounds.until is None \
        else read_time(bounds.until, "--until")

    if bounds.since is None:
        since = until - timedelta(days=default_days)

    else:
        since = read_time(bounds.since, "--since")

    if until < since:
        raise ItemRefused("--until is before --since")

    return Window(since, until)


def checked_item(identifier):
    if not ITEM_ID.fullmatch(identifier) or not identifier.strip("."):
        raise ItemRefused("an item id is letters, digits, '_', '.' and '-'")

    return identifier


def destination(to):
    """The path `fetch` writes, once it is known to be a new `.md` file directly
    inside the directory KNOWLEDGE_BASE_ITEM_DIRECTORY names."""
    declared = os.environ.get(DIRECTORY_VARIABLE)

    if not declared:
        raise ItemRefused(f"{DIRECTORY_VARIABLE} is not set; fetch writes only into the "
                          "directory it names")

    if not Path(declared).is_dir():
        raise ItemRefused(f"{DIRECTORY_VARIABLE} names no existing directory")

    directory = Path(declared).resolve()
    path = Path(to)

    if path.suffix != ".md":
        raise ItemRefused("--to must end .md")

    if path.absolute().parent.resolve() != directory:
        raise ItemRefused(f"--to must be a file directly inside {DIRECTORY_VARIABLE}")

    resolved = directory / path.name

    if os.path.lexists(resolved):
        raise ItemRefused("--to already exists")

    return resolved


def write_new(path, text):
    """`text` written to a file that did not exist, readable by its owner alone."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)

    with os.fdopen(descriptor, "wb") as handle:
        handle.write(text.encode("utf-8", errors="replace"))


def list_command(arguments):
    window = read_window(arguments)
    declared, mode = item_mode(arguments.source)
    listing = mode.list_items(declared, window)

    for identifier, moment in sorted(listing.items, key=lambda item: (item[1], item[0])):
        print(f"{identifier}\t{format_time(moment)}")

    excluded = f", {listing.excluded} excluded" if listing.excluded else ""
    print(f"{len(listing.items)} item(s) listed{excluded}")


def fetch_command(arguments):
    identifier = checked_item(arguments.item)
    path = destination(arguments.to)
    declared, mode = item_mode(arguments.source)
    text = mode.fetch_item(declared, identifier, Bounds(arguments.since, arguments.until))

    try:
        write_new(path, text)

    except OSError as error:
        raise ItemRefused(f"--to could not be written ({type(error).__name__})") from None

    lines = text.count("\n")
    print(f"fetched {identifier}: {lines} lines")


class Parser(argparse.ArgumentParser):
    """Usage errors exit 1 in one line, as every other refusal does."""

    def error(self, message):
        refuse(message)
        sys.exit(1)


def parser():
    top = Parser(prog=PROGRAM, description=__doc__.splitlines()[0])
    commands = top.add_subparsers(dest="command", required=True, parser_class=Parser)

    listing = commands.add_parser("list", help="list a source's items by id and time")
    listing.add_argument("--source", required=True)
    listing.add_argument("--since", required=True, help="ISO-8601 time with a timezone")
    listing.add_argument("--until", help="ISO-8601 time with a timezone (default: now)")
    listing.set_defaults(run=list_command)

    fetch = commands.add_parser("fetch", help="write one item's raw text to a new file")
    fetch.add_argument("--source", required=True)
    fetch.add_argument("--item", required=True)
    fetch.add_argument("--to", required=True, help=f"a new .md file directly inside "
                                                   f"{DIRECTORY_VARIABLE}")
    fetch.add_argument("--since", help="ISO-8601 time with a timezone (fathom; default: a "
                                       "week ago)")
    fetch.add_argument("--until", help="ISO-8601 time with a timezone (fathom; default: now)")
    fetch.set_defaults(run=fetch_command)

    return top


def refuse(message):
    print(f"{PROGRAM}: {' '.join(str(message).split())}", file=sys.stderr)


def main(argv=None):
    arguments = parser().parse_args(argv)

    # Past parsing, a failure is reported by its message where that message is
    # ours or carries a path and a status only, and by its type otherwise.
    try:
        arguments.run(arguments)

    except (ItemRefused, ExportError, configuration.ConfigurationError,
            fathom_credential.CredentialError, notion_credential.CredentialError,
            InterpreterRefused) as error:
        refuse(error)

        return 1

    except Exception as error:  # noqa: BLE001 — the point is that nothing escapes unreduced
        refuse(f"failed ({type(error).__name__})")

        return 1

    return 0


if __name__ == "__main__":
    fathom_export.utf8_streams()
    file_modes.owner_only()
    sys.exit(main())
