from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts import vaultlib

from tests.vault_fixtures import make_vault, write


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

    def test_environment_variable_wins(self) -> None:
        found = self.resolve({"LORELOOM_VAULT": str(self.env_vault)}, self.repo_vault)
        self.assertEqual(found.path, self.env_vault)
        self.assertEqual(found.source, "LORELOOM_VAULT")

    def test_install_record_beats_the_current_repository(self) -> None:
        found = self.resolve({}, self.repo_vault)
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


if __name__ == "__main__":
    unittest.main()
