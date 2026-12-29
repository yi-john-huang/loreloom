from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

from scripts import vaultlib

from tests.vault_fixtures import HANDOFF_CONFIG, git, make_repository, make_vault, write


class EstimateTokensTests(unittest.TestCase):
    def test_empty_text_is_zero(self) -> None:
        self.assertEqual(vaultlib.estimate_tokens(""), 0)

    def test_ascii_is_a_quarter_of_the_characters_rounded_up(self) -> None:
        self.assertEqual(vaultlib.estimate_tokens("abcd"), 1)
        self.assertEqual(vaultlib.estimate_tokens("abcde"), 2)

    def test_each_cjk_character_counts_as_one(self) -> None:
        self.assertEqual(vaultlib.estimate_tokens("中文"), 2)
        self.assertEqual(vaultlib.estimate_tokens("ひらがな"), 4)
        self.assertEqual(vaultlib.estimate_tokens("カタカナ"), 4)

    def test_mixed_text_adds_both_parts(self) -> None:
        self.assertEqual(vaultlib.estimate_tokens("中文ab"), 3)
        self.assertEqual(vaultlib.estimate_tokens("中文abcde"), 4)


class PosixPathTests(unittest.TestCase):
    def test_backslashes_become_forward_slashes(self) -> None:
        self.assertEqual(
            vaultlib.to_posix("Wiki\\concepts\\Tea.md"), "Wiki/concepts/Tea.md"
        )

    def test_path_objects_render_with_forward_slashes(self) -> None:
        self.assertEqual(vaultlib.to_posix(Path("Wiki") / "Tea.md"), "Wiki/Tea.md")


class GitMessageTests(unittest.TestCase):
    def test_the_error_is_named_and_not_the_advice_after_it(self) -> None:
        address = "https://user:" + "word" + "@example.com/a.git"
        for text, message in (
            ("fatal: no access.\n\nPlease check\nand the repository exists.\n", "fatal: no access"),
            (f"error: failed to push to '{address}'\nhint: pull first\n",
             "error: failed to push to 'https://example.com/a.git'"),
            ("ssh: no route\n", "ssh: no route"),
            ("", "git exit status 3"),
            ("fatal: cannot open 'https://u:p" + "@" + "ss" + "@" + "example.com/a.git?token=x#y': no\n",
             "fatal: cannot open 'https://example.com/a.git': no"),
            ("fatal: \x1b[31mred\x9b\n", "fatal: [31mred"),
        ):
            with self.subTest(text=text):
                result = subprocess.CompletedProcess(["git"], 3, "", text)
                self.assertEqual(vaultlib.git_message(result), message)


class FrontmatterTests(unittest.TestCase):
    def test_valid_frontmatter_returns_metadata_and_body(self) -> None:
        metadata, body, error = vaultlib.parse_frontmatter(
            "---\ntitle: Tea\nstatus: draft\n---\n\n# Tea\n"
        )
        self.assertIsNone(error)
        self.assertEqual(metadata, {"title": "Tea", "status": "draft"})
        self.assertIn("# Tea", body)

    def test_missing_frontmatter_is_an_error_not_an_exception(self) -> None:
        metadata, _body, error = vaultlib.parse_frontmatter("# Tea\n")
        self.assertIsNone(metadata)
        self.assertIn("frontmatter", error)

    def test_invalid_yaml_is_an_error_not_an_exception(self) -> None:
        metadata, _body, error = vaultlib.parse_frontmatter("---\na: [1, 2\n---\nx\n")
        self.assertIsNone(metadata)
        self.assertIsNotNone(error)

    def test_non_mapping_frontmatter_is_an_error(self) -> None:
        metadata, _body, error = vaultlib.parse_frontmatter("---\n- a\n- b\n---\nx\n")
        self.assertIsNone(metadata)
        self.assertIsNotNone(error)

    def test_unreadable_file_is_an_error_not_an_exception(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            metadata, _body, error = vaultlib.load_frontmatter(Path(raw) / "missing.md")
        self.assertIsNone(metadata)
        self.assertIn("cannot read", error)


class ResolveVaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.env_vault = make_vault(self.base / "env vault")
        self.record_vault = make_vault(self.base / "record-vault")
        self.repo_vault = make_vault(self.base / "repo-vault")
        self.config_dir = self.base / "config"
        write(
            self.base / "config",
            "config.toml",
            f'vault = "{vaultlib.to_posix(self.record_vault)}"\n',
        )
        self.elsewhere = self.base / "elsewhere"
        self.elsewhere.mkdir()

    def resolve(self, env: dict[str, str], cwd: Path):
        return vaultlib.resolve_vault(env=env, cwd=cwd, config_dir=self.config_dir)

    def test_the_environment_variable_comes_before_the_install_record(self) -> None:
        found = self.resolve({"LORELOOM_VAULT": str(self.env_vault)}, self.elsewhere)
        self.assertEqual(found.path, self.env_vault)
        self.assertEqual(found.source, "LORELOOM_VAULT")

    def test_the_current_vault_comes_first(self) -> None:
        found = self.resolve({}, self.repo_vault)
        self.assertEqual(found.path, self.repo_vault)
        self.assertEqual(found.source, "current repository")
        with self.assertRaises(vaultlib.ToolError) as caught:
            self.resolve({"LORELOOM_VAULT": str(self.env_vault)}, self.repo_vault)
        self.assertEqual(caught.exception.code, vaultlib.EXIT_REFUSED)

    def test_the_install_record_is_used_in_another_place(self) -> None:
        found = self.resolve({}, self.elsewhere)
        self.assertEqual(found.path, self.record_vault)
        self.assertEqual(found.source, "install record")

    def test_current_repository_is_used_without_env_or_record(self) -> None:
        found = vaultlib.resolve_vault(
            env={}, cwd=self.repo_vault, config_dir=self.base / "no-config"
        )
        self.assertEqual(found.path, self.repo_vault)
        self.assertEqual(found.source, "current repository")

    def test_a_subfolder_of_the_vault_resolves_to_the_vault_root(self) -> None:
        inner = self.repo_vault / "Wiki" / "concepts"
        found = vaultlib.resolve_vault(
            env={}, cwd=inner, config_dir=self.base / "no-config"
        )
        self.assertEqual(found.path, self.repo_vault)

    def test_no_source_exits_two_and_names_every_option(self) -> None:
        with self.assertRaises(vaultlib.ToolError) as caught:
            vaultlib.resolve_vault(
                env={}, cwd=self.elsewhere, config_dir=self.base / "no-config"
            )
        self.assertEqual(caught.exception.code, vaultlib.EXIT_USAGE)
        message = str(caught.exception)
        for option in ("LORELOOM_VAULT", "install", "repository"):
            self.assertIn(option, message)

    def test_environment_path_that_is_not_a_vault_is_an_error(self) -> None:
        with self.assertRaises(vaultlib.ToolError) as caught:
            self.resolve({"LORELOOM_VAULT": str(self.elsewhere)}, self.elsewhere)
        self.assertEqual(caught.exception.code, vaultlib.EXIT_USAGE)
        self.assertIn(str(self.elsewhere), str(caught.exception))

    def test_folder_with_a_pyproject_but_no_loreloom_table_is_not_a_vault(self) -> None:
        plain = self.base / "plain"
        write(plain, "pyproject.toml", '[project]\nname = "x"\n')
        with self.assertRaises(vaultlib.ToolError):
            vaultlib.resolve_vault(
                env={}, cwd=plain, config_dir=self.base / "no-config"
            )

    def test_describe_names_the_source_for_verbose_output(self) -> None:
        found = self.resolve({"LORELOOM_VAULT": str(self.env_vault)}, self.elsewhere)
        text = found.describe()
        self.assertIn("LORELOOM_VAULT", text)
        self.assertIn("/", text)
        self.assertNotIn("\\", text)


class ConfigTests(unittest.TestCase):
    def test_loreloom_table_is_read_from_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            vault = make_vault(Path(raw), '[tool.loreloom.handoffs]\nenabled = true\n')
            config = vaultlib.load_config(vault)
        self.assertEqual(config["validation_mode"], "daily")
        self.assertIs(config["handoffs"]["enabled"], True)

    def test_unreadable_pyproject_gives_an_empty_config(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            self.assertEqual(vaultlib.load_config(Path(raw)), {})


# Every value is built here from parts, so that the repository holds no text that
# looks like a secret or like personal data.
SECRETS = {
    "api-key": [
        "sk-" + "a1" * 12,
        "gh" + "p_" + "Ab3" * 12,
        "github" + "_pat_" + "a1B2" * 8,
        "AK" + "IA" + "ABCD1234" * 2,
        "xox" + "b-" + "12345-abcde",
        "API_KEY=" + "abcd" * 4,
        "apikey: " + "abcd" * 4,
        "signingKey: " + "abcd" * 4,
        '"accessToken": "' + "a.b-" * 4 + '"',
        "**Password:** " + "zz9!" * 5,
        "密碼：" + "abcd" * 5,
        "client_secret = '" + "q7_" * 6 + "'",
        "Authorization: Bearer " + "abc123" * 4,
        "https://" + "demo:" + "pass1" + "@host.invalid/repo.git",
        "https://" + "Ab3dEf7hIj1k" + "@localhost/repo.git",
        "AI" + "za" + "Sy" + "a1B2-" * 7,
        "AS" + "IA" + "ABCD1234" * 2,
        "sk" + "_live_" + "a1B2" * 6,
        "gl" + "pat-" + "a1B2_" * 4,
        "password: " + "correct-horse-battery-staple",
        "secret: " + "my_secret_pass_phrase",
        "token: " + "ab/cd+ef" * 4 + "==",
    ],
    "private-key": [
        "-----BEGIN " + "PRIVATE KEY-----",
        "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
        "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----",
    ],
    "jwt": ["ey" + "J" + "a1" * 8 + "." + "b2" * 8 + "." + "c-_" * 8],
    "national-id": ["A" + "1" + "23456789", "證號F" + "2" + "00000000。"],
    "card-number": [
        "4242" * 4, "4242 " * 3 + "4242", "4242-" * 3 + "4242",
        "3782 " + "822463 " + "10005",
    ],
}
PERSONAL = {
    "email": ["demo.user+x" + "@" + "mail.example.invalid", "信箱demo" + "@" + "example.invalid。"],
    "phone": [
        "09" + "12345678", "09" + "12-345-678", "電話09" + "12 345 678",
        "+886" + " 912 345 678", "+1" + " (555) 010-0199", "+81" + "9012345678",
    ],
}


class ScreenTests(unittest.TestCase):
    def test_each_category_is_found_with_its_line(self) -> None:
        for category, values in (SECRETS | PERSONAL).items():
            for value in values:
                with self.subTest(category=category, value=value):
                    text = f"# Title\n\nFirst line.\n- note {value}\nLast line.\n"
                    self.assertIn((category, 4), vaultlib.screen(text))

    def test_full_width_digits_do_not_hide_a_value(self) -> None:
        digits = str.maketrans("0123456789", "０１２３４５６７８９")
        value = PERSONAL["phone"][0].translate(digits)
        self.assertEqual(vaultlib.screen(value), [("phone", 1)])

    def test_clean_text_gives_no_finding(self) -> None:
        clean = """---
created: 2026-12-27T09:00:00Z
updated: "2026-12-27T09:00:00+00:00"
commit: "0123456789abcdef0123456789abcdef01234567"
vault_commit: "4242424242424242424242424242424242424242"
run_id: "2026-12-27-20261227090000"
branch: "fix/task-runner-with-a-long-name"
---
Runs 2026-12-27 2026-12-28 and 20261227T090000Z, epoch 1766800000000.
See [[Wiki/concepts/Password manager comparison]] and Wiki/sources/Token bucket.md.
The key: Wiki/concepts/a-long-page-name-without-spaces
token = $GITHUB_TOKEN_FOR_THE_DEMO, token: <your-token-goes-here>
api_key = os.environ["DEMO_KEY"], token = read_token_from_store()
A post: https://example.invalid/demo/status/""" + "4242" * 4 + """ in a link.
The token: short. A monkey: abcdefghijklmnopqrstuvwxyz. Password: ask the owner.
Updated key: scripts/validate_vault.py, key: "docs/HANDOFFS.md". See token: https://docs.example.com/auth.
JSON key: "allowed_patterns", sort(key=operator.itemgetter), key: allowed_patterns.
密碼：請使用者自行到設定頁確認並更新系統的驗證方式。金鑰：請不要把它寫在這裡，也不要傳給別人。
+2026-12-27
+20261227 and +1766800000 and +2026-12-27T09:00:00Z
Clone ssh://deploy""" + "@" + """host/repo.git or https://owner""" + "@" + """host/repo.git.
Remote git""" + "@" + """github.com:owner/repo.git, package react@18.2.0, time zone +0800, 09:00.
"""
        self.assertEqual(vaultlib.screen(clean), [])

    def test_findings_are_unique_and_ordered(self) -> None:
        email, phone = PERSONAL["email"][0], PERSONAL["phone"][0]
        self.assertEqual(
            vaultlib.screen(f"{phone}\n{email} {email} {phone}\n"),
            [("phone", 1), ("email", 2), ("phone", 2)],
        )

    def test_a_long_line_is_screened_quickly(self) -> None:
        started = time.monotonic()
        for part in ("a", "a.", "key", "1", "1 ", "+1", "eyJ", "sk-", "://a:",
                     "key:a.", "key: a/", "password=a", "https://a", "@://"):
            vaultlib.screen(part * 100_000)
        self.assertLess(time.monotonic() - started, 5)

    def test_the_refusal_names_the_category_and_line_but_not_the_value(self) -> None:
        for category, values in (SECRETS | PERSONAL).items():
            for value in values:
                with self.subTest(category=category, value=value):
                    with self.assertRaises(vaultlib.ToolError) as caught:
                        vaultlib.require_clean(f"\n{value}\n", "the draft")
                    message = str(caught.exception)
                    self.assertEqual(caught.exception.code, vaultlib.EXIT_SCREEN)
                    self.assertIn(f"{category} in line 2: [已遮罩]", message)
                    self.assertIn("the draft", message)
                    self.assertNotIn(value, message)
                    self.assertIsNone(caught.exception.__cause__)

    def test_only_personal_categories_can_be_allowed(self) -> None:
        for category, values in PERSONAL.items():
            vaultlib.require_clean(values[0], "the draft", [category])
            other = "phone" if category == "email" else "email"
            with self.assertRaises(vaultlib.ToolError):
                vaultlib.require_clean(values[0], "the draft", [other])
        for category in (*SECRETS, "everything", ""):
            with self.subTest(category=category):
                with self.assertRaises(vaultlib.ToolError) as caught:
                    vaultlib.require_clean("clean", "the draft", [category])
                self.assertEqual(caught.exception.code, vaultlib.EXIT_USAGE)

class NameTests(unittest.TestCase):
    def test_a_name_must_work_as_a_folder_on_every_system(self) -> None:
        schema = json.loads(
            (Path(__file__).resolve().parents[1] / "schemas/handoff.schema.json").read_text())
        rule = re.compile(schema["$defs"]["name"]["pattern"])
        good = ("a", "demo-bot", "my bot", "園藝", ".hidden", "a.b", "console", "com10", "2026-12-27")
        bad = ("", " ", "   ", " a", "a ", "a.", ".", "..", "...", "CON", "nul.txt", ".git", ".GIT", "git~1", "Com1", "a/b",
               "a\\b", "a:b", "a\nb", "a\x7f", "a\x9bb", "a\u3000")
        for names, expected in ((good, True), (bad, False)):
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(vaultlib.is_name(name), expected)
                    self.assertEqual(rule.search(name) is not None, expected)


class HandoffIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def settings(self, config: str = HANDOFF_CONFIG) -> vaultlib.HandoffSettings:
        return vaultlib.handoff_settings(make_vault(self.root / "vault", config))

    def assert_refused(self, name: str, call: Callable[[], object]) -> str:
        with self.assertRaises(vaultlib.ToolError) as caught:
            call()
        message = str(caught.exception)
        self.assertEqual(caught.exception.code, vaultlib.EXIT_REFUSED, message)
        self.assertIn(name, message)
        self.assertIn("[tool.loreloom.handoffs]", message)
        self.assertIn("vault/pyproject.toml", message)
        return message

    def test_a_listed_writer_is_accepted_in_any_letter_case(self) -> None:
        settings = self.settings()
        for number, origin in enumerate((
            "https://host.invalid/owner/DEMO-app.git",
            "https://host.invalid/owner/demo-app/",
            "ssh://git" + "@" + "host.invalid:22/owner/demo-app.git",
            "git" + "@" + "host.invalid:owner/demo-app.git",
        )):
            with self.subTest(origin=origin):
                folder = make_repository(self.root / f"r{number}", origin)
                (folder / "src").mkdir()
                self.assertEqual(
                    vaultlib.require_repository(settings, folder / "src"), "Demo-App"
                )
        folder = make_repository(self.root / "NOTES")
        self.assertEqual(vaultlib.require_repository(settings, folder), "notes")
        bot = vaultlib.require_bot(settings, "Demo-Bot")
        self.assertEqual(bot, vaultlib.BotSettings("demo-bot", "garden-digest", 24))

    def test_an_unlisted_writer_is_refused(self) -> None:
        settings = self.settings()
        folder = make_repository(self.root / "other")
        self.assert_refused(
            '"other"', lambda: vaultlib.require_repository(settings, folder))
        self.assert_refused('"moss"', lambda: vaultlib.require_bot(settings, "moss"))

    def test_a_call_outside_a_repository_is_refused(self) -> None:
        settings = self.settings()
        outside = self.root / "notes"
        outside.mkdir()
        message = self.assert_refused(
            "not inside a Git repository",
            lambda: vaultlib.require_repository(settings, outside))
        self.assertNotIn("--project", message)

    def test_an_empty_or_missing_list_refuses_every_writer(self) -> None:
        folder = make_repository(self.root / "notes")
        for config in (
            "[tool.loreloom.handoffs]\nenabled = true\nrepositories = []\n",
            "[tool.loreloom.handoffs]\nenabled = true\n",
        ):
            with self.subTest(config=config):
                settings = self.settings(config)
                self.assert_refused(
                    '"notes"', lambda: vaultlib.require_repository(settings, folder))
                self.assert_refused(
                    '"demo-bot"', lambda: vaultlib.require_bot(settings, "demo-bot"))

    def test_disabled_handoffs_refuse_a_listed_writer(self) -> None:
        folder = make_repository(self.root / "notes")
        disabled = HANDOFF_CONFIG.replace("enabled = true", "enabled = false")
        for config in (disabled, HANDOFF_CONFIG.replace("enabled = true\n", ""), ""):
            with self.subTest(config=config):
                settings = self.settings(config)
                self.assert_refused(
                    "disabled", lambda: vaultlib.require_repository(settings, folder))
                self.assert_refused(
                    "disabled", lambda: vaultlib.require_bot(settings, "demo-bot"))

    def test_a_credential_in_the_remote_is_never_shown(self) -> None:
        secret = "to" + "ken123"
        for origin, name in (
            (f"https://demo:{secret}@host.invalid/owner/other.git", '"other"'),
            (f"https://{secret}@host.invalid/owner/other.git?x={secret}", '"other"'),
            (f"https://{secret}@host.invalid", '"folder"'),
        ):
            with self.subTest(origin=origin):
                folder = make_repository(self.root / "folder", None)
                git(folder, "config", "remote.origin.url", origin)
                settings = self.settings()
                message = self.assert_refused(
                    name, lambda: vaultlib.require_repository(settings, folder))
                self.assertNotIn(secret, message)

    def test_a_wrong_setting_names_its_key(self) -> None:
        for key, old, new in (
            ("enabled", "enabled = true", 'enabled = "yes"'),
            ("auto_push", "auto_push = false", "auto_push = 1"),
            ("branch", '"handoffs"', '"master"'),
            ("branch", '"handoffs"', '"main"'),
            ("branch", '"handoffs"', '"--force"'),
            ("branch", '"handoffs"', '"a b"'),
            ("branch", '"handoffs"', '""'),
            ("private_remote", 'private_remote = ""', "private_remote = true"),
            ("repositories", '["Demo-App", "notes"]', '"notes"'),
            ("repositories", '["Demo-App", "notes"]', '["a/b"]'),
            ("repositories", '["Demo-App", "notes"]', '[".."]'),
            ("bots.demo-bot.routine", '"garden-digest"', '""'),
            ("bots.demo-bot.interval_hours", "= 24", "= 0"),
            ("bots.demo-bot.interval_hours", "= 24", "= true"),
            ("bots.demo-bot.interval_hours", "= 24", "= nan"),
            ("bots.demo-bot.interval_hours", "= 24", "= inf"),
            ("bots.demo-bot.interval_hours", "= 24", "= 1e300"),
            ("bots.demo-bot.interval_hours", "interval_hours = 24", ""),
            ('bots', "bots.demo-bot]", 'bots."a/b"]'),
        ):
            with self.subTest(key=key, new=new):
                self.assertIn(old, HANDOFF_CONFIG)
                with self.assertRaises(vaultlib.ToolError) as caught:
                    self.settings(HANDOFF_CONFIG.replace(old, new))
                self.assertEqual(caught.exception.code, vaultlib.EXIT_USAGE)
                self.assertIn(f"handoffs.{key}", str(caught.exception))

    def test_the_shipped_config_is_off(self) -> None:
        repository = Path(__file__).resolve().parents[1]
        self.assertIn("handoffs", vaultlib.load_config(repository))
        settings = vaultlib.handoff_settings(repository)
        self.assertEqual(
            (settings.enabled, settings.auto_push, settings.private_remote,
             settings.branch, settings.repositories, settings.bots),
            (False, False, "", "handoffs", (), ()),
        )

    def test_the_guide_explains_the_settings(self) -> None:
        guide = (Path(__file__).resolve().parents[1] / "docs" / "HANDOFFS.md").read_text(
            encoding="utf-8")
        for name in ("enabled", "auto_push", "branch", "private_remote", "repositories",
                     "routine", "interval_hours"):
            self.assertIn(f"`{name}`", guide)
        self.assertRegex(guide, r"(?i)a bot name is a label, not an authentication")
        self.assertRegex(guide, r"(?i)the screen does not catch every secret")

class ExchangeFileTests(unittest.TestCase):
    """Another program can save a file at any moment. Its version always stays."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.file = self.folder / "settings.json"

    def check(self, expected: bytes | None) -> None:
        """Look at the file, and at what the function left beside it."""
        self.assertEqual(self.file.read_bytes() if self.file.exists() else None, expected)
        self.assertEqual([path.name for path in self.folder.iterdir() if path != self.file], [])

    def without_an_exchange(self) -> object:
        return mock.patch.object(vaultlib, "_swap", return_value=False)

    def test_a_file_is_made_changed_and_removed(self) -> None:
        for has_exchange in (True, False):
            with contextlib.nullcontext() if has_exchange else self.without_an_exchange():
                vaultlib.exchange_file(self.file, None, b"one", 0o600)
                self.check(b"one")
                vaultlib.exchange_file(self.file, b"one", b"two", 0o640)
                self.check(b"two")
                if os.name != "nt":
                    self.assertEqual(self.file.stat().st_mode & 0o777, 0o640)
                vaultlib.exchange_file(self.file, b"two", None)
                self.check(None)

    def test_another_version_before_the_change_stays(self) -> None:
        for present, expected, new in (
            (b"other", b"one", b"two"), (b"other", b"one", None), (b"other", None, b"two"),
            (None, b"one", b"two"), (None, b"one", None),
        ):
            with self.subTest(present=present, expected=expected, new=new):
                self.file.unlink(missing_ok=True)
                if present:
                    self.file.write_bytes(present)
                with self.assertRaises(vaultlib.FileChanged):
                    vaultlib.exchange_file(self.file, expected, new, 0o600)
                self.check(present)

    def save(self, data: bytes, in_place: bool) -> None:
        """Save as an editor or an agent does: into the file, or as a new one."""
        if in_place:
            self.file.write_bytes(data)
        else:
            other = self.folder.parent / f"{self.folder.name}.other"
            other.write_bytes(data)
            other.replace(self.file)

    def test_a_save_at_the_moment_of_the_change_stays(self) -> None:
        swap, move, link = vaultlib._swap, os.replace, os.link
        for name, real, expected, new, styles in (
            ("_swap", swap, b"one", b"two", (True, False)),
            ("replace", move, b"one", None, (True, False)),
            ("replace", move, b"one", b"two", (True,)),  # Without an exchange.
            ("link", link, None, b"two", (True, False)),
        ):
            if name == "_swap" and sys.platform != "linux":
                continue
            for in_place in styles:
                with self.subTest(step=name, new=new, in_place=in_place):
                    self.file.unlink(missing_ok=True)
                    if expected:
                        self.file.write_bytes(expected)
                    is_saved = False

                    def step(*words: object) -> object:
                        nonlocal is_saved
                        if not is_saved:
                            is_saved = True
                            self.save(b"other", in_place)
                        return real(*words)

                    place = vaultlib if name == "_swap" else os
                    old_system = name == "replace" and new is not None
                    with self.without_an_exchange() if old_system else contextlib.nullcontext(), (
                            mock.patch.object(place, name, step)):
                        with self.assertRaises(vaultlib.FileChanged):
                            vaultlib.exchange_file(self.file, expected, new, 0o600)
                    self.assertTrue(is_saved)
                    self.check(b"other")

    @unittest.skipIf(sys.platform != "linux", "uses the exchange of Linux")
    def test_the_newest_of_two_saves_stays(self) -> None:
        swap, count = vaultlib._swap, 0

        def step(*words: Path) -> bool:
            nonlocal count
            count += 1
            if count < 3:
                self.save(b"other %d" % count, False)
            return swap(*words)

        self.file.write_bytes(b"one")
        with mock.patch.object(vaultlib, "_swap", step):
            with self.assertRaises(vaultlib.FileChanged):
                vaultlib.exchange_file(self.file, b"one", b"two", 0o600)
        self.assertEqual(self.file.read_bytes(), b"other 2")


if __name__ == "__main__":
    unittest.main()
