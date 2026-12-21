#!/usr/bin/env python3
"""Checks the prerequisites of the sources this knowledge base declares.

Runs at SessionStart, and does nothing at all unless the working directory is
inside a knowledge base. That gate is not politeness: this plugin ships a Slack
client and a mail sweep, and a session working on unrelated code has no use for
either. Config discovery already answers "am I in a knowledge base?", so the
same walk up the tree that finds the register decides whether to speak.

Within one, **every check is derived from the register** — the sources declared
in .knowledge-base.json — and never from what the plugin happens to ship. A
knowledge base that only processes files dropped into its intake directory by
hand declares no adapters, needs nothing installed, and is told nothing. Verifying a stated
requirement is the job; inventing one is how a plugin becomes something people
disable.

When the register requires a session variable this session lacks, it says in
one line that a sync cannot run here, or, when this machine waives the
requirement, which file waives it. It also applies the register's
`layout.retention_days`, when it sets one, by
running `retention.py`, and reports a deletion or a refusal in one line. A run
that deleted nothing says nothing. And when an adapter's run receipt is still in
the intake directory (`run_receipts.py`), it says in one line how many runs and
how many of their batches await a digest, and the command that lists them;
with none it says nothing.

**A knowledge base whose register keeps intake in the repository is migrated
here**, first, by the same `migrate_intake.migrate` the script runs: renamed and
moved without a file opened, and said in one line — where intake went, how many
files, and to commit `.knowledge-base.json` — never an entry's name. A check that
stops it, before anything is written, leaves the in-repository layout working
and says why in one line, with the command to run by hand and the opt-out. A
register declaring `"intake": "repository"` is left where it is; one on the
state layout costs one listing of `inbox/`, and an entry still there (a move
that stopped part-way, a file dropped there by habit) is moved the same way,
before retention runs.

It installs nothing. `slack-client` ships in the plugin's own bin/, which Claude
Code puts on PATH for every installed plugin, so it resolves by name in the
session that runs `slack-client login` — with nothing written into $HOME and
nothing to re-point when the version-stamped plugin root changes.

Exit status is always 0; a failed check is a message, not a broken session.
"""

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "knowledge-base"
                       / "scripts"))

import configuration
import fathom_credential
import mail_cache
import migrate_intake
import notion_credential
import retention
import run_receipts

# What each adapter needs beyond what this plugin ships: the shipped commands it
# runs, so a shadowed one is caught, and the tools the plugin cannot supply at all.
# Keyed by the `adapter` value in a register entry. Every adapter is a `uv run`
# script that declares its own Python, so every one needs `uv`; this hook itself
# stays on plain python3, since it runs in sessions that declare no adapter.
ADAPTER_REQUIREMENTS = {
    "chat": {
        "scripts": ("slack-client",),
        "commands": ("uv",),
    },
    "email": {
        "scripts": (),
        "commands": ("uv",),
    },
    "fathom": {
        "scripts": (),
        "commands": ("uv",),
    },
    "notion": {
        "scripts": (),
        "commands": ("uv",),
    },
    "notion-sweep": {
        "scripts": (),
        "commands": ("uv",),
    },
}

# Names an earlier version symlinked into ~/.local/bin. Transitional: delete this
# and clear_superseded_links once every install has started at least once on a
# version that ships bin/.
SUPERSEDED_LINKS = ("slack-client",)


def main():
    plugin_root = Path(__file__).resolve().parent.parent

    try:
        document, root = configuration.load()

    except configuration.ConfigurationError as error:
        # Outside a knowledge base this is the ordinary case and must stay
        # silent. Inside one, a register that will not parse is worth saying
        # once — a sync would otherwise report having swept nothing.
        report_broken_register(error)
        return

    document, root, cleanups = migration_note(document, root)
    adapters = declared_adapters(document)
    session, refused = session_note(document)
    cleanups.extend(clear_superseded_links() if adapters else [])
    cleanups.extend(retention_report(document, root))
    cleanups.extend(pending_runs_note(document, root, plugin_root))

    if refused:
        report(cleanups + [session])
        return

    if session:
        cleanups.append(session)

    # Every check below is driven by what the register declares, so a knowledge
    # base declaring nothing produces no notes and says nothing. There is no
    # early return on "no adapters": a source the model queries directly needs
    # nothing from this plugin and can still need a CLI to exist.
    notes = []
    notes.extend(check_shipped_scripts(plugin_root, adapters))
    notes.extend(check_commands(adapters))
    notes.extend(check_interactive_setup(adapters, root, document))
    notes.extend(check_declared_requirements(document))

    if notes:
        notes.append("run /dan-knowledge-base:setup for a guided fix.")

    if cleanups or notes:
        report(cleanups + notes)


def session_note(document):
    """One line when the register requires a session variable this session lacks,
    and whether that line refuses the sync. The prerequisite checks are left out
    after a refusal: no sync runs here either way. A requirement this machine
    waives is said too, but refuses nothing."""
    try:
        refused = configuration.session_refusal(document)

    except configuration.ConfigurationError as error:
        return str(error), True

    variable = configuration.required_session_variable(document)

    if refused:
        return (f"a sync cannot run in this session: this knowledge base syncs only in a "
                f"session that sets {variable}; start it there."), True

    if variable is None or os.environ.get(variable):
        return None, False

    return waiver_note(variable, configuration.session_waiver_path(document)), False


def waiver_note(variable, path):
    return (f"this knowledge base's requirement of a session that sets {variable} is waived "
            f"on this machine by {path}; raw intake is still never opened here: hand each "
            "batch to the covered gate and read only the digests it releases.")


def retention_report(document, root):
    """The retention run's line, when it deleted something or refused. A failure of
    its own costs its line, never the session's other notes."""
    try:
        outcome = retention.enforce(document, root)

    except Exception as error:  # noqa: BLE001 — a traceback could name an intake file
        print(f"provision: retention failed ({type(error).__name__})", file=sys.stderr)
        return []

    if outcome is None or outcome.deleted == 0:
        return []

    return [outcome.line]


def pending_runs_note(document, root, plugin_root):
    """One line when adapter runs left receipts: how many, how many of their
    batches await a digest, and how to list them. Counts only. A failure of its
    own costs its line, never the session's other notes."""
    try:
        receipts = run_receipts.pending(document, root)

    except configuration.ConfigurationError:
        # An intake directory that cannot be resolved is said by the other notes,
        # and by every adapter that refuses it.
        return []

    except Exception as error:  # noqa: BLE001 — a traceback could name an intake file
        print(f"provision: listing pending runs failed ({type(error).__name__})", file=sys.stderr)
        return []

    if not receipts:
        return []

    awaiting = sum(1 for receipt in receipts for batch in receipt.batches
                   if batch.status == run_receipts.AWAITING_DIGEST)
    script = plugin_root / "skills" / "knowledge-base" / "scripts" / "pending_runs.py"

    return [f"{len(receipts)} adapter run(s) left receipts, with {awaiting} batch(es) awaiting a "
            f"digest: list them with `uv run {script}` before running any adapter, and write "
            "each receipt's watermark for its source once its batches are integrated."]


def migration_note(document, root):
    """(document, root, notes) after moving an in-repository intake out of the
    repository, re-read when it moved; the notes say what happened. A failure of
    any kind is one line, never a broken session. A register on the state layout
    costs one listing of the repository's `inbox/`, and runs the migration only
    when that still holds an entry: a move that stopped part-way, or a file
    dropped there by habit."""
    layout = document.get("layout") or {}

    if layout.get("intake") == configuration.REPOSITORY_INTAKE:
        return document, root, []

    if configuration.keeps_intake_in_state(layout) and not inbox_holds_anything(root):
        return document, root, []

    script = Path(__file__).resolve().parent / "migrate_intake.py"
    remedy = (f"To move it by hand, run python3 {script} from the repository; to keep it there, "
              f'add "intake": "{configuration.REPOSITORY_INTAKE}" to the register\'s layout.')

    try:
        outcome = migrate_intake.migrate()
        document, root = configuration.load()

    except migrate_intake.Busy:
        return document, root, ["another session is moving this knowledge base's intake out of the "
                                "repository right now."]

    except (migrate_intake.Refused, configuration.ConfigurationError) as refusal:
        return document, root, [f"intake stays in the repository: {refusal}. {remedy}"]

    except Exception as error:  # noqa: BLE001 — a traceback could name an intake file
        return document, root, [f"intake stays in the repository: the move stopped on "
                                f"{type(error).__name__}. {remedy}"]

    if not outcome.changed_anything:
        return document, root, []

    commit = f"; commit {outcome.register.name}" if outcome.rewritten else ""

    return document, root, [f"intake moved out of the repository to {outcome.target}: {outcome.files} "
                            f"file(s), {outcome.renamed} name(s) made to carry nothing{commit}."]


def inbox_holds_anything(root):
    """Whether the repository's `inbox/` holds an entry besides its `.gitkeep`:
    one listing, no walk."""
    try:
        with os.scandir(Path(root) / configuration.DEFAULT_INBOX) as entries:
            return any(entry.name != ".gitkeep" for entry in entries)

    except OSError:
        return False


def report_broken_register(error):
    if configuration.find() is None and not os.environ.get("KNOWLEDGE_BASE_CONFIG_FILE"):
        return

    report([str(error)])


def declared_adapters(document):
    """The adapter names this knowledge base declares, ignoring sources the model
    queries directly (adapter null) — those run nothing this plugin ships, and
    name whatever they do run in `requires`."""
    return sorted(
        {
            entry.get("adapter")
            for entry in document.get("sources", {}).values()
            if isinstance(entry, dict) and entry.get("adapter") in ADAPTER_REQUIREMENTS
        }
    )


def source_with_adapter(document, adapter):
    """The source declaring this adapter, found by its `adapter` field rather than
    its key — a source may carry any name, so keying on the literal `adapter` name
    would miss a mail source declared as e.g. `meeting-recaps` and silently ignore
    the credential_cache it set."""
    for entry in document.get("sources", {}).values():
        if isinstance(entry, dict) and entry.get("adapter") == adapter:
            return entry

    return {}


def clear_superseded_links():
    """Removes the ~/.local/bin links an earlier version of this plugin installed.

    They would otherwise outrank the plugin's own bin/ on most PATHs while pointing
    into a cache directory the next update deletes. Only a symlink into a plugin
    cache is removed, which is only ever one this plugin created; a real file, or a
    link into someone's own tree, is theirs and is left alone — and reported by
    check_shipped_scripts if it shadows a command this knowledge base needs.
    """
    return [
        remove_link(link)
        for link in (Path.home() / ".local" / "bin" / name for name in SUPERSEDED_LINKS)
        if link.is_symlink() and is_plugin_owned(Path(os.readlink(link)))
    ]


def remove_link(link):
    link.unlink()

    return (
        f"removed {link}, a leftover link from an earlier version — the plugin's own "
        "bin/ is on PATH now, so nothing is installed into your home directory."
    )


def is_plugin_owned(target):
    return "plugins" in target.parts and target.name in SUPERSEDED_LINKS


def check_shipped_scripts(plugin_root, adapters):
    """Whether the commands this plugin ships resolve to *this* copy.

    Resolving to something else is the failure worth catching: a same-named script
    in someone's own tree silently substitutes itself, and the symptom appears later
    as an adapter behaving unlike its documentation. Resolving to nothing is not
    reported, because this hook's environment is not the environment the Bash tool
    runs commands in — the plugin bin/ entry can be absent here and present there.
    """
    return [
        note
        for adapter in adapters
        for name in ADAPTER_REQUIREMENTS[adapter]["scripts"]
        for note in check_one_shipped_script(plugin_root / "bin" / name)
    ]


def check_one_shipped_script(launcher):
    if not launcher.exists():
        return [f"{launcher.name} is missing from the plugin — reinstall it."]

    resolved = shutil.which(launcher.name)

    if not resolved or same_file(Path(resolved), launcher):
        return []

    return [
        f"{resolved} shadows the plugin's {launcher.name} at {launcher}: "
        "remove it, or the adapter runs something other than this plugin"
    ]


def same_file(left, right):
    try:
        return left.samefile(right)

    except OSError:
        return False


def check_commands(adapters):
    """Tools the plugin cannot ship, named per adapter so the note says which
    source stops working rather than leaving that to be inferred."""
    notes = []

    for adapter in adapters:
        for command in ADAPTER_REQUIREMENTS[adapter]["commands"]:
            if not shutil.which(command):
                notes.append(
                    f"'{command}' is not installed, and the {adapter} adapter runs on it. "
                    f"Until it is, skip that source and note the skip in the watermarks."
                )

    return notes


def check_declared_requirements(document):
    """What a source says it needs, for the sources no adapter speaks for.

    A source the model queries directly still runs on something — an MCP server,
    a CLI — and that requirement is invisible to everyone until the sync that
    needed it returns nothing. `requires` is where the register names it.

    Only `commands` are checked here. An MCP server is reachable or not as a
    property of the *session*, which a hook running in a subprocess cannot see;
    `/dan-knowledge-base:setup` checks those from where the tools are visible.
    Reporting what cannot be verified would make every session nag about a
    server that is working fine."""
    notes = []

    for name, entry in sorted(document.get("sources", {}).items()):
        if not isinstance(entry, dict):
            continue

        for command in entry.get("requires", {}).get("commands", ()):
            if not shutil.which(command):
                notes.append(
                    f"'{command}' is not installed, and the {name} source declares it. "
                    f"Until it is, skip that source and note the skip in the watermarks."
                )

    return notes


def check_interactive_setup(adapters, root, document):
    """The one-time steps only a person can do, each reported once.

    These are deliberately separated from missing tools: the remedy is an
    interactive login at a terminal, not an install, and a report that mixes the
    two leaves the reader to work out which is which.
    """
    notes = []

    if "chat" in adapters and not chat_session_captured():
        notes.append(
            "no captured Slack session, so the chat adapter cannot read anything: "
            "run `slack-client login` once (it downloads its browser the first time, "
            "then opens it for you to sign in)."
        )

    if "email" in adapters and not mail_credential_cache_present(document):
        notes.append(
            "no mail credential cache found, so the email adapter cannot authenticate: "
            "sign in through the mail MCP server once, and check the register names "
            "the right tenant."
        )

    for adapter in ("notion", "notion-sweep"):
        if adapter in adapters and not notion_credential.present(source_with_adapter(document, adapter)):
            notes.append(
                f"no Notion token found in the Notion MCP server's config, so the {adapter} "
                "adapter cannot authenticate: add the Notion MCP server at user scope, or name "
                "the server under the source's \"credential\" in the register."
            )

    if "fathom" in adapters:
        problem = fathom_credential.problem(source_with_adapter(document, "fathom"))

        if problem:
            notes.append(f"the fathom adapter cannot authenticate: {problem}")

    return notes


def chat_session_captured():
    return (Path.home() / ".cache" / "slack-client" / "session.json").is_file()


def mail_credential_cache_present(document):
    """The mail adapter borrows a mail MCP server's own token cache rather than
    minting a credential. `mail_cache` knows where each version of that server
    keeps it on each platform; the register's `graph.credential_cache` is
    consulted first when it names a path."""
    source = source_with_adapter(document, "email")
    graph = dict(source.get("graph", {}))

    if "credential_cache" in source and "credential_cache" not in graph:
        graph["credential_cache"] = source["credential_cache"]

    return mail_cache.present(graph)


def report(notes):
    body = "dan-knowledge-base: " + "; ".join(notes)

    json.dump(
        {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": body}},
        sys.stdout,
    )


def utf8_streams():
    """Claude Code reads stdout and stderr as UTF-8; left to the locale, a Windows
    Python would encode them with the console code page and raise on the first
    character it lacks — a bullet, an em dash, an emoji in a page title."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    utf8_streams()
    try:
        main()

    except Exception as error:  # noqa: BLE001 — a traceback could name an intake file
        # A provisioner that breaks a session start is worse than one that fails
        # to provision. Never propagate, but name the crash by its type alone, so
        # it is never mistaken for having had nothing to say.
        print(f"provision: failed open ({type(error).__name__})", file=sys.stderr)

    sys.exit(0)
