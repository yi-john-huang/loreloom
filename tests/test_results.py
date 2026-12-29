"""Each write command gives one clear result: Tables A to C of the design.

Each test names the case and the command that it covers. The last class fails when a row
of the table has no test.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple
from unittest import mock

from scripts import loreloom

from tests import test_handoff_transport as transport
from tests.vault_fixtures import commits, git, handoff, write

tool = loreloom.handoff
publish = tool.publish
results = tool.results
vaultlib = tool.vaultlib

SECRET = "gh" + "p_" + "Ab3" * 12
OTHER_ADDRESS = transport.PRIVATE_ADDRESS.replace("vault", "other")
SESSION_COMMANDS = ("write", "pickup", "close")
COVERED: set[tuple[str, str]] = set()
# Cases that no command of this part can reach, and the part that adds them.
LATER = {
    ("A1", None): "more than one vault, tasks 1.12 to 1.15",
    ("B10", None): "work items, phase 3",
    ("C2", None): "work items, phase 3",
}


class Result(NamedTuple):
    code: int
    out: str
    err: str


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class ResultCase(transport.TransportCase):
    """A vault with a private remote, a second computer, and a listed repository."""

    auto_push = True

    def setUp(self) -> None:
        super().setUp()
        self.app, self.draft = self.session_writer()
        self.assert_exit(self.tool("setup"), 0)
        other = self.clone("second")
        self.assert_exit(self.tool("setup", vault=other), 0)
        self.other = other / "Handoffs"
        self.environment["LORELOOM_VAULT"] = str(self.vault)
        self.now = datetime(2026, 12, 28, 9, 0, 0, tzinfo=timezone.utc)
        self.enter(mock.patch.dict(os.environ, self.environment, clear=True))
        self.enter(mock.patch.object(tool, "_now", lambda: self.now))

    def enter(self, context):
        value = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return value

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

    # --- The three session commands ---------------------------------------------------

    def write_session(self, title: str = "First") -> Result:
        return self.run_tool("write", "session", "--agent", "codex", "--title", title,
                             "--from", str(self.draft))

    def prepare(self, command: str) -> None:
        """Bring the vault to the state in which the command is legal."""
        self.path = self.handoffs / "projects/notes/20261228T090000Z-codex-first.md"
        if command != "write":
            self.assertEqual(self.write_session().code, 0)
        if command == "close":
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
        self.now += timedelta(hours=1)
        if command == "write":
            self.path = self.handoffs / "projects/notes/20261228T100000Z-codex-first.md"
        self.name = self.path.relative_to(self.handoffs).as_posix()
        self.before = self.everything()

    def run_command(self, command: str, **options: str) -> Result:
        path = options.get("path", str(self.path))
        if command == "write":
            return self.write_session()
        if command == "pickup":
            return self.run_tool("pickup", path, "--by", options.get("by", "codex"))
        return self.run_tool(
            "close", path, "--promoted", options.get("page", "Wiki/concepts/Tables"))

    def everything(self) -> tuple:
        return (
            commits(self.handoffs), git(self.handoffs, "ls-files", "--stage"),
            {name: data for name, (_time, data) in self.snapshot(self.handoffs).items()},
        )

    def is_changed(self, command: str) -> bool:
        """Say if the file has the state after the command."""
        if not self.path.exists():
            return False
        status = {"write": "open", "pickup": "picked-up", "close": "closed"}[command]
        return f"status: {status}" in self.path.read_text(encoding="utf-8")

    def check(self, case: str, command: str, result: Result, *words: str) -> None:
        """Compare one result with the table, the words, and the files."""
        row = "session" if command in SESSION_COMMANDS else command
        COVERED.add((case, command))
        self.assertEqual(result.code, results.code(case, row), result)
        self.assertNotIn("Traceback", result.err)
        self.assertNotIn(SECRET, result.out + result.err)
        for word in words:
            self.assertIn(word, result.err)
        if command not in SESSION_COMMANDS:
            return
        if case.startswith("A"):
            self.assertIn("not saved", result.err)
            self.assertEqual(result.out, "")
            self.assertFalse(self.is_changed(command) and case not in ("A6", "A7"))
        else:
            self.assertTrue(self.is_changed(command))
            self.assertEqual(result.out.splitlines()[0], self.path.as_posix())
            if case in ("B1", "B2"):
                self.assertEqual(result.out.splitlines()[1:], ["pushed to handoffs"])
            else:
                self.assertEqual(len(result.out.splitlines()), 1)
                self.assertIn("saved, not published", result.err)

    # --- The causes ---------------------------------------------------------------------

    def configure(self, old: str, new: str) -> None:
        path = self.vault / "pyproject.toml"
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def commit_by_hand(self, name: str, text: str, folder: Path | None = None) -> None:
        folder = folder or self.handoffs
        write(folder, name, text)
        git(folder, "add", name)
        git(folder, "commit", "--quiet", "--message", "by hand")

    def push_from_other(self, name: str, text: str) -> None:
        git(self.other, "fetch", "--quiet", str(self.remote), "handoffs")
        git(self.other, "reset", "--quiet", "--hard", "FETCH_HEAD")
        self.commit_by_hand(name, text, self.other)
        git(self.other, "push", "--quiet", str(self.remote), "handoffs")

    def cause(self, case: str):
        """Return a context in which a command has this problem of the publication."""
        if case == "B2":
            hand = "projects/notes/held.md"
            write(self.handoffs, hand, handoff("Mine", owner="notes"))
            self.push_from_other(hand, handoff("Theirs", owner="notes"))
        elif case == "B3":
            git(self.vault, "remote", "set-url", "origin", OTHER_ADDRESS)
        elif case == "B4":
            self.commit_by_hand("projects/notes/leak.md", handoff("X", owner="notes", body=SECRET))
        elif case == "B5":
            self.commit_by_hand("README.md", "x\n")
        elif case == "B6":
            self.commit_by_hand("projects/notes/x.md", handoff("X", owner="notes"))
            real = publish._git
            blob = git(self.handoffs, "rev-parse", "HEAD:projects/notes/x.md")

            def broken(folder: Path, *arguments: str, **options):
                if "cat-file" in arguments and blob in arguments:
                    return publish.subprocess.CompletedProcess([], 128, b"", b"fatal: bad")
                return real(folder, *arguments, **options)

            return mock.patch.object(publish, "_git", broken)
        elif case == "B7":
            return mock.patch.dict(os.environ, {
                name: "" for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                                      "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")})
        elif case == "B8":
            return mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"})
        elif case == "B9":
            real_network, ran = publish.network, []

            def network(settings, command: str, *arguments: str, **options):
                if command == "push" and not ran:
                    ran.append(command)
                    self.push_from_other(self.name, handoff("Theirs", owner="notes"))
                return real_network(settings, command, *arguments, **options)

            return mock.patch.object(publish, "network", network)
        return contextlib.nullcontext()


def each(*commands: str):
    """Run a test for each command, each time in a new vault."""
    def decorate(test):
        def run(self) -> None:
            for number, command in enumerate(commands):
                with self.subTest(command=command):
                    if number:
                        self.doCleanups()
                        self.setUp()
                    self.prepare(command)
                    test(self, command)
        run.__name__, run.__doc__ = test.__name__, test.__doc__
        return run
    return decorate


class SessionTests(ResultCase):
    @each(*SESSION_COMMANDS)
    def test_a2_no_vault(self, command: str) -> None:
        del os.environ["LORELOOM_VAULT"]
        self.check("A2", command, self.run_command(command), "No vault found")
        self.assertEqual(self.everything(), self.before)

    @each(*SESSION_COMMANDS)
    def test_a3_a_writer_that_is_not_listed_or_handoffs_off(self, command: str) -> None:
        for old, new in (('"Demo-App", "notes"', ""), ("enabled = true", "enabled = false")):
            self.configure(old, new)
            self.check("A3", command, self.run_command(command), "refused")
            self.assertEqual(self.everything(), self.before)
            self.configure(new or "repositories = []", old if new else f"repositories = [{old}]")

    @each(*SESSION_COMMANDS)
    def test_a4_a_wrong_input(self, command: str) -> None:
        self.draft.write_text("## Goal\n", encoding="utf-8")
        wrong = {"path": str(self.app / "a.txt")} if command == "pickup" else {"page": "a.txt"}
        self.check("A4", command, self.run_command(command, **wrong))
        self.assertEqual(self.everything(), self.before)

    @each(*SESSION_COMMANDS)
    def test_a4_a_wrong_setting(self, command: str) -> None:
        self.configure("enabled = true", "enabled = 7")
        self.check("A4", command, self.run_command(command), "handoffs.enabled")
        self.assertEqual(self.everything(), self.before)

    @each(*SESSION_COMMANDS)
    def test_a5_a_secret_in_the_own_text(self, command: str) -> None:
        self.draft.write_text(self.draft.read_text() + SECRET, encoding="utf-8")
        # A newer change on the remote does not arrive with a refused record.
        self.push_from_other("projects/notes/new.md", handoff("New", owner="notes"))
        self.check("A5", command, self.run_command(
            command, by=SECRET, page=f"Wiki/concepts/{SECRET}"), "api-key")
        self.assertEqual(self.everything(), self.before)

    def test_a6_the_record_exists(self) -> None:
        self.prepare("write")
        self.assertEqual(self.run_command("write").code, 0)
        self.before = self.everything()
        result = self.run_command("write")
        self.check("A6", "write", result, "exists")
        self.assertEqual(self.everything(), self.before)

    @each("pickup", "close")
    def test_a6_a_record_that_no_command_made(self, command: str) -> None:
        status = "open" if command == "pickup" else "picked-up"
        name = "projects/notes/hand.md"
        self.path = write(self.handoffs, name, handoff("Hand", owner="notes", status=status))
        self.before = self.everything()
        self.check("A6", command, self.run_command(command),
                   "no command made", f"git -C Handoffs add {name}", "commit")
        self.assertEqual(self.everything(), self.before)
        git(self.handoffs, "add", name)
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.assertEqual(self.run_command(command).code, 0)

    @each("pickup", "close")
    def test_a6_a_held_record(self, command: str) -> None:
        self.path.write_text(self.path.read_text() + "edit\n", encoding="utf-8")
        self.push_from_other(self.name, handoff("Theirs", owner="notes"))
        self.before = self.everything()
        self.check("A6", command, self.run_command(command), "conflict")
        self.assertEqual(self.everything(), self.before)

    @each("pickup", "close")
    def test_a6_a_file_that_changes_during_the_command(self, command: str) -> None:
        real = os.rename

        def rename(source, target, **options):
            if Path(source) == self.path:
                self.path.write_text("saved in Obsidian\n", encoding="utf-8")
            real(source, target, **options)

        with mock.patch.object(os, "rename", rename):
            self.check("A6", command, self.run_command(command), "changed")
        self.assertEqual(self.path.read_text(), "saved in Obsidian\n")

    @each("pickup", "close")
    def test_a7_a_wrong_status(self, command: str) -> None:
        self.assertEqual(self.run_command(command).code, 0)
        self.before = self.everything()
        self.check("A7", command, self.run_command(command), "status")
        self.assertEqual(self.everything(), self.before)

    @each("pickup", "close")
    def test_a7_a_wrong_status_on_the_remote_leaves_the_checkout(self, command: str) -> None:
        self.push_from_other(
            self.name, self.path.read_text().replace(
                "status: open", "status: closed").replace("status: picked-up", "status: closed"))
        self.check("A7", command, self.run_command(command), "closed")
        self.assertEqual(self.everything(), self.before)

    @each(*SESSION_COMMANDS)
    def test_a8_no_lock(self, command: str) -> None:
        with mock.patch.object(vaultlib, "LOCK_SECONDS", 0.1):
            with vaultlib.handoffs_lock(vaultlib.handoff_settings(self.vault)):
                self.check("A8", command, self.run_command(command), "another handoff command")
        self.assertEqual(self.everything(), self.before)

    @each(*SESSION_COMMANDS)
    def test_a8_no_usable_checkout(self, command: str) -> None:
        git(self.handoffs, "checkout", "--quiet", "-b", "draft")
        self.check("A8", command, self.run_command(command), "draft")

    @each(*SESSION_COMMANDS)
    def test_a8_the_disk_is_full(self, command: str) -> None:
        real = publish._write_file

        def full(path: Path, data: bytes) -> None:
            if path.name.startswith("new-"):
                raise OSError(28, "No space left on device")
            real(path, data)

        with mock.patch.object(publish, "_write_file", full):
            self.check("A8", command, self.run_command(command), "No space")
        self.assertEqual(self.everything(), self.before)

    @each(*SESSION_COMMANDS)
    def test_b1_published(self, command: str) -> None:
        self.check("B1", command, self.run_command(command))
        self.assertEqual(self.published_text(), self.path.read_text().strip())

    def published_text(self) -> str:
        return git(self.remote, "show", f"handoffs:{self.name}")

    @each(*SESSION_COMMANDS)
    def test_b2_published_and_another_record_has_a_problem(self, command: str) -> None:
        with self.cause("B2"):
            self.check("B2", command, self.run_command(command), "note:", "held.md", "conflict")
        self.assertEqual(self.published_text(), self.path.read_text().strip())

    def saved_not_published(case: str, *words: str):  # noqa: N805 - it makes test methods
        @each(*SESSION_COMMANDS)
        def test(self, command: str) -> None:
            remote = git(self.remote, "rev-parse", "handoffs")
            with self.cause(case):
                self.check(case, command, self.run_command(command), *words)
            if case != "B9":
                self.assertEqual(git(self.remote, "rev-parse", "handoffs"), remote)
        return test

    test_b3_the_remote_is_refused = saved_not_published("B3", "remote-privacy")
    test_b4_a_secret_in_an_earlier_commit = saved_not_published("B4", "leak.md", "api-key")
    test_b5_a_wrong_file_in_an_earlier_commit = saved_not_published("B5", "README.md")
    test_b6_git_cannot_read_a_commit = saved_not_published("B6", "cannot read", "bad")
    test_b7_git_cannot_commit = saved_not_published("B7")
    test_b8_no_answer = saved_not_published("B8")
    test_b9_a_conflict_with_the_own_record = saved_not_published("B9", "conflict")

    @each(*SESSION_COMMANDS)
    def test_several_cases_have_one_code_and_every_problem_is_named(self, command: str) -> None:
        with self.cause("B4"), self.cause("B5"), self.cause("B3"):
            result = self.run_command(command)
        self.check("B3", command, result, "remote-privacy", "README.md", "leak.md")

    @each(*SESSION_COMMANDS)
    def test_a_secret_and_a_wrong_file(self, command: str) -> None:
        with self.cause("B4"), self.cause("B5"):
            self.check("B5", command, self.run_command(command), "README.md", "leak.md")

    @each(*SESSION_COMMANDS)
    def test_without_auto_push_the_result_is_always_written(self, command: str) -> None:
        self.configure("auto_push = true", "auto_push = false")
        for case in ("B3", "B4", "B5"):
            self.cause(case)
        head = commits(self.handoffs)
        with self.cause("B8"), mock.patch.object(
            publish, "network", side_effect=AssertionError("network")
        ):
            result = self.run_command(command)
        self.assertEqual(result.code, 0, result)
        self.assertEqual(result.out.splitlines(), [
            self.path.as_posix(), "written on this computer (auto_push is off)"])
        self.assertTrue(self.is_changed(command))
        self.assertEqual(commits(self.handoffs), head)
        self.configure("auto_push = false", "auto_push = true")

    @each("pickup", "close")
    def test_an_edit_of_a_person_stays_and_is_not_published(self, command: str) -> None:
        self.path.write_text(self.path.read_text() + "my note\n", encoding="utf-8")
        self.check("B1", command, self.run_command(command))
        self.assertIn("my note\n", self.path.read_text())
        self.assertNotIn("my note", self.published_text())
        self.assertIn(
            "status: " + {"pickup": "picked-up", "close": "closed"}[command],
            self.published_text())

    @each("pickup")
    def test_a_handoff_that_arrives_can_be_picked_up(self, command: str) -> None:
        self.name = "projects/notes/arrives.md"
        self.path = self.handoffs / self.name
        self.push_from_other(self.name, handoff("Arrives", owner="notes"))
        self.check("B1", command, self.run_command(command))
        self.assertEqual(self.published_text(), self.path.read_text().strip())


class SetupResultTests(ResultCase):
    def setUp(self) -> None:
        super().setUp()
        git(self.vault, "worktree", "remove", "Handoffs")

    def check_setup(self, case: str, *words: str, ready: bool = True) -> Result:
        result = self.run_tool("setup", cwd=self.vault)
        self.check(case, "setup", result, *words)
        self.assertEqual(self.handoffs.is_dir(), ready)
        return result

    def test_b1_ready_and_published(self) -> None:
        self.assertIn("pushed to handoffs", self.check_setup("B1").out)
        self.assertIn("pushed to handoffs", self.check_setup("B1").out)

    def test_a2_no_vault(self) -> None:
        del os.environ["LORELOOM_VAULT"]
        self.check("A2", "setup", self.run_tool("setup", cwd=self.root))

    def test_a3_handoffs_off(self) -> None:
        self.configure("enabled = true", "enabled = false")
        self.check_setup("A3", ready=False)

    def test_a4_a_wrong_setting(self) -> None:
        self.configure('"Owner/vault"', '"a@github.com/owner/vault"')
        self.check_setup("A4", "private_remote", ready=False)

    def test_a8_a_folder_that_cannot_be_used(self) -> None:
        write(self.vault, "Handoffs/mine.md", "x\n")
        self.check_setup("A8", "Handoffs")

    def test_a8_no_lock(self) -> None:
        with mock.patch.object(vaultlib, "LOCK_SECONDS", 0.1):
            with vaultlib.handoffs_lock(vaultlib.handoff_settings(self.vault)):
                self.check_setup("A8", "another handoff command", ready=False)

    def test_b3_a_refused_remote_still_gives_a_checkout(self) -> None:
        git(self.vault, "remote", "set-url", "origin", OTHER_ADDRESS)
        for push in ("true", "false"):
            with self.subTest(auto_push=push):
                self.configure("auto_push = true", f"auto_push = {push}")
                self.record_git_calls()
                with mock.patch.dict(os.environ, self.environment):
                    self.check_setup("B3", "remote-privacy", "is ready")
                calls = self.calls.read_text(encoding="utf-8")
                for word in ('"fetch"', '"ls-remote"', '"push"'):
                    self.assertNotIn(word, calls)
                self.calls.unlink()
                self.configure(f"auto_push = {push}", "auto_push = true")

    def test_b4_to_b6_a_commit_with_a_problem(self) -> None:
        for case, words in (("B4", "api-key"), ("B5", "README.md"), ("B6", "cannot read")):
            with self.subTest(case=case):
                self.assertEqual(self.run_tool("setup", cwd=self.vault).code, 0)
                with self.cause(case):
                    self.check_setup(case, words)
                git(self.handoffs, "reset", "--quiet", "--hard", "origin/handoffs")

    def test_b7_and_b8_the_push_comes_later(self) -> None:
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        git(self.vault, "update-ref", "-d", "refs/remotes/origin/handoffs")
        git(self.vault, "update-ref", "-d", "refs/heads/handoffs")
        for case in ("B7", "B8"):
            with self.subTest(case=case), self.cause(case):
                self.assertIn("later", self.check_setup(case).out)
        self.assertIn("pushed to handoffs", self.check_setup("B1").out)

    def test_b9_a_held_record_is_only_a_note(self) -> None:
        self.assertEqual(self.run_tool("setup", cwd=self.vault).code, 0)
        with self.cause("B2"):
            self.assertEqual(self.write_session("Other").code, 0)
            self.check_setup("B2", "held.md")

    def test_without_auto_push_and_without_a_remote_nothing_is_contacted(self) -> None:
        self.configure("auto_push = true", "auto_push = false")
        self.configure('"Owner/vault"', '""')
        self.record_git_calls()
        with mock.patch.dict(os.environ, self.environment):
            result = self.run_tool("setup", cwd=self.vault)
        self.assertEqual((result.code, result.err), (0, ""))
        calls = self.calls.read_text(encoding="utf-8")
        for word in ('"fetch"', '"ls-remote"', '"push"', '"commit-tree"'):
            self.assertNotIn(word, calls)


STATE = {"summary": "Run.", "processed": [], "pending": [], "failures": [], "carry_over": [],
         "ignored": []}


class BotCase(ResultCase):
    """The bot has one handoff of an earlier run, r1."""

    def setUp(self) -> None:
        super().setUp()
        self.state = write(self.root, "run-state.json", json.dumps(STATE))
        self.assertEqual(self.end("r1").code, 0)
        self.now += timedelta(hours=1)

    def start(self, run_id: str = "r2", bot: str = "demo-bot") -> Result:
        return self.run_tool("start-run", "--bot", bot, "--run-id", run_id, cwd=self.vault)

    def end(self, run_id: str = "r2", bot: str = "demo-bot") -> Result:
        return self.run_tool("end-run", "--bot", bot, "--run-id", run_id, "--state",
                             str(self.state), cwd=self.vault)

    def file(self, run_id: str) -> Path:
        (path,) = (self.handoffs / "bots/demo-bot").glob(f"*-{run_id}.md")
        return path

    def files(self, run_id: str) -> list[Path]:
        return list((self.handoffs / "bots/demo-bot").glob(f"*-{run_id}.md"))

    def status(self, run_id: str) -> tuple[str, str | None]:
        metadata = tool.records.read(self.file(run_id).read_bytes())[0]
        return metadata["status"], metadata.get("picked_up_by")

    @staticmethod
    def listed(result: Result) -> list[str]:
        """Return the run ID of each handoff in the last line."""
        names = json.loads(result.out.splitlines()[-1])["handoffs"]
        return [name.rpartition("-")[2].removesuffix(".md") for name in names]

    def hide_run_state(self, *places: str) -> None:
        """Put a file where the folder of the run state must be."""
        folders = {"git": self.vault / ".git/loreloom/runs", "vault": self.vault / ".loreloom"}
        for place in places:
            folder = folders[place]
            if folder.is_dir():
                folder.rename(self.root / f"moved-{place}")
            folder.write_text("", encoding="utf-8")


class EndRunTests(BotCase):
    def check_end(self, case: str, *words: str, result: Result | None = None) -> str:
        result = result or self.end()
        self.check(case, "end-run", result)
        self.assertEqual(len(result.out.splitlines()), 1, result)
        line = result.out.strip()
        name = f"Handoffs/bots/demo-bot/{self.now:%Y%m%dT%H%M%SZ}-demo-bot-r2.md"
        if case in ("B1", "B2"):
            self.assertEqual(line, f"handoff: pushed {name}")
        else:
            code = results.code(case, "end-run")
            saved = "saved, not published" if case.startswith("B") else "not saved"
            self.assertTrue(line.startswith(f"handoff: FAILED (exit {code}) {saved}: "), line)
        for word in words:
            self.assertIn(word, line if case not in ("B1", "B2") else result.err)
        self.assertEqual(len(self.files("r2")), int(case.startswith("B")))
        return line

    def test_a2_no_vault(self) -> None:
        del os.environ["LORELOOM_VAULT"]
        result = self.run_tool("end-run", "--bot", "demo-bot", "--run-id", "r2", "--state",
                               str(self.state), cwd=self.root)
        self.check_end("A2", "No vault found", result=result)

    def test_a3_a_bot_that_is_not_listed_or_handoffs_off(self) -> None:
        self.check_end("A3", "moss", result=self.end(bot="moss"))
        self.configure("enabled = true", "enabled = false")
        self.check_end("A3", "disabled")

    def test_a4_a_wrong_state_file(self) -> None:
        self.state.write_text(json.dumps(STATE | {"summary": 7}), encoding="utf-8")
        self.assertIn("run-state.json", self.check_end("A4"))

    def test_a5_a_secret_in_the_state_file(self) -> None:
        self.state.write_text(json.dumps(STATE | {"pending": [SECRET]}), encoding="utf-8")
        self.check_end("A5", "api-key", "run-state.json")

    def test_a5_a_secret_elsewhere_does_not_name_the_state_file(self) -> None:
        self.configure('"garden-digest"', f'"{SECRET}"')
        self.assertNotIn("run-state.json", self.check_end("A5", "api-key"))

    def test_a6_an_ended_run_also_with_a_wrong_state_file(self) -> None:
        for text in (json.dumps(STATE), "{", json.dumps(STATE | {"pending": [SECRET]})):
            self.state.write_text(text, encoding="utf-8")
            result = self.end("r1")
            self.check("A6", "end-run", result)
            self.assertIn("r1 already has the handoff", result.out)

    def test_a8_no_lock_checkout_or_space(self) -> None:
        with mock.patch.object(vaultlib, "LOCK_SECONDS", 0.1):
            with vaultlib.handoffs_lock(vaultlib.handoff_settings(self.vault)):
                self.check_end("A8", "another handoff command")
        with mock.patch.object(publish.Engine, "_replace", side_effect=vaultlib.ToolError(
                "cannot write x: No space left on device")):
            self.check_end("A8", "No space")
        git(self.handoffs, "checkout", "--quiet", "-b", "draft")
        self.check_end("A8", "draft")

    def test_b1_published(self) -> None:
        self.check_end("B1")

    def test_b2_published_and_another_record_has_a_problem(self) -> None:
        with self.cause("B2"):
            self.check_end("B2", "held.md")

    def test_saved_and_not_published(self) -> None:
        for case, word in (("B3", "remote-privacy"), ("B4", "leak.md"), ("B5", "README.md"),
                           ("B6", "cannot read"), ("B7", ""), ("B8", "")):
            with self.subTest(case=case):
                self.doCleanups()
                self.setUp()
                self.assertEqual(self.listed(self.start()), ["r1"])
                with self.cause(case):
                    self.check_end(case, word)
                # The handoff that this run continued is closed, and nothing is lost.
                self.assertEqual(self.status("r1"), ("closed", "r2"))

    def test_b9_a_conflict_with_the_own_record(self) -> None:
        self.name = f"bots/demo-bot/{self.now:%Y%m%dT%H%M%SZ}-demo-bot-r2.md"
        theirs = handoff("Theirs", kind="run", owner="demo-bot")
        real_push = self.push_from_other
        self.push_from_other = lambda name, _text: real_push(name, theirs)
        with self.cause("B9"):
            self.check_end("B9", "conflict")

    def test_without_auto_push_it_is_written(self) -> None:
        self.configure("auto_push = true", "auto_push = false")
        with self.cause("B3"), self.cause("B8"):
            result = self.end()
        self.assertEqual(result.code, 0, result)
        self.assertRegex(result.out, r"\Ahandoff: written Handoffs/bots/demo-bot/\S+-r2\.md "
                         r"on this computer \(auto_push is off\)\n\Z")


class StartRunTests(BotCase):
    def check_start(self, case: str, listed: list[str], reason: str | None = None) -> Result:
        result = self.start()
        self.check(case, "start-run", result)
        self.assertEqual(self.listed(result), listed)
        self.assertEqual("no prior state" in result.out, reason is not None, result)
        if reason:
            self.assertIn(f"no prior state: {reason}\n", result.out)
        return result

    def test_a2_no_vault(self) -> None:
        del os.environ["LORELOOM_VAULT"]
        self.check("A2", "start-run", self.run_tool(
            "start-run", "--bot", "demo-bot", "--run-id", "r2", cwd=self.root))

    def test_a3_and_a4_a_wrong_bot_or_name(self) -> None:
        self.check("A3", "start-run", self.start(bot="moss"))
        self.check("A4", "start-run", self.start("a/b"))

    def test_a5_a_secret_in_the_name_of_the_run(self) -> None:
        self.check("A5", "start-run", self.start(SECRET))

    def test_a6_an_ended_run_changes_nothing(self) -> None:
        self.push_from_other("projects/notes/new.md", handoff("New", owner="notes"))
        before = self.everything()
        result = self.start("r1")
        self.check("A6", "start-run", result)
        self.assertIn("r1-2", result.err)
        self.assertEqual(self.everything(), before)

    def test_a8_no_lock_or_no_checkout(self) -> None:
        with mock.patch.object(vaultlib, "LOCK_SECONDS", 0.1):
            with vaultlib.handoffs_lock(vaultlib.handoff_settings(self.vault)):
                self.check("A8", "start-run", self.start())
        git(self.handoffs, "checkout", "--quiet", "-b", "draft")
        self.check("A8", "start-run", self.start())

    def test_b1_the_list_is_marked_and_published(self) -> None:
        self.check_start("B1", ["r1"])
        self.assertEqual(self.status("r1"), ("picked-up", "r2"))
        name = self.file("r1").relative_to(self.handoffs).as_posix()
        self.assertIn("picked-up", git(self.remote, "show", f"handoffs:{name}"))

    def test_b2_another_record_with_a_problem_is_a_note(self) -> None:
        with self.cause("B2"):
            self.assertIn("held.md", self.check_start("B2", ["r1"]).err)

    def test_a_state_that_is_not_current_is_no_prior_state(self) -> None:
        problem = "a commit that is not pushed has a problem"
        for case, reason in (("B3", "the remote is refused"), ("B4", problem), ("B5", problem),
                             ("B6", problem), ("B8", "fetch failed")):
            with self.subTest(case=case):
                self.doCleanups()
                self.setUp()
                with self.cause(case):
                    self.check_start(case, [], reason)
                self.assertEqual(self.status("r1"), ("open", None))

    def test_a_pickup_that_is_not_published_is_a_warning(self) -> None:
        real = publish.network

        def no_push(settings, command: str, *arguments: str, **options):
            if command == "push":
                return real(settings, "push", "--bad-option")
            return real(settings, command, *arguments, **options)

        for case, cause in (("B7", self.cause("B7")),
                            ("B8", mock.patch.object(publish, "network", no_push))):
            with self.subTest(case=case):
                with cause:
                    result = self.check_start(case, ["r1"])
                self.assertIn("note:", result.err)
                self.assertEqual(self.status("r1"), ("picked-up", "r2"))

    def test_b9_a_held_handoff_is_listed_with_a_warning(self) -> None:
        name = self.file("r1").relative_to(self.handoffs).as_posix()
        self.file("r1").write_text(self.file("r1").read_text() + "edit\n", encoding="utf-8")
        self.push_from_other(name, self.file("r1").read_text() + "theirs\n")
        self.assertIn("conflict", self.check_start("B9", ["r1"]).err)
        self.assertEqual(self.status("r1"), ("open", None))

    def test_a_repeat_gives_the_same_list_without_an_answer(self) -> None:
        for listed in (["r1"], []):
            with self.subTest(listed=listed):
                self.doCleanups()
                self.setUp()
                if not listed:
                    self.start("r0")
                    self.assertEqual(self.end("r0").code, 0)
                    self.start("r00")
                    self.file("r0").write_text(
                        self.file("r0").read_text().replace("picked-up", "closed"))
                    git(self.handoffs, "commit", "--quiet", "--all", "--message", "closed")
                self.check_start("B1", listed)
                for case in ("B3", "B8", "B5"):
                    with self.cause(case):
                        result = self.check_start(case, listed)
                    self.assertIn("note:", result.err)
                    git(self.vault, "remote", "set-url", "origin", transport.PRIVATE_ADDRESS)
                with self.cause("B8"):
                    self.assertNotIn("no prior state", self.end().out)
                self.assertNotIn("no prior state", self.file("r2").read_text())

    def test_the_list_stays_after_another_run_picked_it_up(self) -> None:
        self.check_start("B1", ["r1"])
        self.assertEqual(self.listed(self.start("r3")), ["r1"])
        self.assertEqual(self.status("r1"), ("picked-up", "r3"))
        with self.cause("B8"):
            self.check_start("B8", ["r1"])
        # r2 does not hold it any more, so r2 does not close it.
        self.assertEqual(self.end("r2").code, 0)
        self.assertEqual(self.status("r1"), ("picked-up", "r3"))
        self.assertEqual(self.end("r3").code, 0)
        self.assertEqual(self.status("r1"), ("closed", "r3"))

    def test_a_closed_handoff_is_not_opened_again(self) -> None:
        self.check_start("B1", ["r1"])
        self.start("r3")
        self.end("r3")
        self.assertEqual(self.status("r1"), ("closed", "r3"))
        self.assertIn("r1", self.listed(self.start("r2")))
        self.assertEqual(self.status("r1"), ("closed", "r3"))

    def test_a_list_that_was_not_printed_goes_to_the_next_run(self) -> None:
        with mock.patch.object(tool.recall, "build_brief", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.start()
        self.assertEqual(self.status("r1"), ("picked-up", "r2"))
        self.assertEqual(self.end().code, 0)
        self.assertEqual(self.status("r1"), ("picked-up", "r2"))
        self.assertEqual(self.listed(self.start("r3")), ["r1", "r2"])

    def test_nothing_is_picked_up_when_the_run_state_cannot_be_written(self) -> None:
        self.hide_run_state("git", "vault")
        self.check_start("B1", [], "the run state cannot be written")
        self.assertEqual(self.status("r1"), ("open", None))

    def test_one_place_for_the_run_state_is_enough(self) -> None:
        for place in ("git", "vault"):
            with self.subTest(place=place):
                self.doCleanups()
                self.setUp()
                self.hide_run_state(place)
                self.check_start("B1", ["r1"])
                with self.cause("B8"):
                    self.check_start("B8", ["r1"])
                self.assertEqual(self.end().code, 0)
                self.assertEqual(self.status("r1"), ("closed", "r2"))

    def test_the_newer_run_state_counts(self) -> None:
        with self.cause("B8"):
            self.check_start("B8", [], "fetch failed")
        self.hide_run_state("git")
        self.check_start("B1", ["r1"])
        (self.vault / ".git/loreloom/runs").unlink()
        (self.root / "moved-git").rename(self.vault / ".git/loreloom/runs")
        with self.cause("B8"):
            self.check_start("B8", ["r1"])

    def test_the_run_state_is_the_same_in_another_worktree(self) -> None:
        self.check_start("B1", ["r1"])
        git(self.vault, "worktree", "remove", "Handoffs")
        linked = self.root / "linked"
        git(self.vault, "worktree", "add", "--quiet", "-b", "bot-work", str(linked))
        write(linked, "pyproject.toml", (self.vault / "pyproject.toml").read_text())
        os.environ["LORELOOM_VAULT"] = str(linked)
        self.vault = linked  # The bot runs in this checkout.
        self.handoffs = linked / "Handoffs"
        with self.cause("B8"):
            self.check_start("B8", ["r1"])
        self.assertEqual(self.end().code, 0)
        self.assertEqual(self.status("r1"), ("closed", "r2"))

    def test_a_run_that_an_older_version_started_continues(self) -> None:
        self.check_start("B1", ["r1"])
        name = f"Handoffs/{self.file('r1').relative_to(self.handoffs).as_posix()}"
        (self.vault / ".git/loreloom/runs/demo-bot/r2.json").unlink()
        write(self.vault, ".loreloom/runs/demo-bot/r2.json", json.dumps(
            {"vault_commit": "a" * 40, "picked_up": [name], "no_prior_state": None}))
        with self.cause("B8"):
            self.check_start("B8", ["r1"])
        self.assertEqual(self.end().code, 0)
        self.assertEqual(self.status("r1"), ("closed", "r2"))
        self.assertIn("a" * 40, self.file("r2").read_text())

    def test_a_handoff_that_somebody_wrote_by_hand_is_listed_and_not_published(self) -> None:
        text = self.file("r1").read_text().replace('"r1"', '"hand"')
        path = write(self.handoffs, "bots/demo-bot/1-hand.md", text)
        result = self.check_start("B1", ["hand", "r1"])
        self.assertIn("no command made bots/demo-bot/1-hand.md", result.err)
        self.assertEqual(path.read_text(), text)
        self.assertEqual(self.end().code, 0)
        self.assertEqual(path.read_text(), text)
        self.assertNotIn("1-hand.md", git(self.remote, "ls-tree", "-r", "--name-only", "handoffs"))
        self.assertEqual(self.listed(self.start("r3")), ["hand", "r2"])

    def test_a_refused_end_is_published_once_by_the_next_start(self) -> None:
        self.check_start("B1", ["r1"])
        with self.cause("B3"):
            self.assertEqual(self.end().code, 5)
        git(self.vault, "remote", "set-url", "origin", transport.PRIVATE_ADDRESS)
        self.assertEqual(self.listed(self.start("r3")), ["r2"])
        name = self.file("r2").relative_to(self.handoffs).as_posix()
        added = git(self.remote, "log", "--diff-filter=A", "--format=%h", "handoffs", "--", name)
        self.assertEqual(len(added.splitlines()), 1)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")


class SyncResultTests(ResultCase):
    def setUp(self) -> None:
        super().setUp()
        self.prepare("pickup")

    def check_sync(self, case: str, *words: str) -> Result:
        real = loreloom.main
        with mock.patch.object(loreloom, "main", lambda words: real(words[1:])):
            result = self.run_tool("sync", cwd=self.root)
        self.check(case, "sync", result)
        for word in words:
            self.assertIn(word, result.out + result.err)
        return result

    def test_a_cases(self) -> None:
        with mock.patch.object(vaultlib, "LOCK_SECONDS", 0.1):
            with vaultlib.handoffs_lock(vaultlib.handoff_settings(self.vault)):
                self.check_sync("A8", "another handoff command")
        self.configure('"Owner/vault"', '"a@github.com/owner/vault"')
        self.check_sync("A4", "private_remote")
        self.configure("enabled = true", "enabled = false")
        self.check_sync("A3", "disabled")
        del os.environ["LORELOOM_VAULT"]
        self.check_sync("A2", "No vault found")

    def test_b1_every_record_is_published(self) -> None:
        self.check_sync("B1", "published")

    def test_each_problem_has_its_code(self) -> None:
        for case, word in (("B3", "remote-privacy"), ("B4", "leak.md"), ("B5", "README.md"),
                           ("B6", "cannot read"), ("B7", ""), ("B8", "")):
            with self.subTest(case=case):
                self.doCleanups()
                self.setUp()
                if case == "B7":
                    with self.cause("B3"):
                        self.assertEqual(self.run_command("pickup").code, 5)
                    git(self.vault, "remote", "set-url", "origin", transport.PRIVATE_ADDRESS)
                with self.cause(case):
                    self.check_sync(case, word)

    def test_b9_a_held_record(self) -> None:
        with self.cause("B2"):
            self.check_sync("B9", "held.md", "conflict")

    def test_c1_a_file_that_is_not_published(self) -> None:
        self.path.write_text(self.path.read_text() + "edit\n", encoding="utf-8")
        self.check_sync("C1", self.name)

    def test_the_most_important_problem_gives_the_code(self) -> None:
        self.path.write_text(self.path.read_text() + "edit\n", encoding="utf-8")
        with self.cause("B2"):
            self.check_sync("B9", "held.md", self.name)
        with self.cause("B4"):
            self.check_sync("B4", "leak.md")


class ZCompletenessTests(unittest.TestCase):
    """It runs last, because its name is last in this module."""

    COMMANDS = {"session": SESSION_COMMANDS, "setup": ("setup",), "end-run": ("end-run",),
                "start-run": ("start-run",), "sync": ("sync",)}

    def test_each_case_has_a_code_for_each_command(self) -> None:
        for case in results.CASES:
            for command in results.COMMANDS:
                results.code(case, command)
        with self.assertRaises(KeyError):
            results.code("B99", "session")

    @unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
    def test_each_row_has_a_test(self) -> None:
        if not COVERED:
            self.skipTest("the other classes of this module did not run")
        missing = [
            (case, command) for row, commands in self.COMMANDS.items() for command in commands
            for case in results.CASES
            if results.TABLE[case][row] is not None and (case, None) not in LATER
            and (case, command) not in COVERED
            and (case, command) not in {("A7", "write"), ("B9", "setup")}
        ]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
