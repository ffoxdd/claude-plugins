"""Which Python the knowledge-base adapters run on, and what happens on the wrong one.

A bare `python3` is whatever PATH holds, and on macOS that is a 3.9 on LibreSSL,
which cannot negotiate TLS 1.3. A host that refuses it fails every request, and
an adapter that reduces failures to exception types and retries them makes that
look like a flaky network. So two things are pinned here:

  * Every script the plugin's docs tell a session to run with `uv run` declares
    its interpreter in inline metadata (PEP 723) with a floor that excludes 3.9,
    and no doc tells a session to run one of them with a bare `python3`, so the
    docs and the scripts cannot drift apart.
  * Session start says `uv` is missing for every adapter that runs on it, and
    says nothing about it when it is there.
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


def admits(specifiers, version):
    """Whether a `requires-python` value admits `version`. Only the comparison
    operators are understood; anything else fails the test that asks."""
    for clause in specifiers.split(","):
        match = SPECIFIER.fullmatch(clause)

        if not match:
            raise ValueError(f"unsupported specifier {clause!r}")

        bound = version_tuple(match.group(2))
        padded = version[:len(bound)] + (0,) * max(0, len(bound) - len(version))

        if not COMPARISONS[match.group(1)](padded, bound):
            return False

    return True


class DocumentedInterpreterTest(unittest.TestCase):
    """The docs and the scripts agree on how each script is run."""

    def test_the_adapters_and_tools_are_documented_as_uv_run(self):
        documented = documented_uv_scripts()

        for name in ("chat_export.py", "email_sweep.py", "fathom_export.py",
                     "notion_export.py", "notion_sweep.py", "notion_page_changes.py",
                     "notion_update_block.py", "raw_directory.py"):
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
        self.assertFalse(admits(">3.9", (3, 9, 6)))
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


if __name__ == "__main__":
    unittest.main()
