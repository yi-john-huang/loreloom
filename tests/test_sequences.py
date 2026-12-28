"""Sequences that the reviews of the finished code found. Each one failed before."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests import test_results as results
from tests.test_handoff_transport import PRIVATE_ADDRESS
from tests.test_publish import A, B, C, PlanCase, publish, record, run_record
from tests.test_sync import NAME, THEIRS, SyncCase
from tests.vault_fixtures import commits, git, write

SECRET = results.SECRET


class SequenceCase(PlanCase):
    def setUp(self) -> None:
        super().setUp()
        self.start = self.remote_head()

    def publish(self, files: dict[str, str] | None = None):
        with self.engine() as engine:
            for name, text in (files or {}).items():
                self.assertTrue(engine.save(name, text, expected=self.bytes(name)))
            return engine.publish(list(files or {}), "Add records")

    def newer(self, files: dict[str, str | None]) -> None:
        """Let the other computer take the branch, and then change it."""
        folder = self.other / "Handoffs"
        git(folder, "fetch", "--quiet", str(self.remote), "handoffs")
        git(folder, "reset", "--quiet", "--hard", "FETCH_HEAD")
        self.theirs(files)

    def commit_by_hand(self, name: str, message: str = "by hand") -> None:
        git(self.handoffs, "add", "--all", "--", name)
        git(self.handoffs, "commit", "--quiet", "--message", message)

    def remote_text(self, name: str) -> str:
        return git(self.remote, "show", f"handoffs:{name}")

    def history(self) -> str:
        return git(self.remote, "log", "-p", "-m", "--format=%B", f"{self.start}..handoffs")

    def killed(self, run) -> None:
        """Run it in a child process that kills itself, as kill -9 does."""
        child = os.fork()
        if not child:
            try:
                run()
            finally:
                os._exit(1)
        self.assertEqual(os.waitpid(child, 0)[1], signal.SIGKILL)

    @staticmethod
    def kill(*_arguments, **_options) -> None:
        os.kill(os.getpid(), signal.SIGKILL)

    def stop_a_take(self, step: str) -> None:
        def run() -> None:
            with mock.patch.object(publish.Engine, step, self.kill):
                self.take_all()

        self.killed(run)
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)

    def take_all(self) -> None:
        with self.engine() as engine:
            engine.fetch()
            engine.apply(engine.plan())


class LossTests(SequenceCase):
    def test_a_second_save_after_a_crash_keeps_the_first_one(self) -> None:
        self.theirs({A: record("theirs")})
        path, real = self.handoffs / A, os.rename

        def stop(source, target):
            if Path(source) == path:
                path.write_text("first edit\n", encoding="utf-8")
                real(source, target)
                self.kill()
            real(source, target)

        def run() -> None:
            with mock.patch.object(os, "rename", stop):
                self.take_all()

        self.killed(run)
        write(self.handoffs, A, "second edit\n")
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        self.assertEqual(self.text(A), "second edit\n")
        self.assertIn("first edit\n", self.moved_texts())
        self.assertIn(A, self.stderr.getvalue())

    def test_a_save_that_a_crashed_write_moved_aside_is_named(self) -> None:
        path, real = self.handoffs / A, os.rename

        def stop(source, target):
            if Path(source) == path:
                path.write_text("first edit\n", encoding="utf-8")
                real(source, target)
                self.kill()
            real(source, target)

        def run() -> None:
            with mock.patch.object(os, "rename", stop):
                self.save(A, record("New"))

        self.killed(run)
        write(self.handoffs, A, "second edit\n")
        with self.engine():
            pass
        self.assertEqual(self.text(A), "second edit\n")
        self.assertIn("first edit\n", self.moved_texts())
        self.assertIn(A, self.stderr.getvalue())

    def test_a_folder_never_removes_a_staged_file_with_its_name(self) -> None:
        name = "projects/team/1.md"
        write(self.handoffs, "projects/team", "staged only\n")
        git(self.handoffs, "add", "projects/team")
        self.theirs({name: record("new").replace("notes", "team")})
        for gone in (False, True):
            with self.subTest(gone=gone):
                if gone:
                    (self.handoffs / "projects/team").unlink()
                self.assertEqual(self.take(), {name: "conflict"})
                self.assertEqual(
                    git(self.handoffs, "show", ":projects/team"), "staged only")
        git(self.handoffs, "rm", "--quiet", "--cached", "projects/team")
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertIn("new", self.remote_text(name))

    def test_a_folder_here_with_the_name_of_a_new_record_is_held(self) -> None:
        write(self.handoffs, f"{C}/draft.txt", "mine\n")
        self.theirs({C: record("theirs")})
        self.assertEqual(self.take(), {C: "conflict"})
        self.assertEqual(self.text(f"{C}/draft.txt"), "mine\n")

    def test_an_absolute_path_is_never_inside(self) -> None:
        with self.engine() as engine:
            self.assertFalse(engine.save("/etc/loreloom.md", "x\n", expected=None))

    def test_two_files_that_arrive_give_no_warning(self) -> None:
        self.theirs({A: record("theirs A"), B: record("theirs B"), C: record("C")})
        self.assertEqual(self.take(), {})
        self.assertEqual(self.stderr.getvalue(), "")

    def test_a_saved_text_is_kept_when_both_sides_delete_the_file(self) -> None:
        self.save(A, record("tool"))
        (self.handoffs / A).unlink()
        self.theirs({A: None})
        self.assertEqual(self.take(), {})
        self.assertIn(record("tool"), self.moved_texts())
        self.assertIn(A, self.stderr.getvalue())


class CrashTests(SequenceCase):
    def test_a_commit_of_another_file_after_a_crash_does_not_undo_the_remote(self) -> None:
        for step in ("_update_index", "_put_in_index", "_put_files"):
            with self.subTest(step=step):
                self.newer({A: record(f"theirs {step}")})

                def run() -> None:
                    with mock.patch.object(publish.Engine, step, self.kill):
                        self.take_all()

                self.killed(run)
                # Git tells the person to remove a lock whose command crashed.
                (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
                name = f"projects/notes/{step}.md"
                write(self.handoffs, name, record(step))
                self.commit_by_hand(name)
                self.publish()
                self.assertEqual(self.remote_text(A), record(f"theirs {step}").strip())
                self.assertEqual(self.remote_text(name), record(step).strip())
                self.take()
                if self.text(A) != record(f"theirs {step}"):
                    with self.engine() as engine:
                        self.assertEqual(list(engine.held), [A])
                        engine.resolve(mine=[], remote=[A])
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_crash_without_hard_links_leaves_no_index_lock(self) -> None:
        self.theirs({A: record("theirs")})
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        for step in ("_put_in_index", "index"):
            with self.subTest(step=step):

                def run() -> None:
                    with mock.patch.object(os, "link", side_effect=OSError(95, "no links")), \
                            mock.patch.object(publish.Engine, step, self.kill):
                        self.take_all()

                self.killed(run)
                with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), \
                        self.engine() as engine:
                    self.assertEqual(engine.held, {})
                self.assertFalse(lock.exists())
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.theirs({A: record(f"theirs {step}")})

    def test_a_lock_of_another_git_is_never_removed(self) -> None:
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        for links in (True, False):
            with self.subTest(links=links):
                self.newer({A: record(f"theirs {links}")})
                lock.write_text("", encoding="utf-8")
                options = {} if links else {"side_effect": OSError(95, "no links")}
                with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), \
                        mock.patch.object(os, "link", wraps=os.link, **options):
                    for _ in range(2):
                        with self.assertRaisesRegex(publish.vaultlib.ToolError, "index"):
                            self.take_all()
                self.assertTrue(lock.exists())
                lock.unlink()
                self.take()

    def test_a_partly_damaged_state_is_renamed(self) -> None:
        self.save(C, record("C"))
        good = self.state_file()
        entry = good["saved"][C]
        journal = {"name": C, "stamp": "x", "before": None, "file": "x", "entry": entry}
        move = {"old": None, "new": None, "stamp": "x", "held": {}, "saved": {},
                "replaced": {}, "files": True}
        cases = [{"move": {"old": None}}, {"write": {"name": C}}, {"write": 7}, {"move": []},
                 {"times": {"fetch": 7}}, {"saved": {C: entry | {"heads": [7]}}},
                 {"held": {C: {"reason": "conflict"}}},]
        cases += [{"write": {k: v for k, v in journal.items() if k != key}} for key in journal]
        cases += [{"move": {k: v for k, v in move.items() if k != key}} for key in move]
        cases += [{"move": move | {"held": {"a": 1}}}, {"move": move | {"saved": {"a": 1}}},
                  {"move": move | {"replaced": {"a": 1}}}]
        for change in cases:
            with self.subTest(change=str(change)[:60]):
                (self.store() / "state.json").write_text(
                    json.dumps(good | change), encoding="utf-8")
                self.assertEqual(self.kind(C), "held edited")
                self.assertEqual(self.text(C), record("C"))


class LeakTests(SequenceCase):
    def test_nobody_can_commit_during_the_push(self) -> None:
        real, refused = publish.network, []

        def network(settings, command: str, *arguments: str, **options):
            if command == "push":
                write(self.handoffs, B, record("B", body=SECRET))
                with self.assertRaises(publish.subprocess.CalledProcessError):
                    self.commit_by_hand(B)
                refused.append(1)
            return real(settings, command, *arguments, **options)

        with mock.patch.object(publish, "network", network):
            self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertEqual(refused, [1])
        self.assertNotIn(SECRET, self.history())
        self.commit_by_hand(B)
        self.assertEqual([problem.case for problem in self.publish().problems], ["B4"])

    def test_only_the_checked_commit_is_pushed(self) -> None:
        """Another program can also move the branch without the index."""
        real = publish.network

        def network(settings, command: str, *arguments: str, **options):
            if command == "push":
                tree = git(self.handoffs, "rev-parse", "HEAD^{tree}")
                later = git(self.handoffs, "commit-tree", tree, "-p", "HEAD", "-m", SECRET)
                git(self.handoffs, "update-ref", "refs/heads/handoffs", later)
            return real(settings, command, *arguments, **options)

        with mock.patch.object(publish, "network", network):
            self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertNotIn(SECRET, self.history())
        self.assertEqual(self.remote_text(C), record("C").strip())

    def test_the_text_after_a_filter_of_git_is_screened(self) -> None:
        write(self.vault, ".git/info/attributes", f"{C} filter=custom\n")
        git(self.vault, "config", "filter.custom.clean", f"sed s/SAFE/{SECRET}/g")
        head = commits(self.handoffs)
        result = self.publish({C: record("SAFE")})
        self.assertEqual([problem.case for problem in result.problems], ["B4"])
        self.assertEqual(commits(self.handoffs), head)
        self.assertEqual(self.remote_head(), self.start)

    def test_bytes_that_are_not_text_are_refused(self) -> None:
        (self.handoffs / C).write_bytes(record("C").encode() + b"\xff\n")
        self.commit_by_hand(C)
        result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B5"])
        self.assertEqual(self.remote_head(), self.start)

    def test_a_link_in_the_history_is_found_also_with_the_same_content(self) -> None:
        text = record("C")
        self.commit({C: text})
        (self.handoffs / C).unlink()
        os.symlink(text, self.handoffs / C)
        self.commit_by_hand(C)
        (self.handoffs / C).unlink()
        write(self.handoffs, C, text)
        self.commit_by_hand(C)
        result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B5"])
        self.assertEqual(self.remote_head(), self.start)

    def test_a_deleted_branch_is_not_made_again_with_unchecked_commits(self) -> None:
        self.theirs({A: record("by hand", body=SECRET)})
        self.take()
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        for fetch in (True, False):
            with self.subTest(fetch=fetch):
                with self.engine() as engine:
                    if fetch:
                        engine.fetch()
                        self.assertIsNone(engine.remote())
                    engine.save(C, record(f"C {fetch}"), expected=self.bytes(C))
                    result = engine.publish([C], "x")
                self.assertEqual([problem.case for problem in result.problems], ["B4"])
                self.assertEqual(git(self.remote, "branch", "--list", "handoffs"), "")
                git(self.handoffs, "update-ref", "refs/remotes/origin/handoffs", "HEAD")

    def test_a_held_file_with_an_unusual_name_leaves_the_commits(self) -> None:
        name = "projects/notes/strange\rname.md"
        write(self.handoffs, name, record("mine"))
        self.theirs({name: record("theirs")})
        self.assertEqual(self.take(), {name: "conflict"})
        self.commit_by_hand(name)
        self.publish({C: record("C")})
        self.assertEqual(self.remote_text(name), record("theirs").strip())
        self.assertNotIn("mine", self.history())

    def test_only_the_last_version_of_a_record_is_published(self) -> None:
        self.commit({A: record("draft")})
        self.commit({A: record("A")})
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertNotIn("draft", self.history())
        self.commit({B: record("draft")})
        self.commit({B: record("approved")})
        self.assertTrue(self.publish().pushed)
        self.assertNotIn("draft", self.history())
        self.assertEqual(self.remote_text(B), record("approved").strip())

    def test_commits_of_different_records_keep_their_messages(self) -> None:
        self.commit({A: record("A2")}, "first message")
        self.commit({B: record("B2")}, "second message")
        self.assertTrue(self.publish().pushed)
        self.assertIn("first message", self.history())
        self.assertIn("second message", self.history())

    def test_a_secret_in_a_commit_message_is_found(self) -> None:
        write(self.handoffs, C, record("C"))
        self.commit_by_hand(C, f"use {SECRET}")
        result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B4"])
        self.assertNotIn(SECRET, result.problems[0].text)
        self.assertEqual(self.remote_head(), self.start)

    def test_an_address_that_git_cannot_show_is_refused(self) -> None:
        real = publish.vaultlib.run_git

        def broken(folder: Path, *arguments: str, **options):
            if "get-url" in arguments and "--push" in arguments:
                return subprocess_result(1)
            return real(folder, *arguments, **options)

        with mock.patch.object(publish.vaultlib, "run_git", broken):
            result = self.publish({C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B3"])
        self.assertEqual(self.remote_head(), self.start)

    def test_an_ssh_path_with_a_suffix_is_another_repository(self) -> None:
        for suffix in ("#test", "?test"):
            for address in (PRIVATE_ADDRESS, PRIVATE_ADDRESS.replace(":", "/").replace(
                    "git" + "@", "ssh://git" + "@")):
                with self.subTest(address=address + suffix):
                    git(self.vault, "remote", "set-url", "origin", address + suffix)
                    result = self.publish({C: record(f"C {address}{suffix}")})
                    self.assertEqual([problem.case for problem in result.problems], ["B3"])


def subprocess_result(code: int):
    return publish.subprocess.CompletedProcess([], code, "", "could not read")


class SessionSequenceTests(SyncCase):
    def assert_not_published(self, word: str) -> None:
        self.assertNotIn(word, git(self.remote, "log", "-p", "handoffs"))

    def test_the_only_record_of_a_first_commit_can_be_dropped(self) -> None:
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        git(self.handoffs, "update-ref", "-d", "refs/remotes/origin/handoffs")
        git(self.handoffs, "update-ref", "-d", "refs/heads/handoffs")
        git(self.handoffs, "rm", "-rqf", ".")
        with self.cause("B8"):
            self.assertEqual(self.write_session("First").code, 6)
        self.assertEqual(git(self.handoffs, "ls-tree", "-r", "--name-only", "HEAD"), NAME)
        self.keep("remote")
        self.assertFalse(self.path.exists())
        self.assertIn("codex", self.moved())
        self.assertEqual(git(self.remote, "branch", "--list", "handoffs"), "")
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.now += results.timedelta(hours=1)
        self.assertEqual(self.write_session("Later").code, 0)
        self.assertNotIn(NAME, git(self.remote, "log", "--name-only", "--format=", "handoffs"))

    def test_a_wrong_setting_leaves_no_record(self) -> None:
        self.now += results.timedelta(hours=1)
        before = self.everything()
        self.configure('"Owner/vault"', '"bad/owner/vault"')
        for push in ("true", "false"):
            self.configure("auto_push = true", f"auto_push = {push}")
            result = self.write_session("Second")
            self.assertEqual(result.code, 2, result)
            self.assertIn("not saved", result.err)
            self.assertEqual(self.everything(), before)
            self.configure(f"auto_push = {push}", "auto_push = true")

    def test_a_full_disk_after_the_write_does_not_say_not_saved(self) -> None:
        real = results.publish.replace_file

        def full(path: Path, data: bytes) -> None:
            state = json.loads(data)
            if path.name == "state.json" and state["saved"] and not state["write"]:
                raise OSError(28, "No space left on device")
            real(path, data)

        self.now += results.timedelta(hours=1)
        with mock.patch.object(results.publish, "replace_file", full):
            result = self.write_session("Second")
        self.assertEqual(result.code, 6, result)
        self.assertIn("saved, not published", result.err)
        self.sync()
        self.assertIn("second.md", git(self.remote, "ls-tree", "-r", "--name-only", "handoffs"))

    def test_an_edit_during_a_pickup_leaves_the_whole_checkout(self) -> None:
        self.push_from_other("projects/notes/c.md", THEIRS)
        head, index = self.everything()[:2]
        real = os.rename

        def rename(source, target):
            if Path(source) == self.path:
                self.path.write_text("edit\n", encoding="utf-8")
            real(source, target)

        with mock.patch.object(os, "rename", rename):
            result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 1, result)
        self.assertEqual(self.everything()[:2], (head, index))
        self.assertFalse((self.handoffs / "projects/notes/c.md").exists())
        self.assertEqual(self.path.read_text(), "edit\n")

    def test_a_newer_version_and_an_unrelated_one_arrive_with_a_pickup(self) -> None:
        self.push_from_other("projects/notes/c.md", THEIRS)
        self.push_from_other(NAME, self.old + "more from the other computer\n")
        self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
        text = self.path.read_text()
        self.assertIn("more from the other computer", text)
        self.assertIn("picked-up", text)
        self.assertEqual(self.published(), text)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_stop_during_such_a_pickup_is_no_conflict(self) -> None:
        self.push_from_other(NAME, self.old + "more\n")
        with mock.patch.object(results.publish.Engine, "apply", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_tool("pickup", str(self.path), "--by", "codex")
        self.sync()
        text = self.path.read_text()
        self.assertTrue("more" in text and "picked-up" in text)
        self.assertEqual(self.published(), text)

    def test_keep_mine_removes_a_staged_edit_of_a_waiting_record(self) -> None:
        with self.cause("B3"):
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 5)
        git(self.vault, "remote", "set-url", "origin", PRIVATE_ADDRESS)
        mine = self.path.read_text()
        self.path.write_text("staged only\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        self.path.write_text(mine, encoding="utf-8")
        self.keep("mine")
        self.assert_settled(mine)
        self.assertIn("staged only\n", self.moved())

    def test_keep_remote_keeps_the_text_of_the_tool_for_thirty_days(self) -> None:
        with self.cause("B3"):
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 5)
        git(self.vault, "remote", "set-url", "origin", PRIVATE_ADDRESS)
        self.path.write_text("my edit\n", encoding="utf-8")
        self.push_from_other(NAME, THEIRS)
        self.sync(code=6)
        self.keep("remote")
        self.assert_settled(THEIRS)
        self.assertIn("my edit\n", self.moved())
        self.assertIn("picked-up", self.moved())

    def test_a_draft_of_a_held_record_is_never_published(self) -> None:
        self.path.write_text(self.old + "local\n", encoding="utf-8")
        self.push_from_other(NAME, THEIRS)
        self.sync(code=6)
        self.commit_by_hand(NAME, self.old + "private draft\n")
        self.commit_by_hand(NAME, self.old + "approved\n")
        self.keep("mine")
        self.assert_settled(self.old + "approved\n")
        self.assert_not_published("private draft")

    def test_a_decision_stays_when_the_push_fails(self) -> None:
        self.path.write_text(self.old + "local\n", encoding="utf-8")
        self.push_from_other(NAME, THEIRS)
        self.sync(code=6)
        self.commit_by_hand(NAME, self.old + "mine\n")
        real = results.publish.network

        def no_push(settings, command: str, *arguments: str, **options):
            if command == "push":
                return subprocess_result(1)
            return real(settings, command, *arguments, **options)

        with mock.patch.object(results.publish, "network", no_push):
            self.keep("mine", code=6)
        self.assertEqual(self.held(), [])
        self.sync()
        self.assert_settled(self.old + "mine\n")

    def test_no_command_contacts_a_refused_remote(self) -> None:
        self.record_git_calls()
        state = write(self.root, "run-state.json", json.dumps(results.STATE))
        bot = ("--bot", "demo-bot", "--run-id")
        with self.cause("B3"), mock.patch.dict(os.environ, {
            "PATH": self.environment["PATH"], "GIT_CALLS": str(self.calls),
        }):
            self.assertEqual(
                self.run_tool("pickup", str(self.path), "--by", "codex").code, 5)
            self.assertEqual(self.run_tool("close", str(self.path)).code, 5)
            self.now += results.timedelta(hours=1)
            self.assertEqual(self.write_session("Second").code, 5)
            for arguments, code in (
                (("start-run", *bot, "r1"), 0), (("setup",), 5),
                (("end-run", *bot, "r1", "--state", str(state)), 5),
            ):
                self.assertEqual(self.run_tool(*arguments, cwd=self.vault).code, code)
            self.sync(code=5)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertGreater(len(calls), 20)
        for call in calls:
            self.assertFalse({"fetch", "ls-remote", "push", "pull", "clone"} & set(call), call)

    def test_the_replaced_commits_are_not_on_the_remote(self) -> None:
        self.make_conflict()
        self.keep("mine")
        self.assertTrue(git(self.handoffs, "for-each-ref", "refs/loreloom/before"))
        self.assertEqual(git(self.remote, "for-each-ref", "refs/loreloom"), "")

    def test_a_close_keeps_the_line_ends_of_the_file(self) -> None:
        git(self.vault, "config", "core.autocrlf", "true")
        self.push_from_other(NAME, self.old.replace("status: open", "status: picked-up"))
        self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        data = self.path.read_bytes()
        self.assertIn(b"## Promoted\r\n", data)
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))

    def test_a_file_with_a_byte_order_mark_can_be_picked_up(self) -> None:
        self.commit_by_hand(NAME, "\ufeff" + self.old)
        self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("\ufeff---\n"))
        self.assertIn("picked-up", text)


class BotSequenceTests(results.BotCase):
    def test_a_secret_run_id_goes_nowhere(self) -> None:
        with self.cause("B3"):
            self.assertEqual(self.end("r2").code, 5)
        git(self.vault, "remote", "set-url", "origin", PRIVATE_ADDRESS)
        for run in (self.start, self.end):
            result = run(SECRET)
            self.assertEqual(result.code, 4, result)
            self.assertNotIn(SECRET, result.out + result.err)
            self.assertNotIn("run-state.json", result.out + result.err)
        self.start("r3")
        self.assertNotIn(SECRET, git(self.remote, "log", "-p", "handoffs"))

    def test_two_computers_cannot_publish_the_same_run(self) -> None:
        self.start("r2")
        name = self.file("r1").relative_to(self.handoffs).as_posix()
        self.push_from_other(
            name.replace("-r1.md", "-r2.md"), self.file("r1").read_text().replace(
                '"r1"', '"r2"').replace("status: picked-up", "status: open"))
        result = self.end("r2")
        self.assertEqual(result.code, 6, result)
        self.assertIn("another computer already ended this run", result.out)

        def names() -> list[str]:
            listed = git(self.remote, "ls-tree", "-r", "--name-only", "handoffs")
            return [item for item in listed.splitlines() if item.endswith("-r2.md")]

        self.assertEqual(len(names()), 1)
        # The next runs continue, and a person can drop the second record.
        self.assertEqual(self.start("r3").code, 0)
        self.assertEqual(self.end("r3").code, 0)
        self.assertEqual(len(names()), 1)

    def test_a_waiting_status_never_blocks_the_bot(self) -> None:
        self.start("r2")
        with self.cause("B3"):
            self.assertEqual(self.end("r2").code, 5)
        git(self.vault, "remote", "set-url", "origin", PRIVATE_ADDRESS)
        name = self.file("r1").relative_to(self.handoffs).as_posix()
        self.push_from_other(name, self.file("r1").read_text().replace(
            '"r2"', '"r5"').replace("status: closed", "status: picked-up"))
        self.assertEqual(self.listed(self.start("r3")), ["r1", "r2"])
        self.assertEqual(self.status("r1"), ("picked-up", "r3"))

    def test_a_repeat_keeps_its_list_when_nothing_can_be_written(self) -> None:
        self.assertEqual(self.listed(self.start()), ["r1"])
        with mock.patch.object(results.tool, "write_run_state", return_value=False):
            result = self.start()
        self.assertEqual(self.listed(result), ["r1"])
        self.assertNotIn("no prior state", result.out)
        self.assertEqual(self.end().code, 0)
        self.assertEqual(self.status("r1"), ("closed", "r2"))

    def test_a_repeat_names_a_handoff_whose_file_is_gone(self) -> None:
        self.start()
        self.file("r1").unlink()
        with self.cause("B8"):
            result = self.start()
        self.assertEqual(self.listed(result), ["r1"])
        self.assertIn("is not here any more", result.err)


class HashTests(results.transport.TransportCase):
    def test_a_repository_with_long_hashes_works(self) -> None:
        self.environment |= {
            "GIT_SSH_VARIANT": "ssh", "TEST_REMOTES": str(self.root),
            "GIT_SSH_COMMAND": str(write(self.root / "bin", "ssh", results.transport.SSH_COMMAND))}
        (self.root / "bin/ssh").chmod(0o755)
        remote = self.root / "long" / "vault.git"
        remote.mkdir(parents=True)
        git(remote, "init", "--quiet", "--bare", "--object-format=sha256")
        vault = self.root / "long-vault"
        vault.mkdir()
        git(vault, "init", "--quiet", "--object-format=sha256", "--initial-branch=master")
        write(vault, ".gitignore", "/Handoffs/\n/.loreloom/\n")
        write(vault, "pyproject.toml", results.transport.HANDOFF_CONFIG.replace(
            "auto_push = false", "auto_push = true").replace('""', '"long/vault"').replace(
                '"notes"', '"notes", "vault"'))
        git(vault, "add", ".")
        git(vault, "commit", "--quiet", "--message", "x")
        git(vault, "push", "--quiet", str(remote), "master")
        git(vault, "remote", "add", "origin", PRIVATE_ADDRESS.replace("owner", "long"))
        git(vault, "update-ref", "refs/remotes/origin/master", "master")
        self.assertIn("pushed to handoffs", self.assert_exit(self.tool("setup", vault=vault), 0))
        state = write(self.root, "state.json", json.dumps(results.STATE))
        for run_id in ("r1", "r2"):
            for command in (("start-run",), ("end-run", "--state", str(state))):
                self.assert_exit(self.tool(
                    *command, "--bot", "demo-bot", "--run-id", run_id, vault=vault), 0)
        self.assertEqual(git(vault / "Handoffs", "status", "--porcelain"), "")
        self.assertEqual(
            git(vault / "Handoffs", "rev-parse", "HEAD"), git(remote, "rev-parse", "handoffs"))


class SecondRoundTests(SequenceCase):
    """Another program works in the checkout while a command runs."""

    def refused_commit(self, name: str) -> bool:
        """Try to commit by hand. Return True when Git refuses it."""
        write(self.handoffs, name, record("by hand"))
        try:
            self.commit_by_hand(name)
        except publish.subprocess.CalledProcessError:
            return True
        return False

    def test_nobody_can_commit_while_the_branch_moves(self) -> None:
        self.theirs({A: record("theirs"), C: record("C")})
        for step in ("_put_files", "_change_index"):
            with self.subTest(step=step):
                real, refused = getattr(publish.Engine, step), []

                def event(engine, *arguments, _real=real, _refused=refused):
                    if not _refused:
                        _refused.append(self.refused_commit(B))
                    return _real(engine, *arguments)

                with mock.patch.object(publish.Engine, step, event):
                    self.take_all()
                self.assertEqual(refused, [True])
                self.assertEqual(self.text(C), self.remote_text(C) + "\n")
                write(self.handoffs, B, record("B"))
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.newer({A: record(f"theirs {step}"), C: record(step)})

    def test_git_sees_an_edit_in_the_second_of_a_command(self) -> None:
        for number in range(3):
            self.save(A, record(f"T{number}"))
            self.assertTrue(self.publish().pushed)
            write(self.handoffs, A, record(f"E{number}"))  # The size stays the same.
            publish.time.sleep(1.1)
            self.assertTrue(self.publish({C: record(f"C{number}")}).pushed)
            self.assertEqual(git(self.handoffs, "status", "--porcelain"), f"M {A}")
            write(self.handoffs, A, record(f"T{number}"))

    def test_a_busy_index_changes_nothing(self) -> None:
        self.theirs({C: record("C")})
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        before = self.everything()
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
            with self.assertRaisesRegex(publish.vaultlib.ToolError, "index"):
                self.take_all()
            self.assertEqual(self.everything(), before)
            result = self.publish({A: record("A2")})
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        lock.unlink()
        write(self.handoffs, B, record("B2"))
        self.commit_by_hand(B)
        self.assertTrue(self.publish().pushed)
        for name, text in ((A, "A2"), (B, "B2"), (C, "C")):
            self.assertEqual(self.remote_text(name), record(text).strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_held_version_that_is_committed_after_the_plan_stays_here(self) -> None:
        self.save(A, record("mine"))
        self.theirs({A: record("theirs")})
        self.take()
        real, ran = publish.Engine.plan, []

        def plan(engine, *arguments, **options):
            found = real(engine, *arguments, **options)
            if found.files and not ran:
                ran.append(1)
                blob = git(self.handoffs, "rev-parse", f"HEAD:{B}")  # A plain Git program.
                index = str(self.root / "their-index")
                with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": index}):
                    run = publish.subprocess.run
                    folder = ["git", "-C", str(self.handoffs)]
                    run([*folder, "read-tree", "HEAD"], check=True)
                    run([*folder, "update-index", "--cacheinfo", f"100644,{blob},{A}"], check=True)
                    tree = run([*folder, "write-tree"], check=True, capture_output=True)
                later = git(self.handoffs, "commit-tree", tree.stdout.decode().strip(),
                            "-p", "HEAD", "-m", "unresolved")
                git(self.handoffs, "update-ref", "refs/heads/handoffs", later)
            return found

        with mock.patch.object(publish.Engine, "plan", plan):
            self.publish({C: record("C")})
        self.assertEqual(ran, [1])
        self.assertNotIn("unresolved", self.history())
        self.publish()
        self.assertNotIn("unresolved", self.history())
        self.assertEqual(self.remote_text(A), record("theirs").strip())
        self.assertEqual(self.kind(A), "held edited")

    def test_a_branch_that_is_deleted_at_the_last_moment_does_not_return(self) -> None:
        self.theirs({A: record("by hand", body=SECRET)})
        self.take()
        real = publish.network

        def network(settings, command: str, *arguments: str, **options):
            if command == "push":
                git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
            return real(settings, command, *arguments, **options)

        with mock.patch.object(publish, "network", network):
            result = self.publish({C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B4"])
        self.assertEqual(git(self.remote, "branch", "--list", "handoffs"), "")

    def test_an_old_commit_of_the_remote_that_cannot_be_forgotten_stops(self) -> None:
        self.theirs({A: record("by hand", body=SECRET)})
        self.take()
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        lock = self.vault / ".git/refs/remotes/origin/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        self.assertFalse(self.publish({C: record("C")}).pushed)
        self.assertEqual(git(self.remote, "branch", "--list", "handoffs"), "")

    def test_a_push_never_overwrites_a_commit(self) -> None:
        self.record_git_calls()
        self.theirs({B: record("theirs")})
        with mock.patch.dict(os.environ, {
            "PATH": self.environment["PATH"], "GIT_CALLS": str(self.calls),
        }):
            self.assertTrue(self.publish({C: record("C")}).pushed)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        pushes = [call for call in calls if "push" in call]
        self.assertTrue(pushes)
        for call in pushes:
            # Git compares the branch with the expected commit, and changes it only then.
            (lease,) = [word for word in call if word.startswith("--force")]
            expected = lease.removeprefix("--force-with-lease=refs/heads/handoffs:")
            pushed = call[-1].partition(":")[0]
            self.assertEqual(git(self.handoffs, "merge-base", expected, pushed), expected)

    def test_a_secret_in_a_message_is_found_in_every_encoding(self) -> None:
        git(self.handoffs, "config", "i18n.logOutputEncoding", "UTF-16LE")
        self.commit({A: record("A2")}, f"use {SECRET}")
        result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B4"])

    def test_a_secret_in_the_message_of_an_empty_commit_is_found_first(self) -> None:
        git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", SECRET)
        head = commits(self.handoffs)
        result = self.publish({C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B4"])
        self.assertEqual(commits(self.handoffs), head)

    def test_a_secret_in_a_file_name_stays_here_and_is_not_shown(self) -> None:
        name = f"projects/notes/{SECRET}.md"
        write(self.handoffs, name, record("C"))
        with self.engine() as engine:
            (problem,) = engine.unshared()
        self.assertNotIn(SECRET, problem.text)
        self.commit_by_hand(name)
        result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B4"])
        self.assertNotIn(SECRET, result.problems[0].text)
        self.assertEqual(self.remote_head(), self.start)

    def test_a_secret_in_an_invalid_record_gives_both_problems(self) -> None:
        write(self.handoffs, C, record("C", body=SECRET).replace("status: open", "status: x"))
        self.commit_by_hand(C)
        result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B5", "B4"])
        self.assertNotIn(SECRET, str(result))

    def test_an_own_record_that_is_not_on_the_remote_is_no_success(self) -> None:
        real = publish.Engine._push

        def push(engine):
            head = git(self.handoffs, "rev-parse", "HEAD")
            git(self.handoffs, "reset", "--quiet", "--soft", "HEAD~1")
            try:
                return real(engine)
            finally:
                git(self.handoffs, "reset", "--quiet", "--soft", head)

        with mock.patch.object(publish.Engine, "_push", push):
            result = self.publish({C: record("C")})
        self.assertFalse(result.pushed)
        self.assertEqual([problem.case for problem in result.problems], ["B8"])
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(C), record("C").strip())


class SecondCrashTests(SequenceCase):
    no_links = OSError(95, "no links")

    def test_every_stop_without_hard_links_is_repaired(self) -> None:
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"

        def prefix_open(real):
            def call(path, mode="r", *arguments, **options):
                stream = real(path, mode, *arguments, **options)
                if mode == "xb" and str(path).endswith(".md"):
                    self.kill()
                return stream
            return call

        def replaced(name: str):
            real = os.replace

            def call(source, target):
                if Path(target).name == name:
                    self.kill()
                real(source, target)
            return call

        for number, (target, name, value) in enumerate((
            ("builtins.open", None, prefix_open(open)), (None, "replace", replaced("index")),
        )):
            for take in (True, False):
                with self.subTest(number=number, take=take):
                    text = record(f"text {number} {take}")
                    self.newer({A: text} if take else {B: text})

                    def run() -> None:
                        patch = (
                            mock.patch(target, value) if target
                            else mock.patch.object(os, name, value))
                        with mock.patch.object(os, "link", side_effect=self.no_links), patch:
                            if take:
                                self.take_all()
                            else:
                                self.publish({C: text})

                    before = self.text(C)
                    self.killed(run)
                    with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), self.engine():
                        pass
                    self.assertFalse(os.path.lexists(lock))
                    self.assertIn(self.text(C), (before, text))
                    self.take()
                    self.assertTrue(self.publish().pushed)
                    self.assertEqual(self.text(A if take else B), text)
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_new_lock_of_another_git_is_not_removed(self) -> None:
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        write(self.store(), "index-lock", "loreloom 123")
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), self.engine():
            pass
        self.assertTrue(lock.exists())

    def crash_with_an_edit(self, moment: str) -> None:
        """Kill a take while an editor saves A: before or after the engine moves it."""
        path, rename, link = self.handoffs / A, os.rename, os.link

        def stop(source, target):
            if Path(source) == path:
                if moment == "before":
                    path.write_text("my edit\n", encoding="utf-8")
                    rename(source, target)
                    self.kill()
                rename(source, target)
                self.moved = Path(target)
                return
            rename(source, target)

        def late(source, target):
            link(source, target)
            if Path(target) == path and moment == "late":
                self.moved.write_text("my edit\n", encoding="utf-8")
                self.kill()

        def run() -> None:
            with mock.patch.object(os, "rename", stop), mock.patch.object(os, "link", late):
                self.take_all()

        self.killed(run)

    def test_an_editor_save_in_a_crash_is_never_silent(self) -> None:
        for theirs, moment, by_hand in (
            (None, "before", False), (None, "before", True), ("v2", "late", False),
            ("v2", "late", True), ("v2", "before", False), ("v2", "before", True),
        ):
            with self.subTest(theirs=theirs, moment=moment, by_hand=by_hand):
                self.doCleanups()
                self.setUp()
                self.theirs({A: record(theirs) if theirs else None})
                self.crash_with_an_edit(moment)
                if by_hand:
                    (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
                    write(self.handoffs, C, record("C"))
                    self.commit_by_hand(C)
                with self.engine() as engine:
                    held = list(engine.held)
                if moment == "before":
                    self.assertEqual(held, [A])
                    self.assertEqual(self.text(A), "my edit\n")
                else:
                    self.assertIn("my edit\n", self.moved_texts())
                    self.assertIn(A, self.stderr.getvalue())
                self.publish()
                if theirs:
                    self.assertEqual(self.remote_text(A), record(theirs).strip())
                else:
                    self.assertNotIn(A, git(
                        self.remote, "ls-tree", "-r", "--name-only", "handoffs").splitlines())

    def test_an_edit_after_a_stop_between_two_names_is_kept(self) -> None:
        """The new file has two names for a moment. An edit in place changes both."""
        self.theirs({A: record("theirs"), B: record("theirs")})
        real = os.link

        def link(source, target):
            real(source, target)
            if Path(target) == self.handoffs / A:
                self.kill()

        def run() -> None:
            with mock.patch.object(os, "link", link):
                self.take_all()

        self.killed(run)
        with open(self.handoffs / A, "r+", encoding="utf-8") as stream:  # The same file.
            stream.truncate()
            stream.write("my edit\n")
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        self.assertEqual(self.text(A), "my edit\n")
        self.assertEqual(self.text(B), record("theirs"))

    def test_a_lost_state_holds_only_records(self) -> None:
        self.save(C, record("C"))
        for name in (".DS_Store", "projects/scratch.txt"):
            write(self.handoffs, name, "x\n")
        (self.store() / "state.json").write_text("{", encoding="utf-8")
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [C])

    def test_private_locks_of_a_killed_git_are_removed(self) -> None:
        self.theirs({A: record("theirs")})
        for name in ("commit-index.lock", "private-index.lock"):
            write(self.store(), name, "")
        self.assertEqual(self.take(), {})
        self.assertTrue(self.publish({C: record("C")}).pushed)

    def test_a_journal_with_an_unknown_commit_is_damaged(self) -> None:
        self.save(C, record("C"))
        state = self.state_file()
        for value in ("deadbeef", "0" * 40, "f" * 40):
            for key in ("old", "new"):
                with self.subTest(value=value, key=key):
                    move = {"old": self.start, "new": self.start, "stamp": "x", "held": {},
                            "saved": {}, "replaced": {}, "files": True, key: value}
                    write(self.store(), "state.json", json.dumps(state | {"move": move}))
                    self.assertEqual(self.kind(C), "held edited")

    def test_a_moved_save_is_named_also_when_the_new_version_is_there(self) -> None:
        self.theirs({A: record("theirs")})
        path, real = self.handoffs / A, os.rename

        def stop(source, target):
            if Path(source) == path:
                path.write_text("my edit\n", encoding="utf-8")
                real(source, target)
                self.kill()
            real(source, target)

        def run() -> None:
            with mock.patch.object(os, "rename", stop):
                self.take_all()

        self.killed(run)
        write(self.handoffs, A, record("theirs"))
        with self.engine():
            pass
        self.assertIn("my edit\n", self.moved_texts())
        self.assertIn(A, self.stderr.getvalue())


class SecondSessionTests(SyncCase):
    def test_an_edit_that_is_staged_during_a_decision_is_kept(self) -> None:
        for side in ("mine", "remote"):
            with self.subTest(side=side):
                self.doCleanups()
                self.setUp()
                self.make_conflict()
                real, ran = results.publish.Engine._take_index_lock, []

                def lock(*arguments, _real=real, _ran=ran):
                    if not _ran:
                        _ran.append(1)
                        here = self.path.read_bytes()
                        self.path.write_text("staged late\n", encoding="utf-8")
                        git(self.handoffs, "add", NAME)
                        self.path.write_bytes(here)
                    return _real(*arguments)

                with mock.patch.object(
                    results.publish.Engine, "_take_index_lock", staticmethod(lock)
                ):
                    self.keep(side)
                self.assertEqual(ran, [1])
                self.assertIn("staged late\n", self.moved())

    def test_an_edit_during_the_checks_refuses_the_pickup(self) -> None:
        for target, name in ((results.tool, "require_status"), (results.tool, "_changed"),
                             (results.publish.Engine, "plan")):
            for arrives in (False, True):
                with self.subTest(name=name, arrives=arrives):
                    self.doCleanups()
                    self.setUp()
                    self.push_from_other("projects/notes/c.md", THEIRS)
                    if arrives:
                        self.push_from_other(NAME, self.old + "newer\n")
                    real, edit = getattr(target, name), self.old + "editor save\n"

                    def event(*arguments, _real=real, _edit=edit, **options):
                        result = _real(*arguments, **options)
                        if "editor save" not in self.path.read_text():
                            self.path.write_text(_edit, encoding="utf-8")
                        return result

                    with mock.patch.object(target, name, event):
                        result = self.run_tool("pickup", str(self.path), "--by", "codex")
                    text = self.path.read_text()
                    self.assertIn("editor save", text, result)
                    if name == "plan" and not arrives:  # The edit came before the first read.
                        self.assertEqual(result.code, 0, result)
                        self.assertNotIn("editor save", self.published())
                    else:
                        self.assertEqual(result.code, 1, result)
                        self.assertFalse((self.handoffs / "projects/notes/c.md").exists())

    def test_an_old_copy_of_the_file_cannot_open_a_closed_handoff(self) -> None:
        self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
        self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        self.path.write_text(self.old, encoding="utf-8")
        result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 2, result)
        self.assertIn("closed", self.published())

    def test_a_staged_draft_after_a_decision_by_hand_is_kept_and_removed(self) -> None:
        self.path.write_text(self.old + "local\n", encoding="utf-8")
        self.push_from_other(NAME, THEIRS)
        self.sync(code=6)
        self.commit_by_hand(NAME, self.old + "approved\n")
        self.path.write_text(self.old + "draft\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        self.path.write_text(self.old + "approved\n", encoding="utf-8")
        self.keep("mine")
        self.assert_settled(self.old + "approved\n")
        self.assertIn("draft\n", self.moved())

    def test_the_documented_way_out_of_a_secret_in_a_commit_works(self) -> None:
        guide = (results.transport.REPOSITORY / "docs/HANDOFFS.md").read_text(encoding="utf-8")
        (command,) = [line for line in guide.splitlines() if line.startswith(
            "git -C Handoffs reset --soft")]
        leak = "projects/notes/leak.md"
        self.commit_by_hand(leak, results.handoff("X", owner="notes", body=SECRET))
        self.push_from_other(NAME, THEIRS)
        self.assertIn("leak.md", self.sync(code=4))
        results.publish.subprocess.run(["sh", "-c", command], cwd=self.vault, check=True)
        self.commit_by_hand(leak, results.handoff("X", owner="notes"))
        self.sync()
        self.assert_settled(THEIRS)
        self.assertNotIn(SECRET, git(self.remote, "log", "-p", "handoffs"))

    def test_a_blocked_decision_names_what_is_in_the_way(self) -> None:
        name = "projects/team/1.md"
        write(self.handoffs, "projects/team", "private\n")
        self.push_from_other(name, THEIRS.replace("notes", "team"))
        self.sync(code=6)
        text = self.keep("remote", name, code=2)
        self.assertIn("projects/team", text)
        self.assertIn("in the way", text)
        self.assertEqual(self.held(), [name])
        (self.handoffs / "projects/team").unlink()
        self.keep("remote", name)
        self.assertEqual(self.held(), [])
        self.assertTrue((self.handoffs / name).is_file())
        # A folder where the remote has a file.
        other = "projects/notes/c.md"
        write(self.handoffs, f"{other}/note.txt", "private\n")
        self.push_from_other(other, THEIRS)
        self.sync(code=6)
        self.assertIn("in the way", self.keep("remote", other, code=2))
        self.assertEqual(self.held(), [other])

    def test_a_staged_file_in_the_way_is_named(self) -> None:
        name = "projects/team/1.md"
        write(self.handoffs, "projects/team", "private\n")
        git(self.handoffs, "add", "projects/team")
        (self.handoffs / "projects/team").unlink()
        self.push_from_other(name, THEIRS.replace("notes", "team"))
        self.sync(code=6)
        self.assertIn("in the way", self.keep("remote", name, code=2))
        git(self.handoffs, "rm", "--quiet", "--cached", "projects/team")
        self.keep("remote", name)
        self.assertTrue((self.handoffs / name).is_file())

    def test_a_decision_works_after_the_branch_was_deleted(self) -> None:
        self.make_conflict()
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        self.keep("mine", code=6)  # The remote version changed: it is gone.
        self.keep("mine")
        self.assert_settled(self.mine)

    def test_a_decision_works_after_both_sides_shared_the_same_version(self) -> None:
        self.path.write_text(self.old + "local\n", encoding="utf-8")
        self.push_from_other(NAME, THEIRS)
        self.sync(code=6)
        self.commit_by_hand(NAME, self.old + "same\n")
        self.path.write_text(self.old + "newest\n", encoding="utf-8")
        self.push_from_other(NAME, self.old + "same\n")
        self.sync(code=6)
        self.commit_by_hand(NAME, self.old + "newest\n")
        self.keep("mine")
        self.assert_settled(self.old + "newest\n")

    def test_a_local_problem_counts_more_than_no_answer(self) -> None:
        with self.cause("B4"), self.cause("B8"):
            self.assertIn("leak.md", self.sync(code=4))


class DiskFullTests(SyncCase):
    """A step fails after the branch moved. The next step finishes the move first."""

    def fail(self, step: str, times: int):
        real, count = getattr(results.publish.Engine, step), [0]

        def full(*arguments, **options):
            count[0] += 1
            if count[0] <= times:
                raise OSError(28, "No space left on device")
            return real(*arguments, **options)

        return mock.patch.object(results.publish.Engine, step, full)

    def test_a_command_never_works_on_top_of_an_open_move(self) -> None:
        new = "projects/notes/c.md"
        for step in ("_change_index", "_put_files"):
            for times in (1, 100):
                with self.subTest(step=step, times=times):
                    self.doCleanups()
                    self.setUp()
                    self.push_from_other(new, THEIRS)
                    with self.fail(step, times):
                        result = self.run_tool("pickup", str(self.path), "--by", "codex")
                    self.assertNotIn("Traceback", result.err)
                    self.assertEqual(result.code, 0 if times == 1 else 6, result)
                    self.assertIn("picked-up", self.path.read_text())
                    if times > 1:
                        self.assertIn("saved, not published", result.err)
                        self.commit_by_hand("projects/notes/hand.md", THEIRS)
                        with contextlib.suppress(AssertionError):
                            self.sync()
                        self.sync("--keep", "remote", f"Handoffs/{new}") if (
                            self.held()) else self.sync()
                    self.assertEqual(self.published(new), THEIRS)
                    self.assertIn("picked-up", self.published())
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")


class SecondBotTests(results.BotCase):
    def remote_state(self, run_id: str) -> tuple[str, str | None]:
        name = self.file(run_id).relative_to(self.handoffs).as_posix()
        text = git(self.remote, "show", f"handoffs:{name}")
        metadata = results.tool.records.read(text + "\n")[0]
        return metadata["status"], metadata.get("picked_up_by")

    def test_an_ended_run_is_known_without_its_file(self) -> None:
        self.file("r1").rename(self.root / "away.md")
        for run in (self.start, self.end):
            self.assertEqual(run("r1").code, 1)
        self.now += results.timedelta(hours=1)
        self.assertEqual(self.end("r1").code, 1)

    def test_an_old_copy_of_the_file_cannot_open_a_closed_run(self) -> None:
        self.start("r2")
        path, old = self.file("r1"), self.file("r1").read_bytes()
        self.assertEqual(self.end("r2").code, 0)
        path.write_bytes(old)
        self.assertEqual(self.listed(self.start("r3")), ["r2"])
        self.assertEqual(self.remote_state("r1"), ("closed", "r2"))

    def test_an_old_copy_of_the_file_cannot_close_the_work_of_another_run(self) -> None:
        self.start("r2")
        path, old = self.file("r1"), self.file("r1").read_bytes()
        self.start("r3")
        path.write_bytes(old)
        self.assertEqual(self.end("r2").code, 0)
        self.assertEqual(self.remote_state("r1"), ("picked-up", "r3"))

    def test_a_person_can_close_a_run_handoff_in_the_file(self) -> None:
        self.file("r1").write_text(
            self.file("r1").read_text().replace("status: open", "status: closed"))
        self.assertEqual(self.listed(self.start("r2")), [])

    def test_one_damaged_copy_of_the_run_state_is_ignored(self) -> None:
        for folder in (".git/loreloom/runs", ".loreloom/runs"):
            for key, value in (("handoffs", None), ("printed", None), ("handoffs", [7]),
                               ("is_current", "x"), ("vault_commit", 7), ("reason", 7),
                               ("step", True)):
                with self.subTest(folder=folder, key=key):
                    self.doCleanups()
                    self.setUp()
                    self.assertEqual(self.listed(self.start()), ["r1"])
                    path = self.vault / folder / "demo-bot/r2.json"
                    data = json.loads(path.read_text())
                    path.write_text(json.dumps(data | {key: value}))
                    with self.cause("B8"):
                        self.assertEqual(self.listed(self.start()), ["r1"])
                    self.assertEqual(self.end().code, 0)
                    self.assertEqual(self.status("r1"), ("closed", "r2"))


class ThirdEngineTests(SequenceCase):
    """No other Git command can work in the checkout while a command runs."""

    def refused(self, *arguments: str) -> bool:
        done = publish.subprocess.run(
            ["git", "-C", str(self.handoffs), *arguments], capture_output=True)
        return done.returncode != 0

    def test_git_waits_from_the_start_to_the_end_of_a_command(self) -> None:
        self.theirs({C: record("C")})
        self.killed(lambda: self.killed_at("_put_files"))
        git(self.handoffs, "branch", "local-notes")
        seen = []
        steps = ("_recover", "_update_index", "plan", "_push", "publish")

        def watched(name: str):
            real = getattr(publish.Engine, name)

            def call(*arguments, **options):
                write(self.handoffs, B, record("by hand"))
                seen.append((name, self.refused("add", B), self.refused("switch", "local-notes"),
                             self.refused("commit", "--quiet", "--allow-empty", "-m", "x")))
                write(self.handoffs, B, record("B"))
                return real(*arguments, **options)
            return mock.patch.object(publish.Engine, name, call)

        patches = [watched(name) for name in steps]
        for patch in patches:
            patch.start()
        try:
            self.assertTrue(self.publish({A: record("A2")}).pushed)
        finally:
            for patch in patches:
                patch.stop()
        self.assertEqual({name for name, *_rest in seen}, set(steps))
        for name, *results_ in seen:
            self.assertEqual(results_, [True] * 3, name)
        self.assertEqual(self.remote_text(C), record("C").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assertFalse(self.refused("commit", "--quiet", "--allow-empty", "-m", "x"))

    def killed_at(self, step: str) -> None:
        with mock.patch.object(publish.Engine, step, self.kill):
            self.take_all()

    def test_a_record_is_saved_while_another_git_works(self) -> None:
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
            result = self.publish({C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        self.assertIn("remove", result.problems[0].text)
        self.assertEqual(self.text(C), record("C"))
        self.assertTrue(lock.exists())
        lock.unlink()
        self.assertTrue(self.publish().pushed)

    def test_the_bytes_of_an_editor_survive_the_recovery(self) -> None:
        for complete in (True, False):
            with self.subTest(complete=complete):
                self.doCleanups()
                self.setUp()
                self.theirs({C: record("C")})
                self.killed(lambda: self.killed_at("_update_index"))
                path = self.handoffs / C
                part = path.read_bytes()[:-10] if complete else b""
                path.write_bytes(part)
                with open(path, "ab") as stream, self.engine():
                    if not complete:
                        stream.write(b"my new text")
                        stream.flush()
                self.assertIn(part.decode() if complete else "my new text", self.moved_texts())
                self.assertIn(C, self.stderr.getvalue())

    def test_a_second_stop_during_the_repair_leaves_no_part(self) -> None:
        path, old = self.handoffs / A, record("A").encode()

        def first() -> None:
            real = os.rename

            def rename(source, target):
                real(source, target)
                if Path(source) == path:
                    self.kill()

            with mock.patch.object(os, "rename", rename):
                self.save(A, record("New"))

        def second() -> None:
            real = open

            def part(name, mode="r", *arguments, **options):
                stream = real(name, mode, *arguments, **options)
                if name == path and mode == "xb":
                    stream.write(old[:-15])
                    stream.flush()
                    self.kill()
                return stream

            with mock.patch.object(os, "link", side_effect=OSError(95, "no links")), \
                    mock.patch("builtins.open", part), self.engine():
                pass

        self.killed(first)
        self.killed(second)
        with self.engine():
            pass
        self.assertEqual(path.read_bytes(), old)
        self.assertEqual(self.kind(A), "clean")

    def test_a_lock_of_a_killed_git_is_named(self) -> None:
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        result = self.publish({C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        self.assertIn(lock.as_posix(), result.problems[0].text)
        self.assertIn("remove", result.problems[0].text)
        lock.unlink()
        self.assertTrue(self.publish().pushed)

    def test_a_journal_with_an_impossible_commit_is_damaged(self) -> None:
        self.save(C, record("C"))
        state = self.state_file()
        move = {"old": self.start, "new": "bad\0name", "stamp": "x", "held": {}, "saved": {},
                "replaced": {}, "files": True}
        write(self.store(), "state.json", json.dumps(state | {"move": move}))
        self.assertEqual(self.kind(C), "held edited")


class ThirdSessionTests(SyncCase):
    def pick_up(self, code: int = 0) -> results.Result:
        result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, code, result)
        self.assertNotIn("Traceback", result.err)
        return result

    def test_a_staged_draft_is_always_copied(self) -> None:
        self.make_conflict()
        self.path.write_text("draft\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        self.keep("mine", code=2)
        self.path.write_text("newer\n", encoding="utf-8")
        self.assertIn("draft\n", self.moved())

    def test_a_stop_during_keep_mine_does_not_forget_the_staged_draft(self) -> None:
        from tests.test_random import FILE_STEPS

        for number in range(1, 60):
            with self.subTest(number=number):
                self.doCleanups()
                self.setUp()
                self.make_conflict()
                self.path.write_text("draft\n", encoding="utf-8")
                git(self.handoffs, "add", NAME)
                self.path.write_text(self.mine, encoding="utf-8")
                child = os.fork()
                if not child:
                    count = 0

                    def counted(real):
                        def call(*arguments, **options):
                            nonlocal count
                            result = real(*arguments, **options)
                            count += 1
                            if count == number:
                                os.kill(os.getpid(), signal.SIGKILL)
                            return result
                        return call

                    for name in FILE_STEPS:
                        setattr(os, name, counted(getattr(os, name)))
                    with contextlib.suppress(BaseException):
                        self.keep("mine")
                    os._exit(0)
                ended = os.waitpid(child, 0)[1] == 0
                self.sync(code=6 if self.held() else 0)
                if self.held():
                    self.keep("mine")
                self.assert_settled(self.mine)
                self.assertIn("draft\n", self.moved())
            if ended:
                self.assertGreater(number, 5)
                return
        self.fail("the command never ended")

    def test_a_fetch_of_another_program_does_not_change_a_decision(self) -> None:
        self.make_conflict()
        real, ran = results.publish.Engine.plan, []
        newest = results.handoff("Newest", owner="notes")

        def plan(engine, *arguments, **options):
            if not ran:
                ran.append(1)
                self.push_from_other(NAME, newest)
                git(self.handoffs, "fetch", "--quiet", str(self.remote),
                    "+refs/heads/handoffs:refs/remotes/origin/handoffs")
            return real(engine, *arguments, **options)

        with mock.patch.object(results.publish.Engine, "plan", plan):
            self.keep("mine", code=6)
        self.assertEqual(self.published(), newest)
        self.assertEqual(self.held(), [NAME])
        self.assertEqual(self.path.read_text(), self.mine)

    def test_a_full_disk_never_gives_a_wrong_result(self) -> None:
        blocked = self.vault / ".git/loreloom/state.json.new"
        real = results.publish.network

        def network(settings, command: str, *arguments: str, **options):
            result = real(settings, command, *arguments, **options)
            if command == "push" and not result.returncode:
                blocked.mkdir()  # From now on, nobody can write the state.
            return result

        with mock.patch.object(results.publish, "network", network):
            self.assertIn("note:", self.pick_up().err)
        self.assertIn("picked-up", self.published())
        blocked.rmdir()
        self.sync()
        self.assert_settled(self.path.read_text())

    def test_a_state_that_cannot_be_written_after_a_fetch_is_no_crash(self) -> None:
        blocked = self.vault / ".git/loreloom/state.json.new"
        blocked.mkdir()
        self.assertIn("not saved", self.pick_up(code=2).err)
        self.assertIn("note:", self.sync())
        blocked.rmdir()
        self.pick_up()

    def test_the_same_newer_version_in_the_file_is_no_change(self) -> None:
        newer = self.old + "newer\n"
        self.push_from_other(NAME, newer)
        self.path.write_text(newer, encoding="utf-8")
        self.pick_up()
        self.assertIn("newer\n", self.published())
        self.assertIn("picked-up", self.published())

    def test_a_full_disk_after_the_write_is_saved_and_not_published(self) -> None:
        for step in ("_take_index_lock", "_make_commit", "_put_in_index", "_push", "check"):
            for command in ("write", "pickup"):
                with self.subTest(step=step, command=command):
                    self.doCleanups()
                    self.setUp()
                    full = OSError(28, "No space left on device")
                    with mock.patch.object(results.publish.Engine, step, side_effect=full):
                        if command == "write":
                            self.now += results.timedelta(hours=1)
                            result = self.write_session("Second")
                        else:
                            self.push_from_other("projects/notes/c.md", THEIRS)
                            # Without the index, nothing that exists is changed.
                            result = self.pick_up(code=2 if step == "_take_index_lock" else 6)
                    if result.code == 2:
                        self.assertIn("not saved", result.err)
                        self.assertEqual(self.path.read_text(), self.old)
                        continue
                    self.assertEqual(result.code, 6, result)
                    self.assertIn("saved, not published", result.err)
                    self.assertIn("No space left", result.err)
                    self.assertTrue(Path(result.out.splitlines()[0]).is_file())
                    self.sync()
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_personal_name_is_refused_before_anything_is_saved(self) -> None:
        phone = "0912" + "345678"
        self.now += results.timedelta(hours=1)
        before = self.everything()
        result = self.run_tool(
            "write", "session", "--agent", "codex", "--title", f"Call {phone}",
            "--allow-pattern", "phone", "--from", str(self.draft))
        self.assertEqual(result.code, 4, result)
        self.assertIn("not saved", result.err)
        self.assertNotIn(phone, result.err)
        self.assertEqual(self.everything(), before)

    def test_keep_remote_names_the_copy_of_the_version_here(self) -> None:
        for committed in (False, True):
            with self.subTest(committed=committed):
                self.doCleanups()
                self.setUp()
                self.path.write_text(self.old + "mine\n", encoding="utf-8")
                if committed:
                    self.commit_by_hand(NAME, self.old + "mine\n")
                self.push_from_other(NAME, THEIRS)
                text = self.keep("remote")
                self.assert_settled(THEIRS)
                places = [word for word in text.split() if "/loreloom/moved/" in word]
                self.assertEqual(
                    [Path(place).read_text() for place in places], [self.old + "mine\n"])

    def test_a_linked_folder_keeps_the_decision_open(self) -> None:
        name = "projects/team/1.md"
        (self.handoffs / "projects/team").symlink_to(self.root)
        self.push_from_other(name, THEIRS.replace("notes", "team"))
        self.sync(code=6)
        self.keep("remote", name, code=2)
        self.assertEqual(self.held(), [name])
        (self.handoffs / "projects/team").unlink()
        self.keep("remote", name)
        self.assertTrue((self.handoffs / name).is_file())

    def test_a_held_record_without_its_file_names_the_decision(self) -> None:
        self.make_conflict()
        self.path.unlink()
        self.assertIn("--keep remote", self.pick_up(code=1).err)

    def test_the_way_out_of_a_secret_works_without_a_branch_on_the_remote(self) -> None:
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        git(self.handoffs, "update-ref", "-d", "refs/remotes/origin/handoffs")
        leak = "projects/notes/leak.md"
        self.commit_by_hand(leak, results.handoff("X", owner="notes", body=SECRET))
        self.sync(code=4)
        guide = (results.transport.REPOSITORY / "docs/HANDOFFS.md").read_text(encoding="utf-8")
        self.assertIn("\ngit -C Handoffs update-ref -d HEAD\n", guide)
        git(self.vault, "-C", "Handoffs", "update-ref", "-d", "HEAD")
        write(self.handoffs, leak, results.handoff("X", owner="notes"))
        git(self.handoffs, "add", "projects", "bots")
        git(self.handoffs, "commit", "--quiet", "--message", "again")
        self.sync()
        self.assertEqual(self.published(leak), results.handoff("X", owner="notes"))
        self.assertNotIn(SECRET, git(self.remote, "log", "-p", "handoffs"))

    def test_a_secret_in_a_file_name_is_never_shown(self) -> None:
        name = f"projects/notes/{SECRET}.md"
        for commit in (False, True):
            if commit:
                self.commit_by_hand(name, self.old)
            else:
                write(self.handoffs, name, self.old)
            for arguments in (("--check",), ("--by", "codex")):
                result = self.run_tool("pickup", f"Handoffs/{name}", *arguments)
                self.assertNotIn(SECRET, result.out + result.err)
            result = self.run_tool("pickup", f"Handoffs/{SECRET}", *arguments)
            self.assertNotIn(SECRET, result.out + result.err)

    def test_a_title_that_becomes_a_secret_as_a_file_name_is_refused(self) -> None:
        head = commits(self.handoffs)
        result = self.write_session("sk ABCDEFGHIJKLMNOP")
        self.assertEqual(result.code, 4, result)
        self.assertNotIn("sk-abcdefghijklmnop", result.out + result.err)
        self.assertEqual(commits(self.handoffs), head)

    def test_a_refused_sync_also_names_a_local_problem(self) -> None:
        with self.cause("B4"), self.cause("B3"):
            text = self.sync(code=5)
        self.assertIn("remote-privacy", text)
        self.assertIn("leak.md", text)

    def test_a_comment_after_a_changed_value_stays(self) -> None:
        self.commit_by_hand(NAME, self.old.replace("status: open", "status: open  # my note"))
        self.pick_up()
        self.assertIn("status: picked-up  # my note\n", self.path.read_text())

    def test_a_changed_kind_is_refused(self) -> None:
        real = results.tool.change

        def change(*arguments, **options):
            self.path.write_text(self.old.replace("kind: session", "kind: run"))
            return real(*arguments, **options)

        with mock.patch.object(results.tool, "change", change):
            self.assertEqual(
                self.run_tool("pickup", str(self.path), "--by", "codex").code, 2)
        self.assertNotIn("picked-up", self.path.read_text() + self.published())


class ThirdBotTests(results.BotCase):
    def test_another_run_id_in_the_file_does_not_hide_an_ended_run(self) -> None:
        path = self.file("r1")
        path.write_text(path.read_text().replace('"r1"', '"r0"'), encoding="utf-8")
        for run in (self.start, self.end):
            self.assertEqual(run("r1").code, 1)
        path.write_text(path.read_text().replace('"r0"', '"r5"'), encoding="utf-8")
        self.assertEqual(self.start("r5").code, 1)

    def test_an_open_handoff_without_its_file_is_named(self) -> None:
        name = self.file("r1").name
        self.file("r1").rename(self.root / "away.md")
        for run_id in ("r2", "r3"):
            result = self.start(run_id)
            self.assertEqual(self.listed(result), [])
            self.assertIn(name, result.err)
            self.assertIn("git -C Handoffs restore", result.err)

    def test_a_person_can_close_a_handoff_during_a_start(self) -> None:
        path, real = self.file("r1"), results.tool._mark_runs

        def mark(*arguments):
            path.write_text(path.read_text().replace("status: open", "status: closed"))
            return real(*arguments)

        with mock.patch.object(results.tool, "_mark_runs", mark):
            self.start("r2")
        self.assertEqual(self.status("r1"), ("closed", None))

    def test_a_file_that_goes_away_during_a_start_is_no_crash(self) -> None:
        real, ran = results.publish.Engine.names, []

        def names(*arguments, **options):
            found = real(*arguments, **options)
            if not ran:
                ran.append(1)
                self.file("r1").rename(self.root / "away.md")
            return found

        with mock.patch.object(results.publish.Engine, "names", names):
            self.assertEqual(self.start("r2").code, 0)

    def test_a_busy_git_does_not_stop_a_start(self) -> None:
        self.push_from_other("projects/notes/new.md", THEIRS)
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(results.vaultlib, "LOCK_TRIES", 2):
            result = self.start("r2")
        self.assertEqual(result.code, 0, result)
        self.assertEqual(self.listed(result), [])
        self.assertIn("no prior state: the newer handoffs could not be taken", result.out)
        self.assertIn("index.lock", result.err)
        lock.unlink()
        self.assertEqual(self.listed(self.start("r2")), ["r1"])

    def test_a_damaged_run_state_of_an_older_version_is_ignored(self) -> None:
        self.start("r2")
        for folder in (".git/loreloom/runs", ".loreloom/runs"):
            path = self.vault / folder / "demo-bot/r2.json"
            good = path.read_text(encoding="utf-8")
            for value in (1, [1], {}, "x"):
                path.write_text(json.dumps({"picked_up": value}), encoding="utf-8")
                self.assertEqual(self.listed(self.start("r2")), ["r1"])
                path.write_text(good, encoding="utf-8")
        self.assertEqual(self.end("r2").code, 0)


class OpenCommit:
    """`git commit` with an open editor. It read the index before the command starts."""

    def __init__(self, case, *arguments: str) -> None:
        self.folder = case.root / "editor"
        self.folder.mkdir(exist_ok=True)
        for name in ("started", "go"):
            (self.folder / name).unlink(missing_ok=True)
        script = write(self.folder, "editor", (
            f'#!/bin/sh\ntouch "{self.folder}/started"\n'
            f'while [ ! -e "{self.folder}/go" ]; do sleep 0.02; done\necho by hand > "$1"\n'))
        script.chmod(0o755)
        self.process = publish.subprocess.Popen(
            ["git", "-C", str(case.handoffs), "commit", *arguments],
            env=case.environment | {"GIT_EDITOR": str(script)},
            stdout=publish.subprocess.DEVNULL, stderr=publish.subprocess.DEVNULL)
        while not (self.folder / "started").exists():
            publish.time.sleep(0.02)

    def finish(self) -> int:
        (self.folder / "go").touch()
        return self.process.wait(timeout=20)


class FourthEngineTests(SequenceCase):
    def test_an_open_commit_does_not_undo_the_remote(self) -> None:
        """It starts after a crash, and ends during or after the repair."""
        for moment in ("_update_index", "_push", "after"):
            for arguments in ((), ("-a",)):
                with self.subTest(moment=moment, arguments=arguments):
                    self.doCleanups()
                    self.setUp()
                    self.theirs({C: record("C"), A: record("theirs")})
                    self.stop_a_take("_put_files")
                    write(self.handoffs, B, record("by hand"))
                    git(self.handoffs, "add", B)
                    commit = OpenCommit(self, *arguments)
                    ended = []

                    def finish(*call, _real=getattr(publish.Engine, moment, None), **options):
                        if not ended:
                            ended.append(commit.finish())
                        return _real(*call, **options)

                    with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 3):
                        if moment == "after":
                            self.publish()
                            ended.append(commit.finish())
                        else:
                            with mock.patch.object(publish.Engine, moment, finish):
                                self.publish()
                    if not ended:
                        ended.append(commit.finish())
                    self.assertNotEqual(ended, [0])
                    self.commit_by_hand(B)
                    for _ in range(2):
                        self.publish()
                    self.assertEqual(self.remote_text(C), record("C").strip())
                    self.assertEqual(self.remote_text(A), record("theirs").strip())
                    with self.engine() as engine:
                        held = list(engine.held)
                        engine.resolve(mine=[], remote=held)
                        engine.publish([], "x")
                    self.assertEqual(self.text(C), record("C"))
                    self.assertEqual(self.text(A), record("theirs"))
                    self.assertEqual(self.remote_text(B), record("by hand").strip())
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_person_can_commit_an_older_version_or_a_deletion(self) -> None:
        """The commit started after the newer version was here, so it is a decision."""
        self.newer({A: record("A2")})
        self.take()
        for text in (record("A"), None):
            with self.subTest(text=bool(text)):
                if text:
                    write(self.handoffs, A, text)
                else:
                    (self.handoffs / A).unlink()
                self.commit_by_hand(A)
                self.assertTrue(self.publish().pushed)
                there = git(self.remote, "ls-tree", "-r", "--name-only", "handoffs").splitlines()
                self.assertEqual(A in there, bool(text))
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_switch_before_the_lock_is_refused(self) -> None:
        git(self.handoffs, "branch", "local-notes")
        self.theirs({C: record("C")})
        real, ran = publish.Engine._take_index_lock, []

        def lock(*arguments):
            if not ran:
                ran.append(1)
                git(self.handoffs, "switch", "--quiet", "local-notes")
            return real(*arguments)

        with mock.patch.object(publish.Engine, "_take_index_lock", staticmethod(lock)):
            with self.assertRaisesRegex(publish.vaultlib.ToolError, "local-notes"):
                self.save(B, record("New"))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        git(self.handoffs, "switch", "--quiet", "handoffs")
        self.assertTrue(self.save(B, record("New")))

    def test_a_record_is_saved_while_a_repair_waits_for_git(self) -> None:
        self.theirs({A: record("theirs")})
        self.stop_a_take("_put_files")
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
            result = self.publish({C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        self.assertEqual((self.text(A), self.text(C)), (record("A"), record("C")))
        lock.unlink()
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.text(A), record("theirs"))
        self.assertEqual(self.remote_text(C), record("C").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_lock_on_the_known_commit_of_the_remote_is_named(self) -> None:
        self.theirs({A: record("theirs")})
        lock = self.vault / ".git/refs/remotes/origin/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        with self.engine() as engine:
            details = engine.fetch() or ""
        self.assertIn(lock.as_posix(), details)
        self.assertIn("remove", details)

    def test_a_permission_problem_is_no_old_lock(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root may write everywhere")
        folder = self.vault / ".git/refs/heads"
        folder.chmod(0o555)
        try:
            result = self.publish({C: record("C")})
        finally:
            folder.chmod(0o755)
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        self.assertNotIn("remove", result.problems[0].text)
        self.assertIn("ermission", result.problems[0].text)

    def test_a_complete_shorter_version_gives_no_warning(self) -> None:
        long = record("A", body="## Goal\n\nText.\n\nMore.\n")
        self.theirs({A: long})
        self.take()
        self.newer({A: long.removesuffix("\nMore.\n")})
        self.stop_a_take("_update_index")
        self.stderr.truncate(0)
        with self.engine():
            pass
        self.assertEqual(self.stderr.getvalue().strip("\0"), "")

    def test_a_person_can_give_the_old_version_back_after_a_stop(self) -> None:
        """The old version can be the first part of the new one. It is complete, no part."""
        old = record("A", body="## Goal\n\nText.\n")
        self.publish({A: old})
        self.newer({A: old + "\nMore.\n"})
        self.stop_a_take("_update_index")
        write(self.handoffs, A, old)
        self.stderr.truncate(0)
        with self.engine():
            pass
        self.assertEqual(self.stderr.getvalue().strip("\0"), "")
        self.assertIn(self.text(A), (old, old + "\nMore.\n"))

    def test_a_part_that_was_moved_is_named_after_a_second_stop(self) -> None:
        for name in (C, A):
            with self.subTest(name=name):
                self.doCleanups()
                self.setUp()
                self.theirs({name: record("newer")})
                self.stop_a_take("_update_index")
                edit = (self.handoffs / name).read_bytes()[:-10]
                (self.handoffs / name).write_bytes(edit)

                def run() -> None:
                    with mock.patch.object(publish.Engine, "_name_moved", self.kill):
                        with self.engine():
                            pass

                self.killed(run)
                self.assertIsNone(self.text(name))  # The repair took it, and not a person.
                with self.engine():
                    pass
                self.assertIn(edit.decode(), self.moved_texts())
                self.assertIn(name, self.stderr.getvalue())
                self.assertEqual(self.text(name), record("newer"))

    def test_a_problem_with_the_lock_at_the_end_changes_no_result(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root may write everywhere")
        index_folder = self.vault / ".git/worktrees/Handoffs"
        for folder in (index_folder, self.store()):
            with self.subTest(folder=folder.name):
                real = publish.Engine._release_index

                def release(engine, _folder=folder, **options):
                    if engine._base:
                        _folder.chmod(0o555)
                    return real(engine, **options)

                try:
                    with mock.patch.object(publish.Engine, "_release_index", release):
                        self.assertTrue(self.publish({C: record(folder.name)}).pushed)
                finally:
                    folder.chmod(0o755)
                self.assertTrue(self.publish({B: record(folder.name)}).pushed)
                self.assertFalse(os.path.lexists(index_folder / "index.lock"))

    def test_an_old_engine_never_frees_the_lock_of_a_new_one(self) -> None:
        old = publish.Engine(publish.vaultlib.handoff_settings(self.vault))
        with mock.patch.object(publish.Engine, "finish", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                old.close()
        self.assertFalse(os.path.lexists(self.vault / ".git/worktrees/Handoffs/index.lock"))
        with self.engine():
            old._release_index()
            self.assertTrue(os.path.lexists(self.vault / ".git/worktrees/Handoffs/index.lock"))

    def test_metadata_that_contains_itself_is_invalid(self) -> None:
        text = record("C").replace("dirty: false", "dirty: false\ntags: &a [*a]")
        write(self.handoffs, C, text)
        self.commit_by_hand(C)
        result = self.publish({B: record("B2")})
        self.assertEqual([problem.case for problem in result.problems], ["B5"])
        self.assertIn(C, result.problems[0].text)


class FourthSessionTests(SyncCase):
    def test_an_open_commit_does_not_publish_a_dropped_draft(self) -> None:
        for arguments in ((), ("-a",)):
            with self.subTest(arguments=arguments):
                self.doCleanups()
                self.setUp()
                self.make_conflict()
                self.path.write_text(self.old + "dropped draft\n", encoding="utf-8")
                write(self.handoffs, "projects/notes/other.md", THEIRS)
                git(self.handoffs, "add", NAME, "projects/notes/other.md")
                commit = OpenCommit(self, *arguments)
                with mock.patch.object(results.vaultlib, "LOCK_TRIES", 3):
                    self.keep("remote", code=6 if arguments else 2)
                self.assertNotEqual(commit.finish(), 0)
                if arguments:  # Git had the index, so the decision is still open.
                    self.assertEqual(self.held(), [NAME])
                    self.keep("remote", code=2)
                git(self.handoffs, "commit", "--quiet", "--message", "again")
                with contextlib.suppress(AssertionError):
                    self.sync()
                self.assertEqual(self.published(), THEIRS)
                self.assertNotIn("dropped draft", git(self.remote, "log", "-p", "handoffs"))
                if self.held():
                    self.keep("remote")
                self.assertEqual(self.path.read_text(), THEIRS)
                self.assertEqual(self.published("projects/notes/other.md"), THEIRS)

    def test_an_editor_save_during_keep_remote_is_named(self) -> None:
        self.make_conflict()
        real = results.publish.Engine._take_remote

        def take(engine, name):
            self.path.write_text("saved late\n", encoding="utf-8")
            return real(engine, name)

        with mock.patch.object(results.publish.Engine, "_take_remote", take):
            text = self.keep("remote")
        places = [Path(word) for word in text.split() if "/loreloom/moved/" in word]
        self.assertIn("saved late\n", [place.read_text() for place in places])
        self.assert_settled(THEIRS)

    def test_different_line_ends_in_one_file_give_no_second_field(self) -> None:
        text = self.old.replace("kind: session\n", "kind: session\r\n")
        self.path.write_bytes(text.encode())
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "mixed")
        self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
        self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        data = self.path.read_bytes()
        self.assertEqual(data.count(b"\nstatus:"), 1)
        self.assertEqual(data.count(b"\nupdated:"), 1)
        self.assertIn(b"kind: session\r\n", data)
        self.assertIn(b"status: closed\n", data)

    def test_a_field_that_is_there_two_times_is_invalid(self) -> None:
        text = self.old.replace("status: open\n", "status: open\nstatus: open\n")
        (problem,) = results.tool.records.problems(NAME, text)
        self.assertIn("status", problem)
        self.commit_by_hand(NAME, text)
        self.sync(code=5)


class FourthBotTests(results.BotCase):
    def test_a_held_record_of_a_run_counts_as_ended(self) -> None:
        with self.cause("B8"):
            self.assertEqual(self.end("r2").code, 6)
        path = self.file("r2")
        name = path.relative_to(self.handoffs).as_posix()
        self.push_from_other(name, path.read_text().replace('"r2"', '"r7"'))
        self.start("r3")
        self.assertIn(name, json.loads(
            (self.vault / ".git/loreloom/state.json").read_text())["held"])
        path.unlink()
        self.now += results.timedelta(hours=1)
        for run in (self.start, self.end):
            self.assertEqual(run("r2").code, 1)

    def test_the_way_back_for_a_missing_file_loses_nothing(self) -> None:
        for push in (True, False):
            with self.subTest(auto_push=push):
                self.doCleanups()
                self.setUp()
                if not push:
                    git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "x")
                    self.configure("auto_push = true", "auto_push = false")
                with self.cause("B8"):
                    self.end("r2")
                    if not push:
                        git(self.handoffs, "add", "projects", "bots")
                        git(self.handoffs, "commit", "--quiet", "--message", "mine")
                    self.file("r2").unlink()
                    text = self.start("r3").err
                (command,) = [part for part in text.split("`") if "restore" in part]
                results.publish.subprocess.run(["sh", "-c", command], cwd=self.vault, check=True)
                self.assertEqual(self.start("r3").code, 0)
                self.assertEqual(self.start("r2").code, 1)
                self.assertEqual(self.status("r2"), ("picked-up", "r3"))

    def test_a_secret_file_name_is_never_in_the_output_of_a_bot(self) -> None:
        for committed in (False, True):
            with self.subTest(committed=committed):
                self.doCleanups()
                self.setUp()
                text = self.file("r1").read_text().replace('"r1"', '"r8"')
                write(self.handoffs, f"bots/demo-bot/{SECRET}.md", text)
                if committed:
                    git(self.handoffs, "add", "bots")
                    git(self.handoffs, "commit", "--quiet", "--message", "mine")
                for run in (self.end, self.start):
                    for run_id in ("r8", "r2"):
                        result = run(run_id)
                        self.assertNotIn(SECRET, result.out + result.err)
                result = self.start("r9")
                self.assertIn("in its name, so no run gets it", result.err)
                self.assertNotIn("r8", result.out)

    def test_a_start_works_while_a_repair_waits_for_git(self) -> None:
        self.assertEqual(self.listed(self.start("r2")), ["r1"])
        self.push_from_other("projects/notes/new.md", THEIRS)
        child = os.fork()
        if not child:
            with mock.patch.object(results.publish.Engine, "_put_files", SequenceCase.kill):
                self.start("r2")
            os._exit(1)
        os.waitpid(child, 0)
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.unlink()
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(results.vaultlib, "LOCK_TRIES", 2):
            self.assertEqual(self.listed(self.start("r2")), ["r1"])
            result = self.start("r3")
            self.assertIn("no prior state", result.out)
            self.assertEqual(self.listed(result), [])
            self.assertEqual(self.end("r2").code, 6)
        lock.unlink()
        self.assertEqual(self.listed(self.start("r4")), ["r1", "r2"])


class FifthEngineTests(SequenceCase):
    def test_a_part_of_a_file_in_a_new_checkout_is_repaired(self) -> None:
        shutil.rmtree(self.vault / ".git/loreloom/moved", ignore_errors=True)

        def stop() -> None:
            with mock.patch.object(publish.Engine, "_replace", self.kill):
                self.publish({C: record("C")})

        self.killed(stop)
        write(self.handoffs, C, record("C")[:20])
        self.assertTrue(self.publish({B: record("B2")}).pushed)

    def test_a_stop_of_the_disk_at_the_start_is_an_error_and_no_crash(self) -> None:
        full = OSError(28, "No space left on device")
        with mock.patch.object(publish.Engine, "_recover", side_effect=full):
            with self.assertRaisesRegex(publish.vaultlib.ToolError, "No space left"):
                self.publish()

    def test_a_full_disk_in_the_objects_of_git_is_no_wrong_record(self) -> None:
        real = publish._git

        def full(folder, *arguments, **options):
            if "-w" in arguments:
                return publish.subprocess.CompletedProcess(
                    [], 128, b"", b"fatal: unable to write: No space left on device\n")
            return real(folder, *arguments, **options)

        with mock.patch.object(publish, "_git", full):
            result = self.publish({C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        self.assertTrue(self.publish().pushed)

    def test_an_absolute_path_is_shown_as_it_is(self) -> None:
        self.assertEqual(publish.safe_name("/tmp/a b.md"), "/tmp/a b.md")

    def test_mine_is_the_text_in_the_file(self) -> None:
        """After a stop, a commit can have the old text, while the file has an edit."""
        self.newer({A: record("A2")})
        write(self.handoffs, A, record("edit"))
        self.stop_a_take("_put_files")
        write(self.handoffs, B, record("B2"))
        self.commit_by_hand(B)  # The index still has the old version of A.
        with self.engine() as engine:
            self.assertIn(A, engine.held)
            with self.assertRaisesRegex(publish.vaultlib.ToolError, "Commit it first"):
                engine.resolve(mine=[A], remote=[])
        self.commit_by_hand(A)
        with self.engine() as engine:
            self.assertEqual(engine.resolve(mine=[A], remote=[]), [])
            self.assertTrue(engine.publish([], "x").pushed)
        self.assertEqual(self.remote_text(A), record("edit").strip())
        self.assertEqual(self.remote_text(B), record("B2").strip())

    def test_a_save_that_a_second_stop_ended_is_published(self) -> None:
        self.theirs({A: record("theirs")})
        for step, run in (
            ("_put_files", self.take_all), ("_keep_entry", lambda: self.publish({C: record("C")})),
        ):
            def stopped(step=step, run=run) -> None:
                with mock.patch.object(publish.Engine, step, self.kill), \
                        mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
                    run()

            self.killed(stopped)
            lock = self.vault / ".git/worktrees/Handoffs/index.lock"
            lock.unlink(missing_ok=True)
            lock.write_text("", encoding="utf-8")  # Another Git works.
        lock.unlink()
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(C), record("C").strip())
        self.assertEqual(self.text(A), record("theirs"))

    def test_a_commit_of_a_missing_file_does_not_delete_the_record(self) -> None:
        """A pickup stopped between the two file operations, and `git commit -a` ran."""
        def stop() -> None:
            with mock.patch.object(publish, "_give_name", self.kill), self.engine() as engine:
                engine.save(A, record("A2"), record("A").encode())

        self.killed(stop)
        self.assertIsNone(self.text(A))
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        write(self.handoffs, B, record("by hand"))
        commit = OpenCommit(self, "-a")
        self.assertEqual(commit.finish(), 0)
        self.publish()
        self.assertEqual(self.remote_text(B), record("by hand").strip())
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual(self.text(A), record("A"))


class FifthSessionTests(SyncCase):
    def stage_draft(self, text: str) -> None:
        self.path.write_text(self.old + text, encoding="utf-8")
        git(self.handoffs, "add", NAME)

    def test_no_open_commit_brings_a_dropped_text_back(self) -> None:
        """The staged version changed after the editor opened, so only Git knows it."""
        self.make_conflict()
        self.stage_draft("private\n")
        commit = OpenCommit(self)
        self.stage_draft("second\n")
        self.keep("remote")
        self.assertNotEqual(commit.finish(), 0)
        self.assertEqual(self.write_session("Unrelated").code, 0)
        self.assertNotIn("private", git(self.remote, "log", "-p", "handoffs"))
        self.assert_settled(THEIRS)

    def test_a_commit_that_ends_during_the_decision_changes_nothing(self) -> None:
        self.make_conflict()
        self.stage_draft("private\n")
        commit, real = OpenCommit(self), results.publish.Engine._take_remote

        def take(engine, name):
            self.assertNotEqual(commit.finish(), 0)
            return real(engine, name)

        with mock.patch.object(results.publish.Engine, "_take_remote", take):
            self.keep("remote")
        self.assertNotIn("private", git(self.remote, "log", "-p", "handoffs"))
        self.assert_settled(THEIRS)

    def test_a_commit_after_the_decision_is_published(self) -> None:
        self.make_conflict()
        self.keep("remote")
        self.path.write_text(self.old + "again\n", encoding="utf-8")
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "again")
        self.sync()
        self.assert_settled(self.old + "again\n")

    def test_the_steps_of_a_deletion_delete_the_record(self) -> None:
        self.make_conflict()
        self.path.unlink()
        text = self.keep("mine", code=2)
        for command in [part for part in text.split("`") if part.startswith("git ")]:
            command += " --quiet --message gone" if command.endswith("commit") else ""
            results.publish.subprocess.run(["sh", "-c", command], cwd=self.vault, check=True)
        self.keep("mine")
        self.assertNotIn(NAME, git(self.remote, "ls-tree", "-r", "--name-only", "handoffs"))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.held(), [])

    def test_a_commit_after_the_conflict_wins_over_the_held_text(self) -> None:
        self.make_conflict()
        self.path.write_text(self.old + "merged\n", encoding="utf-8")
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "merged")
        text = self.keep("mine")
        self.assert_settled(self.old + "merged\n")
        self.assertIn("the text that a command wrote", text)

    def test_a_staged_file_that_is_gone_has_a_way_back(self) -> None:
        path = write(self.handoffs, "projects/notes/c.md", THEIRS)
        git(self.handoffs, "add", "projects")
        path.unlink()
        text = self.sync(code=2)
        command = next(part for part in text.split("`") if "restore" in part)
        results.publish.subprocess.run(["sh", "-c", command], cwd=self.vault, check=True)
        self.assertEqual(path.read_text(), THEIRS)

    def test_two_saves_during_a_decision_are_both_named(self) -> None:
        self.make_conflict()
        self.path.write_text("first\n", encoding="utf-8")
        real = results.publish._give_name

        def save(source, target):
            if target == self.path:
                self.path.write_text("second\n", encoding="utf-8")
            return real(source, target)

        with mock.patch.object(results.publish, "_give_name", save):
            text = self.keep("remote", code=2)
        self.assertEqual(self.path.read_text(), "second\n")
        places = [Path(word) for word in text.split() if "/loreloom/moved/" in word]
        self.assertIn("first\n", [place.read_text() for place in places])

    def test_mine_without_a_change_here_is_refused(self) -> None:
        self.push_from_other(NAME, THEIRS)
        self.assertIn("newer version", self.keep("mine", code=2))
        self.assertEqual((self.published(), self.path.read_text()), (THEIRS, self.old))

    def test_each_command_in_a_message_works_with_a_space(self) -> None:
        name = "projects/notes/meeting notes.md"
        self.push_from_other(name, THEIRS)
        self.sync()
        self.push_from_other(name, THEIRS + "newer\n")
        path = self.handoffs / name
        path.unlink()
        text = self.sync(code=6)
        self.assertIn(f"--keep mine 'Handoffs/{name}'", text)
        text = self.keep("mine", name=name, code=2)
        command = next(part for part in text.split("`") if "rm --cached" in part)
        results.publish.subprocess.run(["sh", "-c", command], cwd=self.vault, check=True)
        git(self.handoffs, "commit", "--quiet", "--message", "gone")
        self.keep("mine", name=name)
        self.assertNotIn(name, git(self.remote, "ls-tree", "-r", "--name-only", "handoffs"))

    def test_each_way_to_write_a_field_name_is_one_field(self) -> None:
        for field in ('"status":', "'status':", "status :", "status  :"):
            with self.subTest(field=field):
                self.doCleanups()
                self.setUp()
                self.path.write_text(
                    self.old.replace("status:", field), encoding="utf-8")
                git(self.handoffs, "commit", "--quiet", "--all", "--message", "x")
                self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
                self.assertEqual(self.published().count("status"), 1)
                self.assertIn("picked-up", self.published())


class FifthBotTests(results.BotCase):
    def test_the_way_back_keeps_a_staged_edit(self) -> None:
        path = self.file("r1")
        path.write_text(path.read_text() + "staged\n", encoding="utf-8")
        git(self.handoffs, "add", "bots")
        path.unlink()
        text = self.start("r2").err
        command = next(part for part in text.split("`") if "restore" in part)
        results.publish.subprocess.run(["sh", "-c", command], cwd=self.vault, check=True)
        self.assertTrue(path.read_text().endswith("staged\n"))
        self.assertIn("staged", git(self.handoffs, "diff", "--cached"))

    def test_a_session_command_never_takes_a_run_handoff(self) -> None:
        path = self.file("r1")
        before = path.read_text()
        path.write_text(before.replace("kind: run", "kind: session"), encoding="utf-8")
        result = self.run_tool("pickup", str(path), "--by", "codex")
        self.assertEqual(result.code, 2, result)
        self.assertIn("is not a session handoff", result.err)
        name = path.relative_to(self.handoffs).as_posix()
        self.assertNotIn("codex", git(self.remote, "show", f"handoffs:{name}"))

    def test_a_full_disk_for_the_lock_does_not_stop_a_start(self) -> None:
        self.push_from_other("projects/notes/new.md", THEIRS)
        full = OSError(28, "No space left on device")
        with mock.patch.object(results.publish.Engine, "_take_index_lock", side_effect=full):
            result = self.start("r2")
        self.assertEqual(result.code, 0, result)
        self.assertIn("no prior state", result.out)

    def test_an_older_list_with_a_secret_name_is_not_printed(self) -> None:
        name = f"bots/demo-bot/{SECRET}.md"
        write(self.handoffs, name, self.file("r1").read_text().replace('"r1"', '"r8"'))
        real = results.tool.read_run

        def read(*arguments):
            run = real(*arguments)
            return run | {"handoffs": [*run["handoffs"], name]}

        with mock.patch.object(results.tool, "read_run", read):
            for _again in range(2):
                result = self.start("r2")
                self.assertNotIn(SECRET, result.out + result.err)
                self.assertEqual(self.listed(result), ["r1"])


class SixthEngineTests(SequenceCase):
    """After a repair or a decision, Git refuses every commit that started before it."""

    def test_the_branch_moves_after_a_repair_and_a_decision_only(self) -> None:
        self.theirs({A: record("theirs")})
        self.take()
        self.assertEqual(self.engine_head(), git(self.remote, "rev-parse", "handoffs"))
        self.newer({A: record("newer")})
        self.stop_a_take("_put_files")
        self.publish()
        marked = self.engine_head()
        self.assertNotEqual(marked, git(self.remote, "rev-parse", "handoffs"))
        self.publish()
        self.take()
        self.assertEqual(self.engine_head(), marked)

    def engine_head(self) -> str:
        return git(self.handoffs, "rev-parse", "HEAD")

    def test_each_empty_commit_is_a_new_one(self) -> None:
        with self.engine() as engine:
            head = engine.head()
            self.assertNotEqual(engine._make_mark(head), engine._make_mark(head))

    def test_an_open_commit_of_a_missing_file_is_refused_after_the_repair(self) -> None:
        """`git commit -a` has the lock of the index, so the repair works without it."""
        def stop() -> None:
            with mock.patch.object(publish, "_give_name", self.kill), self.engine() as engine:
                engine.save(A, record("A2"), record("A").encode())

        self.killed(stop)
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        write(self.handoffs, B, record("by hand"))
        commit = OpenCommit(self, "-a")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
            self.publish()
        self.assertNotEqual(commit.finish(), 0)
        self.publish()
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual((self.text(A), self.text(B)), (record("A"), record("by hand")))

    def test_the_branch_never_goes_back_to_an_earlier_place(self) -> None:
        self.theirs({A: record("theirs"), B: record("theirs B")})
        write(self.handoffs, B, record("edit"))
        self.take()  # B waits for a decision.
        places = [self.engine_head()]
        with self.engine() as engine:
            engine.resolve(mine=[], remote=[A]) if A in engine.held else engine.apply(engine.plan())
        self.commit_by_hand(B)
        places.append(self.engine_head())
        self.publish()
        self.assertNotIn(self.engine_head(), places)
        places.append(self.engine_head())
        for text in (record("X"), record("theirs")):  # No net change.
            write(self.handoffs, A, text)
            self.commit_by_hand(A)
            places.append(self.engine_head())
        self.publish()
        self.assertNotIn(self.engine_head(), places)

    def test_the_same_commit_in_one_second_is_no_way_back(self) -> None:
        self.commit_by_hand_of({A: record("mine A"), B: record("mine B")})
        self.theirs({A: record("theirs")})
        with mock.patch.dict(os.environ, {
                "GIT_AUTHOR_DATE": "@1800000000 +0000", "GIT_COMMITTER_DATE": "@1800000000 +0000"}):
            self.take()
            place = self.engine_head()
            with self.engine() as engine:
                self.assertEqual(engine.resolve(mine=[], remote=[A]), [])
            self.assertNotEqual(self.engine_head(), place)

    def test_a_dropped_commit_is_an_earlier_place_too(self) -> None:
        """The same record is written again in the same second."""
        with mock.patch.dict(os.environ, {
                "GIT_AUTHOR_DATE": "@1800000000 +0000", "GIT_COMMITTER_DATE": "@1800000000 +0000"}):
            with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
                self.publish({C: record("C")})
            place = self.engine_head()
            with self.engine() as engine:
                self.assertEqual(engine.resolve(mine=[], remote=[C]), [])
            self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertNotEqual(self.engine_head(), place)
        self.assertEqual(self.remote_text(C), record("C").strip())
        self.assertNotIn(publish.MARK, git(self.remote, "log", "--format=%s", "handoffs"))

    def commit_by_hand_of(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            write(self.handoffs, name, text)
        git(self.handoffs, "add", "--all")
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")

    def test_a_draft_on_a_branch_without_a_commit_is_refused(self) -> None:
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        git(self.handoffs, "update-ref", "-d", "refs/heads/handoffs")
        git(self.handoffs, "update-ref", "-d", "refs/remotes/origin/handoffs")
        git(self.handoffs, "rm", "--quiet", "-r", "--cached", ".")
        with self.engine() as engine:
            engine.save(C, record("tool"), None)
        write(self.handoffs, C, record("private"))
        git(self.handoffs, "add", C)
        commit = OpenCommit(self)
        with self.engine() as engine:
            self.assertEqual(engine.resolve(mine=[], remote=[C]), [])
        self.assertNotEqual(commit.finish(), 0)
        self.assertTrue(self.publish({B: record("B2")}).pushed)
        self.assertEqual(
            git(self.remote, "log", "--format=%s", "handoffs").splitlines(), ["Add records"])
        self.assertNotIn("private", git(self.remote, "log", "-p", "handoffs"))

    def test_a_file_that_a_stop_took_away_is_not_staged_as_deleted(self) -> None:
        """The command moved the file aside, was stopped, and then came `git add --all`."""
        def save() -> None:
            with self.engine() as engine:
                engine.save(A, record("A2"), record("A").encode())

        for run in (self.take_all, save):
            with self.subTest(run=run.__name__):
                self.doCleanups()
                self.setUp()
                self.theirs({A: record("theirs")})

                def stop(run=run) -> None:
                    with mock.patch.object(publish, "_give_name", self.kill):
                        run()

                self.killed(stop)
                self.assertIsNone(self.text(A))
                (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
                git(self.handoffs, "add", "--all")
                self.assertIn("D", git(self.handoffs, "status", "--porcelain"))
                self.publish()
                self.take()
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "other")
                self.publish()
                self.assertEqual(self.remote_text(A), record("theirs").strip())
                self.assertEqual(self.text(A), record("theirs"))

    def test_the_repair_of_the_index_waits_for_a_busy_git(self) -> None:
        def stop() -> None:
            with mock.patch.object(publish, "_give_name", self.kill), self.engine() as engine:
                engine.save(A, record("A2"), record("A").encode())

        def stop_again() -> None:
            with mock.patch.object(publish.Engine, "_update_index", self.kill):
                self.publish()

        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        for busy in (True, False):
            with self.subTest(busy=busy):
                self.doCleanups()
                self.setUp()
                lock = self.vault / ".git/worktrees/Handoffs/index.lock"
                self.killed(stop)
                lock.unlink(missing_ok=True)
                git(self.handoffs, "add", "--all")
                if busy:
                    lock.write_text("", encoding="utf-8")
                    with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
                        self.publish({C: record("C")})
                else:
                    self.killed(stop_again)
                lock.unlink(missing_ok=True)
                self.publish()
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.assertEqual(self.text(A), record("A"))
                self.killed(stop)  # The next repair is done one time only.
                lock.unlink(missing_ok=True)
                for _again in range(2):
                    with self.engine():
                        pass
                    listed = git(self.handoffs, "ls-files", A)
                    git(self.handoffs, "rm", "--quiet", "--cached", "--ignore-unmatch", A)
                self.assertEqual(listed, "")

    def test_a_person_can_take_a_record_out_of_the_index_after_a_stop(self) -> None:
        """The command was stopped after its commit. No file was missing at any time."""
        real = publish.Engine._settle

        def settle(engine, again=False):
            return real(engine, again) if again else self.kill()

        def run() -> None:
            with mock.patch.object(publish.Engine, "_settle", settle), self.engine() as engine:
                engine.save(A, record("A2"), record("A").encode())
                engine._commit_records({A: engine._as_committed(A)[0]}, "x")

        self.killed(run)
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        git(self.handoffs, "rm", "--quiet", "-f", "--cached", A)
        with self.engine():
            pass
        self.assertEqual(git(self.handoffs, "ls-files", A), "")

    def test_a_commit_without_a_message_is_no_empty_commit_of_the_tool(self) -> None:
        write(self.handoffs, "notes.txt", "x\n")
        git(self.handoffs, "add", "notes.txt")
        git(self.handoffs, "commit", "--quiet", "--allow-empty-message", "--message", "")
        with self.engine() as engine:
            self.assertEqual([problem.case for problem in engine.is_stopped()], ["B5"])

    def test_a_deletion_that_a_person_staged_stays_staged(self) -> None:
        git(self.handoffs, "rm", "--quiet", "--cached", A)
        with self.engine() as engine:
            engine.save(A, record("A2"), record("A").encode())
            self.assertTrue(engine.publish([A], "x").pushed)
        self.assertEqual(self.remote_text(A), record("A2").strip())
        self.assertEqual(git(self.handoffs, "ls-files", A), "")

    def test_a_move_that_did_not_begin_is_dropped(self) -> None:
        """A person commits at the old place. Without a network, nothing else may change."""
        self.theirs({A: record("theirs")})
        real = publish._change_git

        def stop(*arguments, **options):
            if "update-ref" in arguments and "loreloom" in arguments:
                self.kill()
            return real(*arguments, **options)

        def run() -> None:
            with mock.patch.object(publish, "_change_git", stop):
                self.take_all()

        self.killed(run)
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        write(self.handoffs, B, record("by hand"))
        self.commit_by_hand(B)
        head = commits(self.handoffs)
        with self.engine() as engine:
            self.assertEqual((engine.held, commits(self.handoffs)), ({}, head))
            self.assertEqual(self.text(A), record("A"))
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.text(A), record("theirs"))

    def test_mine_after_a_repair_is_the_text_of_the_tool(self) -> None:
        def stop() -> None:
            with mock.patch.object(publish.Engine, "_keep_entry", self.kill), \
                    self.engine() as engine:
                engine.save(A, record("A2"), record("A").encode())

        self.killed(stop)
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        git(self.handoffs, "rm", "--quiet", "--cached", A)
        git(self.handoffs, "commit", "--quiet", "--message", "it saw a missing file")
        with self.engine() as engine:
            self.assertIn(A, engine.held)
            self.assertEqual(engine.resolve(mine=[A], remote=[]), [])
            self.assertTrue(engine.publish([], "x").pushed)
        self.assertEqual(self.remote_text(A), record("A2").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_an_older_text_of_the_tool_does_not_stay_staged(self) -> None:
        """The guide shows this undo. The next commit by hand must not bring T1 back."""
        self.commit({A: record("T1")})  # The computer is offline.
        with self.engine() as engine:
            engine.save(A, record("T1"), record("T1").encode())
        git(self.handoffs, "reset", "--quiet", "--soft", "HEAD~1")
        with self.engine() as engine:
            engine.save(A, record("T2"), record("T1").encode())
            self.assertTrue(engine.publish([A], "x").pushed)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_commit_of_an_older_text_does_not_stop_the_newer_one(self) -> None:
        with self.engine() as engine:
            engine.save(A, record("T1"), record("A").encode())
        git(self.handoffs, "add", A)
        with self.engine() as engine:
            engine.save(A, record("T2"), record("T1").encode())
            self.assertFalse(engine.is_edited(A))  # The staged text is no edit of a person.
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(A), record("T2").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_staged_edit_of_a_person_stays_when_the_tool_writes(self) -> None:
        write(self.handoffs, A, record("person"))
        git(self.handoffs, "add", A)
        write(self.handoffs, A, record("A"))
        with self.engine() as engine:
            engine.save(A, record("T2"), record("A").encode())
            self.assertTrue(engine.publish([A], "x").pushed)
        self.assertIn("person", git(self.handoffs, "show", f":{A}"))

    def test_no_empty_commit_of_the_tool_reaches_the_remote(self) -> None:
        """Another commit waits, so the branch has both. Its message stays."""
        write(self.handoffs, B, record("B2"))
        git(self.handoffs, "add", B)
        git(self.handoffs, "commit", "--quiet", "--message", "my B\n\nWhy.")
        write(self.handoffs, A, record("mine"))
        with self.engine() as engine:
            self.assertEqual(engine.resolve(mine=[], remote=[A]), [])
            engine.save(C, record("C"), None)
            self.assertTrue(engine.publish([C], "Add C").pushed)
        text = git(self.remote, "log", "--format=%B", "handoffs")
        self.assertNotIn(publish.MARK, text)
        self.assertIn("Add C\n\nmy B\n\nWhy.\n", text)
        self.assertEqual(self.engine_head(), git(self.remote, "rev-parse", "handoffs"))

    def test_mine_is_published_when_the_file_shows_the_other_version(self) -> None:
        self.theirs({A: record("theirs")})
        with self.engine() as engine:
            engine.save(A, record("tool"), record("A").encode())
        self.take()
        write(self.handoffs, A, record("tool"))
        self.commit_by_hand(A)
        write(self.handoffs, A, record("theirs"))
        with self.engine() as engine:
            self.assertEqual(engine.resolve(mine=[A], remote=[]), [])
            self.assertEqual(
                git(self.handoffs, "show", f"HEAD:{A}"), record("theirs").strip())
            self.assertTrue(engine.publish([], "x").pushed)
        self.assertEqual(self.remote_text(A), record("tool").strip())
        self.assertEqual(self.text(A), record("theirs"))

    def test_a_dropped_text_that_waits_never_comes_back(self) -> None:
        """It had no conflict, so only the decision can stop it. The text can be in a commit."""
        for committed in (False, True):
            for step in ("_reset_index", "_replace", "plan", "apply",
                         *(("_move", "_settle") if committed else ())):
                with self.subTest(committed=committed, step=step):
                    self.doCleanups()
                    self.setUp()
                    if committed:
                        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
                            with self.engine() as engine:
                                engine.save(A, record("dropped"), record("A").encode())
                                engine.publish([A], "x")
                    else:
                        with self.engine() as engine:
                            engine.save(A, record("dropped"), record("A").encode())

                    def drop(step=step) -> None:
                        with self.engine() as engine, \
                                mock.patch.object(publish.Engine, step, self.kill):
                            engine.resolve(mine=[], remote=[A])

                    self.killed(drop)
                    (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
                    self.publish()
                    if step not in ("_reset_index", "_replace"):
                        self.assertEqual(self.text(A), record("A"))
                    self.publish()
                    self.assertNotIn("dropped", git(self.remote, "log", "-p", "handoffs"))
                    with self.engine() as engine:  # The same command always works again.
                        engine.resolve(mine=[], remote=[A] if A in engine.held else [])
                    self.assertEqual(self.text(A), record("A"))
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_an_older_text_of_a_run_does_not_stay_staged(self) -> None:
        """The remote closed the run, and its version wins without a decision."""
        name = "bots/demo-bot/1.md"
        first = run_record()
        self.newer({name: first})
        self.take()
        for number in (1, 2):
            with self.subTest(number=number):
                texts = [first.replace("status: open", f"status: picked-up\npicked_up_by: r{n}")
                         for n in (7, 8)]
                with self.engine() as engine:
                    engine.save(name, texts[0], first.encode())
                git(self.handoffs, "add", name)
                if number == 2:
                    with self.engine() as engine:
                        engine.save(name, texts[1], texts[0].encode())
                closed = first.replace("status: open", f"status: closed\npicked_up_by: x{number}")
                self.newer({name: closed})
                self.take()
                self.assertEqual(self.text(name), closed)
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.newer({name: first})
                self.take()

    def test_an_empty_commit_of_a_person_stays(self) -> None:
        git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "my note")
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertIn("my note", git(self.remote, "log", "--format=%s", "handoffs"))

    def test_the_empty_commit_stays_on_this_computer(self) -> None:
        write(self.handoffs, A, record("mine"))
        with self.engine() as engine:
            self.assertEqual(engine.resolve(mine=[], remote=[A]), [])
        self.assertIn(publish.MARK, git(self.handoffs, "log", "--format=%s"))
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.newer({A: record("A2")})
        self.take()
        self.assertNotIn(publish.MARK, git(self.remote, "log", "--format=%s", "handoffs"))
        self.assertNotIn(publish.MARK, git(self.handoffs, "log", "--format=%s"))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_commit_that_is_faster_than_the_repair_is_seen(self) -> None:
        self.theirs({C: record("C"), A: record("theirs")})
        self.stop_a_take("_put_files")
        real, ran = publish.Engine._make_mark, []

        def mark(engine, parent):
            if not ran:  # The index still had the old version when this commit started.
                ran.append(1)
                index = engine.store / "slow-index"
                publish._change_git(self.handoffs, "read-tree", f"{parent}~1", index=index)
                tree = publish._change_git(self.handoffs, "write-tree", index=index)
                commit = publish._change_git(
                    self.handoffs, "commit-tree", tree, "-p", parent, "-m", "slow")
                git(self.handoffs, "update-ref", "refs/heads/handoffs", commit)
            return real(engine, parent)

        with mock.patch.object(publish.Engine, "_make_mark", mark):
            self.publish({B: record("B2")})
        self.assertEqual(self.remote_text(C), record("C").strip())
        self.assertEqual(self.remote_text(A), record("theirs").strip())
        self.assertEqual((self.text(C), self.text(A)), (record("C"), record("theirs")))
        self.publish()
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")


class SeventhEngineTests(SequenceCase):
    def test_a_deletion_needs_a_missing_file(self) -> None:
        """A stop took the file away, `git add --all` staged that, and a commit followed."""
        git(self.handoffs, "rm", "--quiet", "--cached", A)
        git(self.handoffs, "commit", "--quiet", "--message", "add B")
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        (self.handoffs / A).unlink()
        self.commit_by_hand(A)
        self.publish()
        self.assertNotIn(A, git(self.remote, "ls-tree", "-r", "--name-only", "handoffs"))

    def test_a_deletion_with_an_edit_in_the_file_waits(self) -> None:
        git(self.handoffs, "rm", "--quiet", "--cached", A)
        git(self.handoffs, "commit", "--quiet", "--message", "add B")
        write(self.handoffs, A, record("edit"))
        self.assertIn("file is still here", self.publish().others[0].text)
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual(self.text(A), record("edit"))

    def test_an_amended_empty_commit_is_checked(self) -> None:
        with self.engine() as engine:
            engine._refuse_open_commits()
        write(self.handoffs, "notes.txt", "x\n")
        git(self.handoffs, "add", "notes.txt")
        git(self.handoffs, "commit", "--quiet", "--amend", "--no-edit")
        with self.engine() as engine:
            self.assertEqual([problem.case for problem in engine.is_stopped()], ["B5"])

    def test_a_commit_that_ends_before_the_publication_wins(self) -> None:
        """It has the text that waits and an edit of the person on top."""
        for name, moment in (
            (name, moment) for name in (A, C)
            for moment in ("fetch", "check", "_commit_records", "_push")
        ):
            with self.subTest(name=name, moment=moment):
                self.doCleanups()
                self.setUp()
                before = record("A").encode() if name == A else None
                with self.engine() as engine:
                    engine.save(name, record("tool"), before)
                write(self.handoffs, name, record("person"))
                git(self.handoffs, "add", name)
                commit, codes = OpenCommit(self), []
                real = getattr(publish.Engine, moment)

                def end(engine, *arguments, _real=real, _codes=codes, _commit=commit, **options):
                    if not _codes:
                        _codes.append(_commit.finish())
                    return _real(engine, *arguments, **options)

                with mock.patch.object(publish.Engine, moment, end), self.engine() as engine:
                    engine.fetch()
                    self.assertEqual(engine.resolve([], []), [])
                    engine.publish([], "x")
                if codes[0] == 0:
                    self.assertEqual(self.remote_text(name), record("person").strip())
                else:  # Git refused it, so nothing of the person is lost.
                    self.assertEqual(self.remote_text(name), record("tool").strip())
                self.assertEqual(self.text(name), record("person"))

    def test_the_journal_stays_when_the_branch_cannot_move(self) -> None:
        write(self.handoffs, A, record("old edit"))
        git(self.handoffs, "add", A)
        write(self.handoffs, A, record("A"))
        commit = OpenCommit(self)
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        result = self.publish_of(A, record("tool"), record("A"))
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        lock.unlink()
        self.assertEqual(commit.finish(), 0)
        self.publish()
        with self.engine() as engine:
            self.assertEqual(engine.held[A]["text"], record("tool"))
        self.assertEqual(self.remote_text(A), record("A").strip())

    def test_one_command_needs_one_empty_commit(self) -> None:
        with mock.patch.object(
                publish.Engine, "_make_mark", autospec=True,
                side_effect=publish.Engine._make_mark) as made:
            self.publish_of(A, record("tool"), record("A"))
        self.assertEqual(made.call_count, 1)

    def test_a_wrong_commit_just_before_the_publication_stays_here(self) -> None:
        with self.engine() as engine:
            engine.save(C, record("C"), None)
        write(self.handoffs, "notes.txt", "x\n")
        git(self.handoffs, "add", "notes.txt")
        commit, real = OpenCommit(self), publish.Engine._refuse_open_commits

        def refuse(engine, *arguments):
            commit.finish()
            return real(engine, *arguments)

        with mock.patch.object(publish.Engine, "_refuse_open_commits", refuse):
            result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B5"])
        self.assertNotIn("notes.txt", git(self.remote, "log", "--name-only", "handoffs"))

    def publish_of(self, name: str, text: str, before: str):
        with self.engine() as engine:
            self.assertTrue(engine.save(name, text, before.encode()))
            return engine.publish([name], "x")

    def test_mine_after_a_stopped_decision_needs_one_command(self) -> None:
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
            self.publish_of(A, record("tool"), record("A"))
        self.theirs({A: record("theirs")})

        def drop() -> None:
            with self.engine() as engine, \
                    mock.patch.object(publish.Engine, "_take_remote", self.kill):
                engine.fetch()
                engine.resolve(mine=[], remote=[A])

        self.killed(drop)
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
        write(self.handoffs, A, record("edit"))
        with self.engine() as engine:
            self.assertEqual(engine.resolve(mine=[A], remote=[]), [])
            self.assertEqual(engine.held, {})
            self.assertTrue(engine.publish([], "x").pushed)
        self.assertEqual(self.remote_text(A), record("tool").strip())
        self.assertEqual(self.text(A), record("edit"))


class DecisionCase(SequenceCase):
    def save(self, name: str, text: str, before: str | None) -> None:
        with self.engine() as engine:
            self.assertTrue(engine.save(name, text, before and before.encode()))

    def free_lock(self) -> None:
        (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)

    def killed_in(self, step: str, run) -> None:
        def stop() -> None:
            with mock.patch.object(publish.Engine, step, self.kill):
                run()

        self.killed(stop)
        self.free_lock()

    def resolve(self, mine=(), remote=()) -> None:
        with self.engine() as engine:
            engine.fetch()
            self.assertEqual(engine.resolve(mine=list(mine), remote=list(remote)), [])


class EighthEngineTests(DecisionCase):
    def test_no_commit_of_the_tool_has_an_earlier_id(self) -> None:
        """The clock does not move, and the same decision is tried again and again."""
        write(self.handoffs, B, record("mine"))
        self.commit_by_hand(B)
        write(self.handoffs, A, record("private"))
        git(self.handoffs, "add", A)
        places = [git(self.handoffs, "rev-parse", "HEAD")]
        commit = OpenCommit(self)
        now = publish.time.time()
        with mock.patch.object(publish.time, "time", return_value=now), \
                mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
            for _again in range(4):
                with self.engine() as engine:
                    engine.resolve(mine=[], remote=[A])
                    engine.publish([], "x")
                place = git(self.handoffs, "rev-parse", "HEAD")
                self.assertNotIn(place, places)
                places.append(place)
        self.assertNotEqual(commit.finish(), 0)
        self.publish()
        self.assertNotIn("private", git(self.remote, "log", "-p", "handoffs"))
        self.assertEqual(self.remote_text(B), record("mine").strip())

    def test_a_commit_that_ends_while_the_branch_is_locked_is_seen(self) -> None:
        """The branch cannot move in the save, and it can move a moment later."""
        for later in ("publish", "resolve", "next save"):
            with self.subTest(later=later):
                self.doCleanups()
                self.setUp()
                write(self.handoffs, A, record("old edit"))
                git(self.handoffs, "add", A)
                write(self.handoffs, A, record("A"))
                commit = OpenCommit(self)
                full = publish.vaultlib.ToolError("locked")
                with self.engine() as engine:
                    with mock.patch.object(
                            publish.Engine, "_refuse_open_commits", side_effect=full):
                        engine.save(A, record("tool"), record("A").encode())
                    self.assertEqual(commit.finish(), 0)
                    if later == "resolve":
                        write(self.handoffs, B, record("edit"))
                        engine.resolve(mine=[], remote=[B])
                    if later == "next save":
                        engine.save(B, record("tool B"), record("B").encode())
                    engine.publish([A], "x")
                    self.assertEqual(engine.held[A]["text"], record("tool"))
                self.assertEqual(self.remote_text(A), record("A").strip())
                self.assertNotIn("old edit", git(self.remote, "log", "-p", "handoffs"))
                self.killed_in("close", self.publish)  # The journal is not used again.
                self.assertEqual(self.text(A), record("tool"))

    def test_a_commit_that_starts_while_the_index_is_free_is_refused(self) -> None:
        """The command had to wait for another Git, so its first empty commit is too old."""
        def move() -> None:
            self.theirs({C: record("C")})
            self.killed_in("_put_files", self.take_all)

        def save() -> None:
            self.killed_in(
                "_keep_entry", lambda: self.save(B, record("tool B"), record("B")))

        lock = ".git/worktrees/Handoffs/index.lock"
        for before in (move, save):
            with self.subTest(before=before.__name__):
                self.doCleanups()
                self.setUp()
                before()
                write(self.handoffs, A, record("draft"))
                git(self.handoffs, "add", A)
                (self.vault / lock).write_text("", encoding="utf-8")
                commits = []
                context = mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2)
                with context, self.engine() as engine:
                    (self.vault / lock).unlink()
                    if before is save:
                        commits.append(OpenCommit(self))

                    real_lock = publish.Engine._locked_index

                    def locked(engine, _real=real_lock):
                        if not commits:
                            commits.append(OpenCommit(self))
                        return _real(engine)

                    with mock.patch.object(publish.Engine, "_locked_index", locked):
                        self.assertEqual(engine.resolve(mine=[], remote=[A]), [])
                self.assertNotEqual(commits[0].finish(), 0)
                self.publish()
                self.assertNotIn("draft", git(self.remote, "log", "-p", "handoffs"))

    def test_a_problem_of_git_does_not_stop_the_next_record(self) -> None:
        broken = {name: "" for name in (
            "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
        write(self.handoffs, A, record("old edit"))
        git(self.handoffs, "add", A)
        write(self.handoffs, A, record("A"))
        commit = OpenCommit(self)
        with mock.patch.dict(os.environ, broken):
            self.save(A, record("tool"), record("A"))
            self.save(B, record("tool B"), record("B"))
            self.save(C, record("C"), None)
        self.assertEqual(self.text(C), record("C"))
        self.assertEqual(commit.finish(), 0)
        self.publish()
        with self.engine() as engine:  # The commit was faster than the protection.
            self.assertEqual(engine.held[A]["text"], record("tool"))
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual(self.remote_text(B), record("tool B").strip())
        self.assertEqual(self.remote_text(C), record("C").strip())

    def test_a_stopped_decision_waits_while_the_draft_is_staged(self) -> None:
        self.save(A, record("dropped"), record("A"))
        git(self.handoffs, "add", A)
        write(self.handoffs, A, record("A"))
        self.killed_in("_take_remote", lambda: self.resolve(remote=[A]))
        self.publish()
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        self.resolve(remote=[A])
        with self.engine() as engine:
            self.assertEqual(engine.held, {})
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_mine_drops_a_staged_draft_of_a_committed_text(self) -> None:
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
            with self.engine() as engine:
                engine.save(A, record("tool"), record("A").encode())
                engine.publish([A], "x")
        write(self.handoffs, A, record("draft"))
        git(self.handoffs, "add", A)
        write(self.handoffs, A, record("tool"))
        self.resolve(mine=[A])
        self.assertTrue(self.publish().pushed)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assertIn("staged version", self.stderr.getvalue())

    def test_mine_after_a_stop_takes_the_commit_of_the_person(self) -> None:
        write(self.handoffs, A, record("person"))
        self.commit_by_hand(A)
        self.theirs({A: record("theirs")})
        self.killed_in("_take_remote", lambda: self.resolve(remote=[A]))
        self.resolve(mine=[A])
        with self.engine() as engine:
            self.assertEqual(engine.held, {})
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(A), record("person").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_repair_keeps_a_deletion_that_was_staged_before(self) -> None:
        for step in ("_replace", "_give_name"):
            with self.subTest(step=step):
                self.doCleanups()
                self.setUp()
                git(self.handoffs, "rm", "--quiet", "--cached", A)

                def stop(step=step) -> None:
                    owner = publish.Engine if step == "_replace" else publish
                    with mock.patch.object(owner, step, self.kill):
                        self.save(A, record("tool"), record("A"))

                self.killed(stop)
                self.free_lock()
                with self.engine():
                    pass
                self.assertEqual(git(self.handoffs, "ls-files", A), "")
                self.assertEqual(self.text(A), record("A"))

    def test_an_unreadable_commit_stops_the_plan(self) -> None:
        write(self.handoffs, B, record("mine"))
        self.commit_by_hand(B)
        real = publish._changes

        def changes(*arguments, **options):
            return None if "-1" in arguments else real(*arguments, **options)

        with mock.patch.object(publish, "_changes", changes), self.engine() as engine:
            with self.assertRaises(publish.vaultlib.ToolError):
                engine.plan()

    def test_the_way_back_to_the_first_text_leaves_nothing_staged(self) -> None:
        self.save(A, record("T1"), record("A"))
        git(self.handoffs, "add", A)
        self.save(A, record("A"), record("T1"))
        self.publish()
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")


class NinthEngineTests(DecisionCase):
    def stage(self, name: str, draft: str, file: str) -> None:
        write(self.handoffs, name, draft)
        git(self.handoffs, "add", name)
        write(self.handoffs, name, file)

    def test_a_push_that_arrives_late_is_no_way_back(self) -> None:
        """The remote accepts the first commit after the client has given up."""
        write(self.handoffs, B, record("mine"))
        self.commit_by_hand(B)
        place = git(self.handoffs, "rev-parse", "HEAD")
        self.stage(A, record("private"), record("private"))
        commit = OpenCommit(self)
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}), self.engine() as engine:
            engine.resolve(mine=[], remote=[A])
            engine.publish([], "x")
        git(self.handoffs, "push", "--quiet", str(self.remote), f"{place}:refs/heads/handoffs")
        self.assertTrue(self.publish().pushed)
        self.take()
        self.assertNotEqual(git(self.handoffs, "rev-parse", "HEAD"), place)
        self.assertNotEqual(commit.finish(), 0)
        self.publish()
        self.assertNotIn("private", git(self.remote, "log", "-p", "handoffs"))
        self.assertNotIn(publish.MARK, git(self.remote, "log", "--format=%s", "handoffs"))

    def test_a_commit_of_a_person_in_this_second_is_no_way_back(self) -> None:
        """Without the list of places, the empty commit would be on the remote."""
        write(self.handoffs, B, record("mine"))
        with mock.patch.dict(os.environ, {"TZ": "UTC"}):
            self.commit_by_hand(B)
        place = git(self.handoffs, "rev-parse", "HEAD")
        now = int(git(self.handoffs, "log", "-1", "--format=%ct"))
        write(self.handoffs, A, record("edit"))
        with mock.patch.object(publish.time, "time", return_value=now), \
                mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": f"@{now} +0000"}):
            self.killed_in("_take_remote", lambda: self.resolve(remote=[A]))
            self.assertTrue(self.publish().pushed)
        self.assertNotEqual(git(self.handoffs, "rev-parse", "HEAD"), place)
        self.assertNotIn(publish.MARK, git(self.remote, "log", "--format=%s", "handoffs"))

    def test_the_way_back_is_closed_without_the_list_of_places(self) -> None:
        """Git forgets the list after some time, or when the owner turns it off."""
        self.theirs({B: record("theirs B")})
        write(self.handoffs, B, record("edit"))
        self.take()  # B waits for a decision.
        place = git(self.handoffs, "rev-parse", "HEAD")
        self.commit_by_hand(B)
        git(self.handoffs, "reflog", "expire", "--expire=now", "--all")
        self.publish()
        self.assertNotEqual(git(self.handoffs, "rev-parse", "HEAD"), place)

    def test_a_plan_from_before_a_hold_does_not_end_it(self) -> None:
        self.stage(A, record("old edit"), record("A"))
        commit = OpenCommit(self)
        full = publish.vaultlib.ToolError("locked")
        with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
            self.save(A, record("tool"), record("A"))
        self.assertEqual(commit.finish(), 0)
        with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
            context = self.engine()
            engine = context.__enter__()
        try:
            plan = engine.plan()
            engine.save(B, record("tool B"), record("B").encode(), plan=plan)
            engine.publish([B], "x")
            self.assertEqual(engine.held[A]["text"], record("tool"))
        finally:
            context.__exit__(None, None, None)
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual(self.remote_text(B), record("tool B").strip())

    def test_a_stopped_decision_about_a_conflict_keeps_the_draft_in_mind(self) -> None:
        self.stage(A, record("draft"), record("draft"))
        self.theirs({A: record("theirs")})
        self.take()
        self.killed_in("_take_remote", lambda: self.resolve(remote=[A]))
        write(self.handoffs, A, record("theirs"))
        self.publish()
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        self.resolve(remote=[A])
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_mine_drops_a_staged_draft_and_keeps_a_later_edit(self) -> None:
        write(self.handoffs, A, record("mine"))
        self.commit_by_hand(A)
        self.stage(A, record("draft"), record("later"))
        self.resolve(mine=[A])
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(A), record("mine").strip())
        self.assertEqual(self.text(A), record("later"))
        self.assertEqual(git(self.handoffs, "diff", "--cached"), "")
        self.assertIn("staged version", self.stderr.getvalue())

    def test_mine_can_be_the_version_from_before_both_changes(self) -> None:
        for text in (record("A1"), record("A")):
            write(self.handoffs, A, text)
            self.commit_by_hand(A)
        self.theirs({A: record("A2")})
        self.killed_in("_take_remote", lambda: self.resolve(remote=[A]))
        self.resolve(mine=[A])
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual(self.text(A), record("A"))

    def test_a_repair_of_a_move_keeps_a_deletion_that_was_staged_before(self) -> None:
        git(self.handoffs, "rm", "--quiet", "--cached", A)
        self.theirs({A: record("theirs"), C: record("C")})
        self.killed_in("_put_files", self.take_all)
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        self.assertEqual(git(self.handoffs, "ls-files", A), "")
        self.assertEqual(self.text(C), record("C"))

    def test_the_index_is_cleaned_when_git_is_free_again(self) -> None:
        self.save(A, record("T1"), record("A"))
        git(self.handoffs, "add", A)
        with self.engine() as engine:
            engine.save(A, record("A"), record("T1").encode())
            engine.finish()
            lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), self.engine():
            pass
        lock.unlink()
        self.publish()
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_staged_draft_keeps_the_record_waiting(self) -> None:
        """No stop, no open editor. The file itself already has the version of the remote."""
        for early in (True, False):
            with self.subTest(early=early):
                self.doCleanups()
                self.setUp()
                self.stage(A, record("draft"), record("theirs") if early else record("draft"))
                self.theirs({A: record("theirs")})
                self.assertEqual(self.take(), {A: "conflict"})
                write(self.handoffs, A, record("theirs"))
                with self.engine() as engine:
                    self.assertEqual(list(engine.held), [A])
                self.resolve(remote=[A])
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.assertIn("staged version", self.stderr.getvalue())

    def test_a_staged_deletion_keeps_a_stopped_decision_open(self) -> None:
        git(self.handoffs, "rm", "--quiet", "--cached", A)
        self.killed_in("_take_remote", lambda: self.resolve(remote=[A]))
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        self.resolve(remote=[A])
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_second_save_does_not_hide_a_faster_commit(self) -> None:
        self.stage(A, record("important"), record("A"))
        commit = OpenCommit(self)
        full = publish.vaultlib.ToolError("no name")
        with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
            self.save(A, record("picked up"), record("A"))
            self.assertEqual(commit.finish(), 0)
            self.save(A, record("closed"), record("picked up"))
        self.publish()
        with self.engine() as engine:
            self.assertEqual(engine.held[A]["text"], record("closed"))
        self.assertEqual(self.remote_text(A), record("A").strip())

    def test_a_decision_also_ends_the_protection(self) -> None:
        full = publish.vaultlib.ToolError("locked")
        self.theirs({A: record("theirs")})
        with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
            self.save(A, record("tool"), record("A"))
            context = self.engine()
            engine = context.__enter__()
        try:
            engine.fetch()
            self.assertEqual(engine.resolve(mine=[], remote=[A]), [])
            engine.publish([], "x")
            self.assertEqual(engine.held, {})
        finally:
            context.__exit__(None, None, None)
        self.assertEqual(self.text(A), record("theirs"))
        self.assertEqual(self.remote_text(A), record("theirs").strip())

    def test_an_open_commit_does_not_keep_an_older_staged_text(self) -> None:
        self.save(A, record("T1"), record("A"))
        git(self.handoffs, "add", A)
        with self.engine() as engine:
            engine.save(A, record("A"), record("T1").encode())
        commit = OpenCommit(self)
        self.publish()
        self.assertNotEqual(commit.finish(), 0)
        self.publish()
        self.assertNotIn("title: T1", git(self.remote, "log", "-p", "handoffs"))

    def test_a_faster_commit_is_seen_when_no_text_waits(self) -> None:
        full = publish.vaultlib.ToolError("locked")
        for texts in ([], ["T1", "A"]):  # A stopped save, or a way back to the first text.
            with self.subTest(texts=texts):
                self.doCleanups()
                self.setUp()
                self.stage(A, record("draft"), record("A"))
                commit = OpenCommit(self)
                if not texts:
                    self.killed_in("_replace", lambda: self.save(A, record("T"), record("A")))
                with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
                    before = "A"
                    for text in texts:
                        self.save(A, record(text), record(before))
                        before = text
                    with self.engine():
                        pass
                self.assertEqual(commit.finish(), 0)
                with mock.patch.object(publish.Engine, "_recover"), self.engine() as engine:
                    engine.publish([], "x")
                self.publish()
                self.assertNotIn("draft", git(self.remote, "log", "-p", "handoffs"))
                self.assertEqual(self.remote_text(A), record("A").strip())

    def test_each_replaced_commit_of_a_person_has_a_copy(self) -> None:
        write(self.handoffs, B, record("mine"))
        self.commit_by_hand(B)
        place = git(self.handoffs, "rev-parse", "HEAD")
        write(self.handoffs, A, record("edit"))
        self.theirs({C: record("C")})
        self.resolve(remote=[A])
        self.assertIn("refs/loreloom/before/", git(
            self.handoffs, "for-each-ref", f"--contains={place}", "refs/loreloom/before"))


class TenthEngineTests(DecisionCase):
    """The branch moves before a command looks at anything that is still open."""

    def test_a_commit_that_is_open_while_a_record_settles_is_refused(self) -> None:
        write(self.handoffs, A, record("draft"))
        git(self.handoffs, "add", A)
        self.theirs({A: record("theirs")})
        self.assertEqual(self.take(), {A: "conflict"})
        commit = OpenCommit(self)
        git(self.handoffs, "restore", "--staged", "--worktree", A)
        self.publish()
        with self.engine() as engine:
            self.assertEqual(engine.held, {})
        self.assertNotEqual(commit.finish(), 0)
        self.publish()
        self.assertEqual(self.remote_text(A), record("theirs").strip())
        self.assertNotIn("draft", git(self.remote, "log", "-p", "handoffs"))

    def test_nothing_is_forgotten_while_the_branch_cannot_move(self) -> None:
        self.theirs({A: record("theirs")})
        write(self.handoffs, A, record("draft"))
        self.assertEqual(self.take(), {A: "conflict"})
        write(self.handoffs, A, record("theirs"))
        full = publish.vaultlib.ToolError("locked")
        with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full), \
                self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        with self.engine() as engine:
            self.assertEqual(engine.held, {})

    def test_a_commit_that_is_open_while_a_new_record_is_removed_is_refused(self) -> None:
        self.save(C, record("removed"), None)
        git(self.handoffs, "add", C)
        commit = OpenCommit(self)
        git(self.handoffs, "rm", "--quiet", "-f", C)
        self.publish()
        self.assertNotEqual(commit.finish(), 0)
        self.publish()
        self.assertNotIn("removed", git(self.remote, "log", "-p", "handoffs"))

    def test_an_amended_commit_after_a_stop_does_not_undo_the_remote(self) -> None:
        for step in ("_put_files", "_update_index"):
            for undo in ("amend", "reset"):
                with self.subTest(step=step, undo=undo):
                    self.doCleanups()
                    self.setUp()
                    write(self.handoffs, B, record("mine"))
                    self.commit_by_hand(B)
                    self.theirs({A: record("theirs")})
                    self.killed_in(step, self.take_all)
                    write(self.handoffs, B, record("mine again"))
                    git(self.handoffs, "add", B)
                    if undo == "amend":
                        git(self.handoffs, "commit", "--quiet", "--amend", "--no-edit")
                    else:
                        base = git(self.handoffs, "merge-base", "HEAD", "origin/handoffs")
                        git(self.handoffs, "reset", "--quiet", "--soft", base)
                        git(self.handoffs, "commit", "--quiet", "--message", "again")
                    self.publish()
                    self.publish()
                    self.assertEqual(self.remote_text(A), record("theirs").strip())
                    self.assertEqual(self.remote_text(B), record("mine again").strip())
                    self.assertEqual(self.text(A), record("theirs"))
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_reset_to_the_old_place_after_a_stop_is_seen(self) -> None:
        self.theirs({A: record("theirs")})
        old = git(self.handoffs, "rev-parse", "HEAD")
        self.killed_in("_update_index", self.take_all)
        git(self.handoffs, "reset", "--quiet", "--soft", old)
        with self.engine():
            pass
        write(self.handoffs, B, record("mine"))
        self.commit_by_hand(B)
        self.publish()
        self.assertEqual(self.remote_text(A), record("theirs").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_commit_with_an_older_text_during_the_cleanup_waits(self) -> None:
        """Another Git has the index, and then the commit ends before the cleanup."""
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        self.save(A, record("T1"), record("A"))
        git(self.handoffs, "add", A)
        self.save(A, record("A"), record("T1"))
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
            self.publish()
        lock.unlink()
        git(self.handoffs, "commit", "--quiet", "--message", "other")
        self.publish()
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertNotIn("title: T1", git(self.remote, "log", "-p", "handoffs"))
        self.assertEqual(self.text(A), record("A"))

    def test_a_commit_that_ends_during_the_cleanup_is_refused(self) -> None:
        self.save(A, record("T1"), record("A"))
        git(self.handoffs, "add", A)
        self.save(A, record("A"), record("T1"))
        commit, real, codes = OpenCommit(self), publish.Engine._clean_index, []

        def clean(engine) -> None:
            if engine._state["stale"] and not codes:
                codes.append(commit.finish())
            real(engine)

        with mock.patch.object(publish.Engine, "_clean_index", clean):
            self.publish()
        self.assertNotEqual(codes[0], 0)
        self.assertEqual(self.remote_text(A), record("A").strip())

    def test_a_deletion_that_is_staged_after_a_stop_stays(self) -> None:
        """The file was at its place all the time, so the stop is not the cause."""
        write(self.handoffs, A, record("draft"))
        git(self.handoffs, "add", A)
        self.theirs({A: record("theirs"), C: record("C")})
        self.killed_in("_put_files", self.take_all)
        git(self.handoffs, "rm", "--quiet", "-f", "--cached", A)
        with self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
        self.assertEqual(git(self.handoffs, "ls-files", A), "")
        self.killed_in("_replace", lambda: self.save(B, record("tool"), record("B")))
        git(self.handoffs, "rm", "--quiet", "-f", "--cached", B)
        with self.engine():
            pass
        self.assertEqual(git(self.handoffs, "ls-files", B), "")

    def test_a_removed_record_does_not_come_back_from_a_busy_index(self) -> None:
        self.save(C, record("T1"), None)
        git(self.handoffs, "add", C)
        self.save(C, record("T2"), record("T1"))
        (self.handoffs / C).unlink()
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), self.engine():
            pass
        lock.unlink()
        git(self.handoffs, "commit", "--quiet", "--message", "other")
        self.publish()
        self.publish()
        self.assertNotIn(C, git(self.remote, "ls-tree", "-r", "--name-only", "handoffs"))
        self.assertIsNone(self.text(C))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_an_expired_list_of_places_still_has_the_last_one(self) -> None:
        write(self.handoffs, B, record("mine"))
        self.commit_by_hand(B)
        place = git(self.handoffs, "rev-parse", "HEAD")
        git(self.handoffs, "reflog", "expire", "--expire=now", "--all")
        write(self.handoffs, A, record("private"))
        git(self.handoffs, "add", A)
        commit = OpenCommit(self)
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}), self.engine() as engine:
            engine.resolve(mine=[], remote=[A])
            engine.publish([], "x")
        git(self.handoffs, "push", "--quiet", str(self.remote), f"{place}:refs/heads/handoffs")
        self.take()
        self.assertNotEqual(commit.finish(), 0)

    def test_an_edit_during_a_decision_does_not_change_it(self) -> None:
        write(self.handoffs, A, record("mine"))
        self.commit_by_hand(A)
        self.theirs({A: record("theirs")})
        self.killed_in("_take_remote", lambda: self.resolve(remote=[A]))
        real = publish.Engine.plan

        def plan(engine, *arguments, **options):
            write(self.handoffs, A, record("later"))
            return real(engine, *arguments, **options)

        with mock.patch.object(publish.Engine, "plan", plan):
            self.resolve(mine=[A])
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(A), record("mine").strip())
        self.assertEqual(self.text(A), record("later"))

    def test_a_locked_branch_does_not_stop_a_save_while_the_index_is_not_clean(self) -> None:
        with self.engine() as engine:
            engine._state["stale"] = {A: [None]}
            engine._store()
        git(self.handoffs, "rm", "--quiet", "-f", "--cached", A)
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        self.save(C, record("C"), None)
        lock.unlink()
        self.assertEqual(self.text(C), record("C"))
        self.assertTrue(self.publish().pushed)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_the_repair_of_a_move_does_not_end_a_hold_of_the_protection(self) -> None:
        write(self.handoffs, A, record("draft"))
        git(self.handoffs, "add", A)
        write(self.handoffs, A, record("A"))
        commit = OpenCommit(self)
        full = publish.vaultlib.ToolError("locked")
        with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
            self.save(A, record("tool"), record("A"))
        self.assertEqual(commit.finish(), 0)
        self.theirs({B: record("theirs B")})

        def run() -> None:
            with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full), \
                    mock.patch.object(publish.Engine, "_put_files", self.kill):
                self.take_all()

        self.killed(run)
        self.free_lock()
        with self.engine() as engine:
            self.assertEqual(engine.held[A]["text"], record("tool"))
        self.publish()
        self.assertEqual(self.remote_text(A), record("A").strip())
        self.assertEqual(self.text(B), record("theirs B"))

    def test_an_unreadable_list_of_places_stops_the_move(self) -> None:
        self.theirs({A: record("theirs")})
        real = publish._git

        def fail(folder, *arguments, **options):
            if "-g" in arguments:
                return publish.subprocess.CompletedProcess([], 128, b"", b"fatal: bad")
            return real(folder, *arguments, **options)

        head = commits(self.handoffs)
        with mock.patch.object(publish, "_git", fail), self.engine() as engine:
            engine.fetch()
            with self.assertRaises(publish.vaultlib.ToolError):
                engine.apply(engine.plan())
        self.assertEqual(commits(self.handoffs), head)


class SixthSessionTests(SyncCase):
    def open_draft(self) -> OpenCommit:
        self.path.write_text(self.old + "private\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        return OpenCommit(self)

    def assert_no_draft(self) -> None:
        self.assertNotIn("private", git(self.remote, "log", "-p", "handoffs"))

    def test_an_offline_command_does_not_build_on_an_old_commit(self) -> None:
        for command in (("pickup", "--by", "codex"), ("close",)):
            with self.subTest(command=command):
                self.doCleanups()
                self.setUp()
                if command[0] == "close":
                    self.run_tool("pickup", str(self.path), "--by", "codex")
                clean = self.path.read_text()
                commit = self.open_draft()
                self.keep("remote")
                self.assertNotEqual(commit.finish(), 0)
                with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
                    result = self.run_tool(command[0], str(self.path), *command[1:])
                self.assertEqual(result.code, 6, result)
                self.sync()
                self.assert_no_draft()
                self.assertNotEqual(self.published(), clean)
                self.assert_settled(self.published())

    def test_a_stop_at_each_step_of_a_decision_keeps_it_open(self) -> None:
        """No step may leave the draft in an open commit that Git still accepts."""
        for side, step in (
            (side, step) for side in ("remote", "mine")
            for step in ("_reset_index", "_change_index", "_take_remote", "plan", "_make_mark",
                         "_move", "_store", "_settle")
            if (side, step) != ("mine", "_take_remote")
        ):
            with self.subTest(side=side, step=step):
                self.doCleanups()
                self.setUp()
                self.make_conflict()
                self.write_session("Waits")
                write(self.handoffs, "projects/notes/by-hand.md", THEIRS)
                git(self.handoffs, "add", "projects/notes/by-hand.md")
                git(self.handoffs, "commit", "--quiet", "--message", "one more")
                commit = self.open_draft()
                child = os.fork()
                if not child:
                    try:
                        with mock.patch.object(results.publish.Engine, step, SequenceCase.kill):
                            self.keep(side)
                    finally:
                        os._exit(1)
                self.assertEqual(os.waitpid(child, 0)[1], signal.SIGKILL)
                (self.vault / ".git/worktrees/Handoffs/index.lock").unlink(missing_ok=True)
                with contextlib.suppress(AssertionError):
                    self.sync()
                commit.finish()
                for _again in range(2):
                    with contextlib.suppress(AssertionError):
                        self.sync()
                if not self.held():  # The next commit by hand must not find the draft.
                    git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "z")
                    with contextlib.suppress(AssertionError):
                        self.sync()
                self.assert_no_draft()

    def test_a_save_during_the_decision_keeps_the_decision_open(self) -> None:
        self.make_conflict()
        commit, real = self.open_draft(), results.publish._give_name

        def save(source, target):
            if target == self.path:
                self.path.write_text(self.old + "typed\n", encoding="utf-8")
            return real(source, target)

        with mock.patch.object(results.publish, "_give_name", save):
            self.keep("remote", code=2)
        self.assertEqual(self.held(), [NAME])
        self.assertNotEqual(commit.finish(), 0)
        self.sync(code=6)
        self.assert_no_draft()
        self.keep("remote")
        self.assert_settled(THEIRS)

    def test_the_second_record_of_a_failed_decision_can_be_tried_again(self) -> None:
        self.make_conflict()
        other = "projects/notes/other.md"
        self.push_from_other(other, self.old)
        self.sync(code=6)
        path = self.handoffs / other
        path.write_text(self.old + "mine\n", encoding="utf-8")
        git(self.other, "rm", "--quiet", other)
        git(self.other, "commit", "--quiet", "--message", "gone")
        git(self.other, "push", "--quiet", str(self.remote), "handoffs")
        self.sync(code=6)
        self.assertEqual(self.held(), sorted([NAME, other]))
        keep = ("--keep", "remote", f"Handoffs/{NAME}", "--keep", "remote", f"Handoffs/{other}")
        real = results.publish._give_name

        def save(source, target):
            if target == self.path:
                self.path.write_text("typed\n", encoding="utf-8")
            return real(source, target)

        with mock.patch.object(results.publish, "_give_name", save):
            self.sync(*keep, code=2)
        self.sync(*keep)
        self.assertFalse(path.exists())
        self.assert_settled(THEIRS)

    def test_mine_drops_the_text_of_an_open_commit(self) -> None:
        """The disk is full after the decision, so the branch does not move."""
        self.make_conflict()
        mine = json.loads(
            (self.vault / ".git/loreloom/state.json").read_text())["held"][NAME]["text"]
        commit = self.open_draft()
        full = OSError(28, "No space left on device")
        with mock.patch.object(results.publish.Engine, "_commit_records", side_effect=full):
            self.keep("mine", code=6)
        self.assertNotEqual(commit.finish(), 0)
        self.sync(code=2)  # The file still has the draft, and it is an edit of a person.
        self.assertEqual(self.published(), mine)
        self.assert_no_draft()


    def test_a_dropped_commit_is_no_staged_version(self) -> None:
        self.path.write_text(self.old + "mine\n", encoding="utf-8")
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "mine")
        text = self.keep("remote")
        self.assertIn("that was here", text)
        self.assertNotIn("staged version", text)
        self.assert_settled(self.old)

    def test_without_auto_push_the_branch_is_the_business_of_the_person(self) -> None:
        self.configure("auto_push = true", "auto_push = false")
        head = commits(self.handoffs)
        child = os.fork()
        if not child:
            with mock.patch.object(results.publish, "_give_name", SequenceCase.kill):
                self.run_tool("pickup", str(self.path), "--by", "codex")
            os._exit(1)
        self.assertEqual(os.waitpid(child, 0)[1], signal.SIGKILL)
        self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
        self.assertEqual(commits(self.handoffs), head)
        with results.publish.opened(results.vaultlib.handoff_settings(self.vault)) as engine:
            self.assertIn("restore", engine.way_back("projects/notes/new.md"))

    def test_mine_with_a_commit_drops_a_staged_draft_for_ever(self) -> None:
        self.make_conflict()
        self.path.write_text(self.old + "chosen\n", encoding="utf-8")
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "chosen")
        commit = self.open_draft()
        self.path.write_text(self.old + "chosen\n", encoding="utf-8")
        self.assertIn("staged version", self.keep("mine"))
        self.assertNotEqual(commit.finish(), 0)
        self.sync()
        self.assert_no_draft()
        self.assert_settled(self.old + "chosen\n")

    def test_a_plain_sync_does_not_move_a_settled_branch(self) -> None:
        self.sync()
        self.assertEqual(git(self.handoffs, "rev-parse", "HEAD"),
                         git(self.remote, "rev-parse", "handoffs"))

    def test_an_error_in_a_second_record_leaves_no_open_draft_valid(self) -> None:
        """The first one is already replaced, and the text of the tool waits."""
        self.make_conflict()
        other = "projects/notes/other.md"
        with results.publish.opened(results.vaultlib.handoff_settings(self.vault)) as engine:
            engine.save(other, self.old, None)
        write(self.handoffs, other, self.old + "private\n")
        git(self.handoffs, "add", other)
        commit = OpenCommit(self)
        write(self.handoffs, other, self.old)
        real = results.publish._give_name

        def save(source, target):
            if target == self.path:
                self.path.write_text("typed\n", encoding="utf-8")
            return real(source, target)

        with mock.patch.object(results.publish, "_give_name", save):
            self.sync("--keep", "mine", f"Handoffs/{other}", "--keep", "remote",
                      f"Handoffs/{NAME}", code=2)
        self.assertNotEqual(commit.finish(), 0)
        self.sync(code=6)
        self.assertEqual(self.published(other), self.old)
        self.assert_no_draft()

    def test_an_open_commit_does_not_replace_a_pickup(self) -> None:
        """The pickup is saved and not published, because another commit has a problem."""
        write(self.handoffs, "notes.txt", "x\n")
        git(self.handoffs, "add", "notes.txt")
        git(self.handoffs, "commit", "--quiet", "--message", "no record")
        self.path.write_text(self.old + "my edit\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        commit = OpenCommit(self)
        result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 5, result)
        self.assertNotEqual(commit.finish(), 0)
        git(self.handoffs, "reset", "--quiet", "--soft", "origin/handoffs")  # As in the guide.
        git(self.handoffs, "restore", "--staged", "notes.txt")
        self.sync(code=2)
        self.assertIn("status: picked-up", self.published())
        self.assertIn("my edit", self.path.read_text())

    def test_a_commit_during_a_pickup_is_refused(self) -> None:
        """It has another version of the same record. The draft stays staged."""
        for step in ("_entry", "_replace", "_protect"):
            for offline in (False, True):
                with self.subTest(step=step, offline=offline):
                    self.doCleanups()
                    self.setUp()
                    self.path.write_text(self.old + "my edit\n", encoding="utf-8")
                    git(self.handoffs, "add", NAME)
                    self.path.write_text(self.old, encoding="utf-8")
                    commit = OpenCommit(self)
                    real, codes = getattr(results.publish.Engine, step), []

                    def end(engine, *arguments, _real=real, _codes=codes, **options):
                        if not _codes:
                            _codes.append(commit.finish())
                        return _real(engine, *arguments, **options)

                    ssh = "false" if offline else self.environment["GIT_SSH_COMMAND"]
                    with mock.patch.object(results.publish.Engine, step, end), \
                            mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": ssh}):
                        result = self.run_tool("pickup", str(self.path), "--by", "codex")
                    self.assertNotEqual(codes, [0])
                    self.assertEqual(result.code, 6 if offline else 0, result)
                    self.sync(code=2)
                    self.assertEqual(self.held(), [])
                    self.assertIn("status: picked-up", self.published())
                    self.assertNotIn("my edit", self.published())
                    self.assertIn("my edit", git(self.handoffs, "show", f":{NAME}"))

    def test_a_commit_before_or_during_a_close_is_not_lost(self) -> None:
        for committed in (True, False):
            for during in (True, False):
                with self.subTest(committed=committed, during=during):
                    self.doCleanups()
                    self.setUp()
                    step = "_push" if committed else "_commit_records"
                    with mock.patch.object(
                            results.publish.Engine, step, side_effect=OSError(28, "full")):
                        self.run_tool("pickup", str(self.path), "--by", "codex")
                    self.path.write_text(self.path.read_text() + "my edit\n", encoding="utf-8")
                    git(self.handoffs, "add", NAME)
                    commit, codes = OpenCommit(self), []
                    if not during:
                        self.assertEqual(commit.finish(), 0)
                    real = results.publish.Engine.fetch

                    def fetch(engine, _commit=commit, _real=real, _codes=codes):
                        _codes.append(_commit.finish())
                        return _real(engine)

                    with mock.patch.object(results.publish.Engine, "fetch", fetch):
                        result = self.run_tool("close", str(self.path))
                    self.assertEqual(result.code, 0, result)
                    self.assertIn("my edit", self.path.read_text())
                    self.assertIn("status: closed", self.published())
                    self.assertEqual("my edit" in self.published(), not during)
                    self.assertEqual(codes[0] == 0, not during)

    def test_a_commit_after_the_plan_of_a_pickup_stays(self) -> None:
        """The remote has a newer version too. Another Git had the index at the start."""
        self.push_from_other(NAME, THEIRS.replace("claude-code", "codex"))
        real, lock = results.tool.change, self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")

        def change(*arguments, **options):
            lock.unlink()
            self.path.write_text(self.old + "my commit\n", encoding="utf-8")
            git(self.handoffs, "commit", "--quiet", "--all", "--message", "mine")
            return real(*arguments, **options)

        with mock.patch.object(results.tool, "change", change), \
                mock.patch.object(results.vaultlib, "LOCK_TRIES", 2):
            result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 2, result)
        self.assertIn("another git command", result.err)
        self.assertIn("my commit", self.path.read_text())
        self.assertIn("my commit", git(self.handoffs, "show", f"HEAD:{NAME}"))

    def test_a_commit_just_before_a_decision_is_a_part_of_it(self) -> None:
        """It ends in the moment before the command freezes the branch."""
        for side in ("remote", "mine"):
            with self.subTest(side=side):
                self.doCleanups()
                self.setUp()
                self.make_conflict()
                commit, codes = self.open_draft(), []
                real = results.publish.Engine._refuse_open_commits

                def refuse(engine, *arguments, _real=real, _codes=codes, _commit=commit):
                    if not _codes:
                        _codes.append(_commit.finish())
                    return _real(engine, *arguments)

                with mock.patch.object(results.publish.Engine, "_refuse_open_commits", refuse):
                    self.keep(side)
                self.assertEqual(codes, [0])
                if side == "remote":
                    self.assert_no_draft()
                    self.assert_settled(THEIRS)
                else:  # The file shows the text of this commit.
                    self.assert_settled(self.old + "private\n")

    def test_an_earlier_decision_never_stops_a_later_command(self) -> None:
        self.make_conflict()
        self.keep("remote")
        for text in (self.old + "R2\n", self.old + "R3\n"):
            self.push_from_other(NAME, text)
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 0)
            self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        self.assertIn("R3\n", self.published())

    def test_a_decision_without_a_push_can_be_closed(self) -> None:
        self.make_conflict()
        real = results.publish.network

        def network(settings, command, *arguments, **options):
            if command == "push":
                with self.cause("B8"):
                    return real(settings, command, *arguments, **options)
            return real(settings, command, *arguments, **options)

        with mock.patch.object(results.publish, "network", network):
            self.keep("mine", code=6)
        self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        self.assertIn("status: closed", self.published())

    def test_mine_with_a_commit_and_a_later_edit_publishes_the_commit(self) -> None:
        self.path.write_text(self.old + "C1\n", encoding="utf-8")
        git(self.handoffs, "commit", "--quiet", "--all", "--message", "C1")
        self.path.write_text(self.old + "C1\nmore\n", encoding="utf-8")
        self.keep("mine", code=2)
        self.assertEqual(self.published(), self.old + "C1\n")
        self.assertEqual(self.path.read_text(), self.old + "C1\nmore\n")

    def test_the_same_decisions_can_be_tried_again_in_each_order(self) -> None:
        self.make_conflict()
        gone = "projects/notes/other.md"
        self.push_from_other(gone, self.old)
        self.sync(code=6)
        (self.handoffs / gone).write_text(self.old + "mine\n", encoding="utf-8")
        git(self.other, "rm", "--quiet", gone)
        git(self.other, "commit", "--quiet", "--message", "gone")
        git(self.other, "push", "--quiet", str(self.remote), "handoffs")
        self.sync(code=6)
        keep = ("--keep", "remote", f"Handoffs/{gone}", "--keep", "remote", f"Handoffs/{NAME}")
        real = results.publish._give_name

        def save(source, target):
            if target == self.path:
                self.path.write_text("typed\n", encoding="utf-8")
            return real(source, target)

        with mock.patch.object(results.publish, "_give_name", save):
            self.sync(*keep, code=2)
        self.sync(*keep)
        self.assertFalse((self.handoffs / gone).exists())
        self.assert_settled(THEIRS)


class SixthBotTests(results.BotCase):
    def test_the_end_of_a_run_does_not_build_on_an_old_commit(self) -> None:
        self.start("r2")
        path = self.file("r1")
        name = path.relative_to(self.handoffs).as_posix()
        path.write_text(path.read_text() + "private\n", encoding="utf-8")
        git(self.handoffs, "add", "bots")
        commit = OpenCommit(self)
        SyncCase.run_command_line(self, "sync", "--keep", "remote", f"Handoffs/{name}")
        self.assertNotEqual(commit.finish(), 0)
        self.assertEqual(self.end("r2").code, 0)
        self.assertNotIn("private", git(self.remote, "log", "-p", "handoffs"))
        self.assertIn("status: closed", git(self.remote, "show", f"handoffs:{name}"))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_full_disk_shows_no_secret_name_from_an_older_list(self) -> None:
        name = f"bots/demo-bot/{SECRET}.md"
        write(self.handoffs, name, self.file("r1").read_text().replace('"r1"', '"r8"'))
        self.start("r2")
        real = results.tool.read_run

        def read(*arguments):
            run = real(*arguments)
            return run | {"handoffs": [*run["handoffs"], name]}

        with mock.patch.object(results.tool, "read_run", read), \
                mock.patch.object(results.tool, "write_run_state", return_value=False):
            result = self.start("r2")
        self.assertNotIn(SECRET, result.out + result.err)
        self.assertEqual(self.listed(result), ["r1"])


class EleventhSessionTests(SyncCase):
    """From the scripts of a review. A commit or an editor ends at one exact moment."""

    def test_a_file_that_is_restored_during_the_look_ends_nothing(self) -> None:
        self.path.write_text(self.old + "draft\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        self.push_from_other(NAME, THEIRS)
        self.sync(code=6)
        commit = OpenCommit(self)
        self.addCleanup(commit.finish)
        git(self.handoffs, "restore", "--staged", NAME)
        real = results.publish.Engine._ended
        checks = []

        def editor(engine):
            found = real(engine)
            if not checks:
                self.path.write_text(THEIRS, encoding="utf-8")
            checks.append(found)
            return found

        with mock.patch.object(results.publish.Engine, "_ended", editor):
            self.run_command_line("sync")
        status = commit.finish()
        self.run_command_line("sync")
        self.assertNotIn("draft", self.published(), (status, checks))

    def test_a_commit_during_a_write_without_the_index_stays(self) -> None:
        self.push_from_other(C, THEIRS)
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.touch()
        real = results.publish.Engine._protect
        commits = []

        def concurrent(engine):
            previous = real(engine)
            if not commits:
                lock.unlink()
                write(self.handoffs, B, self.old + "manual edit\n")
                git(self.handoffs, "add", B)
                git(self.handoffs, "commit", "--quiet", "--message", "by hand")
                commits.append(git(self.handoffs, "rev-parse", "HEAD"))
            return previous

        with mock.patch.object(results.publish.Engine, "_protect", concurrent), \
                mock.patch.object(results.vaultlib, "LOCK_TRIES", 2):
            result = self.write_session("New")
        self.assertTrue((self.handoffs / B).exists(), (result, commits))

    def test_a_commit_after_the_plan_of_a_pickup_stops_it(self) -> None:
        """Nothing was open at the start, so the branch was not frozen."""
        self.push_from_other(C, THEIRS)
        self.path.write_text(self.old + "my commit\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        commit, real = OpenCommit(self), results.tool.change

        def change(*arguments, **options):
            self.assertEqual(commit.finish(), 0)
            return real(*arguments, **options)

        with mock.patch.object(results.tool, "change", change):
            result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 1, result)
        self.assertIn("changed during this command", result.err)
        self.assertIn("my commit", self.path.read_text())
        self.assertIn("my commit", git(self.handoffs, "show", f"HEAD:{NAME}"))


class EleventhNewFileTests(results.ResultCase):
    def test_an_open_draft_does_not_replace_a_new_record(self) -> None:
        # The fixture fixes the timestamp of the session writer.
        write(self.handoffs, NAME, THEIRS + "private draft\n")
        git(self.handoffs, "add", NAME)
        commit = OpenCommit(self)
        self.addCleanup(commit.finish)
        git(self.handoffs, "rm", "--quiet", "-f", NAME)
        real = results.publish.Engine.publish
        codes = []

        def end(engine, *args, **kwargs):
            codes.append(commit.finish())
            return real(engine, *args, **kwargs)

        with mock.patch.object(results.publish.Engine, "publish", end):
            result = self.write_session()
        self.assertNotIn("private draft", git(self.remote, "log", "-p", "handoffs"),
                         (codes, result))


class EleventhEngineTests(DecisionCase):
    def sync(self) -> None:
        with self.engine() as engine:
            self.assertIsNone(engine.fetch())
            self.assertEqual(engine.resolve([], []), [])
            engine.publish([], "sync")

    def removed(self, replace: bool = True) -> None:
        self.save(C, record("T1"), None)
        git(self.handoffs, "add", C)
        if replace:
            self.save(C, record("T2"), record("T1"))
        (self.handoffs / C).unlink()

    def test_a_removed_record_does_not_come_back_from_a_fast_commit(self) -> None:
        self.save(C, record("T1"), None)
        write(self.handoffs, C, record("private"))
        git(self.handoffs, "add", C)
        commit = OpenCommit(self)
        self.addCleanup(commit.finish)
        git(self.handoffs, "rm", "--quiet", "-f", C)
        real, codes = publish.Engine._refuse_open_commits, []

        def race(engine, *args):
            if not codes:
                codes.append(commit.finish())
            return real(engine, *args)

        with mock.patch.object(publish.Engine, "_refuse_open_commits", race):
            self.sync()
        self.assertNotIn("title: private", self.history(), codes)

    def test_a_removed_record_does_not_stay_staged(self) -> None:
        self.removed(replace=False)
        self.sync()
        staged = git(self.handoffs, "ls-files", C)
        write(self.handoffs, B, record("B2"))
        self.commit_by_hand(B)
        self.sync()
        self.assertEqual(staged, "", "T1 in history: " + str("title: T1" in self.history()))

    def after_stop(self) -> OpenCommit:
        self.removed()
        real = publish.Engine._clean_index

        def stop(engine):
            if engine._state["stale"]:
                self.kill()
            real(engine)

        with mock.patch.object(publish.Engine, "_clean_index", stop):
            self.killed(self.sync)
        self.free_lock()
        commit = OpenCommit(self)
        self.addCleanup(commit.finish)
        return commit

    def test_a_commit_just_before_the_cleanup_brings_nothing_back(self) -> None:
        commit = self.after_stop()
        real, codes = publish.Engine._refuse_open_commits, []

        def race(engine, *args):
            if not codes:
                codes.append(commit.finish())
            return real(engine, *args)

        with mock.patch.object(publish.Engine, "_refuse_open_commits", race):
            self.sync()
        self.assertNotIn("title: T1", self.history(), codes)

    def test_a_clean_index_does_not_make_an_open_commit_valid(self) -> None:
        commit = self.after_stop()
        git(self.handoffs, "restore", "--staged", C)
        self.sync()
        code = commit.finish()
        self.sync()
        self.assertNotIn("title: T1", self.history(), code)

    def test_an_index_that_becomes_free_is_cleaned_first(self) -> None:
        self.removed()
        write(self.handoffs, B, record("B2"))
        commit = OpenCommit(self, "--all")
        self.addCleanup(commit.finish)
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), self.engine() as engine:
            self.assertNotEqual(commit.finish(), 0)
            self.commit_by_hand(B)
            self.assertIsNone(engine.fetch())
            self.assertEqual(engine.resolve([], []), [])
            engine.publish([], "sync")
        self.assertNotIn("title: T1", self.history())

    def test_a_deletion_that_is_staged_after_a_stopped_move_stays(self) -> None:
        self.theirs({A: record("newA")})
        self.killed_in("_put_files", self.take_all)
        self.assertEqual(self.text(A), record("A"))
        git(self.handoffs, "rm", "--quiet", "-f", "--cached", A)
        with self.engine():
            pass
        self.assertEqual(git(self.handoffs, "ls-files", A), "")

    def test_a_deletion_that_is_staged_after_a_stopped_save_stays(self) -> None:
        self.killed_in("_keep_entry", lambda: self.save(A, record("newA"), record("A")))
        self.assertEqual(self.text(A), record("newA"))
        git(self.handoffs, "rm", "--quiet", "-f", "--cached", A)
        with self.engine():
            pass
        self.assertEqual(git(self.handoffs, "ls-files", A), "")

    def test_a_text_that_ends_with_an_undone_commit_does_not_stay_staged(self) -> None:
        """The guide shows this undo. The person goes back to the published version."""
        write(self.handoffs, A, record("A1"))
        self.commit_by_hand(A)
        self.save(A, record("T1"), record("A1"))
        git(self.handoffs, "add", A)
        base = git(self.handoffs, "merge-base", "HEAD", "origin/handoffs")
        git(self.handoffs, "reset", "--quiet", "--soft", base)
        write(self.handoffs, A, record("A"))
        self.sync()
        write(self.handoffs, B, record("B2"))
        self.commit_by_hand(B)
        self.sync()
        self.assertNotIn("title: T1", self.history())
        self.assertEqual(self.remote_text(B), record("B2").strip())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_plan_is_not_used_when_the_branch_could_not_move(self) -> None:
        self.theirs({C: record("C")})
        with self.engine() as engine:
            engine.fetch()
            plan, full = engine.plan(), publish.vaultlib.ToolError("locked")
            with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full), \
                    mock.patch.object(publish.Engine, "apply", side_effect=AssertionError):
                self.assertTrue(engine.save(A, record("T"), record("A").encode(), plan=plan))
        self.assertTrue(self.publish().pushed)
        self.assertEqual((self.text(A), self.text(C)), (record("T"), record("C")))

    def test_there_is_never_more_than_one_empty_commit(self) -> None:
        write(self.handoffs, A, record("edit"))
        self.theirs({A: record("theirs")})
        self.take()
        places = set()
        for _again in range(3):
            with self.engine():
                pass
            places.add(git(self.handoffs, "rev-parse", "HEAD"))
            subjects = git(self.handoffs, "log", "--format=%s")
            self.assertEqual(subjects.count(publish.MARK), 1)
        self.assertEqual(len(places), 3)
        write(self.handoffs, B, record("amended"))
        git(self.handoffs, "add", B)
        git(self.handoffs, "commit", "--quiet", "--amend", "--no-edit")
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(B), record("amended").strip())

    def test_nothing_is_decided_while_another_git_has_the_index(self) -> None:
        write(self.handoffs, A, record("edit"))
        self.theirs({A: record("theirs")})
        self.take()
        write(self.handoffs, A, record("theirs"))
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2), self.engine() as engine:
            self.assertEqual(list(engine.held), [A])
            lock.unlink()
            engine.need_index()
            self.assertEqual(engine.held, {})

    def test_a_replaced_commit_is_an_earlier_place_without_the_list(self) -> None:
        h = self.handoffs
        (h / B).unlink()
        self.commit_by_hand(B)
        place = git(h, "rev-parse", "HEAD")
        git(h, "reflog", "expire", "--expire=now", "--all")
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
            self.assertFalse(self.publish().pushed)
        write(h, B, record("B"))
        write(h, A, record("draft"))
        git(h, "add", A)
        commit = OpenCommit(self)
        self.addCleanup(commit.finish)
        self.take_all()
        self.resolve(remote=[A])
        self.assertNotIn("draft", self.text(A))
        # Simulate the timed-out push reaching the bare fixture late.
        git(h, "push", "--quiet", str(self.remote), f"{place}:refs/heads/handoffs")
        self.take_all()
        same = git(h, "rev-parse", "HEAD") == place
        code = commit.finish()
        self.sync()
        self.assertNotIn("title: draft", self.history(), (same, code))


class TwelfthSessionTests(SyncCase):
    def test_a_change_waits_for_the_index(self) -> None:
        """Without the index, a commit of a person that is newer than the text is not seen."""
        with self.cause("B8"):
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
        self.commit_by_hand(NAME, self.path.read_text() + "manual change\n")
        git(self.handoffs, "push", "--quiet", str(self.remote), "handoffs")
        before = self.path.read_text()
        write(self.handoffs, B, self.old + "other\n")
        git(self.handoffs, "add", B)
        editor = OpenCommit(self, "-a")
        with mock.patch.object(results.vaultlib, "LOCK_TRIES", 2):
            result = self.run_tool("close", str(self.path))
            self.assertEqual(result.code, 2, result)
            self.assertIn("not saved", result.err)
            self.assertIn("another git command", result.err)
            self.assertEqual(self.path.read_text(), before)
            self.assertEqual(self.write_session("New").code, 6)  # A new record is saved.
        editor.finish()
        self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
        self.assertIn("status: closed", self.published())
        self.assertIn("manual change", self.published())

    def test_a_commit_just_before_the_freeze_of_a_pickup_stops_it(self) -> None:
        self.push_from_other(C, THEIRS)
        self.path.write_text(self.old + "my commit\n", encoding="utf-8")
        git(self.handoffs, "add", NAME)
        commit, real = OpenCommit(self), results.publish.Engine.freeze

        def freeze(engine, place):
            self.assertEqual(commit.finish(), 0)
            return real(engine, place)

        with mock.patch.object(results.publish.Engine, "freeze", freeze):
            result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 1, result)
        self.assertIn("my commit", git(self.handoffs, "show", f"HEAD:{NAME}"))
        self.assertIn("my commit", self.path.read_text())

    def test_a_commit_during_the_look_of_a_pickup_stops_it(self) -> None:
        """Nothing was open at the start, and the commit ends at the worst moment."""
        self.push_from_other(C, THEIRS)
        write(self.handoffs, NAME, self.old + "private draft\n")
        git(self.handoffs, "add", NAME)
        commit, codes = OpenCommit(self), []
        self.path.write_text(self.old, encoding="utf-8")
        real = results.publish.Engine.refresh

        def refresh(engine):
            if engine._base and not codes:
                codes.append(commit.finish())
            return real(engine)

        with mock.patch.object(results.publish.Engine, "refresh", refresh):
            result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertNotIn("private draft", git(self.remote, "log", "-p", "handoffs"), result)
        self.assertEqual(result.code == 0, codes[0] != 0)

    def test_a_plan_does_not_bring_a_removed_text_back(self) -> None:
        with results.publish.opened(results.vaultlib.handoff_settings(self.vault)) as engine:
            self.assertTrue(engine.save(C, record("earlier"), None))
        real_change, real_save = results.tool.change, results.publish.Engine.save

        def change(engine, *arguments, **options):
            (self.handoffs / C).unlink()
            return real_change(engine, *arguments, **options)

        def save(engine, *arguments, **options):
            write(self.handoffs, C, record("different"))
            return real_save(engine, *arguments, **options)

        with mock.patch.object(results.tool, "change", change), \
                mock.patch.object(results.publish.Engine, "save", save):
            result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 0, result)
        self.assertNotIn("title: earlier", git(self.remote, "log", "-p", "handoffs"))
        self.assertIn("title: different", (self.handoffs / C).read_text())


class TwelfthNewFileTests(results.ResultCase):
    def test_a_commit_with_the_same_name_is_not_replaced(self) -> None:
        write(self.handoffs, NAME, THEIRS + "owner commit\n")
        git(self.handoffs, "add", NAME)
        editor = OpenCommit(self)
        git(self.handoffs, "rm", "--quiet", "-f", NAME)
        real = results.publish.Engine.save

        def save(engine, *arguments, **options):
            self.assertEqual(editor.finish(), 0)
            return real(engine, *arguments, **options)

        with mock.patch.object(results.publish.Engine, "save", save):
            self.assertEqual(self.write_session().code, 6)
        state = json.loads((self.vault / ".git/loreloom/state.json").read_text())
        self.assertEqual(list(state["held"]), [NAME])
        self.assertTrue((self.handoffs / NAME).is_file())


class TwelfthEngineTests(DecisionCase):
    def sync(self) -> publish.Outcome:
        with self.engine() as engine:
            self.assertIsNone(engine.fetch())
            self.assertEqual(engine.resolve([], []), [])
            return engine.publish([], "sync")

    def test_the_remote_can_go_back_to_an_older_version(self) -> None:
        """The first push arrived, but the client did not get the answer."""
        offline = {"GIT_SSH_COMMAND": "false"}
        for name, before, later in ((C, None, None), (A, "A", "A")):
            for waits in (False, True):
                with self.subTest(name=name, waits=waits):
                    self.doCleanups()
                    self.setUp()
                    with mock.patch.dict(os.environ, offline), self.engine() as engine:
                        engine.save(name, record("V1"), before and record(before).encode())
                        engine.publish([name], "x")
                    git(self.handoffs, "push", "--quiet", str(self.remote), "HEAD:handoffs")
                    with mock.patch.dict(os.environ, offline), self.engine() as engine:
                        engine.save(name, record("V2"), record("V1").encode())
                        if not waits:
                            engine.publish([name], "x")
                    self.newer({name: later and record(later)})
                    result = self.sync()
                    self.assertEqual([problem.case for problem in result.others], ["B9"])
                    self.assertEqual(self.text(name), record("V2"))
                    there = git(self.remote, "ls-tree", "-r", "--name-only", "handoffs").split()
                    self.assertEqual(name in there, bool(later))
                    if later:
                        self.assertEqual(self.remote_text(name), record(later).strip())
                    self.resolve(mine=[name])
                    self.assertTrue(self.publish().pushed)
                    self.assertEqual(self.remote_text(name), record("V2").strip())

    def test_a_text_with_the_newer_version_is_no_conflict(self) -> None:
        """The branch cannot move at first, so the plan of the pickup is not used."""
        self.theirs({A: record("newer"), B: record("theirs B")})
        with self.engine() as engine:
            engine.fetch()
            plan, full = engine.plan(), publish.vaultlib.ToolError("locked")
            with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
                engine.save(A, record("first"), record("A").encode(), plan=plan)
                engine.save(A, record("on newer"), record("first").encode())
            self.assertTrue(engine.publish([A], "x").pushed)
            self.assertEqual(engine.held, {})
        self.assertEqual(self.remote_text(A), record("on newer").strip())
        self.assertEqual(self.text(B), record("theirs B"))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_late_push_of_an_earlier_text_is_no_conflict(self) -> None:
        offline = {"GIT_SSH_COMMAND": "false"}
        with mock.patch.dict(os.environ, offline), self.engine() as engine:
            engine.save(A, record("V1"), record("A").encode())
            engine.publish([A], "x")
        git(self.handoffs, "push", "--quiet", str(self.remote), "HEAD:handoffs")
        with mock.patch.dict(os.environ, offline), self.engine() as engine:
            engine.save(A, record("V2"), record("V1").encode())
            engine.publish([A], "x")
        self.assertTrue(self.sync().pushed)
        self.assertEqual(self.remote_text(A), record("V2").strip())
        with self.engine() as engine:
            self.assertEqual(engine.held, {})

    def test_the_end_of_a_protection_is_stored(self) -> None:
        full = publish.vaultlib.ToolError("locked")
        write(self.handoffs, "notes.txt", "x\n")
        git(self.handoffs, "add", "notes.txt")
        git(self.handoffs, "commit", "--quiet", "--message", "no record")
        with mock.patch.object(publish.Engine, "_refuse_open_commits", side_effect=full):
            self.save(A, record("T1"), record("A"))
            context = self.engine()
            engine = context.__enter__()
        try:
            self.assertTrue(engine.resolve([], []))  # The other commit has a problem.
            self.assertEqual(self.state_file()["open"], {})
        finally:
            context.__exit__(None, None, None)

    def test_the_current_text_of_a_removed_record_waits(self) -> None:
        self.save(C, record("T1"), None)
        git(self.handoffs, "add", C)
        editor, codes = OpenCommit(self), []
        git(self.handoffs, "rm", "--quiet", "-f", C)
        real = publish.Engine._refuse_open_commits

        def refuse(engine, *arguments):
            if not codes:
                codes.append(editor.finish())
            return real(engine, *arguments)

        with mock.patch.object(publish.Engine, "_refuse_open_commits", refuse):
            self.sync()
        self.assertEqual(codes, [0])
        self.assertNotIn("title: T1", self.history())
        self.assertIsNone(self.text(C))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_record_in_a_commit_of_the_tool_is_published_without_its_file(self) -> None:
        """The person did not commit the deletion, so it is only named."""
        with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
            self.publish({C: record("C")})
        (self.handoffs / C).unlink()
        self.assertTrue(self.sync().pushed)
        self.assertEqual(self.remote_text(C), record("C").strip())
        with self.engine() as engine:
            self.assertIn("deleted here only", engine.unshared()[0].text)

    def test_nothing_is_published_while_the_branch_cannot_move(self) -> None:
        self.save(C, record("T1"), None)
        git(self.handoffs, "add", C)
        self.save(C, record("T2"), record("T1"))
        (self.handoffs / C).unlink()
        real = publish.Engine._clean_index

        def stop(engine) -> None:
            if engine._state["stale"]:
                self.kill()
            real(engine)

        with mock.patch.object(publish.Engine, "_clean_index", stop):
            self.killed(self.take_all)
        self.free_lock()
        base = git(self.handoffs, "merge-base", "HEAD", "origin/handoffs")
        git(self.handoffs, "reset", "--quiet", "--soft", base)
        write(self.handoffs, B, record("manual"))
        self.commit_by_hand(B)
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        result = self.publish()
        self.assertEqual([problem.case for problem in result.problems], ["B7"])
        self.assertNotIn("title: T1", self.history())
        lock.unlink()
        self.publish()
        self.publish()
        self.assertNotIn("title: T1", self.history())
        self.assertEqual(self.remote_text(B), record("manual").strip())

    def test_a_deletion_with_its_file_stays_staged_after_a_stop(self) -> None:
        for kind in ("move", "write"):
            with self.subTest(kind=kind):
                self.doCleanups()
                self.setUp()
                if kind == "move":
                    git(self.handoffs, "rm", "--quiet", A)
                    self.theirs({A: record("newA")})
                    self.killed_in("_put_files", self.take_all)
                else:
                    self.killed_in(
                        "_replace", lambda: self.save(A, record("newA"), record("A")))
                    git(self.handoffs, "rm", "--quiet", A)
                with self.engine():
                    pass
                self.assertEqual(git(self.handoffs, "ls-files", A), "")
                self.assertIsNone(self.text(A))

    def test_the_empty_commits_between_other_commits_stay_here(self) -> None:
        write(self.handoffs, A, record("edit"))
        self.theirs({A: record("other")})
        self.take()
        for number in range(3):
            write(self.handoffs, B, record(f"B{number}"))
            self.commit_by_hand(B)
            with self.engine():
                pass
        self.sync()
        self.assertNotIn(publish.MARK, self.history())
        self.assertEqual(self.remote_text(B), record("B2").strip())


class ThirteenthSessionTests(SyncCase):
    def test_a_change_stops_when_the_state_cannot_be_checked(self) -> None:
        """The branch is locked, and a commit of a person is newer than the waiting text."""
        for until in ("fetch", "never"):
            with self.subTest(until=until):
                self.doCleanups()
                self.setUp()
                with self.cause("B8"):
                    self.assertEqual(
                        self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
                self.commit_by_hand(NAME, self.path.read_text() + "manual change\n")
                git(self.handoffs, "push", "--quiet", str(self.remote), "handoffs")
                before = self.path.read_text()
                lock = self.vault / ".git/refs/heads/handoffs.lock"
                lock.write_text("", encoding="utf-8")
                result = self.run_tool("close", str(self.path))
                self.assertEqual(result.code, 2, result)
                self.assertIn("not saved", result.err)
                self.assertEqual(self.path.read_text(), before)
                lock.unlink()
                self.assertEqual(self.run_tool("close", str(self.path)).code, 0)
                self.assertIn("status: closed", self.published())
                self.assertIn("manual change", self.published())


class ThirteenthEngineTests(DecisionCase):
    def test_the_remote_can_take_back_a_version_that_a_text_has(self) -> None:
        self.theirs({A: record("V1")})
        with self.engine() as engine:
            engine.fetch()
            with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
                engine.save(A, record("on V1"), record("A").encode(), plan=engine.plan())
                engine.publish([A], "x")
        self.newer({A: record("A")})
        with self.engine() as engine:
            engine.fetch()
            engine.resolve([], [])
            result = engine.publish([], "x")
        self.assertEqual([problem.case for problem in result.others], ["B9"])
        self.assertEqual(self.remote_text(A), record("A").strip())

    def test_a_deletion_after_a_finished_write_stays(self) -> None:
        """The stop came after the file had its new version, and then the person removed it."""
        for kind in ("move", "write"):
            for command in (("rm", "--quiet", "-f"), None):
                with self.subTest(kind=kind, command=command):
                    self.doCleanups()
                    self.setUp()
                    if kind == "move":
                        self.theirs({A: record("newA"), B: record("newB")})
                        self.killed_in("_update_index", self.take_all)
                    else:
                        self.killed_in(
                            "_protect", lambda: self.save(A, record("newA"), record("A")))
                    self.assertEqual(self.text(A), record("newA"))
                    if command:
                        git(self.handoffs, *command, A)
                    else:
                        (self.handoffs / A).unlink()
                    with self.engine():
                        pass
                    self.assertIsNone(self.text(A))
                    self.assertEqual(git(self.handoffs, "ls-files", A), "" if command else A)
                    self.publish()
                    self.assertEqual(self.remote_text(A), record("newA").strip())
                    self.assertIsNone(self.text(A))

    def test_a_stop_at_one_file_does_not_bring_another_file_back(self) -> None:
        self.theirs({A: record("newA"), B: record("newB")})
        real = publish._give_name

        def give_name(source, target):
            if Path(target) == self.handoffs / B:
                self.kill()
            return real(source, target)

        def run() -> None:
            with mock.patch.object(publish, "_give_name", give_name):
                self.take_all()

        self.killed(run)
        self.assertEqual((self.text(A), self.text(B)), (record("newA"), None))
        (self.handoffs / A).unlink()
        self.publish()
        self.assertEqual((self.text(A), self.text(B)), (None, record("newB")))
        self.assertEqual(self.remote_text(A), record("newA").strip())

    def test_a_second_stop_in_a_repair_still_brings_the_file_back(self) -> None:
        def stop() -> None:
            with mock.patch.object(publish, "_give_name", self.kill):
                self.save(A, record("newA"), record("A"))

        self.killed(stop)
        self.free_lock()
        self.assertIsNone(self.text(A))
        self.killed_in("_put_back", self.publish)
        self.publish()
        self.assertEqual(self.text(A), record("A"))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")


class FourteenthSessionTests(SyncCase):
    def test_the_remote_can_change_and_go_back_after_a_failed_push(self) -> None:
        """The end is the same, but two decisions of another person are in between."""
        real = results.publish.network

        def no_push(settings, command, *arguments, **options):
            with (self.cause("B8") if command == "push" else contextlib.nullcontext()):
                return real(settings, command, *arguments, **options)

        for command in ("pickup", "keep"):
            with self.subTest(command=command):
                self.doCleanups()
                self.setUp()
                before = self.old
                if command == "keep":
                    self.make_conflict()
                    before = THEIRS
                with mock.patch.object(results.publish, "network", no_push):
                    if command == "keep":
                        self.keep("mine", code=6)
                    else:
                        self.assertEqual(
                            self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
                mine = self.path.read_text()
                self.push_from_other(NAME, results.handoff("Other", owner="notes"))
                self.push_from_other(NAME, before)
                self.assertIn("conflict", self.sync(code=6))
                self.assertEqual(self.published(), before)
                self.assertEqual(self.path.read_text(), mine)
                self.keep("mine")
                self.assert_settled(mine)

    def lock_until(self, step: str, finish):
        """Lock the branch until one step of `change()`, and then end the open commit."""
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        real, ended = getattr(results.publish.Engine, step), []

        def run(engine, *arguments, **options):
            result = real(engine, *arguments, **options)
            if not ended and sys._getframe(1).f_code.co_name == "change":
                ended.append(lock.unlink())
                finish()
            return result

        return mock.patch.object(results.publish.Engine, step, run)

    def test_a_commit_that_ends_after_a_failed_freeze_is_seen(self) -> None:
        for command, step in (
            ("pickup", "freeze"), ("pickup", "refresh"), ("close", "freeze"), ("close", "refresh"),
        ):
            with self.subTest(command=command, step=step):
                self.doCleanups()
                self.setUp()
                if command == "close":
                    with self.cause("B8"):
                        self.run_tool("pickup", str(self.path), "--by", "codex")
                before = self.path.read_text()
                self.path.write_text(before + "manual edit\n")
                git(self.handoffs, "add", NAME)
                if command == "pickup":
                    self.path.write_text(before)
                commit = OpenCommit(self)
                there, text = self.published(), self.path.read_text()
                arguments = ("--by", "codex") if command == "pickup" else ()
                with self.lock_until(step, lambda: self.assertEqual(commit.finish(), 0)):
                    result = self.run_tool(command, str(self.path), *arguments)
                self.assertEqual(result.code, 1, result)
                self.assertEqual(self.published(), there)
                self.assertEqual(self.path.read_text(), text)
                self.assertIn("manual edit", git(self.handoffs, "show", f"HEAD:{NAME}"))

    def test_a_change_stops_when_an_earlier_text_is_not_protected(self) -> None:
        """The branch is locked in both commands, and a person made a commit in between."""
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
        lock.unlink()
        self.commit_by_hand(NAME, self.path.read_text() + "manual edit\n")
        lock.write_text("", encoding="utf-8")
        before = self.path.read_text()
        result = self.run_tool("close", str(self.path))
        self.assertEqual(result.code, 2, result)
        self.assertEqual(self.path.read_text(), before)

    def test_two_changes_while_the_branch_is_locked_are_saved(self) -> None:
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
        self.assertEqual(self.run_tool("close", str(self.path)).code, 6)
        lock.unlink()
        self.sync()
        self.assertIn("status: closed", self.published())

    def test_an_edit_on_a_text_that_arrived_late_is_no_conflict(self) -> None:
        """The push of the pickup arrived, but the client did not get the answer."""
        with self.cause("B8"):
            self.run_tool("pickup", str(self.path), "--by", "codex")
        git(self.handoffs, "push", "--quiet", str(self.remote), "HEAD:handoffs")
        self.path.write_text(self.path.read_text() + "my note\n")
        with self.cause("B8"):
            self.assertEqual(self.run_tool("close", str(self.path)).code, 6)
        self.now += results.timedelta(hours=1)
        self.assertEqual(self.write_session("Second").code, 0)
        self.assertEqual(self.held(), [])
        self.assertIn("not shared", self.sync(code=2))
        self.assertIn("status: closed", self.published())
        self.assertNotIn("my note", self.published())
        self.assertIn("my note", self.path.read_text())


class FourteenthEngineTests(DecisionCase):
    def test_a_text_that_waits_is_checked_against_each_change_of_the_remote(self) -> None:
        full = publish.vaultlib.ToolError("locked")
        for name, before in ((C, None), (A, "A")):
            with self.subTest(name=name):
                self.doCleanups()
                self.setUp()
                with mock.patch.object(publish.Engine, "_push", side_effect=full):
                    self.save(name, record("mine"), before and record(before))
                self.theirs({name: record("other")})
                self.newer({name: before and record(before)})
                there = git(self.remote, "rev-parse", "handoffs")
                self.assertEqual(self.take(), {name: "conflict"})
                self.publish()
                self.assertEqual(git(self.remote, "rev-parse", "handoffs"), there)
                self.assertEqual(self.text(name), record("mine"))
                self.resolve(mine=[name])
                self.assertTrue(self.publish().pushed)
                self.assertEqual(self.remote_text(name), record("mine").strip())

    def test_the_remote_can_go_back_to_an_earlier_text_of_the_tool(self) -> None:
        offline = {"GIT_SSH_COMMAND": "false"}
        for middle in ("other", "V2"):  # Another person, or this tool with a lost answer.
            with self.subTest(middle=middle):
                self.doCleanups()
                self.setUp()
                for text, before in (("V1", "A"), ("V2", "V1"), ("V3", "V2")):
                    with mock.patch.dict(os.environ, offline), self.engine() as engine:
                        engine.save(A, record(text), record(before).encode())
                        engine.publish([A], "x")
                    if text == "V1" or text == middle:
                        git(self.handoffs, "push", "--quiet", "--force", str(self.remote),
                            "HEAD:handoffs")
                if middle == "other":
                    self.newer({A: record("other")})
                self.newer({A: record("V1")})
                self.assertEqual(self.take(), {A: "conflict"})
                self.publish()
                self.assertEqual(self.remote_text(A), record("V1").strip())

    def test_a_merge_on_the_remote_is_no_change_of_a_record(self) -> None:
        """A merge has a difference to its second parent, but nobody changed the record."""
        folder = self.other / "Handoffs"
        self.theirs({B: record("newer B")})
        with self.engine() as engine:
            engine.fetch()
            with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "false"}):
                engine.save(B, record("mine"), record("B").encode(), plan=None)
        # The hold is right here: the text does not have the newer version.
        self.assertEqual(self.take(), {B: "conflict"})
        self.resolve(mine=[B])
        git(folder, "checkout", "--quiet", "-b", "side", self.start)
        write(folder, C, record("C"))
        git(folder, "add", C)
        git(folder, "commit", "--quiet", "--message", "side")
        git(folder, "checkout", "--quiet", "handoffs")
        git(folder, "merge", "--quiet", "--no-edit", "side")
        git(folder, "push", "--quiet", str(self.remote), "HEAD:handoffs")
        self.assertEqual(self.take(), {})
        self.assertTrue(self.publish().pushed)
        self.assertEqual(self.remote_text(B), record("mine").strip())

    def test_a_new_file_that_a_person_removed_after_a_stop_stays_away(self) -> None:
        self.theirs({C: record("C"), "projects/notes/d.md": record("D")})
        self.killed_in("_update_index", self.take_all)
        self.assertEqual(self.text(C), record("C"))
        (self.handoffs / C).unlink()
        for _again in range(2):
            self.publish()
            self.assertIsNone(self.text(C))
            self.assertEqual(self.text("projects/notes/d.md"), record("D"))
            self.assertEqual(self.remote_text(C), record("C").strip())

    def test_a_new_file_that_did_not_arrive_before_a_stop_arrives(self) -> None:
        real = publish._give_name

        def stop(source, target):
            if Path(target) == self.handoffs / C:
                raise KeyboardInterrupt
            return real(source, target)

        self.theirs({C: record("C")})
        with mock.patch.object(publish, "_give_name", stop):
            self.assertRaises(KeyboardInterrupt, self.take_all)
        self.assertIsNone(self.text(C))
        self.publish()
        self.assertEqual(self.text(C), record("C"))

    def test_a_deletion_after_two_stops_stays(self) -> None:
        self.theirs({A: record("newA"), B: record("newB")})

        def stop() -> None:
            with mock.patch.object(publish, "_give_name", self.kill):
                self.take_all()

        self.killed(stop)
        self.free_lock()
        self.killed_in("_update_index", self.publish)
        self.assertEqual((self.text(A), self.text(B)), (record("newA"), record("newB")))
        (self.handoffs / A).unlink()
        self.publish()
        self.assertEqual((self.text(A), self.text(B)), (None, record("newB")))


class FifteenthEngineTests(DecisionCase):
    def full_disk(self, name: str):
        """The disk is full for a moment: a file cannot get its new text or its old name."""
        real, left = publish._give_name, [2]

        def give_name(source, target):
            if Path(target) == self.handoffs / name and left[0]:
                left[0] -= 1
                raise OSError(28, "No space left on device", str(target))
            return real(source, target)

        return mock.patch.object(publish, "_give_name", give_name)

    def test_a_disk_that_was_full_for_a_moment_removes_no_file(self) -> None:
        """The same command finishes the move. It must not think that a person removed it."""
        for name in (B, C):
            with self.subTest(name=name):
                self.doCleanups()
                self.setUp()
                self.theirs({name: record("newer")})
                with self.full_disk(name), self.engine() as engine:
                    engine.fetch()
                    engine.save(A, record("mine"), record("A").encode(), plan=engine.plan())
                    self.assertIsNone(self.text(name))
                    engine.publish([A], "x")
                self.publish()
                self.assertEqual(self.text(name), record("newer"))
                self.assertEqual(self.remote_text(A), record("mine").strip())
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_second_write_does_not_forget_a_failed_one(self) -> None:
        with self.full_disk(A), self.engine() as engine:
            with self.assertRaisesRegex(publish.vaultlib.ToolError, "No space"):
                engine.save(A, record("mine"), record("A").encode())
            self.assertIsNone(self.text(A))
            self.assertTrue(engine.save(B, record("mine B"), record("B").encode()))
        self.assertEqual(self.text(A), record("A"))
        self.publish()
        self.assertEqual(self.text(A), record("A"))
        self.assertEqual(self.remote_text(B), record("mine B").strip())


class FifteenthSessionTests(SyncCase):
    def pick_up_offline(self) -> None:
        with self.cause("B8"):
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)

    def test_a_revert_of_a_commit_of_the_tool_is_a_decision(self) -> None:
        self.pick_up_offline()
        git(self.handoffs, "revert", "--no-edit", "HEAD")
        self.sync()
        self.assert_settled(self.old)

    def test_a_revert_after_two_changes_is_a_decision(self) -> None:
        """The tool makes one commit of two changes that waited."""
        self.pick_up_offline()
        with self.cause("B8"):
            self.assertEqual(self.run_tool("close", str(self.path)).code, 6)
        git(self.handoffs, "revert", "--no-edit", "HEAD")
        self.sync()
        self.assert_settled(self.old)

    def test_a_revert_of_a_commit_by_hand_is_a_decision(self) -> None:
        """Git had no identity, so a person made the commit with the text of the tool."""
        with self.cause("B7"):
            self.assertEqual(self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
        self.commit_by_hand(NAME, self.path.read_text())
        git(self.handoffs, "revert", "--no-edit", "HEAD")
        self.sync()
        self.assert_settled(self.old)

    def test_a_text_that_waits_on_an_older_commit_is_published(self) -> None:
        """The branch is locked, so the text waits, and the last commit has an older one."""
        self.pick_up_offline()
        lock = self.vault / ".git/refs/heads/handoffs.lock"
        lock.write_text("", encoding="utf-8")
        self.assertEqual(self.run_tool("close", str(self.path)).code, 6)
        lock.unlink()
        self.sync()
        self.assertIn("status: closed", self.published())


class SixteenthEngineTests(DecisionCase):
    def test_a_run_that_the_remote_changed_and_took_back_gets_its_file(self) -> None:
        """Only the state differs, so the remote wins. The branch has the same version."""
        name = "bots/demo-bot/1.md"
        other = run_record(status="picked-up", extra="picked_up_by: r-other")
        for is_pulled in (False, True):
            for is_staged in (False, True):
                with self.subTest(is_pulled=is_pulled, is_staged=is_staged):
                    self.doCleanups()
                    self.setUp()
                    self.publish({name: run_record()})
                    full = publish.vaultlib.ToolError("locked")
                    with mock.patch.object(publish.Engine, "_push", side_effect=full):
                        self.save(name, run_record(status="closed"), run_record())
                    if is_staged:
                        git(self.handoffs, "add", name)
                    self.newer({name: other})
                    self.newer({name: run_record()})
                    if is_pulled:
                        git(self.handoffs, "fetch", "--quiet", str(self.remote), "handoffs")
                        git(self.handoffs, "update-ref", "refs/heads/handoffs", "FETCH_HEAD")
                    self.assertEqual(self.take(), {})
                    self.assertEqual(self.text(name), run_record())
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                    self.assertEqual(self.remote_text(name), run_record().strip())


class SeventeenthEngineTests(DecisionCase):
    full_disk = FifteenthEngineTests.full_disk

    def test_a_stop_in_a_folder_that_gets_empty_is_repaired(self) -> None:
        """The repair removes the last other file, and then the folder is gone."""
        changed, removed = "projects/zeta/x.md", "projects/zeta/y.md"
        text = {name: record(name[-4]).replace("notes", "zeta") for name in (changed, removed)}
        newer = record("newer").replace("notes", "zeta")
        real = publish._give_name

        def give_name(source, target):
            if Path(target) == self.handoffs / changed:
                self.kill()
            return real(source, target)

        def stop() -> None:
            with mock.patch.object(publish, "_give_name", give_name):
                self.take_all()

        for cause in ("stop", "full disk"):
            for has_file in (False, True):
                with self.subTest(cause=cause, has_file=has_file):
                    self.doCleanups()
                    self.setUp()
                    self.publish(text)
                    self.newer({removed: None, changed: newer})
                    if cause == "stop":
                        self.killed(stop)
                        self.free_lock()
                    else:
                        with self.full_disk(changed), contextlib.suppress(
                                publish.vaultlib.ToolError):
                            self.take_all()
                    self.assertIsNone(self.text(changed))
                    if has_file:  # A person used the name of the folder.
                        shutil.rmtree(self.handoffs / "projects/zeta", ignore_errors=True)
                        write(self.handoffs, "projects/zeta", "mine\n")
                    self.publish({A: record("mine")})
                    self.assertEqual(self.remote_text(A), record("mine").strip())
                    if has_file:
                        self.assertEqual(self.text("projects/zeta"), "mine\n")
                        continue
                    self.assertEqual((self.text(changed), self.text(removed)), (newer, None))
                    self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_disk_that_stays_full_gives_a_clear_error(self) -> None:
        full = OSError(28, "No space left on device", "x")
        with mock.patch.object(publish, "_give_name", side_effect=full), self.engine() as engine:
            for name in (A, B):
                with self.assertRaisesRegex(publish.vaultlib.ToolError, "No space"):
                    engine.save(name, record("mine"), self.bytes(name))
        self.publish()
        self.assertEqual((self.text(A), self.text(B)), (record("A"), record("B")))


class TakeBackSessionTests(SyncCase):
    def test_a_change_that_the_other_computer_takes_back_is_a_decision(self) -> None:
        """The remote gets an earlier text of the tool again. It is not a late push."""
        real = results.publish.network
        for moment in ("before the push", "after a failed push"):
            for is_late in (True, False):
                with self.subTest(moment=moment, is_late=is_late):
                    self.doCleanups()
                    self.setUp()
                    with self.cause("B8"):
                        self.run_tool("pickup", str(self.path), "--by", "codex")
                    if is_late:  # The push arrived, but the client did not get the answer.
                        git(self.handoffs, "push", "--quiet", str(self.remote), "HEAD:handoffs")
                    else:
                        self.sync()
                    first = self.path.read_text()
                    self.push_from_other(NAME, first + "note\n")
                    ran = []

                    def network(settings, command, *arguments, _ran=ran, _moment=moment,
                                _first=first, **options):
                        if command != "push" or _ran:
                            return real(settings, command, *arguments, **options)
                        _ran.append(command)
                        if _moment == "before the push":
                            self.push_from_other(NAME, _first)
                            return real(settings, command, *arguments, **options)
                        with self.cause("B8"):
                            return real(settings, command, *arguments, **options)

                    with mock.patch.object(results.publish, "network", network):
                        self.assertEqual(self.run_tool("close", str(self.path)).code, 6)
                    if moment == "after a failed push":
                        self.push_from_other(NAME, first)
                    self.assertIn("conflict", self.sync(code=6))
                    self.assertEqual(self.published(), first)
                    self.assertIn("status: closed", self.path.read_text())
                    self.keep("mine")
                    self.assertIn("status: closed", self.published())

    def test_the_same_command_after_a_revert_is_published(self) -> None:
        """The clock of the test stands still, so both commands give the same text."""
        for is_offline in (False, True):
            with self.subTest(is_offline=is_offline):
                self.doCleanups()
                self.setUp()
                with self.cause("B8"):
                    self.run_tool("pickup", str(self.path), "--by", "codex")
                text = self.path.read_text()
                git(self.handoffs, "revert", "--no-edit", "HEAD")
                self.assertEqual(self.path.read_text(), self.old)
                with self.cause("B8") if is_offline else contextlib.nullcontext():
                    code = self.run_tool("pickup", str(self.path), "--by", "codex").code
                self.assertEqual(code, 6 if is_offline else 0)
                self.assertEqual(self.path.read_text(), text)
                self.sync()
                self.assert_settled(text)

    def test_the_same_text_in_newer_commits_of_the_remote_is_no_commit_here(self) -> None:
        """Another computer made the same pickup in the same second, and took it back."""
        with self.cause("B8"):
            self.run_tool("pickup", str(self.path), "--by", "codex")
        text = self.path.read_text()
        git(self.handoffs, "revert", "--no-edit", "HEAD")
        self.sync()
        self.push_from_other(NAME, text)
        self.push_from_other(NAME, self.old)
        result = self.run_tool("pickup", str(self.path), "--by", "codex")
        self.assertEqual(result.code, 0, result)
        self.assert_settled(text)

    def test_a_second_revert_of_the_same_text_is_a_decision(self) -> None:
        for _again in range(2):
            with self.cause("B8"):
                self.assertEqual(
                    self.run_tool("pickup", str(self.path), "--by", "codex").code, 6)
            commit = git(self.handoffs, "log", "-1", "--format=%H", "--", NAME)
            git(self.handoffs, "revert", "--no-edit", commit)
        self.sync()
        self.assert_settled(self.old)

    def test_a_state_of_the_version_before_is_read(self) -> None:
        with self.cause("B8"):
            self.run_tool("pickup", str(self.path), "--by", "codex")
        text, path = self.path.read_text(), self.vault / ".git/loreloom/state.json"
        for place in (None, "0" * 40):  # Without a place, and with one that Git removed.
            with self.subTest(place=place):
                state = json.loads(path.read_text())
                for entry in state["saved"].values():
                    entry.pop("place", None)
                    if place:
                        entry["place"] = place
                path.write_text(json.dumps(state), encoding="utf-8")
                with self.cause("B8"):
                    self.sync(code=6)
                self.assertEqual(self.held(), [])
        self.sync()
        self.assert_settled(text)


for case in (LossTests, CrashTests, LeakTests, SessionSequenceTests, BotSequenceTests, HashTests,
             SecondRoundTests, SecondCrashTests, SecondSessionTests, DiskFullTests,
             SecondBotTests, ThirdEngineTests, ThirdSessionTests, ThirdBotTests,
             FourthEngineTests, FourthSessionTests, FourthBotTests,
             FifthEngineTests, FifthSessionTests, FifthBotTests,
             SixthEngineTests, SixthSessionTests, SixthBotTests, SeventhEngineTests,
             EighthEngineTests, NinthEngineTests, TenthEngineTests,
             EleventhSessionTests, EleventhNewFileTests, EleventhEngineTests,
             TwelfthSessionTests, TwelfthNewFileTests, TwelfthEngineTests,
             ThirteenthSessionTests, ThirteenthEngineTests,
             FourteenthSessionTests, FourteenthEngineTests,
             FifteenthEngineTests, FifteenthSessionTests, SixteenthEngineTests,
             SeventeenthEngineTests, TakeBackSessionTests):
    unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")(case)
del case  # The loader would run the last class two times.


if __name__ == "__main__":
    unittest.main()
