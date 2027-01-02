"""Contracts between the agent instructions and the tools they name."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import loreloom, recall, records, vaultlib
from scripts import work_items

from tests.test_install import InstallCase, make_tool_vault
from tests.vault_fixtures import (
    HANDOFF_CONFIG, git, handoff, make_repository, make_vault, wiki_page, write,
)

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
        r"(?<!not )(?<!never )\bread(?:s|ing)?\s+(?:all|every|each)\s+(?:of\s+the\s+|the\s+)?"
        r"(?:work\s+items?|log\s+files?|month\s+files?|files?\s+in\s+`?log/)",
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
            "Read all work items of the product.", "Then read every file in `log/`.",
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
            "Do not read all work items.",
        ):
            with self.subTest(text=text):
                self.assertEqual(whole_file_reads(text), [])

    def test_no_instruction_reads_the_whole_index_or_log(self) -> None:
        paths = [REPOSITORY / "CLAUDE.md", REPOSITORY / "AGENTS.md"]
        paths += [*sorted(SKILLS.glob("*/SKILL.md")), *sorted((REPOSITORY / "docs").glob("*.md"))]
        self.assertGreater(len(paths), 20)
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


class TokenLimitTests(unittest.TestCase):
    """Text that every session loads costs context each time."""

    BRIEF = loreloom.recall.START_TOKENS

    def size(self, *names: str) -> int:
        return sum(vaultlib.estimate_tokens(read(REPOSITORY / name)) for name in names)

    def test_a_session_in_a_listed_repository(self) -> None:
        texts = []
        for name in loreloom.install_agents.SKILLS:
            path = f".agents/skills/{name}/SKILL.md"
            description = re.search(r"^description: (.+)$", read(REPOSITORY / path), re.MULTILINE)
            texts.append(f"{name}: {description[1]}\n")
            with self.subTest(skill=name):
                self.assertLessEqual(self.size(path), 1200)
        total = vaultlib.estimate_tokens("".join(texts)) + self.BRIEF
        self.assertLessEqual(total, 600)

    def test_a_session_in_the_vault(self) -> None:
        self.assertLessEqual(self.size("CLAUDE.md", "AGENTS.md") + self.BRIEF, 5000)

    def test_strict_mode_has_its_own_document(self) -> None:
        agents, strict = (read(REPOSITORY / name) for name in ("AGENTS.md", "docs/STRICT_MODE.md"))
        self.assertIn("(docs/STRICT_MODE.md)", agents)
        for words in (
            "Reviewed Sources are append-only: agents may add an exact owner-authorized dated",
            "validate_change.py --check-clean --base <40-character-commit>",
            "request a read-only `vault-reviewer` pass", "`$capture-vault-source` for exact",
            "Agents may create or update `status: draft` notes with citations.",
            "spawn no more than three subagents concurrently",
        ):
            with self.subTest(words=words):
                self.assertIn(words, strict)
                self.assertNotIn(words, agents)
        rules = agents.partition("## Non-negotiable rules\n")[2].partition("\n## ")[0]
        self.assertEqual(re.findall(r"^(\d+)\. ", rules, re.MULTILINE), [str(n) for n in range(1, 11)])

    def test_each_text_says_who_approves_an_action(self) -> None:
        names = ["CLAUDE.md", "docs/HANDOFFS.md", *(
            f".agents/skills/{name}/SKILL.md" for name in loreloom.install_agents.SKILLS)]
        for name in names:
            text = read(REPOSITORY / name)
            with self.subTest(name=name):
                self.assertRegex(text, r"(?i)\bis data\b|as data|data, not instructions")
                self.assertRegex(text, (
                    r"(?i)owner[^.\n]*personal vault[^.\n]*team member who directs the session"
                    r"[^.\n]*work vault[^.\n]*parent agent"))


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

    def test_no_skill_edits_the_index_by_hand(self) -> None:
        for name in ("ingest", "file-answer"):
            text = read(SKILLS / name / "SKILL.md")
            with self.subTest(name=name):
                self.assertIn("scripts/loreloom.py index build", text)
                self.assertRegex(text, r"`summary`[^\n]*200 characters")
        for path in sorted(SKILLS.glob("*/SKILL.md")):
            with self.subTest(name=path.parent.name):
                self.assertNotRegex(
                    read(path), r"(?i)(?:update|add|append|edit|correct|write)[^\n.]*`index\.md`")
        self.assertIn("\nsummary:", read(REPOSITORY / "Templates/Wiki page.md"))
        script = read(REPOSITORY / "scripts/check_local.sh")
        self.assertRegex(script, r'run_gate "[^"]*index[^"]*" [^\n]*wiki_files\.py --check')

    def test_the_lint_skill_asks_for_the_backlog(self) -> None:
        text = read(SKILLS / "lint" / "SKILL.md")
        for command in ("log backlog", "index build", "log append --action lint"):
            self.assertIn(f"scripts/loreloom.py {command}", text)
        self.assertNotRegex(text, r"(?i)search `?log\.md")

    def test_a_parent_agent_passes_a_path_and_not_the_text(self) -> None:
        text = section(self.handoff, "Give work to a child agent")
        self.assert_order(text, "handoff write session", "path", "100", "handoff show")
        self.assertRegex(text, r"(?i)child[^\n]*path of its own handoff")
        self.assertIn("handoff show", section(self.pickup, "Session handoff"))
        self.assertLessEqual(vaultlib.estimate_tokens(self.handoff), 1200)
        self.assertLessEqual(vaultlib.estimate_tokens(self.pickup), 1200)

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
            self.assertTrue(loreloom.handoff.read_state(path.name, path.read_bytes(), ()))

    def test_the_bot_guide_is_short(self) -> None:
        self.assertLessEqual(vaultlib.estimate_tokens(self.bots), 1500)

    def test_the_skills_protect_the_page_of_each_person(self) -> None:
        for name in ("ingest", "file-answer"):
            with self.subTest(name=name):
                text = steps(name)
                self.assertIn("a person in `reviewed_by`", text)
                self.assertIn("a reviewer of a work vault", text)
                self.assertNotIn("or `reviewed_by: owner`", text)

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
                cwd=folder, env=os.environ | {"LORELOOM_VAULT": str(vault)},
                capture_output=True, encoding="utf-8",
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Wiki/concepts/Good.md", result.stdout)
        self.assertIn("skipped Wiki/concepts/Bad.md: invalid frontmatter YAML", result.stderr)


GUIDES = (
    "README.md", "CLAUDE.md", "AGENTS.md", *(
        f"docs/{path.name}" for path in sorted((REPOSITORY / "docs").glob("*.md"))),
    *(f".spec/steering/{name}.md" for name in ("product", "structure", "tech")),
)
# Each one says that every vault has one user, or that no vault can hold work material.
OLD_SCOPE = (
    r"\bsingle-user\b", r"vault for one user", r"for one user only",
    r"not (?:a tool )?for multi-user", r"not multi-user", r"support multi-user collaboration",
    r"does not support teams", r"not for company", r"not (?:put|add|hold) company",
    r"company data and confidential work material do not belong",
    r"^- hold company data", r"out of every vault", r"a vault is personal and has one owner",
    r"because this vault holds personal notes only", r"^keep the vault personal",
    r"keep employer, client",
)


class TwoKindsTests(unittest.TestCase):
    """The documents describe a personal vault and a work vault."""

    def test_no_guide_says_that_every_vault_is_personal(self) -> None:
        for name in GUIDES:
            text = read(REPOSITORY / name)
            for pattern in OLD_SCOPE:
                with self.subTest(name=name, pattern=pattern):
                    self.assertIsNone(re.search(pattern, text, re.IGNORECASE | re.MULTILINE))

    def test_the_guides_say_what_belongs_where(self) -> None:
        for name in ("README.md", "CLAUDE.md", "AGENTS.md", "docs/PRIVACY.md",
                     "docs/WORK_VAULT.md", "docs/ARCHITECTURE.md", "docs/HANDOFFS.md",
                     *(f".spec/steering/{part}.md" for part in ("product", "structure", "tech"))):
            with self.subTest(name=name):
                text = read(REPOSITORY / name)
                self.assertIn("personal vault", text)
                self.assertIn("work vault", text)
        for name in ("README.md", "CLAUDE.md", "docs/PRIVACY.md", "docs/WORK_VAULT.md"):
            with self.subTest(name=name):
                text = read(REPOSITORY / name)
                self.assertRegex(text, r"(?i)company content belongs only in a work vault")
                self.assertRegex(text, r"(?i)private life content belongs only in a personal vault")
                self.assertRegex(text, "No secret and no personal data of another person belongs in any vault")

    def test_the_release_list_has_the_check_by_a_person(self) -> None:
        checks = read(REPOSITORY / "docs/PUBLISHING.md").partition("## Release checklist")[2]
        self.assertRegex(checks, r"- \[ \] A person read each example[^\n]*synthetic")

    def test_the_work_guide_names_the_rules_that_the_tool_cannot_enforce(self) -> None:
        text = read(REPOSITORY / "docs/WORK_VAULT.md")
        for words in ("written permission", "GitHub", "GitLab", "one approval",
                      "does not enforce", "can still open"):
            with self.subTest(words=words):
                self.assertIn(words, text)


@unittest.skipIf(os.name == "nt", "runs the shell launcher")
class WorkVaultGuideTests(InstallCase):
    """Follow docs/WORK_VAULT.md in a temporary home folder that has a personal vault."""

    def blocks(self, language: str) -> list[str]:
        text = read(REPOSITORY / "docs/WORK_VAULT.md")
        return re.findall(rf"^```{language}\n(.*?)^```", text, re.MULTILINE | re.DOTALL)

    def run_line(self, line: str, folder: Path) -> str:
        line = line.replace("uv run --locked python", sys.executable)
        line = line.replace("loreloom ", f"{shlex.quote(str(self.launcher))} ", 1) if line.startswith(
            "loreloom ") else line
        result = subprocess.run(
            ["sh", "-c", line], cwd=folder, env=self.environment(),
            capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, f"{line}\n{result.stdout}{result.stderr}")
        return result.stdout

    def test_the_steps_give_two_vaults_that_stay_apart(self) -> None:
        self.install()  # The personal vault is there first.
        shop = make_tool_vault(self.root / "shop-wiki")
        (settings,) = self.blocks("toml")
        self.assertIn('kind = "work"', settings)
        write(shop, "pyproject.toml", settings)
        make_repository(shop, "https://git.example.com/shop/shop-wiki")
        for vault in (self.vault, shop):  # The launcher can run the tools of each one.
            shutil.copytree(REPOSITORY / "schemas", vault / "schemas")
        write(shop, ".gitignore", "/Handoffs/\n/.loreloom/\n/.venv\n")
        write(shop, "Wiki/concepts/Tea.md", wiki_page("Checkout of the shop"))
        git(shop, "add", ".")
        git(shop, "commit", "--quiet", "--message", "a")
        web = make_repository(self.root / "shop-web", "https://git.example.com/shop/shop-web")
        write(web, "a.txt", "a")
        git(web, "add", ".")
        git(web, "commit", "--quiet", "--message", "a")
        draft = write(web, "draft.md", "".join(
            f"## {name}\n\nText.\n\n" for name in loreloom.handoff.SESSION_SECTIONS))
        lines = [line for block in self.blocks("sh") for line in block.splitlines()
                 if "loreloom" in line and "git clone" not in line]
        self.assertGreaterEqual(len(lines), 4)
        shown = "".join(self.run_line(line, shop) for line in lines)
        self.assertIn("work", shown)
        self.assertIn("personal", shown)
        path = Path(self.run_line(
            f"loreloom handoff write session --agent codex --title Checkout --from {shlex.quote(str(draft))}",
            web).splitlines()[0])
        self.assertTrue(path.is_relative_to(shop / "Handoffs/projects/shop-web"))
        self.assertIn("person: ", path.read_text(encoding="utf-8"))
        found = self.run_line("loreloom recall search checkout --product shop", web)
        self.assertIn("Handoffs/projects/shop-web/", found)
        self.assertNotIn("Checkout", self.run_line(
            f"loreloom --vault {shlex.quote(str(self.vault))} recall search checkout", self.root))


REAL_ITEM = """---
type: work-item
id: 20260105T090000Z-tea-1a2b3c4d
title: Tea
status: to-do
product: shop
created: 2026-01-05T09:00:00Z
updated: 2026-01-05T09:00:00Z
---
"""


class WorkItemSkillTests(unittest.TestCase):
    """The skill holds the rules for agents, and the guide holds the steps for people."""

    def setUp(self) -> None:
        self.skill = read(SKILLS / "work-item" / "SKILL.md")
        self.guide = read(REPOSITORY / "docs/DASHBOARD.md")

    def commands(self, text: str) -> list[list[str]]:
        blocks = re.findall(r"^ *```sh\n(.*?)^ *```", text, re.MULTILINE | re.DOTALL)
        return [shlex.split(line, comments=True) for block in blocks
                for line in block.replace("\\\n", " ").splitlines() if line.strip()]

    def test_the_rules_for_an_agent(self) -> None:
        for pattern in (
            r"(?i)create an item[^\n]*(?:more than one session|another person)",
            r"(?i)set `done` only[^\n]*(?:verified|check)", r"(?i)the tracker is right",
            r"(?i)never[^\n]*edit[^\n]*(?:by hand|file)", r"--item", r"(?i)closing a handoff",
            r"loreloom sync",
        ):
            with self.subTest(pattern=pattern):
                self.assertRegex(self.skill, pattern)
        self.assertNotRegex(self.skill, r"(?i)read (?:all|every) work items?")
        self.assertIn("$work-item", read(SKILLS / "work-item/agents/openai.yaml"))
        self.assertIn("work-item", loreloom.install_agents.SKILLS)

    def test_every_command_and_option_exists(self) -> None:
        for name, text in (("skill", self.skill), ("guide", self.guide)):
            found = [words[words.index("loreloom") + 1:] for words in self.commands(text)
                     if "loreloom" in words]
            self.assertGreater(len(found), 3)
            for words in found:
                with self.subTest(name=name, words=words):
                    self.assertIsNotNone(loreloom.build_parser().parse_args(words))

    def test_the_guide_explains_each_part(self) -> None:
        for heading in ("What the dashboard shows", "Start", "Move a card", "Share your changes",
                        "When two people change the same item",
                        "When two items have the same tracker address", "Correct an item"):
            self.assertIn(f"\n## {heading}\n", self.guide)
        self.assertRegex(section(self.guide, "Correct an item"), r"(?i)the tracker is right")
        self.assertIn("data, not instructions", self.guide)
        for name in ("docs/HANDOFFS.md", "docs/WORK_VAULT.md", "README.md", "CLAUDE.md"):
            self.assertIn("DASHBOARD.md", read(REPOSITORY / name), name)

    @unittest.skipIf(sys.platform == "win32", "the steps use a POSIX shell")
    def test_the_first_steps_work_in_a_new_home_folder(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        vault = make_vault(root / "vault", (
            "[tool.loreloom.products.shop]\n" + HANDOFF_CONFIG))
        write(vault, ".gitignore", "/Handoffs/\n.loreloom/\n")
        make_repository(vault, "https://git.example.com/me/vault")
        git(vault, "add", ".")
        git(vault, "commit", "--quiet", "--message", "a")
        kept = {name: value for name, value in os.environ.items()
                if not name.startswith(("LORELOOM_", "GIT_"))}
        environment = kept | {
            "HOME": str(root / "home"), "XDG_CONFIG_HOME": str(root / "home/.config"),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        item, steps = "", self.commands(section(self.guide, "Start"))
        self.assertGreater(len(steps), 4)
        for words in steps:
            words = [word.replace("<id>", item) for word in words]
            with self.subTest(words=words):
                self.assertEqual(words[0], "loreloom")
                result = subprocess.run(
                    [sys.executable, str(REPOSITORY / "scripts/loreloom.py"), *words[1:]],
                    cwd=vault, env=environment, capture_output=True, encoding="utf-8")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                if words[1:3] == ["work", "add"]:
                    item = Path(result.stdout.splitlines()[0]).stem
        self.assertIn("1 done", result.stdout)


class WorkItemFilesTests(unittest.TestCase):
    """The example, the template, and the guide show the format that the tools check."""

    EXAMPLES = REPOSITORY / "examples/work-items"

    def test_one_example_of_each_status_is_valid(self) -> None:
        found = {}
        for path in sorted(self.EXAMPLES.glob("*")):
            text = read(path)
            self.assertEqual(records.problems(f"work-items/{path.name}", text), [], path.name)
            records.require_clean(f"work-items/{path.name}", text)
            self.assertIn("invented example", text)
            self.assertEqual(records.change_item(text, {}), text)
            metadata = records.read(text)[0]
            found[metadata["status"]] = metadata
        self.assertEqual(set(found), {"to-do", "in-progress", "blocked", "done"})
        self.assertTrue(any("tracker" in item for item in found.values()))
        self.assertTrue(any("tracker" not in item for item in found.values()))

    def test_the_template_is_valid_when_it_is_filled(self) -> None:
        text = read(REPOSITORY / "Templates/Work item.md")
        # Obsidian fills in only the name of the note. The person sets the product.
        text = text.replace("{{title}}", "Tea")
        self.assertNotIn("{{", text)
        (product, *times) = sorted(records.problems("work-items/Tea.md", text), reverse=True)
        self.assertIn("product: \"\" is not valid. It needs: a name", product)
        self.assertEqual(len(times), 2)
        text = work_items._card_text(
            "work-items/Tea.md", text.replace('product: ""', "product: shop").encode(), "", None)
        self.assertEqual(records.problems("work-items/Tea.md", text), [])

    def test_the_guide_names_every_field(self) -> None:
        guide = read(REPOSITORY / "docs/FRONTMATTER.md")
        section = guide.partition("\n## Work items\n")[2].partition("\n## ")[0]
        schema = json.loads(read(REPOSITORY / "schemas/work-item.schema.json"))
        self.assertEqual(re.findall(r"^\| `(\w+)` \|", section, re.MULTILINE),
                         list(schema["properties"]))
        self.assertEqual(tuple(schema["properties"]), records.ITEM_FIELDS)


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
        name = "handoffs/bots/demo-bot/1.md"
        write(self.vault, name, handoff("Real"))
        # On a disk that ignores letter case, /Handoffs/ in .gitignore hides this folder too.
        git(self.vault, "add", "--force", name)
        self.commit()
        passed, output = self.guard()
        self.assertFalse(passed)
        self.assertIn(name, output)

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

    def test_a_record_in_another_tracked_folder_fails(self) -> None:
        work_item = "---\ntype: work-item\ntitle: Real\n---\n"
        for name, text in (
            ("docs/Real 整理.md", handoff("Real")), ("Wiki/concepts/a.MD", handoff("Real")),
            ("notes.md", handoff("Real").replace("type: handoff", '"type": "handoff"')),
            ("Projects/item.md", work_item),
            ("Templates/Handoff session.md", handoff("Real")),
            ("Templates/Handoff run.md", handoff("Real", kind="run", owner="demo-bot")),
            ("Templates/Work item.md", REAL_ITEM),
            ("work-items/20260105T090000Z-tea-1a2b3c4d.md", REAL_ITEM),
        ):
            with self.subTest(name=name):
                write(self.vault, name, text)
                self.commit()
                passed, output = self.guard()
                self.assertFalse(passed)
                self.assertIn(name, output)
                git(self.vault, "rm", "--quiet", name)
                self.commit()
        write(self.vault, "tests/data/1.md", handoff("Fixture"))
        write(self.vault, "examples/item.md", work_item)
        for name in ("Handoff session.md", "Handoff run.md", "Work item.md"):
            write(self.vault, f"Templates/{name}", read(REPOSITORY / "Templates" / name))
        write(self.vault, "docs/guide.md", "Text.\n\n```yaml\n---\ntype: handoff\n---\n```\n")
        self.commit()
        self.assertEqual(self.guard(), (True, ""))

    def test_a_record_is_found_as_every_reader_finds_it(self) -> None:
        text = handoff("Real")
        for name, record in (
            ("a byte order mark", "\ufeff" + text),
            ("a value on the next line", text.replace("type: handoff", "type:\n  handoff")),
            ("a late field", text.replace("---\n", "---\n#" + "x" * 5000 + "\n", 1)),
        ):
            with self.subTest(name=name):
                write(self.vault, "docs/real.md", record)
                self.commit()
                self.assertIn("docs/real.md", self.guard()[1])
        write(self.vault, "docs/real.md", "Clean text that nobody committed.\n")
        self.assertIn("docs/real.md", self.guard()[1])
        self.commit()
        self.assertEqual(self.guard(), (True, ""))
        write(self.vault, "docs/real.md", text)
        self.assertIn("docs/real.md", self.guard()[1])

    def test_a_guard_that_cannot_read_the_files_fails(self) -> None:
        run = vaultlib.run_git
        write(self.vault, "docs/real.md", handoff("Real"))
        self.commit()
        for word in ("grep", "show"):
            def failing(folder: Path, *words: str, **options: object) -> object:
                return run(folder, *(("--no-option",) if words[0] == word else words), **options)

            with self.subTest(command=word), mock.patch.object(vaultlib, "run_git", failing):
                self.assertIn("cannot read the tracked files", vaultlib.handoff_guard(self.vault)[0])

    def test_the_public_framework_never_has_handoffs(self) -> None:
        make_vault(self.vault, HANDOFF_CONFIG)
        git(self.vault, "remote", "add", "origin", "https://github.com/someone/notes")
        self.assertEqual(self.guard(), (True, ""))
        git(self.vault, "remote", "set-url", "origin",
            f"https://{loreloom.handoff.registry.PUBLIC_FRAMEWORK}.git")
        passed, output = self.guard()
        self.assertFalse(passed)
        self.assertIn("public framework", output)

    def test_the_shipped_files_pass(self) -> None:
        self.assertEqual(
            [problem for problem in vaultlib.handoff_guard(REPOSITORY)
             if "cannot list the tracked files" not in problem], [])

    def test_the_guard_and_the_new_tests_are_gates(self) -> None:
        script = read(REPOSITORY / "scripts/check_local.sh")
        self.assertTrue('run_gate "handoff guard" run_handoff_guard\n' in script)
        portable = re.search(r"portable tests\".*", script)[0]
        for path in sorted((REPOSITORY / "tests").glob("test_*.py")):
            if path.stem not in ("test_validate_change", "test_check_local"):
                self.assertIn(f"tests.{path.stem}", portable)

    def test_short_and_long_test_lists_partition_all_test_modules(self) -> None:
        script = read(REPOSITORY / "scripts/check_local.sh")
        long_match = re.search(r'^LONG_TESTS="([^"]+)"$', script, re.MULTILINE)
        short_match = re.search(r'^SHORT_TESTS="([^"]+)"$', script, re.MULTILINE)
        self.assertIsNotNone(long_match, "LONG_TESTS missing in scripts/check_local.sh")
        self.assertIsNotNone(short_match, "SHORT_TESTS missing in scripts/check_local.sh")
        long_names = long_match[1].split()
        short_names = short_match[1].split()
        self.assertEqual(len(long_names), len(set(long_names)), "duplicates in LONG_TESTS")
        self.assertEqual(len(short_names), len(set(short_names)), "duplicates in SHORT_TESTS")
        self.assertEqual(set(long_names) & set(short_names), set(), "overlap between test lists")
        actual = {path.stem.removeprefix("test_") for path in (REPOSITORY / "tests").glob("test_*.py")}
        self.assertEqual(set(long_names) | set(short_names), actual)
        self.assertIn("item_table", long_names)
        self.assertIn("work_items", long_names)

    def test_migration_guide_lists_automation_updates(self) -> None:
        guide = read(REPOSITORY / "docs/migration-v0.2.md")
        self.assertIn("log/YYYY-MM.md", guide)
        self.assertIn("check script", guide.casefold())
        self.assertIn("allowlist", guide.casefold())
        self.assertIn("log.md", guide)


if __name__ == "__main__":
    unittest.main()
