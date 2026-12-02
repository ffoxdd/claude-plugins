#!/usr/bin/env python3
"""Moves a knowledge base's raw intake out of the repository, into its state directory.

A knowledge base whose register keeps intake in the repository (`layout.inbox`,
`inbox` by default) is moved to `<intake home>/<intake_name>/`
(`configuration.intake_home`), and its register rewritten to declare
`"intake": "state"`, the `intake_name` and the `intake_id` that claims the
folder, without `inbox` or `processed`:

    python3 migrate_intake.py [--intake-name NAME] [--dry-run]

run from inside the knowledge base. `NAME` defaults to the register's own
`layout.intake_name`, else the repository directory's name.

It refuses to run when the register declares a `session.required_variable`
this session does not set. It reads no intake, so it needs no covered session
otherwise.

**The folder is claimed before anything moves.** The register's `intake_name`
and a new random `intake_id` are written into the register first, and the
folder then gets a claim marker holding that id (`configuration.claim_problem`).
A folder another knowledge base claimed, or one holding files and no claim, is
refused before anything is written, dry run included: choose another
`--intake-name`. A run resuming a move it started finds its own claim and goes
on.

**It renames every entry to a name that carries nothing**, as the intake home
requires, before moving it: a file becomes `migrated-<n>` with a leading
`YYYYMMDD_` date kept when its name had one, and its extension, lowercased, when
that is short and alphanumeric (`20260301_migrated-7.md`); a directory becomes
`migrated-<n>` and its contents are renamed the same way, unless it is
`processed`, `digests` or a declared source's folder. `<n>` continues from the
highest number already in either place, so neither a resumed run nor a later
one collides. A file's description is gone from its name; the covered gate reads
the file to say what it is.

**It never opens an intake file.** Each entry is moved with a rename, which carries the
file without reading it; a directory already at the destination is merged into,
entry by entry. An entry whose name is already taken at the destination by
something else, or one the platform will not rename there (another filesystem),
is left where it is and counted, and the register is then left unchanged. It
prints counts and directories, never an entry's name, since a filename can
carry a meeting's title.

**It is idempotent.** The register is rewritten only once the repository's
intake directory holds nothing but its `.gitkeep`, so a run that stops part-way
leaves the register still naming the in-repository intake, every file in one of
the two places, and the next run finishes the move. A register that already
declares the state layout has its repository `inbox/` emptied the same way, and
an empty one is a run with nothing to do. The `.gitkeep` and the `.gitignore`
rule for `inbox/` stay; they are tracked files, for a commit to remove.

A processed directory other than the intake directory's own `processed/`
folder is refused: the state layout fixes it there.
"""

import argparse
import itertools
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import configuration

KEPT_IN_REPOSITORY = ".gitkeep"

# Names the renaming leaves as they are: the run marker an adapter leaves, and a
# name an earlier run already made.
OPAQUE_FILE = re.compile(r"(?:\d{8}_)?migrated-\d+(?:\.[a-z0-9]{1,8})?")
OPAQUE_DIRECTORY = re.compile(r"migrated-\d+")
MIGRATED_NUMBER = re.compile(r"migrated-(\d+)")
UNCHANGED_FILES = (".incomplete",)


class Refused(Exception):
    """Why nothing more is moved."""


def main(argv=None, environ=None):
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--intake-name", help="the knowledge base's folder under the intake home")
    parser.add_argument("--dry-run", action="store_true", help="report the plan without moving anything")
    arguments = parser.parse_args(argv)

    try:
        lines = migrate(arguments.intake_name, arguments.dry_run, environ)

    except (Refused, configuration.ConfigurationError) as refusal:
        print(f"migrate_intake: {refusal}", file=sys.stderr)

        return 1

    for line in lines:
        print(f"migrate_intake: {line}")

    return 0


def migrate(intake_name, dry_run, environ):
    document, root = configuration.load()
    refuse_without_the_session(environ, configuration.required_session_variable(document))
    register = Path(os.environ.get("KNOWLEDGE_BASE_CONFIG_FILE") or configuration.find())
    layout = document.get("layout") or {}
    source = repository_intake(layout, root)
    name = chosen_name(intake_name, layout, root)

    if layout.get("intake_name") is not None and name != layout["intake_name"]:
        raise Refused(f"the register already names the intake folder {layout['intake_name']!r}; "
                      "renaming it is done by hand; nothing was moved")

    claim = {"intake_name": name, "intake_id": layout.get("intake_id") or configuration.new_intake_id()}
    state = {**layout, "intake": configuration.STATE_INTAKE, **claim}

    for key in configuration.REPOSITORY_INTAKE_KEYS:
        state.pop(key, None)

    try:
        target = configuration.intake_directory({"layout": state}, root)

    except configuration.ConfigurationError as refusal:
        raise Refused(f"{refusal} (with --intake-name); nothing was moved") from refusal

    kept = {configuration.PROCESSED_FOLDER, "digests", *document["sources"]}
    numbers = itertools.count(next_number(source, target))

    if dry_run:
        return [f"would claim {target} for this knowledge base",
                f"would rename {made_opaque(source, kept, numbers, rename=False)} entr(ies) to "
                "names that carry nothing",
                f"would move {count_entries(source)} entr(ies) from {source} to {target}",
                f"would rewrite {register} to keep intake there"]

    rewrite_register(register, {**layout, **claim})
    configuration.prepare_intake_directory({"layout": state}, root)

    try:
        renamed = made_opaque(source, kept, numbers)

    except OSError as error:
        raise Refused(f"an entry in {source} could not be renamed ({error.strerror}); "
                      f"{register} still names the in-repository intake; run again") from error

    moved, left = move_entries(source, target, top=True)

    if left:
        raise Refused(f"moved {moved} entr(ies) to {target}; {left} could not be moved, because "
                      "the name is taken there or the destination is on another filesystem, "
                      f"so {register} still names the in-repository intake. Resolve those by "
                      "hand and run again")

    rewritten = rewrite_register(register, state)

    return [f"renamed {renamed} entr(ies) to names that carry nothing",
            f"moved {moved} entr(ies) from {source} to {target}",
            f"rewrote {register} to keep intake there" if rewritten
            else f"{register} already keeps intake there"]


def refuse_without_the_session(environ, variable):
    if variable and not environ.get(variable):
        raise Refused(f"this knowledge base is handled only in a session that sets {variable}, "
                      "and it is unset here; nothing was moved")


def repository_intake(layout, root):
    """The in-repository intake directory to empty, refusing a processed directory
    a state layout could not hold where it is."""
    inbox = layout.get("inbox") or configuration.DEFAULT_INBOX
    source = configuration.path_within(root, inbox)
    processed = layout.get("processed")

    if processed is not None and \
            configuration.path_within(root, processed) != source / configuration.PROCESSED_FOLDER:
        raise Refused(f'the register\'s "layout.processed" is {processed!r}, not {inbox}/'
                      f"{configuration.PROCESSED_FOLDER}, and a state intake keeps processed intake "
                      f"in its {configuration.PROCESSED_FOLDER}/ folder; move that directory by hand "
                      "first; nothing was moved")

    return source


def chosen_name(intake_name, layout, root):
    name = intake_name or layout.get("intake_name") or configuration.default_intake_name(root)
    problem = configuration.intake_name_problem(name)

    if problem:
        raise Refused(f"the intake name {name!r} {problem}; nothing was moved")

    return name


def next_number(*trees):
    """One more than the highest `migrated-<n>` already in any of the trees, so a
    new name collides with none. Reads names only."""
    highest = 0

    for tree in trees:
        for _, directories, files in os.walk(tree):
            for name in (*directories, *files):
                found = MIGRATED_NUMBER.search(name)

                if found:
                    highest = max(highest, int(found.group(1)))

    return highest + 1


def made_opaque(directory, kept, numbers, rename=True, top=True):
    """How many entries beneath `directory` are (or, without `rename`, would be)
    renamed in place to a name that carries nothing. Nothing is opened."""
    renamed = 0

    try:
        entries = sorted(os.scandir(directory), key=lambda entry: entry.name)

    except FileNotFoundError:
        return 0

    for entry in entries:
        if (top and entry.name == KEPT_IN_REPOSITORY) or entry.name in UNCHANGED_FILES:
            continue

        if is_plain_directory(entry.path):
            path = entry.path

            if entry.name not in kept and not OPAQUE_DIRECTORY.fullmatch(entry.name):
                path = os.path.join(directory, f"migrated-{next(numbers)}")
                renamed += 1

                if rename:
                    os.rename(entry.path, path)

            renamed += made_opaque(path if rename else entry.path, kept, numbers, rename, top=False)

        elif not OPAQUE_FILE.fullmatch(entry.name):
            renamed += 1

            if rename:
                os.rename(entry.path, os.path.join(directory, opaque_file_name(entry.name, next(numbers))))

    return renamed


def opaque_file_name(name, number):
    """`[YYYYMMDD_]migrated-<number>[.ext]`: the name's leading date and its short
    alphanumeric extension, lowercased, and nothing else of it."""
    date = re.match(r"(\d{8})(?!\d)", name)
    extension = Path(name).suffix.lower()
    extension = extension if re.fullmatch(r"\.[a-z0-9]{1,8}", extension) else ""

    return f"{date.group(1) + '_' if date else ''}migrated-{number}{extension}"


def count_entries(source):
    try:
        return sum(1 for entry in os.scandir(source) if entry.name != KEPT_IN_REPOSITORY)

    except OSError:
        return 0


def move_entries(source, target, top=False):
    """(moved, left) after renaming every entry of `source` into `target`, merging
    into a directory already there. Nothing is opened; a link is moved as itself."""
    moved = left = 0

    try:
        entries = sorted(os.scandir(source), key=lambda entry: entry.name)

    except FileNotFoundError:
        return 0, 0

    for entry in entries:
        if top and entry.name == KEPT_IN_REPOSITORY:
            continue

        destination = Path(target) / entry.name

        if os.path.lexists(destination):
            if is_plain_directory(entry.path) and is_plain_directory(destination):
                inner_moved, inner_left = move_entries(entry.path, destination)
                moved, left = moved + inner_moved, left + inner_left
                remove_if_empty(entry.path)

            else:
                left += 1

            continue

        try:
            os.rename(entry.path, destination)
            moved += 1

        except OSError:
            left += 1

    return moved, left


def is_plain_directory(path):
    return os.path.isdir(path) and not os.path.islink(path)


def remove_if_empty(path):
    try:
        os.rmdir(path)

    except OSError:
        pass


def rewrite_register(register, state):
    """Rewrites the register's layout to `state`, keeping every other member and
    its order; False when it already says so."""
    document = json.loads(Path(register).read_text(encoding="utf-8"))
    layout = document.get("layout") if isinstance(document.get("layout"), dict) else {}

    if layout == state:
        return False

    document["layout"] = state
    staged = Path(register).with_name(Path(register).name + ".migrating")
    staged.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    os.replace(staged, register)

    return True


def utf8_streams():
    """Claude Code reads stdout and stderr as UTF-8; left to the locale, a Windows
    Python would encode them with the console code page and raise on the first
    character it lacks — a bullet, an em dash, an emoji in a page title."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    utf8_streams()
    sys.exit(main())
