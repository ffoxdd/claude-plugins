#!/usr/bin/env python3
"""Locates and reads a knowledge base's own register of sources.

This configuration is **per-repository**, which is what makes it different from
the organization vocabulary the dan-work-routing plugin loads. That one is per-person
and the same wherever they work, so a plugin option naming a file is the right
shape for it. This one is not: a person can keep more than one knowledge base,
and which sources feed a given one is a property of that repository — committed
with it, reviewed in its diffs, and already correct for whoever clones it.

So the file is found by walking up from the working directory, the way `.git` is,
rather than being named by a plugin option. Its directory is the knowledge base's
root, which is what every path inside it resolves against.

A leading dot because a knowledge base's root is a place people read and browse —
notes, not source — and a config file they will edit twice a year does not earn a
line in that listing. It is still committed, and the visible `CLAUDE.md` points at
it, so nothing about hiding it costs a newcomer the ability to find it.

    KNOWLEDGE_BASE_CONFIG_FILE
        Read this file instead of searching. For the test suite, and for a
        script run from outside the repository it operates on.

    KNOWLEDGE_BASE_CEILING_DIRECTORY
        A directory the search does not step up into, as git's
        GIT_CEILING_DIRECTORIES: a directory below it is searched up to just
        beneath it, and it and everything above it are not. Unset, the search
        goes to the filesystem root. For the test suite, whose fixtures sit in the
        system temporary directory, where anything may have left a register.

    KNOWLEDGE_BASE_SOURCES_FILE
        The machine's source definitions, read in place of
        `<configuration home>/sources.json`. Only the item mode reads them
        (`item_source_file`); a sync reads its register alone.

**A register may require a session variable**, for a knowledge base that must
sync only inside one kind of session — one whose launcher sets an environment
variable the plugin knows nothing else about:

    "session": {"required_variable": "<NAME>"}

`source` is the call every adapter makes before anything else, so it is where
that requirement is enforced: when the variable is unset or empty, it raises
before any request or write. Without the key, nothing changes. The item mode
(`knowledge_base_item.py`) reads its source through `item_source_file`
instead, which skips the requirement: its listing prints ids and times only,
and its fetch writes only where a covered runner points it. One person may
waive it on their own machine, for a register on the state layout, with an
uncommitted `<configuration home>/<intake_name>.json` holding
`{"session": {"required": false}}`; anything else there waives nothing.

A malformed or missing config raises rather than returning empty. The
dan-work-routing loader deliberately does the opposite, because there a missing file
must never stop a session from starting or widen what a guard permits. Here the
whole failure mode is the other one: a sync that reads no sources does nothing,
successfully, and reports having swept everything it knew about. Silence is the
bug, so the config refuses to be absent quietly.
"""

import json
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import NamedTuple

CONFIG_FILENAME = ".knowledge-base.json"


class ConfigurationError(Exception):
    """Raised when the config is missing, unreadable, or not what it claims."""


def find(start=None):
    """The nearest config file at or above `start`, or None if there is none.

    The walk never steps up into KNOWLEDGE_BASE_CEILING_DIRECTORY, when that is
    set, nor anywhere above it; `start` itself is always looked in."""
    return next(registers_at_or_above(start), None)


def registers_at_or_above(start=None):
    """Every config file at or above `start`, nearest first, within the ceiling
    `find` observes."""
    directory = Path(start or Path.cwd()).resolve()
    ceiling = os.environ.get("KNOWLEDGE_BASE_CEILING_DIRECTORY")
    ceiling = Path(ceiling).resolve() if ceiling else None

    for candidate in (directory, *directory.parents):
        if candidate == ceiling and candidate != directory:
            return

        if (candidate / CONFIG_FILENAME).is_file():
            yield candidate / CONFIG_FILENAME


def load(start=None):
    """The parsed config, plus the root every relative path in it resolves against."""
    override = os.environ.get("KNOWLEDGE_BASE_CONFIG_FILE")
    path = Path(override) if override else find(start)

    if path is None:
        raise ConfigurationError(
            f"No {CONFIG_FILENAME} at or above {Path(start or Path.cwd()).resolve()}. "
            "Run /dan-knowledge-base:init to scaffold one."
        )

    return load_file(path)


def load_file(path):
    """`load` for a file already chosen: the parsed document and its directory."""
    try:
        text = Path(path).read_text(encoding="utf-8")

    except OSError as error:
        raise ConfigurationError(f"Cannot read {path}: {error}") from error

    try:
        document = json.loads(text)

    except json.JSONDecodeError as error:
        raise ConfigurationError(f"{path} is not valid JSON: {error}") from error

    if not isinstance(document, dict):
        raise ConfigurationError(f"{path} is not a JSON object.")

    layout_refusal = layout_problem(document.get("layout"))

    if layout_refusal:
        raise ConfigurationError(f"{path} {layout_refusal}.")

    if "session" in document:
        required_session_variable(document)

    if not isinstance(document.get("sources"), dict):
        raise ConfigurationError(
            f'{path} declares no "sources" object. A config with no sources '
            "would let a sync report success having swept nothing."
        )

    return document, Path(path).parent


LAYOUT_PATHS = ("inbox", "processed", "notes", "watermarks")


def layout_problem(layout):
    """What is wrong with the register's `layout`, or None. Absent or null is no
    layout; every member the scripts read must be the type they read it as."""
    if layout is None:
        return None

    if not isinstance(layout, dict):
        return 'declares a "layout" that is not an object'

    for key in LAYOUT_PATHS:
        if key in layout and layout[key] is not None and \
                (not isinstance(layout[key], str) or not layout[key]):
            return f'declares a "layout.{key}" that is not a path'

    intake_refusal = intake_layout_problem(layout)

    if intake_refusal:
        return intake_refusal

    days = layout.get("retention_days")

    if days is not None and (isinstance(days, bool) or not isinstance(days, (int, float))
                             or days <= 0):
        return 'declares a "layout.retention_days" that is not a number of days above zero'

    return None


def sources(start=None):
    document, _ = load(start)

    return document["sources"]


def required_session_variable(document):
    """The environment variable the register requires a session to set, or None
    when the register has no "session" key. A key that is present, null included,
    must name one."""
    if "session" not in document:
        return None

    session = document["session"]
    variable = session.get("required_variable") if isinstance(session, dict) else None

    if not isinstance(variable, str) or not variable:
        raise ConfigurationError('"session" must name a "required_variable"')

    return variable


def session_refusal(document, environ=None):
    """Why this session may not sync this knowledge base, or None when it may."""
    environ = os.environ if environ is None else environ
    variable = required_session_variable(document)

    if variable is None or environ.get(variable) or session_requirement_waived(document, environ):
        return None

    return (f"this knowledge base syncs only in a session that sets {variable}, and it is "
            "unset here; nothing was fetched")


def session_waiver_path(document, environ=None, windows=None):
    """The file on this machine that may waive the register's session requirement:
    `<configuration home>/<intake_name>.json`. None for a register without the
    state layout, which has no name to key one on."""
    layout = document.get("layout")

    if not keeps_intake_in_state(layout) or intake_name_problem(layout.get("intake_name")) \
            or reserved_intake_name(layout["intake_name"]):
        return None

    return configuration_home(environ, windows) / f"{layout['intake_name']}.json"


def session_requirement_waived(document, environ=None):
    """Whether this machine waives the register's session requirement, by a local
    file holding `{"session": {"required": false}}`. Only that literal `false`
    waives; an absent, unreadable or malformed file is no waiver."""
    path = session_waiver_path(document, environ)

    if path is None:
        return False

    try:
        waiver = json.loads(Path(path).read_text(encoding="utf-8"))

    except (OSError, ValueError):
        return False

    session = waiver.get("session") if isinstance(waiver, dict) else None

    return isinstance(session, dict) and session.get("required") is False


def source(name, start=None):
    """One source's entry. Raises rather than defaulting — a sweep run against a
    source the register doesn't describe is a mistake, not a case to handle.
    Raises too, before anything is fetched, outside the session the register
    requires."""
    document, _ = load(start)
    refusal = session_refusal(document)

    if refusal:
        raise ConfigurationError(refusal)

    return source_entry(document, name)


def declared_source(name, start=None):
    """One source's entry, as `source` finds it, without the register's session
    requirement: for a caller that writes no raw intake, such as the item mode."""
    document, _ = load(start)

    return source_entry(document, name)


def source_entry(document, name):
    found = document["sources"]

    if name not in found:
        known = ", ".join(sorted(found)) or "none"
        raise ConfigurationError(f"No source named {name!r} in the register (known: {known}).")

    return found[name]


# The machine's source definitions: how to read each source, the same from any
# project, with nothing a knowledge base keeps (no layout, watermark or intake).
# A setup step writes it; only the item mode reads it.
SOURCES_FILE_VARIABLE = "KNOWLEDGE_BASE_SOURCES_FILE"

SOURCES_FILENAME = "sources.json"


def definitions_path(environ=None, windows=None):
    """`KNOWLEDGE_BASE_SOURCES_FILE`, or `<configuration home>/sources.json`."""
    environ = os.environ if environ is None else environ
    declared = environ.get(SOURCES_FILE_VARIABLE)

    if declared:
        return Path(declared)

    return configuration_home(environ, windows) / SOURCES_FILENAME


def item_source_file(name, start=None):
    """The `sources` the item mode reads the source `name` from, and their file:
    KNOWLEDGE_BASE_CONFIG_FILE as given when set; else the one register at or
    above `start` declaring the source; else the machine's source definitions,
    when they declare it. Raises naming every register when several declare it,
    and when nothing does. Every file is read by `declared_sources` alone."""
    override = os.environ.get("KNOWLEDGE_BASE_CONFIG_FILE")

    if override:
        return declared_sources(override), Path(override)

    directory = Path(start or Path.cwd()).resolve()
    declaring = []

    for path in registers_at_or_above(directory):
        sources = declared_sources(path)

        if name in sources:
            declaring.append((sources, path))

    if len(declaring) > 1:
        raise ConfigurationError(
            f"several knowledge bases at or above {directory} declare the {name} source: "
            + ", ".join(str(path) for _, path in declaring))

    if declaring:
        return declaring[0]

    definitions = definitions_path()

    if definitions.is_file():
        sources = declared_sources(definitions)

        if name in sources:
            return sources, definitions

    raise ConfigurationError(
        f"no knowledge base at or above {directory}, nor the machine's source definitions, "
        f"declares the {name} source")


def declared_sources(path):
    """The file's `sources` object, every other key ignored and nothing else
    validated, as the item mode reads a register or a definitions file. Raises
    naming the path when it is not a readable JSON object holding one."""
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))

    except OSError as error:
        raise ConfigurationError(f"cannot read {path}: {error.strerror}") from None

    except ValueError:
        document = None

    sources = document.get("sources") if isinstance(document, dict) else None

    if not isinstance(sources, dict):
        raise ConfigurationError(f'{path} is not a JSON object holding a "sources" object')

    return sources


def path_within(root, value):
    """Resolves a configured relative path, refusing to leave the knowledge base.

    Every path in the config names something inside the repository. A value that
    escapes it is a typo or a paste from another machine, and the failure it
    would otherwise cause — writing intake outside the gitignored tree — is the
    one this plugin exists to prevent.
    """
    resolved = (Path(root) / value).resolve()
    root = Path(root).resolve()

    if resolved != root and root not in resolved.parents:
        raise ConfigurationError(f"{value!r} resolves outside the knowledge base at {root}.")

    return resolved


# Where raw intake lives. A register that declares `"intake": "state"` keeps it
# outside the repository, in `<intake home>/<intake_name>/`; one that does not,
# or declares `"intake": "repository"`, keeps it in the repository, at
# `layout.inbox`.
STATE_INTAKE = "state"

# Intake in the repository, exactly as a register without "intake" keeps it,
# and declared so the session-start migration leaves it there.
REPOSITORY_INTAKE = "repository"

DEFAULT_INBOX = "inbox"

# The folder under the intake directory that distilled intake moves to.
PROCESSED_FOLDER = "processed"

PER_USER_FOLDER = "knowledge-base"

INTAKE_NAME = re.compile(r"[A-Za-z0-9._-]+")

# Which knowledge base owns a folder in the intake home: the marker holds the
# resolved absolute path of its repository root, the directory holding the
# register. It lives only in the owner-only intake home and is never committed,
# so the register's migrated form is the same in every clone.
CLAIM_MARKER = ".intake-claim"

ADOPT_HINT = ("choose another layout.intake_name, or, if this is the same knowledge base "
              "(the repository was moved or renamed, or the folder predates the marker), "
              "run migrate_intake.py --adopt")

# The members only an in-repository layout reads; a state layout fixes both.
REPOSITORY_INTAKE_KEYS = ("inbox", "processed")


def intake_home(environ=None, windows=None):
    """The one per-user directory every knowledge base's raw intake lives under,
    outside every repository: `$XDG_STATE_HOME/knowledge-base` when that names an
    absolute path, else `~/.local/state/knowledge-base`, or on Windows
    `%LOCALAPPDATA%\\knowledge-base`. A relative XDG_STATE_HOME is ignored, as
    the XDG specification says. A test passes `environ` and `windows` to compute
    another platform's answer, which comes back as that platform's pure path."""
    return per_user_directory(STATE_BASE, environ, windows)


def configuration_home(environ=None, windows=None):
    """The per-user directory a person's own, uncommitted settings for each
    knowledge base live in: `$XDG_CONFIG_HOME/knowledge-base` when that names an
    absolute path, else `~/.config/knowledge-base`, or on Windows
    `%APPDATA%\\knowledge-base`. Resolved exactly as `intake_home` is."""
    return per_user_directory(CONFIGURATION_BASE, environ, windows)


class PerUserBase(NamedTuple):
    """Where one kind of per-user directory is rooted: the XDG variable that
    overrides it everywhere, the Windows variable, and the fallbacks under the
    person's home on each platform."""
    xdg_variable: str
    windows_variable: str
    windows_fallback: tuple
    posix_fallback: tuple


STATE_BASE = PerUserBase("XDG_STATE_HOME", "LOCALAPPDATA", ("AppData", "Local"),
                         (".local", "state"))

CONFIGURATION_BASE = PerUserBase("XDG_CONFIG_HOME", "APPDATA", ("AppData", "Roaming"),
                                 (".config",))


def per_user_directory(base, environ=None, windows=None):
    environ = os.environ if environ is None else environ
    native = windows is None
    windows = os.name == "nt" if native else windows
    flavour = PureWindowsPath if windows else PurePosixPath
    home = per_user_root(base, environ, windows, flavour) / PER_USER_FOLDER

    return Path(str(home)) if native else home


def per_user_root(base, environ, windows, flavour):
    declared = environ.get(base.xdg_variable)

    if declared and flavour(declared).is_absolute():
        return flavour(declared)

    if windows:
        declared = environ.get(base.windows_variable)

        if declared and flavour(declared).is_absolute():
            return flavour(declared)

        return flavour(home_directory(environ, windows)).joinpath(*base.windows_fallback)

    return flavour(home_directory(environ, windows)).joinpath(*base.posix_fallback)


def home_directory(environ, windows):
    names = ("USERPROFILE", "HOME") if windows else ("HOME",)

    for name in names:
        if environ.get(name):
            return environ[name]

    return str(Path.home())


def intake_name_problem(name):
    """Why `name` cannot name a knowledge base's folder under the intake home, or
    None: it must be one path segment of letters, digits, `-`, `_` and `.`, and
    not `.` or `..`."""
    if not isinstance(name, str) or not INTAKE_NAME.fullmatch(name) or name in (".", ".."):
        return ("is not one path segment of letters, digits, '-', '_' and '.' "
                "(and not '.' or '..')")

    return None


def chosen_intake_name_problem(name):
    """`intake_name_problem`, for a name being chosen for a knowledge base rather
    than one a register already holds: a reserved name is refused too."""
    problem = intake_name_problem(name)

    if problem is None and reserved_intake_name(name):
        return ("is reserved: its session waiver would be the machine's source definitions, "
                f"{SOURCES_FILENAME}")

    return problem


def reserved_intake_name(name):
    """Whether `<configuration home>/<name>.json` would be the definitions file."""
    return name.lower() == Path(SOURCES_FILENAME).stem.lower()


def default_intake_name(root):
    """The intake name a scaffold gives a knowledge base: its directory's name,
    every character outside the allowed set made `-`."""
    name = re.sub(r"[^A-Za-z0-9._-]", "-", Path(root).name).strip(".")

    return name if not chosen_intake_name_problem(name) else "knowledge-base"


def keeps_intake_in_state(layout):
    return isinstance(layout, dict) and layout.get("intake") == STATE_INTAKE


def intake_layout_problem(layout):
    if layout.get("intake", REPOSITORY_INTAKE) == REPOSITORY_INTAKE:
        return None

    if layout["intake"] != STATE_INTAKE:
        return f'declares a "layout.intake" other than "{STATE_INTAKE}" or "{REPOSITORY_INTAKE}"'

    declared = [key for key in REPOSITORY_INTAKE_KEYS if layout.get(key) is not None]

    if declared:
        return (f'declares "layout.intake": "{STATE_INTAKE}" beside "layout.{declared[0]}", '
                "which only an in-repository intake reads; remove it")

    problem = intake_name_problem(layout.get("intake_name"))

    if problem:
        return f'declares a "layout.intake_name" that {problem}'

    return None


def intake_directory(document, root):
    """The knowledge base's intake directory, resolved through any link: under the
    repository root for an in-repository layout (`path_within`), or exactly
    `<intake home>/<intake_name>` for a state layout. Raises ConfigurationError
    for any other place: a state directory that resolves outside the intake
    home, or into the repository it serves."""
    layout = document.get("layout") or {}

    if not keeps_intake_in_state(layout):
        return path_within(root, layout.get("inbox") or DEFAULT_INBOX)

    return state_intake_directory(layout, root)


def state_intake_directory(layout, root, claimed=True):
    """`<intake home>/<intake_name>`, confined; and, unless `claimed` is False,
    refused when its marker names another repository."""
    problem = intake_layout_problem(layout)

    if problem:
        raise ConfigurationError(f"the register {problem}.")

    home = intake_home().resolve()
    declared = home / layout["intake_name"]
    directory = declared.resolve()

    if directory.parent != home:
        raise ConfigurationError(
            f"the intake directory {declared} resolves to {directory}, which is not "
            f"directly under the intake home {home}")

    root = Path(root).resolve()

    if directory == root or root in directory.parents:
        raise ConfigurationError(
            f"the intake directory {directory} lies inside the knowledge base at {root}; "
            "a state intake is kept outside every repository")

    refusal = claim_problem(directory, root) if claimed else None

    if refusal:
        raise ConfigurationError(refusal)

    return directory


def claim_problem(directory, root):
    """Why the folder cannot be the intake directory of the repository at `root`,
    or None: it is absent, empty, or its marker names this repository
    (`names_this_repository`). A folder whose marker names another path, or one
    holding files and no marker, is refused, since sharing it would mix two
    knowledge bases' raw intake."""
    directory = Path(directory)

    if not directory.exists():
        return None

    try:
        claimed = claimant(directory)
        occupied = any(directory.iterdir())

    except OSError as error:
        return f"the intake directory {directory} cannot be read: {error.strerror}"

    if claimed is not None and names_this_repository(claimed, root):
        return None

    if claimed is not None:
        return f"the intake directory {directory} belongs to another knowledge base; {ADOPT_HINT}"

    if occupied:
        return f"the intake directory {directory} holds files but no claim; {ADOPT_HINT}"

    return None


def claimant(directory):
    """The text the folder's claim marker holds, or None when it has none."""
    marker = Path(directory) / CLAIM_MARKER

    return marker.read_text(encoding="utf-8").strip() if marker.is_file() else None


def names_this_repository(claimed, root):
    """Whether a marker's text names the repository at `root`: the same path as
    the platform spells it (`os.path.normcase`, which ignores case on Windows),
    or, where the path exists, the same directory by identity, which is how a
    case-insensitive filesystem elsewhere (macOS by default) and a link compare.
    Anything else — another path, the identifier an earlier version wrote — is
    another repository."""
    root = Path(root).resolve()

    if os.path.normcase(os.path.normpath(claimed)) == os.path.normcase(str(root)):
        return True

    try:
        return os.path.isabs(claimed) and os.path.samefile(claimed, root)

    except (OSError, ValueError):
        return False


def intake_path(document, root, relative):
    """A path under the intake directory, resolved, and refused unless it lies
    under the repository root (an in-repository layout) or under the intake
    directory (a state layout)."""
    layout = document.get("layout") or {}

    if not keeps_intake_in_state(layout):
        return path_within(root, Path(layout.get("inbox") or DEFAULT_INBOX) / relative)

    directory = state_intake_directory(layout, root)
    resolved = (directory / relative).resolve()

    if resolved != directory and directory not in resolved.parents:
        raise ConfigurationError(f"{str(relative)!r} resolves outside the intake directory "
                                 f"{directory}.")

    return resolved


OWNER_ONLY_DIRECTORY = 0o700


def prepare_intake_directory(document, root):
    """The intake directory, created first for a state layout, with the intake
    home, each readable by its owner alone where the platform has modes, and
    claimed for this knowledge base. An in-repository directory is left to the
    adapter that writes into it."""
    directory = intake_directory(document, root)
    layout = document.get("layout")

    if keeps_intake_in_state(layout):
        establish_state_intake(directory, root)

    return directory


def establish_state_intake(directory, root, adopt=False):
    """Create the folder and the intake home above it, owner-only, and write the
    claim marker naming the repository at `root` if it is not there, or, with
    `adopt`, over whatever it holds. A failure is a ConfigurationError naming
    the folder."""
    directory = Path(directory)

    try:
        for folder in (directory.parent, directory):
            make_private_directory(folder)

        marker = directory / CLAIM_MARKER

        if adopt or not marker.exists():
            marker.write_text(str(Path(root).resolve()) + "\n", encoding="utf-8")

    except OSError as error:
        raise ConfigurationError(
            f"the intake directory {directory} could not be created or claimed: "
            f"{error.strerror or error}") from error


def make_private_directory(folder):
    if folder.is_dir():
        return

    folder.mkdir(mode=OWNER_ONLY_DIRECTORY, parents=True, exist_ok=True)

    if os.name != "nt":
        folder.chmod(OWNER_ONLY_DIRECTORY)
