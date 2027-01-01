"""The dashboard shows the work items and the handoffs in Obsidian, with core plugins only."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

import yaml

from scripts import board_chart, doctor_vault, records, work_items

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
            "Board": "kanban", "Counts": "table", "In progress": "table", "Done": "table",
            "By product": "table", "To repair": "table", "Open sessions": "table",
            "Bot runs": "table"})
        self.assertEqual([view["name"] for view in self.items["views"]][0], "Board")

    def test_the_board_has_the_four_columns_and_the_card_fields(self) -> None:
        board = self.views["Board"]
        self.assertEqual(board["groupBy"], {"property": "status", "direction": "ASC"})
        self.assertEqual(board["groupOrder"], list(work_items.STATUSES))
        self.assertEqual(board["order"], [
            "formula.card", "product", "component", "assignee", "tracker", "updated"])
        # A card that a person moves to Done has no date before the next sync.
        self.assertEqual(board["filters"], {
            "and": [f'if(status == "done" && completed, {RECENT}, true)']})
        self.assertEqual(list(board_chart.COLUMNS), board["groupOrder"])
        colors = self.items["formulas"]["color"]
        for status, (_, color) in board_chart.COLUMNS.items():
            self.assertIn(color, colors)
            if status != "done":
                self.assertIn(f'status == "{status}", "{color}"', colors)
        self.assertIn("escapeHTML(if(title, title, file.name)", self.items["formulas"]["card"])

    def test_the_counts_use_the_rules_of_the_board(self) -> None:
        counts, board = self.views["Counts"], self.views["Board"]
        for key in ("filters", "groupBy", "groupOrder"):
            self.assertEqual(counts[key], board[key], key)
        # Each card on the board has a status. So this summary is the count of a group.
        self.assertEqual(counts["summaries"], {"status": "Filled"})
        self.assertEqual(counts["order"], ["formula.card", "status"])

    def test_each_view_of_the_items(self) -> None:
        self.assertEqual(self.items["filters"], {"and": [
            'file.inFolder("Handoffs/work-items")', 'file.ext == "md"']})
        progress = self.views["In progress"]
        self.assertEqual(progress["filters"], {
            "or": ['status == "in-progress"', 'status == "blocked"']})
        self.assertIn("formula.stale", progress["order"])
        self.assertIn("blocked_by", progress["order"])
        self.assertEqual(self.items["formulas"]["stale"],
                         'if(date(updated) < now() - "7 days", "stale", "")')
        self.assertEqual(self.items["properties"]["formula.stale"], {"displayName": "Stale"})
        done = self.views["Done"]
        self.assertEqual(done["filters"], {"and": [
            'status == "done"', f"if(completed, {RECENT}, true)"]})
        self.assertIn("result", done["order"])
        self.assertEqual(done["sort"], [{"property": "completed", "direction": "DESC"}])
        product = self.views["By product"]
        self.assertEqual(product["groupBy"]["property"], "product")
        self.assertNotIn("filters", product)
        self.assertIn("status", product["order"])

    def test_an_item_with_a_wrong_status_is_in_the_repair_view(self) -> None:
        listed = ", ".join(f'"{status}"' for status in work_items.STATUSES)
        self.assertEqual(self.views["To repair"]["filters"], f"![{listed}].contains(status)")
        self.assertIn("file.name", self.views["To repair"]["order"])

    def test_the_views_of_the_handoffs(self) -> None:
        self.assertEqual(self.handoffs["filters"], {"and": [
            'type == "handoff"', 'status != "closed"']})
        for name, folder, group in (("Open sessions", "projects", None), ("Bot runs", "bots", "bot")):
            view = self.views[name]
            self.assertEqual(view["filters"], f'file.inFolder("Handoffs/{folder}")')
            self.assertEqual(view.get("groupBy", {}).get("property"), group)
            self.assertIn("status", view["order"])

    def test_each_view_names_only_known_fields(self) -> None:
        handoff = json.loads((REPOSITORY / "schemas/handoff.schema.json").read_text(encoding="utf-8"))
        known = {"file.name", "formula.stale", "formula.card"} | {*records.ITEM_FIELDS} | {
            name for part in ("common", "session", "run")
            for name in handoff["$defs"][part]["properties"]}
        for name, view in self.views.items():
            for column in view["order"]:
                with self.subTest(view=name, column=column):
                    self.assertIn(column, known)

    def test_the_files_have_the_form_that_obsidian_writes(self) -> None:
        """Else each person who opens a view gets a changed file in Git."""
        for view in self.views.values():
            columns = [*view["order"], *(sort["property"] for sort in view.get("sort", []))]
            columns += [view["groupBy"]["property"]] if "groupBy" in view else []
            columns += view.get("summaries", [])
            self.assertEqual([name for name in columns if name.startswith("note.")], [])
        for name in ("app.json", "core-plugins.json"):
            text = (REPOSITORY / ".obsidian" / name).read_text(encoding="utf-8")
            self.assertEqual(text, json.dumps(json.loads(text), indent=2))


class PageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.page = (REPOSITORY / "Dashboard.md").read_text(encoding="utf-8")

    def test_the_page_shows_each_view(self) -> None:
        shown = re.findall(r"^!\[\[([^\]#]+)#([^\]]+)\]\]$", self.page, re.MULTILINE)
        expected = [(name, view["name"]) for name in ("Work items.base", "Handoffs.base")
                    for view in load(name)["views"]]
        self.assertEqual(sorted(shown), sorted(expected))
        self.assertEqual(shown[:2], [("Work items.base", "Counts"), ("Work items.base", "Board")])
        # Only two columns fit on the page. So a link opens the board in full width.
        self.assertIn("[Open the board in full width](Work%20items.base#Board)", self.page)

    def test_the_page_says_what_it_shows(self) -> None:
        for words in ("this computer", "loreloom sync", "docs/DASHBOARD.md"):
            self.assertIn(words, self.page)

    def test_only_a_core_plugin_is_necessary(self) -> None:
        plugins = json.loads((REPOSITORY / ".obsidian/core-plugins.json").read_text(encoding="utf-8"))
        self.assertIs(plugins["bases"], True)
        self.assertFalse((REPOSITORY / ".obsidian/community-plugins.json").exists())
        self.assertNotIn("```dataview", self.page)

    def test_the_page_needs_no_file_that_git_ignores(self) -> None:
        """A copy of the vault from Git has no local chart. Obsidian counts the cards itself."""
        self.assertNotIn(board_chart.NAME, self.page)
        self.assertNotIn("```base", self.page)
        # `loreloom work chart` still writes the chart on this computer.
        self.assertIn("/" + board_chart.NAME, (REPOSITORY / ".gitignore").read_text().splitlines())


class ChartTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)

    def test_chart_counts_exact_status_and_the_board_window_before_sync(self) -> None:
        for i, fields in enumerate([
            "status: to-do", "status: blocked", "status: in-progress", "status: done",
            "status: done\ncompleted: 2026-11-30T12:00:01Z",
            "status: done\ncompleted: 2026-11-30T12:00:00Z",
            'status: done\ncompleted: "2026-11-30T19:00:00+08:00"',
            'status: "done "', "status: [blocked]", "status: done\ncompleted: bad", "title: none",
        ]):
            write(self.root, f"Handoffs/work-items/{i}.md", f"---\n{fields}\n---\n")
        write(self.root, "Handoffs/projects/x.md", "---\nstatus: blocked\n---\n")
        self.assertEqual(board_chart.counts(self.root, self.now), {
            "to-do": 1, "in-progress": 1, "blocked": 1, "done": 2})

    def test_proportions_and_empty_columns(self) -> None:
        for counts in [(15, 7, 4, 8), (0, 0, 0, 0), (0, 1, 0, 0)]:
            cards = Counter(dict(zip(work_items.STATUSES, counts, strict=True)))
            svg = ElementTree.fromstring(board_chart.render(cards, self.now))
            angles = [float(c.get("stroke-dasharray").split()[0])
                      for c in svg.findall(".//{*}circle[@stroke-dasharray]")]
            self.assertEqual(len(angles), sum(bool(n) for n in counts))
            self.assertAlmostEqual(sum(angles), 100 if sum(counts) else 0, places=5)
            self.assertEqual([t.text for t in svg.findall(".//{*}tspan")],
                             [f"{n / (sum(counts) or 1):.1%}" for n in counts])

    def test_foreign_files_and_links_stay_untouched(self) -> None:
        path = self.root / board_chart.NAME
        path.write_text("owner")
        with self.assertRaises(board_chart.vaultlib.ToolError):
            board_chart.refresh(self.root)
        self.assertEqual(path.read_text(), "owner")
        dest = path.rename(self.root / "original.svg")
        try:
            path.symlink_to(dest)
        except OSError:
            self.skipTest("cannot make a symlink")
        with self.assertRaises(board_chart.vaultlib.ToolError):
            board_chart.refresh(self.root)
        self.assertTrue(path.is_symlink())
        self.assertEqual(dest.read_text(), "owner")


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
