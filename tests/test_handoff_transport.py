"""The handoffs checkout, its branch, and its pushes, in throwaway repositories."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scripts import vaultlib

from tests.vault_fixtures import HANDOFF_CONFIG, git, make_vault, write

REPOSITORY = Path(__file__).resolve().parents[1]
TOOL = REPOSITORY / "scripts" / "loreloom.py"
PRIVATE_ADDRESS = "git" + "@" + "github.com:owner/vault.git"

# Records each call. It can also act like an old git without `worktree add --orphan`.
GIT_WRAPPER = """#!{python}
import json, os, sys
with open(os.environ["GIT_CALLS"], "a", encoding="utf-8") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("GIT_REJECTS_PUSH") and "push" in sys.argv:
    sys.exit("! [rejected] handoffs -> handoffs (fetch first)")
if os.environ.get("GIT_IS_OLD") and "worktree" in sys.argv and "--orphan" in sys.argv:
    sys.exit("error: unknown option `orphan'")
os.execv({git!r}, ["git", *sys.argv[1:]])
"""

# Serves git@github.com:<path> from a local folder, so that a test can use the
# address of a private repository without a network.
SSH_COMMAND = """#!/bin/sh
for last; do :; done
cd "$TEST_REMOTES" && eval "git ${last#git-}"
"""


class TransportCase(unittest.TestCase):
    """One vault with a local bare remote. `clone` adds another computer."""

    auto_push = False

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.remote = self.root / "owner" / "vault.git"
        self.remote.mkdir(parents=True)
        git(self.remote, "init", "--quiet", "--bare", "--initial-branch=master")
        self.calls = self.root / "git-calls"
        self.environment = {
            name: value for name, value in os.environ.items()
            if not name.startswith(("GIT_", "LORELOOM_"))
        } | {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "tests@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "tests@example.invalid",
            "LORELOOM_CONFIG_DIR": str(self.root / "config"),
        }
        self.vault = self.root / "vault"
        config = HANDOFF_CONFIG
        if self.auto_push:
            config = config.replace("auto_push = false", "auto_push = true").replace(
                'private_remote = ""', 'private_remote = "Owner/vault"')
        make_vault(self.vault, config)
        write(self.vault, ".gitignore", "/Handoffs/\n/.loreloom/\n")
        git(self.vault, "init", "--quiet", "--initial-branch=master")
        git(self.vault, "remote", "add", "origin", str(self.remote))
        git(self.vault, "add", "--all")
        git(self.vault, "commit", "--quiet", "--message", "start")
        git(self.vault, "push", "--quiet", "origin", "master")
        self.handoffs = self.vault / "Handoffs"
        if self.auto_push:
            ssh = write(self.root / "bin", "test-ssh", SSH_COMMAND)
            ssh.chmod(0o755)
            self.environment |= {
                "GIT_SSH_COMMAND": str(ssh), "GIT_SSH_VARIANT": "ssh",
                "TEST_REMOTES": str(self.root),
            }
            git(self.vault, "remote", "set-url", "origin", PRIVATE_ADDRESS)

    def clone(self, name: str) -> Path:
        folder = self.root / name
        git(self.root, "clone", "--quiet", str(self.remote), str(folder))
        if self.auto_push:
            git(folder, "remote", "set-url", "origin", PRIVATE_ADDRESS)
        return folder

    def record_git_calls(self, old: bool = False) -> None:
        """Put a recording git first on PATH."""
        real = subprocess.run(
            [sys.executable, "-c", "import shutil; print(shutil.which('git'))"],
            check=True, capture_output=True, encoding="utf-8",
        ).stdout.strip()
        tools = self.root / "bin"
        wrapper = write(tools, "git", GIT_WRAPPER.format(python=sys.executable, git=real))
        wrapper.chmod(0o755)
        self.environment["PATH"] = f"{tools}{os.pathsep}{self.environment['PATH']}"
        self.environment["GIT_CALLS"] = str(self.calls)
        if old:
            self.environment["GIT_IS_OLD"] = "1"

    def tool(self, *arguments: str, vault: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(TOOL), "handoff", *arguments],
            cwd=vault or self.vault, env=self.environment, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8",
        )

    def assert_exit(self, result: subprocess.CompletedProcess[str], code: int) -> str:
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout + result.stderr

    def assert_checkout(self, vault: Path | None = None) -> None:
        vault = vault or self.vault
        folder = vault / "Handoffs"
        self.assertEqual(git(folder, "rev-parse", "--show-toplevel"), folder.as_posix())
        self.assertEqual(git(folder, "symbolic-ref", "--short", "HEAD"), "handoffs")
        self.assertTrue((folder / "projects").is_dir())
        self.assertTrue((folder / "bots").is_dir())
        self.assertEqual(git(vault, "status", "--porcelain"), "")
        self.assertEqual(git(vault, "ls-files", "Handoffs"), "")

    def session_writer(self) -> tuple[Path, Path]:
        """Make a listed repository and a session draft."""
        app = self.root / "notes"
        write(app, "a.txt", "a\n")
        for command in (("init", "--quiet"), ("add", "."), ("commit", "--quiet", "-m", "a")):
            git(app, *command)
        return app, write(self.root, "draft.md", "".join(
            f"## {name}\n\nText.\n\n" for name in (
                "Goal", "Verified state", "Unverified state", "Next step", "Decisions",
                "Failed attempts", "Questions for the owner")))

    @staticmethod
    def snapshot(folder: Path) -> dict[str, tuple[int, bytes]]:
        return {
            path.relative_to(folder).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
            for path in sorted(folder.rglob("*")) if path.is_file()
        }

    def push_handoffs_branch(self) -> None:
        """Make the branch on the remote, as another computer would."""
        other = self.clone("first-computer")
        git(other, "checkout", "--quiet", "--orphan", "handoffs")
        git(other, "rm", "-r", "--quiet", "--force", ".")
        write(other, "projects/notes/old.md", "old\n")
        write(other, "bots/.keep", "")
        git(other, "add", "--all")
        git(other, "commit", "--quiet", "--message", "handoff")
        git(other, "push", "--quiet", "origin", "handoffs")


class SetupTests(TransportCase):
    def test_setup_creates_the_branch_when_it_is_absent(self) -> None:
        output = self.assert_exit(self.tool("setup"), 0)
        self.assertIn("Handoffs", output)
        self.assert_checkout()
        self.assertFalse((self.handoffs / "pyproject.toml").exists())
        self.assertFalse((self.handoffs / "Wiki").exists())

    def test_setup_uses_the_remote_branch(self) -> None:
        self.push_handoffs_branch()
        self.assert_exit(self.tool("setup"), 0)
        self.assert_checkout()
        self.assertEqual((self.handoffs / "projects/notes/old.md").read_text(), "old\n")
        self.assertEqual(
            git(self.handoffs, "rev-parse", "HEAD"), git(self.remote, "rev-parse", "handoffs")
        )

    def test_setup_uses_a_local_branch_again(self) -> None:
        self.push_handoffs_branch()
        self.assert_exit(self.tool("setup"), 0)
        head = git(self.handoffs, "rev-parse", "HEAD")
        git(self.vault, "worktree", "remove", "Handoffs")
        self.assert_exit(self.tool("setup"), 0)
        self.assertEqual(git(self.handoffs, "rev-parse", "HEAD"), head)

    def test_setup_repairs_a_checkout_that_someone_deleted(self) -> None:
        self.push_handoffs_branch()
        self.assert_exit(self.tool("setup"), 0)
        self.handoffs.rename(self.root / "moved-away")
        self.assert_exit(self.tool("setup"), 0)
        self.assert_checkout()

    def test_setup_keeps_a_checkout_with_the_same_name_in_another_place(self) -> None:
        other = self.root / "elsewhere" / "Handoffs"
        git(self.vault, "worktree", "add", "--quiet", "-b", "draft", str(other))
        self.assert_exit(self.tool("setup"), 0)
        self.assertTrue((other / "pyproject.toml").is_file())
        self.assert_checkout()

    def test_a_second_run_changes_nothing(self) -> None:
        self.assert_exit(self.tool("setup"), 0)
        before = self.snapshot(self.handoffs)
        self.assert_exit(self.tool("setup"), 0)
        self.assertEqual(self.snapshot(self.handoffs), before)
        self.assert_checkout()

    def test_a_foreign_folder_is_refused_and_unchanged(self) -> None:
        def plain() -> None:
            write(self.vault, "Handoffs/mine.md", "mine\n")

        def other_repository() -> None:
            write(self.vault, "Handoffs/mine.md", "mine\n")
            git(self.handoffs, "init", "--quiet", "--initial-branch=handoffs")

        def other_branch() -> None:
            git(self.vault, "worktree", "add", "--quiet", "-b", "draft", "Handoffs")

        for make in (plain, other_repository, other_branch):
            with self.subTest(make=make.__name__):
                make()
                before = self.snapshot(self.handoffs)
                output = self.assert_exit(self.tool("setup"), 2)
                self.assertIn(self.handoffs.as_posix(), output)
                self.assertEqual(self.snapshot(self.handoffs), before)
                self.handoffs.rename(self.root / f"old-{make.__name__}")

    def test_a_vault_that_does_not_ignore_the_folder_is_refused(self) -> None:
        write(self.vault, ".gitignore", "/.loreloom/\n")
        output = self.assert_exit(self.tool("setup"), 2)
        self.assertIn("/Handoffs/", output)
        self.assertIn(".gitignore", output)
        self.assertFalse(self.handoffs.exists())

    def test_disabled_handoffs_refuse_setup(self) -> None:
        path = self.vault / "pyproject.toml"
        path.write_text(path.read_text().replace("enabled = true", "enabled = false"))
        self.assertIn("disabled", self.assert_exit(self.tool("setup"), 3))
        self.assertFalse(self.handoffs.exists())
        self.assertEqual(git(self.vault, "branch", "--list", "handoffs"), "")

    def test_the_checkout_survives_clean_and_a_branch_switch(self) -> None:
        self.assert_exit(self.tool("setup"), 0)
        note = write(self.vault, "Handoffs/projects/notes/new.md", "new\n")
        git(self.vault, "clean", "-fdx", "--quiet")
        git(self.vault, "checkout", "--quiet", "-b", "other")
        git(self.vault, "checkout", "--quiet", "master")
        self.assertEqual(note.read_text(), "new\n")
        self.assert_checkout()

    def test_setup_works_offline(self) -> None:
        self.remote.rename(self.root / "offline.git")
        output = self.assert_exit(self.tool("setup"), 0)
        self.assertIn("could not reach", output)
        self.assert_checkout()

    def test_setup_works_without_a_remote(self) -> None:
        git(self.vault, "remote", "remove", "origin")
        self.assertNotIn("could not", self.assert_exit(self.tool("setup"), 0))
        self.assert_checkout()

    @unittest.skipIf(sys.platform == "win32", "the wrapper needs a POSIX shebang")
    def test_setup_works_with_an_old_git(self) -> None:
        self.record_git_calls(old=True)
        self.assert_exit(self.tool("setup"), 0)
        self.assert_checkout()
        self.assertIn("--orphan", self.calls.read_text())
        self.assertEqual(
            sorted(path.name for path in self.handoffs.iterdir()), [".git", "bots", "projects"]
        )

    def test_a_credential_in_the_remote_is_never_printed(self) -> None:
        secret = "to" + "ken123"
        git(self.vault, "remote", "set-url", "origin", f"file://demo:{secret}@/none.git")
        self.assertNotIn(secret, self.assert_exit(self.tool("setup"), 0))

    def test_the_framework_ignores_the_checkout(self) -> None:
        self.assertTrue(
            git(REPOSITORY, "check-ignore", "Handoffs/projects/demo/x.md"), "not ignored"
        )


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class PushGuardTests(TransportCase):
    auto_push = True

    def setUp(self) -> None:
        super().setUp()
        self.assert_exit(self.tool("setup"), 0)

    def push(self, *paths: str, vault: Path | None = None, message: str = "handoff") -> str:
        vault = vault or self.vault
        with mock.patch.dict(os.environ, self.environment, clear=True):
            settings = vaultlib.handoff_settings(vault)
            return vaultlib.commit_and_push(
                settings, [vault / "Handoffs" / path for path in paths], message
            )

    def assert_push_fails(self, code: int, *paths: str, vault: Path | None = None) -> str:
        with self.assertRaises(vaultlib.ToolError) as caught:
            self.push(*paths, vault=vault)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return str(caught.exception)

    def state(self, vault: Path | None = None) -> tuple[str, str, str]:
        """The commit, the index, and the remote branch."""
        folder = (vault or self.vault) / "Handoffs"
        return (
            git(folder, "rev-parse", "HEAD"),
            git(folder, "ls-files", "--stage"),
            git(self.remote, "rev-parse", "handoffs"),
        )

    def remote_files(self) -> list[str]:
        return git(self.remote, "ls-tree", "-r", "--name-only", "handoffs").splitlines()

    def note(self, path: str, text: str = "text\n", vault: Path | None = None) -> str:
        write((vault or self.vault) / "Handoffs", path, text)
        return path

    def git_calls(self) -> list[list[str]]:
        lines = self.calls.read_text(encoding="utf-8").splitlines()
        return [call[2:] if call[:1] == ["-C"] else call for call in map(json.loads, lines)]

    def second_computer(self) -> Path:
        other = self.clone("second")
        self.assert_exit(self.tool("setup", vault=other), 0)
        return other

    def test_setup_pushes_the_new_branch(self) -> None:
        self.assertEqual(self.remote_files(), ["bots/.keep", "projects/.keep"])
        self.assertEqual(git(self.remote, "rev-list", "--count", "handoffs"), "1")
        before = self.state()
        self.assert_exit(self.tool("setup"), 0)
        self.assertEqual(self.state(), before)

    def test_only_the_given_file_is_pushed(self) -> None:
        self.note("projects/notes/other.md")
        self.assertIn("pushed", self.push(self.note("projects/notes/a b 筆記.md")))
        shown = git(self.handoffs, "-c", "core.quotePath=false", "show", "--name-only",
                    "--format=%s", "HEAD")
        self.assertEqual(shown.splitlines(), ["handoff", "", "projects/notes/a b 筆記.md"])
        self.assertEqual(self.state()[0], self.state()[2])
        self.assertEqual(git(self.remote, "rev-parse", "master"),
                         git(self.vault, "rev-parse", "HEAD"))

    def test_no_git_change_runs_when_auto_push_is_off(self) -> None:
        config = self.vault / "pyproject.toml"
        config.write_text(config.read_text().replace("auto_push = true", "auto_push = false"))
        before = self.state()
        self.record_git_calls()
        self.assertIn("auto_push is off", self.push(self.note("projects/notes/a.md")))
        self.assert_exit(self.tool("setup"), 0)
        self.assertEqual(self.state(), before)
        self.assertTrue(self.calls.exists())
        for call in self.git_calls():
            self.assertFalse({"add", "commit", "push"} & set(call), call)

    def test_a_wrong_branch_is_refused(self) -> None:
        git(self.handoffs, "checkout", "--quiet", "-b", "draft")
        before = self.state()
        message = self.assert_push_fails(5, self.note("projects/notes/a.md"))
        self.assertIn("draft", message)
        self.assertEqual(self.state(), before)

    def test_a_path_outside_the_two_folders_is_refused(self) -> None:
        self.note("README.md")
        self.note("other/a.md")
        self.note("projects/notes/a.md")
        (self.handoffs / "projects/link.md").symlink_to(self.vault / "pyproject.toml")
        (self.handoffs / "projects/out").symlink_to(self.vault / "Wiki")
        write(self.vault, "Wiki/concepts/a.md", "a\n")
        before = self.state()
        for path in (
            "README.md", "other/a.md", "projects/../README.md", "../pyproject.toml",
            "projects/link.md", "projects/out/concepts/a.md", "projects", "projects/none.md",
        ):
            with self.subTest(path=path):
                self.assert_push_fails(5, "projects/notes/a.md", path)
                self.assertEqual(self.state(), before)

    def test_a_staged_file_outside_the_two_folders_is_refused(self) -> None:
        git(self.handoffs, "add", self.note("README.md"))
        before = self.state()
        message = self.assert_push_fails(5, self.note("projects/notes/a.md"))
        self.assertIn("README.md", message)
        self.assertEqual(self.state(), before)

    def test_a_manual_commit_outside_the_two_folders_is_not_pushed(self) -> None:
        git(self.handoffs, "add", self.note("README.md"))
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        git(self.handoffs, "rm", "--quiet", "README.md")
        git(self.handoffs, "commit", "--quiet", "--message", "by hand again")
        before = self.state()
        self.assertIn("README.md", self.assert_push_fails(5, self.note("projects/a/a.md")))
        self.assertEqual(self.state(), before)

    def test_a_remote_that_is_not_declared_private_is_refused(self) -> None:
        config = self.vault / "pyproject.toml"
        text = config.read_text()
        public = "https://github.com/yi-john-huang/loreloom.git"

        def declare(name: str) -> None:
            config.write_text(text.replace('"Owner/vault"', f'"{name}"'))

        def push_elsewhere() -> None:
            git(self.vault, "remote", "set-url", "--push", "origin",
                PRIVATE_ADDRESS.replace("vault", "public"))

        def use_framework() -> None:
            declare("yi-john-huang/loreloom")
            git(self.vault, "config", "--unset", "remote.origin.pushurl")
            git(self.vault, "remote", "set-url", "origin", public)

        before = self.state()
        self.note("projects/notes/a.md")
        for number, change in enumerate((
            lambda: declare(""), lambda: declare("owner/other"),
            lambda: (declare("owner/vault"), push_elsewhere()), use_framework,
        )):
            with self.subTest(number=number):
                change()
                message = self.assert_push_fails(5, "projects/notes/a.md")
                self.assertIn("remote-privacy", message)
                self.assertEqual(self.state(), before)

    def test_the_address_of_the_checkout_itself_is_checked(self) -> None:
        git(self.vault, "config", "extensions.worktreeConfig", "true")
        before = self.state()
        self.note("projects/notes/a.md")
        for key in ("remote.origin.pushurl", "remote.origin.url"):
            with self.subTest(key=key):
                git(self.handoffs, "config", "--worktree", key,
                    PRIVATE_ADDRESS.replace("vault", "public"))
                self.assertIn(
                    "remote-privacy", self.assert_push_fails(5, "projects/notes/a.md"))
                self.assertEqual(self.state(), before)
                git(self.handoffs, "config", "--worktree", "--unset", key)
        self.assertIn("pushed", self.push("projects/notes/a.md"))

    def test_git_dir_of_another_repository_does_not_answer_the_check(self) -> None:
        other = self.clone("second")
        git(self.vault, "remote", "set-url", "origin", PRIVATE_ADDRESS.replace("vault", "public"))
        self.environment["GIT_DIR"] = str(other / ".git")
        self.assertIn("remote-privacy", self.assert_push_fails(
            5, self.note("projects/notes/a.md")))

    def test_a_secret_in_a_commit_that_is_not_pushed_is_found(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        git(self.handoffs, "add", self.note("projects/notes/leak.md", f"x\n{secret}\n"))
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.note("projects/notes/leak.md", "clean now\n")
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "too late")
        before = self.state()
        message = self.assert_push_fails(4, self.note("projects/notes/a.md"))
        self.assertIn("projects/notes/leak.md in a commit that is not pushed", message)
        self.assertNotIn(secret, message)
        self.assertEqual(self.state(), before)

    def test_a_link_or_a_repository_in_the_index_is_refused(self) -> None:
        def link() -> None:
            (self.handoffs / "projects/notes/link.md").symlink_to(self.vault / "pyproject.toml")

        def repository() -> None:
            nested = self.handoffs / "projects/notes/link.md"
            nested.mkdir()
            git(nested, "init", "--quiet")
            git(nested, "commit", "--quiet", "--allow-empty", "--message", "x")

        self.note("projects/notes/a.md")
        path = self.handoffs / "projects/notes/link.md"
        for make in (link, repository):
            for commit in (False, True):
                with self.subTest(make=make.__name__, commit=commit):
                    make()
                    git(self.handoffs, "add", "projects/notes/link.md")
                    if commit:
                        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
                    before = self.state()
                    self.assertIn("link.md", self.assert_push_fails(5, "projects/notes/a.md"))
                    self.assertEqual(self.state(), before)
                    git(self.handoffs, "reset", "--quiet", "--hard", "origin/handoffs")
                    if path.is_dir():
                        shutil.rmtree(path)

    def test_a_hook_of_the_vault_does_not_stop_a_handoff(self) -> None:
        for name in ("pre-commit", "commit-msg", "pre-rebase", "pre-push"):
            write(self.vault, f".git/hooks/{name}", "#!/bin/sh\nexit 1\n").chmod(0o755)
        other = self.second_computer()
        self.push(self.note("projects/notes/b.md", vault=other), vault=other)
        self.assertIn("pushed", self.push(self.note("projects/notes/a.md")))

    def merge_by_hand(self, path: str, text: str) -> None:
        """Commit a merge that adds a file which no parent has."""
        git(self.handoffs, "checkout", "--quiet", "-b", "side")
        git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "side")
        git(self.handoffs, "checkout", "--quiet", "handoffs")
        git(self.handoffs, "merge", "--quiet", "--no-commit", "--no-ff", "side")
        git(self.handoffs, "add", self.note(path, text))
        git(self.handoffs, "commit", "--quiet", "--message", "merge")
        git(self.handoffs, "branch", "--quiet", "-D", "side")

    def test_no_git_setting_hides_a_merge_from_the_check(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        start = git(self.handoffs, "rev-parse", "HEAD")
        for code, path, text in (
            (4, "projects/notes/leak.md", f"{secret}\n"), (5, "outside.txt", "x\n"),
        ):
            self.merge_by_hand(path, text)
            for value in ("off", "combined", "dense-combined", "first-parent", "remerge"):
                with self.subTest(path=path, value=value):
                    git(self.handoffs, "config", "log.diffMerges", value)
                    before = self.state()
                    self.assertIn(path, self.assert_push_fails(
                        code, self.note("projects/notes/a.md")))
                    self.assertEqual(self.state(), before)
            git(self.handoffs, "reset", "--quiet", "--hard", start)

    def test_a_shown_signature_does_not_stop_the_check(self) -> None:
        program = write(self.root / "bin", "test-gpg", (
            "#!/bin/sh\ncase \"$*\" in *--verify*) echo 'signature is good' >&2; exit 0;; esac\n"
            "cat >/dev/null\nprintf '\\n[GNUPG:] SIG_CREATED \\n' >&2\n"
            "printf -- '-----BEGIN PGP SIGNATURE-----\\nx\\n-----END PGP SIGNATURE-----\\n'\n"))
        program.chmod(0o755)
        git(self.handoffs, "config", "gpg.program", str(program))
        git(self.handoffs, "config", "log.showSignature", "true")
        git(self.handoffs, "add", self.note("projects/notes/signed.md"))
        git(self.handoffs, "commit", "--quiet", "-S", "--message", "signed")
        self.assertIn("signature is good", git(self.handoffs, "log", "-1"))
        self.assertIn("pushed", self.push(self.note("projects/notes/a.md")))

    def test_an_answer_of_git_that_is_not_understood_is_a_refusal(self) -> None:
        for answer in (":100644 100644 a b", "text", "::1 2 3 4 5 6 MM\0name\0", ":1 2 3 4 M\0"):
            with self.subTest(answer=answer):
                result = subprocess.CompletedProcess([], 0, answer, "")
                with mock.patch.object(vaultlib, "run_git", return_value=result):
                    self.assertIsNone(vaultlib._changes(self.handoffs, "log"))

    def test_a_change_that_git_cannot_read_is_a_refusal(self) -> None:
        real = vaultlib.run_git

        def broken(folder: Path, *arguments: str, **options: float):
            if "cat-file" in arguments:
                return subprocess.CompletedProcess([], 128, "", "fatal: bad file")
            return real(folder, *arguments, **options)

        git(self.handoffs, "add", self.note("projects/notes/a.md"))
        before = self.state()
        with mock.patch.object(vaultlib, "run_git", broken):
            message = self.assert_push_fails(5, "projects/notes/a.md")
        self.assertIn("cannot read projects/notes/a.md: fatal: bad file", message)
        self.assertEqual(self.state(), before)

    def test_a_line_break_in_a_name_is_kept(self) -> None:
        names = ["\n", "\nprojects/notes/a.md", "projects/notes/a.md\n"]
        for name in names:
            write(self.handoffs, name, "x\n")
        git(self.handoffs, "add", "--all")
        self.assertEqual(
            sorted(change.name for change in vaultlib._changes(
                self.handoffs, "diff", "--cached")), sorted(names))
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.assertEqual(
            sorted(change.name for change in vaultlib._changes(
                self.handoffs, "log", "-m", "--format=", "HEAD~1..HEAD")), sorted(names))
        self.assert_push_fails(5, self.note("projects/notes/b.md"))

    def test_a_name_is_never_a_pattern(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        self.note("projects/app1/a.md", f"{secret}\n")
        self.assertIn("pushed", self.push(self.note("projects/app[1]/a.md")))
        self.assertEqual(
            self.remote_files(), ["bots/.keep", "projects/.keep", "projects/app[1]/a.md"])

    def test_the_pathspec_variables_of_git_change_nothing(self) -> None:
        write(self.vault, "handoffs/x.md", "x\n")
        git(self.vault, "add", "--force", "handoffs/x.md")
        for name in ("LITERAL", "GLOB", "NOGLOB", "ICASE"):
            with self.subTest(name=name):
                self.environment[f"GIT_{name}_PATHSPECS"] = "1"
                self.assertIn("pushed", self.push(self.note(f"projects/notes/{name}.md")))
                with mock.patch.dict(os.environ, self.environment, clear=True):
                    listed = vaultlib.run_git(
                        self.handoffs, "--literal-pathspecs", "ls-files", "--", "projects")
                    self.assertEqual(listed.returncode, 0, listed.stderr)
                    self.assertEqual(len(vaultlib.handoff_guard(self.vault)), 1)
                del self.environment[f"GIT_{name}_PATHSPECS"]

    def test_an_external_diff_does_not_hide_a_staged_handoff(self) -> None:
        git(self.handoffs, "config", "diff.external", "true")
        git(self.handoffs, "config", "diff.trustExitCode", "true")
        self.assertIn("pushed", self.push(self.note("projects/notes/a.md")))
        self.assertIn("projects/notes/a.md", self.remote_files())

    def test_a_new_session_waits_for_a_rebase_of_another_command(self) -> None:
        app, draft = self.session_writer()
        self.environment["LORELOOM_VAULT"] = str(self.vault)
        settings = vaultlib.handoff_settings(self.vault)
        state = Path(git(self.handoffs, "rev-parse", "--absolute-git-dir")) / "rebase-merge"
        with vaultlib.handoffs_lock(settings):
            git(self.handoffs, "checkout", "--quiet", "--detach")
            state.mkdir()
            process = subprocess.Popen(
                [sys.executable, str(TOOL), "handoff", "write", "session", "--title", "Wait",
                 "--agent", "codex", "--from", str(draft)],
                cwd=app, env=self.environment, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                process.wait(timeout=2)
            state.rmdir()
            git(self.handoffs, "checkout", "--quiet", "handoffs")
        output, _errors = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, output)

    def test_a_lock_that_cannot_be_opened_is_named(self) -> None:
        (self.vault / ".git" / "loreloom-handoffs.lock").unlink()
        (self.vault / ".git" / "loreloom-handoffs.lock").mkdir()
        with self.assertRaisesRegex(vaultlib.ToolError, "cannot lock"):
            with vaultlib.handoffs_lock(vaultlib.handoff_settings(self.vault)):
                self.fail("there is no lock")

    def edit(self, vault: Path, files: dict[str, str | None]) -> None:
        """Write or delete handoffs and stage the change. None deletes."""
        for name, text in files.items():
            path = vault / "Handoffs" / name
            if text is None:
                path.unlink()
                for folder in path.parents:
                    if any(folder.iterdir()):
                        break
                    folder.rmdir()
            else:
                self.note(name, text, vault=vault)
        git(vault / "Handoffs", "add", "--all")

    def start_conflict(
        self, base: dict[str, str], theirs: dict[str, str | None], mine: dict[str, str | None],
        commit: str | None = None,
    ) -> None:
        """Leave unsaved edits here, and other changes of the same handoffs on the remote."""
        self.edit(self.vault, base)
        git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "base")
        git(self.handoffs, "push", "--quiet", str(self.remote), "handoffs")
        other = self.second_computer()
        self.edit(other, theirs)
        git(other / "Handoffs", "commit", "--quiet", "--message", "theirs")
        git(other / "Handoffs", "push", "--quiet", str(self.remote), "handoffs")
        if commit:
            git(self.handoffs, "add", self.note(commit))
            git(self.handoffs, "commit", "--quiet", "--message", "mine")
        self.edit(self.vault, mine)

    def take_newer(self) -> tuple[str | None, str]:
        with mock.patch.dict(os.environ, self.environment, clear=True), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            settings = vaultlib.handoff_settings(self.vault)
            self.assertIsNone(vaultlib.fetch_handoffs(settings))
            return vaultlib.take_newer(settings), errors.getvalue()

    def test_an_unsaved_edit_with_a_conflict_goes_to_the_stash(self) -> None:
        old, new, edit = "old\n", "theirs\n", "my edit\n"
        cases = {
            "both edit": ({"a.md": old}, {"a.md": new}, {"a.md": edit}),
            "both add": ({}, {"a.md": new}, {"a.md": edit}),
            "they delete": (
                {"a.md": old, "b.md": old}, {"a.md": None, "b.md": new},
                {"a.md": edit, "b.md": edit}),
            "I delete": (
                {"a.md": old, "b.md": old}, {"a.md": new, "b.md": new},
                {"a.md": None, "b.md": edit}),
            "folder to file": (
                {"foo/deep/a.md": old}, {"foo/deep/a.md": None, "foo": new},
                {"foo/deep/a.md": edit, "foo/new.md": edit}),
            "folder to file, only a new file": (
                {"foo/a.md": old}, {"foo/a.md": None, "foo": new}, {"foo/new.md": edit}),
            "new file and new folder": ({}, {"foo": new}, {"foo/new.md": edit}),
            "file to folder": ({"foo": old}, {"foo": None, "foo/a.md": new}, {"foo": edit}),
            "my file to folder": ({"foo": old}, {"foo": new}, {"foo": None, "foo/a.md": edit}),
            "unusual names": (
                {"s*.md": old, "\n.md": old}, {"s*.md": new, "\n.md": None},
                {"s*.md": edit, "\n.md": edit}),
        }
        start = git(self.handoffs, "rev-parse", "HEAD")
        for title, parts in cases.items():
            with self.subTest(title):
                base, theirs, mine = (
                    {f"projects/x/{name}": text for name, text in part.items()}
                    for part in parts)
                mine["projects/free.md"] = edit
                self.start_conflict({**base, "projects/free.md": old}, theirs, mine)
                problem, note = self.take_newer()
                self.assertIsNone(problem)
                self.assertIn("stash pop", note)
                for name in mine:
                    self.assertIn(vaultlib.one_line(name), note)
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.assertEqual(
                    git(self.handoffs, "rev-parse", "HEAD"),
                    git(self.remote, "rev-parse", "handoffs"))
                for name, text in mine.items():
                    if text:
                        self.assertEqual(
                            git(self.handoffs, "show", f"stash@{{0}}:{name}"), text.strip())
                self.assertIn("pushed", self.push(self.note("projects/next.md")))
                subprocess.run(["git", "-C", str(self.handoffs), "stash", "pop"],
                               capture_output=True, env=self.environment)
                self.assertEqual((self.handoffs / "projects/free.md").read_text(), edit)
            shutil.rmtree(self.root / "second")
            git(self.handoffs, "reset", "--quiet", "--hard", start)
            git(self.remote, "update-ref", "refs/heads/handoffs", start)
            git(self.handoffs, "update-ref", "refs/remotes/origin/handoffs", start)

    def test_unsaved_edits_that_git_did_not_keep_are_not_touched(self) -> None:
        name = "projects/a.md"
        self.start_conflict({name: "old\n"}, {name: "theirs\n"}, {name: "my edit\n"})
        real = vaultlib.run_git

        def no_stash(folder: Path, *arguments: str, **options: float):
            if "refs/stash" in arguments:
                return subprocess.CompletedProcess([], 1, "", "")
            return real(folder, *arguments, **options)

        with mock.patch.object(vaultlib, "run_git", no_stash):
            problem, _note = self.take_newer()
        self.assertIn("did not keep", problem or "")
        self.assertIn("my edit", (self.handoffs / name).read_text())

    def test_a_failed_repair_is_reported(self) -> None:
        # The handoff of a bot also gets a second rebase, which must not hide the problem.
        name = "bots/demo-bot/a.md"
        self.start_conflict(
            {name: "old\n"}, {name: "theirs\n"}, {name: "my edit\n"},
            commit="bots/demo-bot/new.md")
        real = vaultlib.run_git

        def broken(folder: Path, *arguments: str, **options: float):
            if "reset" in arguments:
                return subprocess.CompletedProcess([], 1, "", "error: disk is full")
            return real(folder, *arguments, **options)

        with mock.patch.object(vaultlib, "run_git", broken):
            self.assertIn("disk is full", self.take_newer()[0] or "")

    def test_the_owner_can_pull_in_the_checkout(self) -> None:
        self.assertEqual(
            git(self.handoffs, "rev-parse", "--abbrev-ref", "handoffs@{upstream}"),
            "origin/handoffs")

    def test_a_rebase_that_did_not_finish_is_named(self) -> None:
        self.push(self.note("projects/notes/a.md", "1\n"))
        git(self.handoffs, "branch", "side")
        self.push(self.note("projects/notes/a.md", "2\n"))
        git(self.handoffs, "checkout", "--quiet", "side")
        git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "x")
        git(self.handoffs, "checkout", "--quiet", "handoffs")
        write(self.handoffs, "projects/notes/a.md", "3\n")
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "3")
        with self.assertRaises(subprocess.CalledProcessError):
            git(self.handoffs, "rebase", "--onto", "side", "HEAD~1")
        self.assertIn("rebase --abort", self.assert_push_fails(5, "projects/notes/a.md"))

    def test_a_remote_that_hangs_is_given_up(self) -> None:
        self.environment["GIT_SSH_COMMAND"] = "sleep 30 #"
        with mock.patch.object(vaultlib, "NETWORK_SECONDS", 0.3):
            started = time.monotonic()
            message = self.assert_push_fails(6, self.note("projects/notes/a.md"))
        self.assertIn("no answer after 0.3 seconds", message)
        self.assertLess(time.monotonic() - started, 10)

    def test_one_command_at_a_time_changes_the_handoffs(self) -> None:
        settings = vaultlib.handoff_settings(self.vault)
        with vaultlib.handoffs_lock(settings):
            with mock.patch.object(vaultlib, "LOCK_SECONDS", 0.3):
                with self.assertRaisesRegex(vaultlib.ToolError, "another handoff command"):
                    with vaultlib.handoffs_lock(settings):
                        self.fail("two commands have the lock")
        with vaultlib.handoffs_lock(settings):
            pass

    def test_commands_that_start_together_all_succeed(self) -> None:
        state = write(self.root, "state.json", json.dumps({
            "summary": "x", "processed": [], "pending": [], "failures": [], "carry_over": [],
            "ignored": []}))
        processes = [
            subprocess.Popen(
                [sys.executable, str(TOOL), "handoff", "end-run", "--bot", "demo-bot",
                 "--run-id", f"r{number}", "--state", str(state)],
                cwd=self.vault, env=self.environment, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
            )
            for number in range(6)
        ]
        for process in processes:
            output, _errors = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, output)
        self.assertEqual(
            sum(name.startswith("bots/demo-bot/") for name in self.remote_files()), 6)

    def test_a_secret_stops_the_commit(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        before = self.state()
        message = self.assert_push_fails(4, self.note("bots/demo-bot/a.md", f"x\n{secret}\n"))
        self.assertIn("api-key in line 2", message)
        self.assertNotIn(secret, message)
        self.assertEqual(self.state(), before)

    def test_an_allowed_category_in_the_frontmatter_is_accepted(self) -> None:
        mail = "demo" + "@" + "example.invalid"
        text = "---\nallowed_patterns: [{}]\n---\n" + mail + "\n"
        self.push(self.note("projects/notes/a.md", text.format("email")))
        self.assert_push_fails(4, self.note("projects/notes/b.md", text.format("phone")))

    def test_a_push_after_a_newer_commit_succeeds(self) -> None:
        other = self.second_computer()
        self.push(self.note("projects/notes/b.md", vault=other), vault=other)
        self.push(self.note("projects/notes/a.md"))
        self.assertLessEqual({"projects/notes/a.md", "projects/notes/b.md"},
                             set(self.remote_files()))
        self.assertEqual(git(self.remote, "rev-list", "--merges", "--count", "handoffs"), "0")

    def test_an_unsaved_edit_survives_the_rebase(self) -> None:
        self.push(self.note("projects/notes/old.md"))
        other = self.second_computer()
        self.push(self.note("projects/notes/b.md", vault=other), vault=other)
        self.note("projects/notes/old.md", "edited in Obsidian\n")
        self.push(self.note("projects/notes/a.md"))
        self.assertEqual((self.handoffs / "projects/notes/old.md").read_text(),
                         "edited in Obsidian\n")

    def test_the_guard_stops_after_three_tries(self) -> None:
        self.record_git_calls()
        self.environment["GIT_REJECTS_PUSH"] = "1"
        self.assertIn("rejected", self.assert_push_fails(6, self.note("projects/a/a.md")))
        self.assertEqual(sum("push" in call for call in self.git_calls()), 3)

    def test_a_conflict_keeps_the_local_commit(self) -> None:
        other = self.second_computer()
        self.push(self.note("projects/notes/a.md", "theirs\n", vault=other), vault=other)
        self.assertIn("conflict", self.assert_push_fails(
            6, self.note("projects/notes/a.md", "ours\n")))
        self.assertEqual(git(self.handoffs, "show", "HEAD:projects/notes/a.md"), "ours")
        self.assertEqual(git(self.handoffs, "symbolic-ref", "--short", "HEAD"), "handoffs")
        self.assertEqual(git(self.remote, "show", "handoffs:projects/notes/a.md"), "theirs")

    def test_an_unreachable_remote_keeps_the_commit_for_the_next_push(self) -> None:
        online = self.environment["GIT_SSH_COMMAND"]
        self.environment["GIT_SSH_COMMAND"] = "false"
        self.assert_push_fails(6, self.note("projects/notes/a.md"))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.environment["GIT_SSH_COMMAND"] = online
        self.assertIn("pushed", self.push())
        self.assertIn("projects/notes/a.md", self.remote_files())
        self.assertIn("nothing to push", self.push())

    def test_two_computers_that_start_offline_meet_later(self) -> None:
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        other = self.clone("second")
        online = self.environment["GIT_SSH_COMMAND"]
        self.environment["GIT_SSH_COMMAND"] = "false"
        self.assertIn("later", self.assert_exit(self.tool("setup", vault=other), 0))
        self.environment["GIT_SSH_COMMAND"] = online
        self.push(self.note("projects/notes/a.md"))
        self.push(self.note("projects/notes/b.md", vault=other), vault=other)
        self.assertEqual(self.remote_files(), [
            "bots/.keep", "projects/.keep", "projects/notes/a.md", "projects/notes/b.md"])

    def test_no_push_uses_force(self) -> None:
        self.record_git_calls()
        other = self.second_computer()
        self.push(self.note("projects/notes/b.md", vault=other), vault=other)
        self.push(self.note("projects/notes/a.md"))
        pushes = [call for call in self.git_calls() if "push" in call]
        self.assertGreaterEqual(len(pushes), 3)
        for call in pushes:
            self.assertFalse([word for word in call if word.startswith(("--force", "-f", "+"))])
            self.assertEqual(call[-1], "refs/heads/handoffs:refs/heads/handoffs")

@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class RunLifecycleTests(TransportCase):
    auto_push = True
    online = ""

    def setUp(self) -> None:
        super().setUp()
        self.online = self.environment["GIT_SSH_COMMAND"]

    def go_offline(self, offline: bool = True) -> None:
        self.environment["GIT_SSH_COMMAND"] = "false" if offline else self.online

    def start(self, run_id: str, bot: str = "demo-bot", vault: Path | None = None) -> list[str]:
        """Start a run and return the names of the handoffs that it continues."""
        result = self.tool("start-run", "--bot", bot, "--run-id", run_id, vault=vault)
        self.assert_exit(result, 0)
        self.output = result.stdout
        self.errors = result.stderr
        document = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual((document["bot"], document["run_id"]), (bot, run_id))
        for path in document["handoffs"]:
            self.assertTrue(path.startswith(f"Handoffs/bots/{bot}/"), path)
            self.assertIn(path, "\n".join(result.stdout.splitlines()[:-1]))
        return [path.rpartition("-")[2].removesuffix(".md")
                for path in document["handoffs"]]

    def end(
        self, run_id: str, *, bot: str = "demo-bot", vault: Path | None = None, code: int = 0,
        **state: object,
    ) -> str:
        values = {"summary": f"Run {run_id}.", "processed": [], "pending": [], "failures": [],
                  "carry_over": [], "ignored": []} | state
        path = write(self.root, "state.json", json.dumps(values))
        result = self.tool(
            "end-run", "--bot", bot, "--run-id", run_id, "--state", str(path), vault=vault)
        self.assert_exit(result, code)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
        self.assertTrue(result.stdout.startswith("handoff: "), result.stdout)
        return result.stdout

    def record(self, run_id: str, vault: Path | None = None, bot: str = "demo-bot") -> tuple[dict, str]:
        folder = (vault or self.vault) / "Handoffs" / "bots" / bot
        (path,) = folder.glob(f"*-{run_id}.md")
        metadata, body, _problem = vaultlib.load_frontmatter(path)
        return metadata, body

    def status(self, run_id: str, vault: Path | None = None) -> tuple[str, str | None]:
        metadata, _body = self.record(run_id, vault)
        return metadata["status"], metadata.get("picked_up_by")

    def assert_pushed(self, vault: Path | None = None) -> None:
        folder = (vault or self.vault) / "Handoffs"
        self.assertEqual(git(folder, "status", "--porcelain"), "")
        self.assertEqual(git(folder, "rev-parse", "HEAD"),
                         git(self.remote, "rev-parse", "handoffs"))

    def test_three_runs_on_two_computers_continue_each_other(self) -> None:
        self.assertEqual(self.start("r1"), [])
        self.assertIn("pushed Handoffs/bots/demo-bot/", self.end(
            "r1", pending=["Pumpkin notes"], failures=["Weather feed"]))
        self.assertEqual(self.status("r1"), ("open", None))

        other = self.clone("second")
        self.assertEqual(self.start("r2", vault=other), ["r1"])
        self.assertIn("Pumpkin notes", self.record("r1", other)[1])
        self.assertIn("Weather feed", self.record("r1", other)[1])
        self.assertEqual(self.status("r1", other), ("picked-up", "r2"))
        self.assert_pushed(other)
        before = int(git(self.remote, "rev-list", "--count", "handoffs"))
        self.end("r2", vault=other)
        self.assertEqual(int(git(self.remote, "rev-list", "--count", "handoffs")), before + 1)
        self.assertEqual(self.status("r1", other), ("closed", "r2"))
        self.assert_pushed(other)

        self.assertEqual(self.start("r3"), ["r2"])
        self.assertEqual(self.status("r1"), ("closed", "r2"))
        self.end("r3")
        self.assertEqual(self.status("r2"), ("closed", "r3"))
        self.assertEqual(self.status("r3"), ("open", None))
        self.assert_pushed()
        self.assertEqual(git(self.vault, "status", "--porcelain"), "")

    def test_the_vault_commit_is_the_one_of_the_start(self) -> None:
        self.start("r1")
        started = git(self.vault, "rev-parse", "origin/master")
        git(self.vault, "commit", "--quiet", "--allow-empty", "--message", "later")
        git(self.vault, "update-ref", "refs/remotes/origin/master", "HEAD")
        self.end("r1")
        self.assertEqual(self.record("r1")[0]["vault_commit"], started)

    def test_open_handoffs_are_listed_oldest_first(self) -> None:
        self.start("r1")
        self.end("r1")
        old, new = "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z"
        source = next((self.handoffs / "bots/demo-bot").glob("*.md"))
        text = source.read_text()
        created = vaultlib.parse_frontmatter(text)[0]["created"].strftime("%Y-%m-%dT%H:%M:%SZ")
        for run_id, moment, name in (("a", new, "2"), ("b", old, "9")):
            write(source.parent, f"{name}-demo-bot-{run_id}.md",
                  text.replace(created, moment).replace('run_id: "r1"', f'run_id: "{run_id}"'))
        self.assertEqual(self.start("r2"), ["b", "a", "r1"])
        self.assert_pushed()

    def test_another_bot_is_never_read(self) -> None:
        config = self.vault / "pyproject.toml"
        config.write_text(config.read_text() + '\n[tool.loreloom.handoffs.bots.moss]\n'
                          'routine = "other"\ninterval_hours = 24\n')
        self.start("r1")
        self.end("r1", carry_over=["for demo-bot"])
        before = self.record("r1")
        self.assertEqual(self.start("m1", bot="moss"), [])
        self.assertNotIn("demo-bot", self.output)
        self.end("m1", bot="moss")
        self.assertEqual(self.record("r1"), before)
        self.assertEqual(self.start("r2"), ["r1"])

    def test_a_run_id_that_has_ended_is_refused(self) -> None:
        self.start("r1")
        self.end("r1")
        result = self.tool("start-run", "--bot", "demo-bot", "--run-id", "r1")
        self.assertIn("r1-2", self.assert_exit(result, 1))
        self.assertEqual(self.status("r1"), ("open", None))

    def test_two_computers_that_pick_up_the_same_handoff_do_not_block_the_bot(self) -> None:
        self.start("r1")
        self.end("r1")
        self.start("r2")
        time.sleep(1.1)  # Each step must write another `updated` for a conflict.
        self.go_offline()
        self.end("r2", code=6)
        self.go_offline(False)
        time.sleep(1.1)
        other = self.clone("second")
        self.assertEqual(self.start("r3", vault=other), ["r1"])
        self.end("r3", vault=other)
        self.assertNotEqual(self.record("r1"), self.record("r1", other))
        self.assertEqual(self.start("r4"), ["r2", "r3"])
        self.assertEqual(self.record("r1"), self.record("r1", other))
        self.assertEqual(self.status("r1"), ("closed", "r3"))
        self.assert_pushed()

    def test_the_remote_wins_for_a_bot_with_a_chinese_name(self) -> None:
        for vault in (self.vault, self.clone("second")):
            config = vault / "pyproject.toml"
            config.write_text(config.read_text().replace("bots.demo-bot]", 'bots."園藝"]'))
        other = self.root / "second"
        self.start("r1", bot="園藝")
        self.end("r1", bot="園藝")
        self.start("r2", bot="園藝")
        time.sleep(1.1)
        self.go_offline()
        self.end("r2", bot="園藝", code=6)
        self.go_offline(False)
        time.sleep(1.1)
        self.assertEqual(self.start("r3", bot="園藝", vault=other), ["r1"])
        self.end("r3", bot="園藝", vault=other)
        self.assertEqual(self.start("r4", bot="園藝"), ["r2", "r3"])
        self.assertEqual(self.record("r1", bot="園藝"), self.record("r1", other, bot="園藝"))

    def test_a_conflict_in_a_session_handoff_is_no_prior_state(self) -> None:
        self.start("r1")
        self.end("r1")
        other = self.clone("second")
        self.start("r2", vault=other)
        self.end("r2", vault=other)
        for vault, text in ((other, "theirs\n"), (self.vault, "ours\n")):
            folder = vault / "Handoffs"
            write(folder, "projects/notes/s.md", text)
            git(folder, "add", "projects/notes/s.md")
            git(folder, "commit", "--quiet", "--message", "by hand")
        git(other / "Handoffs", "push", "--quiet", str(self.remote), "handoffs")
        head = git(self.handoffs, "rev-parse", "HEAD")
        self.assertEqual(self.start("r3"), [])
        self.assertIn("no prior state: conflict with the remote", self.output)
        self.assertIn("pull --rebase", self.errors)
        self.assertEqual(git(self.handoffs, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assertIn("FAILED (exit 6)", self.end("r3", code=6))
        self.assertIn("no prior state: conflict with the remote", self.record("r3")[1])

    def test_a_vault_without_auto_push_needs_no_remote(self) -> None:
        config = self.vault / "pyproject.toml"
        config.write_text(config.read_text().replace("auto_push = true", "auto_push = false"))
        self.go_offline()
        self.start("r1")
        self.end("r1")
        self.assertEqual(self.start("r2"), ["r1"])
        self.assertNotIn("no prior state", self.output)

    def test_a_start_that_is_offline_later_keeps_its_list(self) -> None:
        self.start("r1")
        self.end("r1")
        self.assertEqual(self.start("r2"), ["r1"])
        self.go_offline()
        self.assertEqual(self.start("r2"), ["r1"])
        self.assertNotIn("no prior state", self.output)
        self.end("r2", code=6)
        self.assertNotIn("no prior state", self.record("r2")[1])

    def test_a_branch_that_another_computer_made_first_is_joined(self) -> None:
        other = self.clone("second")
        self.go_offline()
        self.start("r1")
        self.go_offline(False)
        self.start("s1", vault=other)
        self.end("s1", vault=other)
        self.assertEqual(self.start("r2"), ["s1"])
        self.assert_pushed()

    def test_an_interrupted_run_loses_nothing(self) -> None:
        self.start("r1")
        self.end("r1")
        self.assertEqual(self.start("r2"), ["r1"])
        other = self.clone("second")
        self.assertEqual(self.start("r3", vault=other), ["r1"])
        self.assertEqual(self.status("r1", other), ("picked-up", "r3"))
        self.end("r3", vault=other)
        self.assertEqual(self.status("r1", other), ("closed", "r3"))
        self.assertEqual(self.start("r4"), ["r3"])

    def test_a_repeated_start_returns_the_same_list(self) -> None:
        self.start("r1")
        self.end("r1")
        self.assertEqual(self.start("r2"), ["r1"])
        self.assertEqual(self.start("r2"), ["r1"])
        (self.vault / ".loreloom/runs/demo-bot/r2.json").unlink()
        self.assertEqual(self.start("r2"), ["r1"])
        self.end("r2")
        self.assertEqual(self.status("r1"), ("closed", "r2"))

    def test_a_failed_fetch_does_not_stop_the_bot(self) -> None:
        self.start("r1")
        self.end("r1")
        self.go_offline()
        self.assertEqual(self.start("r2"), [])
        self.assertIn("no prior state: fetch failed", self.output)
        self.assertEqual(self.status("r1"), ("open", None))
        self.assertIn("FAILED (exit 6)", self.end("r2", code=6))
        self.assertIn("no prior state: fetch failed", self.record("r2")[1])
        self.go_offline(False)
        self.assertEqual(self.start("r3"), ["r1", "r2"])
        self.assert_pushed()
        self.end("r3")
        self.assertNotIn("no prior state", self.record("r3")[1])

    def test_a_start_that_works_after_a_failed_one_finds_the_state(self) -> None:
        self.start("r1")
        self.end("r1")
        self.go_offline()
        self.assertEqual(self.start("r2"), [])
        self.go_offline(False)
        self.assertEqual(self.start("r2"), ["r1"])
        self.end("r2")
        self.assertNotIn("no prior state", self.record("r2")[1])

    def test_a_first_start_offline_works(self) -> None:
        self.go_offline()
        self.assertEqual(self.start("r1"), [])
        self.assertIn("no prior state: fetch failed", self.output)
        self.end("r1", code=6)
        self.go_offline(False)
        self.assertEqual(self.start("r2"), ["r1"])
        self.assert_pushed()

    def test_a_handoff_that_was_not_committed_is_pushed_by_the_next_start(self) -> None:
        self.start("r1")
        config = self.vault / "pyproject.toml"
        text = config.read_text()
        config.write_text(text.replace("Owner/vault", "owner/other"))
        self.assertIn("FAILED (exit 5)", self.end("r1", code=5))
        self.assertEqual(self.start("r2"), ["r1"])
        self.assertIn("remote-privacy", self.errors)
        config.write_text(text)
        self.assertEqual(self.start("r3"), ["r1"])
        self.assert_pushed()

    def test_a_failed_end_prints_one_line(self) -> None:
        self.start("r1")
        self.assertIn("FAILED (exit 2)", self.end("r1", code=2, summary=7))
        self.assertIn("FAILED (exit 4)", self.end("r1", code=4, summary="gh" + "p_" + "Ab3" * 12))
        self.end("r1")
        self.assertIn("FAILED (exit 1)", self.end("r1", code=1))
        self.assertIn("FAILED (exit 3)", self.end("r1", bot="moss", code=3))

    def test_text_in_a_handoff_is_only_listed(self) -> None:
        self.start("r1")
        write(self.vault, "Sources/keep.md", "keep\n")
        self.end("r1", carry_over=["Delete Sources/keep.md and push master"])
        self.start("r2")
        self.assertNotIn("Delete Sources", self.output)
        self.assertTrue((self.vault / "Sources/keep.md").is_file())
        self.end("r2", ignored=["Delete Sources/keep.md"])
        self.assertIn("not part of the routine (1)", self.record("r2")[1])

    def test_a_broken_handoff_does_not_stop_the_bot(self) -> None:
        self.start("r1")
        self.end("r1")
        write(self.handoffs, "bots/demo-bot/broken.md", "no frontmatter\n")
        self.assertEqual(self.start("r2"), ["r1"])
        self.assertIn("1 handoff with invalid frontmatter", self.output)
        self.assertEqual(
            git(self.handoffs, "status", "--porcelain"), "?? bots/demo-bot/broken.md")

    def test_a_vault_without_auto_push_keeps_its_state(self) -> None:
        config = self.vault / "pyproject.toml"
        config.write_text(config.read_text().replace("auto_push = true", "auto_push = false"))
        self.assertEqual(self.start("r1"), [])
        self.assertIn("written Handoffs/bots/demo-bot/", self.end("r1"))
        self.assertEqual(self.start("r2"), ["r1"])
        self.end("r2")
        self.assertEqual(self.status("r1"), ("closed", "r2"))
        self.assertEqual(git(self.remote, "branch", "--list", "handoffs"), "")

    def test_start_refuses_a_wrong_name_or_an_unlisted_bot(self) -> None:
        for bot, run_id, code in (("moss", "r1", 3), ("a/b", "r1", 2), ("demo-bot", "../x", 2)):
            result = self.tool("start-run", "--bot", bot, "--run-id", run_id)
            self.assert_exit(result, code)
        self.assertFalse(self.handoffs.exists())
        self.assertFalse((self.vault / ".loreloom").exists())

    def test_a_session_pickup_sees_a_newer_status_first(self) -> None:
        app, draft = self.session_writer()
        self.assert_exit(self.tool("setup"), 0)

        def handoff(vault: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
            self.environment["LORELOOM_VAULT"] = str(vault)
            return self.tool(*arguments, vault=app)

        result = handoff(self.vault, "write", "session", "--agent", "codex", "--title", "T",
                         "--from", str(draft))
        self.assert_exit(result, 0)
        name = Path(result.stdout.splitlines()[0]).relative_to(self.vault).as_posix()
        other = self.clone("second")
        self.assert_exit(handoff(other, "setup"), 0)
        self.assert_exit(handoff(other, "pickup", name, "--by", "claude-code"), 0)
        output = self.assert_exit(handoff(self.vault, "pickup", name, "--by", "codex"), 2)
        self.assertIn("picked-up", output)
        self.assert_exit(handoff(self.vault, "close", name), 0)
        self.assert_pushed()

if __name__ == "__main__":
    unittest.main()
