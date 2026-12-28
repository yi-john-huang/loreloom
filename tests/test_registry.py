"""One identity for each repository, from any form of its address."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import registry

from tests.vault_fixtures import git, make_repository, write

AT = "@"
TOKEN = "to" + "ken123"


class AddressTests(unittest.TestCase):
    def test_every_form_of_an_address_gives_one_identity(self) -> None:
        for host, path in (
            ("github.com", "owner/vault"),
            ("github.example.com", "owner/vault"),
            ("gitlab.example.com", "group/team/part/vault"),
        ):
            for address in (
                f"https://{host}/{path}",
                f"https://{host}/{path}.git",
                f"https://{host}:443/{path}.git/",
                f"https://{host.upper()}/{path.upper()}.git",
                f"https://demo:{TOKEN}{AT}{host}/{path}.git",
                f"https://{TOKEN}{AT}{host}/{path}?key={TOKEN}#{TOKEN}",
                f"ssh://git{AT}{host}/{path}.git",
                f"ssh://git{AT}{host}:22/{path}.git",
                f"ssh://{host}/{path}",
                f"git{AT}{host}:{path}.git",
                f"git{AT}{host}:/{path}",
                f"{host}:{path}.git",
            ):
                with self.subTest(address=address):
                    self.assertEqual(registry.address_identity(address), f"{host}/{path}")

    def test_another_port_is_another_identity(self) -> None:
        for address, identity in (
            ("https://git.example.com:8443/a/b", "git.example.com:8443/a/b"),
            ("https://git.example.com:22/a/b", "git.example.com:22/a/b"),
            (f"ssh://git{AT}git.example.com:2222/a/b.git", "git.example.com:2222/a/b"),
            (f"ssh://git{AT}git.example.com:443/a/b", "git.example.com:443/a/b"),
            # The first part of an scp path is never a port.
            (f"git{AT}git.example.com:2222/a/b", "git.example.com/2222/a/b"),
        ):
            with self.subTest(address=address):
                self.assertEqual(registry.address_identity(address), identity)

    def test_the_second_ssh_address_of_github_is_github(self) -> None:
        self.assertEqual(
            registry.address_identity(f"ssh://git{AT}ssh.github.com:443/Owner/Vault.git"),
            "github.com/owner/vault")
        self.assertNotEqual(
            registry.address_identity("https://ssh.github.com:443/owner/vault"),
            "github.com/owner/vault")

    def test_an_address_without_a_known_repository_has_no_identity(self) -> None:
        for address in (
            "", "x", "/srv/git/vault.git", "../vault.git", "C:/git/vault.git", "C:\\git\\vault",
            "file:///srv/git/vault.git", "http://github.com/owner/vault", "git://github.com/a/b",
            "ext::sh -c x", "foo::https://github.com/owner/vault",
            f"git{AT}work:owner/vault.git",  # An SSH host alias, without and with a dot.
            f"git{AT}github.com-work:owner/vault.git",
            # Git asks an SSH server for exactly this path.
            f"git{AT}github.com:owner/vault.git#x", f"git{AT}github.com:owner/vault?x",
            f"ssh://git{AT}github.com/owner/vault#x", f"ssh://git{AT}github.com/owner/vault?x",
            f"ssh://git{AT}work/owner/vault.git",
            "https://github.com", "https://github.com/", "https://github.com./owner/vault",
            "https://github.com:port/owner/vault", "https://github.com:99999/owner/vault",
            "https://github.com:0/owner/vault",
            "https://github.com/owner/../other/vault", "https://github.com/owner//vault",
            "https://github.com\\owner/vault", "https://github.com/owner/vault name",
            "https://github.com/owner/vault\n", f"https://github.com?x{AT}other.example/a/b",
            f"[git{AT}github.com:22]:owner/vault", "https://github.com/owner/vau\u212at",
        ):
            with self.subTest(address=address):
                self.assertIsNone(registry.address_identity(address))

    def test_the_host_is_the_one_that_git_contacts(self) -> None:
        for address, identity in (
            (f"https://github.com{AT}other.example/owner/vault", "other.example/owner/vault"),
            (f"https://a{AT}github.com{AT}other.example/a/b", "other.example/a/b"),
            (f"https://github.com:x{AT}other.example/a/b", "other.example/a/b"),
            ("https://github.com/own%65r/vault", "github.com/owner/vault"),
        ):
            with self.subTest(address=address):
                self.assertEqual(registry.address_identity(address), identity)


class SettingTests(unittest.TestCase):
    def test_a_setting_has_the_identity_of_the_address(self) -> None:
        for value, identity in (
            ("github.com/Owner/Vault", "github.com/owner/vault"),
            ("git.example.com/group/team/vault.git", "git.example.com/group/team/vault"),
            ("git.example.com:8443/a/b", "git.example.com:8443/a/b"),
            (" git.example.com/a/b/ ", "git.example.com/a/b"),
            ("ssh.github.com:443/owner/vault", "github.com/owner/vault"),
        ):
            with self.subTest(value=value):
                self.assertEqual(registry.setting_identity(value, "repository"), identity)

    def test_only_private_remote_has_the_short_form(self) -> None:
        self.assertEqual(registry.private_identity("Owner/Vault"), "github.com/owner/vault")
        self.assertEqual(registry.private_identity("git.example.com/a/b"), "git.example.com/a/b")
        self.assertEqual(registry.private_identity("  "), "")
        with self.assertRaises(registry.vaultlib.ToolError):
            registry.setting_identity("owner/vault", "repository")

    def test_a_wrong_setting_is_an_error_without_its_value(self) -> None:
        for value in (
            f"demo{AT}git.example.com/a/b", f"demo:{TOKEN}{AT}git.example.com/a/b",
            f"git{AT}git.example.com:a/b", f"git.example.com/a/b?key={TOKEN}",
            f"git.example.com/a/b#{TOKEN}", f"https://{TOKEN}{AT}git.example.com/a/b",
            "https://git.example.com/a/b", "gitlab/group/vault", "gitlab:8443/vault",
            "git.example.com", "git.example.com/", "git.example.com:x/a",
            "git.example.com:0/a", "git.example.com:65536/a", "vault", "/a/b",
            "git.example.com/a//b", "git.example.com/a b", "owner/", "a%2fb/c",
        ):
            with self.subTest(value=value):
                with self.assertRaises(registry.vaultlib.ToolError) as caught:
                    registry.private_identity(value)
                self.assertEqual(caught.exception.code, 2)
                message = str(caught.exception)
                self.assertIn("private_remote", message)
                self.assertNotIn(TOKEN, message)
                self.assertNotIn("demo", message)


class RepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        patch = mock.patch.dict(
            os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patch.start()
        self.addCleanup(patch.stop)
        self.main = make_repository(self.root / "Garden")
        write(self.main, "a.txt", "a\n")
        git(self.main, "add", ".")
        git(self.main, "commit", "--quiet", "--message", "a")
        self.linked = self.root / "review-copy"
        git(self.main, "worktree", "add", "--quiet", "-b", "review", str(self.linked))

    def assert_same(self, identity: str, remote: bool, name: str) -> None:
        for folder in (self.main, self.linked):
            with self.subTest(folder=folder.name):
                found = registry.identity(folder)
                self.assertEqual((found.text, found.is_remote), (identity, remote))
                self.assertEqual(registry.short_name(folder), name)

    def test_a_linked_worktree_is_its_main_worktree(self) -> None:
        self.assert_same((self.main / ".git").as_posix(), False, "Garden")
        git(self.main, "remote", "add", "origin", f"git{AT}git.example.com:Team/Plants.git")
        self.assert_same("git.example.com/team/plants", True, "Plants")

    def test_the_address_of_a_linked_worktree_does_not_count(self) -> None:
        git(self.main, "remote", "add", "origin", "https://git.example.com/team/plants")
        git(self.main, "config", "extensions.worktreeConfig", "true")
        git(self.linked, "config", "--worktree", "remote.origin.url",
            "https://git.example.com/team/other")
        self.assertIn("other", git(self.linked, "remote", "get-url", "--all", "origin"))
        self.assert_same("git.example.com/team/plants", True, "plants")

    def test_the_own_address_of_the_main_worktree_counts(self) -> None:
        git(self.main, "config", "extensions.worktreeConfig", "true")
        git(self.main, "config", "--worktree", "remote.origin.url",
            "https://git.example.com/team/plants")
        self.assert_same("git.example.com/team/plants", True, "plants")

    def test_an_address_that_names_no_known_repository_gives_a_local_identity(self) -> None:
        local = (self.main / ".git").as_posix()
        git(self.main, "remote", "add", "origin", "x")
        for address in (
            (self.root / "Plants.git").as_posix(), "file:///srv/Plants.git",
            f"git{AT}work:team/Plants.git", f"git{AT}github.com-work:team/Plants.git",
        ):
            with self.subTest(address=address):
                git(self.main, "remote", "set-url", "origin", address)
                self.assert_same(local, False, "Plants")

    def test_the_address_after_the_rewriting_of_git_counts(self) -> None:
        git(self.main, "remote", "add", "origin", "work:team/plants")
        git(self.main, "config", "url.https://git.example.com/.insteadOf", "work:")
        self.assert_same("git.example.com/team/plants", True, "plants")

    def test_a_bare_repository_with_worktrees_has_one_name(self) -> None:
        bare = self.root / "Seeds.git"
        git(self.root, "clone", "--quiet", "--bare", str(self.main), str(bare))
        git(bare, "remote", "remove", "origin")
        copy = self.root / "copy"
        git(bare, "worktree", "add", "--quiet", str(copy), "main")
        for folder in (bare, copy):
            with self.subTest(folder=folder.name):
                self.assertEqual(registry.identity(folder), (bare.as_posix(), False))
                self.assertEqual(registry.short_name(folder), "Seeds")

    def test_a_strict_git_still_reads_the_address_of_a_bare_repository(self) -> None:
        bare = self.root / "Seeds.git"
        git(self.root, "clone", "--quiet", "--bare", str(self.main), str(bare))
        git(bare, "remote", "set-url", "origin", "https://git.example.com/team/seeds")
        copy = self.root / "copy"
        git(bare, "worktree", "add", "--quiet", str(copy), "main")
        with mock.patch.dict(os.environ, {
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.bareRepository",
            "GIT_CONFIG_VALUE_0": "explicit",
        }):
            self.assertEqual(registry.identity(copy), ("git.example.com/team/seeds", True))

    def test_a_folder_outside_git_is_its_own_identity(self) -> None:
        folder = self.root / "plain"
        folder.mkdir()
        self.assertEqual(registry.identity(folder), (folder.as_posix(), False))
        self.assertIsNone(registry.short_name(folder))

    def test_a_subfolder_has_the_identity_of_its_repository(self) -> None:
        inner = self.main / "inner"
        inner.mkdir()
        self.assertEqual(registry.identity(inner), registry.identity(self.main))
        self.assertEqual(registry.short_name(inner), "Garden")


if __name__ == "__main__":
    unittest.main()
