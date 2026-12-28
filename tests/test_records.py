"""One module reads, checks, changes, and shows handoff records."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import records, validate_vault

from tests.vault_fixtures import (
    HANDOFF_CONFIG, git, handoff, make_repository, make_vault, write,
)

REPOSITORY = Path(__file__).resolve().parents[1]
SESSION = "projects/demo/1.md"
RUN = "bots/demo-bot/1.md"
SECRET = "gh" + "p_" + "Ab3" * 12
MAIL = "demo" + "@" + "example.invalid"


def run_handoff(**options: str) -> str:
    return handoff("Run", kind="run", owner="demo-bot", **options)


class ProblemTests(unittest.TestCase):
    def test_a_good_record_has_no_problem(self) -> None:
        self.assertEqual(records.problems(SESSION, handoff("Good")), [])
        self.assertEqual(records.problems(RUN, run_handoff()), [])
        self.assertEqual(records.problems(SESSION, "\ufeff" + handoff("With a mark")), [])
        self.assertEqual(
            records.problems(SESSION, handoff("Lines").replace("\n", "\r\n").encode()), [])

    def test_the_validator_reports_the_same_problems(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        vault = make_vault(Path(temporary.name).resolve() / "vault")
        write(vault, "schemas/handoff.schema.json",
              (REPOSITORY / "schemas/handoff.schema.json").read_text(encoding="utf-8"))
        good = handoff("Good")
        cases = {
            SESSION: good.replace("status: open", "status: done").encode(),
            "projects/demo/2.md": good.replace("agent: ", "old: ").encode(),
            "projects/demo/3.md": b"no frontmatter\n",
            "projects/demo/4.md": b"---\ntype: handoff\n\xff\n---\n",
            "projects/demo/5.md": b"---\ntype: [\n---\n",
            "projects/demo/6.md": run_handoff().encode(),
            "projects/other/7.md": good.encode(),
            "projects/demo/8.md": good.replace("type: ", "bot: x\ntype: ", 1).encode(),
            "projects/loose.md": good.encode(),
            "projects/demo/deep/9.md": good.encode(),
            "projects/demo/10.md": good.encode(),
            RUN: run_handoff().replace("run_id: ", "old: ").encode(),
            "bots/demo-bot/2.md": run_handoff(created="2026-13-45T99:00:00Z").encode(),
        }
        for name, data in cases.items():
            path = vault / "Handoffs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        with mock.patch.object(validate_vault, "ROOT", vault):
            errors = validate_vault.handoff_errors()
        expected = [
            f"Handoffs/{name}: {problem}" for name, data in cases.items()
            for problem in records.problems(name, data)
        ]
        self.assertEqual(sorted(errors), sorted(expected))
        self.assertEqual(len({error.split(": ")[0] for error in errors}), len(cases) - 1)

    def test_a_problem_names_the_field_and_the_rule(self) -> None:
        (problem,) = records.problems(
            SESSION, handoff("Bad").replace("commit: 0123abc", "commit: main"))
        self.assertTrue(problem.startswith("commit: "), problem)

    def test_a_value_that_contains_itself_is_a_problem_and_no_crash(self) -> None:
        text = handoff("T").replace("status: open", "status: open\nextra: &tag [*tag]")
        self.assertIn("contains itself", " ".join(records.problems(SESSION, text)))

    def test_a_field_that_is_there_two_times_is_a_problem(self) -> None:
        text = handoff("T").replace("status: open", "status: open\nstatus: closed")
        for data in (text, text.encode(), "\ufeff" + text, text.replace("\n", "\r\n")):
            self.assertEqual(
                records.problems(SESSION, data),
                ["status: this field is there more than one time"])
        with self.assertRaises(records.vaultlib.ToolError):
            records.change(text, {"status": "closed"})

    def test_only_a_record_or_a_keep_file_belongs_in_the_branch(self) -> None:
        for name, kind in (
            (SESSION, "record"), (RUN, "record"), ("projects/.keep", "keep"),
            ("bots/.keep", "keep"), ("projects/demo/.keep", None), ("README.md", None),
            ("projects/demo/image.png", None), ("projects/loose.md", None),
            ("projects/demo/deep/1.md", None), ("Wiki/demo/1.md", None),
        ):
            with self.subTest(name=name):
                self.assertEqual(records.kind(name), kind)


class ScreenTests(unittest.TestCase):
    def test_every_field_and_the_body_are_read(self) -> None:
        fields = [line.partition(":")[0] for line in handoff("T").splitlines()[1:13]]
        self.assertIn("commit", fields)
        for field in fields:
            for value in (SECRET, MAIL):
                with self.subTest(field=field, value=value[:3]):
                    text = handoff("T").replace(f"\n{field}: ", f"\n{field}: {value} ", 1)
                    with self.assertRaises(records.vaultlib.ToolError) as caught:
                        records.require_clean(SESSION, text)
                    message = str(caught.exception)
                    self.assertEqual(caught.exception.code, 4)
                    line = text.splitlines().index(
                        next(item for item in text.splitlines() if value in item)) + 1
                    self.assertIn(f"in line {line}", message)
                    self.assertIn(SESSION, message)
                    self.assertIn("[已遮罩]", message)
                    self.assertNotIn(value, message)
        with self.assertRaises(records.vaultlib.ToolError):
            records.require_clean(SESSION, handoff("T", body=f"## Goal\n\n{SECRET}\n"))

    def test_a_handoff_can_allow_personal_data_and_never_a_secret(self) -> None:
        text = handoff("T", extra="allowed_patterns: [email]\n", body=f"{MAIL}\n")
        records.require_clean(SESSION, text)
        with self.assertRaises(records.vaultlib.ToolError):
            records.require_clean(SESSION, text.replace("[email]", "[phone]"))
        with self.assertRaises(records.vaultlib.ToolError):
            records.require_clean(
                SESSION, text.replace("[email]", "[email, api-key]") + SECRET)


class ChangeTests(unittest.TestCase):
    UPDATES = {"status": "picked-up", "updated": "2026-12-28T09:00:00Z", "picked_up_by": "a: b"}

    def test_every_other_byte_stays(self) -> None:
        for end in ("\n", "\r\n"):
            with self.subTest(end=end):
                text = handoff("T", body="a  \n\n\nstatus: open \n").replace("\n", end)
                new = records.change(text, self.UPDATES)
                self.assertEqual(
                    new, text.replace("status: open", "status: picked-up", 1).replace(
                        "updated: 2026-12-01T10:00:00Z", "updated: 2026-12-28T09:00:00Z"
                    ).replace(f"dirty: false{end}", f'dirty: false{end}picked_up_by: "a: b"{end}'))
                self.assertEqual(records.read(new)[0]["picked_up_by"], "a: b")

    def test_text_is_added_at_the_end(self) -> None:
        self.assertTrue(records.change("---\na: 1\n---\nx", {"a": "2"}, "y\n").endswith("\nx\ny\n"))

    def test_a_comment_after_a_quoted_name_stays(self) -> None:
        text = handoff("T").replace("status: open", '"status" : open  # by hand')
        self.assertIn("\nstatus: closed  # by hand\n", records.change(text, {"status": "closed"}))

    def test_frontmatter_that_cannot_be_changed_safely_is_refused(self) -> None:
        text = handoff("T").replace("status: open", "status: >\n  open")
        for wrong in (text, "no frontmatter\n", handoff("T").replace("status:", "\rstatus:")):
            with self.assertRaisesRegex(records.vaultlib.ToolError, "frontmatter"):
                records.change(wrong, self.UPDATES)


class ShownTests(unittest.TestCase):
    def test_a_value_is_one_safe_line(self) -> None:
        self.assertEqual(records.shown("a\n\x1b[31mb\u202e\tc"), "a [31mb c")
        self.assertEqual(records.shown(None), "-")
        self.assertEqual(records.shown(7), "7")
        self.assertEqual(records.shown("題" * 120), "題" * 120)
        self.assertEqual(records.shown("x" * 121), "x" * 119 + "…")
        self.assertEqual(records.shown("x" * 50, limit=10), "x" * 9 + "…")


class ImportTests(unittest.TestCase):
    def test_a_read_command_does_not_import_the_schema_package(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        vault = make_vault(root / "vault", HANDOFF_CONFIG)
        write(vault, ".gitignore", "/Handoffs/\n")
        make_repository(vault)
        git(vault, "worktree", "add", "--quiet", "--orphan", "-b", "handoffs", "Handoffs")
        write(vault, f"Handoffs/{SESSION}", handoff("T"))
        for arguments in (
            ["handoff", "pickup", f"Handoffs/{SESSION}", "--check"],
            ["recall", "search", "goal"],
        ):
            with self.subTest(arguments=arguments):
                result = subprocess.run(
                    [sys.executable, "-c",
                     "import sys\n"
                     f"sys.path.insert(0, {str(REPOSITORY / 'scripts')!r})\n"
                     "import loreloom\n"
                     f"code = loreloom.main({arguments!r})\n"
                     "sys.exit(9 if 'jsonschema' in sys.modules else code)\n"],
                    cwd=vault, capture_output=True, encoding="utf-8",
                    env=os.environ | {"LORELOOM_CONFIG_DIR": str(root / "config")},
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
