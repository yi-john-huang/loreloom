"""The local check leaves long engine tests out only when nothing but notes changed."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.vault_fixtures import git, make_repository, write

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.name == "nt", "runs a shell script")
class ChangedToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = make_repository(Path(temporary.name) / "vault")
        (self.vault / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts/check_local.sh", self.vault / "scripts")
        for name in (
            "tests/test_a.py",
            "Wiki/concepts/Tea.md",
            "index.md",
            "log.md",
            "log/2026-12.md",
            "pyproject.toml",
        ):
            write(self.vault, name, "x\n")
        git(self.vault, "add", ".")
        git(self.vault, "commit", "--quiet", "--message", "a")

    def run_shell(self, script: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-c", f"CHECK_LOCAL_SOURCE_ONLY=1 source scripts/check_local.sh; {script}"],
            cwd=self.vault,
            capture_output=True,
            encoding="utf-8",
            env=env,
        )

    def changes_tools(self) -> bool:
        result = self.run_shell("changes_tools")
        self.assertIn(result.returncode, (0, 1), result.stderr)
        self.assertEqual(result.stderr, "")
        return result.returncode == 0

    def test_only_notes_keep_the_check_short(self) -> None:
        self.assertTrue(self.changes_tools())  # No remote default branch.
        git(self.vault, "update-ref", "refs/remotes/origin/master", "HEAD")
        self.assertFalse(self.changes_tools())
        for name in (
            "Sources/New.md",
            "Inbox/New.md",
            "Wiki/concepts/Tea.md",
            "index.md",
            "log.md",
            "log/2026-12.md",
            "log/2027-01.md",
        ):
            write(self.vault, name, "changed\n")
        self.assertFalse(self.changes_tools())
        git(self.vault, "add", ".")
        self.assertFalse(self.changes_tools())
        git(self.vault, "commit", "--quiet", "--message", "b")
        self.assertFalse(self.changes_tools())

    def test_default_branch_resolution(self) -> None:
        self.assertEqual(self.run_shell("default_branch").stdout.strip(), "")

        # origin/main resolves when origin/HEAD is absent.
        git(self.vault, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(self.run_shell("default_branch").stdout.strip(), "origin/main")
        self.assertFalse(self.changes_tools())

        # origin/HEAD wins over origin/main and origin/master.
        git(self.vault, "update-ref", "refs/remotes/origin/master", "HEAD")
        git(self.vault, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
        self.assertEqual(self.run_shell("default_branch").stdout.strip(), "origin/master")

    def test_non_month_or_unsafe_files_under_log_run_every_test(self) -> None:
        git(self.vault, "update-ref", "refs/remotes/origin/master", "HEAD")
        base = git(self.vault, "rev-parse", "HEAD")

        for name in ("log/notes.md", "log/2026-12.sh", "log/2026-12/a.md", "log/.x.md"):
            with self.subTest(name=name):
                git(self.vault, "checkout", "--quiet", "-B", "work", base)
                git(self.vault, "clean", "-fdq")
                write(self.vault, name, "x\n")
                self.assertTrue(self.changes_tools())
                git(self.vault, "add", name)
                self.assertTrue(self.changes_tools())

        with self.subTest(case="tracked-symlink"):
            git(self.vault, "checkout", "--quiet", "-B", "work", base)
            git(self.vault, "clean", "-fdq")
            (self.vault / "log/2026-12.md").unlink()
            (self.vault / "log/2026-12.md").symlink_to("../pyproject.toml")
            self.assertTrue(self.changes_tools())

        with self.subTest(case="tracked-exec"):
            git(self.vault, "checkout", "--quiet", "-B", "work", base)
            git(self.vault, "clean", "-fdq")
            month = self.vault / "log/2026-12.md"
            month.chmod(month.stat().st_mode | stat.S_IXUSR)
            self.assertTrue(self.changes_tools())

        with self.subTest(case="untracked-symlink"):
            git(self.vault, "checkout", "--quiet", "-B", "work", base)
            git(self.vault, "clean", "-fdq")
            (self.vault / "log/2027-01.md").symlink_to("../pyproject.toml")
            self.assertTrue(self.changes_tools())

        with self.subTest(case="untracked-exec"):
            git(self.vault, "checkout", "--quiet", "-B", "work", base)
            git(self.vault, "clean", "-fdq")
            month = write(self.vault, "log/2027-01.md", "echo hi\n")
            month.chmod(0o755)
            self.assertTrue(self.changes_tools())

    def test_each_other_change_and_untracked_file_runs_every_test(self) -> None:
        git(self.vault, "update-ref", "refs/remotes/origin/master", "HEAD")
        for name in (
            "tests/test_a.py",
            "pyproject.toml",
            "scripts/new.py",
            "tests/test_new.py",
            "conftest.py",
            ".agents/x.md",
            "docs/x.md",
        ):
            with self.subTest(name=name):
                write(self.vault, name, "changed\n")
                self.assertTrue(self.changes_tools())
                git(self.vault, "stash", "--quiet", "--include-untracked")
                self.assertFalse(self.changes_tools())

    def test_merge_base_is_used_instead_of_default_branch_tip(self) -> None:
        base = git(self.vault, "rev-parse", "HEAD")
        git(self.vault, "checkout", "--quiet", "-b", "master-next", base)
        write(self.vault, "scripts/tool.py", "print(1)\n")
        git(self.vault, "add", ".")
        git(self.vault, "commit", "--quiet", "--message", "tool change on master")
        git(self.vault, "update-ref", "refs/remotes/origin/master", "HEAD")

        git(self.vault, "checkout", "--quiet", "-b", "notes-only", base)
        write(self.vault, "log/2026-12.md", "appended\n")
        git(self.vault, "add", ".")
        git(self.vault, "commit", "--quiet", "--message", "note")
        self.assertFalse(self.changes_tools())

        write(self.vault, "scripts/local.py", "print(2)\n")
        git(self.vault, "add", ".")
        git(self.vault, "commit", "--quiet", "--message", "local tool")
        self.assertTrue(self.changes_tools())

        git(self.vault, "checkout", "--quiet", "--orphan", "unrelated")
        git(self.vault, "rm", "-rf", "--quiet", ".")
        (self.vault / "scripts").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "scripts/check_local.sh", self.vault / "scripts")
        write(self.vault, "Wiki/concepts/Alone.md", "x\n")
        git(self.vault, "add", ".")
        git(self.vault, "commit", "--quiet", "--message", "orphan")
        self.assertTrue(self.changes_tools())

    def test_run_tests_uses_short_list_when_note_only(self) -> None:
        git(self.vault, "update-ref", "refs/remotes/origin/master", "HEAD")
        write(self.vault, "log/2026-12.md", "note\n")
        with tempfile.TemporaryDirectory() as stub_tmp:
            stub_dir = Path(stub_tmp)
            stub = write(stub_dir, "uv", "#!/bin/sh\nprintf '%s\\n' \"$*\"\n")
            stub.chmod(0o755)
            result = self.run_shell(
                "run_tests",
                env={**os.environ, "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}"},
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        for long_name in (
            "handoff_transport",
            "isolation",
            "item_table",
            "publish",
            "random",
            "results",
            "sequences",
            "sync",
            "work_items",
        ):
            self.assertNotIn(f"tests.test_{long_name}", result.stdout.splitlines()[-1])
        self.assertIn("tests.test_wiki_files", result.stdout)
        self.assertIn("scripts/run_tests.py --jobs auto", result.stdout)

    def test_run_portability_skips_default_python_version(self) -> None:
        with tempfile.TemporaryDirectory() as stub_tmp:
            stub_dir = Path(stub_tmp)
            stub = write(
                stub_dir,
                "uv",
                "#!/bin/sh\n"
                'case "$*" in\n'
                '  *"sys.version_info"*) echo "3.13" ;;\n'
                '  *) printf "%s\\n" "$*" ;;\n'
                "esac\n",
            )
            stub.chmod(0o755)
            result = self.run_shell(
                "run_portability",
                env={**os.environ, "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}"},
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SKIP: portability py3.13", result.stdout)
        self.assertIn("portability py3.11: portable tests", result.stdout)
        self.assertIn("scripts/run_tests.py --jobs auto", result.stdout)

    def test_run_gate_prints_elapsed_seconds(self) -> None:
        ok = self.run_shell('run_gate "fast" true')
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertRegex(ok.stdout, r"PASS: fast \(\d+s\)")
        fail = self.run_shell('run_gate "bad" false; echo "failed=$failed"')
        self.assertRegex(fail.stdout, r"FAIL: bad \(\d+s\)")
        self.assertIn("failed=bad", fail.stdout)


if __name__ == "__main__":
    unittest.main()
