"""`knowledge-base-item`: one item of a source, listed or fetched outside a sync.

Pinned: a listing prints ids and times and nothing of an item, and writes
nothing; a fetch writes one owner-only file, only directly inside the directory
KNOWLEDGE_BASE_ITEM_DIRECTORY names, and refuses every other destination before
any request; neither mode moves a ledger or a watermark or touches intake, nor
applies the register's session requirement; a meeting with an excluded invitee
is counted by a listing and refused by a fetch with no transcript requested;
and a source whose adapter has no item mode is refused by name.
"""

import json
import os
import re
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import support
from test_knowledge_base import ADAPTER_SCRIPTS, PLUGIN, StubFathom, StubNotionSearch, \
    fathom_time, register, write_register

SCRIPT = support.plugin_root(PLUGIN) / ADAPTER_SCRIPTS / "knowledge_base_item.py"

LAUNCHER = support.plugin_root(PLUGIN) / "bin" / "knowledge-base-item"

LISTED_LINE = re.compile(r"[A-Za-z0-9_.-]+\t\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def one_line_refusal(case, result, text):
    """The run exited 1 with `text` in its one stderr line, and printed nothing."""
    case.assertEqual(result.returncode, 1, result.stderr)
    case.assertEqual(result.stdout, "")
    case.assertEqual(result.stderr.count("\n"), 1, result.stderr)
    case.assertIn(text, result.stderr)
    case.assertNotIn("Traceback", result.stderr)


def snapshot(directory):
    return {path: path.read_bytes() for path in Path(directory).rglob("*") if path.is_file()}


class ItemCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()
        self.items = self.root / "items"
        self.items.mkdir()
        self.state = Path(support.SANDBOX_STATE_HOME)
        self.state_before = snapshot(self.state)
        self.working_directory = self.root
        self.stub = None

    def tearDown(self):
        if self.stub:
            self.stub.close()

        self.directory.cleanup()

    def run_item(self, *arguments, **environment):
        environment.setdefault("KNOWLEDGE_BASE_CONFIG_FILE", str(self.config))

        return support.run_script(SCRIPT, arguments=arguments, cwd=self.working_directory,
                                  **environment)

    def fetch(self, *arguments, to=None, **environment):
        environment.setdefault("KNOWLEDGE_BASE_ITEM_DIRECTORY", str(self.items))
        to = self.items / "item.md" if to is None else to

        return self.run_item("fetch", *arguments, "--to", str(to), **environment)

    def assert_no_intake_touched(self):
        self.assertFalse((self.root / "inbox").exists())
        self.assertEqual(snapshot(self.state), self.state_before)


class FathomCase(ItemCase):
    """Against the Fathom stub: 101 ready, 102 excluded, 103 summary not ready,
    104 ready, all created two hours after StubFathom.WATERMARK."""

    KEY = "secret-KEY-MARKER"
    CONTENT = ("PERSON-TITLE", "SUMMARY-MARKER", "ACTION-MARKER", "MEMBER-EMAIL", "Jane",
               "EXCLUDED-TITLE", "NOT-READY-TITLE", "LEDGERED-TITLE", "LEAKY-ERROR-MESSAGE",
               "KEY-MARKER", "TRANSCRIPT-WORD", "Pat Speaker", "forbidden")

    def setUp(self):
        super().setUp()
        self.key_file = self.root / "api-key"
        self.key_file.write_text(self.KEY + "\n", encoding="utf-8")
        self.key_file.chmod(0o600)
        self.ledger = self.root / "notes" / ".fathom-ledger"
        self.ledger.parent.mkdir()
        self.ledger.write_text("{}\n", encoding="utf-8")
        self.sync_state = self.root / "notes" / ".sync-state"
        self.sync_state.write_text("fathom: 2026-01-01T00:00:00Z\n", encoding="utf-8")
        self.start_stub()

    def start_stub(self, source=None, document=None, **options):
        if self.stub:
            self.stub.close()

        self.stub = StubFathom(**options)
        entry = {
            "adapter": "fathom",
            "api_base": self.stub.api_base,
            "request_interval_seconds": 0,
            "retry_wait_seconds": 0,
            "credential": {"key_file": str(self.key_file)},
            "ledger": "notes/.fathom-ledger",
            "excluded_invitee_domains": ["forbidden.EXAMPLE"],
            "transcripts": True,
        }
        entry.update(source or {})
        entry = {key: value for key, value in entry.items() if value is not None}
        self.config = write_register(self.root, {**register(fathom=entry), **(document or {})})

    def listing(self, *extra, **environment):
        return self.run_item("list", "--source", "fathom", "--since", StubFathom.WATERMARK,
                             *extra, **environment)

    def fetch_meeting(self, identifier, *extra, **environment):
        return self.fetch("--source", "fathom", "--item", identifier,
                          "--since", StubFathom.WATERMARK, *extra, **environment)



class FathomItemTest(FathomCase):
    def test_list_prints_each_meeting_by_id_and_time_oldest_first(self):
        result = self.listing()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        created = fathom_time(StubFathom.WATERMARK_TIME + timedelta(hours=2))
        self.assertEqual(result.stdout.splitlines(), [
            f"101\t{created}", f"103\t{created}", f"104\t{created}",
            "3 item(s) listed, 1 excluded"])

    def test_list_prints_nothing_of_a_meeting_and_writes_nothing(self):
        before = snapshot(self.root)
        result = self.listing()
        self.assertEqual(result.returncode, 0, result.stderr)

        for marker in self.CONTENT:
            with self.subTest(marker=marker):
                self.assertNotIn(marker, result.stdout + result.stderr)

        for line in result.stdout.splitlines()[:-1]:
            self.assertRegex(line, LISTED_LINE)

        self.assertEqual(snapshot(self.root), before)
        self.assert_no_intake_touched()
        self.assertEqual(self.stub.transcript_requests, [])

    def test_list_cuts_the_window_at_until(self):
        until = fathom_time(StubFathom.WATERMARK_TIME + timedelta(hours=1))
        result = self.listing("--until", until)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "0 item(s) listed\n")

    def test_list_asks_from_since_with_no_lookback(self):
        self.assertEqual(self.listing().returncode, 0)

        for query in self.stub.queries:
            self.assertEqual(query["created_after"], StubFathom.WATERMARK)

    def test_list_refuses_a_source_without_its_excluded_domains(self):
        self.start_stub(source={"excluded_invitee_domains": None})

        one_line_refusal(self, self.listing(), "excluded_invitee_domains")
        self.assertEqual(self.stub.queries, [])

    def test_list_refuses_without_a_credential(self):
        self.key_file.unlink()

        result = self.listing()

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.count("\n"), 1, result.stderr)
        self.assertEqual(self.stub.queries, [])

    def test_list_refuses_a_listing_that_fails(self):
        self.start_stub(failing_cursor=403)

        one_line_refusal(self, self.listing(), "the meeting listing stopped part-way")

    def test_neither_mode_applies_the_session_requirement(self):
        self.start_stub(document={"session": {"required_variable": "COVERED_SESSION_MARKER"}})

        self.assertEqual(self.listing().returncode, 0)
        self.assertEqual(self.fetch_meeting("101").returncode, 0)

    def test_fetch_writes_the_meeting_as_the_sync_renders_it(self):
        result = self.fetch_meeting("101")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        text = (self.items / "item.md").read_text(encoding="utf-8")
        self.assertEqual(result.stdout, f"fetched 101: {text.count(chr(10))} lines\n")
        self.assertTrue(text.startswith("# Jane PERSON-TITLE\n"))

        for marker in ("SUMMARY-MARKER", "ACTION-MARKER", "## Transcript",
                       "Pat Speaker: TRANSCRIPT-WORD"):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

        for marker in self.CONTENT:
            self.assertNotIn(marker, result.stdout)

    @unittest.skipIf(os.name == "nt", "no mode bits on Windows")
    def test_fetch_writes_an_owner_only_file(self):
        self.assertEqual(self.fetch_meeting("101").returncode, 0)

        self.assertEqual(stat.S_IMODE((self.items / "item.md").stat().st_mode), 0o600)

    def test_fetch_moves_no_ledger_or_watermark_and_touches_no_intake(self):
        ledger = self.ledger.read_bytes()
        sync_state = self.sync_state.read_bytes()

        self.assertEqual(self.fetch_meeting("101").returncode, 0)

        self.assertEqual(self.ledger.read_bytes(), ledger)
        self.assertEqual(self.sync_state.read_bytes(), sync_state)
        self.assertEqual(sorted(path.name for path in self.items.iterdir()), ["item.md"])
        self.assert_no_intake_touched()

    def test_fetch_requests_the_transcript_whatever_the_register_says(self):
        self.start_stub(source={"transcripts": False})

        self.assertEqual(self.fetch_meeting("101").returncode, 0)

        self.assertEqual([identifier for identifier, _ in self.stub.transcript_requests], ["101"])
        self.assertIn("## Transcript", (self.items / "item.md").read_text(encoding="utf-8"))

    def test_fetch_refuses_an_excluded_meeting_without_requesting_its_transcript(self):
        result = self.fetch_meeting("102")

        one_line_refusal(self, result, "102 is excluded by the register")
        self.assertEqual(self.stub.transcript_requests, [])
        self.assertEqual(list(self.items.iterdir()), [])

        for marker in ("EXCLUDED-TITLE", "EXCLUDED-SUMMARY", "forbidden"):
            self.assertNotIn(marker, result.stderr)

    def test_fetch_writes_a_meeting_whose_summary_is_not_ready(self):
        self.assertEqual(self.fetch_meeting("103").returncode, 0)

        text = (self.items / "item.md").read_text(encoding="utf-8")
        self.assertIn("## Summary\n\nSummary not ready yet.\n", text)

    def test_fetch_refuses_a_recording_outside_the_window(self):
        one_line_refusal(self, self.fetch_meeting("999"),
                         "no item 999 in the window; widen --since")
        self.assertEqual(list(self.items.iterdir()), [])

    def test_fetch_lists_the_last_week_when_given_no_since(self):
        result = self.fetch("--source", "fathom", "--item", "101")
        self.assertEqual(result.returncode, 0, result.stderr)

        asked = datetime.fromisoformat(self.stub.queries[0]["created_after"].replace("Z", "+00:00"))
        week_ago = datetime.now(timezone.utc) - timedelta(days=7)
        self.assertLess(abs((asked - week_ago).total_seconds()), 3600)

    def test_fetch_refuses_a_transcript_that_cannot_be_read(self):
        self.start_stub(transcript_statuses={"101": 403})

        one_line_refusal(self, self.fetch_meeting("101"), "the transcript could not be read")
        self.assertEqual(list(self.items.iterdir()), [])

    def test_fetch_refuses_an_until_before_since(self):
        until = fathom_time(StubFathom.WATERMARK_TIME - timedelta(hours=1))

        one_line_refusal(self, self.fetch_meeting("101", "--until", until),
                         "--until is before --since")
        self.assertEqual(self.stub.queries, [])


    def test_fetch_refuses_a_source_without_its_excluded_domains(self):
        self.start_stub(source={"excluded_invitee_domains": None})

        one_line_refusal(self, self.fetch_meeting("101"), "excluded_invitee_domains")
        self.assertEqual(self.stub.queries, [])
        self.assertEqual(self.stub.transcript_requests, [])

    def test_fetch_given_only_until_looks_back_a_week_from_it(self):
        until_time = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
        result = self.fetch("--source", "fathom", "--item", "101", "--until", fathom_time(until_time))
        self.assertEqual(result.returncode, 0, result.stderr)

        asked = datetime.fromisoformat(self.stub.queries[0]["created_after"].replace("Z", "+00:00"))
        self.assertEqual(asked, until_time - timedelta(days=7))

    def test_both_modes_refuse_a_window_past_max_lookback_days(self):
        since = fathom_time(datetime.now(timezone.utc) - timedelta(days=100))

        for result in (self.run_item("list", "--source", "fathom", "--since", since),
                       self.fetch("--source", "fathom", "--item", "101", "--since", since)):
            one_line_refusal(self, result, "past the source's max_lookback_days of 90")

        self.assertEqual(self.stub.queries, [])

    def test_the_register_sets_its_own_lookback_limit(self):
        self.start_stub(source={"max_lookback_days": 0.5})

        one_line_refusal(self, self.listing(), "max_lookback_days of 0.5")

    def test_the_lookback_is_compared_in_whole_days_as_the_sync_compares_it(self):
        """With a limit of 0.5, a window starting 18 hours back is under one
        whole day and passes; one starting 30 hours back is one whole day and is
        refused."""
        self.start_stub(source={"max_lookback_days": 0.5})
        now = datetime.now(timezone.utc)

        passed = self.run_item("list", "--source", "fathom", "--since",
                               fathom_time(now - timedelta(hours=18)))
        self.assertEqual(passed.returncode, 0, passed.stderr)

        refused = self.run_item("list", "--source", "fathom", "--since",
                                fathom_time(now - timedelta(hours=30)))
        one_line_refusal(self, refused, "--since is 1 days back, past the source's "
                                        "max_lookback_days of 0.5; narrow the window")

    def test_a_default_window_past_the_lookback_is_refused_without_naming_since(self):
        self.start_stub(source={"max_lookback_days": 3})
        result = self.fetch("--source", "fathom", "--item", "101")

        one_line_refusal(self, result, "the default window reaches 7 days back, past the "
                                       "source's max_lookback_days of 3")
        self.assertNotIn("--since", result.stderr)
        self.assertEqual(self.stub.queries, [])


class DestinationTest(FathomCase):
    """Every destination but a new .md file directly inside the item directory is
    refused before any request."""

    def assert_refused_before_any_request(self, result, text):
        one_line_refusal(self, result, text)
        self.assertEqual(self.stub.queries, [])
        self.assertEqual(self.stub.transcript_requests, [])

    def test_refuses_without_the_item_directory(self):
        result = self.fetch_meeting("101", KNOWLEDGE_BASE_ITEM_DIRECTORY="")

        self.assert_refused_before_any_request(result, "KNOWLEDGE_BASE_ITEM_DIRECTORY is not set")

    def test_refuses_an_item_directory_that_does_not_exist(self):
        result = self.fetch_meeting("101",
                                    KNOWLEDGE_BASE_ITEM_DIRECTORY=str(self.root / "absent"))

        self.assert_refused_before_any_request(result, "names no existing directory")

    def test_refuses_a_path_outside_the_item_directory(self):
        result = self.fetch("--source", "fathom", "--item", "101", to=self.root / "outside.md")

        self.assert_refused_before_any_request(result, "directly inside")
        self.assertFalse((self.root / "outside.md").exists())

    def test_refuses_a_path_nested_below_the_item_directory(self):
        (self.items / "nested").mkdir()
        result = self.fetch("--source", "fathom", "--item", "101",
                            to=self.items / "nested" / "item.md")

        self.assert_refused_before_any_request(result, "directly inside")

    def test_refuses_a_path_that_climbs_out(self):
        result = self.fetch("--source", "fathom", "--item", "101",
                            to=self.items / ".." / "climbed.md")

        self.assert_refused_before_any_request(result, "directly inside")

    def test_refuses_a_path_that_exists(self):
        (self.items / "item.md").write_text("ALREADY-THERE", encoding="utf-8")

        self.assert_refused_before_any_request(
            self.fetch("--source", "fathom", "--item", "101"), "--to already exists")
        self.assertEqual((self.items / "item.md").read_text(encoding="utf-8"), "ALREADY-THERE")

    def test_refuses_a_path_not_ending_md(self):
        result = self.fetch("--source", "fathom", "--item", "101", to=self.items / "item.txt")

        self.assert_refused_before_any_request(result, "--to must end .md")

    @unittest.skipIf(os.name == "nt", "a symbolic link needs a privilege on Windows")
    def test_refuses_a_linked_directory_leading_out(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.items / "link").symlink_to(elsewhere, target_is_directory=True)
        result = self.fetch("--source", "fathom", "--item", "101",
                            to=self.items / "link" / "item.md")

        self.assert_refused_before_any_request(result, "directly inside")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_refuses_an_item_id_outside_the_pattern(self):
        for identifier in ("../101", "1 01", ".."):
            with self.subTest(identifier=identifier):
                self.assert_refused_before_any_request(
                    self.fetch_meeting(identifier), "an item id is")


    def test_refuses_a_path_whose_destination_exists_however_it_is_spelled(self):
        (self.items / "item.md").write_text("ALREADY-THERE", encoding="utf-8")
        result = self.fetch("--source", "fathom", "--item", "101",
                            to=self.items / "absent" / ".." / "item.md")

        self.assert_refused_before_any_request(result, "--to already exists")
        self.assertEqual((self.items / "item.md").read_text(encoding="utf-8"), "ALREADY-THERE")

    @unittest.skipIf(os.name == "nt", "a symbolic link needs a privilege on Windows")
    def test_refuses_an_existing_link_inside_the_item_directory(self):
        target = self.root / "elsewhere.md"
        (self.items / "item.md").symlink_to(target)

        self.assert_refused_before_any_request(
            self.fetch("--source", "fathom", "--item", "101"), "--to already exists")
        self.assertFalse(target.exists())

    def test_accepts_a_relative_item_directory_and_destination(self):
        result = self.fetch("--source", "fathom", "--item", "101", "--since", StubFathom.WATERMARK,
                            to=Path("items") / "item.md", KNOWLEDGE_BASE_ITEM_DIRECTORY="items")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.items / "item.md").is_file())

    @unittest.skipIf(os.name == "nt", "a symbolic link needs a privilege on Windows")
    def test_accepts_an_item_directory_named_through_a_link(self):
        link = self.root / "linked-items"
        link.symlink_to(self.items, target_is_directory=True)
        result = self.fetch("--source", "fathom", "--item", "101", "--since", StubFathom.WATERMARK,
                            to=link / "item.md", KNOWLEDGE_BASE_ITEM_DIRECTORY=str(link))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.items / "item.md").is_file())


class NotionItemTest(ItemCase):
    """Against the search stub: under the covered hub, covered-child (09-22),
    covered-row (09-23 09:00) and deep-covered (09-23 12:00); outside it,
    same-minute (09-20, the watermark's minute), team-child (09-21) and open-page
    (09-24)."""

    TOKEN = "Bearer secret-TOKEN-MARKER"
    TITLES = ("PERSON-TITLE", "ROW-TITLE", "Roadmap", "Team", "Same minute", "SENSITIVE-MARKER",
              "LEAKY-ERROR-MESSAGE", "TOKEN-MARKER")

    def setUp(self):
        super().setUp()
        self.claude_config = self.root / "claude.json"
        self.claude_config.write_text(json.dumps({"mcpServers": {"notion": {
            "env": {"OPENAPI_MCP_HEADERS": json.dumps({"Authorization": self.TOKEN})},
        }}}))
        self.start_stub()

    def start_stub(self, listing=None, document=None, **options):
        if self.stub:
            self.stub.close()

        self.stub = StubNotionSearch(**options)
        connection = {"api_base": self.stub.api_base, "request_interval_seconds": 0,
                      "credential": {"claude_config": str(self.claude_config)}}
        listing = listing or {"covered_locations": [{"name": "Operations hub", "id": "hub"}]}
        self.config = write_register(self.root, {**register(
            notion={"adapter": "notion-sweep", "covered_by": "notion-covered", **connection},
            **{"notion-covered": {"adapter": "notion", **connection, **listing}},
        ), **(document or {})})

    def listing(self, source, *extra, **environment):
        return self.run_item("list", "--source", source, "--since", StubNotionSearch.WATERMARK,
                             *extra, **environment)

    def test_a_covered_source_lists_the_pages_under_its_locations(self):
        result = self.listing("notion-covered")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "covered-child\t2026-09-22T09:00:00Z",
            "covered-row\t2026-09-23T09:00:00Z",
            "deep-covered\t2026-09-23T12:00:00Z",
            "3 item(s) listed, 3 excluded"])

    def test_a_sweep_source_lists_the_pages_outside_the_covered_locations(self):
        result = self.listing("notion")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "same-minute\t2026-09-20T10:30:00Z",
            "team-child\t2026-09-21T09:00:00Z",
            "open-page\t2026-09-24T09:00:00Z",
            "3 item(s) listed, 3 excluded"])

    def test_a_listing_prints_no_title_and_writes_nothing(self):
        before = snapshot(self.root)

        for source in ("notion", "notion-covered"):
            with self.subTest(source=source):
                result = self.listing(source)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")

                for marker in self.TITLES:
                    self.assertNotIn(marker, result.stdout)

        self.assertEqual(snapshot(self.root), before)
        self.assert_no_intake_touched()
        self.assertFalse(any(parts[-1:] == ("children",) for parts in self.stub.requested))

    def test_a_listing_is_cut_at_until(self):
        result = self.listing("notion-covered", "--until", "2026-09-23T10:00:00Z")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "covered-child\t2026-09-22T09:00:00Z",
            "covered-row\t2026-09-23T09:00:00Z",
            "2 item(s) listed, 2 excluded"])

    def test_a_listing_with_a_gap_is_refused(self):
        self.start_stub(search_status=401)

        one_line_refusal(self, self.listing("notion-covered"), "the listing is incomplete")

    def test_fetch_renders_a_page_with_no_placement(self):
        result = self.fetch("--source", "notion", "--item", "covered-child")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        text = (self.items / "item.md").read_text(encoding="utf-8")
        self.assertEqual(result.stdout, f"fetched covered-child: {text.count(chr(10))} lines\n")
        self.assertTrue(text.startswith("# Jane PERSON-TITLE\n"))
        self.assertIn("SENSITIVE-MARKER detail", text)
        self.assertNotIn(("pages", "hub"), self.stub.requested)
        self.assert_no_intake_touched()

    def test_fetch_accepts_and_ignores_a_window(self):
        result = self.fetch("--source", "notion-covered", "--item", "covered-child",
                            "--since", "2030-01-01T00:00:00Z")

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fetch_refuses_a_page_that_does_not_exist(self):
        one_line_refusal(self, self.fetch("--source", "notion-covered", "--item", "missing-page"),
                         "no item missing-page")
        self.assertEqual(list(self.items.iterdir()), [])

    def test_fetch_refuses_a_page_it_cannot_read(self):
        result = self.fetch("--source", "notion-covered", "--item", "forbidden")

        one_line_refusal(self, result, "fetching forbidden failed")
        self.assertNotIn("LEAKY-ERROR-MESSAGE", result.stderr)


    def test_fetch_reports_a_page_whose_blocks_cannot_be_read_as_unrendered(self):
        """Only the page's own request decides that there is no such item."""
        self.start_stub(failing_children=("covered-child",))
        result = self.fetch("--source", "notion-covered", "--item", "covered-child")

        one_line_refusal(self, result, "the page could not be rendered: GET /blocks/covered-child")
        self.assertNotIn("LEAKY-ERROR-MESSAGE", result.stderr)
        self.assertEqual(list(self.items.iterdir()), [])

    def test_a_sweep_listing_skips_the_session_requirement_of_its_covered_source(self):
        """The sweep's locations are read from the source `covered_by` names, and
        that lookup applies no session requirement either."""
        self.start_stub(document={"session": {"required_variable": "COVERED_SESSION_MARKER"}})

        for source in ("notion", "notion-covered"):
            with self.subTest(source=source):
                result = self.listing(source)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines()[-1], "3 item(s) listed, 3 excluded")

    def test_open_locations_make_each_listing_default_deny(self):
        """team-child sits under the open location; open-page and same-minute
        under no listed one, which the covered source exports and the sweep
        leaves alone."""
        self.start_stub(listing={"covered_locations": [{"name": "Operations hub", "id": "hub"}],
                                 "open_locations": [{"name": "Team", "id": "team"}]})

        covered = self.listing("notion-covered")
        self.assertEqual(covered.returncode, 0, covered.stderr)
        self.assertEqual(covered.stdout.splitlines(), [
            "same-minute\t2026-09-20T10:30:00Z",
            "covered-child\t2026-09-22T09:00:00Z",
            "covered-row\t2026-09-23T09:00:00Z",
            "deep-covered\t2026-09-23T12:00:00Z",
            "open-page\t2026-09-24T09:00:00Z",
            "5 item(s) listed, 1 excluded"])

        sweep = self.listing("notion")
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        self.assertEqual(sweep.stdout.splitlines(), [
            "team-child\t2026-09-21T09:00:00Z",
            "1 item(s) listed, 5 excluded"])


    def test_a_sweep_in_a_definitions_file_finds_its_covered_source_there(self):
        """No register is anywhere above, so `covered_by` can be resolved only in
        the file the sweep itself came from."""
        sources = json.loads(self.config.read_text())["sources"]
        self.config.unlink()
        definitions = self.root / "sources.json"
        definitions.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        self.working_directory = self.root / "project"
        self.working_directory.mkdir()

        result = self.listing("notion", KNOWLEDGE_BASE_CONFIG_FILE=None,
                              KNOWLEDGE_BASE_SOURCES_FILE=str(definitions))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "3 item(s) listed, 3 excluded")


    def test_a_sweep_places_by_the_covered_source_in_its_own_file(self):
        """A register above declares only `notion-covered`, with the team page
        covered; the definitions file declares the sweep and a `notion-covered`
        covering the hub. The sweep comes from the definitions file, so it places
        by the hub."""
        sources = json.loads(self.config.read_text())["sources"]
        definitions = self.root / "sources.json"
        definitions.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        write_register(self.root, register(**{"notion-covered": {
            **sources["notion-covered"], "covered_locations": [{"name": "Team", "id": "team"}]}}))
        self.working_directory = self.root / "project"
        self.working_directory.mkdir()

        result = self.listing("notion", KNOWLEDGE_BASE_CONFIG_FILE=None,
                              KNOWLEDGE_BASE_SOURCES_FILE=str(definitions))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "same-minute\t2026-09-20T10:30:00Z",
            "team-child\t2026-09-21T09:00:00Z",
            "open-page\t2026-09-24T09:00:00Z",
            "3 item(s) listed, 3 excluded"])


class DispatchTest(ItemCase):
    def setUp(self):
        super().setUp()
        self.config = write_register(self.root, register(
            chat={"adapter": "chat"}, clickup={"adapter": None}))

    def test_a_source_without_an_item_mode_is_refused_by_name(self):
        for source in ("chat", "clickup"):
            with self.subTest(source=source):
                one_line_refusal(self, self.run_item("list", "--source", source, "--since",
                                                     "2026-09-20T00:00:00Z"),
                                 f"the {source} source has no item mode")
                one_line_refusal(self, self.fetch("--source", source, "--item", "C123"),
                                 f"the {source} source has no item mode")

    def test_a_source_the_register_does_not_declare_is_refused(self):
        one_line_refusal(self, self.run_item("list", "--source", "absent", "--since",
                                             "2026-09-20T00:00:00Z"),
                         "No source named 'absent'")

    def test_a_usage_error_is_one_line_and_status_1(self):
        one_line_refusal(self, self.run_item("list", "--since", "2026-09-20T00:00:00Z"),
                         "--source")
        one_line_refusal(self, self.run_item("remove", "--source", "chat"), "invalid choice")

    def test_a_time_without_a_timezone_is_refused(self):
        one_line_refusal(self, self.run_item("list", "--source", "chat", "--since",
                                             "2026-09-20T00:00:00"),
                         "--since has no timezone")


class SourceResolutionTest(FathomCase):
    """Which file the source is read from, with KNOWLEDGE_BASE_CONFIG_FILE unset:
    the one register at or above the working directory declaring it, else the
    machine's source definitions. The case's root holds no register unless a
    test writes one; the working directory is a project below it."""

    def setUp(self):
        super().setUp()
        self.config.unlink()
        self.working_directory = self.root / "project"
        self.working_directory.mkdir()
        self.definitions = self.root / "machine" / "sources.json"
        self.definitions.parent.mkdir()

    def fathom_entry(self, **changes):
        entry = {"adapter": "fathom", "api_base": self.stub.api_base,
                 "request_interval_seconds": 0, "retry_wait_seconds": 0,
                 "credential": {"key_file": str(self.key_file)},
                 "excluded_invitee_domains": ["forbidden.EXAMPLE"]}
        entry.update(changes)

        return {key: value for key, value in entry.items() if value is not None}

    def write_definitions(self, **sources):
        self.definitions.write_text(json.dumps({"_comment": "how to read each source",
                                                "sources": sources}), encoding="utf-8")

    def resolved(self, *arguments, **environment):
        environment.setdefault("KNOWLEDGE_BASE_CONFIG_FILE", None)
        environment.setdefault("KNOWLEDGE_BASE_SOURCES_FILE", str(self.definitions))

        return self.run_item(*arguments, **environment)

    def listing(self, **environment):
        return self.resolved("list", "--source", "fathom", "--since", StubFathom.WATERMARK,
                             **environment)

    def test_a_definitions_file_serves_both_modes_outside_any_knowledge_base(self):
        self.write_definitions(fathom=self.fathom_entry())

        listed = self.listing()
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(listed.stdout.splitlines()[-1], "3 item(s) listed, 1 excluded")

        fetched = self.resolved("fetch", "--source", "fathom", "--item", "101",
                                "--since", StubFathom.WATERMARK, "--to",
                                str(self.items / "item.md"),
                                KNOWLEDGE_BASE_ITEM_DIRECTORY=str(self.items))
        self.assertEqual(fetched.returncode, 0, fetched.stderr)
        self.assertIn("SUMMARY-MARKER", (self.items / "item.md").read_text(encoding="utf-8"))

    def test_the_definitions_file_is_found_under_the_configuration_home(self):
        home = self.root / "configuration-home"
        (home / "knowledge-base").mkdir(parents=True)
        self.definitions = home / "knowledge-base" / "sources.json"
        self.write_definitions(fathom=self.fathom_entry())

        result = self.listing(KNOWLEDGE_BASE_SOURCES_FILE=None, XDG_CONFIG_HOME=str(home))

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_config_file_variable_may_name_a_definitions_file(self):
        self.write_definitions(fathom=self.fathom_entry())

        result = self.listing(KNOWLEDGE_BASE_CONFIG_FILE=str(self.definitions),
                              KNOWLEDGE_BASE_SOURCES_FILE=None)

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_register_declaring_the_source_wins_over_the_definitions_file(self):
        """The definitions' entry would be refused for its missing exclusions."""
        self.write_definitions(fathom=self.fathom_entry(excluded_invitee_domains=None))
        write_register(self.root, register(fathom=self.fathom_entry()))

        result = self.listing()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_register_not_declaring_the_source_leaves_it_to_the_definitions_file(self):
        self.write_definitions(fathom=self.fathom_entry())
        write_register(self.root, register(chat={"adapter": "chat"}))

        result = self.listing()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_two_registers_declaring_the_source_are_refused_by_name(self):
        self.write_definitions(fathom=self.fathom_entry())
        outer = write_register(self.root, register(fathom=self.fathom_entry()))
        inner = write_register(self.working_directory, register(fathom=self.fathom_entry()))

        result = self.listing()

        one_line_refusal(self, result, f"several knowledge bases at or above "
                                       f"{self.working_directory} declare the fathom source: "
                                       f"{inner}, {outer}")
        self.assertEqual(self.stub.queries, [])

    def test_nothing_declaring_the_source_is_refused(self):
        self.write_definitions(chat={"adapter": "chat"})

        for environment in ({}, {"KNOWLEDGE_BASE_SOURCES_FILE": str(self.root / "absent.json")}):
            with self.subTest(environment=environment):
                one_line_refusal(
                    self, self.listing(**environment),
                    f"knowledge-base-item: no knowledge base at or above "
                    f"{self.working_directory}, nor the machine's source definitions, declares "
                    "the fathom source\n")

    def test_only_sources_are_read_from_a_register_on_the_way(self):
        """A register that would fail a sync's validation, and does not declare
        the source, is passed over for the definitions file."""
        self.write_definitions(fathom=self.fathom_entry())
        write_register(self.root, {"layout": {"intake": "state", "intake_name": "../escape"},
                                   "session": None, "sources": {"chat": {"adapter": "chat"}}})

        result = self.listing()

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_definitions_file_with_other_keys_is_read_for_its_sources(self):
        self.definitions.write_text(json.dumps({
            "layout": "not a layout", "session": {"required": False},
            "sources": {"fathom": self.fathom_entry()}}), encoding="utf-8")

        for environment in ({}, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.definitions)}):
            with self.subTest(environment=environment):
                self.assertEqual(self.listing(**environment).returncode, 0)

    def test_a_register_on_the_way_that_cannot_be_read_refuses_by_path(self):
        self.write_definitions(fathom=self.fathom_entry())
        broken = self.root / ".knowledge-base.json"

        for text in ("{not json", '{"sources": []}', "[]"):
            with self.subTest(text=text):
                broken.write_text(text, encoding="utf-8")

                one_line_refusal(self, self.listing(),
                                 f'{broken} is not a JSON object holding a "sources" object')

        self.assertEqual(self.stub.queries, [])

    def test_a_sync_adapter_never_reads_the_definitions_file(self):
        self.write_definitions(fathom=self.fathom_entry())
        output = self.working_directory / "inbox" / "export.md"

        alone = support.run_script(
            support.plugin_root(PLUGIN) / ADAPTER_SCRIPTS / "fathom_export.py",
            arguments=[StubFathom.WATERMARK, output], cwd=self.working_directory,
            KNOWLEDGE_BASE_SOURCES_FILE=str(self.definitions))
        self.assertEqual(alone.returncode, 1)
        self.assertIn("No .knowledge-base.json at or above", alone.stderr)

        write_register(self.root, register(chat={"adapter": "chat"}))
        beside = support.run_script(
            support.plugin_root(PLUGIN) / ADAPTER_SCRIPTS / "fathom_export.py",
            arguments=[StubFathom.WATERMARK, output], cwd=self.working_directory,
            KNOWLEDGE_BASE_SOURCES_FILE=str(self.definitions))
        self.assertEqual(beside.returncode, 1)
        self.assertIn("No source named 'fathom'", beside.stderr)
        self.assertEqual(self.stub.queries, [])


class ItemLauncherTest(unittest.TestCase):
    """The command on PATH, in both dialects, runs the item script under uv."""

    def test_the_posix_launcher_runs_the_script_under_uv(self):
        text = LAUNCHER.read_text(encoding="utf-8")

        self.assertIn('exec uv run --script "$(dirname "$0")/../skills/knowledge-base/scripts/'
                      'knowledge_base_item.py" "$@"', text)

    def test_the_windows_launcher_runs_the_same_script(self):
        text = LAUNCHER.with_suffix(".cmd").read_text(encoding="utf-8")

        self.assertIn('uv run --script "%~dp0..\\skills\\knowledge-base\\scripts\\'
                      'knowledge_base_item.py" %*', text)


if __name__ == "__main__":
    unittest.main()
