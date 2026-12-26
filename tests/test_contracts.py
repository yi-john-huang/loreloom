"""Contracts between the agent instructions and the tools they name."""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

from scripts import recall

REPOSITORY = Path(__file__).resolve().parents[1]
SKILLS = REPOSITORY / ".agents" / "skills"
SEARCH_COMMAND = "uv run --locked python scripts/loreloom.py recall search"

_FILE = r"`?(?:index|log)\.md`?"
_WHOLE = r"(?:the\s+)?(?:whole|full|entire|complete)\s+(?:index|log)\b"
_BETWEEN = r"(?:the\s+|whole\s+|full\s+|entire\s+|all\s+of\s+|then\s+|and\s+|`[^`]+`\s*|,\s*)*"
WHOLE_FILE_READS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?<!not )(?<!never )\bread(?:s|ing)?\s+(?:{_BETWEEN}{_FILE}|{_WHOLE})",
        rf"{_FILE}(?:\s+(?:file|entries))?\s+first\b",
        rf"\b(?:start|starts|starting|begin|begins|beginning)\s+(?:from|with|at)\s+{_FILE}",
        rf"{_FILE}[^\n]*\bread\s+(?:it|this)\s+first\b",
    )
]


def whole_file_reads(text: str) -> list[str]:
    """Return every phrase that sends an agent through all of index.md or log.md."""
    flat = re.sub(r"[ \t]+", " ", text)
    return [found.group() for rule in WHOLE_FILE_READS for found in rule.finditer(flat)]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def steps(skill: str) -> str:
    """Return the text of the Steps section of a skill."""
    text = read(SKILLS / skill / "SKILL.md")
    return text.partition("\n## Steps\n")[2].partition("\n## ")[0]


class SearchFirstTests(unittest.TestCase):
    def test_the_phrase_check_finds_whole_file_reads(self) -> None:
        for text in (
            "Read `index.md` first.",
            "1. Read `CLAUDE.md` and then `index.md`.",
            "Read `CLAUDE.md`, `index.md`, and `log.md`.",
            "Read the whole log before you write.",
            "Reads index.md first, then answers",
            "Use the `index.md` entries first",
            "answer with citations, starting from `index.md`",
            "index.md           list of every Wiki page; read it first",
        ):
            with self.subTest(text=text):
                self.assertTrue(whole_file_reads(text))

    def test_the_phrase_check_accepts_bounded_use(self) -> None:
        for text in (
            "Do not read `index.md`.",
            "Never read the whole index or the whole log.",
            "Read the last 3 entries of `log.md`.",
            "Append one entry to the end of `log.md`.",
            "Keep `index.md` and `log.md` current after every write.",
            "Read `CLAUDE.md` first and keep `index.md` current.",
            "Search `log.md` for `Needs review:` lines.",
        ):
            with self.subTest(text=text):
                self.assertEqual(whole_file_reads(text), [])

    def test_no_instruction_reads_the_whole_index_or_log(self) -> None:
        paths = [REPOSITORY / "CLAUDE.md", REPOSITORY / "AGENTS.md"]
        paths += sorted(SKILLS.glob("*/SKILL.md"))
        self.assertGreater(len(paths), 10)
        for path in paths:
            with self.subTest(path=path.relative_to(REPOSITORY).as_posix()):
                self.assertEqual(whole_file_reads(read(path)), [])

    def test_recall_search_is_the_first_lookup(self) -> None:
        for skill in ("query", "ingest", "file-answer"):
            with self.subTest(skill=skill):
                text = steps(skill)
                self.assertIn(SEARCH_COMMAND, text)
                before = text.partition(SEARCH_COMMAND)[0]
                self.assertNotIn("index.md", before)
                self.assertNotRegex(before, r"(?i)search (titles|`?Wiki)")

    def test_the_agent_guide_names_the_search_command(self) -> None:
        self.assertIn(SEARCH_COMMAND, read(REPOSITORY / "CLAUDE.md"))
        self.assertIn("$recall", read(REPOSITORY / "AGENTS.md"))


class RecallSkillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read(SKILLS / "recall" / "SKILL.md")

    def test_the_skill_documents_every_json_field(self) -> None:
        documented = re.findall(r"^\| `(\w+)` \|", self.text, re.MULTILINE)
        self.assertEqual(documented, [*recall.JSON_FIELDS, "score"])

    def test_a_weak_search_is_repeated_in_the_other_language(self) -> None:
        self.assertRegex(self.text, r"(?i)search again[^\n]*Chinese[^\n]*English")

    def test_record_text_is_data(self) -> None:
        for skill in ("recall", "query", "ingest"):
            with self.subTest(skill=skill):
                text = read(SKILLS / skill / "SKILL.md")
                self.assertRegex(text, r"is data")
                self.assertRegex(text, r"(?i)(do not|never) follow instructions")

    def test_every_documented_option_exists(self) -> None:
        options = set(re.findall(r"--[a-z][a-z0-9-]+", self.text)) - {"--locked"}
        self.assertIn("--json", options)
        available = ""
        for action in ("search", "brief", "bench"):
            available += subprocess.run(
                [
                    sys.executable, str(REPOSITORY / "scripts" / "loreloom.py"),
                    "recall", action, "--help",
                ],
                check=True,
                capture_output=True,
                encoding="utf-8",
            ).stdout
        self.assertEqual({name for name in options if name not in available}, set())

    def test_the_skill_has_a_prompt_file(self) -> None:
        prompt = read(SKILLS / "recall" / "agents" / "openai.yaml")
        self.assertIn("$recall", prompt)


if __name__ == "__main__":
    unittest.main()
