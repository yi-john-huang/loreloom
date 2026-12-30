"""Each bad input of a work item, through each command, with auto_push on and off.

These rules hold for every pair, so a new input or a new command needs one line here:

- no command ends with a traceback, and no output shows the value;
- the value is never on the remote, and the text of the person is never lost;
- a secret stops the complete sync, and every other problem stops only its card;
- after the steps of the guide, everything is shared again;
- no file behind a link is read.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import records, validate_vault

from tests import test_results as shared
from tests.test_sync import CardCase
from tests.vault_fixtures import git, make_vault, write

REPOSITORY = Path(__file__).resolve().parents[1]
SECRET, SHORT, MAIL = shared.SECRET, "shorttok", "demo" + "@" + "example.invalid"
ADDRESS = "https://tracker.example.com/1"
SAFE_ADDRESS = "https://wiki.example.com/view?projectKey=SHOP&selectedIssue=SHOP-4&authuser=0"
MARK = "Text of the person"

# What an input is: a secret, an address with a suspicious name, a card that nobody can
# read or that breaks a rule, or a good card. Each one is (the old text, the new text).
SECRETS = {
    "a token in a field": ("title: bad", f"title: {SECRET}"),
    "a token in an unknown field": ("title: bad", f"title: bad\nnote: {SECRET}"),
    "a token as a name": ("title: bad", f"title: bad\n{SECRET}: 1"),
    "a token in a comment": ("title: bad", f"title: bad  # {SECRET}"),
    "a token in the text": ("# bad", f"# bad\n\n{SECRET}"),
    "a token in a tag": ("title: bad", f"title: !!python/object:{SECRET} x"),
    "a token in a card of another type": ("type: work-item", f"type: note\nx: {SECRET}"),
    "a token in a wrong card": ("status: to-do", f"status: blocked\nx: {SECRET}"),
    "a token in a safe field of an address": (
        "title: bad", f"title: bad\ntracker: {ADDRESS}?projectKey={SECRET}"),
    "a long token in an address": (
        "title: bad", f"title: bad\ntracker: {ADDRESS}?token=0123456789abcdef{SHORT}"),
    "a password in an address": (
        "title: bad", f"title: bad\ntracker: https://mei:{SHORT}@tracker.example.com/1"),
    "a password with a mark": (
        "title: bad", f"title: bad\ntracker: https://admin:{SHORT}&y@10.0.0.5:8080/browse/1"),
    "a password after Chinese text": ("# bad", f"# bad\n\n請看https://mei:{SHORT}@tracker.example.com/1"),
    "a mail that a handoff could permit": (
        "type: work-item", f"type: note\nallowed_patterns: [email]\nassignee: {MAIL}"),
    "a mail in a card that cannot be read": (
        "type: work-item", f"type: [note\nallowed_patterns: [email]\nassignee: {MAIL}"),
}
SUSPICIOUS = {
    "a password that divides an address": (
        "title: bad", f"title: bad\ntracker: https://admin:{SHORT}#x&y@10.0.0.5:8080/browse/1"),
    "a user name that looks like a mail": (
        "title: bad", f"title: bad\ntracker: https://{SHORT}@tracker.example.com/1"),
    "a harmless mention": ("# bad", "# bad\n\n請看https://tracker.example.com找@mei"),
    "in an encoded address": ("title: bad", f"title: bad\ntracker: {ADDRESS}?next=%2Fa%3Ftoken%3D{SHORT}"),
    "in the tracker": ("title: bad", f"title: bad\ntracker: {ADDRESS}?token={SHORT}"),
    "before another field": ("title: bad", f"title: bad\ntracker: {ADDRESS}?key={SHORT}&title=Design+notes"),
    "in a summary": ("title: bad", f"title: bad\nsummary: See {ADDRESS}?sig={SHORT}"),
    "in a link": ("title: bad", f'title: bad\nlinks: ["{ADDRESS}#access_token={SHORT}"]'),
    "in an unknown field": ("title: bad", f"title: bad\nnote: {{a: ['{ADDRESS}?pwd={SHORT}']}}"),
    "in a comment": ("title: bad", f"title: bad  # {ADDRESS}?key={SHORT}"),
    "in the text": ("# bad", f"# bad\n\n[page]({ADDRESS}?key={SHORT})"),
    "in a tag": ("title: bad", f"title: !!python/object:{ADDRESS}?token={SHORT} x"),
    "in the path": ("title: bad", f"title: bad\ntracker: {ADDRESS};jsessionid={SHORT}"),
    "with a short name": ("title: bad", f"title: bad\ntracker: {ADDRESS}?sid={SHORT}"),
    "of PHP": ("title: bad", f"title: bad\ntracker: {ADDRESS}?PHPSESSID={SHORT}"),
    "after Chinese text": ("# bad", f"# bad\n\n請看{ADDRESS}?token={SHORT}"),
    "after Japanese text": ("title: bad", f"title: bad\nsummary: 詳細は{ADDRESS};jsessionid={SHORT}"),
    "after a letter": ("# bad", f"# bad\n\nx{ADDRESS}?pwd={SHORT} and 1{ADDRESS}"),
    "in italics": ("# bad", f"# bad\n\n_{ADDRESS}?token={SHORT}_"),
    "after an apostrophe": ("title: bad", f"title: bad\ntracker: {ADDRESS}?q=it's&token={SHORT}"),
    "after a quote mark": ("# bad", f"# bad\n\n<{ADDRESS}?q=\"a\"&token={SHORT}>"),
    "in a list without spaces": ("# bad", f"# bad\n\n'{ADDRESS}','{ADDRESS}?token={SHORT}'"),
    "with an escape": ("title: bad", f'title: bad\nsummary: "https:\\/\\/a.example.com\\/1?token={SHORT}"'),
    "of another scheme": ("# bad", f"# bad\n\nwss://a.example.com/1?token={SHORT}"),
}
WRONG = {
    "no reason": ("status: to-do", "status: blocked"),
    "no status": ("status: to-do", "status:"),
    "a wrong time": ("title: bad", "title: bad\nx: !!timestamp abc"),
    "a value in itself": ("title: bad", "title: bad\nlinks: &a [*a]"),
    "a map in itself": ("title: bad", "title: bad\nx: &a {b: *a}"),
    "a date in the links": (
        "created: 2026-12-28T09:00:00Z\nupdated: 2026-12-28T09:00:00Z",
        "links:\n  - 2026-12-30: note\nsummary: |\n  one\n  two"),
    "bytes in the links": ("title: bad", "title: bad\nlinks: [!!binary aGk=]"),
    "many brackets": ("title: bad", f"title: bad\nx: {'[' * 4000}"),
    "a field two times": ("title: bad", "title: bad\ntitle: worse"),
    "no frontmatter": ("---\ntype:", "type:"),
    "a list": ("---\ntype:", "---\n- a\n---\ntype:"),
    "another type": ("type: work-item", "type: note"),
    "another id": ("id: ", "id: x"),
    "bytes that are no text": ("# bad", "# bad\udcff"),
}
GOOD = {
    "a name that is a date": ("title: bad", "title: bad\n2026-12-30: review"),
    "a date in a map": ("title: bad", "title: bad\nx: {2026-12-30: {1: a, null: b}}"),
    "no number": ("title: bad", "title: bad\nx: [.nan, .inf]"),
    "ordinary addresses": ("title: bad", f"title: bad\ntracker: {SAFE_ADDRESS}\nsummary: See {SAFE_ADDRESS}"),
    "ordinary addresses in Chinese text": (
        "# bad", f"# bad\n\n請看{SAFE_ADDRESS}，也看_{SAFE_ADDRESS}_和'{SAFE_ADDRESS}'。詳細は{SAFE_ADDRESS}です"),
    "a long list of issues": (
        "title: bad", f"title: bad\ntracker: {ADDRESS}?issueKey=SHOP-1,SHOP-2,SHOP-3,SHOP-4"),
    "the address of a repository": ("# bad", "# bad\n\nssh://git@git.example.com/shop/web.git"),
    "a text with a hash": ("title: bad", "title: bad\nsummary: |\n  one\n  # two"),
}
INPUTS = {
    (kind, name): change for kind, table in (
        ("secret", SECRETS), ("suspicious", SUSPICIOUS), ("wrong", WRONG), ("good", GOOD))
    for name, change in table.items()}
VALUES = (SECRET, SHORT, MAIL)

READERS = (
    ("work", "list"), ("work", "list", "--json"), ("work", "summary"), ("recall", "brief"),
    ("recall", "brief", "--start"), ("recall", "brief", "--owner"), ("recall", "search", "bad"),
)


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class TableCase(CardCase):
    PLACE = ""

    def cmd(self, *words: str) -> shared.Result:
        self.later()
        result = self.run_command_line(*words)
        self.ran.append(f"{' '.join(words)[:60]} -> {result.code}")
        shown = result.out + result.err
        for value in VALUES:
            self.assertNotIn(value, shown, self.ran)
        self.assertNotIn("Traceback", shown, self.ran)
        self.assertIn(result.code, range(7), self.ran)
        return result

    def writers(self, item: str) -> dict[str, tuple[str, ...]]:
        state = write(self.root, "state.json", json.dumps({
            "summary": "Done.", "processed": [], "pending": [], "failures": [], "carry_over": [],
            "ignored": []}))
        session = ("handoff", "write", "session", "--agent", "codex", "--from", str(self.draft))
        return {
            "add": ("work", "add", "--title", "New", "--product", "shop"),
            "add an address": ("work", "add", "--title", "Next", "--product", "shop", "--tracker",
                               "https://tracker.example.com/new"),
            "set": ("work", "set", item, "--assignee", "ada"),
            "set another": ("work", "set", Path(self.other_item).stem, "--assignee", "ada"),
            "write": (*session, "--title", "One"),
            "write with an item": (*session, "--title", "Two", "--item", item),
            "end-run": ("handoff", "end-run", "--bot", "demo-bot", "--run-id", "r1", "--state", str(state)),
        }


class InputCase(TableCase):
    """One place of the value: the file, a new file, the staged version, or a commit."""

    def check(self, auto_push: bool) -> None:
        for (kind, name), change in INPUTS.items():
            with self.subTest(kind=kind, name=name, place=self.PLACE, auto_push=auto_push):
                self.doCleanups()
                self.setUp()
                self.ran: list[str] = []
                self.check_input(kind, change, auto_push)

    def check_input(self, kind: str, change: tuple[str, str], auto_push: bool) -> None:
        good, self.other_item = self.shared_item("good"), self.shared_item("other")
        bad = self.item("bad") if self.PLACE == "new" else self.shared_item("bad")
        path = self.handoffs / bad
        clean = path.read_text(encoding="utf-8")
        text = clean.replace(*change, 1) + f"\n{MARK}\n"
        self.assertNotEqual(text, clean + f"\n{MARK}\n")
        path.write_bytes(text.encode("utf-8", "surrogateescape"))
        if self.PLACE in ("staged", "commit"):
            git(self.handoffs, "add", bad)
        if self.PLACE == "staged":
            path.write_text(clean + f"\n{MARK} now\n", encoding="utf-8")
        if self.PLACE == "commit":
            git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.move(good, "status: to-do", "status: in-progress")
        if not auto_push:
            self.configure("auto_push = true", "auto_push = false")
        for words in READERS:
            self.assertEqual(self.cmd(*words).code, 0, self.ran)
        for command, words in self.writers(path.stem).items():
            before, staged = path.read_bytes(), git(self.handoffs, "ls-files", "--stage", bad)
            result = self.cmd(*words)
            if command not in ("set", "write with an item") or "not saved" in result.err:
                self.assertEqual(path.read_bytes(), before, self.ran)
            self.assertIn(MARK.encode(), path.read_bytes(), self.ran)
            if self.PLACE != "commit" or kind != "good":  # A good commit is published.
                self.assertEqual(git(self.handoffs, "ls-files", "--stage", bad), staged, self.ran)
            if command not in ("set", "write with an item"):
                # The card of a person never stops the work of another record.
                stops = self.PLACE == "commit" and auto_push and kind != "good"
                self.assertIn(result.code, (4, 5) if stops else (0,), (self.ran, result))
            self.check_remote()
        self.check_sync(kind, auto_push, good, bad)

    def check_remote(self) -> None:
        history = git(self.remote, "log", "-p", "--format=%B", "handoffs")
        for value in VALUES:
            self.assertNotIn(value, history, self.ran)

    def check_sync(self, kind: str, auto_push: bool, good: str, bad: str) -> None:
        path = self.handoffs / bad
        before = path.read_bytes()
        result = self.cmd("sync")
        self.check_remote()
        if not auto_push:
            wanted = {"secret": 4, "good": 0}.get(kind, 2)
            self.assertEqual(result.code, wanted, (self.ran, result))
            self.assertEqual(path.read_bytes(), before)
            return
        is_published = "in-progress" in self.published(good)
        if self.PLACE == "commit" and kind != "good":
            self.assertIn(result.code, (4, 5), (self.ran, result))
            self.assertFalse(is_published, self.ran)
        elif kind == "secret":
            self.assertEqual(result.code, 4, (self.ran, result))
            self.assertFalse(is_published, self.ran)
        else:
            is_alone = kind != "good" or self.PLACE == "staged"
            self.assertEqual(result.code, 2 if is_alone else 0, (self.ran, result))
            self.assertTrue(is_published, self.ran)
        self.assertIn(MARK.encode(), path.read_bytes(), self.ran)
        # The steps of the guide.
        if self.PLACE == "commit":
            start = git(self.handoffs, "merge-base", "HEAD", "origin/handoffs")
            git(self.handoffs, "reset", "--soft", start)
        git(self.handoffs, "reset", "--quiet")
        text = path.read_text(encoding="utf-8", errors="replace")
        if kind != "good":
            text = self.first_text(bad) + f"\n{MARK}\n"
        path.write_text(text, encoding="utf-8")
        for _ in range(2):
            result = self.cmd("sync")
        self.assertEqual(result.code, 0, (self.ran, result))
        self.assertIn(MARK, self.published(bad))
        self.assertIn("in-progress", self.published(good))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.check_remote()

    def first_text(self, name: str) -> str:
        fields = {"type": "work-item", "id": Path(name).stem, "title": "bad", "status": "to-do",
                  "product": "shop", "created": "2026-12-28T09:00:00Z", "updated": "2026-12-28T09:00:00Z"}
        return "---\n" + "".join(f"{key}: {value}\n" for key, value in fields.items()) + "---\n\n# bad\n"

    def test_with_auto_push(self) -> None:
        if self.PLACE:
            self.check(True)

    def test_without_auto_push(self) -> None:
        # Only the files are checked then, so the other places are like the first one.
        if self.PLACE in ("file", "commit"):
            self.check(False)


class FileTests(InputCase):
    PLACE = "file"


class NewFileTests(InputCase):
    PLACE = "new"


class StagedTests(InputCase):
    PLACE = "staged"


class CommitTests(InputCase):
    PLACE = "commit"


class HeldTests(TableCase):
    """The value is in a card that waits for a decision, in the file or only staged."""

    def test_each_decision(self) -> None:
        for (kind, name), change in INPUTS.items():
            for is_staged in (False, True):
                with self.subTest(kind=kind, name=name, is_staged=is_staged):
                    self.doCleanups()
                    self.setUp()
                    self.ran = []
                    self.check_held(kind, change, is_staged)

    def check_held(self, kind: str, change: tuple[str, str], is_staged: bool) -> None:
        bad = self.shared_item("bad")
        path = self.handoffs / bad
        clean = path.read_text(encoding="utf-8")
        self.sync_second()
        self.move(bad, "# bad", "# bad\n\nTheirs", folder=self.other)
        self.sync_second()
        text = clean.replace(*change, 1) + f"\n{MARK}\n"
        path.write_bytes(text.encode("utf-8", "surrogateescape"))
        if is_staged:
            git(self.handoffs, "add", bad)
            path.write_text(clean + f"\n{MARK} now\n", encoding="utf-8")
        before = path.read_bytes()
        self.assertEqual(self.cmd("sync").code, 6, self.ran)
        self.assertEqual(self.held(), [bad])
        result = self.cmd("sync", "--keep", "mine", f"Handoffs/{bad}")
        history = git(self.remote, "log", "-p", "--format=%B", "handoffs")
        for value in VALUES:
            self.assertNotIn(value, history, self.ran)
        if kind == "good" or is_staged and kind != "secret":
            self.assertEqual(result.code, 0, (self.ran, result))
            self.assertIn(MARK, self.published(bad))
        else:
            self.assertIn(result.code, (4,) if kind == "secret" else (2, 6), (self.ran, result))
            self.assertEqual(path.read_bytes(), before)
            self.assertIn("Theirs", self.published(bad))
            self.assertEqual(self.cmd("sync", "--keep", "remote", f"Handoffs/{bad}").code, 0)
            self.assertIn("Theirs", path.read_text(encoding="utf-8"))
        self.assertEqual(self.cmd("sync").code, 0, self.ran)
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")


class ValidatorTests(unittest.TestCase):
    def test_no_message_shows_a_value(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        vault = make_vault(Path(temporary.name).resolve() / "vault")
        shutil.copytree(REPOSITORY / "schemas", vault / "schemas", dirs_exist_ok=True)
        clean = InputCase.first_text(None, "work-items/bad.md")
        for (kind, name), change in INPUTS.items():
            for place in ("bad", SECRET):
                with self.subTest(kind=kind, name=name, place=place[:3]):
                    text = clean.replace(*change, 1).encode("utf-8", "surrogateescape")
                    path = vault / f"Handoffs/work-items/{place}.md"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(text)
                    output = io.StringIO()
                    with mock.patch.object(validate_vault, "ROOT", vault), \
                            contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                        found = validate_vault.handoff_errors(), validate_vault.work_item_warnings()
                    shown = f"{found}{output.getvalue()}"
                    for value in VALUES:
                        self.assertNotIn(value, shown)
                    if place == "bad" and kind in ("suspicious", "wrong"):
                        self.assertTrue(found[0], text)
                    if place == "bad" and kind == "good":
                        self.assertEqual(found[0], [])
                    path.unlink()


class CommandLineTests(TableCase):
    """The same values as an option of a command."""

    def test_no_option_takes_a_bad_value(self) -> None:
        self.ran = []
        item = Path(self.shared_item("bad")).stem
        address = f"{ADDRESS}?token={SHORT}"
        for value, codes in ((SECRET, (4,)), (MAIL, (4,)), (address, (2,)),
                             (f"{ADDRESS};jsessionid={SHORT}", (2,))):
            for option in ("--title", "--summary", "--assignee", "--blocked-by", "--result",
                           "--tracker", "--link", "--component", "--product", "--status"):
                for words in (("work", "set", item), (
                        "work", "add", *(() if option == "--title" else ("--title", "T")),
                        *(() if option == "--product" else ("--product", "shop")))):
                    with self.subTest(value=value[:9], option=option, command=words[1]):
                        before = self.snapshot(self.handoffs / "work-items")
                        result = self.cmd(*words, option, value)
                        self.assertIn(result.code, codes, result)
                        self.assertEqual(self.snapshot(self.handoffs / "work-items"), before)
            for words in (("work", "set", value), ("work", "list", "--status", value),
                          ("sync", "--keep", "mine", f"Handoffs/work-items/{value}.md")):
                self.assertNotEqual(self.cmd(*words).code, 0)
        self.assertEqual(self.cmd("work", "add", "--title", "T", "--product", "shop", "--tracker",
                                  SAFE_ADDRESS, "--summary", f"See {SAFE_ADDRESS}").code, 0)
        self.assertIn("selectedIssue=SHOP-4", self.cmd("work", "list").out)


class FileNameTests(TableCase):
    """The name of the file is a secret. The `id` must equal it, so the text has it too."""

    def test_each_command(self) -> None:
        for auto_push in (True, False):
            for value in (SECRET, MAIL):
                with self.subTest(auto_push=auto_push, value=value[:3]):
                    self.doCleanups()
                    self.setUp()
                    self.ran = []
                    self.other_item = self.shared_item("other")
                    text = (self.handoffs / self.other_item).read_text(encoding="utf-8")
                    write(self.handoffs, f"work-items/{value}.md", text.replace(
                        Path(self.other_item).stem, value))
                    if not auto_push:
                        self.configure("auto_push = true", "auto_push = false")
                    for words in (*READERS, *self.writers(value).values()):
                        self.cmd(*words)
                    git(self.handoffs, "add", "--all")
                    git(self.handoffs, "commit", "--quiet", "--message", "by hand")
                    self.cmd("work", "set", value, "--status", "to-do")  # It changes nothing.
                    self.assertEqual(self.cmd("sync").code, 4, self.ran)
                    self.assertNotIn(value, git(self.remote, "log", "-p", "--name-only", "handoffs"))


class PrintTests(unittest.TestCase):
    def test_each_message_goes_through_the_gate(self) -> None:
        """A message can hold a value of a record. Only a fixed text needs no gate."""
        items = ("item.line()", "item.shown()", "handoff._report(", "{count} work item(s)")
        for name in ("loreloom", "sync", "publish", "handoff", "recall", "work_items"):
            tree = ast.parse((REPOSITORY / f"scripts/{name}.py").read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "print"):
                    continue
                text = ast.unparse(node)
                # In the files of this phase, each output counts. An item hides its own values.
                is_message = "sys.stderr" in text or "problem" in text or "error" in text or (
                    name in ("sync", "work_items") and not any(one in text for one in items))
                is_fixed = isinstance(node.args[0], ast.Constant) or "DATA_NOTE" in text
                with self.subTest(name=name, line=node.lineno):
                    self.assertTrue(not is_message or is_fixed or "printable(" in text, text)

    def test_the_gate(self) -> None:
        for text, shown in (
            (f"error: {SECRET} is wrong\nand good", "error: [已遮罩] is wrong\nand good"),
            (f"see {ADDRESS}?token={SHORT} now", "see [已遮罩] now"),
            (f"參考{ADDRESS}?token={SHORT} 。", "[已遮罩] 。"), (f"_{SAFE_ADDRESS}_", f"_{SAFE_ADDRESS}_"),
            (f"see {SAFE_ADDRESS}", f"see {SAFE_ADDRESS}"), ("call 0912 345 678", "[已遮罩]"),
            ("run `loreloom sync` for /tmp/20261228T090000Z-a-00000001.md", None), ("", ""),
        ):
            self.assertEqual(records.printable(text), text if shown is None else shown)


class FreeAddressTests(TableCase):
    """An address is free after each way to take it from an item."""

    def test_each_way(self) -> None:
        tracker = f"tracker: {ADDRESS}\n"
        for auto_push in (True, False):
            for is_shared in (True, False):
                for way in ("edit", "command", "delete", "edit after a command"):
                    with self.subTest(auto_push=auto_push, is_shared=is_shared, way=way):
                        self.doCleanups()
                        self.setUp()
                        self.ran = []
                        if not auto_push:
                            self.configure("auto_push = true", "auto_push = false")
                        if is_shared:
                            name = self.item("one", tracker=ADDRESS)
                            git(self.handoffs, "add", name)
                            git(self.handoffs, "commit", "--quiet", "--message", "by hand")
                            self.cmd("sync")
                        else:
                            result = self.cmd("work", "add", "--title", "one", "--product", "shop",
                                              "--tracker", ADDRESS)
                            name = Path(result.out.splitlines()[0]).relative_to(self.handoffs).as_posix()
                        path = self.handoffs / name
                        if way == "edit after a command":
                            self.cmd("work", "set", path.stem, "--summary", "S")
                        if way == "command":
                            self.cmd("work", "set", path.stem, "--tracker", "")
                        elif way == "delete":
                            path.unlink()
                            if auto_push:  # A deletion is only for everybody after a commit.
                                git(self.handoffs, "rm", "--quiet", "--cached", name)
                                git(self.handoffs, "commit", "--quiet", "--message", "delete")
                        else:
                            text = path.read_text(encoding="utf-8")
                            path.write_text(re.sub("tracker:.*\n", "", text), encoding="utf-8")
                            self.assertNotEqual(path.read_text(encoding="utf-8"), text, tracker)
                        self.cmd("sync")
                        result = self.cmd("work", "add", "--title", "two", "--product", "shop",
                                          "--tracker", ADDRESS)
                        self.assertEqual(result.code, 0, (self.ran, result))


@unittest.skipIf(os.name == "nt", "makes links")
class LinkTests(TableCase):
    """No command reads a file behind a link. The time of the last read shows it."""

    def was_read(self, path: Path) -> bool:
        return path.stat().st_atime_ns != 0

    def forget(self, path: Path) -> None:
        os.utime(path, ns=(0, path.stat().st_mtime_ns))

    def test_no_command_reads_it(self) -> None:
        probe = write(self.root, "probe", "x")
        self.forget(probe)
        probe.read_bytes()
        if not self.was_read(probe):
            self.skipTest("this file system keeps no time of the last read")
        for auto_push in (True, False):
            for place in ("work-items/{}", "work-items/new.md", "work-items", ""):
                with self.subTest(auto_push=auto_push, place=place):
                    self.doCleanups()
                    self.setUp()
                    self.check_link(place, auto_push)

    def check_link(self, place: str, auto_push: bool) -> None:
        self.ran = []
        name, self.other_item = self.shared_item("bad"), self.shared_item("other")
        place = place.format(Path(name).name)
        if not auto_push:
            self.configure("auto_push = true", "auto_push = false")
        other = self.root / "away" / "Handoffs"
        theirs = [write(other, one, (self.handoffs / name).read_text().replace(
            "title: bad", f"title: Private\ntracker: {ADDRESS}"))
            for one in (name, "work-items/new.md", self.other_item)]
        own = self.handoffs / place
        kept = self.root / "kept"
        if own.is_dir():
            own.rename(kept)
        else:
            own.unlink(missing_ok=True)
        own.symlink_to(other / place)
        before = [path.read_bytes() for path in theirs]
        keep = [("sync", "--keep", side, f"Handoffs/{name}") for side in ("mine", "remote")]
        add = ("work", "add", "--title", "T", "--product", "shop", "--tracker", ADDRESS)
        for words in (*READERS, *self.writers(Path(name).stem).values(), add, ("sync",), *keep,
                      ("handoff", "start-run", "--bot", "demo-bot", "--run-id", "r2"), ("sync",)):
            for path in theirs:
                self.forget(path)
            result = self.cmd(*words)
            self.assertNotIn("Private", result.out + result.err, self.ran)
            if words == ("sync",) and place:
                self.assertIn("is a link" if auto_push or place == "work-items" else "is not a record",
                              result.out, self.ran)
                self.assertEqual(result.code, 2, self.ran)
            for path in theirs:
                self.assertFalse(self.was_read(path), (path.name, self.ran))
        self.assertEqual([path.read_bytes() for path in theirs], before)
        self.assertEqual(len(list(other.rglob("*.md"))), len(theirs))
        self.assertNotIn("Private", git(self.remote, "log", "-p", "handoffs"))


del CardCase  # Its own tests run in tests/test_sync.py.

if __name__ == "__main__":
    unittest.main()
