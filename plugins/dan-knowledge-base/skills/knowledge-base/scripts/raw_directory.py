#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
# Run with `uv run`, which picks the interpreter from the block above rather than
# from PATH. 3.10 is the floor because it is the first Python to require OpenSSL
# 1.1.1, and with it TLS 1.3 (PEP 644); it excludes macOS's /usr/bin/python3, a 3.9
# on LibreSSL that some hosts refuse. transport_security.py says what the floor
# does not guarantee. The code itself stays importable by 3.9, which the test
# suite may run it under.
"""Where an adapter writes what it fetches, and the checks on it.

Everything an adapter fetches lands under the intake directory, which
`configuration.intake_directory` resolves: `<intake home>/<intake_name>/`,
outside every repository, for a register whose layout declares
`"intake": "state"`, and otherwise the register's `layout.inbox` (`inbox` when
the layout omits it) against the knowledge base's root. A session with a covered
gate cannot read a file there until the gate releases it, so a path outside it
would be a way around the gate. Two kinds of file go there:

  * **The export**, the one file an adapter's `output` argument names.
    `output_checked` refuses a path that does not resolve under the intake
    directory, and one inside a git work tree that git does not ignore.
  * **Raw text**, which the chat, notion and fathom adapters write to
    `<intake>/<source name>/`, one file per batch, the source name being the
    adapter's `--source`. So `--source notion-covered` writes to
    `<intake>/notion-covered/`. Each file is named by the source's own id
    (a conversation, a recording, a page), never by a title, so a listing of
    the intake directory reveals nothing; a title goes inside the file.

Two checks run on the raw-text folder before an adapter's first request, and
either refuses the run:

  * **The folder must be git-ignored when it is inside a git work tree.** One
    outside any work tree, or on a machine without git, is accepted; one git
    fails to judge for any other reason is refused. A state intake is asked
    too: it lies outside its own repository, which its resolver checks, but the
    intake home could sit in some other work tree (a home directory kept in
    git, an XDG_STATE_HOME pointed into a project).
  * **The folder must be absent or empty.** Files already there are a previous
    run's, and a second run's files beside them would be handled as one run's.
    The refusal says which kind they are. A run marks its folder incomplete when
    it starts (`begin`) and unmarks it when it finishes (`finish`), so files
    beside the marker are an interrupted run's partial batch, to delete, and
    files without it are a finished run's, to digest or move to processed.

A run that fails, or is stopped by SIGTERM or SIGHUP (`stop_on_signals` turns
both into an ordinary exit so the cleanup runs), takes back what it wrote
(`take_back`). Only a kill no process can catch leaves the marker behind.

Run as a script, it prints the intake directory of the knowledge base around
the working directory, so a session can name an adapter's output under it.
"""

import os
import re
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import configuration

INCOMPLETE_MARKER = ".incomplete"


def located(source_name, start=None):
    """The absolute folder `source_name`'s raw text goes to."""
    document, root = configuration.load(start)

    return configuration.intake_path(document, root, source_name)


def output_checked(output, start=None):
    """The absolute path an adapter's export goes to, once it is known to lie under
    the intake directory and, for an in-repository intake inside a work tree, to
    be git-ignored; raises configuration.ConfigurationError naming the intake
    directory when it is not. The path is resolved first, so a symbolic link out
    of the intake directory is judged by where it leads. A state intake directory
    is created here, owner-only, if it is not there yet."""
    document, root = configuration.load(start)
    intake = configuration.prepare_intake_directory(document, root)
    path = Path(output).resolve()

    if intake not in path.parents:
        raise configuration.ConfigurationError(
            f"the output {path} is outside the intake directory {intake}; an adapter writes "
            "only under it, so give a path inside it")

    refusal = ignore_refusal(path, "the output", directory=False)

    if refusal:
        raise configuration.ConfigurationError(refusal)

    return path


def checked(source_name, start=None):
    """The folder for `source_name`'s raw text, once it is known to be safe to
    write to; raises configuration.ConfigurationError naming why it is not."""
    document, root = configuration.load(start)
    configuration.prepare_intake_directory(document, root)
    directory = configuration.intake_path(document, root, source_name)
    refusal = ignore_refusal(directory, "the raw-text folder") or occupied_refusal(directory)

    if refusal:
        raise configuration.ConfigurationError(refusal)

    return directory


def occupied_refusal(directory):
    if not directory.exists():
        return None

    if not directory.is_dir():
        return f"the raw-text folder {directory} is a file, not a folder"

    if (directory / INCOMPLETE_MARKER).exists():
        return (f"the raw-text folder {directory} holds an interrupted run's partial files, "
                "which are not a batch to digest: delete the folder and everything in it, "
                "then run again")

    if any(directory.iterdir()):
        return (f"the raw-text folder {directory} is not empty: a finished run's files are "
                "still there. Finish that run's digests, or move them to processed")

    return None


def begin(directory):
    """Create the run's raw-text folder, marked incomplete until `finish`."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / INCOMPLETE_MARKER).write_text("", encoding="utf-8")


def finish(directory):
    (directory / INCOMPLETE_MARKER).unlink(missing_ok=True)


def take_back(paths, directory):
    """Remove each file a failed run wrote, carrying on past one that cannot be
    removed, and return how many are left. With none left the folder is empty
    again, marker included, and the next run may use it."""
    left = 0

    for path in paths:
        try:
            Path(path).unlink(missing_ok=True)

        except OSError:
            left += 1

    if not left:
        finish(directory)

    return left


def stop_on_signals():
    """Make SIGTERM, and SIGHUP where the platform has it, end the run the way an
    error does, so a stopped background task still takes back its files. A signal
    the caller set to be ignored, as `nohup` does SIGHUP, stays ignored."""
    for name in ("SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)

        if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
            signal.signal(number, terminate)


def terminate(signal_number, frame):
    raise SystemExit(128 + signal_number)


def taken_back_line(left):
    if left:
        return f"{left} file(s) this run wrote could not be removed; delete the folder by hand"

    return "the files this run wrote were removed"


def existing_ancestor(path):
    while not path.exists() and path != path.parent:
        path = path.parent

    return path


# git's own answer when no repository encloses the path. Only this failure means
# "outside any work tree"; any other is a repository git could not judge.
OUTSIDE_ANY_REPOSITORY = re.compile(
    r"not a git repository \(or any (of the parent directories|parent up to mount point)")


def git(directory, *arguments):
    """A git command's result, or None on a machine without git. Messages in the C
    locale, so a failure can be classified by its words."""
    try:
        return subprocess.run(["git", "-C", str(directory), *arguments], capture_output=True,
                              text=True, env={**os.environ, "LC_ALL": "C"})

    except OSError:
        return None


def ignore_refusal(path, label, directory=True):
    """Why ungated text may not be written to `path`, or None when it may. `label`
    names what the path is, for the refusal. The path holds ungated text, so one
    in a work tree must be one git ignores. A folder is asked about with a
    trailing separator, so a rule that ignores only folders applies to it."""
    if directory:
        ignored = git(existing_ancestor(path), "check-ignore", "--quiet", f"{path}{os.sep}")

    else:
        ignored = git(existing_ancestor(path.parent), "check-ignore", "--quiet", str(path))

    if ignored is None or ignored.returncode == 0:
        return None

    if ignored.returncode == 1:
        return (f"{label} {path} is inside a git work tree and not "
                "git-ignored; it must be git-ignored because it holds ungated text")

    if OUTSIDE_ANY_REPOSITORY.search(ignored.stderr):
        return None

    return (f"{label} {path}: git could not confirm that it is "
            "git-ignored, and it must be because it holds ungated text")


def main():
    try:
        document, root = configuration.load()
        print(configuration.intake_directory(document, root))

    except configuration.ConfigurationError as error:
        print(f"raw_directory: {error}", file=sys.stderr)

        return 1

    return 0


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
