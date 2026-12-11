"""dan-knowledge-base's mirrors.py: the list of mirrors a sync refreshes.

What it guards is that a sync finds every mirror and reads its keys as the note
declares them: a mirror the list misses is one that goes stale unnoticed, and a
date it misreads decides a refresh wrongly. So the cases are the spellings a
note's frontmatter may take and the notes that must not be listed.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import support

SCRIPT = support.script("dan-knowledge-base", "mirrors.py")

LISTED, REFUSED = 0, 3

REGISTER = {"layout": {"notes": "notes", "intake": "state", "intake_name": "mirrors-case"},
            "sources": {}}


def mirror(source=None, mirrored=None, newline="\n"):
    lines = ["---", "note-type: mirror"]

    if source is not None:
        lines.append(f"mirror-of: {source}")

    if mirrored is not None:
        lines.append(f"mirrored: {mirrored}")

    lines += ["---", "# Copy", ""]

    return newline.join(lines)


class KnowledgeBase:
    """A temporary git repository holding a register and whatever notes a test
    writes, committed."""

    def __init__(self, case):
        temporary = tempfile.TemporaryDirectory()
        case.addCleanup(temporary.cleanup)
        self.root = Path(os.path.realpath(temporary.name)) / "knowledge-base"
        (self.root / "notes").mkdir(parents=True)
        (self.root / ".knowledge-base.json").write_text(json.dumps(REGISTER), encoding="utf-8")
        self.git("init", "-q")

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=Case", "-c", "user.email=case@example.com",
                               "-c", "core.autocrlf=false", *arguments],
                              cwd=str(self.root), capture_output=True, text=True, check=True).stdout

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

        return path

    def commit(self, notes):
        for relative, text in notes.items():
            self.write(relative, text)

        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "notes")

    def run(self, cwd=None):
        return support.run_script(SCRIPT, cwd=str(cwd or self.root))


class MirrorsTest(unittest.TestCase):

    def setUp(self):
        self.base = KnowledgeBase(self)

    def listed(self, notes):
        self.base.commit(notes)
        result = self.base.run()
        self.assertEqual(result.returncode, LISTED, result.stdout + result.stderr)

        return [line.split("\t") for line in result.stdout.splitlines()]

    def test_a_mirror_with_both_keys_is_listed_with_them(self):
        rows = self.listed({"notes/spec.md": mirror("https://example.com/spec", "2026-03-04")})

        self.assertEqual(rows, [["notes/spec.md", "https://example.com/spec", "2026-03-04"]])

    def test_a_missing_source_prints_as_absent(self):
        rows = self.listed({"notes/spec.md": mirror(mirrored="2026-03-04")})

        self.assertEqual(rows, [["notes/spec.md", "-", "2026-03-04"]])

    def test_a_missing_date_prints_as_absent(self):
        rows = self.listed({"notes/spec.md": mirror("https://example.com/spec")})

        self.assertEqual(rows, [["notes/spec.md", "https://example.com/spec", "-"]])

    def test_a_malformed_date_prints_as_absent(self):
        rows = self.listed({
            "notes/a.md": mirror("https://example.com/a", "last week"),
            "notes/b.md": mirror("https://example.com/b", "2026-13-40"),
            "notes/c.md": mirror("https://example.com/c", "2026-3-4"),
        })

        self.assertEqual([row[2] for row in rows], ["-", "-", "-"])

    def test_quoted_values_are_read_without_their_quotes(self):
        note = ("---\nnote-type: 'mirror'\nmirror-of: \"https://example.com/spec\"\n"
                "mirrored: '2026-03-04'\n---\n# Copy\n")
        rows = self.listed({"notes/spec.md": note})

        self.assertEqual(rows, [["notes/spec.md", "https://example.com/spec", "2026-03-04"]])

    def test_a_note_with_crlf_line_endings_is_read(self):
        rows = self.listed({"notes/spec.md": mirror("https://example.com/spec", "2026-03-04", "\r\n")})

        self.assertEqual(rows, [["notes/spec.md", "https://example.com/spec", "2026-03-04"]])

    def test_mirrors_are_sorted_by_path_and_other_notes_are_not_listed(self):
        rows = self.listed({
            "notes/zeta.md": mirror("https://example.com/z", "2026-01-02"),
            "notes/area/alpha.md": mirror("https://example.com/a", "2026-01-01"),
            "notes/log.md": "---\nnote-type: log\nmirror-of: https://example.com/log\n---\n# Log\n",
            "notes/plain.md": "# Plain\n",
            "notes/body.md": "# Body\n\nnote-type: mirror\n",
        })

        self.assertEqual([row[0] for row in rows], ["notes/area/alpha.md", "notes/zeta.md"])

    def test_an_untracked_mirror_is_not_listed(self):
        self.base.commit({"notes/spec.md": mirror("https://example.com/spec", "2026-03-04")})
        self.base.write("notes/draft.md", mirror("https://example.com/draft", "2026-03-04"))
        result = self.base.run()

        self.assertEqual(result.stdout.splitlines(),
                         ["notes/spec.md\thttps://example.com/spec\t2026-03-04"])

    def test_a_mirror_outside_the_notes_directory_is_not_listed(self):
        rows = self.listed({"elsewhere/spec.md": mirror("https://example.com/spec", "2026-03-04")})

        self.assertEqual(rows, [])

    def test_no_mirrors_prints_nothing(self):
        result = self.base.run()

        self.assertEqual((result.returncode, result.stdout, result.stderr), (LISTED, "", ""))

    def test_a_subdirectory_as_the_working_directory_is_refused(self):
        result = self.base.run(cwd=self.base.root / "notes")

        self.assertEqual(result.returncode, REFUSED)
        self.assertIn("refused: run from the knowledge base's root", result.stdout)

    def test_a_directory_with_no_register_is_refused(self):
        result = self.base.run(cwd=self.base.root.parent)

        self.assertEqual(result.returncode, REFUSED)
        self.assertIn("refused: no .knowledge-base.json", result.stdout)

    def test_an_unreadable_register_is_refused(self):
        (self.base.root / ".knowledge-base.json").write_text("{", encoding="utf-8")
        result = self.base.run()

        self.assertEqual(result.returncode, REFUSED)
        self.assertIn("refused: cannot read .knowledge-base.json", result.stdout)


if __name__ == "__main__":
    unittest.main()
