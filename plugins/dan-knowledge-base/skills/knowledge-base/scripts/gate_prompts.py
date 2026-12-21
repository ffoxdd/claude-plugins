#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
# Run with `uv run`, like every script the skill has a session run. It makes no
# request, but the floor is the adapters' own so one rule covers them all. The
# code itself stays importable by 3.9, which the test suite may run it under.
"""Write one covered-gate prompt per batch that awaits its digest.

    uv run gate_prompts.py --brief FILE [--notes FILE]... [--source NAME]

For every batch a run receipt in the knowledge base around the working directory
lists as `awaiting-digest` (`pending_runs.py`), of `NAME`'s receipts alone when
`--source` is given, it writes a prompt holding, in order:

  * `Raw files:`, the batch's raw files by absolute path;
  * `Digest output path: <absolute path>`, where the gate writes the digest;
  * this skill's `references/digest-brief.md`;
  * `references/transcripts.md`, for a batch of kind `meeting`;
  * each `--notes` file, verbatim, in the order given;
  * the `--brief` file, verbatim.

It knows nothing about any particular gate: the brief and the notes are the
caller's files. Per batch it prints one tab-separated line, every path
absolute:

    <prompt path>\t<digest path>\t<raw file>[\t<raw file>...]

and the session runs the gate once per line. Running it again rewrites the same
prompts.

**Where prompts go.** Outside the intake directory, since a guard may refuse to
read an unreleased file there and a prompt is read by shell redirection, and
outside every repository: `<temp dir>/knowledge-base-prompts-<user>/<intake
name>/<source>/<batch>.md`, each folder created owner-only. A folder there
that is a link, is not a folder, or belongs to another user is refused, and
so is a prompt path holding any character outside `[A-Za-z0-9_./:=,@+-]`, by
batch, since an approval hook matches the command the path appears in. A
refused batch gets no prompt; the others still do, and the run exits 3.

Prints ids and paths only, and opens no raw file.
"""

import argparse
import getpass
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_receipts  # noqa: E402

import configuration  # noqa: E402
import file_modes  # noqa: E402
import retention  # noqa: E402

EXIT_REFUSED = 3

REFERENCES = Path(__file__).resolve().parent.parent / "references"

DIGEST_BRIEF = REFERENCES / "digest-brief.md"

TRANSCRIPTS = REFERENCES / "transcripts.md"

PROMPTS_FOLDER_PREFIX = "knowledge-base-prompts-"

PROMPT_PATH = re.compile(r"[A-Za-z0-9_./:=,@+-]+")

OWNER_ONLY_DIRECTORY = 0o700

OWNER_ONLY_FILE = 0o600


class Refused(Exception):
    """Why a prompt was not written."""


def user_identity():
    """The user the prompts folder belongs to: the numeric id where the platform
    has one, else the login name made safe."""
    if hasattr(os, "getuid"):
        return str(os.getuid())

    return re.sub(r"[^A-Za-z0-9_.-]", "_", getpass.getuser())


def prompts_home():
    return Path(tempfile.gettempdir()).resolve() / f"{PROMPTS_FOLDER_PREFIX}{user_identity()}"


def intake_name(document, root):
    layout = document.get("layout") or {}

    return layout.get("intake_name") or configuration.default_intake_name(root)


def private_directory(path):
    """Create `path` owner-only, or confirm an existing one is a plain folder of
    this user's, reached through no link, and make it owner-only."""
    try:
        status = os.lstat(path)

    except FileNotFoundError:
        os.mkdir(path, OWNER_ONLY_DIRECTORY)
        status = os.lstat(path)

    if retention.is_link(path):
        raise Refused(f"{path} is a link")

    if not stat.S_ISDIR(status.st_mode):
        raise Refused(f"{path} is not a folder")

    if hasattr(os, "getuid") and status.st_uid != os.getuid():
        raise Refused(f"{path} belongs to another user")

    if os.name != "nt":
        os.chmod(path, OWNER_ONLY_DIRECTORY)


def single_segment(name):
    return bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name


def prompt_path(home, intake, source_name, batch_name):
    """Where the batch's prompt goes, refused by name when a part of it is not one
    plain path segment or the path holds a character an approval hook could not
    match."""
    for part in (intake, source_name, batch_name):
        if not single_segment(part):
            raise Refused(f"batch {source_name}/{batch_name}: {part!r} is not one path segment")

    path = home / intake / source_name / f"{batch_name}.md"

    if not PROMPT_PATH.fullmatch(path.as_posix()):
        raise Refused(f"batch {source_name}/{batch_name}: its prompt path {path.as_posix()} holds "
                      "a character outside [A-Za-z0-9_./:=,@+-]")

    return path


def confined_home(home, document, root):
    """The prompts home, refused when it lies in the intake directory or the
    knowledge base."""
    for place in (configuration.intake_directory(document, root), Path(root).resolve()):
        if home == place or place in home.parents:
            raise Refused(f"the prompts folder {home} lies inside {place}")

    return home


def prompt_text(batch, notes, brief):
    sections = ["Raw files:\n" + "\n".join(f"- {file}" for file in batch.files),
                f"Digest output path: {batch.digest}",
                read_text(DIGEST_BRIEF)]

    if batch.kind == "meeting":
        sections.append(read_text(TRANSCRIPTS))

    sections += [*notes, brief]

    return "\n\n".join(section.strip("\n") for section in sections) + "\n"


def read_text(path):
    return Path(path).read_text(encoding="utf-8")


def write_prompt(path, text):
    """Write the prompt, owner-only, in a folder this run confirmed is the user's
    own, all the way down from the prompts home."""
    for folder in reversed([path.parent, path.parent.parent, path.parent.parent.parent]):
        private_directory(folder)

    if os.path.lexists(path) and retention.is_link(path):
        raise Refused(f"{path} is a link")

    path.write_text(text, encoding="utf-8")

    if os.name != "nt":
        os.chmod(path, OWNER_ONLY_FILE)


def awaiting(receipts, source_name):
    for receipt in receipts:
        if not receipt.readable:
            print(f"gate_prompts: the receipt {receipt.path} cannot be read; it was skipped",
                  file=sys.stderr)
            continue

        if source_name is not None and receipt.source != source_name:
            continue

        for batch in receipt.batches:
            if batch.status == run_receipts.AWAITING_DIGEST:
                yield receipt, batch


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--brief", required=True, help="the gate's brief, appended verbatim last")
    parser.add_argument("--notes", action="append", default=[],
                        help="a file of the organization's reading notes, appended verbatim; "
                             "may be given more than once")
    parser.add_argument("--source", help="write prompts for this source's receipts alone")
    arguments = parser.parse_args(argv)

    try:
        brief = read_text(arguments.brief)
        notes = [read_text(path) for path in arguments.notes]

    except OSError as error:
        print(f"gate_prompts: {error.filename} cannot be read ({type(error).__name__})",
              file=sys.stderr)

        return 1

    try:
        document, root = configuration.load()
        receipts = run_receipts.pending(document, root)
        home = confined_home(prompts_home(), document, root)
        private_directory(home)

    except (configuration.ConfigurationError, Refused) as error:
        print(f"gate_prompts: {error}", file=sys.stderr)

        return 1

    return write_prompts(receipts, arguments.source, home, intake_name(document, root), notes, brief)


def write_prompts(receipts, source_name, home, intake, notes, brief):
    refused = 0
    written = 0

    for receipt, batch in awaiting(receipts, source_name):
        try:
            path = prompt_path(home, intake, receipt.source, batch.name)
            write_prompt(path, prompt_text(batch, notes, brief))

        except (Refused, OSError) as error:
            print(f"gate_prompts: {error}; no prompt written", file=sys.stderr)
            refused += 1
            continue

        written += 1
        print("\t".join([path.as_posix(), str(batch.digest), *(str(file) for file in batch.files)]))

    if not written and not refused:
        print("no batch awaits a digest")

    return EXIT_REFUSED if refused else 0


if __name__ == "__main__":
    run_receipts.raw_directory.utf8_streams()
    file_modes.owner_only()
    sys.exit(main())
