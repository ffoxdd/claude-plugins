"""Which Python the knowledge-base adapters run on, and what happens on the wrong one.

A bare `python3` is whatever PATH holds, and on macOS that is a 3.9 on LibreSSL,
which cannot negotiate TLS 1.3. A host that refuses it fails every request, and
an adapter that reduces failures to exception types and retries them makes that
look like a flaky network. So three things are pinned here:

  * Every script the plugin's docs tell a session to run with `uv run` declares
    its interpreter in inline metadata (PEP 723) with a floor that excludes 3.9,
    and no doc tells a session to run one of them with a bare `python3`, so the
    docs and the scripts cannot drift apart.
  * Session start says `uv` is missing for every adapter that runs on it, and
    says nothing about it when it is there.
  * A networked adapter refuses, by name and before any request, an interpreter
    whose `ssl` lacks TLS 1.3. The capability is stood in for; no connection is
    ever made.
"""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import support

PLUGIN = "dan-knowledge-base"

SKILL_SCRIPTS = support.plugin_root(PLUGIN) / "skills" / "knowledge-base" / "scripts"

# A documented invocation, in a skill, a reference, a command or a docstring:
# `uv run <SKILL_DIR>/scripts/x.py`, `uv run "${CLAUDE_PLUGIN_ROOT}/…/scripts/x.py"`,
# or `uv run x.py` written beside the script itself.
UV_INVOCATION = re.compile(r'\buv run\s+"?(?:[^\s"`]*/)?([\w-]+\.py)')

# The reference implementation's pattern for an inline metadata block (PEP 723).
METADATA_BLOCK = re.compile(
    r"(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s(?P<content>(^#(| .*)$\s)+)^# ///$")

SPECIFIER = re.compile(r"\s*(>=|<=|==|!=|>|<)\s*(\d+(?:\.\d+)*)\s*")

COMPARISONS = {
    ">=": lambda version, bound: version >= bound,
    "<=": lambda version, bound: version <= bound,
    ">": lambda version, bound: version > bound,
    "<": lambda version, bound: version < bound,
    "==": lambda version, bound: version == bound,
    "!=": lambda version, bound: version != bound,
}

NETWORKED_ADAPTERS = ("fathom", "notion", "notion-sweep")


def documentation_files():
    """Every file a session reads instructions from: markdown, and the scripts'
    own docstrings, which carry usage lines."""
    root = support.plugin_root(PLUGIN)

    return sorted([*root.rglob("*.md"), *root.rglob("*.py")])


def documented_uv_scripts():
    """{script name: [files documenting it]} for every `uv run` invocation."""
    found = {}

    for path in documentation_files():
        for name in UV_INVOCATION.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, []).append(path)

    return found


def script_metadata(path):
    """The `script` block's content as TOML text, or None when there is none."""
    blocks = [match for match in METADATA_BLOCK.finditer(path.read_text(encoding="utf-8"))
              if match.group("type") == "script"]

    if len(blocks) != 1:
        return None

    return "".join(line[2:] if line.startswith("# ") else line[1:]
                   for line in blocks[0].group("content").splitlines(keepends=True))


def parsed_metadata(toml_text):
    """The block parsed by tomllib where this Python has it, and by the two keys'
    own shape where it does not, so the check runs on 3.9 as well."""
    try:
        import tomllib

    except ImportError:
        return shape_parsed_metadata(toml_text)

    return tomllib.loads(toml_text)


def shape_parsed_metadata(toml_text):
    parsed = {}
    requirement = re.search(r'(?m)^requires-python\s*=\s*"([^"]*)"\s*$', toml_text)
    dependencies = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]\s*$", toml_text)

    if requirement:
        parsed["requires-python"] = requirement.group(1)

    if dependencies:
        parsed["dependencies"] = re.findall(r'"([^"]*)"', dependencies.group(1))

    return parsed


def version_tuple(text):
    return tuple(int(part) for part in text.split("."))


def zero_padded(release, width):
    """A release compared as PEP 440 compares it: 3.9 is 3.9.0."""
    return release + (0,) * (width - len(release))


def admits(specifiers, version):
    """Whether a `requires-python` value admits `version`. Only the comparison
    operators are understood; anything else fails the test that asks."""
    for clause in specifiers.split(","):
        match = SPECIFIER.fullmatch(clause)

        if not match:
            raise ValueError(f"unsupported specifier {clause!r}")

        bound = version_tuple(match.group(2))
        width = max(len(bound), len(version))

        if not COMPARISONS[match.group(1)](zero_padded(version, width), zero_padded(bound, width)):
            return False

    return True


class DocumentedInterpreterTest(unittest.TestCase):
    """The docs and the scripts agree on how each script is run."""

    def test_the_adapters_and_tools_are_documented_as_uv_run(self):
        documented = documented_uv_scripts()

        for name in ("chat_export.py", "email_sweep.py", "fathom_export.py",
                     "notion_export.py", "notion_sweep.py", "notion_page_changes.py",
                     "notion_update_block.py"):
            with self.subTest(script=name):
                self.assertIn(name, documented)

    def test_every_script_documented_as_uv_run_declares_a_floor_excluding_3_9(self):
        for name, places in sorted(documented_uv_scripts().items()):
            with self.subTest(script=name):
                path = SKILL_SCRIPTS / name
                self.assertTrue(path.is_file(), f"{name}, documented in {places[0]}, is not shipped")

                metadata = script_metadata(path)
                self.assertIsNotNone(metadata, f"{name} carries no inline script block")

                parsed = parsed_metadata(metadata)
                self.assertIn("dependencies", parsed)
                self.assertFalse(admits(parsed["requires-python"], (3, 9, 6)))

    def test_no_doc_runs_a_uv_script_with_a_bare_python(self):
        """A bare interpreter ignores the metadata, so one such line undoes it."""
        names = [path.name for path in sorted(SKILL_SCRIPTS.glob("*.py"))
                 if script_metadata(path) is not None]
        bare = re.compile(r'\bpython(?:3(?:\.\d+)?)?\s+"?(?:[^\s"`]*/)?(%s)\b'
                          % "|".join(re.escape(name) for name in names))
        searched = [*documentation_files(), *support.plugin_root(PLUGIN).rglob("*.json")]

        for path in searched:
            with self.subTest(path=str(path.relative_to(support.REPOSITORY_ROOT))):
                self.assertEqual(bare.findall(path.read_text(encoding="utf-8")), [])

    def test_the_floor_check_reads_specifiers_as_pip_does(self):
        self.assertFalse(admits(">=3.10", (3, 9, 6)))
        self.assertTrue(admits(">=3.10", (3, 10, 0)))
        self.assertTrue(admits(">=3.10,<4", (3, 12, 1)))
        self.assertTrue(admits(">3.9", (3, 9, 6)))
        self.assertFalse(admits(">3.9", (3, 9, 0)))
        self.assertFalse(admits("<=3.9", (3, 9, 6)))
        self.assertTrue(admits(">3.9", (3, 10, 0)))

        with self.assertRaises(ValueError):
            admits("~=3.10", (3, 10, 0))


class UvPrerequisiteTest(unittest.TestCase):
    """Session start, for a register declaring one networked adapter, with PATH
    holding a stub `uv` or nothing at all. The stub is never run."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.empty_path = self.root / "empty-bin"
        self.empty_path.mkdir()
        self.uv_path = self.root / "uv-bin"
        self.uv_path.mkdir()
        support.stub_command(self.uv_path / "uv", "import sys\nsys.exit(99)\n")

    def tearDown(self):
        self.directory.cleanup()

    def session_start(self, adapter, path_directory):
        register = self.root / ".knowledge-base.json"
        register.write_text(json.dumps({
            "layout": {"notes": "notes", "intake": "repository"},
            "sources": {"declared": {"adapter": adapter}},
        }))
        result = support.succeeded(support.run_script(
            support.script(PLUGIN, "provision.py"),
            cwd=self.root,
            KNOWLEDGE_BASE_CONFIG_FILE=str(register),
            HOME=str(self.root),
            PATH=str(path_directory),
        ))

        if not result.stdout.strip():
            return ""

        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_a_networked_adapter_without_uv_is_told_so(self):
        for adapter in NETWORKED_ADAPTERS:
            with self.subTest(adapter=adapter):
                body = self.session_start(adapter, self.empty_path)

                self.assertIn(f"'uv' is not installed, and the {adapter} adapter runs on it", body)

    def test_a_networked_adapter_with_uv_hears_nothing_of_it(self):
        for adapter in NETWORKED_ADAPTERS:
            with self.subTest(adapter=adapter):
                self.assertNotIn("'uv'", self.session_start(adapter, self.uv_path))


# Runs a script with `ssl.HAS_TLSv1_3` stood in, and with name resolution and every
# socket connection made to raise, so a refusal that failed to happen shows up as
# a crash rather than as a request to a real host.
TLS_STANDIN = """
import os, runpy, socket, ssl, sys

script, capability = sys.argv[1], sys.argv[2]
sys.argv = [script, *sys.argv[3:]]
sys.path.insert(0, os.path.dirname(script))
ssl.HAS_TLSv1_3 = capability == "capable"


class NetworkAttempted(Exception):
    pass


def no_network(*arguments, **options):
    raise NetworkAttempted()


socket.getaddrinfo = no_network
socket.socket.connect = no_network
socket.socket.connect_ex = no_network
runpy.run_path(script, run_name="__main__")
"""

WATERMARK = "2026-09-20T10:30:45Z"


def run_with_tls(capability, path, arguments=(), cwd=None, **environment_overrides):
    import subprocess

    return subprocess.run(
        [sys.executable, "-c", TLS_STANDIN, str(path), capability,
         *[str(argument) for argument in arguments]],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=support.environment(**environment_overrides),
        timeout=support.HANG_TIMEOUT_SECONDS,
    )


class InterpreterTlsRefusalTest(unittest.TestCase):
    """Every networked adapter, pointed at its real https host and run on an
    interpreter standing in for one without TLS 1.3, refuses by name before its
    first request, once, without a retry."""

    TOKEN = "Bearer secret-TOKEN-MARKER"

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()
        self.output = self.root / "inbox" / "export.md"
        claude_config = {"mcpServers": {"notion": {
            "env": {"OPENAPI_MCP_HEADERS": json.dumps({"Authorization": self.TOKEN})}}}}
        (self.root / ".claude.json").write_text(json.dumps(claude_config))
        credential = {"claude_config": str(self.root / ".claude.json")}
        self.register = self.root / ".knowledge-base.json"
        self.register.write_text(json.dumps({
            "layout": {"notes": "notes", "intake": "repository"},
            "sources": {
                # A lookback no watermark exceeds, so the refusal under test is
                # reached whatever the date the suite runs on.
                "fathom": {"adapter": "fathom", "excluded_invitee_domains": [],
                           "ledger": "notes/.fathom-ledger", "max_lookback_days": 36500},
                "notion": {"adapter": "notion-sweep", "credential": credential,
                           "covered_by": "notion-covered"},
                "notion-covered": {"adapter": "notion", "credential": credential,
                                   "covered_locations": [{"name": "Hub", "id": "hub"}]},
            },
        }))
        self.body = self.root / "body.json"
        self.body.write_text(json.dumps({"paragraph": {"rich_text": []}}))

    def tearDown(self):
        self.directory.cleanup()

    def runs(self):
        return {
            "fathom_export.py": [WATERMARK, self.output],
            "notion_export.py": [WATERMARK, self.output, "--source", "notion-covered"],
            "notion_sweep.py": [WATERMARK, self.output],
            "notion_page_changes.py": ["some-page", WATERMARK],
            "notion_update_block.py": ["some-block", self.body],
            "knowledge_base_item.py": ["list", "--source", "fathom", "--since", WATERMARK],
        }

    def run_adapter(self, name, arguments):
        return run_with_tls("incapable", SKILL_SCRIPTS / name, arguments, cwd=self.root,
                            KNOWLEDGE_BASE_CONFIG_FILE=str(self.register),
                            HOME=str(self.root), FATHOM_API_KEY="KEY-MARKER")

    def test_each_networked_adapter_refuses_the_interpreter_by_name(self):
        for name, arguments in self.runs().items():
            with self.subTest(adapter=name):
                result = self.run_adapter(name, arguments)

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn(sys.executable, result.stderr)
                self.assertIn("cannot negotiate TLS 1.3", result.stderr)
                self.assertIn("uv run", result.stderr)
                self.assertEqual(result.stderr.count("TLS 1.3, which"), 1)
                self.assertNotIn("NetworkAttempted", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("TOKEN-MARKER", result.stderr)
                self.assertNotIn("KEY-MARKER", result.stderr)
                self.assertFalse(self.output.exists())


class TlsCapabilityCheckTest(unittest.TestCase):
    """The shared check itself, under each stood-in capability."""

    PROGRAM = """
import sys
import transport_security

try:
    transport_security.require_tls_1_3(sys.argv[1])
except transport_security.InterpreterRefused as refusal:
    print("refused:", refusal)
else:
    print("allowed")
"""

    def check(self, capability, api_base):
        probe = Path(self.directory.name) / "probe.py"
        probe.write_text(self.PROGRAM)
        result = support.succeeded(run_with_tls(capability, probe, [api_base],
                                                PYTHONPATH=str(SKILL_SCRIPTS)))

        return result.stdout

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.directory.cleanup()

    def test_an_https_base_is_refused_without_tls_1_3(self):
        output = self.check("incapable", "https://api.example.invalid/v1")

        self.assertTrue(output.startswith("refused:"), output)
        self.assertIn("api.example.invalid", output)

    def test_an_https_base_is_allowed_with_tls_1_3(self):
        self.assertEqual(self.check("capable", "https://api.example.invalid/v1"), "allowed\n")

    def test_an_http_base_needs_no_tls(self):
        self.assertEqual(self.check("incapable", "http://127.0.0.1:9/v1"), "allowed\n")


if __name__ == "__main__":
    unittest.main()
