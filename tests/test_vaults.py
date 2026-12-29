"""The commands that show and change the vaults of one computer."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from scripts import loreloom

from tests.vault_fixtures import git, make_repository, make_vault, write

WORK = '[tool.loreloom]\nkind = "work"\nreviewers = ["mei"]\nagents = ["codex"]\n'


class VaultsCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.config = self.root / "home" / ".config" / "loreloom"
        self.file = self.config / "config.toml"
        self.garden = make_vault(self.root / "garden")
        self.shop = make_vault(self.root / "shop-wiki")
        write(self.shop, "pyproject.toml", WORK)
        self.app = self.repository("app")
        kept = {name: value for name, value in os.environ.items()
                if not name.startswith(("LORELOOM_", "XDG_", "GIT_"))}
        patch = mock.patch.dict(os.environ, kept | {
            "HOME": str(self.root / "home"), "LORELOOM_CONFIG_DIR": str(self.config),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def repository(self, name: str, origin: str | None = None) -> Path:
        folder = make_repository(self.root / name, origin)
        write(folder, "a.txt", "a\n")
        git(folder, "add", ".")
        git(folder, "commit", "--quiet", "--message", "a")
        return folder

    def register(self, *names: str, extra: str = "") -> None:
        kinds = {"garden": "personal", "shop-wiki": "work"}
        write(self.config, "config.toml", extra + "".join(
            f'[vaults.{name}]\npath = "{(self.root / name).as_posix()}"\nkind = "{kinds[name]}"\n'
            for name in names))

    def run_tool(self, *words: str, cwd: Path | None = None, code: int = 0) -> str:
        out, err, before = io.StringIO(), io.StringIO(), Path.cwd()
        os.chdir(cwd or self.root)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                found = loreloom.main(["vaults", *words])
        finally:
            os.chdir(before)
        self.assertEqual(found, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def data(self) -> dict:
        return tomllib.loads(self.file.read_text(encoding="utf-8"))


class ListTests(VaultsCase):
    def test_no_vault(self) -> None:
        self.assertIn("loreloom install", self.run_tool())
        self.assertFalse(self.config.exists())

    def test_each_vault_is_shown(self) -> None:
        self.register("garden")
        self.assertEqual(len(self.run_tool().splitlines()), 1)
        self.register("garden", "shop-wiki")
        lines = self.run_tool().splitlines()
        for line, words in zip(lines, (
            ("garden", "personal", self.garden.as_posix(), "claude-code, codex"),
            ("shop-wiki", "work", self.shop.as_posix(), "codex"),
        ), strict=True):
            for word in words:
                self.assertIn(word, line)

    def test_the_list_keeps_the_last_known_values(self) -> None:
        write(self.garden, "pyproject.toml", (
            '[tool.loreloom]\nagents = ["codex"]\n'
            '[tool.loreloom.handoffs]\nrepositories = ["Plants"]\n'
            '[tool.loreloom.products.shop.components.web]\n'
            'repository = "git.example.com/mei/web"\n'))
        self.register("garden")
        self.run_tool()
        entry = self.data()["vaults"]["garden"]
        self.assertEqual(entry["agents"], ["codex"])
        self.assertEqual(entry["repositories"], ["Plants", "git.example.com/mei/web"])
        before = self.file.stat().st_mtime_ns
        self.run_tool()
        self.assertEqual(self.file.stat().st_mtime_ns, before)

    def test_a_missing_folder_is_named_and_still_counts(self) -> None:
        self.register("garden", "shop-wiki")
        self.run_tool()
        self.shop.rename(self.root / "away")
        shown = self.run_tool().splitlines()[1]
        self.assertIn("work", shown)
        self.assertIn("missing", shown)
        self.assertEqual(self.data()["vaults"]["shop-wiki"]["agents"], ["codex"])

    def test_a_vault_with_a_wrong_setting_is_named(self) -> None:
        self.register("garden", "shop-wiki")
        self.run_tool()
        write(self.shop, "pyproject.toml", '[tool.loreloom]\nkind = "team"\n')
        shown = self.run_tool().splitlines()[1]
        self.assertIn("work", shown)
        self.assertIn("tool.loreloom.kind", shown)
        self.assertEqual(self.data()["vaults"]["shop-wiki"]["kind"], "work")

    def test_a_damaged_file_stops_each_command(self) -> None:
        for text in ("not toml", "vaults = 3", "[vaults.garden]\n", "vault = 3",
                     '[vaults.garden]\npath = "/x"\n', '[vaults.garden]\npath = 3\nkind = "work"\n',
                     '[vaults.garden]\npath = "/x"\nkind = "team"\n',
                     '[vaults.garden]\npath = "/x"\nkind = "work"\nrepositories = "a"\n',
                     f'person = "mei{chr(64)}example.com"\n'):
            for words in ((), ("person", "mei"), ("tie", "garden"), ("untie",)):
                with self.subTest(text=text, words=words):
                    write(self.config, "config.toml", text)
                    self.assertIn("config.toml", self.run_tool(*words, cwd=self.app, code=2))
                    self.assertEqual(self.file.read_text(encoding="utf-8"), text)

    def test_the_list_works_when_the_file_cannot_change(self) -> None:
        self.register("garden")
        with mock.patch.object(loreloom.vaults.vaultlib, "exchange_file", side_effect=OSError(30, "x")):
            self.assertIn("garden", self.run_tool())


class PersonTests(VaultsCase):
    def test_the_label_is_set(self) -> None:
        for label in ("mei", "Noor B", "美"):
            self.run_tool("person", label)
            self.assertEqual(self.data(), {"person": label})
        self.register("garden", extra='person = "mei"\n')
        self.assertIn("mei", self.run_tool())

    def test_a_wrong_label_is_refused(self) -> None:
        for label in (f"mei{chr(64)}example.com", "agent", "Owner", "", " ", "a/b", "a\nb"):
            with self.subTest(label=label):
                self.assertIn("label", self.run_tool("person", label, code=2))
                self.assertFalse(self.file.exists())


class TieTests(VaultsCase):
    def tied(self) -> dict[str, list[str]]:
        return {name: entry.get("local_repositories", [])
                for name, entry in self.data()["vaults"].items()}

    def test_a_repository_is_tied_and_untied(self) -> None:
        self.register("garden", "shop-wiki")
        linked = self.root / "review-copy"
        git(self.app, "worktree", "add", "--quiet", "-b", "review", str(linked))
        place = (self.app / ".git").as_posix()
        for first, second in ((self.app, linked), (linked, self.app)):
            with self.subTest(first=first.name):
                self.run_tool("tie", "shop-wiki", cwd=first)
                self.assertEqual(self.tied(), {"garden": [], "shop-wiki": [place]})
                before = self.file.stat().st_mtime_ns
                self.assertIn("already", self.run_tool("tie", "shop-wiki", cwd=second))
                self.assertEqual(self.file.stat().st_mtime_ns, before)
                self.assertIn("shop-wiki", self.run_tool("tie", "garden", cwd=second, code=1))
                self.run_tool("untie", cwd=second)
                self.assertEqual(self.tied(), {"garden": [], "shop-wiki": []})
                self.assertIn("not tied", self.run_tool("untie", cwd=first))

    def test_a_wrong_tie_changes_nothing(self) -> None:
        self.register("garden")
        before = self.file.read_text(encoding="utf-8")
        shared = self.repository("web", f"https://demo:token123{chr(64)}git.example.com/shop/web")
        outside = self.root / "outside"
        outside.mkdir()
        git(self.garden, "init", "--quiet")
        for folder, name, words in (
            (self.app, "nothing", "garden"), (outside, "garden", "repository"),
            (shared, "garden", "git.example.com/shop/web"), (self.garden, "garden", "vault"),
        ):
            with self.subTest(folder=folder.name):
                shown = self.run_tool("tie", name, cwd=folder, code=2)
                self.assertIn(words, shown)
                self.assertNotIn("token123", shown)
                self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_a_vault_that_nobody_can_name_gets_no_tie(self) -> None:
        self.register("garden")
        (self.garden / "pyproject.toml").unlink()
        before = self.file.read_bytes()
        self.assertIn("garden", self.run_tool("tie", "garden", cwd=self.app, code=2))
        self.assertEqual(self.file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
