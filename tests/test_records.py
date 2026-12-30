"""One module reads, checks, changes, and shows handoff records."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from scripts import publish, records, registry, validate_vault, vaultlib

from tests.vault_fixtures import (
    HANDOFF_CONFIG, git, handoff, make_repository, make_vault, write,
)

REPOSITORY = Path(__file__).resolve().parents[1]
SESSION = "projects/demo/1.md"
RUN = "bots/demo-bot/1.md"
SECRET = "gh" + "p_" + "Ab3" * 12
MAIL = "demo" + "@" + "example.invalid"


def run_handoff(**options: str) -> str:
    return handoff("Run", kind="run", owner="demo-bot", **options)


ITEM_ID = "20261228T101500Z-login-page-3f9a1c2e"
ITEM = f"work-items/{ITEM_ID}.md"


def work_item(**fields: object) -> str:
    """Render a valid work item. A field with the value None is left out."""
    values = {
        "type": "work-item", "id": ITEM_ID, "title": "Login page", "status": "to-do",
        "product": "shop", "created": "2026-12-28T10:15:00Z", "updated": "2026-12-28T11:02:00Z",
    } | fields
    lines = [f"{name}: {vaultlib.json_text(value)}\n"
             for name, value in values.items() if value is not None]
    return f"---\n{''.join(lines)}---\n\n# Login page\n"


class ProblemTests(unittest.TestCase):
    def test_a_good_record_has_no_problem(self) -> None:
        self.assertEqual(records.problems(SESSION, handoff("Good")), [])
        self.assertEqual(records.problems(RUN, run_handoff()), [])
        self.assertEqual(records.problems(SESSION, "\ufeff" + handoff("With a mark")), [])
        self.assertEqual(
            records.problems(SESSION, handoff("Lines").replace("\n", "\r\n").encode()), [])

    def test_the_validator_reports_the_same_problems(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        vault = make_vault(Path(temporary.name).resolve() / "vault")
        write(vault, "schemas/handoff.schema.json",
              (REPOSITORY / "schemas/handoff.schema.json").read_text(encoding="utf-8"))
        good = handoff("Good")
        cases = {
            SESSION: good.replace("status: open", "status: done").encode(),
            "projects/demo/2.md": good.replace("agent: ", "old: ").encode(),
            "projects/demo/3.md": b"no frontmatter\n",
            "projects/demo/4.md": b"---\ntype: handoff\n\xff\n---\n",
            "projects/demo/5.md": b"---\ntype: [\n---\n",
            "projects/demo/6.md": run_handoff().encode(),
            "projects/other/7.md": good.encode(),
            "projects/demo/8.md": good.replace("type: ", "bot: x\ntype: ", 1).encode(),
            "projects/loose.md": good.encode(),
            "projects/demo/deep/9.md": good.encode(),
            "projects/demo/10.md": good.encode(),
            RUN: run_handoff().replace("run_id: ", "old: ").encode(),
            "bots/demo-bot/2.md": run_handoff(created="2026-13-45T99:00:00Z").encode(),
        }
        for name, data in cases.items():
            path = vault / "Handoffs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        with mock.patch.object(validate_vault, "ROOT", vault):
            errors = validate_vault.handoff_errors()
        expected = [
            f"Handoffs/{name}: {problem}" for name, data in cases.items()
            for problem in records.problems(name, data)
        ]
        self.assertEqual(sorted(errors), sorted(expected))
        self.assertEqual(len({error.split(": ")[0] for error in errors}), len(cases) - 1)

    def test_a_problem_names_the_field_and_the_rule(self) -> None:
        (problem,) = records.problems(
            SESSION, handoff("Bad").replace("commit: 0123abc", "commit: main"))
        self.assertTrue(problem.startswith("commit: "), problem)

    def test_a_value_that_contains_itself_is_a_problem_and_no_crash(self) -> None:
        text = handoff("T").replace("status: open", "status: open\nextra: &tag [*tag]")
        self.assertIn("contains itself", " ".join(records.problems(SESSION, text)))

    def test_a_field_that_is_there_two_times_is_a_problem(self) -> None:
        text = handoff("T").replace("status: open", "status: open\nstatus: closed")
        for data in (text, text.encode(), "\ufeff" + text, text.replace("\n", "\r\n")):
            self.assertEqual(
                records.problems(SESSION, data),
                ["status: this field is there more than one time"])
        with self.assertRaises(records.vaultlib.ToolError):
            records.change(text, {"status": "closed"})

    def test_only_a_record_or_a_keep_file_belongs_in_the_branch(self) -> None:
        for name, kind in (
            (SESSION, "record"), (RUN, "record"), ("projects/.keep", "keep"),
            ("bots/.keep", "keep"), ("projects/demo/.keep", None), ("README.md", None),
            ("projects/demo/image.png", None), ("projects/loose.md", None),
            ("projects/demo/deep/1.md", None), ("Wiki/demo/1.md", None),
            (ITEM, "record"), ("work-items/shop/1.md", None), ("work-items/1.txt", None),
        ):
            with self.subTest(name=name):
                self.assertEqual(records.kind(name), kind)


class WorkItemTests(unittest.TestCase):
    DONE = {"status": "done", "completed": "2026-12-28T12:00:00Z", "result": "Released."}
    WORK = registry.VaultConfig(kind="work", reviewers=("mei",))

    def problems(self, config: registry.VaultConfig | None = None, **fields: object) -> list[str]:
        return records.problems(ITEM, work_item(**fields), config=config)

    def test_each_optional_field_and_status(self) -> None:
        for fields in (
            {}, self.DONE, {"status": "in-progress"},
            {"status": "blocked", "blocked_by": "The price list is missing"},
            {"component": "web", "assignee": "noor", "updated_by": "mei", "summary": "茶" * 200,
             "tracker": "https://tracker.example.com/browse/SHOP-42?focusedId=7&issueKey=SHOP-42"},
            self.DONE | {"result": "x" * 200},
            {"links": ["https://git.example.com/shop/web/pull/7", "Wiki/concepts/Login.md",
                       "[[Wiki/concepts/Login|the page]]", "Handoffs/projects/web/1.md"]},
            {"tags": ["ui"], "due": "2026-12-30", "estimate": 3},  # Fields of the person.
            {"assignee": "", "links": [], "tracker": ""},  # Obsidian leaves an empty property.
        ):
            with self.subTest(fields=fields):
                self.assertEqual(self.problems(**fields), [])
        self.assertEqual(records.problems(
            ITEM, work_item(tracker="X").replace('"X"', "")), [])  # The same, as null.

    def test_each_broken_rule_names_its_field(self) -> None:
        for name, fields in (
            ("type", {"type": "handoff"}), ("id", {"id": "other"}), ("id", {"id": None}),
            ("title", {"title": ""}), ("title", {"title": None}), ("title", {"title": 7}),
            ("status", {"status": "open"}), ("status", {"status": None}),
            ("product", {"product": None}), ("product", {"product": "a/b"}),
            ("product", {"product": ""}), ("component", {"component": ["web"]}),
            ("created", {"created": "2026-12-28"}), ("created", {"created": None}),
            ("updated", {"updated": "2026-12-28T10:15:00+08:00"}), ("updated", {"updated": None}),
            ("assignee", {"assignee": 3}), ("updated_by", {"updated_by": "a/b"}),
            ("summary", {"summary": "x" * 201}),
            ("blocked_by", {"status": "blocked"}),
            ("blocked_by", {"status": "blocked", "blocked_by": ""}),
            ("result", self.DONE | {"result": None}), ("result", self.DONE | {"result": "x" * 201}),
            ("completed", self.DONE | {"completed": None}),
            ("completed", self.DONE | {"status": "to-do"}),
            ("completed", self.DONE | {"completed": "today"}),
            ("links", {"links": "https://example.com/1"}), ("links.0", {"links": ["text"]}),
            ("links", {"links": ["https://example.com/1"] * 2}),
        ):
            with self.subTest(name=name, fields=fields):
                found = self.problems(**fields)
                self.assertEqual(len(found), 1, found)
                self.assertTrue(re.match(rf"(?:{re.escape(name)}: |frontmatter: '{name}')", found[0]), found)

    def test_the_file_name_is_the_id_and_the_folder_is_flat(self) -> None:
        self.assertEqual(records.problems("work-items/other.md", work_item()),
                         ["id: must match the name of the file 'other'"])
        for name in ("work-items/shop/1.md", "work-items/1.txt"):
            self.assertEqual(records.problems(name, work_item()),
                             ["a work item must be directly in work-items/"])
        text = work_item().replace("status:", "status: done\nstatus:")
        self.assertIn("status: this field is there more than one time", records.problems(ITEM, text))

    def test_a_tracker_address_holds_no_access(self) -> None:
        for address in (
            "http://tracker.example.com/1", "tracker.example.com/1", "https://", "https:///1",
            "https://mei@tracker.example.com/1", "https://mei:word@tracker.example.com/1",
            "https://@tracker.example.com/1", "https://tracker.example.com/1 2",
            "https://tracker.example.com/1?token=abc", "https://tracker.example.com/1?a=b&Key=abc",
            "https://tracker.example.com/1?access_token=abc", "https://tracker.example.com/1?apiKey=a",
            "https://tracker.example.com/1#private-token=abc", "https://tracker.example.com/1?sig=a",
            "https://tracker.example.com/1?password=", "https://[tracker/1",
            *(f"https://tracker.example.com/1?{name}=abc" for name in (
                "x-api-key", "github_token", "user_token", "csrf_token", "secret_key", "share_key",
                "access_key_id", "sessionid", "passcode", "X-Amz-Signature", "Authorization",
                "a=1;token", "%74oken", "keys")),
            "https://tracker.example.com/1#token=abc?x=1", "https://tracker.example.com/1#/a&jwt=abc",
        ):
            with self.subTest(address=address):
                (found,) = self.problems(tracker=address)
                self.assertTrue(found.startswith("tracker: "), found)
                self.assertNotIn("word", found.replace("password", ""))
                self.assertNotIn("abc", found)
        (found,) = self.problems(links=["https://git.example.com/1?token=abc"])
        self.assertTrue(found.startswith("links.0: "), found)
        self.assertNotIn("abc", found)

    def test_an_address_of_a_tracker_is_accepted(self) -> None:
        for end in ("?issueKey=SHOP-4", "?projectKey=SHOP&selectedIssue=SHOP-4", "?author=mei",
                    "#comment-1", "#token", "?q=token", "?design=1", "/token/7", "?a=b#/board?view=2",
                    "?authuser=0", "?selectedProjectKey=SHOP", "?issueKeys=SHOP-1,SHOP-2",
                    "?componentKey=shop-web", "?sprintKey=7", "?usp=sharing&authuser=1"):
            with self.subTest(end=end):
                self.assertEqual(self.problems(tracker=f"https://tracker.example.com/1{end}"), [])

    def test_an_address_is_found_next_to_each_character(self) -> None:
        address = "https://tracker.example.com/1?"
        for near in "參は茶。，「_1xZ'\"<>()[]*`|~\\=,.;:-–…é":
            with self.subTest(near=near):
                user = f"{work_item()}{near}https://mei@10.0.0.5/1"
                self.assertEqual(len(records.problems(ITEM, user)), 1)
                for field, codes in (("token=abc", "2"), ("a=1&key=SHOP&title=Design+notes", "2"),
                                     (f"q={near}&token=abc", "2"), (f"token={SECRET}", "4"),
                                     ("projectKey=SHOP&selectedIssue=SHOP-4", "0")):
                    text = f"{work_item()}{near}{address}{field}{near}"
                    try:
                        records.require_clean(ITEM, text)
                        code = "2" if records.problems(ITEM, text) else "0"
                    except vaultlib.ToolError:
                        code = "4"
                    self.assertEqual(code, codes, text)
                    self.assertEqual(records.hides(text), code != "0")

    def test_a_route_with_a_port_is_no_password(self) -> None:
        text = work_item() + "https://a.example.com:443?view=1#/issueKey=a@b"
        records.require_clean(ITEM, text)
        self.assertEqual(records.problems(ITEM, text), [])

    def test_a_message_names_the_form_and_no_expression(self) -> None:
        for fields, place, words in (
            ({"product": ""}, "product", "not empty"), ({"created": "2026-12-28"}, "created", "such as 2026"),
            ({"links": ["Sources/a.md"]}, "links.0", "https address"),
        ):
            (found,) = self.problems(**fields)
            self.assertTrue(found.startswith(f"{place}: "), found)
            self.assertIn(words, found)
            self.assertNotIn("^", found)

    def test_frontmatter_that_breaks_the_reader(self) -> None:
        for value in ("!!timestamp abc", "&a [*a]", "[" * 4000, "[" * 900 + "]" * 900,
                      "[" * 600 + "]" * 600):
            with self.subTest(value=value[:9], size=len(value)):
                text = work_item().replace("title:", f"tags: {value}\ntitle:")
                # Deep brackets are a valid value. Only an error of the tool is wrong.
                self.assertLessEqual(len(records.problems(ITEM, text)), 1)
                try:
                    records.change_item(text, {"assignee": "ada"})
                except vaultlib.ToolError:
                    pass

    def test_a_line_with_a_hash_in_a_text_is_a_part_of_it(self) -> None:
        for value in ("|\n  Fix the bug\n  #123", '"Fix the bug\n  #123"', ">\n  Fix\n  # it"):
            with self.subTest(value=value):
                text = work_item().replace('status: "to-do"', f'status: "to-do"\nsummary: {value}')
                for update in ("Clean", None):
                    new = records.change_item(text, {"summary": update})
                    self.assertNotIn("#", new.partition("\n---\n")[0], new)
                    self.assertEqual(records.read(new)[0].get("summary"), update)

    def test_the_settings_of_the_vault_add_two_rules(self) -> None:
        self.assertEqual(self.problems(self.WORK), ["updated_by: a work vault requires this field"])
        self.assertEqual(self.problems(self.WORK, updated_by="mei"), [])
        required = registry.VaultConfig(tracker="required")
        for fields in ({}, {"tracker": ""}):
            self.assertEqual(self.problems(required, **fields),
                             ["tracker: this vault requires an address"])
        self.assertEqual(self.problems(required, tracker="https://tracker.example.com/1"), [])

    def test_a_secret_or_personal_data_is_refused_in_each_place(self) -> None:
        names = ("title", "product", "component", "assignee", "updated_by", "tracker", "links",
                 "result", "blocked_by", "summary", "completed", "of_a_person", "allowed_patterns")
        for name in names:
            for value in (SECRET, MAIL):
                with self.subTest(name=name, value=value[:3]):
                    text = work_item(allowed_patterns=["email"], **{name: [value]}) if (
                        name != "allowed_patterns") else work_item(allowed_patterns=["email", value])
                    with self.assertRaises(vaultlib.ToolError) as caught:
                        records.require_clean(ITEM, text)
                    self.assertEqual(caught.exception.code, 4)
                    self.assertNotIn(value, str(caught.exception))
        with self.assertRaisesRegex(vaultlib.ToolError, "^refused: the staged version holds"):
            records.require_clean(ITEM, "type: [note\nallowed_patterns: [email]\n" + MAIL, "the staged version")
        body = work_item(allowed_patterns=["email"]) + MAIL
        # The place decides too, because a record can say that it is a handoff.
        for text in (body, body.replace("work-item", "handoff")):
            with self.assertRaises(vaultlib.ToolError):
                records.require_clean(ITEM, text)

    def test_a_problem_never_repeats_a_secret(self) -> None:
        (found,) = self.problems(status=SECRET)
        self.assertEqual(found, "status: [已遮罩]")

    def test_a_new_id_is_never_one_that_is_taken(self) -> None:
        now, taken = datetime(2026, 12, 28, 10, 15, tzinfo=timezone.utc), set()
        for number in range(1000):
            name = records.new_item_id("Login page", now, taken.__contains__)
            self.assertRegex(name, r"^20261228T101500Z-login-page-[0-9a-f]{8}$")
            taken.add(name)
        self.assertEqual(len(taken), 1000)
        with mock.patch.object(records.secrets, "token_hex", side_effect=["aa", "aa", "bb"]):
            first = records.new_item_id("茶", now, lambda _name: False)
            self.assertEqual(first, "20261228T101500Z-item-aa")
            self.assertEqual(records.new_item_id("茶", now, first.__eq__), "20261228T101500Z-item-bb")
        long = records.new_item_id("A very long title of a work item " * 9, now, taken.__contains__)
        self.assertLess(len(long), 80)
        self.assertNotIn("--", long)


class WorkItemChangeTests(unittest.TestCase):
    # Obsidian writes properties like this: no quotes, lists with one line for each value.
    OBSIDIAN = f"""---
type: work-item
due: 2026-12-30
title: "Login: page"
status: in-progress
id: {ITEM_ID}
product: shop
assignee:
created: 2026-12-28T10:15:00Z
updated: 2026-12-28T11:02:00Z
updated_by: mei
links:
  - "[[Wiki/concepts/Login]]"
  - https://git.example.com/shop/web/pull/7
tags:
  - ui
  - "2026"
estimate: 1.5
is_public: false
note: |
  Two lines
  of a person
nested:
  a: [1, null]
---

# Login page

  Text of a person  \r
status: open
"""

    def test_the_values_of_a_person_stay(self) -> None:
        self.assertEqual(records.problems(ITEM, self.OBSIDIAN), [])
        before, body, _problem = records.read(self.OBSIDIAN)
        new = records.change_item(self.OBSIDIAN, {
            "status": "done", "completed": "2026-12-29T08:00:00Z", "result": "茶: ready",
            "updated": "2026-12-29T08:00:00Z"})
        self.assertEqual(records.problems(ITEM, new), [])
        after, new_body, _problem = records.read(new)
        self.assertEqual(new_body, body)
        changed = {"status", "completed", "result", "updated", "assignee"}
        self.assertEqual({name: value for name, value in after.items() if name not in changed},
                         {name: value for name, value in before.items() if name not in changed})
        self.assertNotIn("assignee", after)  # It had no value.
        old, changed = (text.partition("\n---\n")[0].splitlines() for text in (self.OBSIDIAN, new))
        wanted = [{"status": "status: done", "updated": "updated: 2026-12-29T08:00:00Z"}.get(
            line.partition(":")[0], line) for line in old if line != "assignee:"]
        self.assertEqual(changed, [
            *wanted, "completed: 2026-12-29T08:00:00Z", 'result: "茶: ready"'])
        self.assertEqual(records.change_item(new, {}), new)

    def test_comments_and_the_order_stay(self) -> None:
        text = work_item().replace('type: "work-item"', "# first\ndue: 2026-12-31\ntype: work-item").replace(
            'status: "to-do"', "status: to-do  # moved today\nlinks:\n  - Wiki/a/b.md\n\n# about it\n")
        for changed in (text, text.replace("\n", "\r\n")):
            new = records.change_item(changed, {"status": "in-progress", "links": ["Wiki/c.md"]})
            self.assertEqual(new.replace("\r\n", "\n"), text.replace("status: to-do", "status: in-progress").replace(
                "links:\n  - Wiki/a/b.md", 'links: ["Wiki/c.md"]'))
            self.assertEqual(new.count("\r"), new.count("\n") if "\r" in changed else 0)
            new = records.change_item(changed, {"links": None})
            self.assertNotIn("links", new)
            self.assertIn("# about it", new)

    def test_forms_that_cannot_be_changed_in_their_place(self) -> None:
        fields, _body, _problem = records.read(work_item())
        fields = records.normalize_yaml_scalars(fields)
        for block in (json.dumps(fields), "\n".join(
                f"? {name}\n: {json.dumps(value)}" for name, value in fields.items())):
            new = records.change_item(f"---\n{block}\n---\n\nText\n", {"status": "in-progress"})
            self.assertEqual(records.normalize_yaml_scalars(records.read(new)[0])["status"], "in-progress")
            self.assertTrue(new.endswith("---\n\nText\n"))
            self.assertEqual(records.problems(ITEM, new), [])

    def test_a_wrong_value_of_a_plain_field_stays(self) -> None:
        for value in ("", " true", ' "true"', ' "in: progress"', " 123", ' "123"', " null", " [a]"):
            text = work_item().replace('status: "to-do"', f"status:{value}")
            new = records.change_item(text, {"summary": "S"})
            self.assertEqual(records.read(new)[0]["status"], records.read(text)[0]["status"])
            self.assertTrue(records.problems(ITEM, new)[0].startswith("status: "), value)
        for value in ("true", "in: progress", "123", "no", "", "A"):
            line = records._line("status", value)
            self.assertEqual(records.read(f"---\n{line}\n---\n")[0], {"status": value})

    def test_no_problem_repeats_a_secret(self) -> None:
        short = "https://git.example.com/1?token=shorttok"
        for old, new in (
            ('status: "to-do"', f"status: {short}"),
            ('status: "to-do"', f"status: to-do\nlinks: [{short}, {short}]"),
            ('status: "to-do"', f"status: to-do\n{SECRET}: 1\n{SECRET}: 2"),
            ("title:", f"title: !!python/object:{SECRET} x\nsummary:"),
        ):
            with self.subTest(new=new):
                found = " ".join(records.problems(ITEM, work_item().replace(old, new, 1)))
                self.assertIn(vaultlib.MASK, found)
                self.assertNotIn("shorttok", found)
                self.assertNotIn(SECRET, found)
        name = f"work-items/20261228T101500Z-{SECRET}.md"
        self.assertNotIn(SECRET, " ".join(records.problems(name, work_item())))

    def test_the_port_of_https_is_the_same_address(self) -> None:
        self.assertEqual(records.normal_address("https://Tracker.example.com:443/SHOP-42/"),
                         records.normal_address("https://tracker.example.com/SHOP-42"))

    def test_a_value_is_removed(self) -> None:
        for empty in (None, "", []):
            new = records.change_item(work_item(component="web", links=["Wiki/a/b.md"]),
                                      {"component": empty, "links": empty})
            self.assertEqual(new, records.change_item(work_item(), {}))

    def test_the_line_ends_and_the_mark_stay(self) -> None:
        text = "\ufeff" + work_item().replace("\n", "\r\n")
        new = records.change_item(text, {"status": "in-progress"})
        self.assertEqual(new, "\ufeff" + records.change_item(
            work_item(), {"status": "in-progress"}).replace("\n", "\r\n"))

    def test_a_record_that_cannot_be_read_is_refused(self) -> None:
        for text in ("no frontmatter\n", work_item() .replace("status:", "status: done\nstatus:")):
            with self.assertRaises(vaultlib.ToolError):
                records.change_item(text, {"status": "done"})

    def test_a_new_item_has_the_same_form(self) -> None:
        fields = {"title": "Login page", "type": "work-item", "id": ITEM_ID, "status": "to-do",
                  "product": "shop", "created": "2026-12-28T10:15:00Z",
                  "updated": "2026-12-28T11:02:00Z", "component": None}
        text = records.render(fields, "Text\n")
        self.assertEqual(records.problems(ITEM, text), [])
        self.assertTrue(text.startswith(f'---\ntype: work-item\nid: "{ITEM_ID}"\ntitle: "Login page"\n'))
        self.assertTrue(text.endswith("---\n\n# Login page\n\nText\n"))
        self.assertEqual(records.change_item(text, {}), text)


class WorkItemEngineTests(unittest.TestCase):
    """The publishing code uses the same rules, with the settings of the vault."""

    def test_a_wrong_item_is_not_published(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        settings = '[tool.loreloom.work_items]\ntracker = "required"\n' + HANDOFF_CONFIG.replace(
            "auto_push = false", "auto_push = true")
        vault = make_vault(Path(temporary.name).resolve() / "vault", settings)
        write(vault, ".gitignore", "/Handoffs/\n")
        make_repository(vault)
        git(vault, "worktree", "add", "--quiet", "--orphan", "-b", "handoffs", "Handoffs")
        path = write(vault, f"Handoffs/{ITEM}", work_item())
        with self.assertRaisesRegex(vaultlib.ToolError, "tracker: this vault requires"):
            publish.publish_files(vaultlib.handoff_settings(vault), [path], "Add")


class ScreenTests(unittest.TestCase):
    def test_every_field_and_the_body_are_read(self) -> None:
        fields = [line.partition(":")[0] for line in handoff("T").splitlines()[1:13]]
        self.assertIn("commit", fields)
        for field in fields:
            for value in (SECRET, MAIL):
                with self.subTest(field=field, value=value[:3]):
                    text = handoff("T").replace(f"\n{field}: ", f"\n{field}: {value} ", 1)
                    with self.assertRaises(records.vaultlib.ToolError) as caught:
                        records.require_clean(SESSION, text)
                    message = str(caught.exception)
                    self.assertEqual(caught.exception.code, 4)
                    line = text.splitlines().index(
                        next(item for item in text.splitlines() if value in item)) + 1
                    self.assertIn(f"in line {line}", message)
                    self.assertIn(SESSION, message)
                    self.assertIn("[已遮罩]", message)
                    self.assertNotIn(value, message)
        with self.assertRaises(records.vaultlib.ToolError):
            records.require_clean(SESSION, handoff("T", body=f"## Goal\n\n{SECRET}\n"))

    def test_a_handoff_can_allow_personal_data_and_never_a_secret(self) -> None:
        text = handoff("T", extra="allowed_patterns: [email]\n", body=f"{MAIL}\n")
        records.require_clean(SESSION, text)
        with self.assertRaises(records.vaultlib.ToolError):
            records.require_clean(SESSION, text.replace("[email]", "[phone]"))
        with self.assertRaises(records.vaultlib.ToolError):
            records.require_clean(
                SESSION, text.replace("[email]", "[email, api-key]") + SECRET)


class ChangeTests(unittest.TestCase):
    UPDATES = {"status": "picked-up", "updated": "2026-12-28T09:00:00Z", "picked_up_by": "a: b"}

    def test_every_other_byte_stays(self) -> None:
        for end in ("\n", "\r\n"):
            with self.subTest(end=end):
                text = handoff("T", body="a  \n\n\nstatus: open \n").replace("\n", end)
                new = records.change(text, self.UPDATES)
                self.assertEqual(
                    new, text.replace("status: open", "status: picked-up", 1).replace(
                        "updated: 2026-12-01T10:00:00Z", "updated: 2026-12-28T09:00:00Z"
                    ).replace(f"dirty: false{end}", f'dirty: false{end}picked_up_by: "a: b"{end}'))
                self.assertEqual(records.read(new)[0]["picked_up_by"], "a: b")

    def test_text_is_added_at_the_end(self) -> None:
        self.assertTrue(records.change("---\na: 1\n---\nx", {"a": "2"}, "y\n").endswith("\nx\ny\n"))

    def test_a_comment_after_a_quoted_name_stays(self) -> None:
        text = handoff("T").replace("status: open", '"status" : open  # by hand')
        self.assertIn("\nstatus: closed  # by hand\n", records.change(text, {"status": "closed"}))

    def test_frontmatter_that_cannot_be_changed_safely_is_refused(self) -> None:
        text = handoff("T").replace("status: open", "status: >\n  open")
        for wrong in (text, "no frontmatter\n", handoff("T").replace("status:", "\rstatus:")):
            with self.assertRaisesRegex(records.vaultlib.ToolError, "frontmatter"):
                records.change(wrong, self.UPDATES)


class ShownTests(unittest.TestCase):
    def test_a_value_is_one_safe_line(self) -> None:
        self.assertEqual(records.shown("a\n\x1b[31mb\u202e\tc"), "a [31mb c")
        self.assertEqual(records.shown(None), "-")
        self.assertEqual(records.shown(7), "7")
        self.assertEqual(records.shown("題" * 120), "題" * 120)
        self.assertEqual(records.shown("x" * 121), "x" * 119 + "…")
        self.assertEqual(records.shown("x" * 50, limit=10), "x" * 9 + "…")


class ImportTests(unittest.TestCase):
    def test_a_read_command_does_not_import_the_schema_package(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        vault = make_vault(root / "vault", HANDOFF_CONFIG)
        write(vault, ".gitignore", "/Handoffs/\n")
        make_repository(vault)
        git(vault, "worktree", "add", "--quiet", "--orphan", "-b", "handoffs", "Handoffs")
        write(vault, f"Handoffs/{SESSION}", handoff("T"))
        for arguments in (
            ["handoff", "pickup", f"Handoffs/{SESSION}", "--check"],
            ["recall", "search", "goal"],
        ):
            with self.subTest(arguments=arguments):
                result = subprocess.run(
                    [sys.executable, "-c",
                     "import sys\n"
                     f"sys.path.insert(0, {str(REPOSITORY / 'scripts')!r})\n"
                     "import loreloom\n"
                     f"code = loreloom.main({arguments!r})\n"
                     "sys.exit(9 if 'jsonschema' in sys.modules else code)\n"],
                    cwd=vault, capture_output=True, encoding="utf-8",
                    env=os.environ | {"LORELOOM_CONFIG_DIR": str(root / "config")},
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
