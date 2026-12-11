#!/usr/bin/env python3
"""Where a knowledge base's root and notes are, and what a note declares.

The scripts that work on a knowledge base's notes rather than its intake run in
its root, the directory holding its register, and refuse anywhere else: every
path they print or take is relative to it. This module is that shared ground,
so each script finds the root, the notes directory and a note's frontmatter the
same way.
"""

import json
import subprocess
from pathlib import Path, PurePosixPath

import configuration

DEFAULT_NOTES_DIRECTORY = "notes"

EXIT_REFUSED = 3


class Refused(Exception):
    """Why a command did nothing. Carries every reason found, so one run names
    them all."""

    status = EXIT_REFUSED

    def __init__(self, *reasons):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def git(root, *arguments):
    return subprocess.run(["git", *arguments], cwd=str(root), capture_output=True, text=True)


def knowledge_base_root():
    root = Path.cwd().resolve()

    if (root / configuration.CONFIG_FILENAME).is_file():
        return root

    found = configuration.find(root)

    if found is not None:
        raise Refused(f"run from the knowledge base's root, {found.parent}, not a directory below it")

    raise Refused(f"no {configuration.CONFIG_FILENAME} in {root}")


def notes_directory(root):
    """The register's notes directory, relative to the root."""
    register = root / configuration.CONFIG_FILENAME

    try:
        document = json.loads(register.read_text(encoding="utf-8"))

    except (OSError, ValueError) as error:
        raise Refused(f"cannot read {configuration.CONFIG_FILENAME}: {error}")

    layout = document.get("layout") if isinstance(document, dict) else None
    problem = configuration.layout_problem(layout)

    if problem:
        raise Refused(f"{configuration.CONFIG_FILENAME} {problem}")

    value = (layout or {}).get("notes") or DEFAULT_NOTES_DIRECTORY
    resolved = configuration.path_within(root, value)

    return PurePosixPath(resolved.relative_to(root).as_posix())


def tracked_notes(root, notes):
    """Every path git tracks under the notes directory, spelled as committed."""
    listed = git(root, "ls-files", "-z", "--", str(notes))

    return frozenset(filter(None, listed.stdout.split("\0")))


def frontmatter(path):
    """A note's frontmatter as key to value, quotes around a value removed. A
    key given twice keeps its first value; a note without frontmatter has none."""
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")

    if not text.startswith("---\n"):
        return {}

    end = text.find("\n---", 3)
    values = {}

    for line in text[4:end if end != -1 else len(text)].splitlines():
        key, separator, value = line.partition(":")

        if separator:
            values.setdefault(key.strip(), value.strip().strip("'\""))

    return values


def note_type(path):
    """The `note-type` in a note's frontmatter, or None."""
    return frontmatter(path).get("note-type")
