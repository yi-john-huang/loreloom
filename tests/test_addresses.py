"""The rules of an address in a work item, as one list of examples.

The promise has two parts. What the screen finds in the unchanged text never goes out, except
when it finds only the name of a field such as `projectKey`. And in doubt, only one item
waits. Most examples come from the reviews. Each new case gets a line here first.
"""

from __future__ import annotations

import itertools
import json
import random
import re
import time
import unittest
from pathlib import Path

from scripts import records, vaultlib

SECRET = "gh" + "p_" + "Ab3" * 12
T = "https://tracker.example.com/1"
# It is in the documents of a provider.
KEY = "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY"
LOGIN = "https://auth.example.com/login?redirect_uri=https://app.example.com"
SAFE = "https://wiki.example.com/view?projectKey=SHOP&selectedIssue=SHOP-4&authuser=0"
LONG = "0123456789abcdefshort"
# These are harmless, but the screen finds something in them, as in a handoff. So the item waits
# until the person puts a `/` or a space after the host. docs/DASHBOARD.md says how.
WAITING = [
    "https://tracker.example.com?view=board&owner=@mei", "https://npmjs.com?tab=packages&q=@types/node",
    "https://a.example.com:8443?view=1&mention=@team", "https://tracker.example.com?view=1#note@2",
    "https://tracker.example.com?q=is:open&assignee=@mei", "http://localhost:8080?q=1&u=@me",
    "https://10.0.0.5:8080;v=1?u=@mei", "https://[::1]?owner=@mei", f"{T}，key=SHOP，{T}?a=1&b=2",
    "請看https://tracker.example.com?projectKey=SHOP&selectedIssue=SHOP-4，聯絡@mei",
    "請看https://10.0.0.5:8443，聯絡@mei", "請看https://a.example.com，備註:見@mei",
    "詳細はhttps://a.example.com、担当:佐藤、@team", '{"url":"https://a.example.com","pkg":"@types/node"}',
    "|http://localhost:3000|@mei|", "請看**http://localhost:3000**，聯絡@mei", "(http://localhost:3000)@mei",
    "http://localhost:3000,@mei", 'url="https://a.example.com/v1";session=redis',
    f"說明：key=SHOP，{T}", f"key=SHOP,{T}", f"|key=SHOP|{T}|", "請看https://docs.example.com/deploy（例如?key=val）",
    f"{T}?origin=https://app.example.com&assignee=@mei",
    "本機測試請開http://localhost:3000並聯絡@mei確認畫面。", "本地启动http://localhost:8080后通知@mei测试。",
    "ローカル確認はhttp://localhost:3000を開いて@satoに連絡してください。",
    "請看https://tracker.example.com找@mei確認進度。", "測試站https://staging.example.com(聯絡@mei)已更新。",
    "詳細はhttps://tracker.example.comを@satoに確認お願いします。", "確認先：https://tracker.example.com・担当@sato",
    "対象：https://staging.example.com〜@sato確認中", "[staging](https://staging.example.com)@mei",
    "Preview: https://preview.example.com(@mei) looks good.", "https://staging.example.com,@mei,ready",
    "https://docs.example.com#section@v2.1", "[board](https://tracker.example.com):cc@mei",
    "https://staging.example.com:3000@mei.", f"[key=SHOP]({T})", f"[Project key: SHOP]({T})", f"key=SHOP:{T}", "|key=SHOP|status=in-progress|", f"Key：SHOP-4（{T}）", f"密碼：1Password（{T}）",
]
# 4: it looks like a secret, and the complete sync stops. 2: it can give access, and only this
# item waits. 0: it is good.
TEXTS = {
    4: [
        SECRET, f"{T}?token={LONG}", f"{T}?projectKey={SECRET}", f"請看{T}?token={SECRET}。",
        "https://mei:pw@tracker.example.com/1",
        "https://admin:1&2@10.0.0.5/1",
        "請看https://mei:pw?a&b@tracker.example.com/1",
        "'https://a.example.com/1','https://mei:pw@10.0.0.5/1'", "https://mei:8443@10.0.0.5/",
        "https://abcdefghijklmnop@10.0.0.5/x", f"{T}?token={KEY}", f"https://api.example.com/hook?secret={KEY}",
        f"https://auth.example.com/login?redirect_uri=https://app.example.com&secret={KEY}",
        f"https://api.example.com/password = {LONG}", f"secret=amqp://{LONG}",
        f"{T}?next=https://mei:pw@10.0.0.5/1", "postgresql://app:pw@db/shop",
        f"{T}?projectKey-0912345678=1",
    ],
    2: [
        # A secret that the screen finds only because the address is not divided.
        "https://admin:p'w@10.0.0.5/1", "https://admin:p\"w&x@10.0.0.5/1", "https://admin:p，w@10.0.0.5",
        "https://admin:12#x@10.0.0.5/1", "https://admin:pw#x&y@10.0.0.5:8080/b", "https://u:p;q@10.0.0.5",
        "https://abcdefgh;ijklmnopqrstu@10.0.0.5/x", "https://us#er:pw@10.0.0.5/1",
        f'{{"https://api.example.com/token": "{LONG}"}}', f"`https://api.example.com/token`: {LONG}",
        f"請看https://api.example.com/token：{LONG}",
        # The name of the field, in each place of the address.
        f"{T}?token=abc", f"{T}?key=SHOP&title=Design+notes", f"{T}?a=1;token=b", f"{T}#token=a?x=1",
        f"{T}#access_token=a", f"{T}#/a&jwt=b", f"{T};jsessionid=abc", "https://10.0.0.5;token=abc",
        f"{T}?sid=a", f"{T}?PHPSESSID=a", f"{T}?%74oken=a", f"{T}?x-api-key=a", f"{T}?github_token=a",
        "https://wiki.example.com/viewspace.action?key=SHOP", "https://例え.jp/頁面?token=a",
        "wss://a.example.com/1?token=a", "postgresql://db.example.com/s?user=app&password=h2",
        # The value looks like the name of a column, and not like a secret.
        "https://app.example.com/settings?key=notifications.email.digest&tab=2",
        "https://docs.example.com/view?foreign_key=order_items.product_id&tab=1",
        # What is before or after the address.
        f"參考{T}?token=abc", f"詳細は{T};jsessionid=abc", f"_{T}?token=abc_", f"1{T}?pwd=a",
        f"x{T}?pwd=a", f"[page]({T}?key=a)", f"<{T}?q=\"a\"&token=b>",
        # More than one address.
        f"'{T}','{T}?token=a'", f"{T}?next={T}&token=a",
        "舊的是https://old.example.com/1，新的是https://tok1@10.0.0.5/1",
        "'https://a.example.com/1','https://tok1@10.0.0.5/1'",
        "<https://a.example.com/1><https://mei@jira:8080/browse/1>",
        "見https://a.example.com/1、https://mei@localhost:8080/x",
        "https://tracker.example.com/go?to=https://mei@10.0.0.5/x", f"{T}?q=it's&token=a",
        f"{T}?q=茶，水&token=a", f"{LOGIN}&token=a", f"{LOGIN}&sid=a", f"{T}?q=it's&auth[token]=a",
        f"{T}/q=it's/token=a", f"{T}?q={'a' * 205}'&token=a", f"{T}?q=a&$token=a",
        f"{T}?q=\"a\"&user[token]=a", "https://tok;en@10.0.0.5/1", f"{T}?token%3Da", f"{T}?access\\_token=a",
        "https://a.example.com/1?next=https%3A%2F%2Fb.example.com%3Ftoken%3Da",
        # A name before the host. It looks like a mail address too.
        "https://user@git.example.com/shop/web.git",
        *WAITING,
    ],
    0: [
        SAFE, f"請看{SAFE}，也看_{SAFE}_和'{SAFE}'。詳細は{SAFE}です",
        "https://jira.example.com/secure/RapidBoard.jspa?rapidView=12&projectKey=SHOP&selectedIssue=SHOP-4",
        f"{T}?issueKey=SHOP-1,SHOP-2,SHOP-3,SHOP-4", f"{T}?author=mei", f"{T}?q=token", f"{T}/token/7",
        f"{T}?a=b#/board?view=2", "https://pypi.example.com/x#egg=web",
        # The same as in WAITING, with a `/` or a space after the host.
        "https://tracker.example.com/?view=board&owner=@mei", "https://npmjs.com/?q=@types/node",
        "https://a.example.com:8443/?view=1&mention=@team", "http://localhost:8080/?q=1&u=@me",
        "請看https://a.example.com ，備註:見@mei", "| http://localhost:3000 | @mei |",
        "**http://localhost:3000** @mei", "請看https://10.0.0.5:8443 ，聯絡@mei",
        # An `@` that is after no name.
        "https://a.io?u=@me", "https://a.example.com/view?t=10:30&u=@me", "https://a.example.com:443/?view=1#/issueKey=a@b",
        "請看https://10.0.0.5，聯絡@mei", f"請看https://10.0.0.5，聯絡@mei，見{T}?a=1&b=2",
        "http://localhost:3000/@mei", "聯絡@mei：http://localhost:3000/a",
        # The words of a team about keys and tokens.
        "| key | https://docs.example.com/view?projectKey=SHOP&selectedIssue=SHOP-4 |",
        "Token docs: https://docs.example.com/token/rotation", f"設定key=SHOP，見{T}",
        "|token|https://docs.example.com/token/rotation|", "Key: https://a.example.com/1/abcdefghijkl",
        "https://a.example.com/go?origin=https://app.example.com&projectKey=SHOP&selectedIssue=SHOP-4",
        "https://jira.example.com/login.jsp?os_destination=https://jira.example.com&projectKey=SHOP&view=detail",
        # A long number in a path, and in a field for a time.
        "https://tracker.example.com/issues/4" + "1" * 15, "https://a.example.com/x?t=1735380000000",
        "ssh://git@git.example.com/shop/web.git", "https://medium.com/@mei/post",
        "https://maps.example.com/maps/@25.03,121.56,17z", "https://npmjs.com/package/@types/node",
        # Text and code after an address, without a space.
        "請看https://docs.example.com/auth，然後設定mode=1", "請看https://docs.example.com/auth然後設定mode=1",
        "詳細はhttps://docs.example.com/session、結果=OK", f"請看{T}，說明：key=SHOP",
        "參考https://wiki.example.com/deploy，部署時設定SESSION_TIMEOUT=30",
        "詳細はhttps://wiki.example.com/configを参照。その後、session=redisと設定する。",
        'fetch("https://api.example.com/session",timeout=5)',
        '{"url":"https://docs.example.com/login/auth","x":"1=2"}',
        '<a href="https://docs.example.com/oauth"target="_blank">',
        '<a href="https://x.example.com/1">Session=5</a>',
    ],
}
# The complete value of `tracker` is one address, so nothing ends it early.
TRACKERS = {
    4: ["https://mei:pw@tracker.example.com/1", f"{T}?projectKey={SECRET}", f"{T}?token={LONG}"],
    2: [f"{T}?q=it's&token=a", f"{T}?q=\"a\"&token=a", f"{T}?q=<a>&token=a", f"{T}?q=茶。&token=a",
        f"{T}?token=a", f"{T};jsessionid=a", "https://admin:p'w@10.0.0.5/1",
        "https://admin:pw#x&y@10.0.0.5:8080/browse/1", "https://tracker.example.com?view=board&owner=@mei", "https://mei@10.0.0.5/1", "http://a.example.com/1"],
    0: [SAFE, T, "https://tracker.example.com/?view=board&owner=@mei", "https://例え.jp/頁面/1"],
}
# docs/FRONTMATTER.md names these limits. A change here must change the guide too.
LIMITS = ["api.example.com/export?token=abc", f"{T}?q=design notes&token=abc", f"{T}?pw=abc",
          "https://admin:p/w@10.0.0.5/1", f"id{SECRET}"]
NAME = "work-items/a.md"


def judge(body: str = "", tracker: str = "") -> int:
    text = ("---\ntype: work-item\nid: a\ntitle: A\nstatus: to-do\nproduct: shop\n"
            "created: 2026-12-28T09:00:00Z\nupdated: 2026-12-28T09:00:00Z\n"
            + (f"tracker: {json.dumps(tracker, ensure_ascii=False)}\n" if tracker else "")
            + f"---\n\n{body}\n")
    try:
        records.require_clean(NAME, text)
    except vaultlib.ToolError:
        return 4
    return 2 if records.problems(NAME, text) else 0


class ExampleTests(unittest.TestCase):
    def test_each_text(self) -> None:
        for wanted, texts in TEXTS.items():
            for text in texts:
                with self.subTest(wanted=wanted, text=text):
                    self.assertEqual(judge(text), wanted)
                    self.assertEqual(records.hides(text), wanted > 0)
                    self.assertEqual(records.printable(text) == text, wanted == 0)

    def test_two_texts_in_one_item(self) -> None:
        """The stronger one decides, in each order and also on one line."""
        choose = random.Random(1)
        pairs = [(kind, text) for kind, texts in TEXTS.items() for text in texts]
        for _ in range(400):
            (one, first), (two, second) = choose.choice(pairs), choose.choice(pairs)
            for between in ("\n", " ", "，"):
                text = f"{first}{between}{second}"
                with self.subTest(text=text):
                    # The text of one can also be the user name of the other one.
                    self.assertGreaterEqual(judge(text), min(2, max(one, two)))
                    if between == "\n":
                        self.assertEqual(judge(text), max(one, two))

    def test_each_tracker(self) -> None:
        for wanted, addresses in TRACKERS.items():
            for address in addresses:
                with self.subTest(wanted=wanted, address=address):
                    self.assertEqual(judge(tracker=address), wanted)

    def test_a_secret_that_yaml_writes_with_an_escape(self) -> None:
        values = (SECRET, "mei@example.com", "https://a.example.com/1?token=a")
        for value, other in itertools.product(values, ("", f"tracker: {SAFE}\n")):
            hidden = "".join(f"\\x{ord(mark):02x}" for mark in value)
            text = ("---\ntype: work-item\nid: a\ntitle: A\nstatus: to-do\nproduct: shop\n"
                    "created: 2026-12-28T09:00:00Z\nupdated: 2026-12-28T09:00:00Z\n"
                    f'{other}summary: "{hidden}"\n---\n')
            with self.subTest(value=value, other=other):
                records.require_clean(NAME, text)
                (found,) = records.problems(NAME, text)
                self.assertTrue(found.startswith("frontmatter: "), found)
                self.assertNotIn(value, found)

    def test_a_secret_on_the_line_after_its_name(self) -> None:
        self.assertEqual(judge(tracker=SAFE), 0)
        text = ("---\ntype: work-item\nid: a\ntitle: A\nstatus: to-do\nproduct: shop\n"
                "created: 2026-12-28T09:00:00Z\nupdated: 2026-12-28T09:00:00Z\n"
                f"tracker: {SAFE}\napi_token:\n  {LONG}\n---\n")
        self.assertEqual(len(records.problems(NAME, text)), 1)

    def test_a_message_hides_the_word_after_a_hidden_one(self) -> None:
        for name in ("https://mei@a.example.com/token:", f"{T}?token=x&secret:", "mei@example.com/token:",
                     "0912345678/password:", "mei@example.com/token :", "mei@example.com token:"):
            with self.subTest(name=name):
                self.assertNotIn(LONG, records.printable(f"error: {name} {LONG} is bad"))
        self.assertEqual(records.printable(f"error: {T}?token={LONG} is not a file: see the guide"),
                         f"error: {vaultlib.MASK} is not a file: see the guide")

    def test_the_length_of_a_text_stays(self) -> None:
        """A shorter name can make the text around it too short for the screen."""
        for text in ("password=ssh://x/projectKey=1", "secret=ftp://a/projectKey=1"):
            self.assertEqual(judge(text), 4)

    def test_a_clear_secret_is_no_second_problem(self) -> None:
        """Else a command says that the item is wrong, and not that it holds a secret."""
        self.assertEqual(records.problems(NAME, f"---\ntype: work-item\nid: a\ntitle: A\n"
                         "status: to-do\nproduct: shop\ncreated: 2026-12-28T09:00:00Z\n"
                         f"updated: 2026-12-28T09:00:00Z\nsummary: {SECRET}\n---\n"), [])

    def test_the_guide_names_the_limits(self) -> None:
        for text in LIMITS:
            self.assertEqual(judge(text), 0, text)
        guide = (Path(__file__).resolve().parents[1] / "docs/FRONTMATTER.md").read_text(encoding="utf-8")
        for words in ("without `https://`", "a space in it", "such as `pw`", "has a `/`",
                      "directly after a letter"):
            self.assertIn(words, guide)

    def test_a_long_text_is_fast(self) -> None:
        for text in ("a" * 200_000, "https://a.example.com/1?x=1&y=2," * 6000, "://" * 60_000,
                     "https://a/" + "'" * 200_000, "https://a?" + "'a" * 100_000,
                     "https://a:" + "b?" * 100_000, "https://a:b?c#" * 15_000, "https://a?，" + "，a" * 100_000, "https://a:1" * 20_000,
                     "://" * 60_000 + "@", "https://" + "a." * 90_000 + "@", "https://a@" * 20_000):
            with self.subTest(text=text[:20]):
                start = time.monotonic()
                judge(text)
                records.printable(text)
                self.assertLess(time.monotonic() - start, 4)


class RandomTests(unittest.TestCase):
    """Random addresses, with an own and simple check of what they hold."""

    def test_random_addresses(self) -> None:
        make = random.Random(7)
        names = ("key", "token", "projectKey", "issueKey", "q", "title", "sig", "pwd", "author", "sid",
                 "%74oken", "page", "x-api-key", "authuser")
        values = ("SHOP", "", "it's", '"a"', "茶", "Design+notes", "x=y", "a.b.c", "<b>", LONG, SECRET)
        for _ in range(4000):
            fields = [(make.choice(names), make.choice(values)) for _ in range(make.randint(0, 4))]
            address = make.choice(("https", "HTTP", "wss")) + "://" + make.choice(
                ("tracker.example.com", "10.0.0.5:8080", "例え.jp")) + make.choice(("", "/", "/a/b", "/@mei"))
            for number, (name, value) in enumerate(fields):
                address += (make.choice("&;#") if number else "?") + f"{name}={value}"
            text = make.choice(("", "看", "は", "_", "(", "'", " ", "1")) + address + make.choice(
                ("", "。", "です", "'", ")", " "))
            is_secret = any(value == SECRET or value == LONG and name in ("key", "token", "x-api-key")
                            for name, value in fields)
            has_access = any(re.fullmatch("key|token|sig|pwd|sid|%74oken|x-api-key", name)
                             for name, _value in fields)
            with self.subTest(text=text):
                self.assertEqual(judge(text), 4 if is_secret else 2 if has_access else 0)

    def test_what_the_screen_finds_never_goes_out(self) -> None:
        """The two parts of the promise, in 6,000 texts without any order."""
        make = random.Random(11)
        pieces = (
            *"，。、：, \n\"'`()|*_=@&?#/{};.", "請看", "詳細は", "（", "）", "abc", "SHOP", "@mei", "mei:pw", "12",
            "key", "token", "password", "secret", "key=", "token=", "&token=", "?key=", ";jsessionid=",
            "?projectKey=SHOP", "&selectedIssue=SHOP-4", "https://", "https://a.example.com", "amqp://",
            "http://localhost:8080", "https://[::1]", "@10.0.0.5", "example.com", "/token", "4" + "1" * 15,
            "mei@example.com", "0912345678", LONG, KEY, SECRET, "projectKey0912345678=")
        found = 0
        plain = re.compile("projectKey(?==)|selectedIssue(?==)")
        for _ in range(6000):
            text = "".join(make.choice(pieces) for _ in range(make.randint(2, 9)))
            kind = judge(text)
            with self.subTest(text=text):
                # Only the name of a project field is an exception.
                if vaultlib.screen(plain.sub(lambda name: "x" * len(name[0]), text)):
                    found += 1
                    self.assertGreater(kind, 0)
                if kind == 4:
                    self.assertTrue(vaultlib.screen(text))
                self.assertEqual(records.hides(text), kind > 0)
                self.assertFalse(records.hides(records.printable(text)))
        self.assertGreater(found, 1000)


if __name__ == "__main__":
    unittest.main()
