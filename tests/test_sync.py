"""A person resolves a held handoff with one command."""

from __future__ import annotations

import contextlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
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


class CardCase(SyncCase):
    """Two computers with work items. A person moves cards in Obsidian on the first one."""

    ITEM = "work-items/20261228T090000Z-{}-{:08x}.md"

    def setUp(self) -> None:
        super().setUp()
        self.configure("[tool.loreloom.handoffs]\n", (
            "[tool.loreloom.products.shop]\n[tool.loreloom.handoffs]\n"))
        self.second = self.other.parent
        shutil.copy(self.vault / "pyproject.toml", self.second / "pyproject.toml")
        self.count = 0

    def item(self, title: str = "card", folder: Path | None = None, **fields: str) -> str:
        """Write a new item as a person does it, and return its name."""
        self.count += 1
        name = self.ITEM.format(title.lower(), self.count)
        values = {
            "type": "work-item", "id": Path(name).stem, "title": title, "status": "to-do",
            "product": "shop", "created": "2026-12-28T09:00:00Z",
            "updated": "2026-12-28T09:00:00Z"} | fields
        text = "".join(f"{key}: {value}\n" for key, value in values.items())
        write(folder or self.handoffs, name, f"---\n{text}---\n\n# {title}\n")
        return name

    def shared_item(self, title: str = "card", **fields: str) -> str:
        name = self.item(title, **fields)
        self.sync()
        return name

    def move(self, name: str, *pairs: str, folder: Path | None = None) -> str:
        path = (folder or self.handoffs) / name
        text = path.read_text(encoding="utf-8")
        for old, new in zip(pairs[::2], pairs[1::2], strict=True):
            self.assertIn(old, text)
            text = text.replace(old, new, 1)
        path.write_text(text, encoding="utf-8")
        return text

    def fields(self, name: str, folder: Path | None = None) -> dict:
        found = shared.publish.records.read(((folder or self.handoffs) / name).read_bytes())[0]
        return shared.publish.records.normalize_yaml_scalars(found)

    def sync_second(self, *arguments: str, code: int = 0) -> str:
        with mock.patch.dict(os.environ, {"LORELOOM_VAULT": str(self.second)}):
            before, self.vault = self.vault, self.second
            try:
                return self.sync(*arguments, code=code)
            finally:
                self.vault = before

    def on_branch(self) -> list[str]:
        return git(self.remote, "ls-tree", "-r", "--name-only", "handoffs").splitlines()

    def later(self, hours: int = 1) -> str:
        self.now += shared.timedelta(hours=hours)
        return self.now.strftime("%Y-%m-%dT%H:%M:%S+00:00")


class CardTests(CardCase):
    def test_a_card_reaches_the_second_computer(self) -> None:
        name = self.shared_item()
        self.sync_second()
        self.assertEqual(self.fields(name, self.other)["status"], "to-do")
        now = self.later()
        self.move(name, "status: to-do", "status: in-progress")
        text = self.sync()
        self.assertEqual(self.fields(name)["updated"], now)
        self.assertEqual(self.published(name), (self.handoffs / name).read_text())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assertIn("- shop: 0 to-do, 1 in-progress, 0 blocked, 0 done", text)
        self.assertIn("0 not published, 0 invalid, 0 held", text)
        self.sync_second()
        self.assertEqual((self.other / name).read_text(), self.published(name))

    def test_cards_on_two_computers_are_joined(self) -> None:
        one, two = self.item("one"), self.item("two")
        self.sync()
        self.sync_second()
        self.move(one, "status: to-do", "status: in-progress")
        self.move(two, "status: to-do", "status: in-progress", folder=self.other)
        self.sync()
        self.sync_second()
        self.sync()
        for folder in (self.handoffs, self.other):
            self.assertEqual({self.fields(name, folder)["status"] for name in (one, two)},
                             {"in-progress"})

    def test_done_gets_one_date_and_loses_it(self) -> None:
        name = self.shared_item()
        first = self.later()
        self.move(name, "status: to-do", "status: done\nresult: It works.")
        self.sync()
        self.assertEqual(self.fields(name)["completed"], first)
        self.later()
        self.move(name, "It works.", "It works well.")
        self.sync()
        self.assertEqual(self.fields(name)["completed"], first)
        self.move(name, "status: done", "status: in-progress")
        self.sync()
        self.assertNotIn("completed", self.fields(name))

    def test_a_wrong_edit_after_an_own_change_that_waits(self) -> None:
        """Sync names the item once, with the real reason, and exit code 2."""
        def stage_older(name: str) -> None:
            git(self.handoffs, "add", name)
            self.move(name, "# card", "# card\n\nMore")

        for reason, spoil, correct in (
            ("blocked_by", lambda name: self.move(name, "status: to-do", "status: blocked"),
             lambda name: self.move(name, "status: blocked", "status: blocked\nblocked_by: x")),
            ("deleted here only", lambda name: (self.handoffs / name).unlink(), None),
            ("another one that is staged", stage_older, lambda name: git(self.handoffs, "add", name)),
        ):
            with self.subTest(reason=reason):
                self.doCleanups()
                self.setUp()
                name = self.shared_item()
                self.move(name, "title:", "assignee: noor\ntitle:")
                self.later()
                with mock.patch.object(
                        shared.loreloom, "main", self.as_work(shared.loreloom.main)):
                    result = self.run_tool("set", Path(name).stem, "--summary", "S", cwd=self.vault)
                self.assertEqual(result.code, 5, result)
                spoil(name)
                text = self.sync(code=2)
                self.assertEqual(text.count(f"problem: {name}"), 1, text)
                self.assertIn(reason, text)
                self.assertNotIn("noor", self.published(name))
                if correct:
                    correct(name)
                    self.sync()
                    self.assertIn("assignee: noor", self.published(name))
                    self.assertIn('summary: "S"', self.published(name))

    def test_a_renamed_card(self) -> None:
        name, good = self.shared_item(), self.item("good")
        path = self.handoffs / name
        path.rename(path.with_name("Login page.md"))
        text = self.sync(code=2)
        self.assertEqual(text.count("problem: "), 1, text)
        self.assertIn(f"Login page.md is {name} with a new file name", text)
        self.assertIn(good, self.on_branch())
        self.assertNotIn("work-items/Login page.md", self.on_branch())
        path.with_name("Login page.md").rename(path)
        self.sync()

    def test_a_card_from_the_template(self) -> None:
        template = Path(shared.__file__).resolve().parents[1] / "Templates/Work item.md"
        text = template.read_text(encoding="utf-8").replace("{{title}}", "Login page")
        path = write(self.handoffs, "work-items/Login page.md", text)
        self.assertIn("product: ", self.sync(code=2))
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        path.write_text(text.replace('product: ""', "product: shop"), encoding="utf-8")
        now = self.later()
        self.sync()
        fields = self.fields("work-items/Login page.md")
        self.assertEqual((fields["created"], fields["updated"]), (now, now))
        path.write_text(re.sub("created:.*\n", "", path.read_text()), encoding="utf-8")
        self.later()
        self.sync()  # A known item gets its time back.
        self.assertEqual(self.fields("work-items/Login page.md")["created"], now)

    # What the button New of a column writes, in Obsidian 1.15.1.
    NEW = ("---\ntitle:\nproduct:\ncomponent:\nassignee:\ntracker:\nupdated:\n"
           "status: in-progress\n---\n")

    def test_a_card_from_the_button_of_a_column(self) -> None:
        path = write(self.handoffs, "work-items/Login page.md", self.NEW)
        self.assertIn("product: ", self.sync(code=2))
        self.assertEqual(path.read_text(encoding="utf-8"), self.NEW)
        path.write_text(self.NEW.replace("product:", "product: shop"), encoding="utf-8")
        self.sync()
        fields = self.fields("work-items/Login page.md")
        self.assertEqual(
            [fields[name] for name in ("type", "id", "title", "status", "product")],
            ["work-item", "Login page", "Login page", "in-progress", "shop"])
        self.assertIn("work-items/Login page.md", self.on_branch())
        self.sync_second()
        self.assertEqual(self.fields("work-items/Login page.md", self.other), fields)

    def test_the_title_and_the_type_of_a_person_stay(self) -> None:
        text = self.NEW.replace("product:", "product: shop")
        write(self.handoffs, "work-items/login.md", text.replace("title:", "title: Page one"))
        self.sync()
        self.assertEqual(self.fields("work-items/login.md")["title"], "Page one")
        note = write(self.handoffs, "work-items/note.md", text.replace("title:", "type: note\ntitle:"))
        self.assertIn("type: ", self.sync(code=2))
        self.assertIn("type: note", note.read_text(encoding="utf-8"))

    def test_a_known_card_does_not_lose_its_title_silently(self) -> None:
        name = self.shared_item()
        self.move(name, "title: card", "title:")
        self.assertIn("title: ", self.sync(code=2))

    def test_a_card_without_an_own_name_waits(self) -> None:
        """Else two people publish `Untitled`, and the second one is a conflict."""
        good = self.item("good")
        for name in ("Untitled", "Untitled 2", "未命名", "無題のファイル 1"):
            with self.subTest(name=name):
                path = write(self.handoffs, f"work-items/{name}.md",
                             self.NEW.replace("product:", "product: shop"))
                self.assertIn("own name", self.sync(code=2))
                self.assertNotIn(name, git(self.remote, "-c", "core.quotePath=false", "log",
                                           "--name-only", "handoffs"))
                path.rename(path.with_name(f"Work {name}.md"))
                self.sync()
        self.assertIn(good, self.on_branch())

    def test_two_cards_from_the_template_with_one_name(self) -> None:
        template = Path(shared.__file__).resolve().parents[1] / "Templates/Work item.md"
        name = "work-items/Release notes.md"
        text = template.read_text(encoding="utf-8").replace("{{title}}", "Release notes").replace(
            'product: ""', "product: shop")
        write(self.other, name, text.replace("What the work must", "Theirs. What the work must"))
        theirs = self.later()
        self.sync_second()
        self.later()
        write(self.handoffs, name, text.replace("What the work must", "Mine. What the work must"))
        self.sync(code=6)
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("Mine.", self.published(name))
        self.assertEqual(self.fields(name)["created"], theirs)
        self.assertEqual(self.held(), [])

    def test_the_remote_version_of_a_card_that_is_not_held(self) -> None:
        for new in ("status: in-progress", "status: wrong", f"summary: {SECRET}\nstatus: to-do"):
            with self.subTest(new=new[:12]):
                self.doCleanups()
                self.setUp()
                name = self.shared_item()
                before = (self.handoffs / name).read_bytes()
                self.move(name, "status: to-do", new)
                self.sync("--keep", "remote", f"Handoffs/{name}")
                self.assertEqual((self.handoffs / name).read_bytes(), before)

    def test_a_card_that_breaks_the_reader_stops_only_itself(self) -> None:
        bad, good = self.shared_item("bad"), self.shared_item("good")
        for value in ("!!timestamp abc", "&a [*a]", "[" * 4000, "[" * 900 + "]" * 900):
            with self.subTest(value=value[:9]):
                before = self.move(bad, "title:", f"tags: {value}\ntitle:")
                self.later()
                self.move(good, "# good", "# good\n\nMore")
                text = self.sync(code=2)
                self.assertIn(bad, text)
                self.assertEqual((self.handoffs / good).read_text(), self.published(good))
                (self.handoffs / bad).write_text(before.replace(f"tags: {value}\n", ""))

    def test_staged_cards_and_both_forms(self) -> None:
        name = self.shared_item()
        for staged in ("same", "older"):
            text = self.move(name, "title:", "tags: [ui]\ntitle:" if staged == "same" else "title:")
            git(self.handoffs, "add", name)
            if staged == "older":
                self.move(name, "status: to-do", "status: in-progress")
                git(self.handoffs, "add", name)
                (self.handoffs / name).write_text(text, encoding="utf-8")
                before = self.everything()
                self.assertIn("staged", self.sync(code=2))
                self.assertEqual(self.everything()[1:], before[1:])
                continue
            self.sync()
            self.assertEqual(self.published(name), (self.handoffs / name).read_text())
            self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_card_that_misses_a_fact_stays_and_the_others_are_published(self) -> None:
        names = {title: self.item(title) for title in ("done", "blocked", "good", "open", "broken")}
        self.sync()
        now = self.later()
        self.move(names["done"], "status: to-do", "status: done")
        self.move(names["blocked"], "status: to-do", "status: blocked")
        self.move(names["good"], "status: to-do", "status: in-progress")
        self.move(names["open"], "status: to-do", "status: open")
        (self.handoffs / names["broken"]).write_text("no frontmatter\n", encoding="utf-8")
        before = self.snapshot(self.handoffs / "work-items")
        text = self.sync(code=2)
        for title, word in (("done", "result"), ("blocked", "blocked_by"), ("open", "status"),
                            ("broken", "frontmatter")):
            (line,) = [line for line in text.splitlines() if names[title] in line]
            self.assertIn(word, line)
        self.assertIn("in-progress", self.published(names["good"]))
        self.assertEqual(self.fields(names["good"])["updated"], now)
        after = self.snapshot(self.handoffs / "work-items")
        for title in ("done", "blocked", "open", "broken"):
            self.assertEqual(after[Path(names[title]).name], before[Path(names[title]).name])
            self.assertIn("status: to-do", self.published(names[title]))
        self.assertIn("4 not published, 4 invalid, 0 held", text)

    def test_a_secret_in_one_card_publishes_nothing(self) -> None:
        good, bad, blocked = self.item("good"), self.item("bad"), self.item("blocked")
        self.sync()
        remote = git(self.remote, "rev-parse", "handoffs")
        self.push_from_other("projects/notes/new.md", THEIRS)
        remote = git(self.remote, "rev-parse", "handoffs")
        self.move(good, "status: to-do", "status: in-progress")
        self.move(blocked, "status: to-do", "status: blocked")
        self.move(bad, "title:", f"summary: {SECRET}\ntitle:")
        before = self.everything()
        text = self.sync(code=4)
        self.assertIn("api-key", text)
        self.assertIn(bad, text)
        self.assertIn("blocked_by", text)
        self.assertEqual(self.everything(), before)
        self.assertEqual(git(self.remote, "rev-parse", "handoffs"), remote)
        # Another command does not publish the cards, and they do not stop it.
        self.later()
        result = self.write_session("Second")
        self.assertEqual(result.code, 0, result)
        for name in (good, bad, blocked):
            self.assertIn("status: to-do", self.published(name))
        self.move(bad, f"summary: {SECRET}\n", "")
        self.sync(code=2)
        self.assertIn("in-progress", self.published(good))

    def test_personal_data_has_no_exception(self) -> None:
        name = self.shared_item()
        self.move(name, "title:", "allowed_patterns: [email]\nassignee: demo@example.invalid\ntitle:")
        text = self.sync(code=4)
        self.assertIn("email", text)
        self.assertNotIn("demo@", text)

    def test_a_problem_in_a_commit_or_a_waiting_record_writes_no_card(self) -> None:
        name = self.shared_item()
        self.move(name, "status: to-do", "status: in-progress")
        self.commit_by_hand("projects/notes/leak.md", handoff("X", owner="notes", body=SECRET))
        before = (self.handoffs / name).read_bytes()
        self.later()
        self.sync(code=4)
        self.assertEqual((self.handoffs / name).read_bytes(), before)

    def test_a_waiting_record_with_a_problem_writes_no_card(self) -> None:
        name = self.shared_item()
        self.move(name, "status: to-do", "status: in-progress")
        before = (self.handoffs / name).read_bytes()
        self.later()
        problem = shared.results.Problem("B4", "a waiting record holds a secret")
        with mock.patch.object(shared.publish.Engine, "check", lambda *_words, **_more: [problem]):
            self.sync(code=4)
        self.assertEqual((self.handoffs / name).read_bytes(), before)

    def test_an_offline_sync_keeps_the_cards(self) -> None:
        name = self.shared_item()
        self.move(name, "status: to-do", "status: in-progress")
        before = (self.handoffs / name).read_bytes()
        with self.cause("B8"):
            self.assertIn("1 not published", self.sync(code=6))
        self.assertEqual((self.handoffs / name).read_bytes(), before)
        count = len(git(self.remote, "log", "--format=%H", "handoffs").splitlines())
        self.sync()
        self.sync()
        self.assertEqual(
            len(git(self.remote, "log", "--format=%H", "handoffs").splitlines()), count + 1)

    def test_an_edit_and_a_change_of_a_command_are_published_together(self) -> None:
        name = self.shared_item()
        self.move(name, "title:", "assignee: ada\ntitle:")
        with mock.patch.object(shared.loreloom, "main", self.as_work(shared.loreloom.main)):
            result = self.run_tool("set", f"Handoffs/{name}", "--status", "in-progress", cwd=self.vault)
        self.assertEqual(result.code, 5, result)
        self.assertNotIn("in-progress", self.published(name))
        self.sync()
        text = self.published(name)
        self.assertIn("ada", text)
        self.assertIn("in-progress", text)

    @staticmethod
    def as_work(real):
        return lambda words: real(["work", *words[1:]])

    def test_files_that_sync_does_not_publish_stay(self) -> None:
        gone, kept = self.item("gone"), self.item("kept")
        self.sync()
        (self.handoffs / gone).unlink()
        write(self.handoffs, "work-items/photo.png", "x")
        write(self.handoffs, "work-items/shop/1.md", "x")
        self.move(kept, "status: to-do", "status: in-progress")
        text = self.sync(code=2)
        for name, word in ((gone, "deleted"), ("photo.png", "not a record"),
                           ("work-items/shop/1.md", "not a record")):
            (line,) = [line for line in text.splitlines() if name in line]
            self.assertIn(word, line)
        self.assertIn("in-progress", self.published(kept))
        self.assertIn(gone, self.on_branch())
        self.assertEqual(self.held(), [])

    def test_a_work_vault_needs_the_label_of_the_person(self) -> None:
        name = self.shared_item(updated_by="mei")
        self.configure("[tool.loreloom]\n", '[tool.loreloom]\nkind = "work"\nreviewers = ["mei"]\n')
        self.configure('"Demo-App", "notes"', '"git.example.com/me/notes"')
        self.move(name, "status: to-do", "status: in-progress")
        before = (self.handoffs / name).read_bytes()
        self.assertIn("vaults person", self.sync(code=2))
        self.assertEqual((self.handoffs / name).read_bytes(), before)
        write(Path(os.environ["LORELOOM_CONFIG_DIR"]), "config.toml", 'person = "noor"\n')
        self.sync()
        self.assertEqual(self.fields(name)["updated_by"], "noor")

    def test_a_save_during_the_sync_is_kept(self) -> None:
        name = self.shared_item()
        self.move(name, "status: to-do", "status: in-progress")
        path, real = self.handoffs / name, os.rename

        def rename(source, target, **options):
            if Path(source) == path:
                path.write_text("saved in Obsidian\n", encoding="utf-8")
            real(source, target, **options)

        with mock.patch.object(os, "rename", rename):
            self.assertIn("changed", self.sync(code=2))
        self.assertEqual(path.read_text(), "saved in Obsidian\n")
        self.assertIn("status: to-do", self.published(name))


class CardConflictTests(CardCase):
    """The same item changed on both computers."""

    def conflict(self, mine: str = "status: in-progress", theirs: str = "status: to-do\nassignee: ada") -> str:
        """Change one item on both computers. The second one is published first."""
        name = self.shared_item()
        self.sync_second()
        self.later()
        self.move(name, "status: to-do", theirs, folder=self.other)
        self.sync_second()
        self.move(name, "status: to-do", mine)
        return name

    def test_a_change_of_both_holds_only_that_item(self) -> None:
        for mine, theirs in (("status: in-progress", "status: blocked\nblocked_by: x"),
                             ("status: in-progress", "status: to-do\nassignee: ada")):
            with self.subTest(theirs=theirs):
                self.doCleanups()
                self.setUp()
                name = self.conflict(mine, theirs)
                other = self.item("other")
                before = (self.handoffs / name).read_bytes()
                text = self.sync(code=6)
                for part in (f"Handoffs/{name}", f"git -C Handoffs show HEAD:{name}",
                             f"loreloom sync --keep mine Handoffs/{name}",
                             f"loreloom sync --keep remote Handoffs/{name}"):
                    self.assertIn(part, text)
                self.assertEqual((self.handoffs / name).read_bytes(), before)
                self.assertEqual(self.held(), [name])
                self.assertIn(other, self.on_branch())
                self.assertIn(theirs.split()[-1], git(self.handoffs, "show", f"HEAD:{name}"))
                self.assertIn("0 not published, 0 invalid, 1 held", text)
                self.sync(code=6)

    def test_equal_changes_are_no_conflict(self) -> None:
        name = self.shared_item()
        self.sync_second()
        for folder in (self.handoffs, self.other):
            self.move(name, "status: to-do", "status: in-progress", folder=folder)
        self.sync_second()
        self.sync()
        self.assertEqual((self.handoffs / name).read_text(), self.published(name))

    def test_keep_mine_publishes_the_file_of_the_person(self) -> None:
        name = self.conflict()
        self.sync(code=6)
        # The person joins both versions first.
        self.move(name, "status: in-progress", "status: in-progress\nassignee: ada")
        now = self.later()
        self.sync("--keep", "mine", f"Handoffs/{name}")
        fields = self.fields(name)
        self.assertEqual((fields["status"], fields["assignee"], fields["updated"]),
                         ("in-progress", "ada", now))
        self.assert_settled((self.handoffs / name).read_text(), name)
        self.sync_second()
        self.assertEqual((self.other / name).read_text(), self.published(name))

    def test_keep_mine_with_an_older_staged_version(self) -> None:
        name = self.conflict()
        git(self.handoffs, "add", name)
        self.move(name, "status: in-progress", "status: blocked\nblocked_by: x")
        self.sync(code=6)
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("status: blocked", self.published(name))
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_keep_remote_drops_the_file_here(self) -> None:
        name = self.conflict()
        self.sync(code=6)
        mine = (self.handoffs / name).read_text()
        self.sync("--keep", "remote", f"Handoffs/{name}")
        self.assertEqual(self.fields(name)["assignee"], "ada")
        self.assert_settled(self.published(name), name)
        self.assertIn(mine, self.moved())
        self.sync()
        self.assertNotIn("in-progress", git(self.remote, "log", "-p", "handoffs"))

    def test_a_wrong_file_cannot_be_kept(self) -> None:
        name = self.conflict("status: done")
        self.sync(code=6)
        text = self.sync("--keep", "mine", f"Handoffs/{name}", code=6)
        self.assertIn("result", text)
        self.assertEqual(self.held(), [name])
        self.move(name, "status: done", "status: done\nresult: It works.")
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("It works.", self.published(name))

    def test_a_deletion_against_a_change(self) -> None:
        name = self.conflict()
        (self.handoffs / name).unlink()
        self.assertIn(name, self.sync(code=6))
        self.assertIn("deleted", self.sync("--keep", "mine", f"Handoffs/{name}", code=2))
        self.assertIn(name, self.on_branch())
        self.sync("--keep", "remote", f"Handoffs/{name}")
        self.assertEqual((self.handoffs / name).read_text(), self.published(name))

    def test_a_change_against_a_deletion(self) -> None:
        name = self.shared_item()
        git(self.other, "fetch", "--quiet", str(self.remote), "handoffs")
        git(self.other, "reset", "--quiet", "--hard", "FETCH_HEAD")
        git(self.other, "rm", "--quiet", name)
        git(self.other, "commit", "--quiet", "--message", "delete")
        git(self.other, "push", "--quiet", str(self.remote), "handoffs")
        self.move(name, "status: to-do", "status: in-progress")
        self.assertIn(name, self.sync(code=6))
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("in-progress", self.published(name))

    def test_a_refused_decision_is_not_published_later(self) -> None:
        self.test_a_second_change_during_the_decision_is_held_again(takes_theirs=True)

    def test_a_second_change_during_the_decision_is_held_again(self, takes_theirs=False) -> None:
        name = self.conflict()
        self.sync(code=6)
        self.sync_second()
        self.move(name, "assignee: ada", "assignee: eve", folder=self.other)
        self.sync_second()
        git(self.handoffs, "add", name)
        staged = git(self.handoffs, "ls-files", "--stage", name)
        self.move(name, "# card", "# card\n\nMore")
        before = (self.handoffs / name).read_bytes()
        self.sync("--keep", "mine", f"Handoffs/{name}", code=6)
        self.assertEqual(self.held(), [name])
        self.assertEqual((self.handoffs / name).read_bytes(), before)
        self.assertEqual(git(self.handoffs, "ls-files", "--stage", name), staged)
        state = json.loads((self.vault / ".git/loreloom/state.json").read_text())
        self.assertNotIn(name, state["saved"])
        if takes_theirs:
            git(self.handoffs, "restore", "--source=HEAD", "--staged", "--worktree", name)
            self.write_session("Another")
            self.assertIn("eve", self.published(name))
            self.assertNotIn("in-progress", self.published(name))
            return
        self.assertIn("eve", self.published(name))
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("in-progress", self.published(name))

    def test_an_edit_that_is_no_conflict_needs_no_decision(self) -> None:
        name = self.shared_item()
        self.move(name, "status: to-do", "status: in-progress")
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("in-progress", self.published(name))
        self.assertIn("does not wait", self.sync("--keep", "mine", f"Handoffs/{name}", code=2))

    def test_an_item_after_a_lost_state(self) -> None:
        name = self.shared_item()
        self.move(name, "status: to-do", "status: in-progress")
        (self.vault / ".git/loreloom/state.json").write_text("{", encoding="utf-8")
        self.assertIn("lost state", self.sync(code=6))
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("in-progress", self.published(name))


class DuplicateTests(CardCase):
    """Two items with one tracker address."""

    TRACKER = "https://tracker.example.com/browse/SHOP-42"

    def work(self, *arguments: str, code: int = 0) -> shared.Result:
        with mock.patch.object(shared.loreloom, "main", CardTests.as_work(shared.loreloom.main)):
            result = self.run_tool(*arguments, cwd=self.vault)
        self.assertEqual(result.code, code, result)
        return result

    def theirs(self) -> str:
        """Publish an item with the address from the second computer."""
        name = self.item("theirs", folder=self.other, tracker=self.TRACKER)
        self.sync_second()
        return name

    def test_a_card(self) -> None:
        first = self.theirs()
        mine = self.item("mine", tracker=self.TRACKER + "/")
        before = (self.handoffs / mine).read_bytes()
        text = self.sync(code=1)
        self.assertIn(mine, text)
        self.assertIn(first, text)
        self.assertEqual((self.handoffs / mine).read_bytes(), before)
        self.assertNotIn(mine, self.on_branch())
        # The steps of the guide: copy what is necessary, and delete the other file.
        self.work("set", f"Handoffs/{first}", "--summary", "From the other item.")
        (self.handoffs / mine).unlink()
        self.assertIn("0 not published, 0 invalid, 0 held", self.sync())
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
        self.assertEqual([name for name in self.on_branch() if "work-items" in name], [first])

    def test_the_published_item_can_still_change(self) -> None:
        for is_committed in (False, True):
            with self.subTest(is_committed=is_committed):
                self.doCleanups()
                self.setUp()
                first = self.theirs()
                self.sync()
                mine = self.item("mine", tracker=self.TRACKER)
                if is_committed:
                    git(self.handoffs, "add", mine)
                    git(self.handoffs, "commit", "--quiet", "--message", "by hand")
                self.move(first, "status: to-do", "status: in-progress")
                self.sync(code=1)
                self.assertIn("in-progress", self.published(first))
                self.assertNotIn(mine, self.on_branch())

    def test_a_deleted_item_gives_its_address_free(self) -> None:
        first = self.shared_item("one", tracker=self.TRACKER)
        git(self.handoffs, "rm", "--quiet", first)
        git(self.handoffs, "commit", "--quiet", "--message", "delete")
        second = self.item("two", tracker=self.TRACKER)
        self.sync()
        self.assertEqual([name for name in self.on_branch() if "work-items" in name], [second])

    def test_a_card_gets_another_address(self) -> None:
        self.theirs()
        mine = self.item("mine", tracker=self.TRACKER)
        self.sync(code=1)
        self.move(mine, "SHOP-42", "SHOP-43")
        self.sync()
        self.assertIn(mine, self.on_branch())

    def test_two_new_cards_wait_both(self) -> None:
        one, two = (self.item(title, tracker=self.TRACKER) for title in ("one", "two"))
        good = self.item("good")
        text = self.sync(code=1)
        for name in (one, two):
            self.assertIn(f"problem: {name}", text)
            self.assertNotIn(name, self.on_branch())
        self.assertIn(good, self.on_branch())

    def test_a_waiting_record(self) -> None:
        for is_offline in (True, False):
            with self.subTest(is_offline=is_offline):
                self.doCleanups()
                self.setUp()
                first = self.theirs()
                if is_offline:
                    with self.cause("B8"):
                        result = self.work("add", "--title", "Mine", "--product", "shop",
                                           "--tracker", self.TRACKER, code=6)
                    mine = Path(result.out.splitlines()[0])
                    self.assertIn("held", self.sync(code=1))
                else:  # Both computers create the item at the same time.
                    shared.git(self.remote, "update-ref", "refs/keep", "handoffs")
                    real, ran = shared.publish.network, []

                    def network(settings, command: str, *words: str, **options):
                        if command == "push" and not ran:
                            ran.append(command)
                            self.push_from_other(
                                first.replace("theirs", "later"),
                                (self.other / first).read_text().replace("theirs", "later").replace(
                                    "SHOP-42", "SHOP-50"))
                        return real(settings, command, *words, **options)

                    with mock.patch.object(shared.publish, "network", network):
                        result = self.work(
                            "add", "--title", "Mine", "--product", "shop", "--tracker",
                            self.TRACKER.replace("42", "50"), code=5)
                    self.assertIn("saved, not published", result.err)
                    self.assertIn("later", result.err)
                    mine = Path(result.out.splitlines()[0])
                name = mine.relative_to(self.handoffs).as_posix()
                self.assertNotIn(name, self.on_branch())
                self.assertNotIn(name, git(self.remote, "log", "--name-only", "handoffs"))
                self.assertTrue(mine.is_file())
                self.assertIn(name, self.sync(code=1))
                mine.unlink()
                self.sync()
                self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")
                self.assertEqual(self.held(), [])

    def test_a_duplicate_in_an_older_commit(self) -> None:
        first = self.theirs()
        mine = self.item("mine", tracker=self.TRACKER)
        git(self.handoffs, "add", mine)
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        good = self.item("good")
        text = self.sync(code=1)
        self.assertIn(first, text)
        self.assertIn(mine, text)
        self.assertIn(good, self.on_branch())
        self.assertNotIn(mine, git(self.remote, "log", "--name-only", "handoffs"))
        self.assertTrue((self.handoffs / mine).is_file())
        (self.handoffs / mine).unlink()
        self.sync()
        self.assertEqual(git(self.handoffs, "status", "--porcelain"), "")

    def test_a_held_duplicate_is_kept_with_another_address(self) -> None:
        self.theirs()
        with self.cause("B8"):
            result = self.work("add", "--title", "Mine", "--product", "shop", "--tracker",
                               self.TRACKER, code=6)
        path = Path(result.out.splitlines()[0])
        name = path.relative_to(self.handoffs).as_posix()
        self.sync(code=1)
        self.sync("--keep", "mine", f"Handoffs/{name}", code=1)
        self.move(name, "SHOP-42", "SHOP-43")
        self.sync("--keep", "mine", f"Handoffs/{name}")
        self.assertIn("SHOP-43", self.published(name))

    def test_an_address_that_moves_to_another_item_in_one_publication(self) -> None:
        first = self.shared_item("one", tracker=self.TRACKER)
        second = self.item("two", tracker=self.TRACKER)
        self.move(first, "SHOP-42", "SHOP-43")
        self.sync()
        self.assertIn("SHOP-43", self.published(first))
        self.assertIn("SHOP-42", self.published(second))

    def on_the_remote(self) -> list[str]:
        """Return each item with the address of this class on the remote."""
        return [name for name in self.on_branch() if name.startswith("work-items/2")
                and "SHOP-42" in self.published(name)]

    def test_an_address_is_free_only_after_the_change_is_published(self) -> None:
        def by_person(first: str) -> None:
            self.move(first, f"tracker: {self.TRACKER}\n", "")

        def by_command(first: str) -> None:  # It waits, because the file has another edit.
            self.move(first, "title:", "assignee: noor\ntitle:")
            self.work("set", Path(first).stem, "--tracker", "", code=5)

        def in_a_commit(first: str) -> None:  # The conflict is new for the next command.
            self.sync_second()
            self.move(first, "status: to-do", "status: in-progress", folder=self.other)
            self.sync_second()
            by_person(first)
            git(self.handoffs, "add", first)
            git(self.handoffs, "commit", "--quiet", "--message", "by hand")

        def held(first: str) -> None:
            in_a_commit(first)
            self.sync(code=6)

        for clear in (by_person, by_command, in_a_commit, held):
            with self.subTest(clear=clear.__name__):
                self.doCleanups()
                self.setUp()
                second = self.shared_item("two")
                first = self.shared_item("one", tracker=self.TRACKER)
                clear(first)
                result = self.work("add", "--title", "Mine", "--product", "shop", "--tracker",
                                   self.TRACKER, code=1)
                self.assertIn("not saved", result.err)
                self.assertIn(Path(first).stem, result.err)
                self.assertEqual(self.on_the_remote(), [first])
                self.later()
                self.work("set", Path(second).stem, "--tracker", self.TRACKER, code=1)
                if clear is in_a_commit:
                    self.sync(code=6)
                self.sync(*(["--keep", "mine", f"Handoffs/{first}"]
                            if clear in (in_a_commit, held) else []))
                self.assertEqual(self.on_the_remote(), [])
                self.work("set", Path(second).stem, "--tracker", self.TRACKER)
                self.assertEqual(self.on_the_remote(), [second])

    def test_an_address_of_the_tool_that_waits_while_the_file_is_older(self) -> None:
        first = self.shared_item("one")
        before = (self.handoffs / first).read_text()
        self.move(first, "title:", "assignee: noor\ntitle:")
        self.work("set", Path(first).stem, "--tracker", self.TRACKER, code=5)
        (self.handoffs / first).write_text(before)  # The person takes back the own edit.
        self.later()
        result = self.work("add", "--title", "Two", "--product", "shop", "--tracker",
                           self.TRACKER, code=1)
        self.assertIn("not saved", result.err)
        self.assertEqual(self.held(), [])
        # The text of the tool waited, so it goes out. The older file is an edit of the person.
        self.assertIn("edit of a person", self.sync(code=2))
        self.assertEqual(self.on_the_remote(), [first])

    def test_an_address_that_names_a_project_is_accepted(self) -> None:
        board = ("https://jira.example.com/secure/RapidBoard.jspa?rapidView=12&projectKey=SHOP"
                 "&selectedIssue=SHOP-4")
        page = "https://wiki.example.com/pages/viewpage.action?spaceKey=SHOP&title=Design+notes"
        result = self.work("add", "--title", "T", "--product", "shop", "--tracker", board,
                           "--link", page)
        name = Path(result.out.splitlines()[0]).relative_to(self.handoffs).as_posix()
        self.assertIn("SHOP-4", self.published(name))
        good, card = self.shared_item("good"), self.shared_item("card")
        self.move(good, "status: to-do", "status: in-progress")
        self.move(card, "title:", f"tracker: {board.replace('SHOP-4', 'SHOP-5')}\ntitle:")
        self.sync()
        self.assertIn("in-progress", self.published(good))
        self.assertIn("SHOP-5", self.published(card))
        # Only the name of the field is harmless. A token as its value is still found.
        result = self.work("add", "--title", "T", "--product", "shop", "--link",
                           f"https://tracker.example.com/1?projectKey={SECRET}", code=4)
        self.assertNotIn(SECRET, result.err)

    def test_an_address_in_a_commit_that_waits(self) -> None:
        with self.cause("B8"):
            result = self.work("add", "--title", "One", "--product", "shop", "--tracker",
                               self.TRACKER, code=6)
        first = Path(result.out.splitlines()[0]).relative_to(self.handoffs).as_posix()
        self.move(first, f'tracker: "{self.TRACKER}"\n', "")
        self.later()
        result = self.work("add", "--title", "Two", "--product", "shop", "--tracker",
                           self.TRACKER, code=1)
        self.assertIn("not saved", result.err)
        self.assertEqual(self.held(), [])

    def test_a_linked_item_is_not_read_with_auto_push(self) -> None:
        own = self.shared_item("own")
        other = write(self.root, "other-vault/Handoffs/work-items/secret.md", (
            self.handoffs / own).read_text().replace(
                "title: own", f"title: Private plan\ntracker: {self.TRACKER}"))
        before = other.read_bytes()
        (self.handoffs / own).unlink()
        (self.handoffs / own).symlink_to(other)
        result = self.work("add", "--title", "New", "--product", "shop", "--tracker", self.TRACKER)
        self.assertNotIn("Private", result.out + result.err)
        self.assertNotIn("Private", git(self.remote, "log", "-p", "handoffs"))
        self.assertTrue((self.handoffs / own).is_symlink())
        self.assertEqual(other.read_bytes(), before)

    def test_two_changes_that_wait_go_out_together(self) -> None:
        for case in ("B8", "B7"):  # They wait in a commit, or without one.
            with self.subTest(case=case):
                self.doCleanups()
                self.setUp()
                first = self.shared_item("one", tracker=self.TRACKER)
                with self.cause(case):
                    self.work("set", Path(first).stem, "--tracker", "", code=6)
                    result = self.work("add", "--title", "Mine", "--product", "shop", "--tracker",
                                       self.TRACKER, code=6)
                self.sync()
                second = Path(result.out.splitlines()[0]).relative_to(self.handoffs).as_posix()
                self.assertEqual(self.on_the_remote(), [second])

    def test_a_wrong_card_in_a_commit_by_hand(self) -> None:
        """The steps of the guide end it."""
        name = self.shared_item()
        self.move(name, "status: to-do", "status: done\nresult: It works.")  # No `completed`.
        git(self.handoffs, "add", name)
        git(self.handoffs, "commit", "--quiet", "--message", "by hand")
        self.assertIn("in a commit that is not pushed is not valid", self.sync(code=5))
        start = git(self.handoffs, "merge-base", "HEAD", "origin/handoffs")
        git(self.handoffs, "reset", "--soft", start)
        git(self.handoffs, "reset", "--quiet")
        self.sync()
        self.assertIn("completed:", self.published(name))

    def test_without_auto_push_only_the_files_count(self) -> None:
        first = self.shared_item("one", tracker=self.TRACKER)
        self.move(first, f"tracker: {self.TRACKER}\n", "")
        self.configure("auto_push = true", "auto_push = false")
        self.work("add", "--title", "Mine", "--product", "shop", "--tracker", self.TRACKER)

    def test_a_card_that_does_not_go_out_keeps_its_address(self) -> None:
        """A chain: the third card needs the address of the second, and that one is wrong."""
        other = self.TRACKER.replace("42", "43")
        one, two = (self.shared_item(title, tracker=address) for title, address in (
            ("one", self.TRACKER), ("two", other)))
        self.move(one, "SHOP-42", "SHOP-44", "status: to-do", "status: blocked")  # No reason.
        self.move(two, "SHOP-43", "SHOP-42")
        three = self.item("three", tracker=other)
        text = self.sync(code=2)
        for name in (one, two, three):
            self.assertIn(f"problem: {name}", text)
        self.assertEqual(self.on_the_remote(), [one])
        self.assertNotIn(three, self.on_branch())
        self.move(one, "status: blocked", "status: to-do")
        self.sync()
        self.assertEqual(self.on_the_remote(), [two])
        self.assertIn(three, self.on_branch())

    def test_the_last_check_before_the_push(self) -> None:
        """A card that changes during sync does not go out, so its address is not free."""
        one = self.shared_item("one", tracker=self.TRACKER)
        self.move(one, "title:", "assignee: noor\ntitle:")
        self.work("set", Path(one).stem, "--tracker", "", code=5)  # It waits.
        two = self.item("two", tracker=self.TRACKER)
        real = shared.publish.Engine.save_card

        def save_card(engine, name: str, text: str, present: bytes) -> bool:
            return name != one and real(engine, name, text, present)

        with mock.patch.object(shared.publish.Engine, "save_card", save_card):
            text = self.sync(code=2)
        self.assertIn("sync again", text)
        self.assertIn(two, text)
        self.assertEqual(self.on_the_remote(), [one])
        self.assertNotIn(two, git(self.remote, "log", "--name-only", "handoffs"))
        self.assertTrue((self.handoffs / two).is_file())
        self.sync(code=1)
        self.sync("--keep", "mine", f"Handoffs/{two}")
        self.assertEqual(self.on_the_remote(), [two])

    def test_a_conflict_and_a_duplicate_in_one_sync(self) -> None:
        held = self.shared_item("held")
        self.sync_second()
        self.move(held, "status: to-do", "status: in-progress", folder=self.other)
        first = self.theirs()
        self.move(held, "status: to-do", "status: blocked\nblocked_by: x")
        mine, good = self.item("mine", tracker=self.TRACKER), self.item("good")
        text = self.sync(code=6)
        for name in (held, first, mine):
            self.assertIn(name, text)
        self.assertIn(good, self.on_branch())

    def test_the_guide_has_the_steps(self) -> None:
        guide = (Path(shared.__file__).resolve().parents[1] / "docs/DASHBOARD.md").read_text(encoding="utf-8")
        for words in ("loreloom sync --keep mine", "loreloom sync --keep remote",
                      "git -C Handoffs show HEAD:", "loreloom work set", "the same tracker address"):
            self.assertIn(words, guide)


class PrivacyTests(CardCase):
    """Each case of NFR-4, through each command that commits."""

    COMMANDS = ("sync", "write", "work add", "work set", "end-run")

    def run_each(self, command: str) -> shared.Result:
        self.later()
        if command == "sync":
            return self.run_command_line("sync")
        if command == "write":
            return self.write_session("Another")
        if command.startswith("work"):
            words = (("add", "--title", "New", "--product", "shop") if command == "work add" else
                     ("set", Path(self.good).stem, "--status", "in-progress"))
            with mock.patch.object(shared.loreloom, "main", CardTests.as_work(shared.loreloom.main)):
                return self.run_tool(*words, cwd=self.vault)
        state = write(self.root, "state.json", json.dumps({
            "summary": "Done.", "processed": [], "pending": [], "failures": [], "carry_over": [],
            "ignored": []}))
        return self.run_tool("end-run", "--bot", "demo-bot", "--run-id", f"r{self.now:%H}",
                             "--state", str(state), cwd=self.vault)

    def each_case(self, prepare, codes: dict[str, int], *words: str, stays: bool = True) -> None:
        for command in self.COMMANDS:
            with self.subTest(command=command):
                self.doCleanups()
                self.setUp()
                self.good, name = self.item("good"), self.shared_item()
                prepare(name)
                path = self.handoffs / name
                before = path.read_bytes() if path.is_file() else None
                staged = git(self.handoffs, "ls-files", "--stage", name)
                result = self.run_each(command)
                shown = result.out + result.err
                self.assertEqual(result.code, codes.get(command, 0), result)
                self.assertNotIn(SECRET, shown)
                self.assertNotIn("word@", shown)
                self.assertNotIn(SECRET, git(self.remote, "log", "-p", "handoffs"))
                self.assertNotIn("word@", git(self.remote, "log", "-p", "handoffs"))
                for word in words if result.code else ():
                    self.assertIn(word, shown)
                if stays:
                    self.assertEqual(path.read_bytes(), before)
                    self.assertEqual(git(self.handoffs, "ls-files", "--stage", name), staged)

    def test_a_secret_in_an_edit_of_a_person(self) -> None:
        for old, new in (("title:", f"summary: {SECRET}\ntitle:"), ("title:", f"note: {SECRET}\ntitle:"),
                         ("# card", f"# card\n\n{SECRET}")):
            for is_staged in (False, True):
                def prepare(name: str, old=old, new=new, is_staged=is_staged) -> None:
                    self.move(name, old, new)
                    if is_staged:
                        git(self.handoffs, "add", name)

                with self.subTest(new=new[:8], is_staged=is_staged):
                    self.each_case(prepare, {"sync": 4}, "api-key", "[已遮罩]", "in line")

    def test_a_secret_in_a_commit_stops_every_command(self) -> None:
        def prepare(name: str) -> None:
            self.move(name, "title:", f"summary: {SECRET}\ntitle:")
            git(self.handoffs, "add", name)
            git(self.handoffs, "commit", "--quiet", "--message", "by hand")

        self.each_case(prepare, {
            "sync": 4, "write": 4, "work add": 4, "work set": 4, "end-run": 5}, "api-key")

    def test_an_address_with_a_password(self) -> None:
        def prepare(name: str) -> None:
            self.move(name, "title:", "tracker: https://mei:word@tracker.example.com/1\ntitle:")

        self.each_case(prepare, {"sync": 4}, "api-key")

        def commit(name: str) -> None:
            prepare(name)
            git(self.handoffs, "add", name)
            git(self.handoffs, "commit", "--quiet", "--message", "by hand")

        self.each_case(commit, dict.fromkeys(self.COMMANDS, 5))

    def test_a_secret_in_a_card_that_is_also_wrong(self) -> None:
        """The secret counts first, so no other card goes out."""
        for pair in (("status: to-do", f"status: blocked\nsummary: {SECRET}"),
                     ("title:", "tracker: https://mei:word@tracker.example.com/1\ntitle:"),
                     ("title: card", f"title: !!python/object:{SECRET} x"),
                     (f"id: {Path(self.ITEM.format('card', 2)).stem}", f"id: {SECRET}")):
            with self.subTest(pair=pair):
                self.doCleanups()
                self.setUp()
                good, bad = self.shared_item("good"), self.shared_item("card")
                self.move(good, "status: to-do", "status: in-progress")
                self.move(bad, *pair)
                text = self.sync(code=4)
                for value in (SECRET, "word@"):
                    self.assertNotIn(value, text)
                self.assertIn("status: to-do", self.published(good))

    def test_a_secret_in_only_one_of_two_versions(self) -> None:
        for is_staged in (True, False):
            with self.subTest(is_staged=is_staged):
                self.doCleanups()
                self.setUp()
                name = self.shared_item()
                first = self.move(name, "title:", f"summary: {SECRET if is_staged else 'x'}\ntitle:")
                git(self.handoffs, "add", name)
                (self.handoffs / name).write_text(
                    first.replace("summary: ", "summary: y" if is_staged else f"note: {SECRET}\nsummary: ")
                    if not is_staged else first.replace(SECRET, "y"), encoding="utf-8")
                self.assertNotIn(SECRET, self.sync(code=4))

    def test_a_secret_in_the_name_of_a_file(self) -> None:
        name = f"work-items/20261228T090000Z-{SECRET}.md"
        write(self.handoffs, name, (self.handoffs / self.shared_item()).read_text())
        self.assertNotIn(SECRET, self.sync(code=2))

    def test_a_wrong_or_a_deleted_card_stops_only_itself(self) -> None:
        self.each_case(
            lambda name: self.move(name, "status: to-do", "status: blocked"), {"sync": 2}, "blocked_by")
        self.each_case(lambda name: (self.handoffs / name).unlink(), {"sync": 2}, "deleted", stays=False)


class RandomWorkTests(CardCase):
    """Random work of two people on the same items. These rules always hold.

    1. No secret is on the remote or in an output, and each item there is valid.
    2. One tracker address belongs to one item on the remote.
    3. An edit of a person is on the remote only after a sync or a commit of that person.
    4. No edit of a person is lost, and a refused command changes no file.
    5. In the end, both computers have the same items, and nothing waits.
    """

    TRACKERS = [f"https://tracker.example.com/{number}" for number in (1, 2)]
    SEEDS = int(os.environ.get("LORELOOM_RANDOM_WORK_SEEDS", "2"))
    FIRST = int(os.environ.get("LORELOOM_RANDOM_WORK_FIRST", "0"))
    ACTIONS = (["edit"] * 5 + ["sync"] * 5 + ["set"] * 4 + ["add"] * 3 + ["card"] * 2 + [
        "handoff", "stage", "delete", "commit", "secret", "offline", "online", "keep", "keep",
        "restore", "restore", "rename"])

    def test_random_work(self) -> None:
        for seed in range(self.FIRST, self.FIRST + self.SEEDS):
            with self.subTest(seed=seed):
                self.doCleanups()
                self.setUp()
                self.work_through(seed)

    def work_through(self, seed: int) -> None:
        self.random, self.number, self.steps = random.Random(seed), 0, []
        self.vaults = {"one": self.vault, "two": self.second}
        self.is_offline = dict.fromkeys(self.vaults, False)
        self.kept: dict[tuple[str, str], str] = {}  # The last edit of a person in each file.
        self.allowed: set[str] = set()
        for _ in range(24):
            place, action = self.random.choice(list(self.vaults)), self.random.choice(self.ACTIONS)
            self.steps.append(f"{action} on {place}")
            getattr(self, f"do_{action}")(place)
            self.check_rules()
        self.settle()

    # --- Steps ---

    def folder(self, place: str) -> Path:
        return self.vaults[place] / "Handoffs"

    def files(self, place: str) -> list[Path]:
        return sorted((self.folder(place) / "work-items").glob("*.md"))

    def pick(self, place: str) -> Path | None:
        files = self.files(place)
        return self.random.choice(files) if files else None

    def git_as_person(self, place: str, *arguments: str) -> str:
        return subprocess.run(["git", "-C", str(self.folder(place)), *arguments],
                              capture_output=True, encoding="utf-8").stdout

    def run_words(self, place: str, *words: str) -> shared.Result:
        """Run one command line on one computer, in this process."""
        real = shared.loreloom.main
        environment = {"LORELOOM_VAULT": str(self.vaults[place])}
        if self.is_offline[place]:
            environment["GIT_SSH_COMMAND"] = "false"
        self.later()
        with mock.patch.dict(os.environ, environment), mock.patch.object(
                shared.loreloom, "main", lambda given: real(given[1:])):
            before = self.snapshot(self.folder(place) / "work-items")
            result = self.run_tool(*words, cwd=self.vaults[place])
        self.steps[-1] += f" {' '.join(words)[:90]} -> {result.code}"
        shown = result.out + result.err
        self.assertNotIn("Traceback", shown, self.steps)
        self.assertNotIn(SECRET, shown, self.steps)
        self.assertIn(result.code, (0, 1, 2, 4, 5, 6), (self.steps, result))
        if "error: not saved" in result.err and words[0] != "sync":
            self.assertEqual(self.snapshot(self.folder(place) / "work-items"), before, self.steps)
        return result

    def do_edit(self, place: str) -> None:
        path = self.pick(place)
        if path is None:
            return
        text, records = path.read_text(encoding="utf-8"), shared.publish.records
        if records.problem_of_change(text):
            return
        self.number += 1
        mark = f"E{self.number}x"
        field = self.random.choice(("assignee", "summary", "status", "tracker", "blocked_by"))
        value = {"status": self.random.choice(("to-do", "in-progress", "blocked", "done", "wrong")),
                 "tracker": self.random.choice([*self.TRACKERS, None])}.get(field, f"by {mark}")
        path.write_text(
            records.change_item(text, {field: value}) + f"\n{mark}\n", encoding="utf-8")
        self.kept[place, path.name] = mark
        self.steps[-1] += f" {path.name[-20:]} {field}={value} {mark}"

    def do_secret(self, place: str) -> None:
        path = self.pick(place)
        if path is not None:
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace(f"{SECRET}\n", "") if SECRET in text else (
                f"{text}{SECRET}\n"), encoding="utf-8")

    def do_card(self, place: str) -> None:
        extra = {"tracker": self.random.choice(self.TRACKERS)} if self.random.random() < 0.5 else {}
        self.item("card", folder=self.folder(place), **extra)

    def do_delete(self, place: str) -> None:
        path = self.pick(place)
        if path is not None:
            self.kept.pop((place, path.name), None)
            path.unlink()

    def do_restore(self, place: str) -> None:
        """A person takes the version of the branch by hand, most often for a held item."""
        held = self.held_items(place)
        path = self.folder(place) / self.random.choice(held) if held else self.pick(place)
        if path is None:
            return
        name = f"work-items/{path.name}"
        is_known = self.git_as_person(place, "ls-tree", "HEAD", "--", name)
        if not is_known:
            return
        mark = self.kept.pop((place, path.name), None)
        if held and mark and mark not in git(self.remote, "log", "-p", "handoffs"):
            self.allowed.discard(mark)  # The person dropped it, and nobody accepted it.
        self.git_as_person(place, "restore", "--source=HEAD", "--staged", "--worktree", "--", name)
        self.steps[-1] += f" {path.name[-20:]} {mark}"

    def do_rename(self, place: str) -> None:
        path = self.pick(place)
        if path is not None:
            self.do_sync(place)
            if path.is_file():
                other = path.with_name(f"Renamed {self.number}.md")
                path.rename(other)
                self.do_sync(place)
                other.rename(path)

    def do_stage(self, place: str) -> None:
        path = self.pick(place)
        if path is not None:
            self.git_as_person(place, "add", "--", f"work-items/{path.name}")

    def do_commit(self, place: str) -> None:
        """A person commits by hand what is staged, but no secret."""
        if SECRET in self.git_as_person(place, "diff", "--cached"):
            return
        self.allow(place, self.git_as_person(place, "diff", "--cached"))
        self.git_as_person(place, "commit", "--quiet", "--message", "by hand")

    def allow(self, place: str, text: str) -> None:
        self.allowed |= set(re.findall(r"E\d+x", text))

    def do_offline(self, place: str) -> None:
        self.is_offline[place] = True

    def do_online(self, place: str) -> None:
        self.is_offline[place] = False

    def do_sync(self, place: str, *words: str) -> shared.Result:
        self.allow(place, "".join(path.read_text(encoding="utf-8") for path in self.files(place)))
        return self.run_words(place, "sync", *words)

    def do_add(self, place: str) -> None:
        tracker = ("--tracker", self.random.choice(self.TRACKERS)) if self.random.random() < 0.6 else ()
        self.run_words(place, "work", "add", "--title", "Item", "--product", "shop", *tracker)

    def do_set(self, place: str) -> None:
        path = self.pick(place)
        if path is None:
            return
        words = self.random.choice((
            ("--status", "in-progress"), ("--status", "done", "--result", "Ready."),
            ("--summary", f"S{self.number}"), ("--assignee", "ada"), ("--tracker", ""),
            ("--tracker", self.TRACKERS[0])))
        self.run_words(place, "work", "set", path.stem, *words)

    def do_handoff(self, place: str) -> None:
        path = self.pick(place)
        if path is not None:
            self.number += 1
            self.run_words(place, "handoff", "write", "session", "--agent", "codex", "--title",
                           f"H{self.number}", "--from", str(self.draft), "--item", path.stem)

    def held_items(self, place: str) -> list[str]:
        path = self.vaults[place] / ".git/loreloom/state.json"
        # There is no state file before the first run of the tool.
        return sorted(json.loads(path.read_text(encoding="utf-8"))["held"]) if path.is_file() else []

    def do_keep(self, place: str) -> None:
        held = self.held_items(place)
        if held:
            name, side = self.random.choice(held), self.random.choice(("mine", "remote"))
            if side == "remote":
                self.kept.pop((place, Path(name).name), None)
            self.do_sync(place, "--keep", side, f"Handoffs/{name}")

    # --- Rules ---

    def check_rules(self) -> None:
        records, trackers = shared.publish.records, {}
        for name in self.on_branch():
            if name.startswith("work-items/") and name.endswith(".md"):
                data = git(self.remote, "show", f"handoffs:{name}")
                self.assertEqual(records.problems(name, data), [], self.steps)
                address = records.tracker_of(data)
                if address:
                    self.assertNotIn(address, trackers, (self.steps, name, trackers.get(address)))
                    trackers[address] = name
        history = git(self.remote, "log", "-p", "--format=%B", "handoffs")
        self.assertNotIn(SECRET, history, self.steps)
        self.assertLessEqual(set(re.findall(r"E\d+x", history)), self.allowed, self.steps)
        for (place, name), mark in self.kept.items():
            texts = [path.read_text(encoding="utf-8", errors="replace")
                     for root in (self.folder(place), self.vaults[place] / ".git/loreloom")
                     for path in root.rglob("*") if path.is_file()]
            self.assertTrue(any(mark in text for text in [*texts, history]), (mark, name, self.steps))

    def settle(self) -> None:
        """Correct every problem as the guide says, until nothing waits."""
        self.is_offline = dict.fromkeys(self.vaults, False)
        records = shared.publish.records
        codes_before: dict[str, int] = {}
        for _ in range(12):
            codes = []
            for place in self.vaults:
                self.steps.append(f"last sync on {place}")
                if codes_before.get(place) == 5:  # A wrong version is in a commit by hand.
                    start = self.git_as_person(place, "merge-base", "HEAD", "origin/handoffs")
                    self.git_as_person(place, "reset", "--soft", start.strip())
                addresses: dict[str, str] = {}
                for path in self.files(place):
                    text = path.read_text(encoding="utf-8").replace(f"{SECRET}\n", "")
                    fields = records.read(text)[0] or {}
                    updates = {}
                    if fields.get("status") == "blocked":
                        updates["blocked_by"] = fields.get("blocked_by") or "x"
                    if fields.get("status") == "done":
                        updates["result"] = fields.get("result") or "x"
                    if fields.get("status") not in ("to-do", "in-progress", "blocked", "done"):
                        updates["status"] = "to-do"
                    address = records.tracker_of(text)
                    if address and address in addresses:
                        updates["tracker"] = None
                    addresses[address] = path.name
                    new = records.change_item(text, updates) if updates else text
                    if new != path.read_text(encoding="utf-8"):
                        path.write_text(new, encoding="utf-8")
                self.git_as_person(place, "reset", "--quiet")
                for name in self.held_items(place):
                    path = self.folder(place) / name
                    side = "mine" if path.is_file() and self.random.random() < 0.5 else "remote"
                    if side == "remote":
                        self.kept.pop((place, path.name), None)
                    self.do_sync(place, "--keep", side, f"Handoffs/{name}")
                result = self.do_sync(place)
                codes.append(result.code)
                codes_before[place] = result.code
                for name in re.findall(r"problem: (\S+) is deleted here only", result.out):
                    self.run_words(place, "sync", "--keep", "remote", f"Handoffs/{name}")
                    self.git_as_person(place, "restore", "--source=HEAD", "--staged", "--worktree", name)
                for name in re.findall(r"problem: (\S+) waits, because", result.out):
                    (self.folder(place) / name).unlink(missing_ok=True)  # The guide joins them.
                    self.kept.pop((place, Path(name).name), None)
                self.check_rules()
            if codes == [0, 0]:
                break
        self.assertEqual(codes, [0, 0], (self.steps[-12:], result))
        for place in self.vaults:
            self.do_sync(place)
        for place in self.vaults:
            self.assertEqual(self.git_as_person(place, "status", "--porcelain"), "", self.steps)
        one, two = (self.git_as_person(place, "rev-parse", "HEAD:").strip() for place in self.vaults)
        self.assertEqual(one, git(self.remote, "rev-parse", "handoffs:"), self.steps)
        self.assertEqual(one, two, self.steps)


class SummaryCountTests(CardCase):
    def test_local_chart_and_sync_refresh(self) -> None:
        path = self.vault / "Loreloom board.svg"
        name = self.shared_item("private-title")
        self.assertFalse(path.exists())
        write(self.vault, "Dashboard.md", 'filters: file.path == "Loreloom board.svg"')
        self.move(name, "status: to-do", "status: in-progress")
        before = self.snapshot(self.handoffs)
        with mock.patch.object(shared.publish, "network", side_effect=AssertionError("network")):
            result = self.run_command_line("work", "chart")
        self.assertEqual(result.code, 0, result)
        self.assertEqual(before, self.snapshot(self.handoffs))
        chart = path.read_text()
        self.assertIn("100.0%", chart)
        self.assertNotIn("private-title", chart)
        self.item("another")
        self.sync()
        self.assertEqual(path.read_text().count("50.0%"), 2)
        path.write_text("owner")
        self.assertIn("warning", self.sync())
        self.assertEqual(path.read_text(), "owner")


    def test_items_that_only_the_remote_has_do_not_wait_here(self) -> None:
        secret, name = self.shared_item("card"), None
        self.sync_second()
        with self.cause("B8"), mock.patch.object(
                shared.loreloom, "main", CardTests.as_work(shared.loreloom.main)):
            self.run_tool("add", "--title", "Mine", "--product", "shop", cwd=self.vault)
        for name in ("one", "two", "three"):
            self.item(name, folder=self.other)
        self.sync_second()
        self.move(secret, "title:", f"summary: {SECRET}\ntitle:")
        self.assertIn("2 not published, 0 invalid, 0 held", self.sync(code=4))


class LocalCheckTests(CardCase):
    """With auto_push off, sync only looks at the items on this computer."""

    auto_push = False

    def check(self, code: int, *words: str) -> None:
        before = self.snapshot(self.handoffs)
        with mock.patch.object(shared.publish, "network", side_effect=AssertionError("network")):
            text = self.sync(code=code)
        for word in words:
            self.assertIn(word, text)
        self.assertEqual(self.snapshot(self.handoffs), before)
        self.assertIn("auto_push is off", text)

    def test_the_first_problem_gives_the_code(self) -> None:
        tracker = "https://tracker.example.com/browse/SHOP-42"
        one = self.item("one", tracker=tracker)
        write(self.handoffs, "work-items/.keep", "")
        (self.handoffs / "work-items/shop").mkdir()
        self.check(0, "- shop: 1 to-do")
        two = self.item("two", tracker=tracker + "/")
        self.check(1, one, two)
        three = self.item("three", status="done")
        self.check(2, one, two, three, "result", "1 invalid")
        four = self.item("four", summary=SECRET)
        self.check(4, one, two, three, four, "api-key")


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
