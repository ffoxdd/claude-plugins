#!/usr/bin/env python3
"""Lists the knowledge base's mirrors, for a sync to refresh.

`skills/knowledge-base/references/note-types.md` is the rule: a sync replaces a
mirror whose source document changed since the copy was taken. Finding the
mirrors needs no judgment, so it is here; whether a source changed, and the
read that replaces the copy, are the session's.

    mirrors.py

Run in the knowledge base's root, the directory holding its register; it
refuses anywhere else. Every note git tracks under the register's notes
directory whose `note-type` is `mirror` is one line, sorted by path, its fields
separated by tabs:

    <path relative to the root>	<mirror-of, or ->	<mirrored, or ->

A `mirrored` that is not a YYYY-MM-DD date prints as `-`, so it reads as
undated. No mirrors, no output.

Exit status: 0 when the list was printed, empty or not; 3 when the command
refused to act.
"""

import datetime
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import configuration
from knowledge_base import Refused, frontmatter, knowledge_base_root, notes_directory, tracked_notes

MIRROR_NOTE_TYPE = "mirror"

ABSENT = "-"

ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def mirror_lines(root):
    notes = notes_directory(root)
    lines = []

    for note in sorted(tracked_notes(root, notes)):
        location = root / note

        if location.is_symlink() or not location.is_file():
            continue

        values = frontmatter(location)

        if values.get("note-type") == MIRROR_NOTE_TYPE:
            lines.append(mirror_line(note, values))

    return lines


def mirror_line(note, values):
    source = values.get("mirror-of") or ABSENT
    mirrored = values.get("mirrored", "")

    return "\t".join((note, source, mirrored if is_date(mirrored) else ABSENT))


def is_date(value):
    if not ISO_DATE.fullmatch(value):
        return False

    try:
        datetime.date.fromisoformat(value)

    except ValueError:
        return False

    return True


def main():
    try:
        lines = mirror_lines(knowledge_base_root())

    except configuration.ConfigurationError as error:
        print(f"refused: {error}")
        return Refused.status

    except Refused as refusal:
        for reason in refusal.reasons:
            print(f"refused: {reason}")

        return refusal.status

    for line in lines:
        print(line)

    return 0


def utf8_streams():
    """Claude Code reads output as UTF-8; a Windows console code page would
    raise on the first character it lacks."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    utf8_streams()
    sys.exit(main())
