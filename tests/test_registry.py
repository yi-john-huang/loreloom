"""One identity for each repository, from any form of its address."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from scripts import loreloom, registry

from tests.vault_fixtures import git, make_repository, make_vault, write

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


WORK = """kind = "work"
reviewers = ["mei", "noor"]
"""
SHOP = """
[tool.loreloom.products.shop.components.web]
repository = "git.example.com/shop/shop-web"
"""
WRONG_SETTINGS = {  # The settings, the key, and the value in the message.
    "an unknown kind": ('kind = "team"', "tool.loreloom.kind", '"team"'),
    "a kind with a capital letter": ('kind = "Work"', "tool.loreloom.kind", '"Work"'),
    "a kind that is no text": ("kind = true", "tool.loreloom.kind", "true"),
    "agents without a list": ('agents = "codex"', "tool.loreloom.agents", '"codex"'),
    "no agent": ("agents = []", "tool.loreloom.agents", "[]"),
    "an unknown agent": ('agents = ["codex", "helper"]', "tool.loreloom.agents", '"helper"'),
    "an agent two times": ('agents = ["codex", "codex"]', "tool.loreloom.agents", '"codex"'),
    "a work vault without reviewers": ('kind = "work"', "tool.loreloom.reviewers", "[]"),
    "an empty list of reviewers": (
        'kind = "work"\nreviewers = []', "tool.loreloom.reviewers", "[]"),
    "reviewers without a list": ('reviewers = "mei"', "tool.loreloom.reviewers", '"mei"'),
    "a reviewer two times": (
        'reviewers = ["mei", "Mei"]', "tool.loreloom.reviewers", '"Mei"'),
    "the reviewer agent": ('reviewers = ["agent"]', "tool.loreloom.reviewers", '"agent"'),
    "the reviewer owner": ('reviewers = ["Owner"]', "tool.loreloom.reviewers", '"Owner"'),
    "a reviewer with an at sign": (
        f'reviewers = ["mei{AT}example.com"]', "tool.loreloom.reviewers", "example.com"),
    "a reviewer that is no text": ("reviewers = [7]", "tool.loreloom.reviewers", "7"),
    "work items without a table": ("work_items = 1", "tool.loreloom.work_items", "1"),
    "an unknown tracker rule": (
        '[tool.loreloom.work_items]\ntracker = "always"',
        "tool.loreloom.work_items.tracker", '"always"'),
    "an unknown key of the work items": (
        '[tool.loreloom.work_items]\ntrackers = "required"',
        "tool.loreloom.work_items", "trackers"),
    "products without a table": ("products = []", "tool.loreloom.products", "[]"),
    "a product without a table": (
        "[tool.loreloom.products]\nshop = 1", "tool.loreloom.products.shop", "1"),
    "a product with a wrong name": (
        '[tool.loreloom.products."a/b"]', "tool.loreloom.products", '"a/b"'),
    "an unknown key of a product": (
        '[tool.loreloom.products.shop.component.web]\nrepository = "git.example.com/a/b"',
        "tool.loreloom.products.shop", "component"),
    "components without a table": (
        "[tool.loreloom.products.shop]\ncomponents = 3",
        "tool.loreloom.products.shop.components", "3"),
    "a component without a table": (
        "[tool.loreloom.products.shop.components]\nweb = 3",
        "tool.loreloom.products.shop.components.web", "3"),
    "a component with a wrong name": (
        '[tool.loreloom.products.shop.components."a:b"]',
        "tool.loreloom.products.shop.components", '"a:b"'),
    "an unknown key of a component": (
        SHOP + 'path = "apps/web"', "tool.loreloom.products.shop.components.web", "path"),
    "a component without a repository": (
        '[tool.loreloom.products.shop.components.web]\nfolder = "apps/web"',
        "tool.loreloom.products.shop.components.web.repository", "missing"),
    "a component with an empty list": (
        "[tool.loreloom.products.shop.components.web]\nrepository = []",
        "tool.loreloom.products.shop.components.web.repository", "[]"),
    "a repository that is no text": (
        "[tool.loreloom.products.shop.components.web]\nrepository = [7]",
        "tool.loreloom.products.shop.components.web.repository", "7"),
    "a folder that is no text": (
        SHOP + "folder = 7", "tool.loreloom.products.shop.components.web.folder", "7"),
    **{f"the folder {folder}": (
        SHOP + f"folder = '{folder}'", "tool.loreloom.products.shop.components.web.folder",
        folder.replace("\\", "\\\\"),
    ) for folder in ("/", "/apps", "../web", "apps/../web", ".", "./apps", "apps//web", "apps\\web",
                     "C:/apps", " ")},
}


class VaultConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = make_vault(Path(temporary.name).resolve() / "vault")

    def set(self, settings: str) -> None:
        write(self.vault, "pyproject.toml", f"[tool.loreloom]\n{settings}\n")

    def config(self, settings: str) -> registry.VaultConfig:
        self.set(settings)
        return registry.vault_config(self.vault)

    def error(self, settings: str) -> str:
        with self.assertRaises(registry.vaultlib.ToolError) as caught:
            self.config(settings)
        self.assertEqual(caught.exception.code, 2)
        return str(caught.exception)

    def test_a_vault_without_settings_is_personal(self) -> None:
        config = self.config("")
        self.assertEqual(
            (config.kind, config.agents, config.reviewers, config.tracker, config.products),
            ("personal", ("claude-code", "codex"), (), "optional", ()))
        self.assertEqual(self.config('kind = "personal"').kind, "personal")
        (self.vault / "pyproject.toml").unlink()
        self.assertEqual(registry.vault_config(self.vault).kind, "personal")

    def test_the_shipped_settings_are_personal(self) -> None:
        self.assertEqual(
            registry.vault_config(Path(registry.__file__).resolve().parent.parent).kind,
            "personal")

    def test_every_setting_is_read(self) -> None:
        config = self.config(
            WORK + 'agents = ["antigravity", "codex"]\n'
            '[tool.loreloom.work_items]\ntracker = "required"\n' + SHOP
            + 'folder = "apps/web/"\n'
            "[tool.loreloom.products.shop.components.api]\n"
            'repository = ["git.example.com/shop/API.git", "github.com/shop/api"]\n'
            "[tool.loreloom.products.brand]\n")
        self.assertEqual(
            (config.kind, config.agents, config.reviewers, config.tracker),
            ("work", ("antigravity", "codex"), ("mei", "noor"), "required"))
        self.assertEqual(config.products, ("shop", "brand"))
        self.assertEqual(config.components, (
            registry.Component("shop", "web", ("git.example.com/shop/shop-web",), "apps/web"),
            registry.Component(
                "shop", "api", ("git.example.com/shop/api", "github.com/shop/api"), "")))

    def test_two_folders_of_one_repository_are_two_components(self) -> None:
        for second in ('folder = "packages/@team/api"', ""):  # Also a folder in the other one.
            config = self.config(
                SHOP + 'folder = "apps/web"\n[tool.loreloom.products.shop.components.api]\n'
                f'repository = "git.example.com/shop/shop-web"\n{second}')
            self.assertEqual(len(config.components), 2)

    def test_a_wrong_value_names_the_key_and_the_value(self) -> None:
        for name, (settings, key, value) in WRONG_SETTINGS.items():
            with self.subTest(name):
                message = self.error(settings)
                self.assertIn(key, message)
                self.assertIn(value, message)
                self.assertNotIn("\n", message)

    def test_an_address_in_a_wrong_place_is_not_repeated(self) -> None:
        """It can hold a token, also when the setting has the wrong form."""
        path = "tool.loreloom.products.shop.components.web"
        web = "[tool.loreloom.products.shop.components]\nweb = "
        for address in (f"https://demo:{TOKEN}{AT}git.example.com/a/b",
                        f"{TOKEN}{AT}git.example.com/a/b", f"git.example.com/a/b#{TOKEN}",
                        f"https://git.example.com/a/b?key={TOKEN}"):
            for settings, key in (
                (SHOP.replace("git.example.com/shop/shop-web", address), f"{path}.repository"),
                (f'{SHOP.partition("repository")[0]}repository = [7, "{address}"]',
                 f"{path}.repository"),
                (f'{SHOP}folder = "{address}"', f"{path}.folder"),
                (f'{web}"{address}"', path),
                (f'agents = ["{address}"]', "tool.loreloom.agents"),
            ):
                if key.endswith("folder") and "://" not in address:
                    continue  # A folder such as "packages/@team/web" is valid.
                with self.subTest(settings=settings):
                    message = self.error(settings)
                    self.assertIn(key, message)
                    self.assertNotIn(TOKEN, message)

    def test_an_address_without_a_slash_or_as_a_key_is_not_repeated(self) -> None:
        handoffs = 'kind = "work"\nreviewers = ["mei"]\n[tool.loreloom.handoffs]\nrepositories = '
        for settings in (
            f'{handoffs}["{TOKEN}{AT}git.example.com:demo"]',
            f'{SHOP}"https://{TOKEN}{AT}git.example.com/a/b" = 1',
            f'{SHOP}"{TOKEN}{AT}git.example.com:demo" = 1',
        ):
            with self.subTest(settings=settings):
                message = self.error(settings)
                self.assertIn("an address", message)
                self.assertNotIn(TOKEN, message)

    def test_every_address_of_a_repository_counts_for_its_components(self) -> None:
        """A chain of lists means one repository."""
        a, b, c = (f"git.example.com/shop/{name}" for name in "abc")

        def components(*folders: str) -> str:
            return "".join(
                f"[tool.loreloom.products.shop.components.{name}]\n"
                f"repository = {json.dumps(addresses)}\nfolder = {json.dumps(folder)}\n"
                for name, addresses, folder in zip(
                    ("outer", "inner", "deep"), ([a, b], [b, c], c), folders))

        for component in self.config(components("", "src", "src/lib")).components:
            self.assertEqual(sorted(component.repositories), [a, b, c])
        message = self.error(components("", "src", ""))
        self.assertIn("components.outer", message)
        self.assertIn("components.deep", message)

    def test_a_wrong_table_of_handoffs_is_an_error_in_both_kinds(self) -> None:
        for settings in ("", WORK):
            self.assertIn("handoffs", self.error(f'{settings}handoffs = "oops"'))

    def test_one_place_belongs_to_one_component(self) -> None:
        for product in ("shop", "brand"):
            for address, folder in (
                ('"GIT.example.com/shop/Shop-Web"', "apps/web/"),
                ('["github.com/shop/web", "git.example.com/shop/shop-web.git"]', "apps/web"),
            ):
                with self.subTest(product=product, address=address):
                    message = self.error(
                        SHOP + 'folder = "apps/web"\n'
                        f"[tool.loreloom.products.{product}.components.site]\n"
                        f'repository = {address}\nfolder = "{folder}"')
                    self.assertIn("shop.components.web", message)
                    self.assertIn(f"{product}.components.site", message)

    def test_settings_that_cannot_be_read_are_never_a_default(self) -> None:
        write(self.vault, "pyproject.toml", "not toml")
        with self.assertRaisesRegex(registry.vaultlib.ToolError, "pyproject.toml"):
            registry.vault_config(self.vault)
        write(self.vault, "pyproject.toml", "[tool]\nloreloom = 3\n")
        with self.assertRaisesRegex(registry.vaultlib.ToolError, "tool.loreloom"):
            registry.vault_config(self.vault)

    def test_the_commands_stop_before_they_read_a_page(self) -> None:
        def run(*words: str) -> tuple[int, str, str]:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    contextlib.chdir(self.vault.parent), \
                    mock.patch.dict(os.environ, {"LORELOOM_VAULT": str(self.vault)}):
                code = loreloom.main(list(words))
            return code, out.getvalue(), err.getvalue()

        commands = (("recall", "search", "tea"), ("sync",),
                    ("handoff", "start-run", "--bot", "demo-bot", "--run-id", "r1"))
        self.set(WORK)
        self.assertEqual(run(*commands[0])[0], 0)
        self.set('kind = "team"')
        for words in commands:
            with self.subTest(words=words):
                code, out, err = run(*words)
                self.assertEqual((code, out), (2, ""))
                self.assertIn('tool.loreloom.kind', err)
                self.assertIn('"team"', err)


class UserFileTests(unittest.TestCase):
    """The file that names the vaults of one computer."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.folder = self.root / "config"
        self.file = self.folder / "config.toml"
        patch = mock.patch.dict(
            os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        patch.start()
        self.addCleanup(patch.stop)

    def vault(self, place: str, settings: str = "", origin: str | None = None) -> Path:
        vault = make_vault(self.root / place)
        write(vault, "pyproject.toml", f"[tool.loreloom]\n{settings}\n")
        if origin:
            make_repository(vault, origin)
        return vault

    def add(self, *vaults: Path) -> list[str]:
        for vault in vaults:
            with registry.changed_user_file(self.folder) as file:
                file.add(vault)
        return self.names()

    def names(self) -> list[str]:
        return [vault.name for vault in registry.user_file(self.folder).vaults()]

    def data(self) -> dict:
        return tomllib.loads(self.file.read_text(encoding="utf-8"))

    def test_two_vaults_in_both_orders(self) -> None:
        garden, shop = self.vault("garden"), self.vault("shop", WORK)
        for order in ((garden, shop), (shop, garden)):
            with self.subTest(first=order[0].name):
                self.assertEqual(self.add(*order), [vault.name for vault in order])
                before = self.file.stat().st_mtime_ns
                self.add(*order)
                self.assertEqual(self.file.stat().st_mtime_ns, before)
                kinds = {vault.name: vault.kind
                         for vault in registry.user_file(self.folder).vaults()}
                self.assertEqual(kinds, {"garden": "personal", "shop": "work"})
                self.file.unlink()

    def test_the_second_vault_with_a_name_gets_a_number(self) -> None:
        self.assertEqual(
            self.add(self.vault("a/notes"), self.vault("b/Notes"), self.vault("c/notes")),
            ["notes", "Notes-2", "notes-3"])

    def test_two_folders_of_one_repository_are_one_vault(self) -> None:
        first = self.vault("a/notes", origin="https://git.example.com/mei/notes")
        second = self.vault("b/copy", origin=f"git{AT}git.example.com:mei/Notes.git")
        self.assertEqual(self.add(first, second), ["notes"])
        self.assertEqual(self.data()["vaults"]["notes"]["path"], second.as_posix())
        second.rename(self.root / "moved")  # The old folder is gone, and its name stays known.
        self.assertEqual(self.add(self.root / "moved"), ["notes"])
        third, fourth = self.vault("c/one"), self.vault("d/two")
        for folder in (third, fourth):  # Without an address, the place is the identity.
            make_repository(folder)
        self.assertEqual(self.add(third, fourth), ["notes", "one", "two"])

    def test_an_old_file_is_read_and_then_converted(self) -> None:
        garden, shop = self.vault("garden"), self.vault("shop", WORK)
        old = f'vault = "{garden.as_posix()}"\n'
        write(self.folder, "config.toml", old)
        found = registry.user_file(self.folder).vaults()
        self.assertEqual([(vault.name, vault.kind, vault.path) for vault in found],
                         [("garden", "personal", garden)])
        self.assertEqual(self.file.read_text(encoding="utf-8"), old)
        self.assertEqual(self.add(shop), ["garden", "shop"])
        self.assertNotIn("vault", self.data())
        # An old installer can add its line again. The same vault is not there two times.
        write(self.folder, "config.toml", old + self.file.read_text(encoding="utf-8"))
        self.assertEqual(self.names(), ["garden", "shop"])

    def test_an_old_file_with_a_missing_folder_is_not_lost(self) -> None:
        write(self.folder, "config.toml", 'vault = "/nowhere/garden"\n')
        self.assertEqual(self.add(self.vault("shop", WORK)), ["garden", "shop"])
        found = registry.user_file(self.folder).vaults()[0]
        self.assertEqual((found.kind, found.path), ("personal", Path("/nowhere/garden")))
        self.assertIn("missing", found.problem)

    def test_an_unknown_value_stays(self) -> None:
        other = """new = [1, 2.5, true, "a \\"b\\" \\\\ \\u007f \\n 茶"]
day = 2026-12-29
moment = 2026-12-29T10:00:00+08:00
empty = {}
[vaults.garden]
path = "/nowhere/garden"
kind = "work"
colour = "green"
[vaults.garden.more."a b".c]
x = [{y = 1, "z z" = [inf]}]
[[lists]]
name = "one"
"""
        write(self.folder, "config.toml", other)
        before = self.data()
        self.add(self.vault("shop", WORK))
        after = self.data()
        self.assertEqual(after["vaults"].pop("shop")["kind"], "work")
        self.assertEqual(after, before)
        self.assertTrue(self.file.read_text(encoding="utf-8").startswith("#"))

    def test_a_value_that_cannot_be_written_stops_the_change(self) -> None:
        write(self.folder, "config.toml", "new = nan\n")
        self.add(self.vault("garden"))
        before = self.file.read_bytes()
        with mock.patch.object(registry, "_toml_value", return_value='"x"'):
            with self.assertRaisesRegex(registry.vaultlib.ToolError, "cannot be written"):
                self.add(self.vault("shop", WORK))
        self.assertEqual(self.file.read_bytes(), before)

    def test_a_link_to_the_file_stays_a_link(self) -> None:
        real = write(self.root, "dotfiles/loreloom.toml", 'person = "mei"\n')
        self.folder.mkdir()
        self.file.symlink_to(real)
        real.chmod(0o640)
        self.add(self.vault("garden"))
        if os.name != "nt":
            self.assertEqual(real.stat().st_mode & 0o777, 0o640)
        self.assertTrue(self.file.is_symlink())
        self.assertIn("garden", real.read_text(encoding="utf-8"))

    def test_a_save_of_a_person_at_the_same_time_stays(self) -> None:
        self.add(self.vault("garden"))
        mine = self.file.read_text(encoding="utf-8") + "mine = 1\n"
        with self.assertRaisesRegex(registry.vaultlib.ToolError, "at the same time"):
            with registry.changed_user_file(self.folder) as file:
                file.add(self.vault("shop", WORK))
                self.file.write_text(mine, encoding="utf-8")
        self.assertEqual(self.file.read_text(encoding="utf-8"), mine)

    def test_two_checkouts_of_one_vault_are_one_entry(self) -> None:
        for origin in ("https://git.example.com/mei/garden", None):
            for is_old in (True, False):
                with self.subTest(origin=origin, old=is_old):
                    name = f"garden-{bool(origin)}-{is_old}"
                    vault = self.vault(name, origin=origin)
                    if origin is None:
                        make_repository(vault)
                    git(vault, "add", ".")
                    git(vault, "commit", "--quiet", "--message", "a")
                    linked = self.root / f"{name}-linked"
                    git(vault, "worktree", "add", "--quiet", "-b", "side", str(linked))
                    self.file.unlink(missing_ok=True)
                    if is_old:
                        write(self.folder, "config.toml", f'vault = "{vault.as_posix()}"\n')
                    else:
                        self.add(vault)
                    self.assertEqual(self.add(linked), [name])
                    self.assertEqual(self.data()["vaults"][name]["path"], linked.as_posix())

    def test_a_tie_does_not_go_over_to_another_repository(self) -> None:
        vault = self.vault("garden", origin="https://git.example.com/mei/garden")
        self.add(vault)
        with registry.changed_user_file(self.folder) as file:
            file.require("garden")["local_repositories"] = ["/home/mei/notes"]
        self.add(vault)
        self.assertIn("local_repositories", self.data()["vaults"]["garden"])
        git(vault, "remote", "remove", "origin")  # Or a local vault has the folder now.
        self.add(vault)
        self.assertNotIn("local_repositories", self.data()["vaults"]["garden"])
        with registry.changed_user_file(self.folder) as file:
            file.require("garden")["local_repositories"] = ["/home/mei/notes"]
        self.add(vault)  # Without an address, the folder decides.
        self.assertIn("local_repositories", self.data()["vaults"]["garden"])
        git(vault, "remote", "add", "origin", "https://git.example.com/mei/garden")
        self.assertIn("another repository address",
                      registry.user_file(self.folder).vaults()[0].problem)
        self.add(vault)
        self.assertNotIn("local_repositories", self.data()["vaults"]["garden"])
        git(vault, "remote", "set-url", "origin", "https://git.example.com/else/else")
        found = registry.user_file(self.folder).vaults()[0]
        self.assertIn("another repository address", found.problem)
        with registry.changed_user_file(self.folder) as file:
            file.refresh()
        self.assertEqual(self.data()["vaults"]["garden"]["identity"], "git.example.com/mei/garden")
        self.add(vault)
        self.assertNotIn("local_repositories", self.data()["vaults"]["garden"])
        self.assertEqual(registry.user_file(self.folder).vaults()[0].problem, "")

    def test_the_list_says_which_repository_each_vault_is(self) -> None:
        garden = self.vault("garden")
        write(self.folder, "config.toml", f'vault = "{garden.as_posix()}"\n')
        with registry.changed_user_file(self.folder) as file:
            file.refresh()
        self.assertEqual(self.data()["vaults"]["garden"]["identity"], garden.as_posix())
        make_repository(garden)  # It is still the same vault, and it has no address.
        self.assertEqual(registry.user_file(self.folder).vaults()[0].problem, "")

    def test_a_lock_that_was_removed_protects_nothing(self) -> None:
        """The last uninstall removes the file while another command waits for it."""
        lock = self.folder / "config.lock"
        real, count = registry.vaultlib._lock, 0

        def remove_first(stream: object) -> None:
            nonlocal count
            count += 1
            real(stream)
            if count == 1:
                lock.unlink()

        with mock.patch.object(registry.vaultlib, "_lock", remove_first):
            with registry.user_lock(self.folder):
                self.assertTrue(lock.exists())
        self.assertEqual(count, 2)
        self.assertFalse(self.folder.exists())
        write(self.folder, "config.lock", "owner")
        with registry.user_lock(self.folder):
            pass
        self.assertEqual(lock.read_text(encoding="utf-8"), "owner")

    def test_an_error_in_a_change_leaves_the_file(self) -> None:
        self.add(self.vault("garden"))
        before = self.file.read_bytes()
        with self.assertRaises(KeyError), registry.changed_user_file(self.folder) as file:
            file.data["person"] = "mei"
            raise KeyError
        with mock.patch.object(os, "fsync", side_effect=OSError(28, "full")):
            with self.assertRaisesRegex(registry.vaultlib.ToolError, "config.toml"):
                self.add(self.vault("shop", WORK))
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir() if "lock" not in path.name),
                         ["config.toml"])

    def test_two_changes_at_the_same_time_are_both_kept(self) -> None:
        self.add(self.vault("garden"))
        done = []

        def second() -> None:
            with registry.changed_user_file(self.folder) as file:
                file.data["person"] = "mei"
            done.append(True)

        with registry.changed_user_file(self.folder) as file:
            thread = threading.Thread(target=second)
            thread.start()
            thread.join(0.3)
            self.assertEqual(done, [])
            file.add(self.vault("shop", WORK))
        thread.join(10)
        self.assertEqual((self.names(), self.data()["person"]), (["garden", "shop"], "mei"))


class ListedRepositoryTests(unittest.TestCase):
    def test_every_listed_repository_is_known_once(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            def listed(settings: str) -> tuple[str, ...]:
                write(Path(folder), "pyproject.toml", f"[tool.loreloom]\n{settings}")
                return registry.vault_config(Path(folder)).repositories

            handoffs = "[tool.loreloom.handoffs]\nrepositories = "
            self.assertEqual(
                listed(handoffs + '["Notes", "git.example.com/Shop/shop-web"]\n' + SHOP),
                ("Notes", "git.example.com/shop/shop-web"))
            self.assertEqual(listed(WORK + SHOP), ("git.example.com/shop/shop-web",))
            for value in ('["shop-web"]', '"git.example.com/a/b"', "[7]"):
                with self.subTest(value=value), self.assertRaisesRegex(
                        registry.vaultlib.ToolError, "tool.loreloom.handoffs.repositories"):
                    listed(WORK + handoffs + value)


class SelectionCase(unittest.TestCase):
    """A personal vault `garden`, a work vault `shop-wiki`, and repositories."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.folder = self.root / "config"
        patch = mock.patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "LORELOOM_CONFIG_DIR": str(self.folder)})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("LORELOOM_VAULT", None)
        self.garden = self.vault(
            "garden", 'repositories = ["Plants", "git.example.com/mei/seeds"]',
            "https://git.example.com/mei/garden")
        self.shop = self.vault(
            "shop-wiki", 'repositories = ["git.example.com/shop/shop-web"]',
            "https://git.example.com/shop/shop-wiki", WORK)

    def vault(
        self, name: str, handoffs: str = "", origin: str | None = None, settings: str = "",
    ) -> Path:
        vault = make_vault(self.root / name)
        write(vault, "pyproject.toml", f"[tool.loreloom]\n{settings}\n"
              f"[tool.loreloom.handoffs]\nenabled = true\n{handoffs}\n")
        return self.commit(make_repository(vault, origin))

    def commit(self, folder: Path) -> Path:
        write(folder, "a.txt", "a\n")
        git(folder, "add", ".")
        git(folder, "commit", "--quiet", "--message", "a")
        return folder

    def repository(self, name: str, origin: str | None = None) -> Path:
        return self.commit(make_repository(self.root / name, origin))

    def register(self, *vaults: Path) -> None:
        for vault in vaults:
            with registry.changed_user_file(self.folder) as file:
                file.add(vault)

    def linked(self, repository: Path, name: str) -> Path:
        folder = self.root / name
        git(repository, "worktree", "add", "--quiet", "-b", name, str(folder))
        return folder

    def select(self, folder: Path, option: str | None = None, **options) -> registry.Selection:
        return registry.select(folder, option, **options)

    def refuse(self, code: int, folder: Path, option: str | None = None, **options) -> str:
        with self.assertRaises(registry.vaultlib.ToolError) as caught:
            self.select(folder, option, **options)
        self.assertEqual(caught.exception.code, code, caught.exception)
        return str(caught.exception)


PRODUCTS = """
[tool.loreloom.products.shop.components.web]
repository = "git.example.com/shop/shop-web"
[tool.loreloom.products.shop.components.site]
repository = ["git.example.com/shop/mono", "github.com/shop/mono"]
folder = "apps/web"
[tool.loreloom.products.shop.components.admin]
repository = "git.example.com/shop/mono"
folder = "apps/web/admin"
[tool.loreloom.products.brand]
"""


class ComponentTests(SelectionCase):
    def config(self) -> registry.VaultConfig:
        with open(self.shop / "pyproject.toml", "a", encoding="utf-8") as stream:
            stream.write(PRODUCTS)
        return registry.vault_config(self.shop)

    def test_the_longest_folder_wins(self) -> None:
        config = self.config()
        web = self.repository("web", "https://git.example.com/shop/shop-web")
        mono = self.repository("mono", "https://github.com/Shop/Mono.git")
        for folder in ("apps/web/admin/src", "apps/website", "apps/web/lib"):
            (mono / folder).mkdir(parents=True)
        linked = self.linked(mono, "copy")
        (linked / "apps/web").mkdir(parents=True)
        for folder, name in (
            (web, "web"), (web / ".", "web"), (mono, None), (mono / "apps", None),
            (mono / "apps/web", "site"), (mono / "apps/web/lib", "site"),
            (mono / "apps/web/admin", "admin"), (mono / "apps/web/admin/src", "admin"),
            (mono / "apps/website", None), (linked / "apps/web", "site"), (self.garden, None),
            (self.repository("local"), None),
        ):
            with self.subTest(folder=folder.relative_to(self.root).as_posix()):
                found = registry.caller_component(config, folder)
                self.assertEqual(found and found.name, name)

    def test_another_address_of_a_repository_is_the_same_one(self) -> None:
        with open(self.shop / "pyproject.toml", "a", encoding="utf-8") as stream:
            stream.write('[tool.loreloom.products.shop.components.web]\nrepository = '
                         '["git.example.com/shop/shop-web", "git.example.com/mirror/web-copy"]\n')
        config = registry.vault_config(self.shop)
        copy = self.repository("copy", "https://git.example.com/mirror/web-copy")
        other = self.repository("other", "https://git.example.com/mirror/other")
        for name in ("git.example.com/shop/shop-web", "Shop-Web", "web-copy"):
            self.assertTrue(registry.is_other_address(config, name, copy))
            self.assertFalse(registry.is_other_address(config, name, other))
        self.assertFalse(registry.is_other_address(config, "other", copy))

    def test_a_recorded_repository_with_one_component_has_a_product(self) -> None:
        config = self.config()
        for repository, name in (
            ("git.example.com/shop/shop-web", "web"), ("shop-web", "web"), ("Shop-Web", "web"),
            ("git.example.com/shop/mono", None), ("mono", None),  # Two components have it.
            ("github.com/shop/mono", None),
            ("git.example.com/else/shop-web", None), ("web", None), ("", None),
        ):
            with self.subTest(repository=repository):
                found = registry.component_of(config, repository)
                self.assertEqual(found and found.name, name)

    def test_an_unknown_product_or_component_is_named(self) -> None:
        config = self.config()
        for product, component, words in (
            ("shop", "web", ""), ("Shop", None, ""), (None, "admin", ""), ("brand", None, ""),
            (None, None, ""), ("shoes", None, "shoes"), ("shop", "api", "api"),
            ("brand", "web", "web"), ("shoes", "api", "shoes"), (None, "api", "api"),
        ):
            with self.subTest(product=product, component=component):
                found = registry.unknown_place(config, product, component)
                self.assertEqual(bool(found), bool(words))
                self.assertIn(words, found)
                self.assertNotIn("\n", found)


class InsideAVaultTests(SelectionCase):
    def test_a_checkout_uses_itself(self) -> None:
        clone = self.root / "clone"
        git(self.root, "clone", "--quiet", str(self.shop), str(clone))
        git(clone, "remote", "set-url", "origin", "https://git.example.com/shop/shop-wiki")
        linked = self.linked(self.shop, "review")
        for registered in ((), (self.shop,), (self.garden, self.shop)):
            self.register(*registered)
            for folder in (self.shop, self.shop / "Wiki/concepts", clone, linked):
                with self.subTest(registered=len(registered), folder=folder.name):
                    checkout = self.shop if folder.is_relative_to(self.shop) else folder
                    found = self.select(folder)
                    self.assertEqual((found.checkout, found.is_inside), (checkout, True))
                    # The option and the variable can name the same vault.
                    for name in (str(self.shop), str(clone), str(linked)):
                        self.assertEqual(self.select(folder, name).checkout, checkout)
                        with mock.patch.dict(os.environ, {"LORELOOM_VAULT": name}):
                            self.assertEqual(self.select(folder).checkout, checkout)

    def test_another_name_is_refused(self) -> None:
        self.register(self.garden, self.shop)
        for folder, name, path in (
            (self.shop, "garden", self.garden), (self.garden, "shop-wiki", self.shop),
        ):
            for bot in (False, True):
                with self.subTest(folder=folder.name, bot=bot):
                    message = self.refuse(3, folder, name, bot=bot)
                    self.assertIn(name, message)
                    self.assertNotIn(str(self.root), message)
                    self.refuse(3, folder, str(path), bot=bot)
                    with mock.patch.dict(os.environ, {"LORELOOM_VAULT": str(path)}):
                        self.refuse(3, folder, bot=bot)

    def test_a_vault_that_another_vault_lists_is_refused_except_for_a_bot(self) -> None:
        listing = 'repositories = ["git.example.com/shop/shop-wiki"]'
        others = [self.vault(name, listing) for name in ("one", "two")]
        for number in (1, 2):
            self.register(self.shop, *others[:number])
            with self.subTest(number=number):
                self.assertIn("one", self.refuse(3, self.shop))
                self.assertEqual(self.select(self.shop, bot=True).checkout, self.shop)
                with mock.patch.dict(os.environ, {"LORELOOM_VAULT": str(others[0])}):
                    self.refuse(3, self.shop, bot=True)

    def test_a_vault_without_git_works(self) -> None:
        plain = make_vault(self.root / "plain")
        for folder in (plain, plain / "Wiki/concepts"):
            self.assertEqual(self.select(folder).checkout, plain)

    def test_a_repository_inside_a_vault_folder_is_not_the_vault(self) -> None:
        inner = self.commit(make_repository(self.garden / "projects/inner"))
        self.refuse(2, inner)

    def test_the_handoffs_checkout_belongs_to_its_vault(self) -> None:
        linked = self.linked(self.shop, "review")
        self.assertEqual(self.select(linked).home, linked)  # Nobody has a checkout yet.
        git(self.shop, "worktree", "add", "--quiet", "-b", "handoffs", "Handoffs")
        (self.shop / "Handoffs/pyproject.toml").unlink()  # The handoffs branch has none.
        for folder, checkout, home in (
            (self.shop, self.shop, self.shop), (linked, linked, self.shop),
            (self.shop / "Handoffs", self.shop, self.shop),
        ):
            with self.subTest(folder=folder.name):
                found = self.select(folder)
                self.assertEqual((found.checkout, found.home), (checkout, home))
                self.assertEqual(found.settings().vault, home)
        (linked / "Handoffs").mkdir()
        self.assertEqual(self.select(linked).home, linked)

    def test_a_damaged_user_file_stops_all_but_a_bot(self) -> None:
        write(self.folder, "config.toml", "not toml")
        error = io.StringIO()
        with contextlib.redirect_stderr(error):
            self.assertEqual(self.select(self.shop, bot=True).checkout, self.shop)
        self.assertIn("config.toml", error.getvalue())
        self.assertIn("config.toml", self.refuse(2, self.shop))
        self.assertIn("config.toml", self.refuse(2, self.repository("app"), bot=True))
        with mock.patch.dict(os.environ, {"LORELOOM_VAULT": str(self.garden)}):
            self.refuse(2, self.repository("web"))
            self.refuse(2, self.root / "web", bot=True)
            with contextlib.redirect_stderr(error):
                self.refuse(3, self.shop, bot=True)


class ListedRepositorySelectionTests(SelectionCase):
    def test_the_vault_that_lists_the_repository_is_used(self) -> None:
        self.register(self.garden, self.shop)
        web = self.repository("web", f"git{AT}git.example.com:Shop/shop-web.git")
        seeds = self.repository("other-name", "https://git.example.com/mei/seeds.git")
        for folder, vault, other in (
            (web, self.shop, "garden"), (self.linked(web, "copy"), self.shop, "garden"),
            (seeds, self.garden, "shop-wiki"),
        ):
            with self.subTest(folder=folder.name):
                self.assertEqual(self.select(folder).checkout, vault)
                self.assertEqual(self.select(folder, vault.name).checkout, vault)
                self.assertIn(vault.name, self.refuse(3, folder, other))
                with mock.patch.dict(
                        os.environ, {"LORELOOM_VAULT": str(self.root / other)}):
                    self.refuse(3, folder)

    def test_a_repository_of_two_vaults_is_refused(self) -> None:
        self.register(self.garden, self.shop, self.vault(
            "third", 'repositories = ["git.example.com/shop/shop-web"]'))
        web = self.repository("web", "https://git.example.com/shop/shop-web")
        for option in (None, "shop-wiki"):
            message = self.refuse(3, web, option)
            self.assertIn("shop-wiki", message)
            self.assertIn("third", message)

    def test_a_tied_repository_is_listed(self) -> None:
        self.register(self.garden, self.shop)
        app = self.repository("app")
        with registry.changed_user_file(self.folder) as file:
            file.require("shop-wiki")["local_repositories"] = [(app / ".git").as_posix()]
        for folder in (app, self.linked(app, "copy")):
            self.assertEqual(self.select(folder).checkout, self.shop)
            self.assertEqual(registry.require_writer(self.select(folder), folder), "app")

    def test_a_missing_vault_still_counts(self) -> None:
        self.register(self.garden, self.shop)
        self.shop.rename(self.root / "away")
        web = self.repository("web", "https://git.example.com/shop/shop-web")
        self.assertIn("shop-wiki", self.refuse(2, web))
        self.refuse(3, web, "garden")
        plants = self.repository("Plants")  # Short names stay off.
        self.refuse(3, plants, write=True)


class ShortNameTests(SelectionCase):
    def test_a_short_name_counts_without_a_work_vault(self) -> None:
        self.register(self.garden, self.vault("third"))
        for origin in ("https://git.example.com/else/plants", None):
            folder = self.repository(f"{'remote' if origin else 'Plants'}", origin)
            self.assertEqual(self.select(folder).checkout, self.garden)
            self.assertEqual(
                registry.require_writer(self.select(folder), folder), "Plants")

    def test_a_short_name_selects_nothing_beside_a_work_vault(self) -> None:
        self.register(self.garden, self.shop)
        company = self.repository("a", "https://git.example.com/company/plants")
        self.assertIn("git.example.com/company/plants", self.refuse(2, company))
        self.assertIn("git.example.com/company/plants", self.refuse(3, company, write=True))
        found = self.select(company, "garden")
        with self.assertRaises(registry.vaultlib.ToolError) as caught:
            registry.require_writer(found, company)
        self.assertEqual(caught.exception.code, 3)
        self.assertIn("git.example.com/company/plants", str(caught.exception))
        local = self.repository("Plants")
        self.assertIn("loreloom vaults tie", self.refuse(3, local, write=True))

    def test_a_work_vault_that_is_only_named_needs_the_full_name(self) -> None:
        web = self.repository("shop-web", "https://git.example.com/else/shop-web")
        with self.assertRaisesRegex(
                registry.vaultlib.ToolError, "git.example.com/else/shop-web") as caught:
            registry.require_writer(self.select(web, str(self.shop)), web)
        self.assertEqual(caught.exception.code, 3)

    def test_inside_the_vault_its_own_repository_is_always_listed(self) -> None:
        self.register(self.garden, self.shop)
        for vault in (self.garden, self.shop):
            self.assertEqual(registry.require_writer(self.select(vault), vault), vault.name)


class OtherPlaceTests(SelectionCase):
    def setUp(self) -> None:
        super().setUp()
        self.outside = self.root / "outside"
        self.outside.mkdir()

    def test_the_option_comes_before_the_variable(self) -> None:
        self.register(self.garden, self.shop)
        with mock.patch.dict(os.environ, {"LORELOOM_VAULT": str(self.garden)}):
            self.assertEqual(self.select(self.outside).checkout, self.garden)
            self.assertEqual(self.select(self.outside, "shop-wiki").checkout, self.shop)
        self.assertEqual(self.select(self.outside, str(self.shop)).checkout, self.shop)
        self.assertIn("shop-wiki", self.refuse(2, self.outside, "nothing"))
        self.shop.rename(self.root / "away")
        self.assertIn("missing", self.refuse(2, self.outside, "shop-wiki"))

    def test_only_one_personal_vault_is_the_default(self) -> None:
        self.assertIn("LORELOOM_VAULT", self.refuse(2, self.outside))
        self.register(self.garden)
        self.assertEqual(self.select(self.outside).checkout, self.garden)
        self.register(self.shop)
        message = self.refuse(2, self.outside)
        self.assertIn("garden", message)
        self.assertIn("shop-wiki", message)
        (self.folder / "config.toml").unlink()
        self.register(self.shop)
        self.assertIn("shop-wiki", self.refuse(2, self.outside))

    def test_the_public_framework_is_the_last_choice(self) -> None:
        framework = self.vault("framework", origin=f"https://{registry.PUBLIC_FRAMEWORK}")
        found = self.select(framework / "Wiki")
        self.assertEqual((found.checkout, found.is_inside), (framework, False))
        self.assertEqual(self.select(framework, str(self.shop)).checkout, self.shop)
        self.register(self.garden)
        self.assertEqual(self.select(framework).checkout, self.garden)
        self.register(self.shop)
        self.assertEqual(self.select(framework).checkout, framework)

    def test_a_vault_with_a_wrong_setting_is_an_error(self) -> None:
        write(self.garden, "pyproject.toml", '[tool.loreloom]\nkind = "team"\n')
        self.assertIn("tool.loreloom.kind", self.refuse(2, self.garden))
        self.assertIn("tool.loreloom.kind", self.refuse(2, self.outside, str(self.garden)))


if __name__ == "__main__":
    unittest.main()
