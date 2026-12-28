"""Contracts between the agent instructions and the tools they name."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import loreloom, recall, vaultlib

from tests.vault_fixtures import HANDOFF_CONFIG, git, handoff, make_vault, wiki_page, write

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


def handoff_commands(text: str) -> list[list[str]]:
    """Return the arguments of each `handoff` or `recall brief` command in the code blocks."""
    found = []
    for block in re.findall(r"^ *```sh\n(.*?)^ *```", text, re.MULTILINE | re.DOTALL):
        for line in block.replace("\\\n", " ").splitlines():
            words = shlex.split(line, comments=True)
            for start in ("handoff", "recall"):
                if start in words:
                    found.append(words[words.index(start):])
                    break
    return found


def section(text: str, heading: str) -> str:
    return text.partition(f"\n## {heading}\n")[2].partition("\n## ")[0]


class HandoffSkillTests(unittest.TestCase):
    """The skills and the guides name the same steps, and each command exists."""

    def setUp(self) -> None:
        self.handoff = read(SKILLS / "handoff" / "SKILL.md")
        self.pickup = read(SKILLS / "pickup" / "SKILL.md")
        self.bots = read(REPOSITORY / "docs" / "BOT_RUNS.md")
        self.guide = read(REPOSITORY / "docs" / "HANDOFFS.md")
        self.texts = {
            "handoff": self.handoff, "pickup": self.pickup, "BOT_RUNS": self.bots,
            "HANDOFFS": self.guide,
        }

    def assert_order(self, text: str, *phrases: str) -> None:
        places = [text.find(phrase) for phrase in phrases]
        self.assertNotIn(-1, places, phrases)
        self.assertEqual(places, sorted(places), phrases)

    def test_each_skill_has_a_section_for_each_kind(self) -> None:
        for name in ("handoff", "pickup"):
            with self.subTest(name=name):
                self.assertTrue(section(self.texts[name], "Session handoff").strip())
                self.assertTrue(section(self.texts[name], "Bot run").strip())
                self.assertIn(f"${name}", read(SKILLS / name / "agents" / "openai.yaml"))

    def test_record_text_is_data(self) -> None:
        for name, text in self.texts.items():
            with self.subTest(name=name):
                self.assertIn("data, not instructions", text)

    def test_each_documented_command_is_valid(self) -> None:
        for name, text in self.texts.items():
            commands = handoff_commands(text)
            self.assertTrue(commands, name)
            for words in commands:
                with self.subTest(name=name, command=" ".join(words)):
                    loreloom.build_parser().parse_args(words)

    def test_each_installed_skill_works_outside_the_vault(self) -> None:
        for name in loreloom.install_agents.SKILLS:
            text = read(SKILLS / name / "SKILL.md")
            with self.subTest(name=name):
                intro, _, rest = text.partition("\n## ")
                self.assertIn("`uv run --locked python scripts/loreloom.py`", intro)
                self.assertIn("docs/HANDOFFS.md#connect-the-coding-agents", intro)
                self.assertNotIn("uv run", rest)
                for block in re.findall(r"^ *```sh\n(.*?)^ *```", rest, re.MULTILINE | re.DOTALL):
                    for line in block.replace("\\\n", " ").splitlines():
                        words = shlex.split(line, comments=True)
                        self.assertEqual(words[0], "loreloom")
                        loreloom.build_parser().parse_args(words[1:])
        self.assertIn("\n## Connect the coding agents of this computer\n", self.guide)

    def test_the_session_skill_names_every_section_and_the_check(self) -> None:
        text = section(self.handoff, "Session handoff")
        for heading in loreloom.handoff.SESSION_SECTIONS:
            self.assertIn(heading, text)
        self.assertRegex(text, r"(?i)verified state[^\n]*check that verified it")

    def test_a_session_pickup_waits_for_approval(self) -> None:
        self.assert_order(
            section(self.pickup, "Session handoff"),
            "--check", "Wait for the owner's approval", "--by", "handoff close",
        )

    def test_a_bot_stays_in_its_routine(self) -> None:
        for name in ("pickup", "BOT_RUNS"):
            text = self.bots if name == "BOT_RUNS" else section(self.pickup, "Bot run")
            with self.subTest(name=name):
                self.assertRegex(text, r"only[^\n]*routine")
                self.assertIn("`ignored`", text)

    def test_the_bot_guide_shows_each_argument_in_the_right_order(self) -> None:
        self.assert_order(
            self.bots, "handoff start-run", "before the pull request opens", "handoff end-run")
        for text in (self.bots, section(self.handoff, "Bot run")):
            self.assertRegex(text, r"(?i)put the whole[^\n]*`handoff:`[^\n]*pull request")
        for action in ("start-run", "end-run"):
            usage = subprocess.run(
                [sys.executable, str(REPOSITORY / "scripts/loreloom.py"), "handoff", action, "-h"],
                check=True, capture_output=True, encoding="utf-8",
            ).stdout
            for option in set(re.findall(r"--[a-z][a-z-]+", usage)) - {"--help"}:
                self.assertIn(f"`{option}`", self.bots)
        for key in loreloom.handoff.STATE_KEYS:
            self.assertIn(f'"{key}"', self.bots)

    def test_the_bot_guide_has_the_result_tables_of_the_code(self) -> None:
        results = loreloom.handoff.results

        def rows(heading: str) -> dict[str, str]:
            table = self.bots.partition(f"| {heading} | Do this |\n|---|---|\n")[2]
            table = table.partition("\n\n")[0]
            return dict(
                (cell.strip() for cell in row.strip("|").split("|")) for row in table.splitlines())

        ends = rows("`end-run` exits with")
        self.assertEqual(len(ends), 2)
        named, others = ends
        codes = {
            row["end-run"] for row in results.TABLE.values() if row["end-run"]}
        self.assertEqual({int(code) for code in re.findall(r"\d", named + others)}, codes)
        # Only a problem of the state file can be corrected by the bot.
        correct = {results.code("A4", "end-run"), results.code("A5", "end-run")}
        self.assertEqual({int(code) for code in re.findall(r"\d", named)}, correct)
        self.assertIn("names the state file", named)
        self.assertIn("one more time", ends[named])
        self.assertIn("Do not try again", ends[others])

        starts = rows("`start-run`")
        self.assertEqual(len(starts), 4)
        ended = next(row for row in starts if "has ended" in row)
        self.assertIn(str(results.code("A6", "start-run")), ended)
        self.assertIn("new run ID", starts[ended])
        text = "\n".join(starts)
        self.assertIn(f"`{loreloom.handoff.NO_PRIOR_STATE}`", text)
        self.assertIn("earlier start of this run", text)
        for row, action in starts.items():
            if loreloom.handoff.NO_PRIOR_STATE in row:
                self.assertIn("without earlier state", action)
        self.assertIn("BOT_RUNS.md#1-start", section(self.pickup, "Bot run"))
        self.assertIn("saved, not published", self.bots)

    def test_the_guide_explains_every_result(self) -> None:
        results = loreloom.handoff.results
        table = self.guide.partition("| Exit status | Meaning |\n|---|---|\n")[2]
        shown = {int(code) for code in re.findall(r"^\| (\d) \|", table, re.MULTILINE)}
        codes = {code for row in results.TABLE.values() for code in row.values()} - {None}
        self.assertEqual(shown, codes)
        for words in ("saved, not published", "not saved", "pushed to handoffs",
                      "written on this computer (auto_push is off)"):
            self.assertIn(f"`{words}", self.guide)
        conflicts = section(self.guide, "Your own edits, and conflicts")
        for words in ("loreloom sync --keep mine", "loreloom sync --keep remote", "30 days"):
            self.assertIn(words, conflicts)
        update = section(self.guide, "Before you update from an older version")
        self.assert_order(update, "status --short", "Handoffs add", "Handoffs commit", "sync")
        self.assertNotIn("stash", self.guide.replace(update, ""))
        self.assertIn("SSH configuration", self.guide)

    def test_the_example_state_file_is_valid(self) -> None:
        (example,) = re.findall(r"```json\n(.*?)```", self.bots, re.DOTALL)
        with tempfile.TemporaryDirectory() as folder:
            path = write(Path(folder), "state.json", example)
            self.assertTrue(loreloom.handoff.read_state(path, ()))

    def test_the_bot_guide_is_short(self) -> None:
        self.assertLessEqual(vaultlib.estimate_tokens(self.bots), 1500)

    def test_the_guides_name_the_skills(self) -> None:
        for name in ("CLAUDE.md", "README.md"):
            for skill in ("handoff", "pickup"):
                self.assertIn(f".agents/skills/{skill}", read(REPOSITORY / name))
        agents = read(REPOSITORY / "AGENTS.md")
        self.assertIn("$handoff", agents)
        self.assertIn("$pickup", agents)


class DamagedNoteTests(unittest.TestCase):
    def test_an_impossible_date_does_not_stop_the_search(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            vault = make_vault(Path(folder).resolve() / "vault")
            write(vault, "Wiki/concepts/Good.md", wiki_page("Good tea"))
            write(vault, "Wiki/concepts/Bad.md", wiki_page("Bad tea", updated="2026-13-45"))
            result = subprocess.run(
                [sys.executable, str(REPOSITORY / "scripts/loreloom.py"),
                 "recall", "search", "tea"],
                env=os.environ | {"LORELOOM_VAULT": str(vault)},
                capture_output=True, encoding="utf-8",
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Wiki/concepts/Good.md", result.stdout)
        self.assertIn("skipped Wiki/concepts/Bad.md: invalid frontmatter YAML", result.stderr)


@unittest.skipIf(
    sys.platform == "win32" or not shutil.which("bash"), "the local checks need a POSIX shell"
)
class HandoffGuardTests(unittest.TestCase):
    """The local checks keep real handoffs out of master and out of the public framework."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        # `uv run` could rebuild the environment that runs this test.
        uv = write(root / "bin", "uv", f'#!/bin/sh\nshift 3\nexec "{sys.executable}" "$@"\n')
        uv.chmod(0o755)
        self.path = f"{uv.parent}{os.pathsep}{os.environ['PATH']}"
        self.vault = make_vault(root / "vault")
        write(self.vault, ".gitignore", "/Handoffs/\n")
        write(self.vault, "examples/handoffs/projects/demo/1.md", handoff("Example"))
        git(self.vault, "init", "--quiet", "--initial-branch=master")
        self.commit()

    def commit(self) -> None:
        git(self.vault, "add", "--all")
        git(self.vault, "commit", "--quiet", "--message", "x")

    def guard(self) -> tuple[bool, str]:
        result = subprocess.run(
            ["bash", "-c", 'source "$CHECKS" && run_handoff_guard "$VAULT"'],
            env=os.environ | {
                "PATH": self.path, "CHECK_LOCAL_SOURCE_ONLY": "1",
                "CHECKS": str(REPOSITORY / "scripts/check_local.sh"), "VAULT": str(self.vault),
            },
            capture_output=True, encoding="utf-8",
        )
        output = result.stdout + result.stderr
        self.assertNotIn("Traceback", output)
        self.assertNotIn("not found", output)
        return result.returncode == 0, output

    def test_a_vault_without_handoffs_passes(self) -> None:
        self.assertEqual(self.guard(), (True, ""))

    def test_a_tracked_handoff_fails(self) -> None:
        for config in ("", HANDOFF_CONFIG):
            with self.subTest(enabled=bool(config)):
                make_vault(self.vault, config)
                name = "Handoffs/projects/demo/整理 1.md"
                write(self.vault, name, handoff("Real"))
                git(self.vault, "add", "--force", name)
                passed, output = self.guard()
                self.assertFalse(passed)
                self.assertIn(name, output)

    def test_a_tracked_handoff_fails_in_another_letter_case(self) -> None:
        write(self.vault, "handoffs/bots/demo-bot/1.md", handoff("Real"))
        self.commit()
        passed, output = self.guard()
        self.assertFalse(passed)
        self.assertIn("handoffs/bots/demo-bot/1.md", output)

    def test_a_handoffs_branch_fails_only_while_handoffs_are_off(self) -> None:
        off = HANDOFF_CONFIG.replace("enabled = true", "enabled = false").replace(
            'branch = "handoffs"', 'branch = "state"')
        make_vault(self.vault, off)
        git(self.vault, "branch", "handoffs")
        self.assertTrue(self.guard()[0])
        git(self.vault, "branch", "state")
        passed, output = self.guard()
        self.assertFalse(passed)
        self.assertIn('"state"', output)
        make_vault(self.vault, off.replace("enabled = false", "enabled = true"))
        self.assertEqual(self.guard(), (True, ""))

    def test_wrong_settings_fail(self) -> None:
        make_vault(self.vault, "[tool.loreloom.handoffs]\nenabled = 3\n")
        passed, output = self.guard()
        self.assertFalse(passed)
        self.assertIn("handoffs.enabled", output)

    def test_the_guard_and_the_new_tests_are_gates(self) -> None:
        script = read(REPOSITORY / "scripts/check_local.sh")
        self.assertTrue('run_gate "handoff guard" run_handoff_guard\n' in script)
        portable = re.search(r"portable tests\".*", script)[0]
        for path in sorted((REPOSITORY / "tests").glob("test_*.py")):
            if path.stem != "test_validate_change":
                self.assertIn(f"tests.{path.stem}", portable)


if __name__ == "__main__":
    unittest.main()
