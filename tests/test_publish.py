"""The publishing engine: the remote check, local writes, remote changes, and pushes."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from scripts import publish

from tests import test_handoff_transport as transport
from tests.vault_fixtures import commits, git, handoff, write

AT = "@"
TOKEN = "to" + "ken123"
PRIVATE_ADDRESS = transport.PRIVATE_ADDRESS
OTHER_ADDRESS = PRIVATE_ADDRESS.replace("vault", "other")
FRAMEWORK = "https://github.com/yi-john-huang/loreloom.git"
NETWORK_COMMANDS = {"ls-remote", "fetch", "push", "pull", "clone"}


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class NetworkTests(transport.TransportCase):
    auto_push = True

    def setUp(self) -> None:
        super().setUp()
        self.assert_exit(self.tool("setup"), 0)
        self.record_git_calls()

    def declare(self, value: str) -> None:
        config = self.vault / "pyproject.toml"
        lines = config.read_text(encoding="utf-8").splitlines()
        config.write_text("\n".join(
            f'private_remote = "{value}"' if line.startswith("private_remote") else line
            for line in lines) + "\n", encoding="utf-8")

    def network(self, *arguments: str, folder: Path | None = None):
        with mock.patch.dict(os.environ, self.environment, clear=True):
            settings = publish.vaultlib.handoff_settings(self.vault)
            return publish.network(settings, *arguments, folder=folder)

    def network_calls(self) -> list[list[str]]:
        if not self.calls.exists():
            return []
        calls = map(json.loads, self.calls.read_text(encoding="utf-8").splitlines())
        return [call for call in calls if NETWORK_COMMANDS & set(call)]

    def assert_refused(self, *words: str, folder: Path | None = None, code: int = 5) -> str:
        for command in (
            ("ls-remote", "--heads", "origin"), ("fetch", "--quiet", "origin"),
            ("push", "--quiet", "origin", "handoffs"),
        ):
            with self.assertRaises(publish.vaultlib.ToolError) as caught:
                self.network(*command, folder=folder)
            self.assertEqual(caught.exception.code, code, str(caught.exception))
        message = str(caught.exception)
        for word in words:
            self.assertIn(word, message)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn(AT, message)
        self.assertEqual(self.network_calls(), [])
        return message

    def test_the_declared_remote_is_contacted(self) -> None:
        result = self.network("ls-remote", "--heads", "origin")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("refs/heads/handoffs", result.stdout)
        self.assertEqual(self.network("fetch", "--quiet", "origin").returncode, 0)
        self.assertEqual(self.network("push", "--quiet", "origin", "handoffs").returncode, 0)
        self.assertEqual(len(self.network_calls()), 3)

    def test_another_host_works_as_the_declared_remote(self) -> None:
        self.declare("git.example.com/Owner/vault")
        git(self.vault, "remote", "set-url", "origin",
            PRIVATE_ADDRESS.replace("github.com", "git.example.com"))
        self.assertEqual(self.network("ls-remote", "origin").returncode, 0)
        self.declare("git.example.com:8443/owner/vault")
        self.calls.unlink()
        self.assert_refused("remote-privacy")
        git(self.vault, "remote", "set-url", "origin",
            f"ssh://git{AT}git.example.com:8443/owner/vault.git")
        self.network("ls-remote", "origin")  # The test transport serves no absolute path.
        self.assertEqual(len(self.network_calls()), 1)

    def test_nothing_is_contacted_without_a_declaration(self) -> None:
        self.declare("")
        self.assert_refused("remote-privacy", "private_remote is not set")

    def test_another_repository_host_or_port_is_refused(self) -> None:
        for address in (
            OTHER_ADDRESS,
            "https://git.example.com/owner/vault.git",
            "https://github.com:8443/owner/vault.git",
            f"https://demo:{TOKEN}{AT}github.com/owner/other.git",
            f"https://{TOKEN}{AT}github.com:x/owner/vault.git",
            "http://github.com/owner/vault.git",
            str(self.remote),
        ):
            with self.subTest(address=address):
                git(self.vault, "remote", "set-url", "origin", address)
                self.assert_refused("remote-privacy", "private_remote")

    def test_an_ssh_host_alias_is_refused_with_the_way_out(self) -> None:
        for host in ("work", "github.com-work"):
            with self.subTest(host=host):
                git(self.vault, "remote", "set-url", "origin", f"git{AT}{host}:owner/vault.git")
                self.assert_refused("remote-privacy", "alias", "real host name")

    def test_every_address_must_be_the_declared_one(self) -> None:
        def second_fetch() -> None:
            git(self.vault, "remote", "set-url", "--add", "origin", OTHER_ADDRESS)

        def push_only() -> None:
            git(self.vault, "config", "remote.origin.pushurl", OTHER_ADDRESS)

        def second_push() -> None:
            git(self.vault, "config", "remote.origin.pushurl", PRIVATE_ADDRESS)
            git(self.vault, "config", "--add", "remote.origin.pushurl", OTHER_ADDRESS)

        def rewritten() -> None:
            git(self.vault, "config", "url.https://git.example.com/.insteadOf",
                PRIVATE_ADDRESS.partition(":")[0] + ":")

        def rewritten_push() -> None:
            git(self.vault, "config", "url.https://git.example.com/.pushInsteadOf",
                PRIVATE_ADDRESS.partition(":")[0] + ":")

        config = self.vault / ".git" / "config"
        before = config.read_bytes()
        for change in (second_fetch, push_only, second_push, rewritten, rewritten_push):
            with self.subTest(change=change.__name__):
                change()
                self.assert_refused("remote-privacy")
                config.write_bytes(before)

    def test_the_public_framework_is_always_refused(self) -> None:
        for declared in ("yi-john-huang/loreloom", "github.com/Yi-John-Huang/Loreloom", "",
                         "owner/vault"):
            with self.subTest(declared=declared):
                self.declare(declared)
                git(self.vault, "remote", "set-url", "origin", FRAMEWORK)
                self.assert_refused("remote-privacy", "public")
        git(self.vault, "remote", "set-url", "origin", PRIVATE_ADDRESS)
        git(self.vault, "config", "remote.origin.pushurl", FRAMEWORK)
        self.assert_refused("remote-privacy", "public")

    def test_no_origin_is_refused(self) -> None:
        git(self.vault, "remote", "remove", "origin")
        self.assert_refused("remote-privacy", "origin has no address")

    def test_a_wrong_setting_is_a_usage_error(self) -> None:
        for value in (f"demo:{TOKEN}{AT}github.com/owner/vault", "gitlab/group/vault"):
            with self.subTest(value=value):
                self.declare(value)
                self.assert_refused("private_remote", code=2)

    def test_the_address_of_the_folder_where_git_runs_counts(self) -> None:
        git(self.vault, "config", "extensions.worktreeConfig", "true")
        git(self.handoffs, "config", "--worktree", "remote.origin.pushurl", OTHER_ADDRESS)
        self.assert_refused("remote-privacy")
        # The first fetch of setup runs in the vault folder.
        self.assertEqual(
            self.network("ls-remote", "origin", folder=self.vault).returncode, 0)

    def test_the_check_runs_again_before_each_call(self) -> None:
        self.assertEqual(self.network("ls-remote", "origin").returncode, 0)
        self.calls.unlink()
        git(self.vault, "remote", "set-url", "origin", OTHER_ADDRESS)
        self.assert_refused("remote-privacy")

    def test_no_hook_runs(self) -> None:
        hook = self.vault / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        git(self.handoffs, "commit", "--quiet", "--allow-empty", "--message", "x")
        result = self.network("push", "--quiet", "origin", "handoffs")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_another_command_is_a_programming_error(self) -> None:
        with self.assertRaises(ValueError):
            self.network("commit", "--allow-empty")


class Crash(BaseException):
    """The process ends here. No `except Exception` may catch it."""


@contextlib.contextmanager
def crash_after(number: int):
    """Stop the engine after its step `number`: a file operation or a change by git.

    The value of the context is a list with the number of steps that ran.
    """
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
            stack.enter_context(mock.patch.object(os, name, counted(getattr(os, name))))
        stack.enter_context(mock.patch.object(
            publish, "_change_git", counted(publish._change_git)))
        yield steps


def record(title: str = "T", body: str = "## Goal\n\nText.\n", **options: str) -> str:
    return handoff(title, owner="notes", body=body, **options)


def run_record(run_id: str = "r1", status: str = "open", updated: str = "", extra: str = "") -> str:
    text = handoff(f"Run {run_id}", kind="run", owner="demo-bot", status=status, extra=extra)
    if updated:
        text = text.replace("updated: 2026-12-01", f"updated: {updated}")
    return text.replace("run_id: run-1", f"run_id: {run_id}")


A = "projects/notes/a.md"
B = "projects/notes/b.md"
C = "projects/notes/c.md"


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class EngineCase(transport.TransportCase):
    """A vault with a published handoff A and B."""

    auto_push = True

    def setUp(self) -> None:
        super().setUp()
        self.assert_exit(self.tool("setup"), 0)
        self.publish_by_hand(self.vault, {A: record("A"), B: record("B")})
        patch = mock.patch.dict(os.environ, self.environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.stderr = io.StringIO()
        redirect = contextlib.redirect_stderr(self.stderr)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def publish_by_hand(self, vault: Path, files: dict[str, str | None]) -> None:
        """Commit and push without the tool, as a person or an older version does."""
        folder = vault / "Handoffs"
        for name, text in files.items():
            if text is None:
                (folder / name).unlink()
            else:
                write(folder, name, text)
            git(folder, "add", "--all", "--", name)
        git(folder, "commit", "--quiet", "--message", "by hand")
        git(folder, "push", "--quiet", str(self.remote), "handoffs")
        git(folder, "update-ref", "refs/remotes/origin/handoffs", "handoffs")

    def second_computer(self, name: str = "second") -> Path:
        other = self.clone(name)
        self.assert_exit(self.tool("setup", vault=other), 0)
        return other

    @contextlib.contextmanager
    def engine(self, vault: Path | None = None):
        with publish.opened(publish.vaultlib.handoff_settings(vault or self.vault)) as engine:
            yield engine

    def save(self, name: str, text: str, vault: Path | None = None) -> bool:
        with self.engine(vault) as engine:
            return engine.save(name, text, expected=self.bytes(name, vault))

    def bytes(self, name: str, vault: Path | None = None) -> bytes | None:
        path = (vault or self.vault) / "Handoffs" / name
        return path.read_bytes() if path.exists() else None

    def text(self, name: str, vault: Path | None = None) -> str | None:
        data = self.bytes(name, vault)
        return None if data is None else data.decode()

    def store(self, vault: Path | None = None) -> Path:
        return (vault or self.vault) / ".git" / "loreloom"

    def state_file(self) -> dict:
        return json.loads((self.store() / "state.json").read_text(encoding="utf-8"))

    def moved_texts(self) -> list[str]:
        folder = self.store() / "moved"
        return [path.read_text(encoding="utf-8") for path in sorted(folder.iterdir())]

    def kind(self, name: str) -> str:
        """Say how the engine sees one path."""
        with self.engine() as engine:
            words = [word for word, value in (
                ("held", name in engine.held), ("waiting", engine.is_waiting(name)),
                ("edited", engine.is_edited(name))) if value]
        return " ".join(words) or "clean"


class WriteTests(EngineCase):
    def test_a_saved_record_waits(self) -> None:
        self.assertTrue(self.save(C, record("C")))
        self.assertEqual(self.text(C), record("C"))
        self.assertEqual(self.kind(C), "waiting")
        self.assertTrue(self.save(A, record("A2")))
        self.assertEqual(self.kind(A), "waiting")
        self.assertEqual(self.kind(B), "clean")
        self.assertEqual(git(self.handoffs, "diff", "--cached", "--name-only"), "")

    def test_a_stop_after_each_step_leaves_the_old_or_the_new_record(self) -> None:
        def scenario(first: str | None) -> set[str | None]:
            seen: set[str | None] = set()
            for number in range(1, 100):
                with self.subTest(first=first, number=number):
                    name = f"projects/notes/{number}-{bool(first)}.md"
                    if first:
                        self.save(name, first)
                    try:
                        with crash_after(number):
                            self.save(name, record("New"))
                    except Crash:
                        pass
                    else:
                        return seen
                    with self.engine() as engine:
                        text = self.text(name)
                        self.assertIn(text, (first, record("New")))
                        saved = engine.saved_text(name)
                        self.assertEqual(saved, text)
                    self.assertEqual(self.kind(name), "waiting" if text else "clean")
                    self.assertIsNone(self.state_file()["write"])
                    seen.add(text)
            self.fail("the write never ended")

        self.assertEqual(scenario(None), {None, record("New")})
        # A second write on a waiting record keeps the first saved text.
        self.assertEqual(scenario(record("First")), {record("First"), record("New")})

    def test_an_edit_is_told_from_a_waiting_record(self) -> None:
        self.save(C, record("C"))
        write(self.handoffs, C, record("Edited"))
        self.assertEqual(self.kind(C), "waiting edited")
        write(self.handoffs, C, record("C"))
        git(self.handoffs, "add", C)
        self.assertEqual(self.kind(C), "waiting")
        write(self.handoffs, A, record("Edited"))
        self.assertEqual(self.kind(A), "edited")
        git(self.handoffs, "add", A)
        write(self.handoffs, A, record("A"))
        self.assertEqual(self.kind(A), "edited")  # Only the staged version differs.
        (self.handoffs / B).unlink()
        self.assertEqual(self.kind(B), "edited")
        write(self.handoffs, "projects/notes/hand.md", record("By hand"))
        self.assertEqual(self.kind("projects/notes/hand.md"), "edited")

    def test_the_text_of_the_tool_can_differ_from_the_file(self) -> None:
        write(self.handoffs, A, record("Edited"))
        with self.engine() as engine:
            self.assertTrue(engine.save(
                A, record("Edited", status="closed"), expected=self.bytes(A),
                own=record("A", status="closed")))
            self.assertEqual(engine.saved_text(A), record("A", status="closed"))
        self.assertEqual(self.text(A), record("Edited", status="closed"))
        self.assertEqual(self.kind(A), "waiting edited")

    def test_records_of_commits_that_were_undone_wait_again(self) -> None:
        start = git(self.handoffs, "rev-parse", "HEAD")
        for title in ("one", "two"):
            self.save(A, record(title))
            git(self.handoffs, "add", A)
            git(self.handoffs, "commit", "--quiet", "--message", title)
        self.assertEqual(self.kind(A), "clean")
        git(self.handoffs, "reset", "--quiet", "--soft", start)
        self.assertEqual(self.kind(A), "waiting")
        with self.engine() as engine:
            self.assertEqual(engine.saved_text(A), record("two"))

    def test_a_commit_of_the_owner_ends_a_saved_entry(self) -> None:
        config = self.vault / "pyproject.toml"
        text = config.read_text(encoding="utf-8")
        for push in ("true", "false"):
            with self.subTest(auto_push=push):
                config.write_text(text.replace("auto_push = true", f"auto_push = {push}"))
                self.save(A, record(f"tool {push}"))
                write(self.handoffs, A, record(f"owner {push}"))
                git(self.handoffs, "add", A)
                git(self.handoffs, "commit", "--quiet", "--message", "owner")
                self.assertEqual(self.kind(A), "clean")
                with self.engine() as engine:
                    self.assertIsNone(engine.saved_text(A))
        self.save(A, record("tool"))
        git(self.handoffs, "add", A)
        git(self.handoffs, "commit", "--quiet", "--message", "owner")
        with self.engine() as engine:
            self.assertIsNone(engine.saved_text(A))  # HEAD has it, and nothing is pushed.

    def test_a_new_file_that_is_gone_ends_its_entry(self) -> None:
        self.save(C, record("C"))
        (self.handoffs / C).unlink()
        self.assertEqual(self.kind(C), "clean")

    def test_line_ends_that_git_converts_are_no_edit(self) -> None:
        git(self.vault, "config", "core.autocrlf", "true")
        (self.handoffs / A).write_bytes(record("A").replace("\n", "\r\n").encode())
        self.assertEqual(self.kind(A), "clean")
        self.save(C, record("C").replace("\n", "\r\n"))
        self.assertEqual(self.kind(C), "waiting")
        self.assertEqual(self.bytes(C), record("C").replace("\n", "\r\n").encode())


class EditorTests(EngineCase):
    """An editor saves the same file while the engine replaces it."""

    def race(self, moment: str, edit, text: str = record("New")) -> bool:
        """Run `edit` before the file moves, between the two steps, or after them."""
        path, real_rename, real_link = self.handoffs / A, os.rename, os.link
        ran = []

        def once(when: str) -> None:
            if when == moment and not ran:
                ran.append(when)
                with mock.patch.object(os, "rename", real_rename), \
                        mock.patch.object(os, "link", real_link):
                    edit(path)

        def rename(source, target, **options):
            moves = Path(source) == path
            if moves:
                once("before")
            real_rename(source, target, **options)
            if moves:
                once("between")

        def link(source, target, **options):
            real_link(source, target, **options)
            if Path(target) == path:
                once("after")

        with self.engine() as engine:
            expected = self.bytes(A)
            with mock.patch.object(os, "rename", rename), mock.patch.object(os, "link", link):
                result = engine.save(A, text, expected=expected)
        self.assertEqual(ran, [moment])
        return result

    @staticmethod
    def in_place(path: Path) -> None:
        path.write_text("in place\n", encoding="utf-8")

    @staticmethod
    def by_rename(path: Path) -> None:
        other = path.with_name("editor.tmp")
        other.write_text("by rename\n", encoding="utf-8")
        os.replace(other, path)

    def test_a_save_before_the_move_is_kept(self) -> None:
        for edit, text in ((self.in_place, "in place\n"), (self.by_rename, "by rename\n")):
            with self.subTest(text=text):
                self.assertFalse(self.race("before", edit))
                self.assertEqual(self.text(A), text)
                self.assertEqual(self.kind(A), "edited")
                write(self.handoffs, A, record("A"))

    def test_a_save_between_the_steps_is_kept(self) -> None:
        self.assertFalse(self.race("between", self.in_place))
        self.assertEqual(self.text(A), "in place\n")
        self.assertIn(record("A"), self.moved_texts())

    def test_a_deletion_before_the_move_is_kept(self) -> None:
        self.assertFalse(self.race("before", lambda path: path.unlink()))
        self.assertIsNone(self.text(A))

    def test_a_late_write_through_an_old_handle_is_named(self) -> None:
        stream = open(self.handoffs / A, "r+", encoding="utf-8")
        self.addCleanup(stream.close)

        def late(_path: Path) -> None:
            stream.write("late write")
            stream.flush()

        self.assertTrue(self.race("after", late))
        self.assertEqual(self.text(A), record("New"))
        self.assertTrue(any(text.startswith("late write") for text in self.moved_texts()))
        self.assertIn(A, self.stderr.getvalue())
        self.assertIn((self.store() / "moved").as_posix(), self.stderr.getvalue())

    def test_no_other_writer(self) -> None:
        self.save(A, record("New"))
        self.assertEqual(self.text(A), record("New"))
        self.assertEqual(self.moved_texts(), [record("A")])
        self.assertEqual(self.stderr.getvalue(), "")

    def test_a_wrong_expectation_changes_nothing(self) -> None:
        with self.engine() as engine:
            self.assertFalse(engine.save(A, record("New"), expected=b"older\n"))
            self.assertFalse(engine.save(A, record("New"), expected=None))
            self.assertFalse(engine.save(C, record("New"), expected=b"older\n"))
        self.assertEqual((self.text(A), self.text(C)), (record("A"), None))
        self.assertEqual(self.kind(A), "clean")

    def test_a_folder_with_the_name_of_a_new_record_stays(self) -> None:
        write(self.handoffs, f"{C}/inner.md", "x\n")
        with self.engine() as engine:
            self.assertFalse(engine.save(C, record("New"), expected=None))
        self.assertEqual(self.text(f"{C}/inner.md"), "x\n")

    def test_a_disk_error_keeps_the_old_file(self) -> None:
        for step in ("_write_file", "_give_name"):
            with self.subTest(step=step):
                real = getattr(publish, step)

                def full(path: Path, *arguments):
                    if path.name.startswith("new-"):
                        raise OSError(28, "No space left on device")
                    return real(path, *arguments)

                with mock.patch.object(publish, step, full):
                    with self.assertRaisesRegex(publish.vaultlib.ToolError, "No space"):
                        self.save(A, record("New"))
                self.assertEqual(self.text(A), record("A"))
                self.assertEqual(self.kind(A), "clean")

    def test_a_folder_that_is_a_link_is_never_used(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (self.handoffs / "projects/linked").symlink_to(outside)
        with self.engine() as engine:
            self.assertFalse(engine.save(
                "projects/linked/a.md", record("New"), expected=None))
        self.assertEqual(list(outside.iterdir()), [])

    def test_moved_files_stay_for_thirty_days(self) -> None:
        self.save(A, record("New"))
        (moved,) = (self.store() / "moved").iterdir()
        stamp = moved.name.partition("-")[0]
        old = moved.with_name(moved.name.replace(stamp, "20200101T000000Z"))
        old.write_text("old\n", encoding="utf-8")
        foreign = write(self.store() / "moved", "mine.txt", "x\n")
        self.save(B, record("New"))
        self.assertFalse(old.exists())
        self.assertTrue(moved.exists() and foreign.exists())


class StateTests(EngineCase):
    def test_a_damaged_state_is_renamed_and_every_difference_is_held(self) -> None:
        for number, damage in enumerate((
            "{", "[]", '{"version": 1}', '{"version": 1, "saved": {"a": 1}, "held": {}, '
            '"write": null, "move": null, "times": {}}',
        )):
            with self.subTest(damage=damage):
                self.save(C, record("C"))
                write(self.handoffs, A, record("Edited"))
                (self.store() / "state.json").write_text(damage, encoding="utf-8")
                self.assertEqual(self.kind(A), "held edited")
                self.assertEqual(self.kind(C), "held edited")
                self.assertEqual(self.kind(B), "clean")
                self.assertEqual(len(list(self.store().glob("state-damaged-*"))), number + 1)
                self.assertIn("damaged", self.stderr.getvalue())
                self.assertEqual(self.text(C), record("C"))
                (self.store() / "state.json").unlink()
                (self.handoffs / C).unlink()

    def test_an_unknown_version_changes_nothing(self) -> None:
        self.save(C, record("C"))
        path = self.store() / "state.json"
        path.write_text(path.read_text().replace('"version": 1', '"version": 2'))
        before = path.read_bytes(), self.snapshot(self.handoffs)
        with self.assertRaisesRegex(publish.vaultlib.ToolError, "newer version") as caught:
            self.save(A, record("New"))
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual((path.read_bytes(), self.snapshot(self.handoffs)), before)

    def test_a_second_command_waits_and_then_says_not_saved(self) -> None:
        with self.engine(), mock.patch.object(publish.vaultlib, "LOCK_SECONDS", 0.3):
            with self.assertRaisesRegex(publish.vaultlib.ToolError, "not saved") as caught:
                with self.engine():
                    self.fail("two commands have the lock")
        self.assertEqual(caught.exception.code, 2)

    def test_a_merge_that_did_not_finish_is_an_error(self) -> None:
        git(self.handoffs, "branch", "side")
        for branch in ("handoffs", "side"):
            git(self.handoffs, "checkout", "--quiet", branch)
            write(self.handoffs, A, f"{branch}\n")
            git(self.handoffs, "commit", "--quiet", "--all", "--message", branch)
        git(self.handoffs, "checkout", "--quiet", "handoffs")
        subprocess.run(["git", "-C", str(self.handoffs), "merge", "side"], capture_output=True)
        with self.assertRaisesRegex(publish.vaultlib.ToolError, "merge in it did not finish"):
            self.save(B, record("New"))

    def test_the_lock_ends_with_an_error(self) -> None:
        with self.assertRaises(ZeroDivisionError):
            with self.engine():
                1 / 0
        with self.engine():
            pass

    def test_an_unusable_checkout_is_an_error(self) -> None:
        git(self.handoffs, "checkout", "--quiet", "-b", "draft")
        with self.assertRaisesRegex(publish.vaultlib.ToolError, "draft") as caught:
            self.save(A, record("New"))
        self.assertEqual(caught.exception.code, 2)


class PlanCase(EngineCase):
    """A second computer that can change the branch."""

    def setUp(self) -> None:
        super().setUp()
        self.other = self.second_computer()

    def theirs(self, files: dict[str, str | None]) -> None:
        self.publish_by_hand(self.other, files)

    def commit(self, files: dict[str, str | None], message: str = "mine") -> str:
        """Save and commit records here without a push, as an offline command does."""
        for name, text in files.items():
            if text is None:
                (self.handoffs / name).unlink()
            else:
                self.save(name, text)
            git(self.handoffs, "add", "--all", "--", name)
        git(self.handoffs, "commit", "--quiet", "--message", message, "--", *files)
        return git(self.handoffs, "rev-parse", "HEAD")

    def take(self) -> dict[str, str]:
        """Take the remote changes. Return the reason for each held record."""
        with self.engine() as engine:
            self.assertIsNone(engine.fetch())
            engine.apply(engine.plan())
            held = {name: entry["reason"] for name, entry in engine.held.items()}
        with self.engine() as engine:  # A repeat changes nothing.
            before = self.everything()
            engine.apply(engine.plan())
            self.assertEqual({name: entry["reason"] for name, entry in engine.held.items()}, held)
            self.assertEqual(self.everything(), before)
        return held

    def everything(self) -> tuple:
        return (
            commits(self.handoffs), git(self.handoffs, "ls-files", "--stage"),
            git(self.handoffs, "status", "--porcelain"),
            {name: data for name, (_time, data) in self.snapshot(self.handoffs).items()},
        )

    def remote_head(self) -> str:
        return git(self.remote, "rev-parse", "handoffs")

    def log_names(self, commits: str = "origin/handoffs..HEAD") -> list[str]:
        return git(self.handoffs, "log", "--name-only", "--format=", commits).split()

    def restart(self, start: str) -> None:
        for vault in (self.vault, self.other):
            folder = vault / "Handoffs"
            git(folder, "reset", "--quiet", "--hard", start)
            git(folder, "reflog", "expire", "--expire=now", "--all")  # As in a new clone.
            git(folder, "update-ref", "refs/remotes/origin/handoffs", start)
        git(self.remote, "update-ref", "refs/heads/handoffs", start)
        (self.store() / "state.json").unlink(missing_ok=True)

    def crash_scenario(self, number: int) -> bool:
        """Stop a take after one step. Return False when it needs fewer steps."""
        with self.engine() as engine:
            engine.fetch()
        try:
            with crash_after(number), self.engine() as engine:
                engine.apply(engine.plan())
        except Crash:
            return True
        return False


class PlanTests(PlanCase):
    """Changes of the remote arrive file by file."""

    def test_a_plan_changes_nothing(self) -> None:
        self.theirs({A: record("theirs"), C: record("new")})
        self.save(B, record("mine"))
        with self.engine() as engine:
            engine.fetch()
            before = self.everything(), self.state_file()["held"], self.state_file()["saved"]
            engine.plan()
            self.assertEqual(
                (self.everything(), self.state_file()["held"], self.state_file()["saved"]), before)

    def test_edits_of_a_person_keep_their_content_and_their_place(self) -> None:
        self.theirs({A: record("theirs"), C: record("new")})
        write(self.handoffs, "projects/notes/untracked.md", "mine\n")
        write(self.handoffs, "projects/notes/staged.md", "mine\n")
        git(self.handoffs, "add", "projects/notes/staged.md")
        write(self.handoffs, B, "unstaged\n")
        before = git(self.handoffs, "status", "--porcelain")
        self.assertEqual(self.take(), {})
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), before)
        self.assertEqual((self.text(A), self.text(C)), (record("theirs"), record("new")))
        self.assertEqual(self.text(B), "unstaged\n")
        self.assertEqual(commits(self.handoffs), commits(self.remote, "handoffs"))

    def test_a_deletion_on_the_remote_arrives(self) -> None:
        self.theirs({A: None})
        self.assertEqual(self.take(), {})
        self.assertIsNone(self.text(A))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_only_the_path_with_a_conflict_is_held(self) -> None:
        def edit() -> None:
            write(self.handoffs, A, record("mine"))

        def staged() -> None:
            edit()
            git(self.handoffs, "add", A)
            write(self.handoffs, A, record("A"))

        def waiting() -> None:
            self.save(A, record("mine"))

        def committed() -> None:
            self.commit({A: record("mine")})

        def deleted() -> None:
            (self.handoffs / A).unlink()

        def committed_deletion() -> None:
            self.commit({A: None})

        start = self.remote_head()
        for text in (record("theirs"), None):
            for change in (edit, staged, waiting, committed, deleted, committed_deletion):
                if text is None and change in (deleted, committed_deletion):
                    continue  # Both sides deleted it. The next test covers equal changes.
                with self.subTest(change=change.__name__, theirs=bool(text)):
                    change()
                    mine = self.text(A)
                    staged_text = git(self.handoffs, "diff", "--cached", "--", A)
                    self.theirs({A: text, B: record("arrives")})
                    self.assertEqual(self.take(), {A: "conflict"})
                    self.assertEqual(self.text(A), mine)
                    self.assertEqual(self.text(B), record("arrives"))
                    self.assertEqual(
                        commits(self.handoffs), commits(self.remote, "handoffs"))
                    self.assertEqual(self.log_names(), [])
                    entry = self.state_file()["held"][A]
                    self.assertEqual(
                        entry["text"],
                        record("mine") if change in (waiting, committed) else None)
                    if change is staged:
                        self.assertTrue(staged_text)
                        self.assertEqual(
                            git(self.handoffs, "show", f":{A}"), record("mine").strip())
                self.restart(start)

    def test_an_equal_change_is_no_conflict(self) -> None:
        start = self.remote_head()
        same = record("same")
        for text, change in (
            (same, lambda: write(self.handoffs, A, same)), (same, lambda: self.save(A, same)),
            (same, lambda: self.commit({A: same})),
            (same, lambda: self.commit({A: record("B")}) and self.commit({A: same})),
            (None, (self.handoffs / A).unlink), (None, lambda: self.commit({A: None})),
        ):
            with self.subTest(text=text):
                change()
                self.theirs({A: text})
                self.assertEqual(self.take(), {})
                self.assertEqual(self.text(A), text)
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.assertEqual(commits(self.handoffs), commits(self.remote, "handoffs"))
            self.restart(start)

    def test_a_change_and_its_way_back_publish_nothing(self) -> None:
        self.commit({A: record("B")})
        self.commit({A: record("A")})
        self.theirs({A: record("theirs")})
        self.assertEqual(self.take(), {})
        self.assertEqual(self.text(A), record("theirs"))
        self.assertEqual(commits(self.handoffs), commits(self.remote, "handoffs"))

    def test_waiting_commits_become_one_commit_on_top(self) -> None:
        old = self.commit({C: record("C1")})
        old = self.commit({C: record("C2"), A: record("mine")})
        self.theirs({A: record("theirs"), B: record("arrives")})
        self.assertEqual(self.take(), {A: "conflict"})
        self.assertEqual(git(self.handoffs, "rev-parse", "HEAD~1"), self.remote_head())
        self.assertEqual(self.log_names(), [C])
        self.assertEqual(self.text(C), record("C2"))
        self.assertTrue(git(
            self.handoffs, "for-each-ref", f"--contains={old}", "refs/loreloom/before"))

    def test_replaced_commits_stay_for_thirty_days(self) -> None:
        old = self.commit({C: record("C")})
        for stamp in ("20200101T000000Z-abc", "mine"):
            git(self.handoffs, "update-ref", f"refs/loreloom/before/{stamp}", old)
        self.theirs({B: record("arrives")})
        self.take()
        names = git(self.handoffs, "for-each-ref", "--format=%(refname:lstrip=3)",
                    "refs/loreloom/before").split()
        self.assertTrue(set(names) - {"mine"})
        self.assertIn("mine", names)
        self.assertNotIn("20200101T000000Z-abc", names)

    def test_a_first_commit_on_both_sides_is_joined(self) -> None:
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        folders = []
        for number in (1, 2):
            vault = self.clone(f"new-{number}")
            folder = vault / "Handoffs"
            git(vault, "worktree", "add", "--quiet", "--orphan", "-b", "handoffs", "Handoffs")
            write(folder, "projects/.keep", "")
            write(folder, "projects/notes/same.md", record(f"computer {number}"))
            write(folder, f"projects/notes/{number}.md", record(str(number)))
            git(folder, "add", "--all")
            git(folder, "commit", "--quiet", "--message", "first")
            folders.append((vault, folder))
        git(folders[0][1], "push", "--quiet", str(self.remote), "handoffs")
        vault, folder = folders[1]
        with self.engine(vault) as engine:
            engine.fetch()
            engine.apply(engine.plan())
            self.assertEqual(list(engine.held), ["projects/notes/same.md"])
        self.assertEqual(self.text("projects/notes/1.md", vault), record("1"))
        self.assertEqual(self.text("projects/notes/same.md", vault), record("computer 2"))
        self.assertEqual(git(folder, "log", "--format=", "--name-only", "-1"),
                         "projects/notes/2.md")
        self.assertEqual(git(folder, "rev-parse", "HEAD~1"), self.remote_head())

    def test_a_checkout_without_a_commit_takes_the_branch(self) -> None:
        vault = self.clone("empty")
        git(vault, "worktree", "add", "--quiet", "--orphan", "-b", "handoffs", "Handoffs")
        write(vault, "Handoffs/projects/.keep", "")
        with self.engine(vault) as engine:
            engine.fetch()
            engine.apply(engine.plan())
            self.assertEqual(engine.held, {})
        self.assertEqual(self.text(A, vault), record("A"))
        self.assertEqual(git(vault / "Handoffs", "status", "--porcelain"), "")

    def test_the_remote_wins_only_for_the_state_of_a_run_handoff(self) -> None:
        name = "bots/demo-bot/1.md"
        self.theirs({name: run_record()})
        self.take()
        start = self.remote_head()
        mine = run_record(status="closed", updated="2026-12-03", extra="picked_up_by: r2\n")
        theirs = run_record(status="closed", updated="2026-12-04", extra="picked_up_by: r3\n")
        other_text = theirs.replace("Synthetic goal", "Another goal")
        for local, remote, held in (
            (mine, theirs, {}), (mine, other_text, {name: "conflict"}),
            (other_text, mine, {name: "conflict"}),
        ):
            for change in (self.commit, lambda files: self.save(name, files[name])):
                with self.subTest(held=held):
                    change({name: local})
                    self.theirs({name: remote})
                    self.assertEqual(self.take(), held)
                    self.assertEqual(self.text(name), local if held else remote)
                    self.assertEqual(
                        commits(self.handoffs), commits(self.remote, "handoffs"))
                self.restart(start)
        # A session handoff has no such exception.
        self.commit({A: record("A", status="closed")})
        self.theirs({A: record("A", status="picked-up")})
        self.assertEqual(self.take(), {A: "conflict"})
        self.restart(start)
        # Two new handoffs with one name are a conflict.
        new = "bots/demo-bot/2.md"
        self.save(new, mine)
        self.theirs({new: theirs})
        self.assertEqual(self.take(), {new: "conflict"})

    def test_a_person_can_edit_the_file_that_the_remote_wins(self) -> None:
        name = "bots/demo-bot/1.md"
        self.theirs({name: run_record()})
        self.take()
        self.save(name, run_record(status="closed"))
        write(self.handoffs, name, "edit\n")
        self.theirs({name: run_record(status="picked-up")})
        self.assertEqual(self.take(), {name: "conflict"})
        self.assertEqual(self.text(name), "edit\n")

    def test_an_unusual_name_is_only_a_name(self) -> None:
        names = ["projects/notes/s*.md", "projects/notes/\n.md", "projects/notes/ä 筆記.md"]
        self.theirs({name: record("old") for name in names} | {"projects/notes/sx.md": record("x")})
        self.take()
        write(self.handoffs, names[0], record("mine"))
        self.save(names[1], record("mine"))
        write(self.handoffs, "projects/notes/sx.md", "free\n")
        self.theirs({name: record("theirs") for name in names})
        self.assertEqual(self.take(), {name: "conflict" for name in names[:2]})
        self.assertEqual(self.text(names[2]), record("theirs"))
        self.assertEqual(self.text("projects/notes/sx.md"), "free\n")
        self.assertEqual(git(self.handoffs, "stash", "list"), "")

    def test_a_held_record_is_free_when_it_equals_the_remote(self) -> None:
        self.save(A, record("mine"))
        self.theirs({A: record("theirs")})
        self.assertEqual(self.take(), {A: "conflict"})
        self.theirs({A: record("theirs 2")})
        self.assertEqual(self.take(), {A: "conflict"})
        blob = git(self.remote, "rev-parse", f"handoffs:{A}")
        self.assertEqual(self.state_file()["held"][A]["remote"], blob)
        write(self.handoffs, A, record("theirs 2"))
        self.assertEqual(self.take(), {})
        self.assertEqual(self.kind(A), "clean")

    def test_line_ends_that_git_converts_are_no_conflict(self) -> None:
        git(self.vault, "config", "core.autocrlf", "true")
        self.theirs({A: record("theirs"), B: record("theirs")})
        (self.handoffs / B).write_bytes(record("B").replace("\n", "\r\n").encode())
        self.assertEqual(self.take(), {})
        for name in (A, B):
            self.assertEqual(
                self.bytes(name), record("theirs").replace("\n", "\r\n").encode())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_an_edit_that_is_saved_during_the_move_is_held(self) -> None:
        self.theirs({A: record("theirs"), B: record("arrives")})
        real = os.rename

        def rename(source, target, **options):
            if Path(source) == self.handoffs / A:
                (self.handoffs / A).write_text("saved in Obsidian\n", encoding="utf-8")
            real(source, target, **options)

        with self.engine() as engine:
            engine.fetch()
            with mock.patch.object(os, "rename", rename):
                engine.apply(engine.plan())
            self.assertEqual(list(engine.held), [A])
        self.assertEqual(self.text(A), "saved in Obsidian\n")
        self.assertEqual(self.text(B), record("arrives"))

    def test_a_link_on_the_remote_is_never_made_here(self) -> None:
        folder = self.other / "Handoffs"
        (folder / "projects/notes/link.md").symlink_to("/etc/hostname")
        (folder / "projects/linked").symlink_to("/tmp")
        git(folder, "add", "--all")
        self.theirs({B: record("arrives")})
        self.take()
        self.assertEqual(self.text(B), record("arrives"))
        for name in ("projects/notes/link.md", "projects/linked"):
            self.assertFalse(os.path.lexists(self.handoffs / name))

    def test_a_file_system_without_hard_links_works(self) -> None:
        self.theirs({A: record("theirs"), B: record("theirs")})
        write(self.handoffs, B, record("mine"))
        with mock.patch.object(os, "link", side_effect=OSError(95, "Not supported")):
            self.assertEqual(self.take(), {B: "conflict"})
            self.assertTrue(self.save(C, record("C")))
        self.assertEqual((self.text(A), self.text(B)), (record("theirs"), record("mine")))
        self.assertFalse((self.vault / ".git/worktrees/Handoffs/index.lock").exists())

    def test_a_link_on_the_remote_can_become_a_file(self) -> None:
        folder = self.other / "Handoffs"
        (folder / C).symlink_to("/etc/hostname")
        git(folder, "add", C)
        self.theirs({A: record("theirs")})
        self.take()
        (folder / C).unlink()
        self.theirs({C: record("file")})
        self.assertEqual(self.take(), {})
        self.assertEqual(self.text(C), record("file"))

    def test_a_stop_after_each_step_is_finished_by_the_next_command(self) -> None:
        start = self.remote_head()
        for number in range(1, 200):
            with self.subTest(number=number):
                self.commit({C: record("C"), "projects/notes/d.md": record("mine")})
                self.save("projects/notes/e.md", record("waits"))
                write(self.handoffs, "projects/notes/edit.md", "edit\n")
                old = self.everything()
                self.theirs({A: record("theirs"), B: None, "projects/notes/f.md": record("F"),
                             "projects/notes/d.md": record("theirs")})
                more = self.crash_scenario(number)
                if commits(self.handoffs) == old[0]:
                    with self.engine():
                        pass
                    self.assertEqual(self.everything(), old)
                self.assertEqual(self.take(), {"projects/notes/d.md": "conflict"})
                self.assertEqual(
                    [self.text(name) for name in (A, B, "projects/notes/f.md", C)],
                    [record("theirs"), None, record("F"), record("C")])
                self.assertEqual(self.text("projects/notes/d.md"), record("mine"))
                self.assertEqual(self.kind("projects/notes/e.md"), "waiting")
                self.assertEqual(self.text("projects/notes/edit.md"), "edit\n")
                self.assertEqual(self.log_names(), [C])
                self.assertEqual(
                    sorted(git(self.handoffs, "status", "--porcelain").splitlines()),
                    ["?? projects/notes/e.md", "?? projects/notes/edit.md",
                     "M projects/notes/d.md"])
                self.assertFalse((self.vault / ".git/worktrees/Handoffs/index.lock").exists())
            git(self.handoffs, "clean", "-fdq")
            self.restart(start)
            if not more:
                self.assertGreater(number, 10)
                return
        self.fail("the move never ended")

    def test_a_commit_by_hand_after_a_stop_needs_no_decision(self) -> None:
        self.theirs({A: record("theirs"), B: record("theirs")})
        for number in range(1, 100):
            self.assertTrue(self.crash_scenario(number))
            if commits(self.handoffs) == commits(self.remote, "handoffs"):
                break
        self.assertEqual(self.text(A), record("A"))
        write(self.handoffs, C, record("by hand"))
        git(self.handoffs, "add", C)
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.assertEqual(git(self.handoffs, "show", f"HEAD:{A}"), record("A").strip())
        self.assertEqual(self.take(), {})  # The commit had only the old versions of them.
        self.assertEqual((self.text(A), self.text(B)), (record("theirs"),) * 2)
        self.assertEqual(git(self.handoffs, "show", f"HEAD:{A}"), record("theirs").strip())
        self.assertEqual(self.log_names(), [C])

    def test_another_git_that_uses_the_index_is_waited_for(self) -> None:
        self.theirs({A: record("theirs")})
        lock = self.vault / ".git/worktrees/Handoffs/index.lock"
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(publish.vaultlib, "LOCK_TRIES", 2):
            with self.assertRaisesRegex(publish.vaultlib.ToolError, "index"):
                with self.engine() as engine:
                    engine.fetch()
                    engine.apply(engine.plan())
        self.assertTrue(lock.exists())
        lock.unlink()
        self.assertEqual(self.take(), {})
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")


class PublishTests(PlanCase):
    """Only clean records of the tool leave the computer, and each one exactly once."""

    def publish(self, files: dict[str, str] | None = None, vault: Path | None = None):
        """Save records and publish them, as one command does."""
        with self.engine(vault) as engine:
            for name, text in (files or {}).items():
                self.assertTrue(engine.save(name, text, expected=self.bytes(name, vault)))
            return engine.publish(list(files or {}), "Add records")

    def assert_stopped(self, result, *cases: str) -> str:
        self.assertEqual([problem.case for problem in result.problems], list(cases), result)
        self.assertFalse(result.pushed)
        return "\n".join(problem.text for problem in result.problems)

    def offline(self, offline: bool = True) -> None:
        os.environ["GIT_SSH_COMMAND"] = (
            "false" if offline else self.environment["GIT_SSH_COMMAND"])

    def published(self) -> list[str]:
        """Return each path of each commit on the remote, without the two first commits."""
        return git(self.remote, "log", "--reverse", "--format=", "--name-only",
                   f"{self.start}..handoffs").split()

    def setUp(self) -> None:
        super().setUp()
        self.start = self.remote_head()

    def test_a_record_is_published(self) -> None:
        result = self.publish({C: record("C")})
        self.assertTrue(result.pushed)
        self.assertEqual(result.problems, [])
        self.assertEqual(self.published(), [C])
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assertEqual(self.kind(C), "clean")
        self.assertEqual(self.state_file()["saved"], {})
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s", "handoffs"), "Add records")
        again = self.publish()
        self.assertEqual((again.pushed, again.problems), (True, []))
        self.assertEqual(self.published(), [C])

    def test_nothing_is_published_when_auto_push_is_off(self) -> None:
        config = self.vault / "pyproject.toml"
        config.write_text(config.read_text().replace("auto_push = true", "auto_push = false"))
        before = commits(self.handoffs)
        result = self.publish({C: record("C")})
        self.assertEqual((result.pushed, result.problems), (False, []))
        self.assertEqual(commits(self.handoffs), before)
        self.assertEqual(self.kind(C), "waiting")

    def test_files_of_a_person_stay_and_stop_nothing(self) -> None:
        for name in ("README.md", "projects/notes/hand.md", "projects/notes/photo.png"):
            write(self.handoffs, name, "by hand\n")
            git(self.handoffs, "add", name)
        (self.handoffs / "projects/notes/link.md").symlink_to("/etc/hostname")
        git(self.handoffs, "add", "projects/notes/link.md")
        write(self.handoffs, B, "unstaged\n")
        secret = "gh" + "p_" + "Ab3" * 12
        write(self.handoffs, "projects/notes/secret.md", secret)
        before = git(self.handoffs, "status", "--porcelain")
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertEqual(self.published(), [C])
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), before)

    def test_records_that_wait_are_published_too(self) -> None:
        self.save(A, record("A2"))
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertEqual(sorted(self.published()), [A, C])

    def test_a_secret_in_a_record_that_waits_stops_everything(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        self.save(A, record("A2", body=secret))
        before = commits(self.handoffs)
        text = self.assert_stopped(self.publish({C: record("C")}), "B4")
        self.assertIn(A, text)
        self.assertNotIn(secret, text)
        self.assertEqual(commits(self.handoffs), before)
        self.assertEqual(self.kind(C), "waiting")
        self.assertEqual(self.published(), [])

    def test_a_commit_with_a_wrong_file_stops_everything(self) -> None:
        secret = "gh" + "p_" + "Ab3" * 12
        for name, text, case in (
            ("README.md", "x\n", "B5"), ("projects/notes/photo.png", "x\n", "B5"),
            (C, "no frontmatter\n", "B5"), (C, record("C").replace("open", "done"), "B5"),
            (C, None, "B5"), (C, record("C", body=secret), "B4"),
        ):
            for undone in (False, True):  # An empty net change does not hide the commit.
                with self.subTest(name=name, case=case, undone=undone):
                    if text is None:
                        (self.handoffs / name).symlink_to("/etc/hostname")
                    else:
                        write(self.handoffs, name, text)
                    git(self.handoffs, "add", name)
                    git(self.handoffs, "commit", "--quiet", "--message", "by hand")
                    if undone:
                        git(self.handoffs, "rm", "--quiet", name)
                        git(self.handoffs, "commit", "--quiet", "--message", "undo")
                    self.theirs({B: record(f"theirs {name} {case} {undone}")})
                    head = commits(self.handoffs)
                    with self.engine() as engine:
                        self.assertIsNone(engine.fetch())
                        self.assertFalse(engine.take(engine.plan()))
                    self.assertEqual(commits(self.handoffs), head)
                    shown = self.assert_stopped(
                        self.publish({A: record(f"A {case} {undone}")}), case)
                    self.assertIn(name, shown)
                    self.assertNotIn(secret, shown)
                    self.assertEqual(commits(self.handoffs), head)
                    self.assertEqual(self.published(), [B])
                self.restart(self.start)

    def test_a_stop_without_own_commits_still_takes_the_remote_version(self) -> None:
        self.save(A, record("A2", body="gh" + "p_" + "Ab3" * 12))
        self.theirs({B: record("theirs")})
        with self.engine() as engine:
            engine.fetch()
            self.assertTrue(engine.take(engine.plan()))
        self.assertEqual(self.text(B), record("theirs"))

    def test_every_stop_is_named(self) -> None:
        self.save(A, record("A2", body="gh" + "p_" + "Ab3" * 12))
        write(self.handoffs, "README.md", "x\n")
        git(self.handoffs, "add", "README.md")
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        git(self.vault, "remote", "set-url", "origin", OTHER_ADDRESS)
        result = self.publish({C: record("C")})
        self.assertIn("remote-privacy", self.assert_stopped(result, "B3", "B5", "B4"))

    def test_the_text_of_the_tool_is_published_and_the_edit_stays(self) -> None:
        write(self.handoffs, A, record("Edited"))
        with self.engine() as engine:
            engine.save(A, record("Edited", status="closed"), expected=self.bytes(A),
                        own=record("A", status="closed"))
            self.assertTrue(engine.publish([A], "Close").pushed)
        self.assertEqual(git(self.remote, "show", f"handoffs:{A}"),
                         record("A", status="closed").strip())
        self.assertEqual(self.text(A), record("Edited", status="closed"))
        self.assertEqual(self.kind(A), "edited")
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), f"M {A}")

    def test_a_push_after_a_newer_commit(self) -> None:
        self.theirs({B: record("theirs")})
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertEqual(self.published(), [B, C])
        self.assertEqual(self.text(B), record("theirs"))

    def test_an_own_record_with_a_conflict_is_held(self) -> None:
        self.theirs({A: record("theirs"), B: record("theirs")})
        result = self.publish({A: record("mine"), C: record("C")})
        self.assertEqual([problem.case for problem in result.problems], ["B9"])
        self.assertIn(A, result.problems[0].text)
        self.assertEqual(self.text(A), record("mine"))
        self.assertEqual(git(self.handoffs, "show", f"HEAD:{A}"), record("theirs").strip())
        self.assertEqual(sorted(self.published()), [A, B, C])
        # Another command names it, and it publishes its own record.
        result = self.publish({"projects/notes/d.md": record("D")})
        self.assertTrue(result.pushed)
        self.assertEqual(result.problems, [])
        self.assertEqual([problem.case for problem in result.others], ["B9"])

    def test_an_invalid_record_that_waits_stops_only_itself(self) -> None:
        self.save(A, "no frontmatter\n")
        result = self.publish({C: record("C")})
        self.assertTrue(result.pushed)
        self.assertIn(A, result.others[0].text)
        self.assertEqual(self.published(), [C])

    def test_a_held_version_leaves_every_commit_before_a_push(self) -> None:
        for reason in ("conflict", "duplicate", "lost state"):
            with self.subTest(reason=reason):
                self.commit({A: record("mine"), C: record(reason)})
                with self.engine() as engine:
                    engine.held[A] = {"reason": reason, "remote": None, "text": record("mine")}
                    engine._store()
                self.assertTrue(self.publish().pushed)
                self.assertNotIn(A, self.published())
                self.assertIn(C, self.published())
                self.assertEqual(self.text(A), record("mine"))
                self.restart(self.start)

    def test_a_held_version_in_the_only_commit_is_not_pushed(self) -> None:
        self.commit({A: record("mine")})
        with self.engine() as engine:
            engine.held[A] = {"reason": "duplicate", "remote": None, "text": None}
            engine._store()
        self.publish()
        self.assertEqual(self.published(), [])
        self.assertEqual(self.remote_head(), self.start)

    def test_a_first_push_never_contains_a_held_version(self) -> None:
        git(self.remote, "update-ref", "-d", "refs/heads/handoffs")
        git(self.handoffs, "update-ref", "-d", "refs/remotes/origin/handoffs")
        with self.engine() as engine:
            for name in (A, B, "projects/.keep", "bots/.keep"):
                engine.held[name] = {"reason": "lost state", "remote": None, "text": None}
            write(self.handoffs, A, "edit\n")
            engine._store()
            engine.publish([], "x")
        self.assertEqual(git(self.remote, "branch", "--list", "handoffs"), "")

    def test_a_commit_by_hand_after_a_stop_does_not_undo_the_remote(self) -> None:
        self.theirs({A: record("theirs")})
        for number in range(1, 100):
            self.crash_scenario(number)
            if commits(self.handoffs) == commits(self.remote, "handoffs"):
                break
        write(self.handoffs, "projects/notes/hand.md", record("by hand"))
        git(self.handoffs, "add", "projects/notes/hand.md")
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.assertTrue(self.publish({C: record("C")}).pushed)
        self.assertEqual(git(self.remote, "show", f"handoffs:{A}"), record("theirs").strip())
        self.assertEqual(sorted(self.published()), [A, C, "projects/notes/hand.md"])

    def test_an_offline_record_is_published_once_by_the_next_command(self) -> None:
        self.offline()
        self.assert_stopped(self.publish({A: record("A2")}), "B8")
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assert_stopped(self.publish({C: record("C")}), "B8")
        self.offline(False)
        self.assertTrue(self.publish({B: record("B2")}).pushed)
        self.assertEqual(sorted(self.published()), [A, B, C])
        self.assertTrue(self.publish().pushed)
        self.assertEqual(sorted(self.published()), [A, B, C])

    def test_a_push_is_tried_three_times_and_never_with_force(self) -> None:
        self.record_git_calls()
        os.environ.update(self.environment | {"GIT_REJECTS_PUSH": "1"})
        self.assertIn("rejected", self.assert_stopped(self.publish({C: record("C")}), "B8"))
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        pushes = [call for call in calls if "push" in call]
        self.assertEqual(len(pushes), 3)
        for call in pushes:
            self.assertFalse([
                word for word in call if word.startswith(("--force", "-f", "+"))
                and not word.startswith("--force-with-lease=refs/heads/handoffs:")])
            self.assertRegex(call[-1], r"\A[0-9a-f]{40}:refs/heads/handoffs\Z")

    def test_an_address_that_changes_before_a_retry_is_refused(self) -> None:
        real = publish.network

        def network(settings, command: str, *arguments: str, **options):
            if command == "push":
                self.theirs({B: record("theirs")})
            result = real(settings, command, *arguments, **options)
            if command == "push":
                git(self.vault, "remote", "set-url", "origin", OTHER_ADDRESS)
            return result

        with mock.patch.object(publish, "network", network):
            self.assert_stopped(self.publish({C: record("C")}), "B3")
        self.assertEqual(self.published(), [B])

    def test_a_git_that_cannot_commit_is_named(self) -> None:
        with mock.patch.dict(os.environ, {
            "GIT_AUTHOR_NAME": "", "GIT_AUTHOR_EMAIL": "", "GIT_COMMITTER_NAME": "",
            "GIT_COMMITTER_EMAIL": "",
        }):
            self.assert_stopped(self.publish({C: record("C")}), "B7")
        self.assertEqual(self.kind(C), "waiting")
        self.assertTrue(self.publish().pushed)

    def test_a_stop_after_each_step_publishes_exactly_once(self) -> None:
        for number in range(1, 200):
            with self.subTest(number=number):
                self.commit({A: record("A2")})
                self.theirs({B: record("theirs")})
                self.save(C, record("C"))
                try:
                    with crash_after(number):
                        self.publish()
                except Crash:
                    more = True
                else:
                    more = False
                self.assertTrue(self.publish().pushed)
                self.assertEqual(sorted(self.published()), [A, B, C])
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.assertEqual(self.state_file()["saved"], {})
                self.assertEqual(self.state_file()["held"], {})
            self.restart(self.start)
            if not more:
                self.assertGreater(number, 20)
                return
        self.fail("the command never ended")


if __name__ == "__main__":
    unittest.main()
