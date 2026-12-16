#!/usr/bin/env python3
"""Creates a knowledge base's directories, gitignore rules, register, and watermarks.

Idempotent and non-destructive by construction: every step either creates
something absent or reports that it left something alone. Re-running it on a
live knowledge base is a no-op that prints what it found, which is what makes it
safe to run when you are not sure whether a repo is set up.

`--dry-run` reports the same plan without writing, so `/dan-knowledge-base:init` can
show the user what will happen before it happens.

A new knowledge base keeps its raw intake outside the repository, in
`<intake home>/<intake_name>/` (`configuration.intake_home`), named after the
repository's directory unless `--intake-name` names it: nothing working inside
a project reaches it by a relative path or a recursive search, and fetching
something stays an act with no publication consequences. The folder is created
readable by its owner alone and claimed for this repository by a marker holding
the repository root's path, never committed. A folder another repository
claimed, or one holding files and no claim, is refused before anything is
written, dry run included: choose another `--intake-name`.

A register declaring `"intake": "repository"` keeps intake in the repository and
out of the session-start migration. A repository whose register already keeps
intake in the repository is scaffolded as one: there the one rule worth more than the rest is the gitignore entry,
written before the inbox directory exists, so there is never a window in which
the directory is present and unignored.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import configuration

CONFIG_FILENAME = configuration.CONFIG_FILENAME

# Each block is keyed by a sentinel line, and a block whose sentinel is already
# present is left alone. Keying per block rather than per file is what lets a
# knowledge base scaffolded by an earlier version pick up a rule added later:
# one sentinel for the whole file would read the first block as proof of all of
# them.
INBOX_BLOCK = (
    "inbox/*", """
# Raw intake stays local; only distilled notes are committed. This entry is what
# makes pulling a source into inbox/ safe — it is not a publication decision.
# `inbox/*` covers inbox/processed/ as well; the negation keeps the directory
# itself tracked so a fresh clone has somewhere to put intake.
inbox/*
!inbox/.gitkeep
""".lstrip())

SCRATCH_BLOCK = (
    "scratch/*", """
# Working artifacts that were only ever true of one afternoon — a scratch query,
# a half-read export, a file staged for one sync. Ignored rather than absent, so
# there is somewhere obvious to put them: knowledge that turns out to be durable
# gets promoted into notes/, and whatever stays here is by that fact disposable.
scratch/*
!scratch/.gitkeep
""".lstrip())

REPOSITORY_INTAKE_BLOCKS = [INBOX_BLOCK, SCRATCH_BLOCK]

STATE_INTAKE_BLOCKS = [SCRATCH_BLOCK]

WATERMARKS = """\
# Watermarks for live sources. One line per source, updated after every sync.
#
# Record a watermark even when a source returned nothing, and say why it
# returned nothing — a quiet source and a broken query look identical here
# otherwise. A source deliberately skipped gets a line too.
#
# The format of each value is declared per source in .knowledge-base.json.
"""

def state_register(intake_name):
    return {
        "layout": {
            "intake": configuration.STATE_INTAKE,
            "intake_name": intake_name,
            "scratch": "scratch",
            "notes": "notes",
            "watermarks": "notes/.sync-state",
        },
        "sources": {},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", default=".", help="repository to scaffold")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the plan without writing anything",
    )
    parser.add_argument("--intake-name", help="the knowledge base's folder under the intake home")
    arguments = parser.parse_args(argv)

    root = Path(arguments.root).resolve()

    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 1

    try:
        actions = plan(root, arguments.intake_name)

    except configuration.ConfigurationError as refusal:
        print(f"error: {refusal}; nothing was written", file=sys.stderr)
        return 1

    for action, target, detail in actions:
        if action == "create" and not arguments.dry_run:
            try:
                apply_one(target, detail)

            except (OSError, configuration.ConfigurationError) as error:
                print(f"error: {target}: {error}", file=sys.stderr)
                return 1

        verb = {"create": "would create" if arguments.dry_run else "created",
                "keep": "left alone"}[action]
        print(f"{verb}: {display(root, target)}" + (f" — {detail['note']}" if detail.get("note") else ""))

    if any(action == "keep" and target.name == CONFIG_FILENAME for action, target, _ in actions):
        print(f"\n{root / CONFIG_FILENAME} already exists — this repo is already a knowledge base.")

    return 0


def plan(root, intake_name=None):
    """The ordered steps: a state layout's for a new knowledge base or one whose
    register declares it, and an in-repository layout's for a register that keeps
    intake in the repository. Raises ConfigurationError for an intake name that
    cannot be used."""
    layout = existing_layout(root)

    if layout is not None and not configuration.keeps_intake_in_state(layout):
        if intake_name:
            raise configuration.ConfigurationError(
                "this register keeps intake in the repository; scripts/migrate_intake.py takes "
                "--intake-name when it moves intake out")

        steps = repository_steps(root)

    else:
        steps = state_steps(root, intake_name, layout or {})

    return [
        ("keep" if exists(target, detail) else "create", target, detail)
        for target, detail in steps
    ]


def existing_layout(root):
    """The layout of the register already at the root, `{}` for one that declares
    none or cannot be read, or None when there is no register."""
    register = root / CONFIG_FILENAME

    if not register.exists():
        return None

    try:
        layout = json.loads(register.read_text(encoding="utf-8")).get("layout")

    except (OSError, ValueError, AttributeError):
        return {}

    return layout if isinstance(layout, dict) else {}


def state_steps(root, intake_name, layout):
    registered = layout.get("intake_name")

    if intake_name and registered and intake_name != registered:
        raise configuration.ConfigurationError(
            f"the register already names the intake folder {registered!r}; renaming it is done by hand")

    name = intake_name or registered or configuration.default_intake_name(root)
    problem = configuration.intake_name_problem(name) if name == registered \
        else configuration.chosen_intake_name_problem(name)

    if problem:
        raise configuration.ConfigurationError(f"the intake name {name!r} {problem}")

    intake = configuration.intake_home() / name
    refusal = configuration.claim_problem(intake, root)

    if refusal:
        raise configuration.ConfigurationError(f"{refusal} (with --intake-name)")

    # The register is written before the folder is claimed, so a run that fails
    # after the claim is re-run against the same register.
    return [
        (root / ".gitignore", {"kind": "gitignore", "blocks": STATE_INTAKE_BLOCKS}),
        (root / CONFIG_FILENAME, {"kind": "json", "body": state_register(name),
                                  "note": "declares no sources yet"}),
        (intake / configuration.PROCESSED_FOLDER,
         {"kind": "private directory", "root": root,
          "note": "raw intake, outside the repository, owner-only"}),
        (root / "scratch" / ".gitkeep", {"kind": "empty", "note": "keeps a gitignored scratch/ tracked"}),
        (root / "notes", {"kind": "directory"}),
        (root / "notes" / ".sync-state", {"kind": "text", "body": WATERMARKS}),
    ]


def repository_steps(root):
    """Gitignore first, so no window exists in which inbox/ is present and
    unignored."""
    return [
        (root / ".gitignore", {"kind": "gitignore", "blocks": REPOSITORY_INTAKE_BLOCKS}),
        (root / "inbox" / ".gitkeep", {"kind": "empty", "note": "keeps a gitignored inbox/ tracked"}),
        (root / "inbox" / "processed", {"kind": "directory"}),
        (root / "scratch" / ".gitkeep", {"kind": "empty", "note": "keeps a gitignored scratch/ tracked"}),
        (root / "notes", {"kind": "directory"}),
        (root / "notes" / ".sync-state", {"kind": "text", "body": WATERMARKS}),
        (root / CONFIG_FILENAME, {"kind": "json", "body": None}),
    ]


def exists(target, detail):
    if detail["kind"] == "gitignore":
        return not missing_blocks(target, detail["blocks"])

    return target.exists()


def missing_blocks(target, blocks):
    """The managed blocks whose sentinel is absent from the file."""
    present = target.read_text(encoding="utf-8") if target.is_file() else ""

    return [rules for sentinel, rules in blocks if sentinel not in present]


def apply_one(target, detail):
    kind = detail["kind"]

    if kind == "directory":
        target.mkdir(parents=True, exist_ok=True)
        return

    if kind == "private directory":
        configuration.establish_state_intake(target.parent, detail["root"])
        configuration.make_private_directory(target)

        return

    target.parent.mkdir(parents=True, exist_ok=True)

    if kind == "gitignore":
        # Append rather than replace: a repo that already has a gitignore has
        # rules worth more than this one.
        existing = target.read_text(encoding="utf-8") if target.is_file() else ""
        addition = "\n".join(missing_blocks(target, detail["blocks"]))
        separator = "" if not existing or existing.endswith("\n\n") else "\n"
        target.write_text(existing + separator + addition, encoding="utf-8")

    elif kind == "empty":
        target.touch()

    elif kind == "text":
        target.write_text(detail["body"], encoding="utf-8")

    elif kind == "json":
        target.write_text(json.dumps(detail["body"], indent=2) + "\n", encoding="utf-8")


def display(root, target):
    try:
        return str(target.relative_to(root))

    except ValueError:
        return str(target)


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
