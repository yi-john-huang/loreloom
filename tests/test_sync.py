"""A person resolves a held handoff with one command."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import unittest
from unittest import mock

from tests import test_handoff_transport as transport
from tests import test_results as shared
from tests.vault_fixtures import git, handoff, write

SECRET = shared.SECRET
NAME = "projects/notes/20261228T090000Z-codex-first.md"
THEIRS = handoff("Theirs", owner="notes")


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class SyncCase(shared.ResultCase):
    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.write_session().code, 0)
        self.path = self.handoffs / NAME
        self.old = self.path.read_text(encoding="utf-8")
        self.name = NAME

    def sync(self, *arguments: str, code: int = 0) -> str:
        with mock.patch.object(shared.tool, "_now", lambda: self.now):
            result = self.run_command_line("sync", *arguments)
        self.assertEqual(result.code, code, result)
        self.assertNotIn("Traceback", result.err)
        self.assertNotIn(SECRET, result.out + result.err)
        return result.out + result.err

    def run_command_line(self, *arguments: str) -> shared.Result:
        real = shared.loreloom.main
        with mock.patch.object(shared.loreloom, "main", lambda words: real(words[1:])):
            return self.run_tool(*arguments, cwd=self.vault)

    def keep(self, side: str, name: str = NAME, code: int = 0) -> str:
        return self.sync("--keep", side, f"Handoffs/{name}", code=code)

    def make_conflict(self, theirs: str = THEIRS) -> str:
        """Pick the handoff up offline, while the other computer changes it."""
        with self.cause("B8"):
            self.assertEqual(
                self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
        self.push_from_other(NAME, theirs)
        text = self.sync(code=6)
        self.assertIn("conflict", text)
        self.mine = self.path.read_text(encoding="utf-8")
        self.assertIn("picked-up", self.mine)
        return text

    def published(self, name: str = NAME) -> str:
        return git(self.remote, "show", f"handoffs:{name}") + "\n"

    def held(self) -> list[str]:
        return list(json.loads((self.vault / ".git/loreloom/state.json").read_text())["held"])

    def moved(self) -> str:
        return "\n---\n".join(
            path.read_text(encoding="utf-8")
            for path in (self.vault / ".git/loreloom/moved").glob("*"))

    def assert_settled(self, text: str, name: str = NAME) -> None:
        self.assertEqual(self.held(), [])
        self.assertEqual((self.handoffs / name).read_text(encoding="utf-8"), text)
        self.assertEqual(self.published(name), text)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assertEqual(git(self.handoffs, "rev-parse", "HEAD^{tree}"),
                         git(self.remote, "rev-parse", "handoffs^{tree}"))


class ReportTests(SyncCase):
    def test_nothing_to_do(self) -> None:
        text = self.sync()
        self.assertIn("published", text)
        self.assertRegex(text, r"last fetch: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
        self.assertRegex(text, r"last push: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")

    def test_records_that_wait_are_published(self) -> None:
        with self.cause("B3"):
            self.now += shared.timedelta(hours=1)
            self.assertEqual(self.write_session("Second").code, 5)
        git(self.vault, "remote", "set-url", "origin", transport.PRIVATE_ADDRESS)
        self.push_from_other("projects/notes/new.md", THEIRS)
        self.sync()
        second = "projects/notes/20261228T100000Z-codex-second.md"
        self.assertEqual(self.published(second), (self.handoffs / second).read_text())
        self.assertTrue((self.handoffs / "projects/notes/new.md").is_file())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_files_that_sync_does_not_publish_are_named_and_stay(self) -> None:
        self.push_from_other("projects/notes/gone.md", THEIRS)
        self.sync()
        edited = self.old + "my edit\n"
        self.path.write_text(edited, encoding="utf-8")
        (self.handoffs / "projects/notes/gone.md").unlink()
        write(self.handoffs, "projects/notes/hand.md", THEIRS)
        write(self.handoffs, "projects/notes/photo.png", "x")
        git(self.handoffs, "add", "projects/notes/photo.png")
        before = self.everything()
        text = self.sync(code=2)
        for name, word in ((NAME, "edit"), ("projects/notes/gone.md", "deleted"),
                           ("projects/notes/hand.md", "no command made"),
                           ("projects/notes/photo.png", "not a record")):
            (line,) = [line for line in text.splitlines() if name in line]
            self.assertIn(word, line)
        self.assertEqual(self.everything(), before)

    def test_the_message_names_both_versions_and_both_answers(self) -> None:
        text = self.make_conflict()
        for part in (f"Handoffs/{NAME}", f"`git -C Handoffs show HEAD:{NAME}`",
                     f"`loreloom sync --keep mine Handoffs/{NAME}`",
                     f"`loreloom sync --keep remote Handoffs/{NAME}`"):
            self.assertIn(part, text)
        self.assertEqual(git(self.handoffs, "show", f"HEAD:{NAME}") + "\n", THEIRS)

    def test_a_refused_remote_changes_no_file_and_no_state(self) -> None:
        self.make_conflict()
        git(self.vault, "remote", "set-url", "origin", shared.OTHER_ADDRESS)
        state = (self.vault / ".git/loreloom/state.json").read_bytes()
        before = self.everything()
        for arguments in ((), ("--keep", "mine", f"Handoffs/{NAME}"),
                          ("--keep", "remote", f"Handoffs/{NAME}")):
            self.assertIn("remote-privacy", self.sync(*arguments, code=5))
            self.assertEqual(self.everything(), before)
            self.assertEqual((self.vault / ".git/loreloom/state.json").read_bytes(), state)

    def test_without_auto_push_nothing_changes(self) -> None:
        self.make_conflict()
        self.configure("auto_push = true", "auto_push = false")
        self.path.write_text("edit\n", encoding="utf-8")

        def everything() -> dict:
            return self.snapshot(self.vault)

        before = everything()
        self.record_git_calls()
        with mock.patch.dict(os.environ, {
            "PATH": self.environment["PATH"], "GIT_CALLS": str(self.calls),
        }):
            self.assertIn("auto_push is off", self.sync())
            self.assertIn("auto_push", self.keep("mine", code=2))
        self.assertEqual(everything(), before)
        calls = self.calls.read_text(encoding="utf-8") if self.calls.exists() else ""
        for word in ('"fetch"', '"ls-remote"', '"push"'):
            self.assertNotIn(word, calls)

    def test_a_remote_without_an_answer_changes_nothing(self) -> None:
        self.make_conflict()
        before = self.everything()
        with self.cause("B8"):
            self.keep("remote", code=6)
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.held(), [NAME])


class KeepRemoteTests(SyncCase):
    def test_the_remote_version_replaces_the_file_and_every_older_version(self) -> None:
        for staged in (False, True):
            with self.subTest(staged=staged):
                self.doCleanups()
                self.setUp()
                self.make_conflict()
                if staged:
                    write(self.handoffs, NAME, "staged edit\n")
                    git(self.handoffs, "add", NAME)
                    write(self.handoffs, NAME, "unstaged edit\n")
                text = self.keep("remote")
                self.assert_settled(THEIRS)
                last = "unstaged edit\n" if staged else self.mine
                self.assertIn(last, self.moved())
                if staged:
                    self.assertIn("staged edit\n", self.moved())
                self.assertIn(".git/loreloom/moved", text)
                self.assertIn("30 days", text)
                # No later command brings an older version back.
                self.now += shared.timedelta(hours=1)
                self.assertEqual(self.write_session("Later").code, 0)
                self.assertEqual(self.published(), THEIRS)

    def test_an_offline_commit_that_is_not_held_is_dropped(self) -> None:
        with self.cause("B8"):
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
            self.now += shared.timedelta(hours=1)
            self.assertEqual(self.write_session("Second").code, 6)
        self.keep("remote")
        self.assert_settled(self.old)
        second = "projects/notes/20261228T100000Z-codex-second.md"
        self.assertEqual(self.published(second), (self.handoffs / second).read_text())
        self.assertNotIn("picked-up", git(self.remote, "log", "-p", "handoffs", "--", NAME))

    def test_an_edit_and_a_deletion_of_a_person_are_replaced(self) -> None:
        self.path.write_text("edit\n", encoding="utf-8")
        self.keep("remote")
        self.assert_settled(self.old)
        self.assertIn("edit\n", self.moved())
        self.path.unlink()
        self.keep("remote")
        self.assert_settled(self.old)

    def test_a_record_with_a_secret_that_was_never_published_is_moved_away(self) -> None:
        real = shared.vaultlib.require_clean
        self.now += shared.timedelta(hours=1)
        name = "projects/notes/20261228T100000Z-codex-second.md"
        self.draft.write_text(self.draft.read_text() + SECRET, encoding="utf-8")
        with mock.patch.object(shared.vaultlib, "require_clean", lambda *_: None):
            with self.cause("B3"):
                self.assertEqual(self.write_session("Second").code, 5)
        self.assertIs(shared.vaultlib.require_clean, real)
        git(self.vault, "remote", "set-url", "origin", transport.PRIVATE_ADDRESS)
        self.assertIn(name, self.sync(code=4))
        self.keep("remote", name)
        self.assertFalse((self.handoffs / name).exists())
        self.assertEqual(self.published(), self.old)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_file_that_nobody_shared_is_not_touched(self) -> None:
        name = "projects/notes/hand.md"
        write(self.handoffs, name, THEIRS)
        self.assertIn(name, self.keep("remote", name, code=2))
        self.assertEqual((self.handoffs / name).read_text(), THEIRS)

    def test_a_newer_remote_version_is_taken(self) -> None:
        self.make_conflict()
        newest = handoff("Newest", owner="notes")
        self.push_from_other(NAME, newest)
        self.keep("remote")
        self.assert_settled(newest)


class KeepMineTests(SyncCase):
    def test_the_text_of_the_tool_is_published_on_top(self) -> None:
        for staged in (False, True):
            with self.subTest(staged=staged):
                self.doCleanups()
                self.setUp()
                self.make_conflict()
                if staged:
                    git(self.handoffs, "add", NAME)
                self.keep("mine")
                self.assert_settled(self.mine)
                self.assertIn("Theirs", git(self.remote, "log", "-p", "handoffs", "--", NAME))

    def test_an_edit_of_a_person_stays_and_is_not_shared(self) -> None:
        self.make_conflict()
        write(self.handoffs, NAME, "staged edit\n")
        git(self.handoffs, "add", NAME)
        write(self.handoffs, NAME, "my edit\n")
        self.assertIn("edit", self.keep("mine", code=2))
        self.assertEqual(self.published(), self.mine)
        self.assertEqual(self.path.read_text(), "my edit\n")
        self.assertEqual(self.held(), [])
        # The staged version cannot come back with a commit by hand.
        self.assertEqual(git(self.handoffs, "diff", "--cached", "--name-only"), "")
        self.assertIn("staged edit\n", self.moved())

    def test_without_a_text_of_the_tool_the_person_commits_first(self) -> None:
        self.path.write_text(self.old + "mine\n", encoding="utf-8")
        self.push_from_other(NAME, THEIRS)
        self.sync(code=6)
        before = self.everything()
        text = self.keep("mine", code=2)
        self.assertIn(f"`git -C Handoffs add {NAME}`", text)
        self.assertIn("`git -C Handoffs commit", text)
        self.assertIn(f"`loreloom sync --keep mine Handoffs/{NAME}`", text)
        self.assertEqual(self.everything(), before)
        git(self.handoffs, "add", NAME)
        git(self.handoffs, "commit", "--quiet", "--message", "mine")
        self.keep("mine")
        self.assert_settled(self.old + "mine\n")

    def test_a_second_change_on_the_remote_holds_the_record_again(self) -> None:
        self.make_conflict()
        newest = handoff("Newest", owner="notes")
        self.push_from_other(NAME, newest)
        self.assertIn("conflict", self.keep("mine", code=6))
        self.assertEqual(self.held(), [NAME])
        self.assertEqual(self.published(), newest)
        self.assertEqual(self.path.read_text(), self.mine)
        self.assertEqual(git(self.handoffs, "show", f"HEAD:{NAME}") + "\n", newest)
        self.keep("mine")
        self.assert_settled(self.mine)

    def test_a_change_during_the_push_holds_the_record_again(self) -> None:
        self.make_conflict(handoff("First", owner="notes"))
        with self.cause("B9"):
            self.assertIn("conflict", self.keep("mine", code=6))
        self.assertEqual(self.held(), [NAME])
        self.assertEqual(self.path.read_text(), self.mine)
        self.keep("mine")
        self.assert_settled(self.mine)

    def test_a_deleted_file_is_refused(self) -> None:
        self.make_conflict()
        self.path.unlink()
        self.assertIn("deleted", self.keep("mine", code=2))
        self.assertEqual(self.held(), [NAME])

    def test_a_lost_state_ends_after_a_commit_by_hand(self) -> None:
        with self.cause("B3"):
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 5)
        git(self.vault, "remote", "set-url", "origin", transport.PRIVATE_ADDRESS)
        mine = self.path.read_text()
        (self.vault / ".git/loreloom/state.json").write_text("{", encoding="utf-8")
        self.assertIn("lost state", self.sync(code=6))
        self.keep("mine", code=2)
        git(self.handoffs, "add", NAME)
        git(self.handoffs, "commit", "--quiet", "--message", "mine")
        self.keep("mine")
        self.assert_settled(mine)

    def test_a_wrong_use_is_an_error(self) -> None:
        self.assertIn(NAME, self.keep("mine", code=2))  # It does not wait.
        self.keep("other", code=2)
        self.sync("--keep", "mine", code=2)
        self.sync("--keep", "mine", "README.md", code=2)
        self.sync("--keep", "mine", f"Handoffs/{NAME}", "--keep", "remote",
                  f"Handoffs/{NAME}", code=2)

    def test_two_records_can_be_resolved_in_one_call(self) -> None:
        self.make_conflict()
        name = "projects/notes/other.md"
        write(self.handoffs, name, THEIRS)
        self.push_from_other(name, self.old)
        self.sync(code=6)
        self.assertEqual(sorted(self.held()), sorted([NAME, name]))
        self.sync("--keep", "mine", f"Handoffs/{NAME}", "--keep", "remote", f"Handoffs/{name}")
        self.assert_settled(self.mine)
        self.assertEqual((self.handoffs / name).read_text(), self.old)

    def test_a_stop_after_each_step_loses_neither_version(self) -> None:
        from tests.test_publish import Crash

        publish = shared.publish

        @contextlib.contextmanager
        def crash_after(number: int):
            steps = [0]

            def counted(real):
                def call(*arguments, **options):
                    result = real(*arguments, **options)
                    steps[0] += 1
                    if steps[0] == number:
                        raise Crash
                    return result
                return call

            with contextlib.ExitStack() as stack:
                for name in ("rename", "link", "replace", "unlink"):
                    stack.enter_context(
                        mock.patch.object(os, name, counted(getattr(os, name))))
                stack.enter_context(mock.patch.object(
                    publish, "_change_git", counted(publish._change_git)))
                yield

        self.make_conflict()
        folders = [self.handoffs, self.vault / ".git/loreloom"]
        start = git(self.handoffs, "rev-parse", "HEAD")
        state = (folders[1] / "state.json").read_bytes()
        for side in ("mine", "remote"):
            for number in range(1, 200):
                with self.subTest(side=side, number=number):
                    try:
                        with crash_after(number):
                            self.keep(side)
                        more = False
                    except Crash:
                        more = True
                    here = self.path.read_text() if self.path.exists() else ""
                    self.assertTrue(
                        self.mine in (here, self.published()) or self.mine in self.moved()
                        or json.dumps(self.mine)[1:-1] in (folders[1] / "state.json").read_text())
                    if more:
                        with contextlib.suppress(AssertionError):
                            self.keep(side)
                    text = self.mine if side == "mine" else THEIRS
                    self.sync()
                    self.assert_settled(text)
                git(self.remote, "update-ref", "refs/heads/handoffs", start)
                git(self.handoffs, "update-ref", "refs/remotes/origin/handoffs", start)
                git(self.handoffs, "reset", "--quiet", "--hard", start)
                self.path.write_text(self.mine, encoding="utf-8")
                (folders[1] / "state.json").write_bytes(state)
                if not more:
                    self.assertGreater(number, 5)
                    break
            else:
                self.fail("the command never ended")


if __name__ == "__main__":
    unittest.main()
