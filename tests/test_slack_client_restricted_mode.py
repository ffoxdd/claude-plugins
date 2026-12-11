"""slack-client's restricted mode, set by SLACK_CLIENT_CONVERSATIONS.

A program that starts the client on a constrained agent's behalf sets the
variable to the conversation ids the agent may read. The cases that carry
weight: no message from an unlisted conversation is fetched, a listing prints
no unlisted entry, everything that is not a read or a listing is refused, and
with the variable unset nothing changes.

The client is run in a subprocess, as a caller runs it, but loaded as a module
first so that `call_api` and `load_session` can be replaced: the stub answers
from a fixture and logs every call, and no request reaches Slack. `requests` and
`playwright` are replaced too, so the suite needs neither installed and a
browser can never start.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support

CLIENT = support.script("dan-knowledge-base", "slack-client")

REFUSED_EXIT_STATUS = 3

PROBE_LINE = "slack-client honours SLACK_CLIENT_CONVERSATIONS (restricted mode)"

HARNESS = r'''
import importlib.machinery, importlib.util, json, os, sys, types

script, fixture_path, log_path = sys.argv[1:4]
sys.argv = ["slack-client", *sys.argv[4:]]

sys.modules["requests"] = types.ModuleType("requests")
sys.modules["playwright"] = None
sys.modules["playwright.sync_api"] = None

loader = importlib.machinery.SourceFileLoader("slack_client", script)
client = importlib.util.module_from_spec(importlib.util.spec_from_loader("slack_client", loader))
loader.exec_module(client)

with open(fixture_path, encoding="utf-8") as handle:
    rules = json.load(handle)


def log(entry):
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def call_api(method, **params):
    log([method, {key: str(value) for key, value in params.items()}])
    for rule in rules:
        if rule["method"] == method and all(
            str(params.get(key)) == value for key, value in rule.get("params", {}).items()
        ):
            return rule["response"]
    print(f"unexpected call {method} {params}", file=sys.stderr)
    os._exit(97)


def load_session():
    log(["load_session", {}])
    os._exit(98)


client.call_api = call_api
client.load_session = load_session

added = os.environ.get("HARNESS_ADDED_COMMAND")
if added:
    client.COMMANDS[added] = client.Command(lambda arguments: print("ran"), "a subcommand added later")

client.main()
'''

LISTED = "C0123ABCD,D0111MNOP"

CHANNELS = [
    {"id": "C0123ABCD", "name": "general"},
    {"id": "C0456EFGH", "name": "design"},
    {"id": "G0789IJKL", "name": "operations", "is_private": True},
]

DIRECT_MESSAGE = {"id": "D0111MNOP", "is_im": True, "user": "U0AAAAAAA"}

GROUP_MESSAGE = {"id": "G0222QRST", "is_mpim": True}


def message(conversation_id, timestamp):
    return {"ts": timestamp, "user": "U0BBBBBBB", "text": f"hello from {conversation_id}"}


def conversation_rules(method, conversation_id):
    return {
        "method": method,
        "params": {"channel": conversation_id},
        "response": {"ok": True, "messages": [message(conversation_id, "1700000000.000100")]},
    }


FIXTURE = [
    {"method": "conversations.list", "params": {"types": "public_channel,private_channel"},
     "response": {"ok": True, "channels": CHANNELS}},
    {"method": "conversations.list", "params": {"types": "public_channel,private_channel,mpim,im"},
     "response": {"ok": True, "channels": [*CHANNELS, DIRECT_MESSAGE, GROUP_MESSAGE]}},
    {"method": "users.conversations",
     "response": {"ok": True, "channels": [
         {**CHANNELS[0], "topic": {"value": "everything"}, "purpose": {"value": "all hands"}},
         CHANNELS[1], CHANNELS[2], DIRECT_MESSAGE, GROUP_MESSAGE]}},
    {"method": "users.info", "params": {"user": "U0AAAAAAA"},
     "response": {"ok": True, "user": {"real_name": "Ana Example"}}},
    {"method": "users.info", "params": {"user": "U0BBBBBBB"},
     "response": {"ok": True, "user": {"real_name": "Bo Example"}}},
    {"method": "conversations.members", "params": {"channel": "G0222QRST"},
     "response": {"ok": True, "members": ["U0AAAAAAA", "U0BBBBBBB"]}},
    {"method": "stars.list",
     "response": {"ok": True, "items": [
         {"type": "channel", "channel": "C0123ABCD"},
         {"type": "channel", "channel": "C0456EFGH"},
         {"type": "im", "channel": "D0111MNOP"},
         {"type": "message", "channel": "C0456EFGH"}]}},
    {"method": "conversations.info", "params": {"channel": "C0123ABCD"},
     "response": {"ok": True, "channel": CHANNELS[0]}},
    {"method": "conversations.info", "params": {"channel": "C0456EFGH"},
     "response": {"ok": True, "channel": CHANNELS[1]}},
    {"method": "conversations.info", "params": {"channel": "D0111MNOP"},
     "response": {"ok": True, "channel": DIRECT_MESSAGE}},
    *(conversation_rules(method, conversation["id"])
      for method in ("conversations.history", "conversations.replies")
      for conversation in [*CHANNELS, DIRECT_MESSAGE]),
]

THREAD = "1700000000.000100"


class Run:
    def __init__(self, result, calls):
        self.returncode = result.returncode
        self.stdout = result.stdout
        self.stderr = result.stderr
        self.calls = calls

    @property
    def methods(self):
        return [method for method, _ in self.calls]

    def fetched_messages(self):
        return any(method in ("conversations.history", "conversations.replies")
                   for method in self.methods)


def run_client(*arguments, conversations=None, added_command=None):
    """The client run with `arguments`, SLACK_CLIENT_CONVERSATIONS set to
    `conversations` (unset when None), against the stubbed API."""
    with tempfile.TemporaryDirectory() as directory:
        fixture = Path(directory) / "fixture.json"
        fixture.write_text(json.dumps(FIXTURE), encoding="utf-8")
        log = Path(directory) / "calls.jsonl"

        result = subprocess.run(
            [sys.executable, "-c", HARNESS, str(CLIENT), str(fixture), str(log), *arguments],
            capture_output=True,
            text=True,
            env=support.environment(
                SLACK_CLIENT_CONVERSATIONS=conversations,
                HARNESS_ADDED_COMMAND=added_command,
                HOME=directory,
            ),
            timeout=support.HANG_TIMEOUT_SECONDS,
        )

        calls = ([json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
                 if log.exists() else [])

    return Run(result, calls)


def every_subcommand(directory):
    return (
        ("channels",),
        ("channels", "--types", "all"),
        ("memberships",),
        ("starred",),
        ("history", "C0123ABCD"),
        ("replies", "C0123ABCD", THREAD),
        ("login",),
        ("file", "https://files.example.invalid/F0123/report.pdf", str(Path(directory) / "out.bin")),
    )


class ClientTest(unittest.TestCase):
    def assertRan(self, run):
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, "")

    def assertRefused(self, run):
        self.assertEqual(run.returncode, REFUSED_EXIT_STATUS, run.stderr)
        self.assertEqual(len(run.stderr.splitlines()), 1, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertFalse(run.fetched_messages(), run.calls)
        self.assertNotIn("load_session", run.methods)


class ProbeTest(ClientTest):
    def test_the_probe_answers_whether_or_not_the_variable_is_set(self):
        """A caller asks before starting the client on an agent's behalf; the answer
        needs no session and no network."""
        for conversations in (None, "", LISTED, "not, ids"):
            with self.subTest(conversations=conversations):
                run = run_client("--restricted-mode-supported", conversations=conversations)

                self.assertRan(run)
                self.assertEqual(run.stdout, PROBE_LINE + "\n")
                self.assertEqual(run.calls, [])


class MalformedValueTest(ClientTest):
    def test_a_malformed_value_refuses_every_subcommand(self):
        for value in ("C0123ABCD, D0111MNOP", "general", "#general", "c0123abcd", "C",
                      "X0123ABCD", "C0123ABCD;D0111MNOP", "C0123ABCD\nD0111MNOP"):
            with tempfile.TemporaryDirectory() as directory:
                for arguments in every_subcommand(directory):
                    with self.subTest(value=value, arguments=arguments):
                        run = run_client(*arguments, conversations=value)

                        self.assertRefused(run)
                        self.assertEqual(run.calls, [])

    def test_ids_and_commas_alone_are_well_formed(self):
        run = run_client("history", "C0123ABCD", conversations=",C0123ABCD,,G0789IJKL,")

        self.assertRan(run)


class ReadTest(ClientTest):
    def test_history_and_replies_run_for_a_listed_conversation(self):
        for arguments, method in ((("history", "C0123ABCD"), "conversations.history"),
                                  (("replies", "D0111MNOP", THREAD), "conversations.replies")):
            with self.subTest(arguments=arguments):
                run = run_client(*arguments, conversations=LISTED)

                self.assertRan(run)
                self.assertIn(method, run.methods)
                self.assertIn(f"hello from {arguments[1]}", run.stdout)

    def test_an_unlisted_conversation_is_refused_before_a_message_is_fetched(self):
        for arguments in (("history", "C0456EFGH"), ("history", "G0789IJKL", "--resolve"),
                          ("replies", "C0456EFGH", THREAD)):
            with self.subTest(arguments=arguments):
                run = run_client(*arguments, conversations=LISTED)

                self.assertRefused(run)
                self.assertIn(arguments[1], run.stderr)

    def test_a_refusal_names_no_conversation_but_the_one_typed(self):
        run = run_client("history", "C0456EFGH", conversations=LISTED)

        for other in ("C0123ABCD", "D0111MNOP", "G0789IJKL", "general"):
            self.assertNotIn(other, run.stderr)

    def test_a_name_that_resolves_to_a_listed_id_runs(self):
        for arguments in (("history", "general"), ("history", "#general"),
                          ("replies", "general", THREAD)):
            with self.subTest(arguments=arguments):
                run = run_client(*arguments, conversations=LISTED)

                self.assertRan(run)
                self.assertIn("hello from C0123ABCD", run.stdout)

    def test_a_name_that_resolves_elsewhere_is_refused_without_naming_its_id(self):
        for arguments in (("history", "design"), ("replies", "operations", THREAD)):
            with self.subTest(arguments=arguments):
                run = run_client(*arguments, conversations=LISTED)

                self.assertRefused(run)
                self.assertIn(arguments[1], run.stderr)
                for resolved in ("C0456EFGH", "G0789IJKL"):
                    self.assertNotIn(resolved, run.stderr)

    def test_an_empty_list_permits_no_conversation(self):
        run = run_client("history", "C0123ABCD", conversations="")

        self.assertRefused(run)


class ListingTest(ClientTest):
    LISTINGS = (("channels",), ("channels", "--types", "all"), ("memberships",), ("starred",))

    def listed_ids(self, run):
        return [line.split("\t")[0] for line in run.stdout.splitlines()]

    def test_a_listing_prints_only_listed_entries(self):
        for arguments in self.LISTINGS:
            with self.subTest(arguments=arguments):
                run = run_client(*arguments, conversations=LISTED)

                self.assertRan(run)
                self.assertTrue(set(self.listed_ids(run)) <= {"C0123ABCD", "D0111MNOP"})
                for unlisted in ("C0456EFGH", "G0789IJKL", "G0222QRST", "design", "operations",
                                 "Bo Example"):
                    self.assertNotIn(unlisted, run.stdout)

    def test_the_listed_entries_are_printed(self):
        self.assertEqual(self.listed_ids(run_client("memberships", conversations=LISTED)),
                         ["C0123ABCD", "D0111MNOP"])
        self.assertEqual(self.listed_ids(run_client("starred", conversations=LISTED)),
                         ["C0123ABCD", "D0111MNOP"])
        self.assertEqual(self.listed_ids(run_client("channels", conversations=LISTED)),
                         ["C0123ABCD"])

    def test_an_unlisted_entry_is_never_rendered(self):
        """Its details are not looked up, so not even a member's name is fetched."""
        run = run_client("channels", "--types", "all", conversations="C0123ABCD")

        self.assertNotIn("conversations.members", run.methods)
        self.assertNotIn("users.info", run.methods)

        starred = run_client("starred", conversations="D0111MNOP")
        self.assertNotIn(["conversations.info", {"channel": "C0456EFGH"}], starred.calls)

    def test_an_empty_list_prints_nothing(self):
        for arguments in self.LISTINGS:
            with self.subTest(arguments=arguments):
                run = run_client(*arguments, conversations="")

                self.assertRan(run)
                self.assertEqual(run.stdout, "")


class RefusedSubcommandTest(ClientTest):
    def test_login_is_refused(self):
        self.assertRefused(run_client("login", "--workspace", "example", conversations=LISTED))

    def test_file_is_refused_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out.bin"
            run = run_client("file", "https://files.example.invalid/F0123/report.pdf",
                             str(output), conversations=LISTED)

            self.assertRefused(run)
            self.assertFalse(output.exists())

    def test_a_subcommand_added_later_is_refused_unless_marked(self):
        """A new entry in the client's command table defaults to refused."""
        self.assertRefused(run_client("future", conversations=LISTED, added_command="future"))

        unrestricted = run_client("future", added_command="future")
        self.assertRan(unrestricted)
        self.assertEqual(unrestricted.stdout, "ran\n")


class UnrestrictedTest(ClientTest):
    """With the variable unset, every command does what it did before the mode existed."""

    def test_history_is_unchanged(self):
        run = run_client("history", "design", "--limit", "5", "--oldest", "1600000000.0")

        self.assertRan(run)
        self.assertEqual(run.stdout, json.dumps(message("C0456EFGH", THREAD)) + "\n")
        self.assertEqual(run.calls, [
            ["conversations.list", {"limit": "200", "types": "public_channel,private_channel"}],
            ["conversations.history",
             {"channel": "C0456EFGH", "limit": "5", "oldest": "1600000000.0"}],
        ])

    def test_replies_are_unchanged(self):
        run = run_client("replies", "G0789IJKL", THREAD, "--resolve")

        self.assertRan(run)
        resolved = {**message("G0789IJKL", THREAD), "user_name": "Bo Example"}
        self.assertEqual(run.stdout, json.dumps(resolved) + "\n")

    def test_channels_are_unchanged(self):
        run = run_client("channels", "--types", "all")

        self.assertRan(run)
        self.assertEqual(run.stdout, "".join(line + "\n" for line in (
            "C0123ABCD\tgeneral",
            "C0456EFGH\tdesign",
            "G0789IJKL\toperations",
            "D0111MNOP\tAna Example",
            "G0222QRST\tAna Example, Bo Example",
        )))

    def test_memberships_are_unchanged(self):
        run = run_client("memberships")

        self.assertRan(run)
        self.assertEqual(run.stdout, "".join(line + "\n" for line in (
            "C0123ABCD\t-\tgeneral\teverything\tchannel\tall hands",
            "C0456EFGH\t-\tdesign\t\tchannel\t",
            "G0789IJKL\tlocked\toperations\t\tchannel\t",
            "D0111MNOP\t-\tAna Example\t\tim\t",
            "G0222QRST\t-\tAna Example, Bo Example\t\tmpim\t",
        )))

    def test_starred_is_unchanged(self):
        run = run_client("starred")

        self.assertRan(run)
        self.assertEqual(run.stdout, "".join(line + "\n" for line in (
            "C0123ABCD\t-\tgeneral",
            "C0456EFGH\t-\tdesign",
            "D0111MNOP\t-\tAna Example",
        )))

    def test_file_still_reaches_for_the_session(self):
        with tempfile.TemporaryDirectory() as directory:
            run = run_client("file", "https://files.example.invalid/F0123/report.pdf",
                             str(Path(directory) / "out.bin"))

        self.assertIn("load_session", run.methods)


if __name__ == "__main__":
    unittest.main()
