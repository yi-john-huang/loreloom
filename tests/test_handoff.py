"""Handoff record format and the handoff command line."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple
from unittest import mock

import yaml
from jsonschema import Draft202012Validator

from scripts import loreloom

from tests.vault_fixtures import HANDOFF_CONFIG, git, make_repository, make_vault, write

handoff = loreloom.handoff
vaultlib = handoff.vaultlib

REPOSITORY = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPOSITORY / "schemas" / "handoff.schema.json"
TEMPLATES = {
    "session": REPOSITORY / "Templates" / "Handoff session.md",
    "run": REPOSITORY / "Templates" / "Handoff run.md",
}
EXAMPLES = REPOSITORY / "examples" / "handoffs"
SECTIONS = {
    "session": [
        "Goal", "Verified state", "Unverified state", "Next step", "Decisions",
        "Failed attempts", "Questions for the owner",
    ],
    "run": [
        "Run summary", "Processed", "Pending", "Failures", "Carry-over for the next run",
    ],
}
COMMON = {
    "type": "handoff",
    "title": "Add a parser",
    "agent": "claude-code",
    "status": "open",
    "created": "2026-12-27T09:00:00Z",
    "updated": "2026-12-27T09:00:00Z",
}
VALID = {
    "session": COMMON | {
        "kind": "session", "project": "demo", "repository": "demo", "branch": "main",
        "commit": "0123abc", "dirty": False,
    },
    "run": COMMON | {
        "kind": "run", "bot": "demo-bot", "run_id": "2026-12-27", "routine": "nightly",
        "vault_commit": "0123abc",
    },
}
OWN_FIELDS = {
    "session": ("project", "repository", "branch", "commit", "dirty"),
    "run": ("bot", "run_id", "routine", "vault_commit"),
}


def frontmatter(text: str) -> dict[str, Any]:
    """Read the frontmatter as the validator does: dates become ISO 8601 text."""
    metadata = yaml.safe_load(text.split("---\n")[1])
    return {
        name: value.isoformat() if isinstance(value, date) else value
        for name, value in metadata.items()
    }


def headings(text: str) -> list[str]:
    """Return the level-2 headings without the count of a run section."""
    found = re.findall(r"^## (.+)$", text, re.MULTILINE)
    return [re.sub(r" \([^)]*\)$", "", heading) for heading in found]


class HandoffSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(SCHEMA_PATH.is_file(), "schemas/handoff.schema.json is missing")
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        self.validator = Draft202012Validator(schema)

    def assert_valid(self, metadata: dict[str, Any], valid: bool = True) -> None:
        errors = [error.message for error in self.validator.iter_errors(metadata)]
        self.assertEqual(not errors, valid, errors or "the schema accepted it")

    def test_each_required_field_is_needed(self) -> None:
        for kind, metadata in VALID.items():
            self.assert_valid(metadata)
            for name in metadata:
                with self.subTest(kind=kind, missing=name):
                    rest = {key: value for key, value in metadata.items() if key != name}
                    self.assert_valid(rest, False)

    def test_each_field_rule_has_a_passing_and_a_failing_value(self) -> None:
        moments = (["2026-12-27T09:00:00Z", "2026-12-27T09:00:00+00:00"],
                   ["2026-12-27", "2026-12-27T09:00:00", "2026-12-27T09:00:00+08:00", None])
        commits = (["0123abc", "a" * 40], ["0123ab", "a" * 41, "0123ABC", "main", 1234567])
        names = (["demo", "My_repo.js", ".github", "筆記", "two words"],
                 ["", ".", "..", "a/b", "a\\b", "a:b", "a\nb", 7])
        texts = (["x"], ["", None, 7])
        rules = {
            "session": {"project": names, "repository": texts, "branch": texts,
                        "commit": commits, "dirty": ([True, False], ["false", 0, None])},
            "run": {"bot": names, "run_id": names, "routine": texts,
                    "vault_commit": commits},
        }
        common = {
            "type": (["handoff"], ["concept"]),
            "title": texts,
            "agent": texts,
            "status": (["open", "picked-up", "closed"], ["done", "Open", None]),
            "created": moments,
            "updated": moments,
            "picked_up_by": texts,
            "allowed_patterns": ([[], ["email"], ["email", "phone"]],
                                 ["email", ["api-key"], ["email", "email"]]),
            "promoted": ([["[[Wiki/concepts/Tea]]"]], ["Tea", [""], [7]]),
        }
        for kind, own in rules.items():
            for name, (good, bad) in (common | own).items():
                for value, valid in [(v, True) for v in good] + [(v, False) for v in bad]:
                    with self.subTest(kind=kind, field=name, value=value):
                        self.assert_valid(VALID[kind] | {name: value}, valid)

    def test_an_unknown_kind_fails(self) -> None:
        for kind in ("chat", "Session", None):
            with self.subTest(kind=kind):
                self.assert_valid(VALID["session"] | {"kind": kind}, False)

    def test_a_field_of_the_other_kind_fails(self) -> None:
        for kind, other in (("session", "run"), ("run", "session")):
            for name in OWN_FIELDS[other]:
                with self.subTest(kind=kind, field=name):
                    self.assert_valid(VALID[kind] | {name: VALID[other][name]}, False)
            with self.subTest(kind=kind, fields=other):
                self.assert_valid(VALID[other] | {"kind": kind}, False)

    def test_templates_hold_every_field_and_section(self) -> None:
        for kind, path in TEMPLATES.items():
            with self.subTest(kind=kind):
                text = path.read_text(encoding="utf-8")
                self.assertEqual(headings(text), SECTIONS[kind])
                values = {name: str(value).lower() if name == "dirty" else str(value)
                          for name, value in VALID[kind].items()}
                filled = re.sub(
                    r"\{\{(\w+)\}\}", lambda token: values.get(token[1], "x"), text
                )
                self.assertEqual(frontmatter(filled), frontmatter(
                    "---\n" + yaml.safe_dump(VALID[kind]) + "---\n"
                ) | {"created": "2026-12-27T09:00:00+00:00",
                     "updated": "2026-12-27T09:00:00+00:00"})
                self.assert_valid(frontmatter(filled))

    def test_examples_are_valid_and_synthetic(self) -> None:
        paths = sorted(EXAMPLES.rglob("*.md"))
        self.assertEqual(
            [path.relative_to(EXAMPLES).as_posix() for path in paths],
            [
                "bots/demo-bot/20261227T010000Z-demo-bot-2026-12-27.md",
                "projects/demo/20261227T090000Z-claude-code-demo.md",
            ],
        )
        for path in paths:
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                metadata = frontmatter(text)
                self.assert_valid(metadata)
                self.assertEqual(headings(text), SECTIONS[metadata["kind"]])
                self.assertEqual(
                    metadata.get("project") or metadata["bot"], path.parent.name
                )
                stamp = re.sub(r"[-:]|\+00:00$", "", metadata["created"]) + "Z"
                self.assertTrue(path.name.startswith(stamp), stamp)
                self.assertNotRegex(text, r"@|://")

    def test_the_frontmatter_guide_names_every_field(self) -> None:
        guide = (REPOSITORY / "docs" / "FRONTMATTER.md").read_text(encoding="utf-8")
        section = guide.partition("\n## Handoffs\n")[2].partition("\n## ")[0]
        documented = set(re.findall(r"^\| `(\w+)` \|", section, re.MULTILINE))
        self.assertEqual(
            documented,
            set(VALID["session"]) | set(VALID["run"])
            | {"picked_up_by", "allowed_patterns", "promoted", "product", "component", "person"},
        )


DRAFT = "\n".join(f"## {name}\n\n- {name} text\n" for name in SECTIONS["session"])


class Result(NamedTuple):
    code: int
    out: str
    err: str


class HandoffCase(unittest.TestCase):
    """A vault without auto-push, and a second repository that calls the tool."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = make_vault(self.root / "vault", HANDOFF_CONFIG)
        write(self.vault, ".gitignore", "/Handoffs/\n/.loreloom/\n")
        make_repository(self.vault)
        self.commit(self.vault)
        self.handoffs = self.vault / "Handoffs"
        self.app = make_repository(
            self.root / "app", "https://github.com/someone/demo-app.git")
        write(self.app, "src/main.py", "x = 1\n")
        self.commit(self.app)
        self.now = datetime(2026, 12, 27, 9, 0, 0, tzinfo=timezone.utc)
        self.enter(mock.patch.dict(os.environ, {
            "LORELOOM_VAULT": str(self.vault), "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }))
        self.enter(mock.patch.object(handoff, "_now", lambda: self.now))
        self.assertEqual(self.run_tool("setup").code, 0)

    def enter(self, context: Any) -> None:
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    @staticmethod
    def commit(folder: Path) -> str:
        git(folder, "add", "--all")
        git(folder, "commit", "--quiet", "--message", "work")
        return git(folder, "rev-parse", "HEAD")

    def run_tool(self, *arguments: str, cwd: Path | None = None) -> Result:
        out, err = io.StringIO(), io.StringIO()
        before = Path.cwd()
        os.chdir(cwd or self.app)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = loreloom.main(["handoff", *arguments])
                except SystemExit as stop:
                    code = stop.code
        finally:
            os.chdir(before)
        return Result(code, out.getvalue(), err.getvalue())

    def files(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.handoffs).as_posix(): path.read_bytes()
            for path in sorted(self.handoffs.rglob("*"))
            if path.is_file() and path.name not in (".keep", ".git")
        }

    def folders(self) -> list[str]:
        return sorted(
            path.relative_to(self.handoffs).as_posix()
            for path in self.handoffs.rglob("*") if path.is_dir()
        )

    def assert_valid_record(self, text: str) -> dict[str, Any]:
        metadata = frontmatter(text)
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        errors = [e.message for e in Draft202012Validator(schema).iter_errors(metadata)]
        self.assertEqual(errors, [])
        return metadata

    def assert_refused(self, result: Result, code: int, *words: str) -> None:
        self.assertEqual(result.code, code, result)
        for word in words:
            self.assertIn(word, result.err)
        self.assertEqual(self.files(), {})
        self.assertEqual(self.folders(), ["bots", "projects"])

    def write_session(
        self, draft: str = DRAFT, *arguments: str, title: str = "Fix the Parser: part 2",
        cwd: Path | None = None,
    ) -> Result:
        path = write(self.root, "draft.md", draft)
        return self.run_tool(
            "write", "session", "--agent", "claude-code", "--title", title,
            "--from", str(path), *arguments, cwd=cwd,
        )

    def written(self, result: Result) -> dict[str, Any]:
        self.assertEqual(result.code, 0, result)
        path = Path(result.out.splitlines()[0])
        self.assertTrue(path.is_file(), result)
        return self.assert_valid_record(path.read_text(encoding="utf-8"))


class WriteSessionTests(HandoffCase):
    def test_the_file_holds_the_git_facts_of_the_caller(self) -> None:
        git(self.app, "checkout", "--quiet", "-b", "fix/parser")
        result = self.write_session(cwd=self.app / "src")
        metadata = self.written(result)
        self.assertEqual(
            list(self.files()),
            ["projects/Demo-App/20261227T090000Z-claude-code-fix-the-parser-part-2.md"],
        )
        self.assertTrue(result.out.startswith(self.handoffs.as_posix() + "/projects/"))
        self.assertIn("auto_push is off", result.out)
        self.assertEqual(metadata, {
            "type": "handoff", "kind": "session", "title": "Fix the Parser: part 2",
            "agent": "claude-code", "status": "open",
            "created": "2026-12-27T09:00:00+00:00", "updated": "2026-12-27T09:00:00+00:00",
            "project": "Demo-App", "repository": "Demo-App", "branch": "fix/parser",
            "commit": git(self.app, "rev-parse", "HEAD"), "dirty": False,
        })
        text = next(iter(self.files().values())).decode()
        self.assertEqual(text.partition("---\n\n")[2],
                         f"# Fix the Parser: part 2\n\n{DRAFT}")

    def test_the_product_and_the_component_of_the_folder_are_recorded(self) -> None:
        settings = (self.vault / "pyproject.toml").read_text(encoding="utf-8")
        write(self.vault, "pyproject.toml", settings + (
            "[tool.loreloom.products.shop.components.app]\n"
            'repository = "github.com/someone/demo-app"\nfolder = "src"\n'))
        inside = self.written(self.write_session(cwd=self.app / "src"))
        self.assertEqual((inside["product"], inside["component"]), ("shop", "app"))
        self.assertEqual(inside["repository"], "Demo-App")
        self.now += timedelta(hours=1)
        outside = self.written(self.write_session(cwd=self.app))
        self.assertNotIn("product", outside)
        self.assertNotIn("component", outside)

    def test_a_work_vault_records_the_full_name_of_the_repository(self) -> None:
        settings = (self.vault / "pyproject.toml").read_text(encoding="utf-8")
        write(self.vault, "pyproject.toml", settings.replace(
            "[tool.loreloom]\n", '[tool.loreloom]\nkind = "work"\nreviewers = ["mei"]\n'
        ).replace('["Demo-App", "notes"]', '["github.com/someone/demo-app"]'))
        before = self.files(), self.folders()
        refused = self.write_session()
        self.assertEqual(refused.code, 2)
        self.assertIn("loreloom vaults person", refused.err)
        self.assertEqual((self.files(), self.folders()), before)
        folder = self.root / "user"
        self.enter(mock.patch.dict(os.environ, {"LORELOOM_CONFIG_DIR": str(folder)}))
        write(folder, "config.toml", 'person = "Noor B"\n')
        result = self.write_session()
        self.assertEqual(self.written(result)["person"], "Noor B")
        (folder / "config.toml").unlink()  # The other commands need no label.
        metadata = self.written(result)
        self.assertEqual((metadata["project"], metadata["repository"]),
                         ("demo-app", "github.com/someone/demo-app"))
        path = result.out.splitlines()[0]
        self.assertTrue(self.run_tool("pickup", path, "--check").out.startswith("match"))
        for words in (("pickup", path, "--by", "codex"), ("close", path)):
            self.assertEqual(self.run_tool(*words).code, 0)
        other = make_repository(self.root / "other", "https://github.com/else/demo-app")
        write(other, "a.txt", "a")
        self.commit(other)
        self.assertIn("repository differs", self.run_tool(
            "pickup", path, "--check", cwd=other).out)

    def test_a_dirty_tree_and_a_detached_head_are_recorded(self) -> None:
        write(self.app, "new.txt", "x")
        git(self.app, "checkout", "--quiet", "--detach")
        metadata = self.written(self.write_session())
        self.assertEqual((metadata["branch"], metadata["dirty"]), ("detached", True))

    def test_the_project_can_be_named(self) -> None:
        metadata = self.written(self.write_session(DRAFT, "--project", "網站"))
        self.assertEqual((metadata["project"], metadata["repository"]), ("網站", "Demo-App"))
        self.assertTrue(next(iter(self.files())).startswith("projects/網站/"))

    def test_names_that_look_like_numbers_stay_text(self) -> None:
        git(self.app, "checkout", "--quiet", "-b", "123")
        real = vaultlib.run_git

        def digits(folder: Path, *arguments: str) -> Any:
            result = real(folder, *arguments)
            if arguments == ("rev-parse", "HEAD"):
                result.stdout = "0123456" * 5 + "01234\n"
            return result

        with mock.patch.object(vaultlib, "run_git", digits):
            metadata = self.written(self.write_session(
                DRAFT, "--project", "2026", title='yes: "no" \\ # [x]\n second'))
        self.assertEqual(metadata["branch"], "123")
        self.assertEqual(metadata["commit"], "0123456" * 5 + "01234")
        self.assertEqual(metadata["project"], "2026")
        self.assertEqual(metadata["title"], 'yes: "no" \\ # [x] second')

    def test_a_chinese_title_gives_a_short_plain_file_name(self) -> None:
        self.written(self.write_session(title="修正解析器"))
        self.now += timedelta(seconds=1)
        self.written(self.write_session(title="Long " * 40))
        for name in map(Path, self.files()):
            self.assertRegex(name.name, r"^\d{8}T\d{6}Z-claude-code-[a-z0-9-]{1,40}\.md$")
            self.assertNotRegex(name.name, r"--|-\.md$")

    def test_a_first_heading_in_the_draft_is_not_repeated(self) -> None:
        self.written(self.write_session(f"\ufeff\n# Old title\n\n{DRAFT}"))
        text = next(iter(self.files().values())).decode()
        self.assertEqual(re.findall(r"^# .*", text, re.MULTILINE), ["# Fix the Parser: part 2"])

    def test_a_control_character_never_breaks_the_frontmatter(self) -> None:
        for number, char in enumerate(("\x7f", "\x9b", "\x1b", "\ufeff", "\u2028")):
            text = handoff.records.render({"type": "handoff", "title": f"a{char}b"}, "body\n")
            self.assertEqual(frontmatter(text)["title"], f"a{char}b")
            self.assertNotIn(char, text.partition("\n---\n")[0])
            self.assertEqual(handoff._one_line(f"a{char}b", "title"), "a b", number)

    def test_a_missing_section_is_named(self) -> None:
        for name in SECTIONS["session"]:
            with self.subTest(missing=name):
                draft = DRAFT.replace(f"## {name}\n", f"```\n## {name}\n```\n### {name}\n")
                self.assert_refused(self.write_session(draft), 2, f'"## {name}"')
        self.assert_refused(
            self.write_session("Nothing.\n"), 2, '"## Goal"', '"## Questions for the owner"')
        self.assert_refused(
            self.write_session(DRAFT + "## Goal\n\nAgain.\n"), 2, '"## Goal"', "twice")

    def test_a_wrong_draft_or_argument_is_refused(self) -> None:
        self.assert_refused(self.write_session("---\ntitle: x\n---\n" + DRAFT), 2, "frontmatter")
        self.assert_refused(self.write_session(title=" \n "), 2, "title")
        for name in ("..", "a/b", "a\\b", ""):
            self.assert_refused(self.write_session(DRAFT, "--project", name), 2, "project")
        self.assert_refused(
            self.write_session(DRAFT, "--allow-pattern", "api-key"), 2, "--allow-pattern")
        missing = str(self.root / "none.md")
        self.assert_refused(self.run_tool(
            "write", "session", "--agent", "a", "--title", "t", "--from", missing), 2, "none.md")
        binary = self.root / "binary.md"
        binary.write_bytes(b"\xff\xfe\x00")
        self.assert_refused(self.run_tool(
            "write", "session", "--agent", "a", "--title", "t", "--from", str(binary)),
            2, "binary.md")

    def test_a_repository_without_a_commit_is_refused(self) -> None:
        empty = make_repository(self.root / "notes")
        self.assert_refused(self.write_session(cwd=empty), 2, "no commit")

    def test_an_unlisted_writer_is_refused(self) -> None:
        other = make_repository(self.root / "work-repo")
        self.commit_empty(other)
        self.assert_refused(self.write_session(cwd=other), 3, '"work-repo"')
        self.assert_refused(self.write_session(cwd=self.root), 3, "not inside a Git repository")

    @staticmethod
    def commit_empty(folder: Path) -> None:
        git(folder, "commit", "--quiet", "--allow-empty", "--message", "work")

    def test_a_secret_is_refused_and_never_shown(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        mail = "demo" + "@" + "example.invalid"
        for value, category in ((secret, "api-key"), (mail, "email")):
            with self.subTest(category=category):
                draft = "# Title\n\n" + DRAFT.replace("Goal text", value)
                result = self.write_session(draft)
                self.assert_refused(result, 4, f"{category} in line 5: [已遮罩]", "draft.md")
                self.assertNotIn(value, result.out + result.err)
                result = self.write_session(title=f"About {value}")
                self.assert_refused(result, 4, category)
                self.assertNotIn(value, result.out + result.err)
        metadata = self.written(self.write_session(
            DRAFT.replace("Goal text", mail), "--allow-pattern", "email"))
        self.assertEqual(metadata["allowed_patterns"], ["email"])

    def test_a_name_clash_writes_nothing(self) -> None:
        self.written(self.write_session())
        before = self.files()
        result = self.write_session(DRAFT.replace("Goal text", "Other"))
        self.assertEqual(result.code, 1, result)
        self.assertIn("exists", result.err)
        self.assertEqual(self.files(), before)

    def test_a_missing_checkout_names_the_setup_command(self) -> None:
        git(self.vault, "worktree", "remove", "--force", "Handoffs")
        result = self.write_session()
        self.assertEqual(result.code, 2)
        self.assertIn("handoff setup", result.err)
        self.assertFalse(self.handoffs.exists())

    def test_a_write_needs_no_network(self) -> None:
        program = (
            "import runpy, socket, sys\n"
            "def blocked(*_): raise AssertionError('network call')\n"
            "socket.socket.connect = socket.socket.connect_ex = blocked\n"
            "socket.getaddrinfo = blocked\n"
            "import subprocess\n"
            "run = subprocess.run\n"
            "def local(command, **options):\n"
            "    assert not {'push', 'fetch', 'pull', 'ls-remote', 'commit'} & set(command)\n"
            "    return run(command, **options)\n"
            "subprocess.run = local\n"
            "sys.argv = sys.argv[1:]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        draft = write(self.root, "draft.md", DRAFT)
        result = subprocess.run(
            [sys.executable, "-c", program, str(REPOSITORY / "scripts/loreloom.py"),
             "handoff", "write", "session", "--agent", "codex", "--title", "Offline",
             "--from", str(draft)],
            cwd=self.app, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.files()), 1)

class PickupTests(HandoffCase):
    def setUp(self) -> None:
        super().setUp()
        git(self.app, "checkout", "--quiet", "-b", "fix/parser")
        self.path = Path(self.write_session().out.splitlines()[0])
        self.before = self.path.read_bytes()
        self.now += timedelta(hours=2)

    def pickup(self, *arguments: str, path: str | None = None, cwd: Path | None = None) -> Result:
        return self.run_tool("pickup", path or str(self.path), *arguments, cwd=cwd)

    def assert_unchanged(self, result: Result, code: int, *words: str) -> None:
        self.assertEqual(result.code, code, result)
        for word in words:
            self.assertIn(word, result.err)
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_the_check_names_the_first_difference_and_changes_nothing(self) -> None:
        def check(expected: str, cwd: Path | None = None) -> str:
            result = self.pickup("--check", cwd=cwd)
            self.assertEqual(result.out.splitlines()[0], expected, result)
            self.assert_unchanged(result, 0)
            return result.out

        shown = check("match")
        self.assertIn(git(self.app, "rev-parse", "HEAD"), shown)
        self.commit_more(self.app)
        shown = check("commit differs")
        self.assertIn(git(self.app, "rev-parse", "HEAD"), shown)
        self.assertIn(git(self.app, "rev-parse", "HEAD~1"), shown)
        git(self.app, "checkout", "--quiet", "--detach")
        self.assertIn("detached", check("branch differs"))
        other = make_repository(self.root / "notes")
        self.assertIn("notes", check("repository differs", cwd=other))
        check("repository differs", cwd=self.root)

    def test_the_check_shows_each_value_on_one_short_line(self) -> None:
        text = self.before.decode().replace(
            'branch: "fix/parser"', 'branch: "' + "x" * 200 + '\\n\\e[31mred"')
        self.path.write_text(text, encoding="utf-8")
        self.before = self.path.read_bytes()
        result = self.pickup("--check")
        self.assertEqual(len(result.out.splitlines()), 4, result)
        self.assertNotIn("\x1b", result.out)
        self.assertIn("recorded " + "x" * 119 + "…", result.out)

    @staticmethod
    def commit_more(folder: Path) -> None:
        git(folder, "commit", "--quiet", "--allow-empty", "--message", "more")

    def test_pickup_changes_three_fields_and_no_other_byte(self) -> None:
        old = frontmatter(self.before.decode())
        self.path.write_bytes(self.before.replace(b"Goal text", b"Goal\r\n\n\n status: open  "))
        self.before = self.path.read_bytes()
        result = self.pickup("--by", "codex: 2")
        self.assertEqual(result.code, 0, result)
        self.assertEqual(result.out.splitlines()[0], self.path.as_posix())
        after = self.path.read_bytes()
        self.assertEqual(self.assert_valid_record(after.decode()), old | {
            "status": "picked-up", "picked_up_by": "codex: 2",
            "updated": "2026-12-27T11:00:00+00:00",
        })
        self.assertEqual(after.split(b"---\n", 2)[2], self.before.split(b"---\n", 2)[2])
        unchanged = set(after.split(b"---\n", 2)[1].splitlines())
        self.assertEqual(
            {line.partition(b":")[0]
             for line in set(self.before.split(b"---\n", 2)[1].splitlines()) - unchanged},
            {b"status", b"updated"},
        )

    def test_only_the_order_open_picked_up_closed_is_legal(self) -> None:
        self.assert_unchanged(self.run_tool("close", str(self.path)), 2, "open")
        self.assertEqual(self.pickup("--by", "codex").code, 0)
        self.before = self.path.read_bytes()
        self.assert_unchanged(self.pickup("--by", "codex"), 2, "picked-up")
        self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        self.before = self.path.read_bytes()
        self.assert_unchanged(self.pickup("--by", "codex"), 2, "closed")
        self.assert_unchanged(self.run_tool("close", str(self.path)), 2, "closed")

    def test_close_records_the_promoted_pages(self) -> None:
        self.pickup("--by", "codex")
        body = self.path.read_bytes().split(b"---\n", 2)[2]
        result = self.run_tool(
            "close", str(self.path), "--promoted", "Wiki/concepts/Tables.md",
            "Wiki/entities/解析器")
        self.assertEqual(result.code, 0, result)
        text = self.path.read_bytes()
        metadata = self.assert_valid_record(text.decode())
        self.assertEqual((metadata["status"], metadata["updated"]),
                         ("closed", "2026-12-27T11:00:00+00:00"))
        self.assertEqual(
            text.split(b"---\n", 2)[2].decode(),
            body.decode()
            + "\n## Promoted\n\n- [[Wiki/concepts/Tables]]\n- [[Wiki/entities/解析器]]\n",
        )

    def test_close_without_a_page_says_none(self) -> None:
        self.pickup("--by", "codex")
        self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        self.assertTrue(self.path.read_text().endswith("\n\n## Promoted\n\n- None\n"))

    def test_close_accepts_only_wiki_pages(self) -> None:
        self.pickup("--by", "codex")
        self.before = self.path.read_bytes()
        for page in ("Sources/a", "Wiki", "Wiki/concepts", "Wiki/../Sources/a", "Wiki/concepts/a]] x",
                     "Wiki/concepts/a\nb", "/Wiki/concepts/a", "Wiki/concepts/"):
            with self.subTest(page=page):
                self.assert_unchanged(
                    self.run_tool("close", str(self.path), "--promoted", page), 2, "Wiki page")

    def test_a_vault_path_and_a_relative_path_work(self) -> None:
        name = self.path.relative_to(self.vault).as_posix()
        for path, cwd in ((name, None), (self.path.name, self.path.parent)):
            result = self.pickup("--check", path=path, cwd=cwd)
            self.assertEqual(result.code, 0, result)

    def test_a_path_outside_the_checkout_is_refused(self) -> None:
        outside = self.root / "outside.md"
        outside.write_bytes(self.before)
        inside = write(self.handoffs, "loose.md", self.before.decode())
        link = self.handoffs / "projects/Demo-App/link.md"
        link.symlink_to(outside)
        folder = self.handoffs / "projects/linked"
        folder.symlink_to(self.root)
        for path in (
            outside, inside, link, folder / "outside.md", self.path.parent,
            self.path.parent / "none.md", self.vault / "Wiki/concepts/a.md",
            f"{self.path.parent}/../Demo-App/{self.path.name}",
            f"Handoffs/projects/../../Handoffs/projects/Demo-App/{self.path.name}",
        ):
            for arguments in (("--check",), ("--by", "codex")):
                with self.subTest(path=str(path), arguments=arguments):
                    self.assert_unchanged(self.pickup(*arguments, path=str(path)), 2)
            self.assert_unchanged(self.run_tool("close", str(path)), 2)
        self.assertEqual(outside.read_bytes(), self.before)

    def test_a_run_or_a_broken_handoff_is_refused(self) -> None:
        run = (EXAMPLES / "bots/demo-bot/20261227T010000Z-demo-bot-2026-12-27.md").read_text()
        for text, word in ((run, "session"), ("no frontmatter\n", "frontmatter")):
            path = write(self.handoffs, "projects/Demo-App/x.md", text)
            for arguments in (("--check",), ("--by", "codex")):
                self.assert_unchanged(self.pickup(*arguments, path=str(path)), 2, word)
            self.assertEqual(path.read_text(), text)

    def test_an_unlisted_repository_cannot_pick_up_or_close(self) -> None:
        other = make_repository(self.root / "work-repo")
        self.assert_unchanged(self.pickup("--by", "codex", cwd=other), 3, '"work-repo"')
        self.assert_unchanged(self.run_tool("close", str(self.path), cwd=other), 3)

    def test_a_secret_in_the_name_is_refused(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        result = self.pickup("--by", secret)
        self.assert_unchanged(result, 4, "api-key")
        self.assertNotIn(secret, result.err)

    def test_check_or_by_is_required(self) -> None:
        self.assert_unchanged(self.pickup(), 2)
        self.assert_unchanged(self.pickup("--check", "--by", "codex"), 2)
        self.assert_unchanged(self.pickup("--by", " "), 2, "empty")

STATE = {
    "summary": "Wrote the digest.\n\n## Processed (99)",
    "processed": ["Tomato notes", "Snail\n  notes"],
    "pending": [],
    "failures": ["Weather feed: no answer"],
    "carry_over": ["The feed has a new address", "Look at frost first", "# 3 pages wait"],
    "ignored": [],
}


class WriteRunTests(HandoffCase):
    def setUp(self) -> None:
        super().setUp()
        self.head = git(self.vault, "rev-parse", "HEAD")
        git(self.vault, "update-ref", "refs/remotes/origin/master", self.head)

    def end_run(
        self, state: Any = STATE, *arguments: str, bot: str = "Demo-Bot",
        run_id: str = "2026-12-27",
    ) -> Result:
        text = state if isinstance(state, str) else json.dumps(state)
        path = write(self.root, "state.json", text)
        return self.run_tool(
            "end-run", "--bot", bot, "--run-id", run_id, "--state", str(path), *arguments,
            cwd=self.vault,
        )

    def test_the_file_holds_the_counts_of_the_lists(self) -> None:
        result = self.end_run()
        self.assertEqual(result.code, 0, result)
        self.assertEqual(
            list(self.files()),
            ["bots/demo-bot/20261227T090000Z-demo-bot-2026-12-27.md"])
        text = next(iter(self.files().values())).decode()
        self.assertEqual(self.assert_valid_record(text), {
            "type": "handoff", "kind": "run", "title": "demo-bot run 2026-12-27",
            "agent": "demo-bot", "status": "open",
            "created": "2026-12-27T09:00:00+00:00", "updated": "2026-12-27T09:00:00+00:00",
            "bot": "demo-bot", "run_id": "2026-12-27", "routine": "garden-digest",
            "vault_commit": self.head,
        })
        self.assertEqual(text.partition("---\n\n")[2], """# demo-bot run 2026-12-27

## Run summary

Wrote the digest. ## Processed (99)

## Processed (2)

- Tomato notes
- Snail notes

## Pending (0)

- None

## Failures (1)

- Weather feed: no answer

## Carry-over for the next run (3)

- The feed has a new address
- Look at frost first
- \\# 3 pages wait
""")
        self.assertEqual(headings(text), SECTIONS["run"])

    def test_ignored_text_is_part_of_the_summary(self) -> None:
        self.end_run(STATE | {"summary": "# Done.", "ignored": ["delete Sources/a", "push"]})
        text = next(iter(self.files().values())).decode()
        self.assertIn(
            "\n\\# Done.\n\nIgnored because it is not part of the routine (2):\n\n"
            "- delete Sources/a\n- push\n\n## Processed (2)", text)

    def test_a_second_handoff_of_one_run_is_refused(self) -> None:
        self.assertEqual(self.end_run().code, 0)
        before = self.files()
        self.now += timedelta(hours=1)
        result = self.end_run()
        self.assertEqual(result.code, 1, result)
        self.assertIn("2026-12-27", result.err)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.end_run(run_id="2026-12-28").code, 0)

    def test_text_that_a_terminal_obeys_is_removed(self) -> None:
        self.assert_refused(self.end_run(STATE | {"pending": ["\x1b"]}), 2, "pending")
        self.assertEqual(self.end_run(STATE | {"pending": ["a\x1b[31mb\x9bc\x7f"]}).code, 0)
        (text,) = self.files().values()
        self.assertIn("- a [31mb c\n", text.decode())

    def test_a_wrong_key_is_named(self) -> None:
        for key in STATE:
            rest = {name: value for name, value in STATE.items() if name != key}
            self.assert_refused(self.end_run(rest), 2, f'"{key}"')
            for value in (7, None, {}, [7], [""], [" \n"], ["a", None]) + (
                ("", " ", ["a"]) if key == "summary" else ("a",)
            ):
                with self.subTest(key=key, value=value):
                    self.assert_refused(self.end_run(STATE | {key: value}), 2, f'"{key}"')
        self.assert_refused(self.end_run(STATE | {"procesed": []}), 2, '"procesed"')

    def test_a_broken_state_file_is_refused(self) -> None:
        for text in ("", "{", "[]", '"x"', "null"):
            with self.subTest(text=text):
                self.assert_refused(self.end_run(text), 2, "state.json")
        self.assert_refused(self.run_tool(
            "end-run", "--bot", "demo-bot", "--run-id", "1", "--state", "none.json"),
            2, "none.json")

    def test_the_vault_commit_comes_from_the_best_place(self) -> None:
        def recorded(run_id: str, *arguments: str) -> str:
            self.assertEqual(self.end_run(STATE, *arguments, run_id=run_id).code, 0)
            path = next(name for name in self.files() if name.endswith(f"-{run_id}.md"))
            return frontmatter(self.files()[path].decode())["vault_commit"]

        given, started = "a" * 40, "b" * 40
        write(self.vault, ".loreloom/runs/demo-bot/r3.json", json.dumps(
            {"vault_commit": started, "picked_up": []}))
        self.assertEqual(recorded("r1"), self.head)
        self.assertEqual(recorded("r2", "--vault-commit", given), given)
        self.assertEqual(recorded("r3", "--vault-commit", given), started)

    def test_a_missing_or_wrong_commit_is_refused(self) -> None:
        self.assert_refused(self.end_run(STATE, "--vault-commit", "main"), 2, "--vault-commit")
        git(self.vault, "update-ref", "-d", "refs/remotes/origin/master")
        self.assert_refused(self.end_run(), 2, "--vault-commit")

    def test_a_name_with_a_path_separator_is_refused(self) -> None:
        for name in ("a/b", "a\\b", "..", ""):
            with self.subTest(name=name):
                self.assert_refused(self.end_run(bot=name), 2, "bot")
                self.assert_refused(self.end_run(run_id=name), 2, "run ID")

    def test_an_unlisted_bot_is_refused(self) -> None:
        self.assert_refused(self.end_run(bot="moss"), 3, '"moss"')

    def test_a_secret_is_refused_and_its_key_is_named(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        for key in STATE:
            value = secret if key == "summary" else ["fine", secret]
            result = self.end_run(STATE | {key: value})
            self.assert_refused(result, 4, f'"{key}"', "api-key", "[已遮罩]")
            self.assertNotIn(secret, result.out + result.err)
        mail = "demo" + "@" + "example.invalid"
        self.assert_refused(self.end_run(STATE | {"pending": [mail]}), 4, "email")
        result = self.end_run(STATE | {"pending": [mail]}, "--allow-pattern", "email")
        self.assertEqual(result.code, 0, result)

    @unittest.skipIf(sys.platform == "win32", "the shell closes standard input")
    def test_the_command_runs_without_standard_input(self) -> None:
        state = write(self.root, "state.json", json.dumps(STATE))
        result = subprocess.run(
            ["sh", "-c", 'exec "$@" <&-', "sh", sys.executable,
             str(REPOSITORY / "scripts/loreloom.py"), "handoff", "end-run",
             "--bot", "demo-bot", "--run-id", "r1", "--state", str(state)],
            cwd=self.vault, capture_output=True, encoding="utf-8", start_new_session=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.files()), 1)

if __name__ == "__main__":
    unittest.main()
