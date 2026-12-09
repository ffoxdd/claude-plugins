"""dan-knowledge-base's fan_out.py: the mechanical checks of distilling one batch
with several reader agents.

What it guards is that a note in the checkout only ever changes by one reader's
checked edit. So the cases that matter most are the ones where a check could
pass something it should not: an exposure that one reader reported but another
reader's directory still holds, a stop that fires before the exposed readers are
discarded, and a file in a reader's directory that is not one of its notes
reaching the checkout at bring-in.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import support

SCRIPT = support.script("dan-knowledge-base", "fan_out.py")

PASS, RUN_AGAIN, STOP, REFUSED = 0, 1, 2, 3

REGISTER = {"layout": {"notes": "notes", "intake": "state", "intake_name": "fan-out-case"},
            "sources": {}}

NOTES = {
    "notes/pricing.md": "---\nnote-type: accumulator\n---\n# Pricing\n",
    "notes/clients.md": "# Clients\n",
    "notes/clients/acme.md": "---\nnote-type: topic\n---\n# Acme\n",
    "notes/team-log.md": "---\nnote-type: log\n---\n# Log\n",
    "notes/pulse.md": "---\nnote-type: snapshot\n---\n# Pulse\n",
    "notes/spec.md": "---\nnote-type: 'mirror'\n---\n# Spec\n",
}


class KnowledgeBase:
    """A temporary git repository holding a register, notes, a scratch ignore
    rule and three intake items kept outside it, as a sync would see them."""

    def __init__(self, case):
        temporary = tempfile.TemporaryDirectory()
        case.addCleanup(temporary.cleanup)
        self.case = case
        self.base = Path(os.path.realpath(temporary.name))
        self.root = self.base / "knowledge-base"
        self.intake = self.base / "intake"
        self.plans = self.base / "plans"

        for directory in (self.root, self.intake, self.plans):
            directory.mkdir()

        (self.root / ".knowledge-base.json").write_text(json.dumps(REGISTER), encoding="utf-8")
        (self.root / ".gitignore").write_text("scratch/*\n!scratch/.gitkeep\n", encoding="utf-8")

        for note, text in NOTES.items():
            self.write(note, text)

        self.items = {}

        for name in ("a", "b", "c"):
            self.items[name] = str(self.intake / f"{name}.md")
            Path(self.items[name]).write_text(f"intake {name}\n", encoding="utf-8")

        self.git("init", "-q")
        self.commit("base")

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=Case", "-c", "user.email=case@example.com",
                               "-c", "core.autocrlf=false", *arguments],
                              cwd=str(self.root), capture_output=True, text=True, check=True).stdout

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

        return path

    def run(self, *arguments, cwd=None):
        return support.run_script(SCRIPT, arguments, cwd=str(cwd or self.root))

    def item(self, name):
        return self.items[name]

    def default_readers(self):
        return [
            {"name": "pricing", "notes": ["notes/pricing.md"], "items": [self.item("a"), self.item("b")]},
            {"name": "clients", "notes": ["notes/clients.md", "notes/clients/acme.md"],
             "items": [self.item("b"), self.item("c")]},
        ]

    def plan(self, readers=None, items=None, name="plan.json"):
        document = {"items": list(self.items.values()) if items is None else items,
                    "readers": self.default_readers() if readers is None else readers}
        path = self.plans / name
        path.write_text(json.dumps(document), encoding="utf-8")

        return path

    def prepare(self, readers=None):
        result = self.run("prepare", self.plan(readers))
        self.case.assertEqual(result.returncode, PASS, result.stdout + result.stderr)

        return result

    def reader_directory(self, name):
        return self.root / "scratch" / "readers" / name

    def state_path(self):
        return self.root / ".git" / "fan-out.json"

    def state(self):
        return support.read_json(self.state_path())

    def write_state(self, state):
        self.state_path().write_text(json.dumps(state), encoding="utf-8")

    def complete(self, name, read=None, exposed=(), refused=(), account=None):
        """Writes a reader's returned file and account, reading its whole brief
        unless told otherwise."""
        directory = self.reader_directory(name)
        brief = next(reader["brief"] for reader in self.state()["readers"] if reader["name"] == name)
        read = [item for item in brief if item not in exposed] if read is None else read
        document = {"read": list(read), "exposed": list(exposed), "refused": list(refused)}
        (directory / "returned.md").write_text("handoffs\n", encoding="utf-8")
        (directory / "account.json").write_text(
            json.dumps(document) if account is None else account, encoding="utf-8")

    def complete_all(self):
        for reader in self.state()["readers"]:
            self.complete(reader["name"])

    def edit_copy(self, name, note, text):
        (self.reader_directory(name) / note).write_text(text, encoding="utf-8")


def reader_line(result, name):
    prefix = f"reader {name}: "

    return next(line[len(prefix):] for line in result.stdout.splitlines() if line.startswith(prefix))


class PrepareTest(unittest.TestCase):

    def setUp(self):
        self.base = KnowledgeBase(self)

    def assertRefused(self, result, fragment):
        self.assertEqual(result.returncode, REFUSED, result.stdout + result.stderr)
        self.assertIn(fragment, result.stdout)
        self.assertFalse(self.base.state_path().exists())

    def test_prepare_copies_each_note_and_records_the_base(self):
        result = self.base.prepare()
        acme = self.base.reader_directory("clients") / "notes" / "clients" / "acme.md"

        self.assertEqual(acme.read_text(encoding="utf-8"), NOTES["notes/clients/acme.md"])
        self.assertEqual(sorted(os.listdir(self.base.reader_directory("pricing"))), ["notes"])
        self.assertEqual(self.base.state()["base"], self.base.git("rev-parse", "HEAD").strip())
        self.assertIn(f"reader pricing account {self.base.reader_directory('pricing') / 'account.json'}",
                      result.stdout)
        self.assertIn(f"reader clients returned {self.base.reader_directory('clients') / 'returned.md'}",
                      result.stdout)
        self.assertNotIn("# Pricing", result.stdout)

    def test_overlapping_sets_are_refused(self):
        readers = self.base.default_readers()
        readers[1]["notes"].append("notes/pricing.md")

        self.assertRefused(self.base.run("prepare", self.base.plan(readers)),
                           "note notes/pricing.md is in the sets of pricing and clients")

    def test_log_snapshot_and_mirror_notes_are_refused(self):
        for note, kind in (("notes/team-log.md", "log"), ("notes/pulse.md", "snapshot"),
                           ("notes/spec.md", "mirror")):
            with self.subTest(kind=kind):
                readers = self.base.default_readers()
                readers[0]["notes"].append(note)

                self.assertRefused(self.base.run("prepare", self.base.plan(readers)),
                                   f"is a {kind}, which no reader owns")

    def test_an_item_in_no_brief_is_refused(self):
        readers = self.base.default_readers()
        readers[1]["items"] = [self.base.item("b")]

        self.assertRefused(self.base.run("prepare", self.base.plan(readers)),
                           "items in no reader's brief: c.md")

    def test_an_item_outside_the_batch_is_refused(self):
        result = self.base.run("prepare", self.base.plan(items=[self.base.item("a"), self.base.item("b")]))

        self.assertRefused(result, "clients lists items outside the batch: c.md")

    def test_a_note_outside_the_notes_directory_is_refused(self):
        readers = self.base.default_readers()
        readers[0]["notes"].append(".gitignore")

        self.assertRefused(self.base.run("prepare", self.base.plan(readers)), "is not under notes/")

    def test_a_reader_name_that_is_not_a_slug_is_refused(self):
        for name in ("../escape", "Pricing"):
            with self.subTest(name=name):
                readers = self.base.default_readers()
                readers[0]["name"] = name

                self.assertRefused(self.base.run("prepare", self.base.plan(readers)),
                                   "is not lowercase letters, digits")

    def test_a_note_spelled_in_another_case_is_refused(self):
        """macOS and Windows open `notes/Pricing.md` as `notes/pricing.md`, so the
        two would pass as two notes with a writer each. Where the filesystem keeps
        case the miscased path does not exist, and is refused for that."""
        readers = self.base.default_readers()
        readers[1]["notes"].append("notes/Pricing.md")

        self.assertRefused(self.base.run("prepare", self.base.plan(readers)), "note notes/Pricing.md")

    def test_a_dirty_checkout_is_refused(self):
        self.base.write("notes/pricing.md", "edited\n")

        self.assertRefused(self.base.run("prepare", self.base.plan()), "uncommitted changes: notes/pricing.md")

    def test_unignored_reader_directories_are_refused(self):
        (self.base.root / ".gitignore").write_text("", encoding="utf-8")
        self.base.commit("drop the ignore rule")

        self.assertRefused(self.base.run("prepare", self.base.plan()), "is not git-ignored")

    def test_a_subdirectory_as_the_working_directory_is_refused(self):
        result = self.base.run("prepare", self.base.plan(), cwd=self.base.root / "notes")

        self.assertRefused(result, "run from the knowledge base's root")

    def test_leftover_reader_directories_are_refused_unless_cleared(self):
        leftover = self.base.reader_directory("old")
        leftover.mkdir(parents=True)
        (leftover / "returned.md").write_text("old\n", encoding="utf-8")

        self.assertRefused(self.base.run("prepare", self.base.plan()), "pass --clear")

        result = self.base.run("prepare", self.base.plan(), "--clear")

        self.assertEqual(result.returncode, PASS, result.stdout)
        self.assertFalse(leftover.exists())

    def test_a_leftover_state_file_is_refused_unless_cleared(self):
        self.base.state_path().write_text("{}", encoding="utf-8")
        result = self.base.run("prepare", self.base.plan())

        self.assertEqual(result.returncode, REFUSED, result.stdout)
        self.assertIn("an earlier run's state file", result.stdout)
        self.assertEqual(self.base.run("prepare", self.base.plan(), "--clear").returncode, PASS)
        self.assertEqual(len(self.base.state()["readers"]), 2)

    def test_the_state_is_kept_where_no_reader_writes(self):
        self.base.prepare()

        self.assertTrue(self.base.state_path().is_file())
        self.assertEqual(sorted(os.listdir(self.base.root / "scratch" / "readers")), ["clients", "pricing"])


class CheckTest(unittest.TestCase):

    def setUp(self):
        self.base = KnowledgeBase(self)
        self.base.prepare()

    def check(self):
        return self.base.run("check")

    def assertOwnFailure(self, result, reader, fragment):
        self.assertEqual(result.returncode, RUN_AGAIN, result.stdout)
        self.assertTrue(reader_line(result, reader).startswith("rerun: "), result.stdout)
        self.assertIn(fragment, reader_line(result, reader))

    def test_a_clean_round_passes(self):
        self.base.complete_all()
        self.base.edit_copy("pricing", "notes/pricing.md", "edited\n")
        result = self.check()

        self.assertEqual(result.returncode, PASS, result.stdout)
        self.assertEqual(reader_line(result, "pricing"), "pass")
        self.assertEqual(reader_line(result, "clients"), "pass")
        self.assertIn("result: every reader passes", result.stdout)

    def test_an_extra_file_fails_its_reader(self):
        self.base.complete_all()
        (self.base.reader_directory("pricing") / "notes" / "new.md").write_text("x\n", encoding="utf-8")

        self.assertOwnFailure(self.check(), "pricing", "unexpected file notes/new.md")

    def test_a_missing_note_copy_fails_its_reader(self):
        self.base.complete_all()
        (self.base.reader_directory("clients") / "notes" / "clients" / "acme.md").unlink()

        self.assertOwnFailure(self.check(), "clients", "missing notes/clients/acme.md")

    @unittest.skipIf(os.name == "nt", "creating a symbolic link needs a privilege on Windows")
    def test_a_symbolic_link_fails_its_reader_and_is_not_followed(self):
        self.base.complete_all()
        copy = self.base.reader_directory("pricing") / "notes" / "pricing.md"
        copy.unlink()
        copy.symlink_to(self.base.root / "notes" / "clients.md")

        self.assertOwnFailure(self.check(), "pricing", "symbolic link notes/pricing.md")

    def test_a_missing_account_fails_its_reader(self):
        self.base.complete_all()
        (self.base.reader_directory("pricing") / "account.json").unlink()

        self.assertOwnFailure(self.check(), "pricing", "missing account.json")

    def test_a_malformed_account_fails_its_reader(self):
        self.base.complete_all()

        for account, fragment in (("{not json", "not JSON"),
                                  (json.dumps({"read": []}), "must hold exactly"),
                                  (json.dumps({"read": [], "exposed": [], "refused": [{"path": 1}]}),
                                   '"refused" entries')):
            with self.subTest(account=account):
                self.base.complete("pricing", account=account)

                self.assertIn(fragment, reader_line(self.check(), "pricing"))

    def test_an_unaccounted_item_fails_its_reader(self):
        self.base.complete_all()
        self.base.complete("pricing", read=[self.base.item("a")])

        self.assertOwnFailure(self.check(), "pricing", "unaccounted: b.md")

    def test_an_item_outside_the_brief_fails_its_reader(self):
        self.base.complete_all()
        self.base.complete("pricing", read=[self.base.item(name) for name in "abc"])

        self.assertOwnFailure(self.check(), "pricing", "outside its brief: c.md")

    def test_a_refused_write_outside_its_directory_is_its_own_failure(self):
        self.base.complete_all()
        refusal = {"path": str(self.base.root / "notes" / "clients.md"), "operation": "write"}
        self.base.complete("pricing", refused=[refusal])

        self.assertOwnFailure(self.check(), "pricing", "a write outside its directory was refused")

    def test_a_second_own_failure_says_replace(self):
        self.base.complete_all()
        self.base.complete("pricing", read=[self.base.item("a")])

        self.assertOwnFailure(self.check(), "pricing", "unaccounted")
        self.assertOwnFailure(self.check(), "pricing", "unaccounted")

        self.assertEqual(self.base.run("reset", "pricing").returncode, PASS)
        self.base.complete("pricing", read=[self.base.item("a")])
        result = self.check()

        self.assertEqual(result.returncode, RUN_AGAIN)
        self.assertTrue(reader_line(result, "pricing").startswith("replace: "), result.stdout)
        self.assertEqual(self.base.run("reset", "pricing").returncode, REFUSED)

    def test_a_replacement_that_splits_the_set_partitions_it_exactly(self):
        self.base.complete_all()
        fragment = self.base.plans / "split.json"
        fragment.write_text(json.dumps({"readers": [
            {"name": "clients-index", "notes": ["notes/clients.md"], "items": [self.base.item("c")]},
        ]}), encoding="utf-8")

        result = self.base.run("replace", "clients", fragment)

        self.assertEqual(result.returncode, REFUSED)
        self.assertIn("partition clients's set exactly", result.stdout)

        fragment.write_text(json.dumps({"readers": [
            {"name": "clients-index", "notes": ["notes/clients.md"], "items": [self.base.item("c")]},
            {"name": "acme", "notes": ["notes/clients/acme.md"], "items": [self.base.item("b")]},
        ]}), encoding="utf-8")
        result = self.base.run("replace", "clients", fragment)

        self.assertEqual(result.returncode, PASS, result.stdout)
        self.assertFalse(self.base.reader_directory("clients").exists())
        self.assertIn(f"reader acme item {self.base.item('b')}", result.stdout)

        self.base.complete("clients-index")
        self.base.complete("acme", read=[])
        result = self.check()

        self.assertEqual(result.returncode, STOP, result.stdout)
        self.assertIn("a replacement failed", reader_line(result, "acme"))


class ExposureTest(unittest.TestCase):

    def setUp(self):
        self.base = KnowledgeBase(self)
        self.base.prepare()

    def test_an_exposure_discards_every_reader_whose_brief_holds_the_item(self):
        self.base.complete("pricing", exposed=[self.base.item("b")])
        self.base.complete("clients")
        result = self.base.run("check")

        self.assertEqual(result.returncode, RUN_AGAIN, result.stdout)
        self.assertEqual(reader_line(result, "pricing"), "discard-for-exposure: b.md")
        self.assertEqual(reader_line(result, "clients"), "discard-for-exposure: b.md")
        self.assertIn("exposed: b.md", result.stdout)
        self.assertFalse(self.base.reader_directory("pricing").exists())
        self.assertFalse(self.base.reader_directory("clients").exists())

    def test_a_reader_with_no_account_is_discarded_by_another_readers_exposure(self):
        self.base.complete("pricing", exposed=[self.base.item("b")])
        result = self.base.run("check")

        self.assertEqual(reader_line(result, "clients"), "discard-for-exposure: b.md")
        self.assertFalse(self.base.reader_directory("clients").exists())

    def test_an_exposed_item_leaves_later_briefs_and_costs_no_own_failure(self):
        self.base.complete("pricing", exposed=[self.base.item("b")])
        self.base.complete("clients")
        self.base.run("check")

        result = self.base.run("reset", "clients")

        self.assertEqual(result.returncode, PASS, result.stdout)
        self.assertIn(f"reader clients item {self.base.item('c')}", result.stdout)
        self.assertNotIn(self.base.item("b"), result.stdout)
        self.assertEqual(self.base.run("reset", "pricing").returncode, PASS)

        self.base.complete("clients", read=[])
        self.base.complete("pricing")
        result = self.base.run("check")

        self.assertTrue(reader_line(result, "clients").startswith("rerun: "), result.stdout)
        self.assertEqual(reader_line(result, "pricing"), "pass")
        self.assertEqual([reader["failed_attempts"] for reader in self.base.state()["readers"]], [[], [2]])


class StopTest(unittest.TestCase):

    def setUp(self):
        self.base = KnowledgeBase(self)
        self.base.prepare()
        self.base.complete_all()

    def assertStopped(self, result, fragment):
        self.assertEqual(result.returncode, STOP, result.stdout)
        self.assertIn(fragment, result.stdout)
        self.assertIn("result: stop", result.stdout)

    def test_a_moved_head_stops(self):
        self.base.write("notes/team-log.md", "---\nnote-type: log\n---\n# Log\nentry\n")
        self.base.commit("stray")

        self.assertStopped(self.base.run("check"), "changed since: notes/team-log.md")

    def test_a_failure_nobody_planned_for_stops(self):
        """Python's own exit for an uncaught exception is 1, the status that tells a
        session to run readers again."""
        shutil.rmtree(self.base.root / "scratch" / "readers")

        result = self.base.run("check")

        self.assertEqual(result.returncode, STOP, result.stdout)
        self.assertIn("stop: the command failed with", result.stdout)

    def test_an_untracked_file_in_the_checkout_stops(self):
        self.base.write("notes/stray.md", "stray\n")

        self.assertStopped(self.base.run("check"), "uncommitted changes: notes/stray.md")

    def test_a_refused_write_under_its_own_directory_stops(self):
        refusal = {"path": str(self.base.reader_directory("pricing") / "notes" / "pricing.md"),
                   "operation": "write"}
        self.base.complete("pricing", refused=[refusal])

        self.assertStopped(self.base.run("check"), "a write under its own directory was refused")

    def test_a_refused_read_of_an_item_stops(self):
        self.base.complete("pricing", refused=[{"path": self.base.item("a"), "operation": "read"}])

        self.assertStopped(self.base.run("check"), "a read of a.md was refused")

    def test_a_refused_read_of_anything_else_stops_too(self):
        """A reader also reads its writing rules and other notes, and a rerun
        reads them again."""
        rules = str(self.base.base / "rules" / "SKILL.md")
        self.base.complete("pricing", refused=[{"path": rules, "operation": "read"}])
        result = self.base.run("check")

        self.assertStopped(result, "a read of SKILL.md was refused")
        self.assertTrue(reader_line(result, "pricing").startswith("stop: "), result.stdout)

    def test_an_exposure_still_discards_its_readers_before_a_stop(self):
        self.base.complete("clients", exposed=[self.base.item("c")])
        self.base.write("notes/stray.md", "stray\n")
        result = self.base.run("check")

        self.assertStopped(result, "uncommitted changes")
        self.assertIn("exposed: c.md", result.stdout)
        self.assertFalse(self.base.reader_directory("clients").exists())
        self.assertTrue(self.base.reader_directory("pricing").exists())

    def test_an_unknown_entry_beside_the_readers_stops(self):
        (self.base.root / "scratch" / "readers" / "elsewhere.md").write_text("x\n", encoding="utf-8")

        self.assertStopped(self.base.run("check"), "holds elsewhere.md, which is no reader's")

    def test_a_state_file_written_beside_the_readers_changes_nothing(self):
        before = self.base.state()
        forged = dict(before, readers=[dict(before["readers"][0], notes=[".gitignore"])])
        (self.base.root / "scratch" / "readers" / ".fan-out.json").write_text(
            json.dumps(forged), encoding="utf-8")
        result = self.base.run("check")

        self.assertStopped(result, "holds .fan-out.json, which is no reader's")
        self.assertEqual(reader_line(result, "pricing"), "pass")
        self.assertEqual(self.base.state()["readers"][0]["notes"], before["readers"][0]["notes"])


class BringInTest(unittest.TestCase):

    def setUp(self):
        self.base = KnowledgeBase(self)
        self.base.prepare()

    def test_bring_in_copies_only_owned_notes(self):
        self.base.complete_all()
        self.base.edit_copy("pricing", "notes/pricing.md", "pricing edited\n")
        self.base.edit_copy("clients", "notes/clients/acme.md", "acme edited\n")
        result = self.base.run("bring-in")

        self.assertEqual(result.returncode, PASS, result.stdout)
        self.assertEqual((self.base.root / "notes" / "pricing.md").read_text(encoding="utf-8"),
                         "pricing edited\n")
        status = sorted(self.base.git("status", "--porcelain").splitlines())
        self.assertEqual(status, [" M notes/clients/acme.md", " M notes/pricing.md"])
        self.assertIn("brought in 3 notes, 2 changed", result.stdout)
        self.assertTrue(self.base.reader_directory("pricing").joinpath("returned.md").exists())

    def test_a_copy_of_another_note_never_arrives(self):
        self.base.complete_all()
        stray = self.base.reader_directory("pricing") / "notes" / "clients.md"
        stray.write_text("written by pricing\n", encoding="utf-8")
        result = self.base.run("bring-in")

        self.assertEqual(result.returncode, RUN_AGAIN, result.stdout)
        self.assertEqual((self.base.root / "notes" / "clients.md").read_text(encoding="utf-8"),
                         NOTES["notes/clients.md"])
        self.assertEqual(self.base.git("status", "--porcelain"), "")

    def test_bring_in_refuses_when_a_reader_is_not_passing(self):
        self.base.complete("pricing")
        self.base.edit_copy("pricing", "notes/pricing.md", "pricing edited\n")
        result = self.base.run("bring-in")

        self.assertEqual(result.returncode, RUN_AGAIN, result.stdout)
        self.assertIn("refused: notes are brought in only when", result.stdout)
        self.assertEqual(self.base.git("status", "--porcelain"), "")

    def test_bring_in_refuses_when_the_checkout_moved(self):
        self.base.complete_all()
        self.base.edit_copy("pricing", "notes/pricing.md", "pricing edited\n")
        self.base.write("notes/team-log.md", "---\nnote-type: log\n---\nmoved\n")
        self.base.commit("moved")
        result = self.base.run("bring-in")

        self.assertEqual(result.returncode, STOP, result.stdout)
        self.assertEqual((self.base.root / "notes" / "pricing.md").read_text(encoding="utf-8"),
                         NOTES["notes/pricing.md"])

    def test_a_tampered_state_is_refused_and_nothing_is_copied(self):
        """A state naming a note outside the notes directory, with a copy of that
        path planted in the reader's directory, is never acted on."""
        self.base.complete_all()
        state = self.base.state()
        state["readers"][0]["notes"] = [".gitignore"]
        self.base.write_state(state)
        (self.base.reader_directory("pricing") / ".gitignore").write_text("planted\n", encoding="utf-8")

        for command in ("check", "bring-in"):
            with self.subTest(command=command):
                result = self.base.run(command)

                self.assertEqual(result.returncode, REFUSED, result.stdout)
                self.assertIn("fails its checks", result.stdout)
                self.assertIn("note .gitignore is not under notes/", result.stdout)

        self.assertEqual((self.base.root / ".gitignore").read_text(encoding="utf-8"),
                         "scratch/*\n!scratch/.gitkeep\n")
        self.assertEqual(self.base.git("status", "--porcelain"), "")

    def test_a_state_with_overlapping_sets_is_refused(self):
        state = self.base.state()
        state["readers"][1]["notes"].append("notes/pricing.md")
        self.base.write_state(state)
        result = self.base.run("check")

        self.assertEqual(result.returncode, REFUSED, result.stdout)
        self.assertIn("is in the sets of pricing and clients", result.stdout)

    def test_finish_deletes_the_readers_directories_and_the_state(self):
        result = self.base.run("finish")

        self.assertEqual(result.returncode, PASS, result.stdout)
        self.assertEqual(result.stdout, "removed scratch/readers\nremoved the state file\n")
        self.assertFalse((self.base.root / "scratch" / "readers").exists())
        self.assertFalse(self.base.state_path().exists())
        self.assertEqual(self.base.run("check").returncode, REFUSED)


if __name__ == "__main__":
    unittest.main()
