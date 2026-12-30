"""The dashboard shows the work items and the handoffs in Obsidian, with core plugins only."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts import doctor_vault, records, work_items

from tests.vault_fixtures import make_vault, write

REPOSITORY = Path(__file__).resolve().parents[1]
RECENT = 'date(completed) > now() - "30 days"'


def load(name: str) -> dict:
    return yaml.safe_load((REPOSITORY / name).read_text(encoding="utf-8"))


class ViewTests(unittest.TestCase):
    """Task 3.11 opens these files in the real Obsidian. This test reads them as YAML."""

    def setUp(self) -> None:
        self.items = load("Work items.base")
        self.handoffs = load("Handoffs.base")
        self.views = {view["name"]: view for base in (self.items, self.handoffs) for view in base["views"]}

    def test_the_views_and_their_types(self) -> None:
        self.assertEqual({name: view["type"] for name, view in self.views.items()}, {
            "Board": "kanban", "In progress": "table", "Done": "table", "By product": "table",
            "To repair": "table", "Open sessions": "table", "Bot runs": "table"})
        self.assertEqual([view["name"] for view in self.items["views"]][0], "Board")

    def test_the_board_has_the_four_columns_and_the_card_fields(self) -> None:
        board = self.views["Board"]
        self.assertEqual(board["groupBy"], {"property": "note.status", "direction": "ASC"})
        self.assertEqual(board["groupOrder"], list(work_items.STATUSES))
        self.assertEqual(board["order"], [
            f"note.{name}" for name in (
                "title", "product", "component", "assignee", "tracker", "updated")])
        # A card that a person moves to Done has no date before the next sync.
        self.assertEqual(board["filters"], {
            "or": ['status != "done"', "!completed", RECENT]})

    def test_each_view_of_the_items(self) -> None:
        self.assertEqual(self.items["filters"], {"and": [
            'file.inFolder("Handoffs/work-items")', 'file.ext == "md"']})
        progress = self.views["In progress"]
        self.assertEqual(progress["filters"], {
            "or": ['status == "in-progress"', 'status == "blocked"']})
        self.assertIn("formula.stale", progress["order"])
        self.assertIn("note.blocked_by", progress["order"])
        self.assertEqual(self.items["formulas"], {
            "stale": 'if(date(updated) < now() - "7 days", "stale", "")'})
        self.assertEqual(self.items["properties"]["formula.stale"], {"displayName": "Stale"})
        done = self.views["Done"]
        self.assertEqual(done["filters"], {"and": [
            'status == "done"', {"or": ["!completed", RECENT]}]})
        self.assertIn("note.result", done["order"])
        self.assertEqual(done["sort"], [{"property": "note.completed", "direction": "DESC"}])
        product = self.views["By product"]
        self.assertEqual(product["groupBy"]["property"], "note.product")
        self.assertNotIn("filters", product)
        self.assertIn("note.status", product["order"])

    def test_an_item_with_a_wrong_status_is_in_the_repair_view(self) -> None:
        listed = ", ".join(f'"{status}"' for status in work_items.STATUSES)
        self.assertEqual(self.views["To repair"]["filters"], f"![{listed}].contains(status)")
        self.assertIn("file.name", self.views["To repair"]["order"])

    def test_the_views_of_the_handoffs(self) -> None:
        self.assertEqual(self.handoffs["filters"], {"and": [
            'type == "handoff"', 'status != "closed"']})
        for name, folder, group in (("Open sessions", "projects", None), ("Bot runs", "bots", "note.bot")):
            view = self.views[name]
            self.assertEqual(view["filters"], f'file.inFolder("Handoffs/{folder}")')
            self.assertEqual(view.get("groupBy", {}).get("property"), group)
            self.assertIn("note.status", view["order"])

    def test_each_view_names_only_known_fields(self) -> None:
        handoff = json.loads((REPOSITORY / "schemas/handoff.schema.json").read_text(encoding="utf-8"))
        known = {"file.name", "formula.stale"} | {f"note.{name}" for name in records.ITEM_FIELDS} | {
            f"note.{name}" for part in ("common", "session", "run")
            for name in handoff["$defs"][part]["properties"]}
        for name, view in self.views.items():
            for column in view["order"]:
                with self.subTest(view=name, column=column):
                    self.assertIn(column, known)


class PageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.page = (REPOSITORY / "Dashboard.md").read_text(encoding="utf-8")

    def test_the_page_shows_each_view(self) -> None:
        shown = re.findall(r"^!\[\[([^\]#]+)#([^\]]+)\]\]$", self.page, re.MULTILINE)
        expected = [(name, view["name"]) for name in ("Work items.base", "Handoffs.base")
                    for view in load(name)["views"]]
        self.assertEqual(sorted(shown), sorted(expected))
        self.assertEqual(shown[0], ("Work items.base", "Board"))

    def test_the_page_says_what_it_shows(self) -> None:
        for words in ("this computer", "loreloom sync", "docs/DASHBOARD.md"):
            self.assertIn(words, self.page)

    def test_only_a_core_plugin_is_necessary(self) -> None:
        plugins = json.loads((REPOSITORY / ".obsidian/core-plugins.json").read_text(encoding="utf-8"))
        self.assertIs(plugins["bases"], True)
        self.assertFalse((REPOSITORY / ".obsidian/community-plugins.json").exists())
        self.assertNotIn("```dataview", self.page)


class DoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = make_vault(Path(temporary.name).resolve() / "vault")

    def check(self) -> tuple[str, str]:
        found = doctor_vault._dashboard_check(self.vault)
        self.assertEqual(found.name, "dashboard")
        return found.status, found.detail

    def test_the_doctor_checks_the_plugin_and_the_files(self) -> None:
        # A vault from before the dashboard stays as it is.
        self.assertEqual(self.check()[0], "PASS")
        shutil.copy(REPOSITORY / "Dashboard.md", self.vault)
        self.assertEqual(self.check()[0], "WARN")
        for name in ("Work items.base", "Handoffs.base"):
            self.assertIn(name, self.check()[1])
            shutil.copy(REPOSITORY / name, self.vault)
        self.assertIn("Bases", self.check()[1])
        for text, status in (('{"bases": false}', "WARN"), ("broken", "WARN"),
                             ('{"bases": true}', "PASS"), ('["bases"]', "PASS")):
            write(self.vault, ".obsidian/core-plugins.json", text)
            self.assertEqual(self.check()[0], status, text)

    def test_the_shipped_vault_has_the_dashboard(self) -> None:
        self.assertEqual(doctor_vault._dashboard_check(REPOSITORY).status, "PASS")
        self.assertIn("dashboard", [check.name for check in doctor_vault.core_checks(REPOSITORY)])


if __name__ == "__main__":
    unittest.main()
