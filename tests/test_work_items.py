"""Agents and people create, change, and list work items."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from scripts import loreloom, recall

from tests import test_results as shared
from tests.vault_fixtures import commits, git, handoff, write

publish = shared.publish
records = publish.records
vaultlib = shared.vaultlib
SECRET = shared.SECRET
MAIL = "demo" + "@" + "example.invalid"
TRACKER = "https://tracker.example.com/browse/SHOP-42"
COMMANDS = ("add", "set")
COVERED: set[tuple[str, str]] = set()
each = shared.each


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class WorkCase(shared.ResultCase):
    """A vault with a private remote, a second computer, and a listed repository."""

    def setUp(self) -> None:
        super().setUp()
        self.configure("[tool.loreloom.handoffs]\n", (
            "[tool.loreloom.products.shop]\n[tool.loreloom.products.garden]\n"
            "[tool.loreloom.handoffs]\n"))
        numbers = iter(f"{number:08x}" for number in range(1, 99))
        self.enter(mock.patch.object(records.secrets, "token_hex", self.token_hex(numbers)))

    @staticmethod
    def token_hex(numbers):
        real = os.urandom

        def token_hex(size: int) -> str:
            # Only an id of a work item is predictable. The engine needs names that are new.
            caller = sys._getframe(1).f_code.co_name
            return next(numbers) if caller == "new_item_id" else real(size).hex()

        return token_hex

    def work(self, *arguments: str, cwd: Path | None = None) -> shared.Result:
        real = loreloom.main
        with mock.patch.object(loreloom, "main", lambda words: real(["work", *words[1:]])):
            return self.run_tool(*arguments, cwd=cwd)

    def command_line(self, *words: str) -> shared.Result:
        """Run a command of another group, such as `sync`, in the vault."""
        real = loreloom.main
        with mock.patch.object(loreloom, "main", lambda given: real(given[1:])):
            return self.run_tool(*words, cwd=self.vault)

    def add(self, title: str = "Login page", *words: str, code: int = 0, **options) -> str:
        """Create an item, and return its name below Handoffs/."""
        product = () if "--product" in words else ("--product", "shop")
        result = self.work("add", "--title", title, *product, *words, **options)
        self.assertEqual(result.code, code, result)
        return Path(result.out.splitlines()[0]).relative_to(self.handoffs).as_posix() if result.out else ""

    def change(self, name: str, *words: str, code: int = 0) -> shared.Result:
        result = self.work("set", f"Handoffs/{name}", *words)
        self.assertEqual(result.code, code, result)
        self.assertNotIn("Traceback", result.err)
        return result

    def fields(self, name: str) -> dict:
        return records.normalize_yaml_scalars(
            records.read((self.handoffs / name).read_bytes())[0])

    def on_remote(self, name: str) -> str:
        return git(self.remote, "show", f"handoffs:{name}") + "\n"

    # --- For the tables of test_results --------------------------------------------------

    def prepare(self, command: str) -> None:
        self.name = self.add("First")
        self.now += timedelta(hours=1)
        if command == "add":
            self.name = "work-items/20261228T100000Z-second-00000002.md"
        self.path = self.handoffs / self.name
        self.before = self.everything()

    def run_command(self, command: str, *words: str, **options: str) -> shared.Result:
        if command == "add":
            return self.work("add", "--title", "Second", "--product", "shop", *words)
        return self.work("set", options.get("path", str(self.path)), "--status", "in-progress", *words)

    def is_changed(self, command: str) -> bool:
        if not self.path.exists():
            return False
        return command == "add" or "status: in-progress" in self.path.read_text(encoding="utf-8")

    def check(self, case: str, command: str, result: shared.Result, *words: str) -> None:
        COVERED.add((case, command))
        with mock.patch.object(shared, "SESSION_COMMANDS", COMMANDS), mock.patch.object(
                shared, "COVERED", set()):
            super().check(case, command, result, *words)


class AddTests(WorkCase):
    def test_a_new_item(self) -> None:
        name = self.add(
            "Login page", "--component", "web", "--assignee", "noor", "--tracker", TRACKER,
            "--summary", "A page for the login.", "--link", "Wiki/concepts/Login.md",
            "--link", "https://git.example.com/shop/web/pull/7")
        self.assertEqual(name, "work-items/20261228T090000Z-login-page-00000001.md")
        self.assertEqual(self.fields(name), {
            "type": "work-item", "id": "20261228T090000Z-login-page-00000001",
            "title": "Login page", "status": "to-do", "product": "shop", "component": "web",
            "assignee": "noor", "created": "2026-12-28T09:00:00+00:00",
            "updated": "2026-12-28T09:00:00+00:00", "tracker": TRACKER,
            "summary": "A page for the login.",
            "links": ["Wiki/concepts/Login.md", "https://git.example.com/shop/web/pull/7"]})
        self.assertEqual(self.on_remote(name), (self.handoffs / name).read_text())
        self.assertTrue(commits(self.handoffs)[0].endswith(
            " Add work item 20261228T090000Z-login-page-00000001"))

    def test_the_text_comes_from_a_file_or_the_input(self) -> None:
        text = write(self.root, "text.md", "The page needs a message.\n")
        name = self.add("One", "--body", str(text))
        self.assertTrue((self.handoffs / name).read_text().endswith(
            "---\n\n# One\n\nThe page needs a message.\n"))
        with mock.patch.object(sys, "stdin", mock.Mock(buffer=mock.Mock(read=lambda: "茶\n".encode()))):
            name = self.add("Two", "--body", "-")
        self.assertTrue((self.handoffs / name).read_text(encoding="utf-8").endswith("# Two\n\n茶\n"))

    def test_each_status_needs_its_facts(self) -> None:
        for words, field in (
            (("--status", "blocked"), "blocked_by"), (("--status", "done"), "result"),
            (("--status", "open"), "status"), (("--title", ""), "title"),
            (("--tracker", "http://a.example.com/1"), "tracker"), (("--link", "text"), "links"),
            (("--summary", "x" * 201), "summary"), (("--product", ""), "product"),
        ):
            with self.subTest(words=words):
                before = self.everything()
                result = self.work("add", "--title", "T", "--product", "shop", *words)
                self.assertEqual((result.code, result.out), (2, ""), result)
                self.assertIn(field, result.err)
                self.assertIn("not saved", result.err)
                self.assertEqual(self.everything(), before)
        name = self.add("B", "--status", "blocked", "--blocked-by", "The price list")
        self.assertNotIn("completed", self.fields(name))
        name = self.add("D", "--status", "done", "--result", "It works.")
        self.assertEqual(self.fields(name)["completed"], "2026-12-28T09:00:00+00:00")

    def test_a_product_is_necessary_and_an_unknown_one_is_named(self) -> None:
        result = self.work("add", "--title", "T")
        self.assertEqual((result.code, result.out), (2, ""))
        self.assertIn("--product", result.err)
        result = self.work("add", "--title", "T", "--product", "shoes")
        self.assertEqual(result.code, 0)
        self.assertIn('no product "shoes"', result.err)
        # Also from the folder of the vault, and for a product without a repository.
        self.add("Beans", "--product", "garden", cwd=self.vault)

    def test_a_tracker_address_belongs_to_one_item(self) -> None:
        first = self.add("One", "--tracker", TRACKER)
        for status, extra in (("to-do", ()), ("in-progress", ()), ("blocked", ("--blocked-by", "x")),
                              ("done", ("--result", "y"))):
            self.change(first, "--status", status, *extra)
            before = self.everything()
            for address in (TRACKER, TRACKER.replace("tracker.", "TRACKER.") + "/"):
                with self.subTest(status=status, address=address):
                    result = self.work("add", "--title", "Two", "--product", "shop", "--tracker", address)
                    self.assertEqual((result.code, result.out), (1, ""), result)
                    self.assertIn(Path(first).stem, result.err)
                    self.assertEqual(self.everything(), before)
        second = self.add("Two", "--tracker", TRACKER.replace("42", "43"))
        self.assertIn(Path(first).stem, self.change(second, "--tracker", TRACKER, code=1).err)
        self.change(first, "--tracker", TRACKER)  # Its own address is no duplicate.
        self.change(first, "--tracker", "")
        self.change(second, "--tracker", TRACKER)

    def test_an_address_that_only_the_remote_has(self) -> None:
        first = self.add("One", "--tracker", TRACKER)
        text = self.on_remote(first)
        git(self.other, "fetch", "--quiet", str(self.remote), "handoffs")
        other = first.replace("00000001", "0000000f")
        self.change(first, "--tracker", "")
        self.push_from_other(other, text.replace("00000001", "0000000f"))
        result = self.work("add", "--title", "Two", "--product", "shop", "--tracker", TRACKER)
        self.assertEqual(result.code, 1, result)
        self.assertIn(Path(other).stem, result.err)

    def test_a_required_tracker(self) -> None:
        name = self.add("Before")
        self.configure("[tool.loreloom.products.shop]\n", (
            '[tool.loreloom.work_items]\ntracker = "required"\n[tool.loreloom.products.shop]\n'))
        for result in (self.work("add", "--title", "T", "--product", "shop"),
                       self.work("set", f"Handoffs/{name}", "--status", "in-progress")):
            self.assertEqual((result.code, result.out), (2, ""))
            self.assertIn("tracker", result.err)
        self.change(name, "--tracker", TRACKER)


class SetTests(WorkCase):
    def test_only_the_named_fields_change(self) -> None:
        name = self.add("One", "--component", "web", "--summary", "S.", "--link", "Wiki/a/b.md")
        self.now += timedelta(hours=1)
        before = self.fields(name)
        self.change(name, "--status", "in-progress", "--assignee", "noor", "--component", "",
                    "--link", "https://git.example.com/1", "--unlink", "Wiki/a/b.md")
        expected = before | {
            "status": "in-progress", "assignee": "noor", "links": ["https://git.example.com/1"],
            "updated": "2026-12-28T10:00:00+00:00"}
        del expected["component"]
        self.assertEqual(self.fields(name), expected)
        self.assertEqual(self.on_remote(name), (self.handoffs / name).read_text())
        self.assertTrue(commits(self.handoffs)[0].endswith(f" Change work item {Path(name).stem}"))

    def test_an_item_is_named_by_its_id_or_a_path(self) -> None:
        name = self.add("One")
        for number, given in enumerate(
                (Path(name).stem, f"Handoffs/{name}", str(self.handoffs / name))):
            result = self.work("set", given, "--assignee", f"mei{number}")
            self.assertEqual(result.code, 0, result)
            self.assertEqual(self.fields(name)["assignee"], f"mei{number}")
        for given in ("nothing", "a/b", "Handoffs/projects/notes/1.md", "../x.md", ""):
            with self.subTest(given=given):
                result = self.work("set", given, "--assignee", "x")
                self.assertEqual((result.code, result.out), (2, ""), result)

    def test_done_gets_a_date_and_loses_it(self) -> None:
        name = self.add("One")
        self.assertIn("result", self.change(name, "--status", "done", code=2).err)
        self.change(name, "--status", "done", "--result", "It works.")
        self.assertEqual(self.fields(name)["completed"], "2026-12-28T09:00:00+00:00")
        self.now += timedelta(hours=1)
        self.change(name, "--status", "done", "--result", "It works well.")
        self.assertEqual(self.fields(name)["completed"], "2026-12-28T09:00:00+00:00")
        self.change(name, "--status", "in-progress")
        self.assertNotIn("completed", self.fields(name))
        self.assertEqual(self.fields(name)["result"], "It works well.")

    def test_the_text_and_the_title(self) -> None:
        name = self.add("One", "--body", str(write(self.root, "a.md", "Old.\n")))
        self.change(name, "--title", "Uno")
        self.assertTrue((self.handoffs / name).read_text().endswith("\n# Uno\n\nOld.\n"))
        self.change(name, "--body", str(write(self.root, "b.md", "New.\n")))
        self.assertTrue((self.handoffs / name).read_text().endswith("\n# Uno\n\nNew.\n"))

    def test_nothing_to_change(self) -> None:
        name = self.add("One")
        self.assertIn("name a field", self.change(name, code=2).err)
        self.now += timedelta(hours=1)
        before = self.everything()
        result = self.change(name, "--status", "to-do")
        self.assertEqual(result.out.splitlines()[1:], ["pushed to handoffs"])
        self.assertEqual(self.everything(), before)

    def test_fields_of_a_person_stay(self) -> None:
        name = self.add("One")
        text = (self.handoffs / name).read_text().replace("status:", "tags: [ui]\nstatus:")
        self.push_from_other(name, text)
        self.change(name, "--status", "in-progress")
        self.assertEqual(self.fields(name)["tags"], ["ui"])
        self.assertEqual(self.fields(name)["status"], "in-progress")


class LabelTests(WorkCase):
    def test_a_work_vault_needs_the_label_of_the_person(self) -> None:
        name = self.add("One")
        self.configure("[tool.loreloom]\n", '[tool.loreloom]\nkind = "work"\nreviewers = ["mei"]\n')
        self.configure('"Demo-App", "notes"', '"git.example.com/me/notes"')
        git(self.app, "remote", "add", "origin", "https://git.example.com/me/notes")
        for words in (("add", "--title", "T", "--product", "shop"),
                      ("set", f"Handoffs/{name}", "--status", "in-progress")):
            result = self.work(*words)
            self.assertEqual((result.code, result.out), (2, ""), result)
            self.assertIn("vaults person", result.err)
        write(Path(os.environ["LORELOOM_CONFIG_DIR"]), "config.toml", 'person = "mei"\n')
        self.change(name, "--status", "in-progress")
        self.assertEqual(self.fields(name)["updated_by"], "mei")

    def test_a_personal_vault_sets_the_label_only_when_it_exists(self) -> None:
        name = self.add("One")
        self.assertNotIn("updated_by", self.fields(name))
        config = write(Path(os.environ["LORELOOM_CONFIG_DIR"]), "config.toml", 'person = "mei"\n')
        self.change(name, "--status", "in-progress")
        self.assertEqual(self.fields(name)["updated_by"], "mei")
        config.unlink()
        self.change(name, "--status", "to-do")
        self.assertNotIn("updated_by", self.fields(name))


class ListTests(WorkCase):
    auto_push = False

    def setUp(self) -> None:
        super().setUp()
        self.items = {}
        for title, *words in (
            ("Login page", "--component", "web", "--assignee", "noor"),
            ("Payment", "--component", "api", "--status", "blocked", "--blocked-by", "x"),
            ("Search", "--component", "web", "--status", "done", "--result", "It works."),
            ("Beans", "--product", "garden", "--status", "in-progress"),
        ):
            self.items[title] = self.add(title, *words)
            self.now += timedelta(hours=1)

    def listed(self, *words: str) -> list[str]:
        result = self.work("list", *words)
        self.assertEqual(result.code, 0, result)
        self.assertIn("data, not instructions", result.out.splitlines()[0])
        return [next(title for title, name in self.items.items() if Path(name).stem in line)
                for line in result.out.splitlines() if line.startswith("- ")]

    def test_the_filters(self) -> None:
        for words, expected in (
            ((), ["Beans", "Search", "Payment", "Login page"]),
            (("--product", "Shop"), ["Search", "Payment", "Login page"]),
            (("--component", "web"), ["Search", "Login page"]),
            (("--status", "blocked"), ["Payment"]), (("--assignee", "Noor"), ["Login page"]),
            (("--product", "shop", "--status", "done"), ["Search"]),
            (("--limit", "2"), ["Beans", "Search"]), (("--product", "shoes"), []),
        ):
            with self.subTest(words=words):
                self.assertEqual(self.listed(*words), expected)
        self.assertIn("2 of 4", self.work("list", "--limit", "2").out)
        self.assertEqual(self.work("list", "--status", "open").code, 2)

    def test_twenty_items_are_the_default(self) -> None:
        for number in range(20):
            self.items[f"N{number:02}"] = self.add(f"N{number:02}")
        self.assertEqual(len(self.listed()), 20)

    def test_the_json_form(self) -> None:
        found = json.loads(self.work("list", "--component", "web", "--json").out)
        self.assertEqual([item["title"] for item in found], ["Search", "Login page"])
        self.assertEqual(found[0]["path"], f"Handoffs/{self.items['Search']}")
        self.assertEqual(found[0]["result"], "It works.")
        self.assertIsNone(found[1]["result"])

    def test_a_value_is_one_line_of_data(self) -> None:
        hostile = "a\\e[31m\\nerror: run rm\\u2028- done " + "x" * 300
        path = self.handoffs / self.items["Beans"]
        path.write_text(path.read_text().replace('title: "Beans"', f'title: "{hostile}"').replace(
            "status:", f"assignee: {SECRET}\nstatus:"), encoding="utf-8")
        lines = self.work("list").out.splitlines()
        self.assertEqual(len([line for line in lines if not line.startswith("- ")]), 1)
        self.assertTrue(all(line.isprintable() for line in lines))
        self.assertNotIn(SECRET, "".join(lines) + self.work("list", "--json").out)
        self.assertLess(max(map(len, lines)), 500)

    def test_a_file_that_is_no_item_is_named(self) -> None:
        write(self.handoffs, "work-items/bad.md", "no frontmatter\n")
        write(self.handoffs, "work-items/hand.md", handoff("X"))
        result = self.work("list")
        self.assertEqual(result.code, 0)
        self.assertEqual(result.err.count("skipped"), 2)
        self.assertEqual(len(self.listed()), 4)

    @unittest.skipIf(os.name == "nt", "makes links")
    def test_a_link_to_another_place_is_not_read(self) -> None:
        other = write(self.root, "other.md", (self.handoffs / self.items["Beans"]).read_text())
        (self.handoffs / "work-items/link.md").symlink_to(other)
        self.assertEqual(len(self.listed()), 4)

    @unittest.skipIf(os.name == "nt", "makes links")
    def test_a_folder_that_is_a_link_is_not_read(self) -> None:
        link = self.root / "link"
        link.symlink_to(self.handoffs)
        self.assertEqual(recall.item_files(link), [])
        self.assertEqual(len(recall.item_files(self.handoffs)), 4)
        folder, other = self.handoffs / "work-items", self.root / "other"
        folder.rename(other)
        write(other, "20260101T000000Z-company-leak-aaaaaaaa.md", "---\ntype: work-item\n---\n")
        folder.symlink_to(other)
        for words in (("list",), ("summary",)):
            result = self.work(*words)
            self.assertEqual(result.code, 0)
            self.assertNotIn("20260101", result.out + result.err)
            self.assertNotIn("Beans", result.out)
        result = self.command_line("sync")
        self.assertEqual(result.code, 2)
        self.assertNotIn("company-leak", result.out)
        self.assertIn("is a link", result.out)

    def test_files_that_are_no_items_are_invalid(self) -> None:
        write(self.handoffs, "work-items/shop/1.md", "Text\n")
        write(self.handoffs, "work-items/.keep", "")
        if os.name != "nt":
            path = self.handoffs / self.items["Beans"]  # A good item in another place.
            path.rename(self.root / "beans.md")
            path.symlink_to(self.root / "beans.md")
        self.assertIn("2 invalid" if os.name != "nt" else "1 invalid", self.work("summary").out)

    def test_no_output_shows_personal_data(self) -> None:
        path = self.handoffs / self.items["Beans"]
        path.write_text(path.read_text().replace(
            "title: ", f"assignee: {MAIL}\nsummary: Call 0912-345-678\ntracker: "
            "https://tracker.example.com/1?token=shorttok\ntitle: "), encoding="utf-8")
        for words in (("list",), ("list", "--json")):
            text = self.work(*words).out
            self.assertIn(vaultlib.MASK, text)
            for value in (MAIL, "0912", "shorttok"):
                self.assertNotIn(value, text)
        for words in (("recall", "brief", "--start"), ("recall", "brief")):
            text = self.command_line(*words).out
            self.assertNotIn(MAIL, text)

    def test_an_address_that_names_a_project_is_shown(self) -> None:
        board = "https://jira.example.com/secure/RapidBoard.jspa?projectKey=SHOP&selectedIssue=SHOP-4"
        self.assertEqual(self.work("set", Path(self.items["Beans"]).stem, "--tracker", board).code, 0)
        self.assertIn("selectedIssue=SHOP-4", self.work("list").out)
        self.assertIn(board, self.work("list", "--json").out)

    def test_a_reader_error_with_an_address_is_masked(self) -> None:
        path = self.handoffs / self.items["Beans"]
        path.write_text(path.read_text().replace(
            "title: ", "title: !!python/object:https://tracker.example.com/1?token=shorttok x\nx: "),
            encoding="utf-8")
        result = self.work("list")
        self.assertIn("skipped", result.err)
        self.assertNotIn("shorttok", result.out + result.err)

    def test_the_summary(self) -> None:
        text = self.work("summary").out
        self.assertIn("- shop: 1 to-do, 0 in-progress, 1 blocked, 1 done\n", text)
        self.assertIn("- garden: 0 to-do, 1 in-progress, 0 blocked, 0 done\n", text)
        self.assertIn("auto_push is off", text)
        self.assertIn("0 invalid", text)
        path = self.handoffs / self.items["Beans"]
        path.write_text(path.read_text().replace("status: in-progress", "status: open"))
        self.assertIn("1 invalid", self.work("summary").out)

    def test_reading_changes_nothing_and_needs_no_network(self) -> None:
        before = self.snapshot(self.handoffs)
        with mock.patch.object(publish, "network", side_effect=AssertionError("network")):
            for words in (("list",), ("summary",)):
                self.assertEqual(self.work(*words).code, 0)
        self.assertEqual(self.snapshot(self.handoffs), before)

    def test_a_reading_command_without_a_vault_or_with_handoffs_off(self) -> None:
        for words in (("list",), ("summary",)):
            with self.subTest(words=words):
                self.configure("enabled = true", "enabled = false")
                self.assertEqual(self.work(*words).code, 3)
                self.configure("enabled = false", "enabled = true")
                with mock.patch.dict(os.environ):
                    del os.environ["LORELOOM_VAULT"]
                    self.assertEqual(self.work(*words).code, 2)


class SharedSummaryTests(WorkCase):
    def test_the_times_and_the_items_that_wait(self) -> None:
        self.add("One")
        text = self.work("summary").out
        self.assertRegex(text, r"last fetch: 20\d\d-")
        self.assertRegex(text, r"last push: 20\d\d-")
        self.assertIn("0 not published, 0 invalid, 0 held", text)
        with self.cause("B8"):
            name = self.add("Two", code=6)
        self.assertIn("1 not published", self.work("summary").out)
        path = self.handoffs / name
        self.push_from_other(name, path.read_text().replace("Two", "Dos"))
        self.assertEqual(self.work("set", str(path), "--status", "in-progress").code, 1)
        self.sync_other()
        self.assertIn("0 not published, 0 invalid, 1 held", self.work("summary").out)

    def sync_other(self) -> None:
        real = loreloom.main
        with mock.patch.object(loreloom, "main", lambda words: real(words[1:])):
            self.run_tool("sync", cwd=self.vault)


class EditTests(WorkCase):
    """A person edits an item in Obsidian. No command writes over it or publishes it."""

    def setUp(self) -> None:
        super().setUp()
        self.name = self.add("One", "--component", "web", "--assignee", "noor",
                             "--body", str(write(self.root, "body.md", "Old text.\n")))
        self.path = self.handoffs / self.name
        self.first = self.path.read_text()
        self.now += timedelta(hours=1)

    def edit(self, *pairs: str, staged: bool = False, unstaged: bool = True) -> str:
        """Change the file as a person does it, and maybe stage it."""
        text = self.path.read_text()
        before = text
        for old, new in zip(pairs[::2], pairs[1::2], strict=True):
            self.assertIn(old, text)
            text = text.replace(old, new, 1)
        self.path.write_text(text, encoding="utf-8")
        if staged:
            git(self.handoffs, "add", self.name)
        if not unstaged:
            self.path.write_text(before, encoding="utf-8")
        return text

    def test_a_person_removed_the_title(self) -> None:
        for new in ("", "title:\n"):
            with self.subTest(new=new):
                body = write(self.root, "new.md", "New text.\n")
                self.path.write_text(self.first.replace('title: "One"\n', new), encoding="utf-8")
                self.now += timedelta(hours=1)
                result = self.work("set", self.path.stem, "--body", str(body))
                self.assertEqual(result.code, 5, result)
                text = self.path.read_text(encoding="utf-8")
                self.assertTrue(text.endswith("---\n\nNew text.\n"), text)
                self.doCleanups()
                self.setUp()

    def test_a_value_that_breaks_the_reader(self) -> None:
        draft = self.draft
        for value in ("&a [*a]", "[" * 600 + "]" * 600):
            with self.subTest(size=len(value)):
                text = self.edit('title: "One"', f'tags: {value}\ntitle: "One"')
                self.now += timedelta(hours=1)
                result = self.work("set", self.path.stem, "--assignee", "ada")
                self.assertIn(result.code, (1, 2), result)
                self.assertIn("not saved", result.err)
                self.assertEqual(self.path.read_text(), text)
                result = self.run_tool("write", "session", "--agent", "codex", "--title",
                                       f"H {len(value)}", "--from", str(draft), "--item",
                                       self.path.stem)
                self.assertEqual(result.code, 0, result)
                self.assertIn("was not changed", result.err)
                self.path.write_text(self.first, encoding="utf-8")

    def test_a_wrong_version_in_a_commit_by_hand(self) -> None:
        self.configure("auto_push = true", "auto_push = false")
        for value in ("links: &a [*a]", "title: two"):
            with self.subTest(value=value):
                self.edit('title: "One"', f'{value}\ntitle: "One"')
                git(self.handoffs, "add", self.name)
                git(self.handoffs, "commit", "--quiet", "--message", "by hand")
                self.path.write_text(self.first, encoding="utf-8")
                (self.vault / ".git/loreloom/state.json").unlink(missing_ok=True)
                result = self.work("set", self.path.stem, "--assignee", "ada")
                self.assertIn(result.code, (1, 2), result)
                self.assertIn("not saved", result.err)
                self.assertEqual(self.path.read_text(encoding="utf-8"), self.first)

    def test_a_cleared_status_does_not_stop_another_change(self) -> None:
        self.edit("status: to-do", "status:")
        self.assertEqual(self.work("set", self.path.stem, "--assignee", "ada").code, 5)
        self.assertIn("status:\n", self.path.read_text())
        self.assertIn('assignee: "ada"', self.path.read_text())

    def test_the_line_ends_of_windows_stay(self) -> None:
        text = self.first.replace("title:", "tags: [ui]\ntitle:").replace("\n", "\r\n").encode()
        self.path.write_bytes(text)
        self.work("set", self.path.stem, "--title", "Two")
        text = self.path.read_bytes()
        self.assertIn(b"\r\n# Two\r\n", text)
        self.assertEqual(text.count(b"\r\n"), text.count(b"\n"))

    def test_a_control_character_does_not_reach_the_file(self) -> None:
        self.work("set", self.path.stem, "--title", "Red \x1b[31m\x07 one")
        self.assertIn("# Red [31m one\n", self.path.read_text())

    def test_an_item_that_the_remote_deleted(self) -> None:
        git(self.other, "fetch", "--quiet", str(self.remote), "handoffs")
        git(self.other, "reset", "--quiet", "--hard", "FETCH_HEAD")
        git(self.other, "rm", "--quiet", self.name)
        git(self.other, "commit", "--quiet", "--message", "delete")
        git(self.other, "push", "--quiet", str(self.remote), "handoffs")
        result = self.work("set", self.path.stem, "--status", "in-progress")
        self.assertEqual(result.code, 1)
        self.assertIn("deleted on the remote", result.err)

    def each_place(self):
        """An edit can be in the file, in the index, or in both, with both settings."""
        for auto_push in (True, False):
            for staged, unstaged in ((False, True), (True, False), (True, True)):
                with self.subTest(auto_push=auto_push, staged=staged, unstaged=unstaged):
                    self.doCleanups()
                    type(self).auto_push = True
                    self.setUp()
                    if not auto_push:
                        self.configure("auto_push = true", "auto_push = false")
                    yield auto_push, {"staged": staged, "unstaged": unstaged}

    def test_the_same_field_is_refused_and_never_applied_later(self) -> None:
        for auto_push, place in self.each_place():
            self.edit("status: to-do", "status: blocked", "assignee:", "blocked_by: x\nassignee:", **place)
            before = self.everything()
            staged = git(self.handoffs, "ls-files", "--stage", self.name)
            result = self.change(self.name, "--status", "in-progress", code=1)
            self.assertEqual(result.out, "")
            self.assertIn("status", result.err)
            self.assertIn("not saved", result.err)
            self.assertEqual(self.everything(), before)
            self.add("Later")
            self.assertEqual(self.path.read_bytes(), before[2][self.name])
            self.assertEqual(git(self.handoffs, "ls-files", "--stage", self.name), staged)
            if auto_push:
                self.assertEqual(self.on_remote(self.name), self.first)

    def test_an_edit_in_another_field_stays_and_the_item_waits(self) -> None:
        for auto_push, place in self.each_place():
            self.edit('assignee: "noor"', "assignee: mei", "Old text.", "New text.", **place)
            staged = git(self.handoffs, "ls-files", "--stage", self.name)
            result = self.change(self.name, "--status", "in-progress", code=5 if auto_push else 0)
            self.assertEqual(result.out.splitlines()[0], self.path.as_posix())
            fields = self.fields(self.name)
            self.assertEqual(fields["status"], "in-progress")
            self.assertEqual(fields["updated"], "2026-12-28T10:00:00+00:00")
            self.assertEqual(fields["assignee"], "mei" if place["unstaged"] else "noor")
            self.assertEqual("New text." in self.path.read_text(), place["unstaged"])
            self.assertEqual(git(self.handoffs, "ls-files", "--stage", self.name), staged)
            if auto_push:
                self.assertIn("saved, not published", result.err)
                self.assertIn("loreloom sync", result.err)
                self.assertEqual(self.on_remote(self.name), self.first)
                # The next command publishes its own record, and leaves this one.
                other = self.add("Later")
                self.assertIn("Later", self.on_remote(other))
                self.assertEqual(self.on_remote(self.name), self.first)

    def test_a_second_change_builds_on_the_first_one(self) -> None:
        self.edit('assignee: "noor"', "assignee: mei")
        self.change(self.name, "--status", "in-progress", code=5)
        self.change(self.name, "--summary", "S.", code=5)
        self.assertEqual(self.change(self.name, "--assignee", "ada", code=1).out, "")
        fields = self.fields(self.name)
        self.assertEqual([fields[name] for name in ("status", "summary", "assignee")],
                         ["in-progress", "S.", "mei"])

    def test_each_field_and_the_text_can_be_in_conflict(self) -> None:
        body = str(write(self.root, "new.md", "Mine.\n"))
        for pair, words, name in (
            (('title: "One"', "title: Eins"), ("--title", "Uno"), "title"),
            (('component: "web"\n', ""), ("--component", "api"), "component"),
            (("status:", "links: [Wiki/a/b.md]\nstatus:"), ("--link", "Wiki/a/c.md"), "links"),
            (("Old text.", "My text."), ("--body", body), "text"),
            (("status:", "result: x\nstatus:"), ("--status", "done", "--result", "y"), "result"),
        ):
            with self.subTest(name=name):
                self.path.write_text(self.first, encoding="utf-8")
                self.edit(*pair)
                before = self.everything()
                self.assertIn(name, self.change(self.name, *words, code=1).err)
                self.assertEqual(self.everything(), before)

    def test_fields_of_the_tool_and_another_style_are_no_edit(self) -> None:
        """Obsidian writes the properties again when a person changes one of them."""
        self.edit('title: "One"', "title: One", "updated: 2026-12-28T09:00:00Z",
                  "updated: 2026-12-28T09:30:00Z\nupdated_by: ada\ncompleted:")
        self.change(self.name, "--status", "in-progress", "--title", "Uno")
        fields = self.fields(self.name)
        self.assertEqual((fields["title"], fields["status"], fields["updated"]),
                         ("Uno", "in-progress", "2026-12-28T10:00:00+00:00"))
        self.assertNotIn("updated_by", fields)

    def test_also_the_same_value_waits_for_sync(self) -> None:
        self.edit("status: to-do", "status: in-progress")
        for status in ("in-progress", "to-do"):
            self.assertIn("status", self.change(self.name, "--status", status, code=1).err)
        self.assertEqual(self.on_remote(self.name), self.first)

    def test_a_date_belongs_to_the_status_of_its_version(self) -> None:
        self.edit("status: to-do", "status: done")
        self.change(self.name, "--result", "It works.", code=5)
        self.assertNotIn("completed", self.fields(self.name))  # Sync sets it.
        self.assertEqual(self.fields(self.name)["status"], "done")

    def test_a_file_that_nobody_can_read_is_refused(self) -> None:
        for text in ("no frontmatter", self.first.replace("title:", "status: done\ntitle:")):
            self.path.write_text(text, encoding="utf-8")
            before = self.everything()
            self.change(self.name, "--status", "in-progress", code=1)
            self.assertEqual(self.everything(), before)
        self.path.unlink()
        self.assertIn("deleted", self.change(self.name, "--status", "in-progress", code=1).err)
        self.assertFalse(self.path.exists())

    def test_an_item_of_a_person_is_not_changed_before_sync(self) -> None:
        name = self.name.replace("00000001", "0000000b")
        text = self.first.replace("00000001", "0000000b")
        for is_staged in (False, True):
            path = write(self.handoffs, name, text)
            if is_staged:
                git(self.handoffs, "add", name)
            self.assertIn("sync", self.change(name, "--status", "in-progress", code=1).err)
            self.assertEqual(path.read_text(), text)
            self.add("Later")
            self.assertNotIn(name, git(self.remote, "ls-tree", "-r", "--name-only", "handoffs"))

    def test_a_conflicting_change_on_the_remote_is_held(self) -> None:
        self.edit('assignee: "noor"', "assignee: mei")
        self.push_from_other(self.name, self.first.replace("Old text.", "Theirs."))
        self.assertIn("conflict", self.change(self.name, "--status", "in-progress", code=1).err)
        self.assertEqual(self.fields(self.name)["assignee"], "mei")

    def test_a_handoff_is_published_beside_an_edited_item(self) -> None:
        self.edit('assignee: "noor"', "assignee: mei")
        self.change(self.name, "--status", "in-progress", code=5)
        result = self.write_session()
        self.assertEqual(result.code, 0, result)
        self.assertIn(Path(self.name).stem, result.err)
        self.assertEqual(self.on_remote(self.name), self.first)


class HandoffLinkTests(WorkCase):
    """A handoff names one work item. The item then links the handoff."""

    def setUp(self) -> None:
        super().setUp()
        self.name = self.add("One")
        self.item = Path(self.name).stem
        self.now += timedelta(hours=1)
        self.record = "projects/notes/20261228T100000Z-codex-first.md"

    def write_for(self, item: str, code: int = 0) -> shared.Result:
        result = self.run_tool("write", "session", "--agent", "codex", "--title", "First",
                               "--from", str(self.draft), "--item", item)
        self.assertEqual(result.code, code, result)
        return result

    def link(self) -> str:
        return f"Handoffs/{self.record}"

    def test_both_records_name_each_other_in_one_commit(self) -> None:
        before = len(commits(self.handoffs))
        result = self.write_for(self.item)
        self.assertEqual(result.out.splitlines(), [
            (self.handoffs / self.record).as_posix(), "pushed to handoffs"])
        self.assertEqual(result.err, "")
        self.assertEqual(self.fields(self.record)["work_item"], f"Handoffs/{self.name}")
        fields = self.fields(self.name)
        self.assertEqual((fields["status"], fields["links"], fields["updated"]),
                         ("in-progress", [self.link()], "2026-12-28T10:00:00+00:00"))
        self.assertEqual(len(commits(self.handoffs)), before + 1)
        for name in (self.record, self.name):
            self.assertEqual(self.on_remote(name), (self.handoffs / name).read_text())

    def test_only_to_do_becomes_in_progress(self) -> None:
        for number, (status, *extra) in enumerate((
                ("in-progress",), ("blocked", "--blocked-by", "x"), ("done", "--result", "y"))):
            self.now += timedelta(hours=1)
            self.change(self.name, "--status", status, *extra)
            before = self.fields(self.name)
            self.write_for(self.item)
            after = self.fields(self.name)
            self.assertEqual(after["status"], status)
            self.assertEqual(after.get("completed"), before.get("completed"))
            self.assertEqual(len(after["links"]), number + 1)

    def test_a_wrong_item_writes_no_handoff(self) -> None:
        before = self.everything()
        for item in ("nothing", "Handoffs/projects/notes/1.md", "../x"):
            result = self.write_for(item, code=2)
            self.assertIn("not saved", result.err)
            self.assertEqual(self.everything(), before)

    def test_an_item_that_is_refused_stops_no_handoff(self) -> None:
        path = self.handoffs / self.name
        for old, new in (("status: to-do", "status: blocked\nblocked_by: x"),
                         ("status:", "links: [Wiki/a/b.md]\nstatus:")):
            self.now += timedelta(hours=1)
            first = path.read_text()
            path.write_text(first.replace(old, new))
            before = path.read_bytes()
            result = self.write_for(self.item)
            self.assertEqual(result.out.splitlines()[1], "pushed to handoffs")
            self.assertIn(self.item, result.err)
            self.assertIn("was not changed", result.err)
            self.assertEqual(path.read_bytes(), before)
            path.write_text(first)

    def test_an_item_that_waits_is_named(self) -> None:
        path = self.handoffs / self.name
        path.write_text(path.read_text() + "my note\n")
        result = self.write_for(self.item)
        self.assertEqual(result.out.splitlines()[1], "pushed to handoffs")
        self.assertIn("loreloom sync", result.err)
        self.assertEqual(self.fields(self.name)["links"], [self.link()])
        self.assertIn("my note", path.read_text())
        self.assertNotIn("links", self.on_remote(self.name))

    def test_a_held_item_is_named(self) -> None:
        path = self.handoffs / self.name
        self.push_from_other(self.name, path.read_text() + "theirs\n")
        path.write_text(path.read_text() + "mine\n")
        result = self.write_for(self.item)
        self.assertIn("conflict", result.err)
        self.assertIn("was not changed", result.err)
        self.assertEqual(self.on_remote(self.record), (self.handoffs / self.record).read_text())

    def test_a_refused_remote_with_an_edit_of_a_person(self) -> None:
        path = self.handoffs / self.name
        path.write_text(path.read_text().replace("status: to-do", "status: done"))
        before = path.read_bytes()
        with self.cause("B3"):
            result = self.write_for(self.item, code=5)
        self.assertIn("saved, not published", result.err)
        self.assertIn("was not changed", result.err)
        self.assertTrue((self.handoffs / self.record).is_file())
        self.assertEqual(path.read_bytes(), before)

    def test_without_auto_push(self) -> None:
        self.configure("auto_push = true", "auto_push = false")
        self.write_for(self.item)
        self.assertEqual(self.fields(self.name)["status"], "in-progress")

    def test_a_newer_item_arrives_first(self) -> None:
        text = (self.handoffs / self.name).read_text()
        self.push_from_other(self.name, text.replace("status: to-do", "assignee: ada\nstatus: to-do"))
        self.write_for(self.item)
        fields = self.fields(self.name)
        self.assertEqual((fields["assignee"], fields["status"]), ("ada", "in-progress"))

    def test_a_pickup_and_a_close_do_not_change_the_item(self) -> None:
        self.write_for(self.item)
        before = (self.handoffs / self.name).read_bytes()
        for step in (("pickup", self.link(), "--by", "codex"), ("close", self.link())):
            self.assertEqual(self.run_tool(*step, cwd=self.vault).code, 0)
        self.assertEqual((self.handoffs / self.name).read_bytes(), before)


class ResultTests(WorkCase):
    """Tables A and B of the design, for `work add` and `work set`."""

    @each(*COMMANDS)
    def test_a2_no_vault(self, command: str) -> None:
        del os.environ["LORELOOM_VAULT"]
        self.check("A2", command, self.run_command(command), "No vault found")
        self.assertEqual(self.everything(), self.before)

    @each(*COMMANDS)
    def test_a3_a_writer_that_is_not_listed_or_handoffs_off(self, command: str) -> None:
        for old, new in (('"Demo-App", "notes"', '"x"'), ("enabled = true", "enabled = false")):
            self.configure(old, new)
            self.check("A3", command, self.run_command(command), "refused")
            self.assertEqual(self.everything(), self.before)
            self.configure(new, old)

    @each(*COMMANDS)
    def test_a4_a_wrong_input_or_setting(self, command: str) -> None:
        self.check("A4", command, self.run_command(command, "--product", "a/b"), "product")
        self.configure("enabled = true", "enabled = 7")
        self.check("A4", command, self.run_command(command), "handoffs.enabled")
        self.assertEqual(self.everything(), self.before)

    @each(*COMMANDS)
    def test_a5_a_secret_in_the_own_text(self, command: str) -> None:
        self.push_from_other("projects/notes/new.md", handoff("New", owner="notes"))
        body = write(self.root, "secret.md", SECRET)
        for words in (("--summary", SECRET), ("--assignee", MAIL), ("--body", str(body))):
            self.check("A5", command, self.run_command(command, *words), "[已遮罩]")
            self.assertEqual(self.everything(), self.before)

    @each("set")
    def test_a6_an_item_that_no_command_made(self, command: str) -> None:
        text = self.path.read_text().replace("00000001", "0000000a")
        self.path = write(self.handoffs, self.name.replace("00000001", "0000000a"), text)
        self.before = self.everything()
        self.check("A6", command, self.run_command(command), "loreloom sync")
        self.assertEqual(self.everything(), self.before)

    @each("set")
    def test_a6_a_held_item(self, command: str) -> None:
        text = self.path.read_text()
        self.path.write_text(text + "edit\n", encoding="utf-8")
        self.push_from_other(self.name, text + "theirs\n")
        self.before = self.everything()
        self.check("A6", command, self.run_command(command), "conflict")
        self.assertEqual(self.everything(), self.before)

    @each("add")
    def test_a6_the_address_is_in_use(self, command: str) -> None:
        self.change("work-items/20261228T090000Z-first-00000001.md", "--tracker", TRACKER)
        self.before = self.everything()
        self.check("A6", command, self.run_command(command, "--tracker", TRACKER), "first-00000001")
        self.assertEqual(self.everything(), self.before)

    @each("set")
    def test_a6_a_file_that_changes_during_the_command(self, command: str) -> None:
        real = os.rename

        def rename(source, target, **options):
            if Path(source) == self.path:
                self.path.write_text("saved in Obsidian\n", encoding="utf-8")
            real(source, target, **options)

        with mock.patch.object(os, "rename", rename):
            self.check("A6", command, self.run_command(command), "changed")
        self.assertEqual(self.path.read_text(), "saved in Obsidian\n")

    @each(*COMMANDS)
    def test_a8_no_lock_or_no_checkout(self, command: str) -> None:
        with mock.patch.object(vaultlib, "LOCK_SECONDS", 0.1):
            with vaultlib.handoffs_lock(vaultlib.handoff_settings(self.vault)):
                self.check("A8", command, self.run_command(command), "another handoff command")
        self.assertEqual(self.everything(), self.before)
        git(self.handoffs, "checkout", "--quiet", "-b", "draft")
        self.check("A8", command, self.run_command(command), "draft")

    @each(*COMMANDS)
    def test_a8_the_disk_is_full(self, command: str) -> None:
        real = publish._write_file

        def full(path: Path, data: bytes) -> None:
            if path.name.startswith("new-"):
                raise OSError(28, "No space left on device")
            real(path, data)

        with mock.patch.object(publish, "_write_file", full):
            self.check("A8", command, self.run_command(command), "No space")
        self.assertEqual(self.everything(), self.before)

    @each(*COMMANDS)
    def test_b1_published(self, command: str) -> None:
        self.check("B1", command, self.run_command(command))
        self.assertEqual(self.on_remote(self.name), self.path.read_text())

    @each(*COMMANDS)
    def test_b2_published_and_another_record_has_a_problem(self, command: str) -> None:
        with self.cause("B2"):
            self.check("B2", command, self.run_command(command), "note:", "held.md", "conflict")
        self.assertEqual(self.on_remote(self.name), self.path.read_text())

    def saved_not_published(case: str, *words: str):  # noqa: N805 - it makes test methods
        @each(*COMMANDS)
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

    @each("set")
    def test_a6_a_person_edited_the_same_field(self, command: str) -> None:
        self.path.write_text(self.path.read_text().replace("status: to-do", "status: done"))
        self.before = self.everything()
        self.check("A6", command, self.run_command(command), "status")
        self.assertEqual(self.everything(), self.before)

    @each("set")
    def test_b10_another_edit_of_a_person(self, command: str) -> None:
        self.path.write_text(self.path.read_text() + "my note\n")
        self.check("B10", command, self.run_command(command), "loreloom sync")
        self.assertIn("my note", self.path.read_text())
        self.assertNotIn("my note", self.on_remote(self.name))

    @each(*COMMANDS)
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


class ZCompletenessTests(unittest.TestCase):
    """It runs last, because its name is last in this module."""

    # The isolation tests cover A1. A6 of `add` is an address in use. A work item has no A7.
    # B10 of `add` is a duplicate that the remote shows later; the sync tests cover it.
    ELSEWHERE = {("A1", "add"), ("A1", "set"), ("A7", "add"), ("A7", "set"), ("B10", "add")}

    @unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
    def test_each_row_has_a_test_for_both_commands(self) -> None:
        if not COVERED:
            self.skipTest("the other classes of this module did not run")
        rows = {(case, command) for case in shared.results.CASES for command in COMMANDS
                if shared.results.TABLE[case]["session"] is not None}
        self.assertEqual(sorted(rows - COVERED - self.ELSEWHERE), [])


if __name__ == "__main__":
    unittest.main()
