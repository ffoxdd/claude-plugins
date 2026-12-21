"""Where a knowledge base's raw intake lives: in the repository, or in one per-user
state directory outside every repository.

What is pinned here is the resolver every reader of the intake path goes
through, and the confinement it enforces for both layouts: a resolved intake
path lies under the repository root or under `<intake home>/<intake_name>/`, and
nowhere else. Then each reader in turn — the adapters, retention, the scaffold,
the session-start provisioner, and the migration that moves an in-repository
intake out — against a throwaway intake home, so the developer's own is never
touched.
"""

import builtins
import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest import mock

import support
from test_knowledge_base import ADAPTER_SCRIPTS, PLUGIN, STUB_CHAT_CLIENT, adapter, write_register

sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))

import configuration  # noqa: E402

OLD = 40 * 24 * 60 * 60


# A repository that is not the case's own, as a claim marker names it.
OTHER_REPOSITORY = str(Path(tempfile.gettempdir()).resolve() / "another-repository")


def state_layout(name="sample-kb", **extra):
    return {"intake": "state", "intake_name": name, "notes": "notes", **extra}


def claim(folder, owner):
    """The folder as the repository at `owner` leaves it once it claimed it."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".intake-claim").write_text(str(owner) + "\n", encoding="utf-8")


class StateHomeCase(unittest.TestCase):
    """A throwaway intake home for the case, set for in-process calls and for every
    script it runs, and a throwaway repository beside it."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.state = self.base / "state"
        self.home = self.state / "knowledge-base"
        self.root = self.base / "repository"
        self.root.mkdir()
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_script(self, name, arguments=(), **environment):
        return support.run_script(support.script(PLUGIN, name), arguments=arguments,
                                  KNOWLEDGE_BASE_CONFIG_FILE=str(self.config),
                                  XDG_STATE_HOME=str(self.state), **environment)

    def write(self, layout, **document):
        self.config = write_register(self.root, {"layout": layout, "sources": {}, **document})

        return self.config


class IntakeHomeTest(unittest.TestCase):
    """One function computes the intake home, for every platform's spelling."""

    def test_posix_default(self):
        self.assertEqual(configuration.intake_home({"HOME": "/home/sample"}, windows=False),
                         PurePosixPath("/home/sample/.local/state/knowledge-base"))

    def test_an_absolute_xdg_state_home_wins_everywhere(self):
        self.assertEqual(
            configuration.intake_home({"HOME": "/home/sample", "XDG_STATE_HOME": "/srv/state"},
                                      windows=False),
            PurePosixPath("/srv/state/knowledge-base"))
        self.assertEqual(
            configuration.intake_home({"XDG_STATE_HOME": "D:\\state",
                                       "LOCALAPPDATA": "C:\\Users\\sample\\AppData\\Local"},
                                      windows=True),
            PureWindowsPath("D:\\state\\knowledge-base"))

    def test_a_relative_xdg_state_home_is_ignored(self):
        self.assertEqual(
            configuration.intake_home({"HOME": "/home/sample", "XDG_STATE_HOME": "state"},
                                      windows=False),
            PurePosixPath("/home/sample/.local/state/knowledge-base"))

    def test_windows_default_is_local_app_data(self):
        self.assertEqual(
            configuration.intake_home({"LOCALAPPDATA": "C:\\Users\\sample\\AppData\\Local"},
                                      windows=True),
            PureWindowsPath("C:\\Users\\sample\\AppData\\Local\\knowledge-base"))

    def test_windows_without_local_app_data_uses_the_profile(self):
        self.assertEqual(
            configuration.intake_home({"USERPROFILE": "C:\\Users\\sample"}, windows=True),
            PureWindowsPath("C:\\Users\\sample\\AppData\\Local\\knowledge-base"))

    def test_the_native_answer_is_a_concrete_path(self):
        self.assertIsInstance(configuration.intake_home(), Path)
        self.assertEqual(configuration.intake_home().name, "knowledge-base")


class IntakeNameTest(unittest.TestCase):
    def test_one_plain_segment_is_accepted(self):
        for name in ("sample-kb", "Notes_2026", "a.b", "x"):
            with self.subTest(name=name):
                self.assertIsNone(configuration.intake_name_problem(name))

    def test_anything_else_is_refused(self):
        for name in (".", "..", "", "a/b", "a\\b", "/etc", "C:\\x", "../escape", "a b", 5, None):
            with self.subTest(name=name):
                self.assertIsNotNone(configuration.intake_name_problem(name))

    def test_the_default_is_the_directory_name_made_safe(self):
        self.assertEqual(configuration.default_intake_name(Path("/x/Sample Notes (2026)")),
                         "Sample-Notes--2026-")
        self.assertEqual(configuration.default_intake_name(Path("/x/...")), "knowledge-base")

    def test_a_name_whose_waiver_would_be_the_source_definitions_is_reserved_when_chosen(self):
        """`<configuration home>/sources.json` is the machine's source definitions,
        so no new knowledge base may take a name that keys its waiver there. A
        register already holding one still loads."""
        for name in ("sources", "Sources", "SOURCES"):
            with self.subTest(name=name):
                self.assertIsNone(configuration.intake_name_problem(name))
                self.assertIn("reserved", configuration.chosen_intake_name_problem(name))

        self.assertIsNone(configuration.chosen_intake_name_problem("sources-kb"))
        self.assertEqual(configuration.default_intake_name(Path("/x/Sources")), "knowledge-base")


class ResolverTest(StateHomeCase):
    def resolve(self, layout):
        return configuration.intake_directory({"layout": layout}, self.root)

    def test_an_in_repository_layout_resolves_under_the_root(self):
        self.assertEqual(self.resolve({"inbox": "inbox"}), self.root / "inbox")
        self.assertEqual(self.resolve({}), self.root / "inbox")

    def test_a_state_layout_resolves_under_the_intake_home(self):
        self.assertEqual(self.resolve(state_layout()), self.home / "sample-kb")

    def test_a_state_layout_beside_an_inbox_is_refused(self):
        for key in ("inbox", "processed"):
            with self.subTest(key=key):
                self.write(state_layout(**{key: "inbox"}))

                with self.assertRaises(configuration.ConfigurationError) as raised:
                    configuration.load(self.root)

                self.assertIn(f'"layout.{key}"', str(raised.exception))

    def test_an_unknown_intake_value_is_refused(self):
        self.write({"intake": "elsewhere"})

        with self.assertRaises(configuration.ConfigurationError):
            configuration.load(self.root)

    def test_a_name_that_escapes_is_refused(self):
        for name in ("../escape", "/etc", "..", "a/b"):
            with self.subTest(name=name):
                self.write(state_layout(name))

                with self.assertRaises(configuration.ConfigurationError) as raised:
                    configuration.load(self.root)

                self.assertIn('"layout.intake_name"', str(raised.exception))

                with self.assertRaises(configuration.ConfigurationError):
                    self.resolve(state_layout(name))

    def test_a_state_directory_linked_elsewhere_is_refused(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        self.home.mkdir(parents=True)

        try:
            (self.home / "sample-kb").symlink_to(elsewhere, target_is_directory=True)

        except OSError:
            self.skipTest("this platform cannot create a symbolic link here")

        with self.assertRaises(configuration.ConfigurationError) as raised:
            self.resolve(state_layout())

        self.assertIn("not directly under the intake home", str(raised.exception))

    def test_a_folder_claimed_by_another_knowledge_base_is_refused(self):
        claim(self.home / "sample-kb", OTHER_REPOSITORY)

        with self.assertRaises(configuration.ConfigurationError) as raised:
            self.resolve(state_layout())

        self.assertIn("belongs to another knowledge base", str(raised.exception))

    def test_an_unclaimed_folder_is_claimable_only_while_empty(self):
        folder = self.home / "sample-kb"
        folder.mkdir(parents=True)

        self.assertEqual(self.resolve(state_layout()), folder)

        (folder / "stray.md").write_text("synthetic", encoding="utf-8")

        with self.assertRaises(configuration.ConfigurationError) as raised:
            self.resolve(state_layout())

        self.assertIn("holds files but no claim", str(raised.exception))

    def test_a_register_carrying_an_intake_id_is_accepted_and_the_key_ignored(self):
        self.write(state_layout(intake_id="0123456789abcdef0123456789abcdef"))

        document, root = configuration.load(self.root)

        self.assertEqual(configuration.intake_directory(document, root), self.home / "sample-kb")

    def test_the_example_register_loads(self):
        example = json.loads((support.plugin_root(PLUGIN) / "config" / "example.json").read_text(encoding="utf-8"))

        self.assertIsNone(configuration.layout_problem(example["layout"]))

    def test_the_marker_holds_the_repository_root_and_nothing_else(self):
        configuration.prepare_intake_directory({"layout": state_layout()}, self.root)

        self.assertEqual((self.home / "sample-kb" / ".intake-claim").read_text(encoding="utf-8"),
                         f"{self.root}\n")

    def test_a_marker_naming_this_repository_another_way_is_this_repository(self):
        """By identity where the path exists: the case on a filesystem that ignores
        it, and a link to the root."""
        folder = self.home / "sample-kb"
        swapped = str(self.root).swapcase()
        insensitive = os.path.exists(swapped) and os.path.samefile(swapped, self.root)
        claim(folder, swapped)

        if insensitive:
            self.assertEqual(self.resolve(state_layout()), folder)
        else:
            with self.assertRaises(configuration.ConfigurationError):
                self.resolve(state_layout())

        link = self.base / "linked-repository"

        try:
            link.symlink_to(self.root, target_is_directory=True)

        except OSError:
            self.skipTest("this platform cannot create a symbolic link here")

        claim(folder, link)
        self.assertEqual(self.resolve(state_layout()), folder)

    def test_a_marker_in_an_older_form_names_another_repository(self):
        claim(self.home / "sample-kb", "0123456789abcdef0123456789abcdef")

        with self.assertRaises(configuration.ConfigurationError) as raised:
            self.resolve(state_layout())

        self.assertIn("belongs to another knowledge base", str(raised.exception))
        self.assertIn("migrate_intake.py --adopt", str(raised.exception))

    def test_a_state_home_inside_the_repository_is_refused(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            with self.assertRaises(configuration.ConfigurationError) as raised:
                self.resolve(state_layout())

        self.assertIn("outside every repository", str(raised.exception))

    def test_a_path_under_a_state_intake_may_not_climb_out(self):
        document = {"layout": state_layout()}

        self.assertEqual(configuration.intake_path(document, self.root, "chat"),
                         self.home / "sample-kb" / "chat")

        for relative in ("../other-kb", "../../escape", "chat/../../x"):
            with self.subTest(relative=relative):
                with self.assertRaises(configuration.ConfigurationError):
                    configuration.intake_path(document, self.root, relative)

    def test_a_path_under_an_in_repository_intake_keeps_its_confinement(self):
        document = {"layout": {"inbox": "inbox"}}

        self.assertEqual(configuration.intake_path(document, self.root, "chat"),
                         self.root / "inbox" / "chat")

        with self.assertRaises(configuration.ConfigurationError):
            configuration.intake_path(document, self.root, "../../escape")

    def test_the_script_prints_where_intake_goes(self):
        self.write(state_layout())

        result = support.run_script(
            support.plugin_root(PLUGIN) / ADAPTER_SCRIPTS / "raw_directory.py",
            KNOWLEDGE_BASE_CONFIG_FILE=str(self.config), XDG_STATE_HOME=str(self.state))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()), self.home / "sample-kb")


class StateAdapterTest(StateHomeCase):
    """An adapter writes under the state directory, creating it owner-only, and
    nowhere in the repository."""

    def setUp(self):
        super().setUp()
        client = support.stub_command(self.base / "stub-chat", STUB_CHAT_CLIENT)
        self.config = write_register(self.root, {
            "layout": state_layout(),
            "sources": {"chat": {"adapter": "chat", "client_command": str(client)}},
        })
        self.intake = self.home / "sample-kb"

    def export(self, output):
        return support.run_script(adapter("chat_export.py"), arguments=["1000.0", str(output)],
                                  KNOWLEDGE_BASE_CONFIG_FILE=str(self.config),
                                  XDG_STATE_HOME=str(self.state))

    def test_raw_text_and_the_export_land_in_the_state_directory(self):
        subprocess.run(["git", "init", "--quiet", str(self.root)], check=True,
                       timeout=support.HANG_TIMEOUT_SECONDS)

        result = self.export(self.intake / "export.md")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.intake / "export.md").is_file())
        self.assertEqual(sorted(path.name for path in (self.intake / "chat").glob("*.md")),
                         ["C001.md", "C002.md", "C003.md", "C004.md"])
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), [".git", ".knowledge-base.json"])

    @unittest.skipIf(os.name == "nt", "Windows has no mode bits for this")
    def test_the_state_directories_are_owner_only(self):
        result = self.export(self.intake / "export.md")
        self.assertEqual(result.returncode, 0, result.stderr)

        for folder in (self.home, self.intake):
            with self.subTest(folder=folder):
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_an_intake_home_in_another_work_tree_must_be_ignored_there(self):
        subprocess.run(["git", "init", "--quiet", str(self.state)], check=True,
                       timeout=support.HANG_TIMEOUT_SECONDS)

        result = self.export(self.intake / "export.md")

        self.assertEqual(result.returncode, 1)
        self.assertIn("not git-ignored", result.stderr)

        (self.state / ".gitignore").write_text("knowledge-base/\n", encoding="utf-8")

        self.assertEqual(self.export(self.intake / "export.md").returncode, 0)

    def test_a_folder_that_cannot_be_created_is_one_line(self):
        self.state.mkdir(parents=True)
        self.home.write_text("a file where the intake home goes", encoding="utf-8")

        result = self.export(self.intake / "export.md")

        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("could not be created or claimed", result.stderr)

    def test_an_output_in_the_repository_is_refused(self):
        result = self.export(self.root / "inbox" / "export.md")

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"outside the intake directory {self.intake}", result.stderr)
        self.assertFalse((self.root / "inbox").exists())


class StateRetentionTest(StateHomeCase):
    def setUp(self):
        super().setUp()
        self.intake = self.home / "sample-kb"
        self.processed = self.intake / "processed"
        self.processed.mkdir(parents=True)
        claim(self.intake, self.root)
        self.write(state_layout(retention_days=30))

    def aged(self, path, age):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic intake", encoding="utf-8")
        moment = datetime.now().timestamp() - age
        os.utime(path, (moment, moment))

        return path

    def test_deletes_old_processed_intake_and_nothing_else(self):
        old = self.aged(self.processed / "2026" / "OLD-NAME-MARKER.md", OLD)
        recent = self.aged(self.processed / "recent.md", 0)
        unprocessed = self.aged(self.intake / "queued.md", OLD)
        other = self.aged(self.home / "other-kb" / "processed" / "old.md", OLD)
        claim(self.home / "other-kb", OTHER_REPOSITORY)
        note = self.aged(self.root / "notes" / "old.md", OLD)

        result = self.run_script("retention.py")

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout.splitlines(), [
            "knowledge-base retention: 1 processed intake file(s) older than 30 day(s) deleted"])
        self.assertFalse(old.exists())
        self.assertFalse(old.parent.exists())

        for kept in (recent, unprocessed, other, note):
            with self.subTest(kept=kept):
                self.assertTrue(kept.exists())

    def test_a_state_directory_that_does_not_exist_yet_deletes_nothing_quietly(self):
        self.write(state_layout("not-yet", retention_days=30))

        result = self.run_script("retention.py")

        self.assertEqual(result.returncode, 0)
        self.assertIn(" 0 processed intake file(s)", result.stdout)
        self.assertFalse((self.home / "not-yet").exists())

    def test_a_state_directory_linked_elsewhere_is_refused_loudly(self):
        elsewhere = self.base / "elsewhere"
        old = self.aged(elsewhere / "processed" / "old.md", OLD)
        claim(elsewhere, self.root)
        self.write(state_layout("linked", retention_days=30))

        try:
            (self.home / "linked").symlink_to(elsewhere, target_is_directory=True)

        except OSError:
            self.skipTest("this platform cannot create a symbolic link here")

        result = self.run_script("retention.py")

        self.assertEqual(result.returncode, 1)
        self.assertIn("nothing deleted", result.stdout)
        self.assertTrue(old.exists())

    def test_a_processed_directory_reached_through_a_link_is_refused(self):
        elsewhere = self.base / "elsewhere"
        old = self.aged(elsewhere / "old.md", OLD)
        self.processed.rmdir()

        try:
            self.processed.symlink_to(elsewhere, target_is_directory=True)

        except OSError:
            self.skipTest("this platform cannot create a symbolic link here")

        result = self.run_script("retention.py")

        self.assertEqual(result.returncode, 1)
        self.assertIn("reached through a link", result.stdout)
        self.assertTrue(old.exists())

    def test_session_start_reports_the_refusal(self):
        self.write({"intake": "state", "intake_name": "..", "retention_days": 30})

        result = support.succeeded(self.run_script("provision.py", HOME=str(self.base)))

        self.assertIn("layout.intake_name", result.stdout)


class ProvisionCrashTest(StateHomeCase):
    """The provisioner swallows a crash so a session always starts, which leaves a
    crash looking exactly like having nothing to say unless it is named on stderr,
    by type alone: a traceback could name an intake file."""

    def run_crashing(self, target):
        return support.run_crashing(support.script(PLUGIN, "provision.py"), target,
                                    KNOWLEDGE_BASE_CONFIG_FILE=str(self.config),
                                    XDG_STATE_HOME=str(self.state), HOME=str(self.base))

    def test_a_crash_in_main_fails_open_and_is_named_by_type(self):
        self.write(state_layout(retention_days=30))

        result = self.run_crashing("configuration:load")

        self.assertEqual(result.stdout, "")
        support.assert_crash_seen(self, result, "provision: failed open (InjectedCrash)")

    def test_a_crash_in_retention_costs_its_line_and_is_named_by_type(self):
        """The register requires a session this run is not in, so there is a note
        the crash must not silence."""
        self.write(state_layout(retention_days=30), session={"required_variable": SESSION_VARIABLE})

        result = self.run_crashing("retention:enforce")

        self.assertIn("a sync cannot run in this session", result.stdout)
        self.assertNotIn("retention", result.stdout)
        support.assert_crash_seen(self, result, "provision: retention failed (InjectedCrash)")


class StrandedIntakeTest(StateHomeCase):
    def provision(self):
        result = support.succeeded(self.run_script("provision.py", HOME=str(self.base)))

        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] \
            if result.stdout.strip() else ""

    def test_entries_left_in_the_repository_inbox_are_moved_and_counted_not_named(self):
        self.write(state_layout())
        inbox = self.root / "inbox"
        inbox.mkdir()
        (inbox / ".gitkeep").touch()
        (inbox / "20260101_NAME-MARKER.md").write_text("synthetic", encoding="utf-8")

        note = self.provision()

        self.assertIn("1 file(s)", note)
        self.assertNotIn("commit", note)
        self.assertNotIn("NAME-MARKER", note)
        self.assertEqual([path.name for path in inbox.iterdir()], [".gitkeep"])

    def test_an_empty_inbox_or_an_in_repository_layout_says_nothing(self):
        inbox = self.root / "inbox"
        inbox.mkdir()
        (inbox / ".gitkeep").touch()
        self.write(state_layout())

        self.assertEqual(self.provision(), "")

        (inbox / "queued.md").write_text("synthetic", encoding="utf-8")
        self.write({"inbox": "inbox", "intake": "repository"})

        self.assertEqual(self.provision(), "")


class ConfigurationHomeTest(unittest.TestCase):
    """The per-user configuration home resolves as the intake home does."""

    def test_posix_default(self):
        self.assertEqual(
            configuration.configuration_home({"HOME": "/home/sample"}, windows=False),
            PurePosixPath("/home/sample/.config/knowledge-base"))

    def test_an_absolute_xdg_config_home_wins(self):
        self.assertEqual(
            configuration.configuration_home({"HOME": "/home/sample",
                                              "XDG_CONFIG_HOME": "/srv/configuration"},
                                             windows=False),
            PurePosixPath("/srv/configuration/knowledge-base"))

    def test_a_relative_xdg_config_home_is_ignored(self):
        self.assertEqual(
            configuration.configuration_home({"HOME": "/home/sample",
                                              "XDG_CONFIG_HOME": "configuration"},
                                             windows=False),
            PurePosixPath("/home/sample/.config/knowledge-base"))

    def test_windows_default_is_app_data(self):
        self.assertEqual(
            configuration.configuration_home({"APPDATA": "C:\\Users\\sample\\AppData\\Roaming"},
                                             windows=True),
            PureWindowsPath("C:\\Users\\sample\\AppData\\Roaming\\knowledge-base"))

    def test_windows_without_app_data_uses_the_profile(self):
        self.assertEqual(
            configuration.configuration_home({"USERPROFILE": "C:\\Users\\sample"}, windows=True),
            PureWindowsPath("C:\\Users\\sample\\AppData\\Roaming\\knowledge-base"))


SESSION_VARIABLE = "KNOWLEDGE_BASE_TEST_WAIVED_SESSION"


class SessionWaiverTest(StateHomeCase):
    """One person's machine may waive the register's session requirement, by a file
    in the configuration home holding exactly `{"session": {"required": false}}`."""

    def setUp(self):
        super().setUp()
        self.configuration_home = self.base / "configuration"
        self.environ = {"XDG_CONFIG_HOME": str(self.configuration_home)}
        self.document = {"layout": state_layout(), "sources": {},
                         "session": {"required_variable": SESSION_VARIABLE}}
        self.waiver = self.configuration_home / "knowledge-base" / "sample-kb.json"

    def write_waiver(self, text):
        self.waiver.parent.mkdir(parents=True, exist_ok=True)
        self.waiver.write_text(text, encoding="utf-8")

    def refusal(self, document=None, **environment):
        return configuration.session_refusal(document or self.document,
                                             {**self.environ, **environment})

    def provision(self, **environment):
        self.config = write_register(self.root, self.document)
        result = support.succeeded(self.run_script(
            "provision.py", HOME=str(self.base), XDG_CONFIG_HOME=str(self.configuration_home),
            **environment))

        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] \
            if result.stdout.strip() else ""

    def test_the_waiver_file_lifts_the_refusal(self):
        self.write_waiver('{"session": {"required": false}}')

        self.assertIsNone(self.refusal())
        self.assertTrue(configuration.session_requirement_waived(self.document, self.environ))

    def test_anything_but_a_literal_false_waives_nothing(self):
        for text in ('{"session": {"required": true}}', '{"session": {"required": "false"}}',
                     '{"session": {"required": 0}}', '{"session": false}', "[false]", "false",
                     "{not json", ""):
            with self.subTest(text=text):
                self.write_waiver(text)

                self.assertIn(SESSION_VARIABLE, self.refusal())

    def test_no_waiver_file_waives_nothing(self):
        self.assertIn(SESSION_VARIABLE, self.refusal())

    def test_an_unreadable_waiver_waives_nothing(self):
        self.waiver.mkdir(parents=True)

        self.assertIn(SESSION_VARIABLE, self.refusal())

    def test_a_repository_layout_is_never_waived(self):
        self.write_waiver('{"session": {"required": false}}')
        document = {**self.document, "layout": {"notes": "notes", "intake": "repository",
                                                "intake_name": "sample-kb"}}

        self.assertIsNone(configuration.session_waiver_path(document, self.environ))
        self.assertIn(SESSION_VARIABLE, self.refusal(document))

    def test_the_session_variable_alone_still_suffices(self):
        self.write_waiver('{"session": {"required": false}}')

        self.assertIsNone(self.refusal(**{SESSION_VARIABLE: "1"}))
        self.waiver.unlink()
        self.assertIsNone(self.refusal(**{SESSION_VARIABLE: "1"}))

    def test_a_reserved_intake_name_is_never_waived_by_the_source_definitions(self):
        definitions = self.configuration_home / "knowledge-base" / "sources.json"
        definitions.parent.mkdir(parents=True, exist_ok=True)
        definitions.write_text('{"session": {"required": false}, "sources": {}}', encoding="utf-8")
        document = {**self.document, "layout": {**self.document["layout"], "intake_name": "sources"}}

        self.assertIsNone(configuration.session_waiver_path(document, self.environ))
        self.assertIn(SESSION_VARIABLE, self.refusal(document))

    def test_the_waiver_is_looked_for_under_xdg_config_home(self):
        self.assertEqual(configuration.session_waiver_path(self.document, self.environ),
                         self.waiver)

    def test_an_adapter_reads_its_source_on_a_waived_machine(self):
        self.document["sources"] = {"sample": {"adapter": None}}
        self.config = write_register(self.root, self.document)
        self.write_waiver('{"session": {"required": false}}')
        environment = {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config), **self.environ}

        with mock.patch.dict(os.environ, environment):
            os.environ.pop(SESSION_VARIABLE, None)

            self.assertEqual(configuration.source("sample"), {"adapter": None})
            self.waiver.unlink()

            with self.assertRaises(configuration.ConfigurationError):
                configuration.source("sample")

    def test_session_start_names_the_waiver_instead_of_refusing(self):
        self.write_waiver('{"session": {"required": false}}')

        note = self.provision()

        self.assertIn(f"is waived on this machine by {self.waiver}", note)
        self.assertIn("hand each batch to the covered gate", note)
        self.assertNotIn("a sync cannot run", note)

    def test_session_start_refuses_without_mentioning_a_waiver(self):
        note = self.provision()

        self.assertIn("a sync cannot run in this session", note)
        self.assertNotIn("waive", note)

    def test_session_start_says_nothing_inside_the_required_session(self):
        self.write_waiver('{"session": {"required": false}}')

        self.assertEqual(self.provision(**{SESSION_VARIABLE: "1"}), "")


class StateScaffoldTest(StateHomeCase):
    def scaffold(self, *arguments):
        return support.run_script(support.script(PLUGIN, "scaffold.py"),
                                  arguments=[self.root, *arguments], XDG_STATE_HOME=str(self.state))

    def test_a_new_knowledge_base_keeps_intake_outside(self):
        self.root = self.base / "Sample Notes"
        self.root.mkdir()

        result = self.scaffold()

        self.assertEqual(result.returncode, 0, result.stderr)
        layout = json.loads((self.root / ".knowledge-base.json").read_text(encoding="utf-8"))["layout"]
        self.assertEqual(layout["intake"], "state")
        self.assertEqual(layout["intake_name"], "Sample-Notes")
        self.assertNotIn("inbox", layout)
        self.assertNotIn("processed", layout)
        self.assertTrue((self.home / "Sample-Notes" / "processed").is_dir())
        self.assertFalse((self.root / "inbox").exists())
        self.assertNotIn("inbox/*", (self.root / ".gitignore").read_text(encoding="utf-8"))

        document, root = configuration.load(self.root)
        self.assertEqual(configuration.intake_directory(document, root), self.home / "Sample-Notes")

    @unittest.skipIf(os.name == "nt", "Windows has no mode bits for this")
    def test_the_scaffolded_state_directory_is_owner_only(self):
        result = self.scaffold()
        self.assertEqual(result.returncode, 0, result.stderr)

        for folder in (self.home, self.home / "repository", self.home / "repository" / "processed"):
            with self.subTest(folder=folder):
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_a_dry_run_creates_no_state_directory(self):
        result = self.scaffold("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertIn("would create", result.stdout)
        self.assertFalse(self.state.exists())

    def test_a_folder_another_knowledge_base_claimed_is_refused(self):
        claim(self.home / "repository", OTHER_REPOSITORY)

        for arguments in (("--dry-run",), ()):
            with self.subTest(arguments=arguments):
                result = self.scaffold(*arguments)

                self.assertEqual(result.returncode, 1)
                self.assertIn("belongs to another knowledge base", result.stderr)
                self.assertIn("--intake-name", result.stderr)
                self.assertFalse((self.root / ".knowledge-base.json").exists())

        result = self.scaffold("--intake-name", "repository-2")

        self.assertEqual(result.returncode, 0, result.stderr)
        layout = json.loads((self.root / ".knowledge-base.json").read_text(encoding="utf-8"))["layout"]
        self.assertEqual(layout["intake_name"], "repository-2")
        self.assertEqual((self.home / "repository-2" / ".intake-claim").read_text(encoding="utf-8").strip(),
                         str(self.root))

    def test_a_reserved_intake_name_is_refused(self):
        result = self.scaffold("--intake-name", "sources")

        self.assertEqual(result.returncode, 1)
        self.assertIn("is reserved", result.stderr)
        self.assertFalse((self.root / ".knowledge-base.json").exists())

    def test_an_unclaimed_folder_holding_files_is_refused(self):
        (self.home / "repository").mkdir(parents=True)
        (self.home / "repository" / "stray.md").write_text("synthetic", encoding="utf-8")

        result = self.scaffold()

        self.assertEqual(result.returncode, 1)
        self.assertIn("holds files but no claim", result.stderr)

    def test_a_run_failing_after_the_claim_is_re_run(self):
        (self.root / "scratch").write_text("a file where a folder goes", encoding="utf-8")

        self.assertEqual(self.scaffold().returncode, 1)

        (self.root / "scratch").unlink()
        result = self.scaffold()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.home / "repository" / ".intake-claim").read_text(encoding="utf-8").strip(),
                         str(self.root))

    def test_re_running_keeps_the_claim(self):
        self.scaffold()
        before = (self.root / ".knowledge-base.json").read_text(encoding="utf-8")

        result = self.scaffold()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / ".knowledge-base.json").read_text(encoding="utf-8"), before)

    def test_an_in_repository_knowledge_base_is_scaffolded_as_one(self):
        self.write({"inbox": "inbox", "processed": "inbox/processed"})

        result = self.scaffold()
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertTrue((self.root / "inbox" / ".gitkeep").exists())
        self.assertTrue((self.root / "inbox" / "processed").is_dir())
        self.assertIn("inbox/*", (self.root / ".gitignore").read_text(encoding="utf-8"))
        self.assertFalse(self.state.exists())


class MigrationTest(StateHomeCase):
    MARKER = "TITLE-MARKER"

    def setUp(self):
        super().setUp()
        self.write({"inbox": "inbox", "processed": "inbox/processed", "notes": "notes",
                    "retention_days": 90}, sources={"chat": {"adapter": None}})
        self.inbox = self.root / "inbox"
        self.files = {
            "20260301_TITLE-MARKER-review.md": "synthetic queued 1",
            "TITLE-MARKER-notes.TXT": "synthetic queued 2",
            "chat/C001.md": "synthetic raw 1",
            "chat/TITLE-MARKER-thread.md": "synthetic raw 2",
            "chat/.incomplete": "",
            "digests/chat/C001.md": "synthetic digest",
            "processed/20251201_TITLE-MARKER-done.md": "synthetic done 1",
            "processed/TITLE-MARKER-folder/deep/20260102_TITLE-MARKER.longextension": "synthetic done 2",
            "TITLE-MARKER-folder/nested/TITLE-MARKER.md": "synthetic queued 3",
        }

        for relative, text in self.files.items():
            path = self.inbox / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

        (self.inbox / ".gitkeep").touch()
        self.target = self.home / "repository"

    def migrate(self, *arguments, **environment):
        return self.run_script("migrate_intake.py", arguments=arguments, **environment)

    def register_layout(self):
        return json.loads(self.config.read_text(encoding="utf-8"))["layout"]

    def moved(self, target=None):
        """Each file under the intake folder, its path relative to it, by content."""
        target = target or self.target

        return {path.read_text(encoding="utf-8"): path.relative_to(target).as_posix()
                for path in target.rglob("*") if path.is_file() and path.name != ".intake-claim"}

    def assertAllMovedOpaquely(self, target=None):
        moved = self.moved(target)

        self.assertEqual(sorted(moved), sorted(self.files.values()))
        self.assertEqual([path for path in moved.values() if self.MARKER in path], [])

    def test_runs_in_an_ordinary_session(self):
        """It reads no intake, so it needs no covered session."""
        result = self.migrate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAllMovedOpaquely()

    def test_moves_in_a_session_the_register_would_not_let_read(self):
        self.write({"inbox": "inbox"}, session={"required_variable": "SAMPLE_SESSION_VARIABLE"})

        result = self.migrate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAllMovedOpaquely()

    def test_moves_everything_under_names_that_carry_nothing(self):
        result = self.migrate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAllMovedOpaquely()
        moved = self.moved()
        self.assertRegex(moved["synthetic queued 1"], r"^20260301_migrated-\d+\.md$")
        self.assertRegex(moved["synthetic queued 2"], r"^migrated-\d+\.txt$")
        self.assertRegex(moved["synthetic raw 1"], r"^chat/migrated-\d+\.md$")
        self.assertEqual(moved[""], "chat/.incomplete")
        self.assertRegex(moved["synthetic digest"], r"^digests/chat/migrated-\d+\.md$")
        self.assertRegex(moved["synthetic done 1"], r"^processed/20251201_migrated-\d+\.md$")
        self.assertRegex(moved["synthetic done 2"], r"^processed/migrated-\d+/migrated-\d+/20260102_migrated-\d+$")
        self.assertRegex(moved["synthetic queued 3"], r"^migrated-\d+/migrated-\d+/migrated-\d+\.md$")
        self.assertEqual(len(set(moved.values())), len(moved))
        self.assertEqual(sorted(path.name for path in self.inbox.iterdir()), [".gitkeep"])
        layout = self.register_layout()
        self.assertEqual(layout, {"notes": "notes", "retention_days": 90, "intake": "state",
                                  "intake_name": "repository"})
        self.assertEqual((self.target / ".intake-claim").read_text(encoding="utf-8").strip(),
                         str(self.root))
        document, root = configuration.load(self.root)
        self.assertEqual(configuration.intake_directory(document, root), self.target)
        self.assertNotIn(self.MARKER, result.stdout + result.stderr)

    def test_the_dry_run_reports_counts_only(self):
        result = self.migrate("--dry-run")

        self.assertEqual(result.returncode, 0, result.stderr)
        # Eight files, and four folders that are not processed, digests or a source.
        self.assertIn("would rename 12 entr(ies)", result.stdout)
        self.assertNotIn(self.MARKER, result.stdout + result.stderr)
        self.assertTrue((self.inbox / "20260301_TITLE-MARKER-review.md").exists())
        self.assertFalse(self.state.exists())

    def test_is_idempotent(self):
        self.migrate()
        before = self.config.read_text(encoding="utf-8")

        result = self.migrate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("moved 0 entr(ies)", result.stdout)
        self.assertIn("already keeps intake there", result.stdout)
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)

    def test_a_run_interrupted_part_way_is_finished_without_a_collision(self):
        sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))
        import migrate_intake

        class Interrupted(BaseException):
            pass

        real_rename = os.rename
        renames = []

        def interrupting(source, destination):
            renames.append(destination)

            if len(renames) == 5:
                raise Interrupted()

            return real_rename(source, destination)

        with mock.patch.dict(os.environ, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config)}), \
                mock.patch.object(migrate_intake.os, "rename", interrupting), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(Interrupted):
                migrate_intake.main([])

        self.assertEqual(self.register_layout()["intake"], "state")

        result = self.migrate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAllMovedOpaquely()
        self.assertEqual(self.register_layout()["intake"], "state")

    def test_a_name_taken_at_the_destination_is_left_for_the_next_run(self):
        """A file where a kept directory goes cannot be merged into; the register is
        already in its final form, and the next run moves the rest."""
        claim(self.target, self.root)
        (self.target / "processed").write_text("not a folder", encoding="utf-8")

        result = self.migrate()

        self.assertEqual(result.returncode, 1)
        self.assertIn("1 could not be moved", result.stderr)
        self.assertEqual(self.register_layout()["intake"], "state")
        self.assertTrue((self.inbox / "processed").is_dir())

        (self.target / "processed").unlink()
        result = self.migrate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAllMovedOpaquely()

    def test_a_folder_another_knowledge_base_claimed_is_refused(self):
        claim(self.target, OTHER_REPOSITORY)
        (self.target / "theirs.md").write_text("another knowledge base's intake", encoding="utf-8")
        before = self.config.read_text(encoding="utf-8")

        for arguments in (("--dry-run",), ()):
            with self.subTest(arguments=arguments):
                result = self.migrate(*arguments)

                self.assertEqual(result.returncode, 1)
                self.assertIn("belongs to another knowledge base", result.stderr)
                self.assertIn("--intake-name", result.stderr)
                self.assertEqual(self.config.read_text(encoding="utf-8"), before)
                self.assertTrue((self.inbox / "chat" / "C001.md").exists())

        result = self.migrate("--intake-name", "repository-2")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertAllMovedOpaquely(self.home / "repository-2")
        self.assertEqual(sorted(path.name for path in self.target.iterdir()), [".intake-claim", "theirs.md"])

    def test_a_reserved_intake_name_is_refused(self):
        before = self.config.read_text(encoding="utf-8")
        result = self.migrate("--intake-name", "Sources")

        self.assertEqual(result.returncode, 1)
        self.assertIn("is reserved", result.stderr)
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)
        self.assertTrue((self.inbox / "chat" / "C001.md").exists())

    def test_an_unclaimed_folder_holding_files_is_refused(self):
        self.target.mkdir(parents=True)
        (self.target / "stray.md").write_text("synthetic", encoding="utf-8")

        result = self.migrate()

        self.assertEqual(result.returncode, 1)
        self.assertIn("holds files but no claim", result.stderr)
        self.assertNotIn("intake_name", self.register_layout())

    def test_a_folder_that_cannot_be_created_is_one_line(self):
        self.state.mkdir(parents=True)
        self.home.write_text("a file where the intake home goes", encoding="utf-8")

        result = self.migrate()

        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("could not be created", result.stderr)
        self.assertTrue((self.inbox / "chat" / "C001.md").exists())

    def test_a_processed_directory_elsewhere_is_refused(self):
        self.write({"inbox": "inbox", "processed": "inbox/done"})

        result = self.migrate()

        self.assertEqual(result.returncode, 1)
        self.assertIn('"layout.processed"', result.stderr)
        self.assertTrue((self.inbox / "chat" / "C001.md").exists())

    def test_never_opens_an_intake_file(self):
        """Run in-process with every way of opening a file refused for a path in
        either intake directory but the claim marker and the run's lock: renaming
        and moving must not need one."""
        sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))
        import migrate_intake

        guarded = (str(self.inbox), str(self.home))
        opened = []

        def refusing(real):
            def opener(file, *arguments, **options):
                if isinstance(file, (str, os.PathLike)) and os.fspath(file).startswith(guarded) \
                        and Path(os.fspath(file)).name != ".intake-claim" \
                        and not Path(os.fspath(file)).name.endswith(".migrating"):
                    opened.append(os.fspath(file))
                    raise PermissionError(f"opened {file}")

                return real(file, *arguments, **options)

            return opener

        with mock.patch.dict(os.environ, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config)}), \
                mock.patch.object(builtins, "open", refusing(builtins.open)), \
                mock.patch.object(io, "open", refusing(io.open)), \
                mock.patch.object(os, "open", refusing(os.open)):
            with contextlib.redirect_stdout(io.StringIO()):
                status = migrate_intake.main([])

        self.assertEqual(opened, [])
        self.assertEqual(status, 0)
        self.assertAllMovedOpaquely()


class OpaqueNameTest(unittest.TestCase):
    """Under the state layout, every path an adapter creates or prints is made of
    the source's ids, never a title, a subject, a channel name or a person's
    name: each adapter's own fixture runs once with its register switched to the
    state layout, and its titles carry markers."""

    TITLES = ("PERSON-TITLE", "PERSON-NAME", "billing-ops", "engineering", "case-review", "open-channel")

    def in_state(self, case, source):
        """Switch the fixture's register to a fresh state intake, and aim its
        export and raw folder there."""
        name = f"names-{uuid.uuid4().hex}"
        document = json.loads(case.config.read_text(encoding="utf-8"))
        document["layout"] = state_layout(name)
        case.config.write_text(json.dumps(document), encoding="utf-8")
        intake = configuration.intake_home() / name
        case.output = intake / "export.md"
        case.raw = intake / source

        return intake

    def run_fixture(self, fixture_class, source, run):
        case = fixture_class("setUp")
        case.setUp()
        self.addCleanup(case.tearDown)
        intake = self.in_state(case, source)
        result = run(case)

        self.assertEqual(result.returncode, 0, result.stderr)

        return intake, result

    def assertOpaque(self, intake, result):
        created = [path.relative_to(intake).as_posix() for path in intake.rglob("*")]
        printed = [word for word in (result.stdout + result.stderr).split() if "/" in word or os.sep in word]

        self.assertTrue(created)

        for title in self.TITLES:
            with self.subTest(title=title):
                self.assertFalse([path for path in created if title in path], created)
                self.assertFalse([word for word in printed if title in word], printed)

    def test_chat_names_each_raw_file_by_conversation_id(self):
        import test_knowledge_base as fixtures

        intake, result = self.run_fixture(fixtures.ChatAdapterTest, "chat", lambda case: case.export())

        self.assertOpaque(intake, result)
        self.assertEqual(sorted(path.name for path in (intake / "chat").glob("*.md")),
                         ["C001.md", "C002.md", "C003.md", "C004.md"])

    def test_chat_names_a_direct_message_by_its_id(self):
        import test_knowledge_base as fixtures

        def run(case):
            client = support.stub_command(case.root / "stub-direct", fixtures.STUB_CHAT_DIRECT)
            document = json.loads(case.config.read_text(encoding="utf-8"))
            document["sources"]["chat"]["client_command"] = str(client)
            case.config.write_text(json.dumps(document), encoding="utf-8")

            return case.export()

        intake, result = self.run_fixture(fixtures.ChatAdapterTest, "chat", run)

        self.assertOpaque(intake, result)

    def test_fathom_names_each_meeting_file_by_recording_id(self):
        import test_knowledge_base as fixtures

        intake, result = self.run_fixture(fixtures.FathomAdapterTest, "fathom", lambda case: case.export())

        self.assertOpaque(intake, result)
        self.assertTrue(all(path.name.startswith("fathom-") for path in (intake / "fathom").iterdir()))

    def test_notion_names_each_side_file_by_page_id(self):
        import test_knowledge_base as fixtures

        intake, result = self.run_fixture(fixtures.NotionAdapterTest, "notion-covered",
                                          lambda case: case.export())

        self.assertOpaque(intake, result)

    def test_the_notion_sweep_writes_only_its_output(self):
        import test_knowledge_base as fixtures

        intake, result = self.run_fixture(fixtures.NotionSweepTest, "notion", lambda case: case.sweep())

        self.assertOpaque(intake, result)
        self.assertEqual(sorted(path.name for path in intake.iterdir()),
                         [".intake-claim", "export.md", "notion.notion-sweep.run.json"])


class AutomaticMigrationTest(StateHomeCase):
    """Session start moves an in-repository intake out by itself, with the
    migration script's own code: counts only, the in-repository layout left
    working whenever anything stops it, and one run at a time."""

    MARKER = "TITLE-MARKER"
    BY_HAND = "To move it by hand, run python3"

    def setUp(self):
        super().setUp()
        self.inbox = self.root / "inbox"
        self.target = self.home / "repository"
        self.write({"inbox": "inbox", "processed": "inbox/processed", "notes": "notes"},
                   sources={"chat": {"adapter": None}})
        self.files = {
            "20260301_TITLE-MARKER-queued.md": "synthetic queued",
            "chat/TITLE-MARKER-thread.md": "synthetic raw in flight",
            "digests/chat/TITLE-MARKER-thread.md": "synthetic digest in flight",
            "chat/C0123ABCDE.md": "synthetic raw by id",
            "digests/chat/C0123ABCDE.md": "synthetic digest by id",
            "processed/chat/TITLE-MARKER-done.md": "synthetic raw processed",
            "processed/digests/chat/TITLE-MARKER-done.md": "synthetic digest processed",
        }

        for relative, text in self.files.items():
            path = self.inbox / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

        (self.inbox / ".gitkeep").touch()

    def provision(self, **environment):
        result = support.succeeded(self.run_script("provision.py", HOME=str(self.base), **environment))

        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] \
            if result.stdout.strip() else ""

    def layout(self):
        return json.loads(self.config.read_text(encoding="utf-8"))["layout"]

    def moved(self):
        return {path.read_text(encoding="utf-8"): path.relative_to(self.target).as_posix()
                for path in self.target.rglob("*") if path.is_file() and path.name != ".intake-claim"}

    def assertStillInTheRepository(self, note, reason):
        self.assertIn("intake stays in the repository", note)
        self.assertIn(reason, note)
        self.assertIn(self.BY_HAND, note)
        self.assertNotIn(self.MARKER, note)
        self.assertEqual(self.layout()["inbox"], "inbox")
        self.assertNotEqual(self.layout().get("intake"), "state")
        self.assertTrue((self.inbox / "chat" / "C0123ABCDE.md").exists())

    def test_session_start_moves_intake_out_and_says_so_in_counts(self):
        note = self.provision()

        self.assertIn(f"intake moved out of the repository to {self.target}: 7 file(s), 5 name(s) made to "
                      "carry nothing; commit .knowledge-base.json.", note)
        self.assertNotIn(self.MARKER, note)
        self.assertEqual(self.layout()["intake"], "state")
        moved = self.moved()
        self.assertEqual(sorted(moved), sorted(self.files.values()))
        self.assertEqual([path for path in moved.values() if self.MARKER in path], [])

    def test_a_raw_file_and_its_digest_stay_paired(self):
        """Keyed by source folder and stem, wherever each sits; an adapter's own
        opaque name is kept in both."""
        self.provision()
        moved = self.moved()
        stem = lambda text: Path(moved[text]).stem  # noqa: E731

        self.assertEqual(moved["synthetic raw by id"], "chat/C0123ABCDE.md")
        self.assertEqual(moved["synthetic digest by id"], "digests/chat/C0123ABCDE.md")
        self.assertRegex(moved["synthetic raw in flight"], r"^chat/migrated-\d+\.md$")
        self.assertEqual(stem("synthetic raw in flight"), stem("synthetic digest in flight"))
        self.assertTrue(moved["synthetic digest in flight"].startswith("digests/chat/"))
        self.assertEqual(stem("synthetic raw processed"), stem("synthetic digest processed"))
        self.assertNotEqual(stem("synthetic raw processed"), stem("synthetic raw in flight"))

    def test_a_renamed_digest_keeps_its_bytes(self):
        """The release store keys a released digest by the hash of its bytes, so
        a rename leaves it released; the bytes are what this pins."""
        import hashlib

        before = hashlib.sha256((self.inbox / "digests/chat/TITLE-MARKER-thread.md").read_bytes()).hexdigest()

        self.provision()

        after = self.target / self.moved()["synthetic digest in flight"]
        self.assertEqual(hashlib.sha256(after.read_bytes()).hexdigest(), before)

    def test_a_migrated_register_costs_no_walk(self):
        """A state-layout register costs one listing of an empty inbox; one that
        opts out costs nothing."""
        sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))
        import provision

        shutil.rmtree(self.inbox)
        self.inbox.mkdir()
        (self.inbox / ".gitkeep").touch()

        for layout in (state_layout(), {"inbox": "inbox", "intake": "repository"}):
            with self.subTest(layout=layout), \
                    mock.patch.object(provision.migrate_intake, "migrate", side_effect=AssertionError("ran")), \
                    mock.patch.object(os, "walk", side_effect=AssertionError("walked")):
                self.assertEqual(provision.migration_note({"layout": layout, "sources": {}}, self.root)[2], [])

    def test_a_register_that_opts_out_stays_in_the_repository(self):
        self.write({"inbox": "inbox", "intake": "repository"})

        self.assertEqual(self.provision(), "")
        self.assertTrue((self.inbox / "chat" / "C0123ABCDE.md").exists())
        self.assertFalse(self.target.exists())

        result = self.run_script("migrate_intake.py")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.layout()["intake"], "state")

    def test_a_second_session_start_says_nothing(self):
        self.provision()

        self.assertEqual(self.provision(), "")

    def test_a_folder_claimed_by_another_knowledge_base_stops_it(self):
        claim(self.target, OTHER_REPOSITORY)

        self.assertStillInTheRepository(self.provision(), "belongs to another knowledge base")

    def test_an_unclaimed_folder_holding_files_stops_it(self):
        self.target.mkdir(parents=True)
        (self.target / "stray.md").write_text("synthetic", encoding="utf-8")

        self.assertStillInTheRepository(self.provision(), "holds files but no claim")

    def test_an_intake_home_in_an_unignoring_work_tree_stops_it(self):
        self.state.mkdir(parents=True)
        subprocess.run(["git", "init", "--quiet", str(self.state)], check=True,
                       timeout=support.HANG_TIMEOUT_SECONDS)

        self.assertStillInTheRepository(self.provision(), "not git-ignored")

    def commit_the_register(self):
        subprocess.run(["git", "init", "--quiet", str(self.root)], check=True,
                       timeout=support.HANG_TIMEOUT_SECONDS)
        (self.root / ".gitignore").write_text("inbox/\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", ".knowledge-base.json", ".gitignore"], check=True,
                       timeout=support.HANG_TIMEOUT_SECONDS)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.test",
                        "commit", "--quiet", "-m", "register"], check=True,
                        timeout=support.HANG_TIMEOUT_SECONDS)

    def test_an_uncommitted_edit_elsewhere_in_the_register_survives(self):
        self.commit_the_register()
        document = json.loads(self.config.read_text(encoding="utf-8"))
        document["sources"]["wiki"] = {"adapter": None, "note": "an uncommitted edit"}
        self.config.write_text(json.dumps(document), encoding="utf-8")

        self.assertIn("intake moved out of the repository", self.provision())

        after = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(after["sources"]["wiki"], {"adapter": None, "note": "an uncommitted edit"})
        self.assertEqual(after["layout"]["intake"], "state")

    def test_two_clones_write_the_same_register(self):
        """Nothing in the migrated register differs between clones, so git has
        nothing to conflict on."""
        first = self.config.read_bytes()
        self.provision()
        migrated = self.config.read_bytes()

        clone = self.base / "clone" / "repository"
        clone.mkdir(parents=True)
        (clone / ".knowledge-base.json").write_bytes(first)
        other_machine = self.base / "other-machine-state"
        support.succeeded(support.run_script(support.script(PLUGIN, "provision.py"), cwd=clone,
                                             HOME=str(self.base), XDG_STATE_HOME=str(other_machine)))

        self.assertEqual((clone / ".knowledge-base.json").read_bytes(), migrated)

    def interrupted(self, where):
        """Runs the migration in-process, stopped at `where`."""
        sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))
        import migrate_intake

        class Interrupted(BaseException):
            pass

        def stop(*arguments, **options):
            raise Interrupted()

        real_rename = os.rename
        renames = []

        def stop_at_the_third_rename(source, destination):
            renames.append(destination)

            if len(renames) == 3:
                raise Interrupted()

            return real_rename(source, destination)

        patches = {
            "after the register write": mock.patch.object(migrate_intake.configuration,
                                                          "prepare_intake_directory", stop),
            "mid-rename": mock.patch.object(migrate_intake.os, "rename", stop_at_the_third_rename),
            "mid-move": mock.patch.object(migrate_intake, "move_entries",
                                          lambda source, target, top=False: stop()),
        }

        with mock.patch.dict(os.environ, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config)}), patches[where]:
            with self.assertRaises(Interrupted):
                migrate_intake.migrate()

    def test_a_committed_knowledge_base_interrupted_anywhere_finishes_at_the_next_session_start(self):
        for where in ("after the register write", "mid-rename", "mid-move"):
            with self.subTest(where=where):
                self.setUp()
                self.commit_the_register()
                self.interrupted(where)

                self.assertEqual(self.layout()["intake"], "state")
                self.assertFalse((self.home / ".repository.migrating").exists())

                note = self.provision()

                self.assertIn("intake moved out of the repository", note)
                self.assertEqual(sorted(self.moved()), sorted(self.files.values()))
                self.assertEqual([path for path in self.moved().values() if self.MARKER in path], [])
                self.assertEqual([path.name for path in self.inbox.iterdir()], [".gitkeep"])

    def test_retention_follows_the_intake_home_while_a_move_is_stuck(self):
        """The register is rewritten before anything moves, so retention reads the
        intake home's processed/ at once; an entry still in the inbox is moved at
        the next session start, before retention runs."""
        self.write({"inbox": "inbox", "processed": "inbox/processed", "notes": "notes", "retention_days": 30},
                   sources={"chat": {"adapter": None}})
        old = 40 * 24 * 60 * 60
        stuck = self.inbox / "processed" / "chat" / "TITLE-MARKER-done.md"
        os.utime(stuck, (time.time() - old,) * 2)
        self.interrupted("mid-move")
        already = self.target / "processed" / "early.md"
        already.parent.mkdir(parents=True, exist_ok=True)
        already.write_text("synthetic moved early", encoding="utf-8")
        os.utime(already, (time.time() - old,) * 2)

        note = self.provision()

        self.assertIn("intake moved out of the repository", note)
        self.assertIn("2 processed intake file(s) older than 30 day(s) deleted", note)
        self.assertFalse(already.exists())
        self.assertNotIn("synthetic raw processed", self.moved())

    def test_adopt_claims_the_folder_this_register_names(self):
        self.provision()
        (self.target / ".intake-claim").write_text("0123456789abcdef0123456789abcdef\n", encoding="utf-8")

        self.assertIn("migrate_intake.py --adopt", self.refusal_while_claimed_elsewhere())

        result = self.run_script("migrate_intake.py", arguments=["--adopt"])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(),
                         f"migrate_intake: claimed {self.target} for this repository: 7 file(s) there, none moved")
        self.assertNotIn(self.MARKER, result.stdout + result.stderr)
        self.assertEqual((self.target / ".intake-claim").read_text(encoding="utf-8"), f"{self.root}\n")

        again = self.run_script("migrate_intake.py", arguments=["--adopt"])

        self.assertEqual(again.returncode, 1)
        self.assertIn("already claimed for this repository; nothing to do", again.stderr)

    def refusal_while_claimed_elsewhere(self):
        """What resolving the folder says while its marker names another repository."""
        try:
            configuration.intake_directory({"layout": self.layout()}, self.root)

        except configuration.ConfigurationError as refusal:
            return str(refusal)

        return ""

    def test_adopt_refuses_a_folder_that_does_not_exist(self):
        self.write(state_layout("repository"))

        result = self.run_script("migrate_intake.py", arguments=["--adopt"])

        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist; nothing to adopt", result.stderr)
        self.assertFalse(self.target.exists())

    def test_every_refusal_says_how_to_stop_it(self):
        claim(self.target, OTHER_REPOSITORY)

        note = self.provision()

        self.assertIn(self.BY_HAND, note)
        self.assertIn('to keep it there, add "intake": "repository" to the register\'s layout.', note)

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "needs POSIX permissions that bind the caller")
    def test_a_register_that_cannot_be_written_stops_it(self):
        self.config.chmod(0o444)
        self.addCleanup(self.config.chmod, 0o644)

        self.assertStillInTheRepository(self.provision(), "is not writable")

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "needs POSIX permissions that bind the caller")
    def test_an_inbox_that_cannot_be_renamed_in_stops_it(self):
        self.inbox.chmod(0o555)
        self.addCleanup(self.inbox.chmod, 0o755)

        self.assertStillInTheRepository(self.provision(), "cannot be renamed in")

    def test_another_filesystem_stops_it(self):
        sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))
        import migrate_intake
        from types import SimpleNamespace

        real_stat = os.stat
        inbox = os.path.normpath(str(self.inbox))

        def stat(path, *arguments, **options):
            status = real_stat(path, *arguments, **options)

            if os.path.normpath(str(path)) == inbox:
                return SimpleNamespace(st_dev=status.st_dev + 1, st_mtime=status.st_mtime)

            return status

        with mock.patch.dict(os.environ, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config)}), \
                mock.patch.object(migrate_intake.os, "stat", stat):
            with self.assertRaises(migrate_intake.Refused) as raised:
                migrate_intake.migrate()

        self.assertIn("another filesystem", str(raised.exception))
        self.assertIn("XDG_STATE_HOME can place the intake home on the repository's filesystem",
                      str(raised.exception))
        self.assertEqual(self.layout()["inbox"], "inbox")
        self.assertTrue((self.inbox / "chat" / "C0123ABCDE.md").exists())

    def test_a_run_holding_the_lock_makes_another_stand_aside(self):
        self.home.mkdir(parents=True)
        (self.home / ".repository.migrating").touch()

        note = self.provision()

        self.assertIn("another session is moving this knowledge base's intake", note)
        self.assertEqual(self.layout()["inbox"], "inbox")

    def test_a_stale_lock_is_taken_over(self):
        self.home.mkdir(parents=True)
        lock = self.home / ".repository.migrating"
        lock.touch()
        os.utime(lock, (0, 0))

        self.assertIn("intake moved out of the repository", self.provision())
        self.assertFalse(lock.exists())

    def test_two_sessions_starting_at_once_move_it_once(self):
        environment = support.environment(KNOWLEDGE_BASE_CONFIG_FILE=str(self.config),
                                          XDG_STATE_HOME=str(self.state), HOME=str(self.base))
        command = [sys.executable, str(support.script(PLUGIN, "provision.py"))]
        sessions = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     env=environment) for _ in range(2)]
        notes = []

        for session in sessions:
            self.addCleanup(session.kill)

        for session in sessions:
            stdout, stderr = session.communicate(timeout=support.HANG_TIMEOUT_SECONDS)
            self.assertEqual((session.returncode, stderr), (0, ""))
            notes.append(json.loads(stdout)["hookSpecificOutput"]["additionalContext"] if stdout.strip() else "")

        self.assertEqual(sum("intake moved out of the repository" in note for note in notes), 1, notes)
        self.assertFalse(any("intake stays in the repository" in note for note in notes), notes)
        self.assertEqual(self.layout()["intake"], "state")
        self.assertEqual(sorted(self.moved()), sorted(self.files.values()))
        self.assertFalse((self.home / ".repository.migrating").exists())

    def test_a_run_interrupted_part_way_is_finished_at_the_next_session_start(self):
        sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))
        import migrate_intake

        class Interrupted(BaseException):
            pass

        real_rename = os.rename
        renames = []

        def interrupting(source, destination):
            renames.append(destination)

            if len(renames) == 3:
                raise Interrupted()

            return real_rename(source, destination)

        with mock.patch.dict(os.environ, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config)}), \
                mock.patch.object(migrate_intake.os, "rename", interrupting):
            with self.assertRaises(Interrupted):
                migrate_intake.migrate()

        self.assertFalse((self.home / ".repository.migrating").exists())
        self.assertIn("intake moved out of the repository", self.provision())
        self.assertEqual(sorted(self.moved()), sorted(self.files.values()))
        self.assertEqual([path for path in self.moved().values() if self.MARKER in path], [])


if __name__ == "__main__":
    unittest.main()
