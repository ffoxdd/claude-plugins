#!/usr/bin/env python3
"""Does the mechanical steps of distilling one batch with several reader agents.

`skills/knowledge-base/references/distilling-at-scale.md` is the procedure: each
reader owns a disjoint set of notes, edits copies of them in
`scratch/readers/<name>/`, and the orchestrating session checks every reader
before any note reaches the checkout. Every check there that needs no judgment
is here, so the session runs a command and reads its verdict rather than doing
each one by hand and possibly skipping one.

    fan_out.py prepare <plan.json> [--clear]
    fan_out.py check
    fan_out.py reset <reader>
    fan_out.py replace <reader> [<readers.json>]
    fan_out.py bring-in
    fan_out.py finish

Every command runs in the knowledge base's root, the directory holding its
register, and refuses anywhere else: every path in the procedure, the ignore
rule and the readers' permission rule included, is relative to it.

The plan the session writes names the batch and each reader's brief:

    {"items": ["<absolute path>", ...],
     "readers": [{"name": "<slug>", "notes": ["notes/x.md", ...],
                  "items": ["<absolute path>", ...]}, ...]}

`replace` takes a file of the same shape with only "readers", whose note sets
partition the replaced reader's set exactly; without one, the reader is run
again as its own replacement, which is how a more capable model takes it over.

Beside its note copies a reader writes exactly two files: `returned.md`, prose
for the session that is never parsed here, and `account.json`:

    {"read": ["<item path>", ...], "exposed": ["<item path>", ...],
     "refused": [{"path": "<path>", "operation": "read" | "write"}, ...]}

The state between commands is `fan-out.json` in the git directory, where
`git rev-parse --git-path fan-out.json` puts it: the base commit, the batch,
each reader's brief and failures, and every item found exposed. It is kept out
of `scratch/readers/` because readers may write anywhere there, and a reader
that rewrote a note set would have bring-in copy whatever it chose. It is
validated again on every load all the same, as a plan is, and a state that
fails is refused rather than acted on.

Everything in a reader's directory is untrusted: a note path is only ever taken
from the plan, a symbolic link there fails its reader and is never followed, and
no git command runs there. Output is one-line statuses naming notes, readers and
items by filename, never the content of a note, an item or a returned file.

Exit status: 0 when the command did what it says (for `check`, every reader
passes and the checkout is the base); 1 when `check` finds readers that must run
again; 2 when the session must stop; 3 when the command refused to act.
"""

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))

import configuration

READERS_DIRECTORY = ("scratch", "readers")

STATE_FILENAME = "fan-out.json"

RETURNED_FILENAME = "returned.md"

ACCOUNT_FILENAME = "account.json"

ACCOUNT_KEYS = {"read", "exposed", "refused"}

REFUSAL_KEYS = {"path", "operation"}

# A reader's name becomes a directory name, so it is held to characters no
# filesystem treats specially, in one case, since two names differing only in
# case are one directory on macOS and Windows. It can never collide with the
# state file.
READER_NAME = re.compile(r"[a-z0-9-]+")

# Each is written once, after the readers, from what they return.
UNOWNABLE_NOTE_TYPES = ("log", "snapshot", "mirror")

# An account lists item paths; one larger than this is not an account.
ACCOUNT_SIZE_LIMIT = 1 << 20

DEFAULT_NOTES_DIRECTORY = "notes"

EXIT_DONE = 0
EXIT_RUN_AGAIN = 1
EXIT_STOP = 2
EXIT_REFUSED = 3


class Refused(Exception):
    """Why a command did nothing. Carries every reason found, so one run names
    them all."""

    status = EXIT_REFUSED

    def __init__(self, *reasons):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class Stopped(Refused):
    """A condition no rerun fixes: the person decides what happens next."""

    status = EXIT_STOP


class UsageParser(argparse.ArgumentParser):
    """argparse exits 2 on a usage error, which here means stop."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"refused: {message}", file=sys.stderr)
        sys.exit(EXIT_REFUSED)


# The knowledge base and its checkout.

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


def git(root, *arguments):
    return subprocess.run(["git", *arguments], cwd=str(root), capture_output=True, text=True)


def head(root):
    result = git(root, "rev-parse", "--verify", "HEAD")

    if result.returncode != 0:
        raise Refused("the checkout has no commit to record as the base")

    return result.stdout.strip()


def repository_prefix(root):
    """The root's path below the work tree's top, as git prints paths."""
    return git(root, "rev-parse", "--show-prefix").stdout.strip()


def uncommitted_changes(root):
    """(status, path) for each change `git status` reports, paths relative to
    the root where they lie under it."""
    result = git(root, "status", "--porcelain", "-z", "--untracked-files=all")

    if result.returncode != 0:
        raise Refused("git status failed in the checkout")

    prefix = repository_prefix(root)
    entries = result.stdout.split("\0")
    changes = []
    index = 0

    while index < len(entries):
        entry = entries[index]
        index += 1

        if not entry:
            continue

        code, path = entry[:2], entry[3:]

        if code[0] in "RC":
            index += 1

        changes.append((code, path[len(prefix):] if path.startswith(prefix) else path))

    return changes


def committed_since(root, base, current):
    result = git(root, "diff", "--name-only", "-z", base, current)

    return [path for path in result.stdout.split("\0") if path]


def checkout_differences(root, base):
    """Why the checkout is not the base, clean: an empty list when it is."""
    differences = []
    current = head(root)

    if current != base:
        names = ", ".join(committed_since(root, base, current)) or "no file"
        differences.append(f"checkout HEAD moved from {base[:12]} to {current[:12]}; changed since: {names}")

    pending = uncommitted_changes(root)

    if pending:
        differences.append("checkout has uncommitted changes: " + ", ".join(path for _, path in pending))

    return differences


def require_checkout_at_base(root, state):
    differences = checkout_differences(root, state["base"])

    if differences:
        raise Stopped(*differences)


# Where things are.

def readers_directory(root):
    return root.joinpath(*READERS_DIRECTORY)


def reader_directory(root, name):
    return readers_directory(root) / name


def note_location(directory, note):
    return directory.joinpath(*PurePosixPath(note).parts)


def remove(path):
    """Deletes a file, a link or a tree, following no link."""
    if path.is_symlink() or path.is_file():
        path.unlink()

    elif path.is_dir():
        shutil.rmtree(str(path))


def filename(item):
    return os.path.basename(item)


def filenames(items):
    return ", ".join(sorted(filename(item) for item in items))


def printable(text):
    """A name read from a reader's directory, kept to one line of output."""
    return "".join(character if character.isprintable() else "?" for character in text)


# The plan.

def load_json(path, what):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    except (OSError, ValueError) as error:
        raise Refused(f"cannot read the {what} {path}: {error}")


def unique(values):
    return list(dict.fromkeys(values))


def string_list(value):
    return isinstance(value, list) and all(isinstance(entry, str) for entry in value)


def item_problem(item):
    if not os.path.isabs(item) or os.path.normpath(item) != item:
        return f"item {item} is not a normalized absolute path"

    if not os.path.isfile(item):
        return f"item {item} does not exist"

    return None


def note_type(path):
    """The `note-type` in a note's frontmatter, or None."""
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")

    if not text.startswith("---\n"):
        return None

    end = text.find("\n---", 3)

    for line in text[4:end if end != -1 else len(text)].splitlines():
        key, separator, value = line.partition(":")

        if separator and key.strip() == "note-type":
            return value.strip().strip("'\"")

    return None


def passes_through_link(root, note):
    location = root

    for part in PurePosixPath(note).parts:
        location = location / part

        if location.is_symlink():
            return True

    return False


def tracked_notes(root, notes):
    """Every path git tracks under the notes directory, spelled as committed."""
    listed = git(root, "ls-files", "-z", "--", str(notes))

    return frozenset(filter(None, listed.stdout.split("\0")))


def note_problem(root, notes, tracked, note):
    path = PurePosixPath(note)

    if path.is_absolute() or "\\" in note or str(path) != note or ".." in path.parts:
        return f"note {note} is not a normalized path relative to the root"

    if path.parts[:len(notes.parts)] != notes.parts or len(path.parts) == len(notes.parts):
        return f"note {note} is not under {notes}/"

    if passes_through_link(root, note):
        return f"note {note} is reached through a symbolic link"

    location = note_location(root, note)

    if not location.is_file():
        return f"note {note} does not exist"

    # A filesystem that ignores case opens one file under two spellings, which
    # would pass as two notes with a writer each; git's spelling is the one.
    if note not in tracked:
        return f"note {note} is not a file git tracks under that spelling"

    kind = note_type(location)

    if kind in UNOWNABLE_NOTE_TYPES:
        return f"note {note} is a {kind}, which no reader owns"

    return None


def parsed_readers(entries, root, notes):
    """Reader records from a plan's "readers", and every problem found in them."""
    if not isinstance(entries, list) or not entries:
        return [], ['"readers" must be a non-empty list']

    readers, problems = [], []
    tracked = tracked_notes(root, notes)

    for entry in entries:
        reader, entry_problems = parsed_reader(entry, root, notes, tracked)
        problems.extend(entry_problems)

        if reader:
            readers.append(reader)

    return readers, problems


def parsed_reader(entry, root, notes, tracked):
    if not isinstance(entry, dict) or set(entry) != {"name", "notes", "items"}:
        return None, ['each reader must be an object with exactly "name", "notes" and "items"']

    name = entry["name"]

    if not isinstance(name, str) or not READER_NAME.fullmatch(name):
        return None, [f"reader name {name!r} is not lowercase letters, digits and hyphens"]

    if not string_list(entry["notes"]) or not entry["notes"]:
        return None, [f"reader {name} must list its notes"]

    if not string_list(entry["items"]):
        return None, [f"reader {name} must list its items"]

    problems = [problem
                for problem in (note_problem(root, notes, tracked, note) for note in entry["notes"])
                if problem]

    return {"name": name, "notes": unique(entry["notes"]), "items": unique(entry["items"])}, problems


def membership_problems(readers):
    """Duplicate names and notes in two sets."""
    problems, names, owners = [], set(), {}

    for reader in readers:
        if reader["name"] in names:
            problems.append(f"reader name {reader['name']} is used twice")

        names.add(reader["name"])

        for note in reader["notes"]:
            if note in owners:
                problems.append(f"note {note} is in the sets of {owners[note]} and {reader['name']}")

            owners.setdefault(note, reader["name"])

    return problems


def coverage_problems(readers, batch, required):
    """Briefs naming items outside the batch, and required items in no brief."""
    batch = set(batch)
    briefed = set()
    problems = []

    for reader in readers:
        outside = set(reader["items"]) - batch
        briefed |= set(reader["items"])

        if outside:
            problems.append(f"reader {reader['name']} lists items outside the batch: {filenames(outside)}")

    missing = set(required) - briefed

    if missing:
        problems.append(f"items in no reader's brief: {filenames(missing)}")

    return problems


def parsed_plan(plan, root, notes):
    if not isinstance(plan, dict) or set(plan) != {"items", "readers"}:
        raise Refused('the plan must be an object with exactly "items" and "readers"')

    if not string_list(plan["items"]):
        raise Refused('the plan\'s "items" must be a list of paths')

    batch = unique(plan["items"])
    readers, problems = parsed_readers(plan["readers"], root, notes)
    problems += [problem for problem in map(item_problem, batch) if problem]
    problems += membership_problems(readers)
    problems += coverage_problems(readers, batch, batch)

    if problems:
        raise Refused(*problems)

    return batch, readers


def new_reader(reader, exposed, replacement=False):
    return {
        "name": reader["name"],
        "notes": reader["notes"],
        "items": reader["items"],
        "brief": [item for item in reader["items"] if item not in exposed],
        "attempt": 1,
        "failed_attempts": [],
        "replacement": replacement,
    }


# The state between commands.

def state_path(root):
    """Inside the git directory, which no reader is permitted to write."""
    result = git(root, "rev-parse", "--git-path", STATE_FILENAME)

    if result.returncode != 0:
        raise Refused("the knowledge base is not in a git work tree")

    return root / result.stdout.strip()


STATE_KEYS = {"base", "items", "exposed", "readers"}

READER_KEYS = {"name", "notes", "items", "brief", "attempt", "failed_attempts", "replacement"}


def load_state(root):
    path = state_path(root)

    if readers_directory(root).is_symlink() or not path.is_file() or path.is_symlink():
        raise Refused("no fan-out is in progress here; run prepare first")

    state = load_json(path, "state file")
    problems = state_shape_problems(state) or state_reader_problems(root, state)

    if problems:
        raise Refused(f"the state file {path} fails its checks; nothing was done", *problems)

    return state


def state_shape_problems(state):
    if not isinstance(state, dict) or set(state) != STATE_KEYS or not isinstance(state["base"], str) \
            or not string_list(state["items"]) or not string_list(state["exposed"]) \
            or not isinstance(state["readers"], list) or not state["readers"]:
        return ["it is not a fan-out state"]

    return [f"reader entry {index} is malformed"
            for index, reader in enumerate(state["readers"]) if reader_shape_problem(reader)]


def reader_shape_problem(reader):
    return not (isinstance(reader, dict) and set(reader) == READER_KEYS
                and isinstance(reader["name"], str) and READER_NAME.fullmatch(reader["name"])
                and string_list(reader["notes"]) and reader["notes"]
                and string_list(reader["items"]) and string_list(reader["brief"])
                and isinstance(reader["attempt"], int) and not isinstance(reader["attempt"], bool)
                and isinstance(reader["failed_attempts"], list)
                and isinstance(reader["replacement"], bool))


def state_reader_problems(root, state):
    """The checks the plan passed, run again on what the state now says."""
    notes = notes_directory(root)
    tracked = tracked_notes(root, notes)
    problems = [problem for reader in state["readers"] for note in reader["notes"]
                for problem in [note_problem(root, notes, tracked, note)] if problem]

    return problems + membership_problems(state["readers"])


def save_state(root, state):
    state_path(root).write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def find_reader(state, name):
    for reader in state["readers"]:
        if reader["name"] == name:
            return reader

    raise Refused(f"no reader named {name} in this fan-out")


def make_reader_directory(root, reader):
    """The reader's directory made again from the checkout: a copy of each note
    in its set at the note's own relative path, and nothing else."""
    directory = reader_directory(root, reader["name"])
    remove(directory)
    directory.mkdir(parents=True)

    for note in reader["notes"]:
        copy = note_location(directory, note)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(note_location(root, note)), str(copy))


def print_brief(root, reader):
    directory = reader_directory(root, reader["name"])
    name = reader["name"]
    print(f"reader {name} directory {directory}")
    print(f"reader {name} returned {directory / RETURNED_FILENAME}")
    print(f"reader {name} account {directory / ACCOUNT_FILENAME}")

    for note in reader["notes"]:
        print(f"reader {name} note {note_location(directory, note)}")

    for item in reader["brief"]:
        print(f"reader {name} item {item}")


# prepare

def prepare(root, plan_path, clear):
    notes = notes_directory(root)
    batch, readers = parsed_plan(load_json(plan_path, "plan"), root, notes)
    require_readers_ignored(root)
    require_no_earlier_run(root, clear)
    pending = uncommitted_changes(root)

    if pending:
        raise Refused("the checkout has uncommitted changes: " + ", ".join(path for _, path in pending))

    base = head(root)
    remove(state_path(root))
    remove(readers_directory(root))
    readers_directory(root).mkdir(parents=True)
    state = {"base": base, "items": batch, "exposed": [],
             "readers": [new_reader(reader, set()) for reader in readers]}

    for reader in state["readers"]:
        make_reader_directory(root, reader)

    save_state(root, state)

    for reader in state["readers"]:
        print_brief(root, reader)

    print(f"prepared {len(readers)} readers at base {base}")

    return EXIT_DONE


def require_readers_ignored(root):
    probe = "/".join(READERS_DIRECTORY + ("probe",))

    if git(root, "check-ignore", "-q", probe).returncode != 0:
        raise Refused(f"{probe} is not git-ignored; run scripts/scaffold.py on the root and commit "
                      "the ignore block")


def require_no_earlier_run(root, clear):
    directory = readers_directory(root)

    if directory.is_symlink():
        raise Refused(f"{directory} is a symbolic link")

    if directory.is_dir() and any(directory.iterdir()) and not clear:
        raise Refused(f"{directory} holds what an earlier run left; pass --clear to delete it")

    state = state_path(root)

    if (state.exists() or state.is_symlink()) and not clear:
        raise Refused(f"an earlier run's state file {state} remains; pass --clear to delete it")


# check

class Inspection:
    """What one look at a reader's directory found."""

    def __init__(self):
        self.failures = []
        self.stops = []
        self.exposed = set()


def inspect_reader(root, reader):
    inspection = Inspection()
    directory = reader_directory(root, reader["name"])

    if directory.is_symlink():
        inspection.failures.append("its directory is a symbolic link")
        return inspection

    if not directory.is_dir():
        inspection.failures.append("its directory is missing")
        return inspection

    expected = {PurePosixPath(note).parts for note in reader["notes"]}
    expected |= {(RETURNED_FILENAME,), (ACCOUNT_FILENAME,)}
    found = inspect_entries(directory, expected, inspection)

    for missing in sorted(expected - found):
        inspection.failures.append(f"missing {'/'.join(missing)}")

    if (ACCOUNT_FILENAME,) in found:
        inspect_account(root, reader, directory, inspection)

    return inspection


def inspect_entries(directory, expected, inspection):
    """The expected files present as regular files; anything else is a failure."""
    parents = {parts[:depth] for parts in expected for depth in range(1, len(parts))}
    found = set()

    for current, subdirectories, files in os.walk(str(directory)):
        prefix = Path(current).relative_to(directory).parts

        for name in list(subdirectories):
            relative = prefix + (name,)

            if os.path.islink(os.path.join(current, name)):
                inspection.failures.append(f"symbolic link {printable('/'.join(relative))}")
                subdirectories.remove(name)

            elif relative not in parents:
                inspection.failures.append(f"unexpected directory {printable('/'.join(relative))}")
                subdirectories.remove(name)

        for name in files:
            relative = prefix + (name,)
            mode = os.lstat(os.path.join(current, name)).st_mode

            if stat.S_ISLNK(mode):
                inspection.failures.append(f"symbolic link {printable('/'.join(relative))}")

            elif relative in expected and stat.S_ISREG(mode):
                found.add(relative)

            else:
                inspection.failures.append(f"unexpected file {printable('/'.join(relative))}")

    return found


def read_account(path):
    """The parsed account, or a reason it is not one."""
    with open(str(path), "rb") as handle:
        data = handle.read(ACCOUNT_SIZE_LIMIT + 1)

    if len(data) > ACCOUNT_SIZE_LIMIT:
        return None, "account.json is too large"

    try:
        return json.loads(data.decode("utf-8")), None

    except ValueError:
        return None, "account.json is not JSON"


def account_shape_problem(account):
    if not isinstance(account, dict) or set(account) != ACCOUNT_KEYS:
        return 'account.json must hold exactly "read", "exposed" and "refused"'

    if not string_list(account["read"]) or not string_list(account["exposed"]):
        return 'account.json\'s "read" and "exposed" must be lists of paths'

    if not isinstance(account["refused"], list) or not all(
            isinstance(refusal, dict) and set(refusal) == REFUSAL_KEYS
            and isinstance(refusal["path"], str) and refusal["operation"] in ("read", "write")
            for refusal in account["refused"]):
        return 'account.json\'s "refused" entries must each be a path and an operation, read or write'

    return None


def exposures_listed(account):
    """An account's exposures, read even from one malformed elsewhere: missing
    an exposure costs more than honouring one from a sloppy account."""
    listed = account.get("exposed") if isinstance(account, dict) else None

    if not isinstance(listed, list):
        return set()

    return {os.path.normpath(entry) for entry in listed if isinstance(entry, str) and entry}


def inspect_account(root, reader, directory, inspection):
    account, problem = read_account(directory / ACCOUNT_FILENAME)
    inspection.exposed = exposures_listed(account)
    problem = problem or account_shape_problem(account)

    if problem:
        inspection.failures.append(problem)
        return

    brief = set(reader["brief"])
    listed = {os.path.normpath(item) for item in account["read"] + account["exposed"]}

    if brief - listed:
        inspection.failures.append(f"unaccounted: {filenames(brief - listed)}")

    if listed - brief:
        inspection.failures.append(f"outside its brief: {printable(filenames(listed - brief))}")

    for refusal in account["refused"]:
        judge_refusal(root, directory, refusal, inspection)


def judge_refusal(root, directory, refusal, inspection):
    """A refusal a rerun would meet again stops the session: every refused read,
    since a reader reads its items, its writing rules and other notes, all of
    which a rerun reads again, and a refused write under its own directory. A
    refused write anywhere else is the reader's own failure: it tried to write
    outside its brief, and the permissions did their work."""
    path = refusal["path"] if os.path.isabs(refusal["path"]) else str(root / refusal["path"])

    if refusal["operation"] == "read":
        inspection.stops.append(f"a read of {printable(filename(path))} was refused")
        return

    target = os.path.realpath(path)
    own = os.path.realpath(str(directory))

    if target == own or target.startswith(own + os.sep):
        inspection.stops.append("a write under its own directory was refused")
    else:
        inspection.failures.append("a write outside its directory was refused")


def unexpected_entries(root, state):
    """Entries in scratch/readers/ that belong to no reader: written by one
    outside its own directory, where no reader's check sees it."""
    known = {reader["name"] for reader in state["readers"]}

    return sorted(printable(entry.name) for entry in readers_directory(root).iterdir()
                  if entry.name not in known)


class Round:
    """One run of every check: a line per reader, the reasons to stop, and the
    readers that must run again."""

    def __init__(self):
        self.lines = []
        self.stops = []
        self.again = []

    @property
    def status(self):
        if self.stops:
            return EXIT_STOP

        return EXIT_RUN_AGAIN if self.again else EXIT_DONE


def run_round(root, state):
    """Every check over every reader. Exposures are recorded and the readers they
    cover discarded before anything else is decided, so nothing drawn from an
    exposed item is left behind whatever the verdict."""
    current = Round()
    current.stops += checkout_differences(root, state["base"])
    current.stops += [f"scratch/readers holds {entry}, which is no reader's"
                      for entry in unexpected_entries(root, state)]
    inspections = {reader["name"]: inspect_reader(root, reader)
                   for reader in state["readers"] if not covered_items(reader, state)}
    record_exposures(state, inspections.values())

    for reader in state["readers"]:
        judge_reader(root, state, reader, inspections.get(reader["name"]), current)

    save_state(root, state)

    return current


def covered_items(reader, state):
    return set(reader["brief"]) & set(state["exposed"])


def record_exposures(state, inspections):
    batch = set(state["items"])

    for inspection in inspections:
        for item in sorted(inspection.exposed & batch):
            if item not in state["exposed"]:
                state["exposed"].append(item)


def judge_reader(root, state, reader, inspection, current):
    name = reader["name"]
    covered = covered_items(reader, state)
    stops = inspection.stops if inspection else []

    if covered:
        remove(reader_directory(root, name))

    if stops:
        current.stops += [f"reader {name}: {stop}" for stop in stops]
        current.lines.append(f"reader {name}: stop: {'; '.join(stops)}")

    elif covered:
        current.again.append(name)
        current.lines.append(f"reader {name}: discard-for-exposure: {filenames(covered)}")

    elif inspection.failures:
        judge_own_failure(reader, inspection.failures, current)

    else:
        current.lines.append(f"reader {name}: pass")


def judge_own_failure(reader, failures, current):
    """Counted once per run of the reader, however many times it is checked."""
    name = reader["name"]
    reasons = "; ".join(failures)

    if reader["attempt"] not in reader["failed_attempts"]:
        reader["failed_attempts"].append(reader["attempt"])

    if reader["replacement"]:
        current.stops.append(f"reader {name}, a replacement, failed: {reasons}")
        current.lines.append(f"reader {name}: stop: a replacement failed: {reasons}")

    elif len(reader["failed_attempts"]) >= 2:
        current.again.append(name)
        current.lines.append(f"reader {name}: replace: {reasons}")

    else:
        current.again.append(name)
        current.lines.append(f"reader {name}: rerun: {reasons}")


def report_round(current, state):
    for line in current.lines:
        print(line)

    if state["exposed"]:
        print(f"exposed: {filenames(state['exposed'])}")

    for stop in current.stops:
        print(f"stop: {stop}")

    if current.stops:
        print("result: stop; the readers' directories are kept in scratch/readers")

    elif current.again:
        print(f"result: run again: {', '.join(current.again)}")

    else:
        print("result: every reader passes")


def check(root):
    state = load_state(root)
    current = run_round(root, state)
    report_round(current, state)

    return current.status


# reset and replace

def reset(root, name):
    state = load_state(root)
    reader = find_reader(state, name)
    require_checkout_at_base(root, state)

    if reader["replacement"] and reader["failed_attempts"]:
        raise Stopped(f"reader {name} is a replacement that failed; the session stops")

    if len(reader["failed_attempts"]) >= 2:
        raise Refused(f"reader {name} has failed twice; replace it rather than run it again")

    reader["brief"] = [item for item in reader["items"] if item not in state["exposed"]]
    reader["attempt"] += 1
    make_reader_directory(root, reader)
    save_state(root, state)
    print_brief(root, reader)

    return EXIT_DONE


def replace(root, name, fragment_path):
    state = load_state(root)
    old = find_reader(state, name)
    require_checkout_at_base(root, state)

    if old["replacement"]:
        raise Stopped(f"reader {name} is already a replacement; the session stops")

    entries = [{key: old[key] for key in ("name", "notes", "items")}]

    if fragment_path:
        fragment = load_json(fragment_path, "replacement")

        if not isinstance(fragment, dict) or set(fragment) != {"readers"}:
            raise Refused('a replacement must be an object with exactly "readers"')

        entries = fragment["readers"]

    exposed = set(state["exposed"])
    replacements = [new_reader(reader, exposed, replacement=True)
                    for reader in parsed_replacements(root, state, old, entries)]
    position = state["readers"].index(old)
    state["readers"][position:position + 1] = replacements
    remove(reader_directory(root, name))

    for reader in replacements:
        make_reader_directory(root, reader)

    save_state(root, state)

    for reader in replacements:
        print_brief(root, reader)

    return EXIT_DONE


def parsed_replacements(root, state, old, entries):
    """Readers whose sets partition the old reader's set exactly, with every item
    the batch still holds in some brief."""
    readers, problems = parsed_readers(entries, root, notes_directory(root))
    others = [reader for reader in state["readers"] if reader is not old]
    problems += membership_problems(others + readers)
    replaced = sorted(note for reader in readers for note in reader["notes"])

    if sorted(set(replaced)) != sorted(old["notes"]) or len(replaced) != len(set(replaced)):
        problems.append(f"the replacements' sets must partition {old['name']}'s set exactly")

    live = [item for item in state["items"] if item not in state["exposed"]]
    problems += coverage_problems(others + readers, state["items"], live)

    if problems:
        raise Refused(*problems)

    return readers


# bring-in and finish

def bring_in(root):
    state = load_state(root)
    current = run_round(root, state)
    report_round(current, state)

    if current.status != EXIT_DONE:
        print("refused: notes are brought in only when every reader passes and the checkout is the base")
        return current.status

    owned = []

    for reader in state["readers"]:
        directory = reader_directory(root, reader["name"])

        for note in reader["notes"]:
            shutil.copyfile(str(note_location(directory, note)), str(note_location(root, note)))
            owned.append(note)

    return confirm_brought_in(root, owned)


def confirm_brought_in(root, owned):
    changes = uncommitted_changes(root)
    stray = [path for code, path in changes if code != " M" or path not in owned]

    if stray:
        print(f"stop: after bringing in, the checkout shows changes beyond modified notes: {', '.join(stray)}")
        return EXIT_STOP

    for _, path in changes:
        print(f"changed {path}")

    print(f"brought in {len(owned)} notes, {len(changes)} changed")

    return EXIT_DONE


def finish(root):
    for path, label in ((readers_directory(root), "scratch/readers"),
                        (state_path(root), "the state file")):
        if path.exists() or path.is_symlink():
            remove(path)
            print(f"removed {label}")
        else:
            print(f"nothing to remove: {label} is absent")

    return EXIT_DONE


def parser():
    top = UsageParser(description=__doc__.splitlines()[0])
    commands = top.add_subparsers(dest="command", parser_class=UsageParser)
    commands.required = True

    prepare_command = commands.add_parser("prepare", help="check the plan and make each reader's directory")
    prepare_command.add_argument("plan")
    prepare_command.add_argument("--clear", action="store_true",
                                 help="delete what an earlier run left in scratch/readers")

    commands.add_parser("check", help="check every reader and the checkout")

    reset_command = commands.add_parser("reset", help="discard a reader and make its directory again")
    reset_command.add_argument("reader")

    replace_command = commands.add_parser("replace", help="replace a reader that failed twice")
    replace_command.add_argument("reader")
    replace_command.add_argument("readers", nargs="?", help="a file of readers splitting its set")

    commands.add_parser("bring-in", help="copy every reader's notes into the checkout")
    commands.add_parser("finish", help="delete scratch/readers")

    return top


def run(arguments):
    root = knowledge_base_root()

    if arguments.command == "prepare":
        return prepare(root, arguments.plan, arguments.clear)

    if arguments.command == "check":
        return check(root)

    if arguments.command == "reset":
        return reset(root, arguments.reader)

    if arguments.command == "replace":
        return replace(root, arguments.reader, arguments.readers)

    if arguments.command == "bring-in":
        return bring_in(root)

    return finish(root)


def main(argv=None):
    arguments = parser().parse_args(argv)

    try:
        return run(arguments)

    except configuration.ConfigurationError as error:
        print(f"refused: {error}")
        return EXIT_REFUSED

    except Refused as refusal:
        verb = "stop" if refusal.status == EXIT_STOP else "refused"

        for reason in refusal.reasons:
            print(f"{verb}: {reason}")

        return refusal.status

    except Exception as error:
        # Python would exit 1 on its own, which here means "run the readers
        # again"; a failure nobody planned for is the person's to look at. The
        # exception's type is named and its text is not, since that text may
        # quote what a file holds.
        print(f"stop: the command failed with {type(error).__name__}; nothing further was done")
        return EXIT_STOP


def utf8_streams():
    """Claude Code reads output as UTF-8; a Windows console code page would
    raise on the first character it lacks."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    utf8_streams()
    sys.exit(main())
