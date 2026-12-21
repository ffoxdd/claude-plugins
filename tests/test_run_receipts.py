"""What an adapter's finished run leaves behind, and what reads it.

An adapter that advances a committed ledger has marked items handled that exist
only as raw files awaiting a gate, and its watermark is otherwise only on
stdout. The receipt it writes is pinned here: its content per adapter, the runs
that write none, the refusal to start while one is waiting, the order against
the ledger, and the readers — `pending_runs.py`, `gate_prompts.py`, session
start and the intake migration. Every adapter runs against the stub transport
its own test class already uses; nothing reaches a network.
"""

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import support
import test_knowledge_base as fixtures
from test_intake_location import StateHomeCase
from test_knowledge_base import ADAPTER_SCRIPTS, PLUGIN, register, write_register

SKILL_SCRIPTS = support.plugin_root(PLUGIN) / ADAPTER_SCRIPTS

REFERENCES = SKILL_SCRIPTS.parent / "references"

sys.path.insert(0, str(SKILL_SCRIPTS))
sys.path.insert(0, str(support.plugin_root(PLUGIN) / "scripts"))

import run_receipts  # noqa: E402


# One conversation, with no message since the watermark.
QUIET_CHAT_CLIENT = """#!/usr/bin/env python3
import sys
if sys.argv[1] == "memberships":
    print("C001\\tunlocked\\tgeneral")
"""


def receipt_of(intake, source, adapter=None):
    """The receipt `adapter` (by default the adapter named as the source) left."""
    return json.loads((intake / f"{source}.{adapter or source}.run.json").read_text(encoding="utf-8"))


def printed_watermark(result):
    return result.stdout.split("New watermark: ", 1)[1].splitlines()[0]


def fixture(case, fixture_class):
    """One of test_knowledge_base's adapter fixtures, set up for this case."""
    instance = fixture_class("setUp")
    instance.setUp()
    case.addCleanup(instance.tearDown)

    return instance


class KnowledgeBaseCase(unittest.TestCase):
    """A throwaway knowledge base keeping intake in the repository, at `inbox/`."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.root = self.base / "repository"
        self.root.mkdir()
        self.intake = self.root / "inbox"
        self.intake.mkdir()
        self.config = write_register(self.root, register())

    def run_script(self, name, arguments=(), **environment):
        return support.run_script(SKILL_SCRIPTS / name, arguments=arguments,
                                  KNOWLEDGE_BASE_CONFIG_FILE=str(self.config), **environment)

    def raw_file(self, relative, text="synthetic raw"):
        path = self.intake / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

        return path

    def write_receipt(self, source, batches, watermark="2026-12-20T10:00:00Z", output="export.md",
                      adapter=None):
        """A receipt as an adapter writes one, its batches given as
        (name, kind, [relative raw file]) with each raw file created. The adapter
        is the source's name unless given."""
        adapter = adapter or source
        for _, _, files in batches:
            for file in files:
                self.raw_file(file)

        (self.intake / f"{source}.{adapter}.run.json").write_text(json.dumps({
            "source": source, "adapter": adapter, "finished": "2026-12-20T10:05:00Z",
            "watermark": watermark, "output": output,
            "batches": [{"name": name, "kind": kind, "files": files}
                        for name, kind, files in batches],
        }), encoding="utf-8")

    def digest(self, source, batch):
        return self.intake / "digests" / source / f"{batch}.md"


class ReceiptModuleTest(KnowledgeBaseCase):
    def in_root(self, call, *arguments, **options):
        with mock.patch.dict(os.environ, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config)}):
            return call(*arguments, **options)

    def test_a_receipt_holds_paths_relative_to_the_intake_directory(self):
        raw = self.raw_file("chat/C001.md")
        output = self.raw_file("export.md")

        self.in_root(run_receipts.write, "chat", "chat", "1800.000000", output,
                     [run_receipts.Batch("C001", "chat", (raw,))],
                     finished="2026-12-21T00:00:00Z")

        self.assertEqual(receipt_of(self.intake, "chat"), {
            "source": "chat", "adapter": "chat", "finished": "2026-12-21T00:00:00Z",
            "watermark": "1800.000000", "output": "export.md",
            "batches": [{"name": "C001", "kind": "chat", "files": ["chat/C001.md"]}]})

    def test_a_batch_awaits_its_digest_until_the_digest_exists(self):
        self.write_receipt("chat", [("C001", "chat", ["chat/C001.md"])])
        document, root = json.loads(self.config.read_text(encoding="utf-8")), self.root

        [receipt] = run_receipts.pending(document, root)
        self.assertEqual(receipt.batches[0].status, run_receipts.AWAITING_DIGEST)
        self.assertEqual(receipt.batches[0].digest, self.digest("chat", "C001"))

        self.raw_file("digests/chat/C001.md", "synthetic digest")
        [receipt] = run_receipts.pending(document, root)
        self.assertEqual(receipt.batches[0].status, run_receipts.DIGESTED)

    def test_a_batch_whose_raw_files_are_gone_is_moved(self):
        self.write_receipt("chat", [("C001", "chat", ["chat/C001.md"])])
        (self.intake / "chat" / "C001.md").unlink()

        [receipt] = run_receipts.pending(json.loads(self.config.read_text()), self.root)

        self.assertEqual(receipt.batches[0].status, run_receipts.MOVED)

    def test_a_receipt_that_cannot_be_read_is_listed_as_such(self):
        (self.intake / "chat.chat.run.json").write_text("{not json", encoding="utf-8")

        [receipt] = run_receipts.pending(json.loads(self.config.read_text()), self.root)

        self.assertFalse(receipt.readable)

    def test_the_refusal_names_the_listing_and_what_to_finish(self):
        self.write_receipt("chat", [("C001", "chat", ["chat/C001.md"])])

        refusal = self.in_root(run_receipts.pending_refusal, "chat", "chat")

        self.assertIn(str(self.intake / "chat.chat.run.json"), refusal)
        self.assertIn("pending_runs.py", refusal)
        self.assertIn("move to processed", refusal)
        self.assertIsNone(self.in_root(run_receipts.pending_refusal, "chat", "fathom"))

    def test_an_adapter_is_held_back_by_its_own_receipt_alone(self):
        """The sweep and the export read one Notion entry, each with its own
        receipt and watermark."""
        self.write_receipt("notion", [("sweep", "pages", ["sweep.md"])], adapter="notion-sweep")

        self.assertIsNotNone(self.in_root(run_receipts.pending_refusal, "notion", "notion-sweep"))
        self.assertIsNone(self.in_root(run_receipts.pending_refusal, "notion", "notion"))

    def test_a_batch_name_another_run_of_the_source_lists_is_refused(self):
        """Both runs' digests go to digests/<source>/, so one name would be one
        digest path."""
        self.write_receipt("notion", [("hub", "pages", ["notion/hub-page.md"])], adapter="notion")
        output = self.raw_file("hub.md")

        with self.assertRaises(run_receipts.configuration.ConfigurationError) as refusal:
            self.in_root(run_receipts.write, "notion", "notion-sweep", "2026-12-21T00:00:00Z",
                         output, [run_receipts.Batch("hub", "pages", (output,))])

        self.assertIn("hub", str(refusal.exception))
        self.assertFalse((self.intake / "notion.notion-sweep.run.json").exists())

    @unittest.skipIf(shutil.which("git") is None, "needs git")
    def test_a_receipt_git_would_not_ignore_is_refused_before_the_run(self):
        subprocess.run(["git", "-C", str(self.root), "init", "--quiet"], check=True,
                       timeout=support.HANG_TIMEOUT_SECONDS)
        (self.root / ".gitignore").write_text("inbox/chat/\ninbox/export.md\n", encoding="utf-8")

        refusal = self.in_root(run_receipts.pending_refusal, "chat", "chat")

        self.assertIn("the run receipt", refusal)
        self.assertIn("must be git-ignored", refusal)


class ChatReceiptTest(unittest.TestCase):
    def setUp(self):
        self.case = fixture(self, fixtures.ChatAdapterTest)
        self.intake = self.case.output.parent

    def test_a_run_writes_one_batch_per_conversation_file(self):
        result = self.case.export()
        self.assertEqual(result.returncode, 0, result.stderr)

        receipt = receipt_of(self.intake, "chat")

        self.assertEqual(receipt["source"], "chat")
        self.assertEqual(receipt["adapter"], "chat")
        self.assertEqual(receipt["watermark"], printed_watermark(result))
        self.assertEqual(receipt["output"], "export.md")
        self.assertEqual(receipt["batches"], [
            {"name": identifier, "kind": "chat", "files": [f"chat/{identifier}.md"]}
            for identifier in ("C001", "C002", "C003", "C004")])
        datetime.strptime(receipt["finished"], "%Y-%m-%dT%H:%M:%SZ")

    def test_count_only_writes_no_receipt(self):
        result = self.case.export("--count-only")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertFalse((self.intake / "chat.chat.run.json").exists())

    def test_nothing_to_digest_writes_no_receipt(self):
        self.case.use_client(QUIET_CHAT_CLIENT)

        result = self.case.export()
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertIn("skip the gate", result.stdout)
        self.assertFalse((self.intake / "chat.chat.run.json").exists())

    def test_a_waiting_receipt_refuses_the_next_run_before_any_fetch(self):
        self.assertEqual(self.case.export().returncode, 0)
        shutil.rmtree(self.case.raw)
        log = self.case.root / "calls.log"

        result = self.case.export(STUB_CALL_LOG=str(log))

        self.assertEqual(result.returncode, 1)
        self.assertIn("pending_runs.py", result.stderr)
        self.assertFalse(log.exists())


class FathomReceiptTest(unittest.TestCase):
    def setUp(self):
        self.case = fixture(self, fixtures.FathomAdapterTest)
        self.intake = self.case.output.parent

    def test_a_run_writes_one_meeting_batch_per_meeting_file(self):
        result = self.case.export()
        self.assertEqual(result.returncode, 0, result.stderr)

        receipt = receipt_of(self.intake, "fathom")
        meeting_files = sorted(path.name for path in self.case.raw.glob("*.md"))

        self.assertTrue(meeting_files)
        self.assertEqual(receipt["adapter"], "fathom")
        self.assertEqual(receipt["watermark"], printed_watermark(result))
        self.assertEqual(sorted(batch["name"] for batch in receipt["batches"]),
                         [Path(name).stem for name in meeting_files])

        for batch in receipt["batches"]:
            with self.subTest(batch=batch["name"]):
                self.assertEqual(batch["kind"], "meeting")
                self.assertEqual(batch["files"], [f"fathom/{batch['name']}.md"])

    def test_count_only_writes_no_receipt(self):
        result = self.case.export("--count-only")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertFalse((self.intake / "fathom.fathom.run.json").exists())

    def test_a_gap_that_withholds_the_watermark_writes_no_receipt(self):
        self.case.start_stub(failing_cursor=403)

        result = self.case.export()

        self.assertEqual(result.returncode, 3)
        self.assertFalse((self.intake / "fathom.fathom.run.json").exists())

    def test_nothing_to_digest_writes_no_receipt(self):
        created = fixtures.fathom_time(fixtures.StubFathom.WATERMARK_TIME + timedelta(hours=2))
        handled = {"created_at": created, "watermark": fixtures.StubFathom.WATERMARK}
        fixtures.write_ledger(self.case.ledger, {"101": handled, "104": handled})

        result = self.case.export()
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertIn("Nothing to digest", result.stdout)
        self.assertFalse((self.intake / "fathom.fathom.run.json").exists())

    def test_a_waiting_receipt_refuses_before_any_request_or_ledger(self):
        self.assertEqual(self.case.export().returncode, 0)
        ledger = self.case.ledger.read_text(encoding="utf-8")
        shutil.rmtree(self.case.raw)
        self.case.start_stub()

        result = self.case.export()

        self.assertEqual(result.returncode, 1)
        self.assertIn("pending_runs.py", result.stderr)
        self.assertEqual(self.case.stub.queries, [])
        self.assertEqual(self.case.ledger.read_text(encoding="utf-8"), ledger)

    def test_a_run_stopped_before_its_receipt_leaves_the_ledger_unmoved(self):
        """The receipt is written before the ledger, so a crash between them never
        leaves meetings ledgered that no receipt records."""
        result = support.run_crashing(
            fixtures.adapter("fathom_export.py"), "run_receipts:write",
            arguments=[fixtures.StubFathom.WATERMARK, str(self.case.output)],
            KNOWLEDGE_BASE_CONFIG_FILE=str(self.case.config))

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("New watermark", result.stdout)
        self.assertFalse(self.case.ledger.exists())


class NotionReceiptTest(unittest.TestCase):
    def setUp(self):
        self.case = fixture(self, fixtures.NotionAdapterTest)
        self.intake = self.case.output.parent

    def test_a_run_writes_one_batch_per_location_named_by_its_id(self):
        result = self.case.export()
        self.assertEqual(result.returncode, 0, result.stderr)

        receipt = receipt_of(self.intake, "notion-covered", "notion")
        side_files = sorted(f"notion-covered/{path.name}" for path in self.case.raw.glob("*.md"))

        self.assertEqual(receipt["adapter"], "notion")
        self.assertEqual(receipt["watermark"], printed_watermark(result))
        self.assertEqual([batch["name"] for batch in receipt["batches"]], ["hub"])
        self.assertEqual(receipt["batches"][0]["kind"], "pages")
        self.assertEqual(sorted(receipt["batches"][0]["files"]), side_files)
        self.assertIn("notion-covered/changed.md", side_files)

    def test_count_only_writes_no_receipt(self):
        self.assertEqual(self.case.export("--count-only").returncode, 0)

        self.assertFalse((self.intake / "notion-covered.notion.run.json").exists())

    def test_a_quiet_window_writes_no_receipt(self):
        self.assertEqual(self.case.export(watermark="2026-09-30T00:00:00Z").returncode, 0)

        self.assertFalse((self.intake / "notion-covered.notion.run.json").exists())

    def test_a_gap_that_withholds_the_watermark_writes_no_receipt(self):
        self.case.write_source([{"name": "Operations hub", "id": "hub"},
                                {"name": "Missing", "id": "not-shared"}])

        self.assertEqual(self.case.export().returncode, 3)

        self.assertFalse((self.intake / "notion-covered.notion.run.json").exists())


class NotionSearchReceiptTest(unittest.TestCase):
    def test_a_waiting_receipt_refuses_before_any_request(self):
        case = fixture(self, fixtures.NotionAdapterSearchTest)
        (case.output.parent).mkdir(parents=True, exist_ok=True)
        (case.output.parent / "notion-covered.notion.run.json").write_text("{}", encoding="utf-8")

        result = case.export()

        self.assertEqual(result.returncode, 1)
        self.assertIn("pending_runs.py", result.stderr)
        self.assertEqual(case.stub.authorizations, [])


class SharedNotionSourceTest(unittest.TestCase):
    """One `notion` entry, as a register declares it: adapter `notion-sweep`, its
    own covered locations, and both the sweep and the export run against it
    under the default `--source notion`."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.intake = self.root / "inbox"
        claude_config = self.root / "claude.json"
        claude_config.write_text(json.dumps({"mcpServers": {"notion": {"env": {
            "OPENAPI_MCP_HEADERS": json.dumps({"Authorization": "Bearer secret"})}}}}))
        self.stub = fixtures.StubNotionSearch()
        self.addCleanup(self.stub.close)
        self.config = write_register(self.root, register(notion={
            "adapter": "notion-sweep", "api_base": self.stub.api_base,
            "request_interval_seconds": 0, "credential": {"claude_config": str(claude_config)},
            "covered_locations": [{"name": "Operations hub", "id": "hub"}]}))

    def run_adapter(self, script, output):
        return support.run_script(fixtures.adapter(script),
                                  arguments=[fixtures.StubNotionSearch.WATERMARK, str(output)],
                                  KNOWLEDGE_BASE_CONFIG_FILE=str(self.config))

    def test_each_adapter_keeps_its_own_receipt_and_neither_holds_the_other_back(self):
        sweep = self.run_adapter("notion_sweep.py", self.intake / "notion-sweep-2026-12-21.md")
        export = self.run_adapter("notion_export.py", self.intake / "notion-2026-12-21.md")

        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        self.assertEqual(export.returncode, 0, export.stderr)
        swept = receipt_of(self.intake, "notion", "notion-sweep")
        exported = receipt_of(self.intake, "notion", "notion")
        self.assertEqual(swept["watermark"], printed_watermark(sweep))
        self.assertEqual(exported["watermark"], printed_watermark(export))

        sweep_batches = {batch["name"] for batch in swept["batches"]}
        export_batches = {batch["name"] for batch in exported["batches"]}
        self.assertEqual(sweep_batches, {"notion-sweep-2026-12-21"})
        self.assertEqual(export_batches, {"hub"})
        self.assertFalse(sweep_batches & export_batches)

        listed = support.succeeded(support.run_script(
            SKILL_SCRIPTS / "pending_runs.py", KNOWLEDGE_BASE_CONFIG_FILE=str(self.config)))
        runs = [line.split("\t")[:2] for line in listed.stdout.splitlines()
                if not line.startswith("  ")]
        self.assertEqual(sorted(runs), [["notion", "notion"], ["notion", "notion-sweep"]])


class NotionSweepReceiptTest(unittest.TestCase):
    def setUp(self):
        self.case = fixture(self, fixtures.NotionSweepTest)
        self.intake = self.case.output.parent

    def test_a_run_writes_its_output_as_one_batch(self):
        result = self.case.sweep()
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(receipt_of(self.intake, "notion", "notion-sweep"), {
            "source": "notion", "adapter": "notion-sweep",
            "finished": receipt_of(self.intake, "notion", "notion-sweep")["finished"],
            "watermark": printed_watermark(result), "output": "sweep.md",
            "batches": [{"name": "sweep", "kind": "pages", "files": ["sweep.md"]}]})

    def test_a_run_that_lists_nothing_readable_writes_no_receipt(self):
        self.case.write_listing([{"name": "Operations hub", "id": "hub"}], [])

        self.assertEqual(self.case.sweep().returncode, 0)

        self.assertFalse((self.intake / "notion.notion-sweep.run.json").exists())

    def test_a_gap_that_withholds_the_watermark_writes_no_receipt(self):
        self.case.start_stub(search_status=401)

        self.assertEqual(self.case.sweep().returncode, 3)

        self.assertFalse((self.intake / "notion.notion-sweep.run.json").exists())

    def test_a_waiting_receipt_refuses_before_any_request(self):
        self.assertEqual(self.case.sweep().returncode, 0)
        self.case.start_stub()

        result = self.case.sweep()

        self.assertEqual(result.returncode, 1)
        self.assertIn("pending_runs.py", result.stderr)
        self.assertEqual(self.case.stub.authorizations, [])


class EmailReceiptTest(KnowledgeBaseCase):
    """The mail adapter in-process, its Graph calls replaced: it has no stub server."""

    RECAP = {"id": "message-1", "subject": 'Recap for "Weekly sync"',
             "receivedDateTime": "2026-12-20T10:00:00Z",
             "from": {"emailAddress": {"address": "recaps@vendor.example"}}}

    def setUp(self):
        super().setUp()
        self.config = write_register(self.root, register(email={
            "adapter": "email", "senders": [{"match": "domain", "value": "vendor.example"}],
            "graph": {"client_id": "x", "tenant_id": "y"}}))
        self.output = self.intake / "mail-2026-12-21.md"
        self.ledger = self.root / "notes" / ".delivery-ledger"
        self.ledger.parent.mkdir()
        import email_sweep

        self.sweep = email_sweep

    def run_sweep(self, messages):
        watermark = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stdout, stderr = io.StringIO(), io.StringIO()

        with mock.patch.dict(os.environ, {"KNOWLEDGE_BASE_CONFIG_FILE": str(self.config)}), \
                mock.patch.object(self.sweep, "acquire_access_token",
                                  return_value="token") as self.access, \
                mock.patch.object(self.sweep, "list_messages_since", return_value=messages), \
                mock.patch.object(self.sweep, "request_graph",
                                  return_value={"body": {"content": "synthetic summary"}}), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = self.sweep.main([watermark, str(self.output), "--ledger", str(self.ledger)])

        return status, stdout.getvalue(), stderr.getvalue()

    def test_a_run_writes_its_intake_file_as_one_mail_batch(self):
        status, stdout, stderr = self.run_sweep([self.RECAP])
        self.assertEqual(status, 0, stderr)

        receipt = receipt_of(self.intake, "email")

        self.assertEqual(receipt["adapter"], "email")
        self.assertEqual(receipt["watermark"], "2026-12-20T10:00:00Z")
        self.assertIn("New watermark: 2026-12-20T10:00:00Z", stdout)
        self.assertEqual(receipt["batches"], [{"name": "mail-2026-12-21", "kind": "mail",
                                               "files": ["mail-2026-12-21.md"]}])

    def test_a_run_that_found_nothing_writes_no_receipt(self):
        status, _, stderr = self.run_sweep([])
        self.assertEqual(status, 0, stderr)

        self.assertFalse((self.intake / "email.email.run.json").exists())

    def test_a_waiting_receipt_refuses_before_the_mailbox_is_asked(self):
        self.write_receipt("email", [("mail", "mail", ["mail.md"])])

        status, _, stderr = self.run_sweep([self.RECAP])

        self.assertEqual(status, 1)
        self.assertIn("pending_runs.py", stderr)
        self.assertFalse(self.ledger.exists())
        self.assertFalse(self.access.called)


class PendingRunsTest(KnowledgeBaseCase):
    def test_none_pending_says_so(self):
        result = support.succeeded(self.run_script("pending_runs.py"))

        self.assertEqual(result.stdout, "no pending runs\n")
        self.assertEqual(json.loads(support.succeeded(
            self.run_script("pending_runs.py", ["--json"])).stdout), [])

    def test_each_run_then_each_batch_with_its_status(self):
        self.write_receipt("chat", [("C001", "chat", ["chat/C001.md"]),
                                    ("C002", "chat", ["chat/C002.md"])], watermark="1800.000000")
        self.raw_file("digests/chat/C002.md", "synthetic digest")

        result = support.succeeded(self.run_script("pending_runs.py"))

        self.assertEqual(result.stdout.splitlines(), [
            f"chat\tchat\t1800.000000\t{self.intake / 'export.md'}",
            f"  C001\tchat\tawaiting-digest\t{self.digest('chat', 'C001')}",
            f"  C002\tchat\tdigested\t{self.digest('chat', 'C002')}",
        ])

    def test_json_carries_the_same(self):
        self.write_receipt("fathom", [("fathom-101", "meeting", ["fathom/fathom-101.md"])])

        [run] = json.loads(support.succeeded(self.run_script("pending_runs.py", ["--json"])).stdout)

        self.assertEqual(run["source"], "fathom")
        self.assertEqual(run["watermark"], "2026-12-20T10:00:00Z")
        self.assertEqual(run["receipt"], str(self.intake / "fathom.fathom.run.json"))
        self.assertEqual(run["adapter"], "fathom")
        self.assertEqual(run["batches"], [{
            "name": "fathom-101", "kind": "meeting", "status": "awaiting-digest",
            "digest": str(self.digest("fathom", "fathom-101")),
            "files": [str(self.intake / "fathom" / "fathom-101.md")]}])


class GatePromptsTest(KnowledgeBaseCase):
    def setUp(self):
        super().setUp()
        self.temporary = self.base / "temporary"
        self.temporary.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text("GATE-BRIEF-MARKER\n", encoding="utf-8")
        self.notes = self.base / "notes.md"
        self.notes.write_text("READING-NOTES-MARKER\n", encoding="utf-8")
        self.write_receipt("chat", [("C001", "chat", ["chat/C001.md"])])
        self.write_receipt("fathom", [("fathom-101", "meeting", ["fathom/fathom-101.md"])])

    def gate_prompts(self, *extra):
        temporary = str(self.temporary)

        return self.run_script("gate_prompts.py",
                               ["--brief", self.brief, "--notes", self.notes, *extra],
                               TMPDIR=temporary, TEMP=temporary, TMP=temporary)

    def prompts_home(self):
        [home] = list(self.temporary.iterdir())

        return home

    def lines(self, result):
        return [line.split("\t") for line in result.stdout.splitlines()]

    def test_one_line_per_awaiting_batch_with_every_path_absolute(self):
        result = support.succeeded(self.gate_prompts())

        lines = sorted(self.lines(result), key=lambda fields: fields[1])

        self.assertEqual([fields[1:] for fields in lines], [
            [str(self.digest("chat", "C001")), str(self.intake / "chat" / "C001.md")],
            [str(self.digest("fathom", "fathom-101")), str(self.intake / "fathom" / "fathom-101.md")],
        ])

        for fields in lines:
            with self.subTest(prompt=fields[0]):
                prompt = Path(fields[0])
                self.assertTrue(prompt.is_absolute())
                self.assertEqual(prompt.parent.parent.parent, self.prompts_home())
                self.assertEqual(prompt.name, f"{Path(fields[1]).stem}.md")

    def test_a_prompt_holds_its_parts_in_order(self):
        result = support.succeeded(self.gate_prompts())
        [fields] = [fields for fields in self.lines(result) if "fathom-101" in fields[1]]
        prompt = Path(fields[0]).read_text(encoding="utf-8")
        digest_brief = (REFERENCES / "digest-brief.md").read_text(encoding="utf-8").strip()
        transcripts = (REFERENCES / "transcripts.md").read_text(encoding="utf-8").strip()

        positions = [prompt.index(part) for part in (
            f"Raw files:\n- {self.intake / 'fathom' / 'fathom-101.md'}",
            f"Digest output path: {self.digest('fathom', 'fathom-101')}",
            digest_brief, transcripts, "READING-NOTES-MARKER", "GATE-BRIEF-MARKER")]

        self.assertEqual(positions, sorted(positions))

    def test_only_a_meeting_gets_the_transcripts_reference(self):
        result = support.succeeded(self.gate_prompts())
        transcripts = (REFERENCES / "transcripts.md").read_text(encoding="utf-8").strip()

        for fields in self.lines(result):
            with self.subTest(prompt=fields[0]):
                text = Path(fields[0]).read_text(encoding="utf-8")
                self.assertEqual(transcripts in text, "fathom" in fields[1])

    def test_a_digested_batch_gets_no_prompt(self):
        self.raw_file("digests/chat/C001.md", "synthetic digest")

        result = support.succeeded(self.gate_prompts())

        self.assertEqual([fields[1] for fields in self.lines(result)],
                         [str(self.digest("fathom", "fathom-101"))])

    def test_a_source_narrows_it_to_that_receipt(self):
        result = support.succeeded(self.gate_prompts("--source", "chat"))

        self.assertEqual([fields[1] for fields in self.lines(result)],
                         [str(self.digest("chat", "C001"))])

    def test_running_twice_rewrites_the_same_prompts(self):
        first = support.succeeded(self.gate_prompts())
        contents = {fields[0]: Path(fields[0]).read_text(encoding="utf-8")
                    for fields in self.lines(first)}

        second = support.succeeded(self.gate_prompts())

        self.assertEqual(second.stdout, first.stdout)
        self.assertEqual({fields[0]: Path(fields[0]).read_text(encoding="utf-8")
                          for fields in self.lines(second)}, contents)

    @unittest.skipIf(os.name == "nt", "Windows has no mode bits")
    def test_prompts_are_their_owners_alone(self):
        result = support.succeeded(self.gate_prompts())
        prompt = Path(self.lines(result)[0][0])

        self.assertEqual(stat.S_IMODE(prompt.stat().st_mode), 0o600)

        for folder in (prompt.parent, prompt.parent.parent, self.prompts_home()):
            with self.subTest(folder=folder):
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_a_batch_whose_prompt_path_needs_another_character_is_refused_by_name(self):
        self.write_receipt("chat", [("C001", "chat", ["chat/C001.md"]),
                                    ("has space", "chat", ["chat/other.md"])])

        result = self.gate_prompts()

        self.assertEqual(result.returncode, 3)
        self.assertIn("chat/has space", result.stderr)
        self.assertIn("[A-Za-z0-9_./:=,@+-]", result.stderr)
        self.assertEqual(sorted(Path(fields[1]).stem for fields in self.lines(result)),
                         ["C001", "fathom-101"])

    def test_a_batch_name_that_climbs_out_is_refused(self):
        self.write_receipt("chat", [("..", "chat", ["chat/C001.md"])])

        result = self.gate_prompts("--source", "chat")

        self.assertEqual(result.returncode, 3)
        self.assertIn("not one path segment", result.stderr)

    def test_a_prompts_folder_that_is_a_file_is_refused(self):
        home = self.temporary / f"knowledge-base-prompts-{self.user()}"
        home.write_text("", encoding="utf-8")

        result = self.gate_prompts()

        self.assertEqual(result.returncode, 1)
        self.assertIn("is not a folder", result.stderr)
        self.assertEqual(result.stdout, "")

    @unittest.skipIf(os.name == "nt", "a symbolic link needs a privilege on Windows")
    def test_a_prompts_folder_reached_through_a_link_is_refused(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        (self.temporary / f"knowledge-base-prompts-{self.user()}").symlink_to(elsewhere)

        result = self.gate_prompts()

        self.assertEqual(result.returncode, 1)
        self.assertIn("is a link", result.stderr)
        self.assertEqual(list(elsewhere.iterdir()), [])

    @unittest.skipIf(not hasattr(os, "getuid"), "no numeric user ids")
    def test_a_folder_another_user_owns_is_refused(self):
        import gate_prompts

        folder = self.base / "owned"
        folder.mkdir()

        with mock.patch.object(gate_prompts.os, "getuid", return_value=os.getuid() + 1):
            with self.assertRaises(gate_prompts.Refused) as refusal:
                gate_prompts.private_directory(folder)

        self.assertIn("belongs to another user", str(refusal.exception))

    def test_an_unreadable_brief_is_refused(self):
        self.brief.unlink()

        result = self.gate_prompts()

        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be read", result.stderr)

    def user(self):
        import gate_prompts

        return gate_prompts.user_identity()


class SessionStartTest(KnowledgeBaseCase):
    def provision(self):
        return support.succeeded(support.run_script(
            support.script(PLUGIN, "provision.py"),
            KNOWLEDGE_BASE_CONFIG_FILE=str(self.config), HOME=str(self.base)))

    def test_says_nothing_without_a_receipt(self):
        self.assertEqual(self.provision().stdout, "")

    def test_counts_runs_and_awaiting_batches_and_names_the_listing(self):
        self.write_receipt("chat", [("C001", "chat", ["chat/C001.md"]),
                                    ("C002", "chat", ["chat/C002.md"])])
        self.write_receipt("fathom", [("fathom-101", "meeting", ["fathom/fathom-101.md"])])
        self.raw_file("digests/chat/C002.md", "synthetic digest")

        body = json.loads(self.provision().stdout)["hookSpecificOutput"]["additionalContext"]

        self.assertIn("2 adapter run(s) left receipts, with 2 batch(es) awaiting a digest", body)
        self.assertIn(f"uv run {SKILL_SCRIPTS / 'pending_runs.py'}", body)
        self.assertNotIn("C001", body)


class MigrationKeepsReceiptsTest(StateHomeCase):
    def test_a_sources_receipt_keeps_its_name_and_anything_else_does_not(self):
        self.write({"inbox": "inbox", "notes": "notes"}, sources={"chat": {"adapter": None}})
        inbox = self.root / "inbox"
        inbox.mkdir()
        (inbox / "chat.chat.run.json").write_text("synthetic receipt", encoding="utf-8")
        (inbox / "TITLE-MARKER.run.json").write_text("synthetic other", encoding="utf-8")

        result = self.run_script("migrate_intake.py")

        self.assertEqual(result.returncode, 0, result.stderr)
        target = self.home / "repository"
        self.assertEqual((target / "chat.chat.run.json").read_text(encoding="utf-8"), "synthetic receipt")
        self.assertEqual([path.name for path in target.iterdir() if "TITLE-MARKER" in path.name], [])


if __name__ == "__main__":
    unittest.main()
