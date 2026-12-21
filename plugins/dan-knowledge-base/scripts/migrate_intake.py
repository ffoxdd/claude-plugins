#!/usr/bin/env python3
"""Moves a knowledge base's raw intake out of the repository, into its state directory.

A knowledge base whose register keeps intake in the repository (`layout.inbox`,
which must be `inbox`) is moved to `<intake home>/<intake_name>/`
(`configuration.intake_home`), and its register rewritten to declare
`"intake": "state"` and the `intake_name`, without `inbox` or `processed`:

    python3 migrate_intake.py [--intake-name NAME] [--dry-run]
    python3 migrate_intake.py --adopt

run from inside the knowledge base. `NAME` defaults to the register's own
`layout.intake_name`, else the repository directory's name.

It reads no intake, so it runs in any session. The session-start provisioner
runs the same `migrate` for every register on the in-repository layout, and for
a state-layout register whose `inbox/` still holds entries, unless its layout
declares `"intake": "repository"`, which opts out; run by hand, this script
migrates such a register too, rewriting the value.

**Nothing is written until every check has passed**: the folder's claim, that
the intake home is ignored by any git work tree it lies in, that it is on the
repository's filesystem (a rename across filesystems would copy), that the
inbox can be renamed in, and that the register and its directory are writable.
One run at a time: a lock file beside the folder in the intake home, created
exclusively, makes a second run (another session starting at once) stop before
anything, and a lock older than LOCK_STALE_SECONDS is taken to be a crashed
run's. The register is re-read under the lock.

**The register is rewritten first**, to its final form: `intake` and
`intake_name`, nothing that differs between clones, so two clones that each
migrate write the same file. The rewrite replaces only the layout's own keys and
goes through a staged file and a rename, so any other uncommitted edit to the
register survives it. Then the folder is claimed: its marker holds the resolved
path of this repository's root (`configuration.claim_problem`), never
committed. A run that stops after that leaves a state-layout register and the
inbox's remaining entries, which the next run, or session start, moves; while
it is stuck, retention already follows the intake home's `processed/`, and the
entries still in the inbox are moved before retention runs again.

**`--adopt` claims an existing folder** the register already names, for this
repository: when the repository was moved or renamed, or the folder predates
the marker. It writes the marker and nothing else, prints counts only, and
refuses when the marker already names this repository or the folder does not
exist. It is never run automatically.

**It renames every entry to a name that carries nothing**, as the intake home
requires, before moving it: a file becomes `migrated-<n>` with a leading
`YYYYMMDD_` date kept when its name had one, and its extension, lowercased, when
that is short and alphanumeric (`20260301_migrated-7.md`); a directory becomes
`migrated-<n>` and its contents are renamed the same way, unless it is
`processed`, `digests` or a declared source's folder. A declared source's run
receipt, `<source>.<adapter>.run.json`, keeps its name too, so it still holds
that adapter back and keeps the watermark its run printed; the paths inside
it are not rewritten, so an export the move renamed is named there by its old
path. `<n>` continues from the highest number already in either place, so
neither a resumed run nor a later one collides. A file's description is gone
from its name; the covered gate reads the file to say what it is.

**A raw file and its digest stay paired.** In a declared source's folder,
wherever that folder sits (`<source>/`, `digests/<source>/`, under `processed/`
or not), files are keyed by the folder's name and the name's stem, the part
before its last extension: every file sharing a key gets the same new number,
so `chat/x.md` and `digests/chat/x.md` become `chat/migrated-7.md` and
`digests/chat/migrated-7.md`. A name an adapter writes there is already opaque
and kept, in both places (ADAPTER_NAME: a conversation id, `fathom-<recording
id>`, a page id). A run interrupted between the two renames of one pair leaves
that pair split; nothing else does. Renaming changes no file's bytes, and the
release store keys a released digest by the hash of its bytes, not its path, so
a released digest is still released after it is renamed.

**It never opens an intake file.** Each entry is moved with a rename, which
carries the file without reading it; a directory already at the destination is
merged into, entry by entry. An entry whose name is already taken at the
destination, or one the platform will not rename there, is left where it is and
counted, for the next run. It prints counts and directories, never an entry's
name, since a filename can carry a meeting's title. The `.gitkeep` and the
`.gitignore` rule for `inbox/` stay; they are tracked files, for a commit to
remove.

A processed directory other than the inbox's own `processed/` folder, or an
inbox other than `inbox`, is refused: the state layout fixes both.
"""

import argparse
import contextlib
import itertools
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "knowledge-base"
                       / "scripts"))

import configuration
import raw_directory
import run_receipts

KEPT_IN_REPOSITORY = ".gitkeep"

# Names the renaming leaves as they are: the run marker an adapter leaves, and a
# name an earlier run already made.
OPAQUE_FILE = re.compile(r"(?:\d{8}_)?migrated-\d+(?:\.[a-z0-9]{1,8})?")
OPAQUE_DIRECTORY = re.compile(r"migrated-\d+")
MIGRATED_NUMBER = re.compile(r"migrated-(\d+)")
UNCHANGED_FILES = (".incomplete",)

# What the adapters name a file in a source's folder: a conversation id, a
# Fathom recording, a Notion page id. Already opaque, so kept.
ADAPTER_NAME = re.compile(
    r"[CDG][A-Z0-9]{8,}|fathom-[0-9]+|[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")

# A lock older than this was left by a run that did not finish.
LOCK_STALE_SECONDS = 15 * 60


class Refused(Exception):
    """Why nothing more is moved."""


class Busy(Refused):
    """Another run holds the lock."""


@dataclass(frozen=True)
class Migration:
    target: Path
    register: Path
    renamed: int
    moved: int
    rewritten: bool
    files: int = 0

    @property
    def changed_anything(self):
        return bool(self.renamed or self.moved or self.rewritten)

    def lines(self):
        return [f"renamed {self.renamed} entr(ies) to names that carry nothing",
                f"moved {self.moved} entr(ies) to {self.target}",
                f"rewrote {self.register} to keep intake there" if self.rewritten
                else f"{self.register} already keeps intake there"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--intake-name", help="the knowledge base's folder under the intake home")
    parser.add_argument("--dry-run", action="store_true", help="report the plan without moving anything")
    parser.add_argument("--adopt", action="store_true",
                        help="claim the folder the register names for this repository, moving nothing")
    arguments = parser.parse_args(argv)

    try:
        lines = adopt() if arguments.adopt else migrate(arguments.intake_name, arguments.dry_run)

    except (Refused, configuration.ConfigurationError) as refusal:
        print(f"migrate_intake: {refusal}", file=sys.stderr)

        return 1

    for line in lines if isinstance(lines, list) else lines.lines():
        print(f"migrate_intake: {line}")

    return 0


def migrate(intake_name=None, dry_run=False):
    """The migration, as a Migration; the dry run's plan as lines. Raises Refused
    (Busy when another run holds the lock) before anything moves when a check
    fails, and when a move is left part-way."""
    document, root = configuration.load()
    register = register_path()
    layout = document.get("layout") or {}
    name = chosen_name(intake_name, layout, root)

    if dry_run:
        return planned(document, root, register, name)

    with migration_lock(name):
        # Another run may have finished while this one waited to start.
        document, root = configuration.load()

        return migrated(document, root, register, name)


def planned(document, root, register, name):
    layout, source, state, target = plan(document, root, name)
    kept, sources = folders_kept(document)
    numbers = itertools.count(next_number(source, target))

    return [f"would claim {target} for this knowledge base",
            f"would rename {made_opaque(source, kept, numbers, sources, {}, rename=False)} entr(ies) "
            "to names that carry nothing",
            f"would move {count_entries(source)} entr(ies) from {source} to {target}",
            f"would rewrite {register} to keep intake there"]


def migrated(document, root, register, name):
    layout, source, state, target = plan(document, root, name)

    if configuration.keeps_intake_in_state(layout) and not count_entries(source):
        return Migration(target, register, 0, 0, False)

    preflight(source, target, register)
    files = count_files(source)
    kept, sources = folders_kept(document)

    try:
        rewritten = rewrite_register(register, state)

    except OSError as error:
        raise Refused(f"{register} could not be rewritten ({error.strerror}); nothing was moved") from error

    configuration.prepare_intake_directory({"layout": state}, root)
    numbers = itertools.count(next_number(source, target))

    try:
        renamed = made_opaque(source, kept, numbers, sources, {})

    except OSError as error:
        raise Refused(f"an entry in {source} could not be renamed ({error.strerror}); the rest "
                      "moves at the next run") from error

    moved, left = move_entries(source, target, top=True)

    if left:
        raise Refused(f"moved {moved} entr(ies) to {target}; {left} could not be moved, because "
                      "the name is taken there or the platform refused the rename; they stay in "
                      f"{source} for the next run")

    return Migration(target, register, renamed, moved, rewritten, files)


def adopt():
    """Claims the folder the register names for this repository, moving nothing."""
    document, root = configuration.load()
    layout = document.get("layout") or {}
    name = layout.get("intake_name")

    if configuration.intake_name_problem(name):
        raise Refused("the register names no intake folder (layout.intake_name); nothing to adopt")

    target = configuration.state_intake_directory({**layout, "intake": configuration.STATE_INTAKE,
                                                   **{key: None for key in configuration.REPOSITORY_INTAKE_KEYS}},
                                                  root, claimed=False)

    if not target.is_dir():
        raise Refused(f"{target} does not exist; nothing to adopt")

    claimed = configuration.claimant(target)

    if claimed is not None and configuration.names_this_repository(claimed, root):
        raise Refused(f"{target} is already claimed for this repository; nothing to do")

    configuration.establish_state_intake(target, root, adopt=True)

    return [f"claimed {target} for this repository: {count_files(target) - 1} file(s) there, "
            "none moved"]


def count_files(source):
    """The files beneath the inbox but its `.gitkeep`: names only."""
    found = sum(len(names) for _, _, names in os.walk(source))

    return found - (1 if (Path(source) / KEPT_IN_REPOSITORY).exists() else 0)


def register_path():
    return Path(os.environ.get("KNOWLEDGE_BASE_CONFIG_FILE") or configuration.find())


def plan(document, root, name):
    """(layout, source, state, target) for moving this register's intake,
    refusing a folder that cannot be this knowledge base's. `state` is the
    register's final layout: what it held but `inbox`, `processed` and an
    `intake_id` key, which nothing reads, with `intake` and `intake_name`."""
    layout = document.get("layout") or {}
    source = repository_intake(layout, root)

    if layout.get("intake_name") is not None and name != layout["intake_name"]:
        raise Refused(f"the register already names the intake folder {layout['intake_name']!r}; "
                      "renaming it is done by hand; nothing was moved")

    state = {**layout, "intake": configuration.STATE_INTAKE, "intake_name": name}

    for key in (*configuration.REPOSITORY_INTAKE_KEYS, "intake_id"):
        state.pop(key, None)

    try:
        target = configuration.intake_directory({"layout": state}, root)

    except configuration.ConfigurationError as refusal:
        raise Refused(f"{refusal} (with --intake-name); nothing was moved") from refusal

    return layout, source, state, target


def folders_kept(document):
    sources = set(document.get("sources") or {})

    return {configuration.PROCESSED_FOLDER, "digests", *sources}, sources


def preflight(source, target, register):
    """Refuses, before anything is written, a move this run could not finish or
    a register it should not rewrite."""
    refusal = raw_directory.ignore_refusal(target, "the intake directory")

    if refusal:
        raise Refused(f"{refusal}; nothing was moved")

    if source.exists():
        if not os.access(source, os.W_OK):
            raise Refused(f"{source} cannot be renamed in; nothing was moved")

        if os.stat(source).st_dev != os.stat(raw_directory.existing_ancestor(target)).st_dev:
            raise Refused(f"the intake home is on another filesystem than {source}, so a move "
                          "would copy files rather than rename them (XDG_STATE_HOME can place the "
                          "intake home on the repository's filesystem, outside the repository); "
                          "nothing was moved")

    refusal = register_rewrite_refusal(register)

    if refusal:
        raise Refused(f"{refusal}; nothing was moved")


def register_rewrite_refusal(register):
    """Why the register cannot be rewritten, or None: it or its directory, where
    the staged copy is written, is not writable."""
    register = Path(register)

    if not os.access(register, os.W_OK) or not os.access(register.parent, os.W_OK):
        return f"{register} is not writable"

    return None


@contextlib.contextmanager
def migration_lock(name):
    """One migration of a knowledge base at a time: a lock file in the intake
    home, created exclusively, removed when the run ends."""
    home = configuration.intake_home()

    try:
        configuration.make_private_directory(home)

    except OSError as error:
        raise Refused(f"the intake home {home} could not be created ({error.strerror}); "
                      "nothing was moved") from error

    lock = home / f".{name}.migrating"

    if not take(lock):
        raise Busy("another session is moving this knowledge base's intake right now")

    try:
        yield

    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def take(lock):
    """Whether this run created the lock; a stale one is replaced once."""
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            return True

        except FileExistsError:
            try:
                stale = time.time() - os.stat(lock).st_mtime > LOCK_STALE_SECONDS

            except OSError:
                stale = False

            if not stale:
                return False

            with contextlib.suppress(OSError):
                lock.unlink()

        except OSError as error:
            raise Refused(f"the lock {lock} could not be made ({error.strerror}); nothing was moved") from error

    return False


def repository_intake(layout, root):
    """The in-repository intake directory to empty, refusing a processed directory
    a state layout could not hold where it is."""
    inbox = layout.get("inbox") or configuration.DEFAULT_INBOX
    source = configuration.path_within(root, inbox)
    processed = layout.get("processed")

    if source != configuration.path_within(root, configuration.DEFAULT_INBOX):
        raise Refused(f'the register\'s "layout.inbox" is {inbox!r}; the register is rewritten before '
                      f"anything moves, and a resumed run looks for what is left in "
                      f"{configuration.DEFAULT_INBOX}/, so rename it to {configuration.DEFAULT_INBOX}/ "
                      "and its layout.inbox with it first; nothing was moved")

    if processed is not None and \
            configuration.path_within(root, processed) != source / configuration.PROCESSED_FOLDER:
        raise Refused(f'the register\'s "layout.processed" is {processed!r}, not {inbox}/'
                      f"{configuration.PROCESSED_FOLDER}, and a state intake keeps processed intake "
                      f"in its {configuration.PROCESSED_FOLDER}/ folder; move that directory by hand "
                      "first; nothing was moved")

    return source


def chosen_name(intake_name, layout, root):
    name = intake_name or layout.get("intake_name") or configuration.default_intake_name(root)
    problem = configuration.intake_name_problem(name) if name == layout.get("intake_name") \
        else configuration.chosen_intake_name_problem(name)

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


def made_opaque(directory, kept, numbers, sources, pairs, rename=True, top=True):
    """How many entries beneath `directory` are (or, without `rename`, would be)
    renamed in place to a name that carries nothing. Files in a source's folder
    sharing a stem share a number (`pairs`, keyed by folder and stem). Nothing is
    opened."""
    renamed = 0

    try:
        entries = sorted(os.scandir(directory), key=lambda entry: entry.name)

    except FileNotFoundError:
        return 0

    in_a_source = os.path.basename(directory) in sources

    for entry in entries:
        if (top and entry.name == KEPT_IN_REPOSITORY) or entry.name in UNCHANGED_FILES:
            continue

        if is_plain_directory(entry.path):
            path = entry.path

            if entry.name not in kept and not OPAQUE_DIRECTORY.fullmatch(entry.name):
                path = os.path.join(directory, f"migrated-{next(numbers)}")
                renamed += 1

                if rename:
                    rename_onto_nothing(entry.path, path)

            renamed += made_opaque(path if rename else entry.path, kept, numbers, sources, pairs,
                                   rename, top=False)
            continue

        stem = os.path.splitext(entry.name)[0]

        if OPAQUE_FILE.fullmatch(entry.name) or (in_a_source and ADAPTER_NAME.fullmatch(stem)) \
                or is_source_receipt(entry.name, sources):
            continue

        if in_a_source:
            number = pairs.setdefault((os.path.basename(directory), stem), next(numbers))
        else:
            number = next(numbers)

        renamed += 1

        if rename:
            rename_onto_nothing(entry.path, os.path.join(directory, opaque_file_name(entry.name, number)))

    return renamed


def is_source_receipt(name, sources):
    """Whether the name is a run receipt of a declared source, which carries
    only the source's name and an adapter's and keeps it, so the receipt still
    holds its adapter back and still carries the watermark its run printed."""
    return name in {run_receipts.receipt_name(source, adapter)
                    for source in sources for adapter in run_receipts.ADAPTERS}


def rename_onto_nothing(source, destination):
    """`os.rename`, refusing a destination that exists on every platform alike:
    POSIX would replace it silently where Windows raises."""
    if os.path.lexists(destination):
        raise FileExistsError(17, "the new name is taken", destination)

    os.rename(source, destination)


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
            rename_onto_nothing(entry.path, destination)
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
