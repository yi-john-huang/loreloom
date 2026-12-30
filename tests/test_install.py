from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Callable
from unittest import mock

from scripts import loreloom

from tests.vault_fixtures import (
    HANDOFF_CONFIG, git, handoff, make_repository, make_vault, vault_config, wiki_page, write,
)

install_agents = loreloom.install_agents

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ("recall", "handoff", "pickup", "work-item")
AGENTS = (".claude", ".codex")
WINDOWS = os.name == "nt"
# Runs the command as on a computer that does not let the user make a link.
NO_LINKS = """
import os, runpy, sys
def refuse(*_arguments, **_options):
    raise OSError("a link needs extra rights")
os.symlink = refuse
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def make_tool_vault(root: Path) -> Path:
    """Create a vault that holds the tools, the three skills, and the environment."""
    make_vault(root)
    shutil.copytree(
        ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__")
    )
    for skill in SKILLS:
        shutil.copytree(ROOT / ".agents" / "skills" / skill, root / ".agents" / "skills" / skill)
    write(root, "Wiki/concepts/Tea.md", wiki_page("Green tea"))
    if not WINDOWS:
        (root / ".venv").symlink_to(Path(sys.prefix), target_is_directory=True)
    return root


def snapshot(folder: Path) -> dict[str, tuple[int, int, bytes | str | None]]:
    """Describe every entry, so that a rewrite with the same content also shows."""
    result: dict[str, tuple[int, int, bytes | str | None]] = {}
    for path in sorted(folder.rglob("*")):
        details = path.lstat()
        content: bytes | str | None = None
        if path.is_symlink():
            content = os.readlink(path)
        elif path.is_file():
            content = path.read_bytes()
        result[path.relative_to(folder).as_posix()] = (
            details.st_mtime_ns, details.st_mode, content
        )
    return result


def real_targets() -> dict[str, tuple[int, int] | None]:
    """Look at what the installer would make in the home folder of the real user."""
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "loreloom"
    paths = [home / agent / "skills" / skill
             for agent in (*AGENTS, ".gemini/config") for skill in SKILLS]
    paths += [home / ".local/bin/loreloom", config, config / "installed.json"]
    result: dict[str, tuple[int, int] | None] = {}
    for path in paths:
        exists = os.path.lexists(path)
        details = path.lstat() if exists else None
        result[str(path)] = (details.st_ino, details.st_mtime_ns) if details else None
    return result


class InstallCase(unittest.TestCase):
    before: dict[str, tuple[int, int] | None]

    @classmethod
    def setUpClass(cls) -> None:
        cls.before = real_targets()

    @classmethod
    def tearDownClass(cls) -> None:
        if real_targets() != cls.before:
            raise AssertionError("a test changed the home folder of the real user")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.vault = make_tool_vault(self.root / "the owner's vault")
        self.config = self.home / ".config" / "loreloom"
        self.record = self.config / "installed.json"
        self.launcher = self.home / ".local" / "bin" / "loreloom"

    def environment(self, **extra: str) -> dict[str, str]:
        kept = {
            name: value for name, value in os.environ.items()
            if not name.startswith(("LORELOOM_", "XDG_", "GIT_"))
        }
        return kept | {
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "LORELOOM_CONFIG_DIR": str(self.config),
        } | extra

    def run_tool(
        self, *arguments: str, links: bool = True, vault: Path | None = None,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        script = str((vault or self.vault) / "scripts" / "loreloom.py")
        start = [] if links else ["-c", NO_LINKS]
        return subprocess.run(
            [sys.executable, *start, script, "install", *arguments], cwd=cwd or self.root,
            env=self.environment(), capture_output=True, encoding="utf-8", check=False,
        )

    def install(self, *arguments: str, code: int = 0, **options: object) -> str:
        result = self.run_tool(*arguments, **options)  # type: ignore[arg-type]
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout + result.stderr

    def names(self) -> list[str]:
        text = (self.config / "config.toml").read_text(encoding="utf-8")
        return list(tomllib.loads(text)["vaults"])

    def skill(self, name: str, agent: str = ".claude") -> Path:
        return self.home / agent / "skills" / name


@unittest.skipIf(WINDOWS, "a link needs extra rights on Windows")
class LinkTests(InstallCase):
    def test_both_agents_get_links_to_the_three_skills(self) -> None:
        self.install()
        for agent in AGENTS:
            for name in SKILLS:
                with self.subTest(agent=agent, skill=name):
                    path = self.skill(name, agent)
                    self.assertTrue(path.is_symlink())
                    self.assertEqual(path.resolve(), self.vault / ".agents/skills" / name)
                    self.assertTrue((path / "SKILL.md").is_file())

    def test_a_second_run_changes_nothing(self) -> None:
        self.install()
        before = snapshot(self.home)
        self.assertIn("Nothing to change", self.install())
        self.assertEqual(snapshot(self.home), before)

    def test_no_temporary_entry_stays(self) -> None:
        self.install()
        names = {path.name for path in self.home.rglob("*")}
        self.assertFalse([name for name in names if name.startswith(".loreloom-")])

    def test_a_link_of_the_owner_to_the_same_skill_is_enough_and_stays(self) -> None:
        path = self.skill("recall")
        path.parent.mkdir(parents=True)
        path.symlink_to(self.vault / ".agents/skills/recall")
        self.install()
        self.install("--uninstall")
        self.assertTrue(path.is_symlink())
        self.assertFalse(os.path.lexists(self.skill("handoff")))

    def test_a_moved_vault_is_followed(self) -> None:
        make_repository(self.vault, "https://git.example.com/mei/notes")
        self.install()
        moved = self.root / "moved"
        self.vault.rename(moved)
        self.install(vault=moved)
        self.assertEqual(self.skill("pickup").resolve(), moved / ".agents/skills/pickup")
        self.assertIn(str(moved), self.launcher.read_text(encoding="utf-8"))
        self.assertIn(str(moved), (self.config / "config.toml").read_text(encoding="utf-8"))
        self.install("--uninstall", vault=moved)
        self.assertFalse(os.path.lexists(self.skill("pickup")))

    def test_a_link_that_the_owner_changed_stays(self) -> None:
        self.install()
        other = self.root / "other"
        other.mkdir()
        self.skill("recall").unlink()
        self.skill("recall").symlink_to(other)
        self.assertIn("recall", self.install(code=1))
        self.assertEqual(self.skill("recall").resolve(), other)
        self.assertIn("recall", self.install("--uninstall", code=1))
        self.assertEqual(self.skill("recall").resolve(), other)


@unittest.skipIf(WINDOWS, "runs the shell launcher")
class LauncherTests(InstallCase):
    def launch(self, *arguments: str, **extra: str) -> subprocess.CompletedProcess[str]:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir(exist_ok=True)
        return subprocess.run(
            [str(self.launcher), *arguments], cwd=elsewhere, env=self.environment(**extra),
            capture_output=True, encoding="utf-8", check=False,
        )

    def test_it_works_from_another_folder(self) -> None:
        self.install()
        result = self.launch("recall", "search", "green tea")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Wiki/concepts/Tea.md", result.stdout)

    def test_it_passes_the_exit_status_on(self) -> None:
        self.install()
        self.assertEqual(self.launch("recall", "search", "x", "--since", "never").returncode, 2)

    def test_it_uses_uv_without_an_environment(self) -> None:
        self.install()
        (self.vault / ".venv").unlink()
        tools = self.root / "tools"
        uv = write(tools, "uv", '#!/bin/sh\nprintf "%s\\n" "$@"\n')
        uv.chmod(0o755)
        result = self.launch("a b", PATH=f"{tools}{os.pathsep}{os.environ['PATH']}")
        self.assertEqual(result.stdout.splitlines(), [
            "run", "--project", str(self.vault), "--locked", "python",
            str(self.vault / "scripts" / "loreloom.py"), "a b",
        ])

    def test_the_owner_learns_that_the_folder_is_not_on_the_path(self) -> None:
        self.assertIn("PATH", self.install())

    def test_a_launcher_that_the_owner_changed_stays(self) -> None:
        self.install()
        self.launcher.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
        self.assertIn(str(self.launcher), self.install(code=1))
        self.assertIn(str(self.launcher), self.install("--uninstall", code=1))
        self.assertIn("mine", self.launcher.read_text(encoding="utf-8"))
        self.assertFalse(os.path.lexists(self.skill("recall")))


class WindowsLauncherTests(unittest.TestCase):
    def test_the_command_file_keeps_a_percent_sign_and_uses_windows_lines(self) -> None:
        text = install_agents.windows_launcher(r"C:\My 100% vault")
        self.assertIn('set "VAULT=C:\\My 100%% vault"\r\n', text)
        self.assertEqual(text.count("\n"), text.count("\r\n"))
        self.assertIn(r'"%VAULT%\.venv\Scripts\python.exe" "%VAULT%\scripts\loreloom.py" %*', text)
        self.assertIn('uv run --project "%VAULT%" --locked python', text)


class ForeignTargetTests(InstallCase):
    def test_a_foreign_folder_stays_and_the_other_steps_finish(self) -> None:
        mine = write(self.skill("handoff"), "SKILL.md", "my own skill\n")
        output = self.install(code=1)
        self.assertIn(self.skill("handoff").as_posix(), output)
        self.assertEqual(mine.read_text(encoding="utf-8"), "my own skill\n")
        self.assertTrue((self.skill("pickup") / "SKILL.md").is_file())
        self.assertTrue((self.skill("handoff", ".codex") / "SKILL.md").is_file())
        self.assertTrue((self.config / "config.toml").is_file())
        self.install("--uninstall")
        self.assertEqual(mine.read_text(encoding="utf-8"), "my own skill\n")
        self.assertFalse(os.path.lexists(self.skill("pickup")))

    def test_foreign_files_stay(self) -> None:
        config = write(self.config, "config.toml", 'vault = "/another/vault"\n')
        self.install()
        self.assertEqual(self.names(), ["vault", self.vault.name])
        self.install("--uninstall", cwd=self.vault)
        self.assertEqual(self.names(), ["vault"])
        self.assertTrue(config.is_file())

    def test_a_folder_that_cannot_be_made_is_reported(self) -> None:
        write(self.home, ".claude/skills", "a file, not a folder\n")
        self.assertIn(self.skill("recall").as_posix(), self.install(code=1))
        self.assertTrue((self.skill("recall", ".codex") / "SKILL.md").is_file())

    def test_a_record_that_cannot_be_read_stops_the_command(self) -> None:
        for text in ("{", "[]", '{"items": [{"kind": "link"}]}', '{"items": {"a": 1}}'):
            with self.subTest(text=text):
                write(self.config, "installed.json", text)
                before = snapshot(self.home)
                self.assertIn("installed.json", self.install(code=2))
                self.assertIn("installed.json", self.install("--uninstall", code=2))
                self.assertEqual(snapshot(self.home), before)

    def test_nothing_is_made_when_the_record_cannot_be_written(self) -> None:
        write(self.home, ".config/loreloom", "a file, not a folder\n")
        before = snapshot(self.home)
        self.assertIn("installed.json", self.install(code=2))
        self.assertEqual(snapshot(self.home), before)

    def test_the_public_framework_is_not_a_vault(self) -> None:
        make_repository(self.vault, f"https://{install_agents.registry.PUBLIC_FRAMEWORK}.git")
        self.assertIn("public Loreloom framework", self.install(code=2))
        self.assertEqual(snapshot(self.home), {})

    def test_no_hook_runs_a_program_of_somebody_else(self) -> None:
        mine = write(self.launcher.parent, "loreloom", "#!/bin/sh\necho mine\n")
        self.assertIn("no hook is added", self.install(code=1))
        self.assertFalse((self.home / ".claude/settings.json").exists())
        self.assertFalse((self.home / ".codex/hooks.json").exists())
        self.install("--uninstall")
        self.assertEqual([path for path in self.home.rglob("*") if path.is_file()], [mine])

    @unittest.skipIf(WINDOWS, "makes a link")
    def test_a_linked_user_file_and_a_foreign_lock_file_stay(self) -> None:
        real = write(self.root, "dotfiles/config.toml", "# mine\n")
        self.config.mkdir(parents=True)
        (self.config / "config.toml").symlink_to(real)
        lock = write(self.config, "config.lock", "mine")
        self.install()
        self.install("--uninstall")
        self.assertTrue((self.config / "config.toml").is_symlink())
        self.assertTrue(real.exists())
        self.assertEqual(lock.read_text(encoding="utf-8"), "mine")

    def test_a_folder_without_settings_is_not_a_vault(self) -> None:
        (self.vault / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        self.assertIn("not a vault", self.install(code=2))
        self.assertEqual(snapshot(self.home), {})


class UninstallTests(InstallCase):
    def test_only_the_recorded_items_go(self) -> None:
        mine = write(self.home, ".claude/skills/mine/SKILL.md", "mine\n")
        tool = write(self.home, ".local/bin/other", "tool\n")
        self.install()
        self.install("--uninstall")
        files = [path for path in self.home.rglob("*") if not path.is_dir() or path.is_symlink()]
        self.assertEqual(sorted(files), sorted([mine, tool]))

    def test_a_second_uninstall_has_nothing_to_do(self) -> None:
        self.install()
        self.install("--uninstall")
        self.assertIn("Nothing to change", self.install("--uninstall"))

    def test_an_item_that_the_owner_removed_is_no_problem(self) -> None:
        self.install()
        (self.config / "config.toml").unlink()
        self.install("--uninstall")
        self.assertFalse(self.record.exists())


@unittest.skipIf(WINDOWS, "runs the shell launcher")
class SeveralVaultTests(InstallCase):
    """A personal and a work vault on one computer."""

    def setUp(self) -> None:
        super().setUp()
        self.vault.rename(self.root / "garden")
        self.vault = self.root / "garden"
        self.configure(self.vault, "0.1.0", 'repositories = ["Plants", "notes"]')
        self.shop = make_tool_vault(self.root / "shop-wiki")
        self.configure(self.shop, "0.2.0", 'repositories = ["git.example.com/shop/shop-web"]',
                       'kind = "work"\nreviewers = ["mei"]')
        self.files = (self.home / ".claude/settings.json", self.home / ".codex/hooks.json")

    def install(self, *arguments: str, code: int = 0, **options: object) -> str:
        """Run it in the folder of the vault, as a person does."""
        return super().install(*arguments, code=code, cwd=options["vault"], **options)

    def configure(self, vault: Path, version: str, handoffs: str, settings: str = "") -> None:
        write(vault, "pyproject.toml", (
            f'[project]\nname = "x"\nversion = "{version}"\n[tool.loreloom]\n{settings}\n'
            f"[tool.loreloom.handoffs]\nenabled = true\n{handoffs}\n"))
        write(vault, "Wiki/concepts/Tea.md", wiki_page(f"Green tea of {vault.name}"))

    def launch(self, *arguments: str, cwd: Path | None = None, code: int = 0) -> str:
        result = subprocess.run(
            [str(self.launcher), *arguments], cwd=cwd or self.root, env=self.environment(),
            capture_output=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def state(self) -> dict[str, object]:
        """Return what matters, without the order in which the vaults came."""
        return {
            "names": sorted(self.names()), "launcher": self.launcher.read_bytes(),
            "links": {name: os.readlink(self.skill(name, agent))
                      for agent in AGENTS for name in SKILLS},
            "settings": [path.read_bytes() for path in self.files]}

    def hook(self, folder: Path) -> str:
        command = json.loads(self.files[0].read_text())["hooks"]["SessionStart"][0]["hooks"][0]
        return subprocess.run(
            ["sh", "-c", command["command"]], input=json.dumps({"cwd": str(folder)}),
            env=self.environment(), capture_output=True, encoding="utf-8", check=True).stdout

    def test_both_orders_give_the_same_result(self) -> None:
        states = []
        for order in ((self.vault, self.shop), (self.shop, self.vault)):
            for vault in order:
                self.install(vault=vault)
            states.append(self.state())
            before = snapshot(self.home)
            for vault in order:
                self.assertIn("Nothing to change", self.install(vault=vault))
            self.assertEqual(snapshot(self.home), before)
            for name in ("garden", "shop-wiki"):
                self.assertIn(f"Green tea of {name}", self.launch(
                    "--vault", name, "recall", "search", "tea"))
            for vault in order:
                self.install("--uninstall", vault=vault)
            self.assertEqual([path for path in self.home.rglob("*") if path.is_file()], [])
        self.assertEqual(*states)
        self.assertEqual(states[0]["names"], ["garden", "shop-wiki"])
        self.assertIn(str(self.shop), states[0]["links"]["recall"])  # The newest version.

    def test_the_short_names_that_stop_working_are_named_first(self) -> None:
        self.assertNotIn("Plants", self.install(vault=self.vault))
        shown = self.install(vault=self.shop)
        self.assertLess(shown.index("Plants"), shown.index("shop-wiki"))
        self.assertIn("notes", shown)
        self.configure(self.shop, "0.2.0", 'repositories = ["git.example.com/shop/new"]',
                       'kind = "work"\nreviewers = ["mei"]')
        shown = self.install(vault=self.shop)
        self.assertIn("registered", shown)
        self.assertNotIn("Plants", shown)

    def test_the_other_vault_works_after_an_uninstall(self) -> None:
        write(self.vault, "pyproject.toml", (self.vault / "pyproject.toml").read_text().replace(
            "[tool.loreloom]\n", '[tool.loreloom]\nagents = ["codex"]\n'))
        for vault in (self.vault, self.shop):
            self.install(vault=vault)
        self.install("--uninstall", vault=self.shop)
        self.assertEqual(self.names(), ["garden"])
        self.assertNotIn(str(self.shop), self.launcher.read_text(encoding="utf-8"))
        self.assertTrue(self.skill("recall", ".codex").resolve().is_relative_to(self.vault))
        self.assertIn("Green tea", self.launch("recall", "search", "tea"))
        self.assertTrue(self.files[1].is_file())
        # No vault names Claude Code any more.
        self.assertFalse(os.path.lexists(self.skill("recall")) or self.files[0].exists())

    def test_the_last_uninstall_restores_the_settings(self) -> None:
        odd = b'{"theme":"dark",\r\n     "list": [1,2,\n3] }'
        for path in self.files:
            path.parent.mkdir()
            path.write_bytes(odd)
        for vault in (self.vault, self.shop):
            self.install(vault=vault)
        copies = [path for path in self.config.iterdir() if path.suffix == ".copy"]
        self.assertEqual([path.stat().st_mode & 0o777 for path in copies], [0o600, 0o600])
        document = json.loads(self.files[1].read_text(encoding="utf-8"))
        self.files[1].write_text(json.dumps(document | {"later": True}), encoding="utf-8")
        for vault in (self.vault, self.shop):
            self.install("--uninstall", vault=vault)
        self.assertEqual(self.files[0].read_bytes(), odd)
        self.assertEqual(json.loads(self.files[1].read_text(encoding="utf-8")),
                         {"theme": "dark", "list": [1, 2, 3], "later": True})
        self.assertFalse(self.config.exists())

    def test_the_others_work_when_the_newest_folder_is_missing(self) -> None:
        app = make_repository(self.root / "notes", "https://git.example.com/mei/seeds")
        text = (self.vault / "pyproject.toml").read_text(encoding="utf-8")
        write(self.vault, "pyproject.toml", text.replace('"notes"', '"git.example.com/mei/seeds"'))
        write(self.vault, "Handoffs/projects/seeds/1.md", handoff("Water them", owner="seeds"))
        for vault in (self.vault, self.shop):
            self.install(vault=vault)
        self.shop.rename(self.root / "away")
        before = snapshot(self.home)
        shown = self.launch("--vault", "garden", "recall", "search", "tea")
        self.assertIn("Green tea of garden", shown)
        self.assertIn("loreloom install", shown)
        self.assertIn("Water them", self.hook(app))
        self.assertEqual(snapshot(self.home), before)
        self.install(vault=self.vault)
        self.assertTrue(self.skill("recall").resolve().is_relative_to(self.vault))
        self.assertNotIn("loreloom install", self.launch("recall", "search", "tea", cwd=self.vault))
        self.assertIn("missing", self.launch("vaults"))
        self.launch("--vault", "shop-wiki", "install", "--uninstall")
        self.assertEqual(self.names(), ["garden"])

    def test_the_calling_vault_is_meant(self) -> None:
        self.install(vault=self.shop)  # The launcher runs the code of this vault.
        self.launch("install", cwd=self.vault / "Wiki")
        self.assertEqual(self.names(), ["shop-wiki", "garden"])
        before = snapshot(self.home)
        for words in (("install",), ("install", "--uninstall")):
            shown = self.launch(*words, code=2)
            self.assertIn("--vault", shown)
            self.assertIn("garden", shown)
        self.launch("--vault", "nothing", "install", code=2)
        self.assertEqual(snapshot(self.home), before)
        self.launch("install", "--uninstall", cwd=self.shop)
        self.assertEqual(self.names(), ["garden"])
        self.launch("install", "--uninstall")
        self.assertFalse(self.launcher.exists())

    def test_an_older_framework_never_runs_for_several_vaults(self) -> None:
        """It knows one vault, so it would read the wrong one."""
        self.configure(self.shop, "0.1.0", 'repositories = ["git.example.com/shop/shop-web"]',
                       'kind = "work"\nreviewers = ["mei"]')
        self.install(vault=self.vault)
        for name in ("registry.py", "vaults.py"):
            (self.vault / "scripts" / name).unlink()
        shown = self.install(vault=self.shop)
        self.assertIn("garden has an older Loreloom", shown)
        launcher = self.launcher.read_text(encoding="utf-8")
        self.assertIn(str(self.shop), launcher)
        self.assertNotIn(str(self.vault), launcher)
        self.assertTrue(self.skill("recall").resolve().is_relative_to(self.shop))
        self.assertIn("garden", self.launch("vaults"))
        self.assertIn("Green tea of garden", self.launch(
            "recall", "search", "tea", cwd=self.vault))
        (self.shop / ".venv").unlink()
        self.assertEqual(self.hook(self.shop), "")

    def test_of_two_frameworks_with_one_version_the_newer_one_runs(self) -> None:
        """Phase 2 came without a new version. An older vault can come first by its name."""
        for vault in (self.vault, self.shop):
            write(vault, "pyproject.toml", '[project]\nversion = "0.1.0"\n[tool.loreloom]\n')
        first, second = sorted((self.vault, self.shop))
        vaults = [mock.Mock(path=first), mock.Mock(path=second)]
        self.assertEqual(install_agents._in_order(vaults), [first, second])
        for name in ("work_items", "wiki_files"):  # From phase 3, and from phase 2.
            (first / f"scripts/{name}.py").unlink()
            self.assertEqual(install_agents._in_order(vaults), [second, first])
        (second / "scripts/work_items.py").unlink()
        self.assertEqual(install_agents._in_order(vaults), [second, first])

    def test_a_missing_vault_comes_last_also_without_a_version(self) -> None:
        for vault in (self.vault, self.shop):
            write(vault, "pyproject.toml", "[tool.loreloom]\n")
            self.install(vault=vault)
        self.vault.rename(self.root / "away")
        self.install(vault=self.shop)
        self.assertTrue(self.skill("recall").resolve().is_relative_to(self.shop))
        self.assertNotIn("missing", self.launch("recall", "search", "tea", cwd=self.shop))

    def test_a_missing_vault_is_named_with_the_way_out(self) -> None:
        """Without `origin`, nobody knows that the vault in the new place is the same."""
        self.install(vault=self.vault)
        self.assertNotIn("is missing", self.install(vault=self.shop))
        moved = self.root / "moved garden"
        self.vault.rename(moved)
        shown = self.install(vault=moved)
        command = "loreloom --vault garden install --uninstall"
        self.assertIn(command, shown)
        self.launch(*command.split()[1:])
        self.assertEqual(sorted(self.names()), ["moved garden", "shop-wiki"])
        self.assertNotIn("is missing", self.install(vault=moved))

    def test_the_uninstaller_needs_no_installation_before(self) -> None:
        make_repository(self.vault)
        make_repository(self.shop, "https://git.example.com/shop/shop-wiki")
        for vault in (self.vault, self.shop):
            self.install(vault=vault)
        self.vault.rename(self.root / "away")
        self.shop.rename(self.vault)
        self.install("--uninstall", vault=self.vault)
        self.assertEqual(self.names(), ["garden"])

    def test_ties_that_end_are_named(self) -> None:
        make_repository(self.vault)
        notes = make_repository(self.root / "local notes")
        self.install(vault=self.vault)
        self.launch("vaults", "tie", "garden", cwd=notes)
        self.assertNotIn("tied", self.install(vault=self.vault))
        git(self.vault, "remote", "add", "origin", "https://git.example.com/mei/garden")
        self.assertIn("loreloom vaults tie", self.install(vault=self.vault))

    def test_the_uninstaller_means_the_vault_that_is_here_now(self) -> None:
        for vault in (self.vault, self.shop):
            make_repository(vault, f"https://git.example.com/mei/{vault.name}")
            self.install(vault=vault)
        self.vault.rename(self.root / "away")
        self.shop.rename(self.vault)
        self.install(vault=self.vault)
        self.install("--uninstall", vault=self.vault)
        self.assertEqual(self.names(), ["garden"])
        self.install("--uninstall", vault=self.vault)
        self.assertEqual([path for path in self.home.rglob("*") if path.is_file()], [])

    def test_an_installation_writes_down_what_each_vault_has_now(self) -> None:
        """The last known repositories of a vault count when its folder is missing."""
        make_repository(self.vault, "https://git.example.com/mei/garden")
        for is_old in (True, False):
            with self.subTest(old=is_old):
                (self.config / "config.toml").unlink(missing_ok=True)
                if is_old:
                    write(self.config, "config.toml", f"vault = {json.dumps(str(self.vault))}\n")
                else:
                    self.install(vault=self.vault)
                name = f"git.example.com/mei/seeds-{is_old}".lower()
                self.configure(self.vault, "0.1.0", f'repositories = ["{name}"]')
                self.install(vault=self.shop)
                self.vault.rename(self.root / "away")
                seeds = make_repository(self.root / f"seeds-{is_old}", f"https://{name}")
                self.launch("--vault", "shop-wiki", "recall", "search", "tea", cwd=seeds, code=3)
                (self.root / "away").rename(self.vault)

    def test_two_installers_at_the_same_time_leave_one_correct_record(self) -> None:
        running = [subprocess.Popen(
            [sys.executable, str(vault / "scripts/loreloom.py"), "install"], cwd=vault,
            env=self.environment(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for vault in (self.vault, self.shop) for _ in range(3)]
        for process in running:
            shown = process.communicate()[0].decode()
            self.assertEqual(process.returncode, 0, shown)
        self.assertEqual(sorted(self.names()), ["garden", "shop-wiki"])
        for vault in (self.vault, self.shop):
            self.install("--uninstall", vault=vault)
        self.assertEqual([path for path in self.home.rglob("*") if path.is_file()], [])

    def test_the_label_of_the_person_stays(self) -> None:
        self.install(vault=self.vault)
        self.launch("vaults", "person", "mei")
        self.install("--uninstall", vault=self.vault)
        text = (self.config / "config.toml").read_text(encoding="utf-8")
        self.assertEqual(tomllib.loads(text), {"person": "mei"})

    def test_the_items_of_the_present_installer_are_replaced(self) -> None:
        """Its record holds the user file, and its hook names the script of the vault."""
        old = f"{self.vault}/.venv/bin/python {self.vault}/scripts/session_hook.py 2>/dev/null || :"
        document = {"theme": "dark", "hooks": {"SessionStart": [
            {"hooks": [{"type": "command", "command": old, "timeout": 10}]},
            {"hooks": [HookTests.OTHER]}]}}
        items = []
        for path in self.files:
            write(path.parent, path.name, json.dumps(document, indent=2) + "\n")
            items.append({"path": str(path), "kind": "hook", "command": old, "made": ["hooks"]})
        config = write(self.config, "config.toml", f"vault = {json.dumps(str(self.vault))}\n")
        launcher = write(self.launcher.parent, "loreloom", "#!/bin/sh\nold\n")
        items += [{"path": str(path), "kind": "file",
                   "sha256": install_agents._hash_file(path)} for path in (config, launcher)]
        write(self.config, "installed.json", json.dumps({"items": items}))
        app = make_repository(self.root / "notes")
        write(self.vault, "Handoffs/projects/notes/1.md", handoff("Water them", owner="notes"))
        self.assertIn("Water them", self.hook(app))
        self.install(vault=self.vault)
        for path in self.files:
            groups = json.loads(path.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
            self.assertEqual(len(groups), 2)
            self.assertIn("session-hook --agent", groups[0]["hooks"][0]["command"])
            self.assertEqual(groups[1], {"hooks": [HookTests.OTHER]})
        self.assertIn("Water them", self.hook(app))
        self.assertEqual(self.names(), ["garden"])
        self.install("--uninstall", vault=self.vault)
        self.assertEqual(json.loads(self.files[0].read_text(encoding="utf-8")), {
            "theme": "dark", "hooks": {"SessionStart": [{"hooks": [HookTests.OTHER]}]}})
        self.assertFalse(self.config.exists())


@unittest.skipIf(WINDOWS, "runs the shell launcher")
class AntigravityTests(InstallCase):
    """Antigravity has its own folder, its own form of hooks, and other groups in the file."""

    GROUPS = {
        "status": {"PreInvocation": [{"type": "command", "command": "sh /opt/status.sh"}]},
        "gate": {"enabled": False, "PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "command": "sh /opt/gate.sh"}]}]},
    }

    def setUp(self) -> None:
        super().setUp()
        self.folder = self.home / ".gemini" / "config"
        self.hooks = self.folder / "hooks.json"
        self.name_agents(self.vault, "claude-code", "codex", "antigravity")

    def name_agents(self, vault: Path, *agents: str) -> None:
        write(vault, "pyproject.toml", vault_config(HANDOFF_CONFIG).replace(
            "[tool.loreloom]\n", f"[tool.loreloom]\nagents = {json.dumps(agents)}\n", 1))

    def connect(self) -> bytes:
        """Write the present settings of the owner in an unusual form."""
        write(self.folder, "skills/mine/SKILL.md", "mine\n")
        write(self.folder, "hooks.json", json.dumps(self.GROUPS, indent=3) + "\n\n")
        return self.hooks.read_bytes()

    def group(self) -> dict[str, object] | None:
        return json.loads(self.hooks.read_text(encoding="utf-8")).get("loreloom")

    def test_the_skills_and_one_group_are_added(self) -> None:
        before = self.connect()
        self.install()
        document = json.loads(self.hooks.read_text(encoding="utf-8"))
        command = f"{self.launcher} session-hook --agent antigravity 2>/dev/null || :"
        self.assertEqual(document.pop("loreloom"), {"SessionStart": [
            {"type": "command", "command": command, "timeout": 10}]})
        self.assertEqual(document, self.GROUPS)
        for skill in SKILLS:
            self.assertTrue((self.folder / "skills" / skill / "SKILL.md").is_file())
        self.assertEqual((self.folder / "skills/mine/SKILL.md").read_text(), "mine\n")
        same = snapshot(self.home)
        self.assertIn("Nothing to change", self.install())
        self.assertEqual(snapshot(self.home), same)
        self.install("--uninstall")
        self.assertEqual(self.hooks.read_bytes(), before)
        self.assertEqual([path.name for path in (self.folder / "skills").iterdir()], ["mine"])

    def test_a_group_of_the_owner_with_our_name_stays(self) -> None:
        self.connect()
        mine = {"loreloom": {"Stop": [{"command": "sh /opt/stop.sh"}],
                             "SessionStart": [{"command": "sh /opt/start.sh"}]}}
        write(self.folder, "hooks.json", json.dumps(self.GROUPS | mine))
        self.install()
        self.assertEqual(len(self.group()["SessionStart"]), 2)
        document = json.loads(self.hooks.read_text(encoding="utf-8"))
        write(self.folder, "hooks.json", json.dumps(document | {"later": {}}))
        self.install("--uninstall")
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")),
                         self.GROUPS | mine | {"later": {}})

    def test_a_hook_that_the_owner_changed_stays(self) -> None:
        self.connect()
        self.install()
        document = json.loads(self.hooks.read_text(encoding="utf-8"))
        document["loreloom"]["SessionStart"][0]["timeout"] = 5
        write(self.folder, "hooks.json", json.dumps(document))
        self.assertIn("a hook that you added or changed", self.install("--uninstall", code=1))
        self.assertEqual(json.loads(self.hooks.read_text(encoding="utf-8")), document)
        self.assertFalse(self.record.exists())

    def test_a_file_that_cannot_be_merged_stays(self) -> None:
        for text in ("{", "[]", '{"loreloom": []}', '{"loreloom": {"SessionStart": {}}}'):
            with self.subTest(text=text):
                write(self.folder, "hooks.json", text)
                self.assertIn(self.hooks.as_posix(), self.install(code=1))
                self.assertEqual(self.hooks.read_text(encoding="utf-8"), text)
                self.assertTrue((self.home / ".claude/settings.json").is_file())
                self.install("--uninstall")

    def test_a_missing_folder_is_reported_and_the_others_are_connected(self) -> None:
        shown = self.install()
        self.assertIn("Antigravity", shown)
        self.assertIn(self.folder.as_posix(), shown)
        self.assertFalse((self.home / ".gemini").exists())
        self.assertTrue((self.home / ".codex/hooks.json").is_file())
        self.folder.mkdir(parents=True)
        self.assertNotIn("is not connected", self.install())
        self.assertIsNotNone(self.group())
        self.install("--uninstall")
        self.assertEqual(list(self.folder.rglob("*.json")), [])

    def test_it_stays_connected_while_one_vault_names_it(self) -> None:
        before = self.connect()
        other = make_tool_vault(self.root / "other")
        self.install(vault=other, cwd=other)
        self.assertIsNone(self.group())  # The default is Claude Code and Codex.
        self.install(cwd=self.vault)
        self.assertIsNotNone(self.group())
        self.name_agents(other, "antigravity")
        self.install("--uninstall", cwd=self.vault)
        self.assertIsNotNone(self.group())
        self.assertFalse((self.home / ".claude/settings.json").exists())
        self.name_agents(other, "codex")
        self.install(vault=other, cwd=other)
        self.assertEqual(self.hooks.read_bytes(), before)
        self.install("--uninstall", vault=other, cwd=other)
        self.assertFalse(self.config.exists())

    def test_the_hook_answers_in_the_form_of_antigravity(self) -> None:
        self.connect()
        self.install()
        app = make_repository(self.root / "notes")
        (hook,) = self.group()["SessionStart"]  # type: ignore[index]

        def run(payload: object) -> str:
            result = subprocess.run(
                ["sh", "-c", hook["command"]], input=json.dumps(payload), cwd=self.folder,
                env=self.environment(), capture_output=True, encoding="utf-8", check=True)
            self.assertEqual(result.stderr, "")
            return result.stdout

        payload = {"cwd": str(app), "workspacePaths": [str(app)], "hookEventName": "SessionStart",
                   "conversationId": "x", "modelName": "auto"}
        self.assertEqual(run(payload), "")
        write(self.vault, "Handoffs/projects/notes/1.md", handoff("Water them", owner="notes"))
        answer = json.loads(run(payload))
        text = answer["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertEqual(answer, {"injectSteps": [{"systemMessage": {"systemMessage": text}}]})
        self.assertIn("Water them", text)
        del payload["cwd"]
        self.assertIn("Water them", run(payload))


class CopyTests(InstallCase):
    """The installer copies a skill when the computer does not allow a link."""

    def test_a_copy_replaces_the_link(self) -> None:
        self.install(links=False)
        path = self.skill("recall")
        self.assertFalse(path.is_symlink())
        self.assertEqual(
            (path / "SKILL.md").read_bytes(),
            (self.vault / ".agents/skills/recall/SKILL.md").read_bytes(),
        )
        kinds = {item["kind"] for item in json.loads(self.record.read_text("utf-8"))["items"]}
        self.assertIn("copy", kinds)
        before = snapshot(self.home)
        self.install(links=False)
        self.assertEqual(snapshot(self.home), before)
        self.install("--uninstall")
        self.assertFalse(path.exists())

    def test_a_newer_skill_replaces_an_old_copy(self) -> None:
        self.install(links=False)
        write(self.vault, ".agents/skills/recall/SKILL.md", "newer\n")
        self.install(links=False)
        self.assertEqual(
            (self.skill("recall") / "SKILL.md").read_text(encoding="utf-8"), "newer\n"
        )

    def test_a_copy_that_the_owner_changed_stays(self) -> None:
        self.install(links=False)
        note = write(self.skill("recall"), "note.md", "mine\n")
        self.assertIn("recall", self.install(links=False, code=1))
        self.assertIn("recall", self.install("--uninstall", code=1))
        self.assertTrue(note.is_file())

    @unittest.skipIf(WINDOWS, "makes links")
    def test_each_kind_of_change_by_the_owner_is_seen(self) -> None:
        skill = self.skill("recall")
        same = write(self.root, "same.md", (
            self.vault / ".agents/skills/recall/SKILL.md").read_text(encoding="utf-8"))

        def link_with_the_same_content() -> None:
            (skill / "SKILL.md").unlink()
            (skill / "SKILL.md").symlink_to(same)

        changes = {
            "empty folder": lambda: (skill / "empty").mkdir(),
            "link to a folder": lambda: (skill / "notes").symlink_to(self.root),
            "broken link": lambda: (skill / "later").symlink_to(self.root / "missing"),
            "link with the same content": link_with_the_same_content,
            "new name": lambda: (skill / "SKILL.md").rename(skill / "MINE.md"),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                self.install(links=False)
                change()
                before = snapshot(skill)
                self.assertIn("recall", self.install("--uninstall", code=1))
                self.assertEqual(snapshot(skill), before)
                shutil.rmtree(skill)


class HookTests(InstallCase):
    """The installer adds one entry to a settings file that belongs to the owner."""

    OTHER = {"type": "command", "command": "bash '/opt/other/state.sh' session", "timeout": 10}

    def setUp(self) -> None:
        super().setUp()
        self.claude = self.home / ".claude" / "settings.json"
        self.codex = self.home / ".codex" / "hooks.json"

    def settings(self, path: Path, document: object, **options: object) -> bytes:
        text = json.dumps(document, **({"indent": 2} | options)) + "\n"  # type: ignore[arg-type]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path.read_bytes()

    def sample(self) -> dict[str, object]:
        return {
            "theme": "深色",
            "hooks": {
                "SessionStart": [{"matcher": "^(startup)$", "hooks": [self.OTHER]}],
                "Stop": [{"hooks": [self.OTHER]}],
            },
            "statusLine": {"type": "command", "command": "status"},
        }

    def ours(self, path: Path) -> list[dict[str, object]]:
        """Return each SessionStart group that runs the hook of the vault."""
        groups = json.loads(path.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
        return [
            group for group in groups
            if any("session-hook --agent" in hook["command"] for hook in group["hooks"])
        ]

    def test_one_entry_comes_after_the_hooks_of_the_owner(self) -> None:
        for path in (self.claude, self.codex):
            self.settings(path, self.sample(), ensure_ascii=False)
        output = self.install()
        for path in (self.claude, self.codex):
            with self.subTest(path=path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(list(document), list(self.sample()))
                added = document["hooks"]["SessionStart"].pop()
                self.assertEqual(document, self.sample())
                self.assertEqual(set(added), {"hooks"})
                self.assertEqual(len(added["hooks"]), 1)
                self.assertEqual(added["hooks"][0]["type"], "command")
                self.assertGreater(added["hooks"][0]["timeout"], 2)
        self.assertIn("trust", output)
        self.assertIn("深色", self.claude.read_text(encoding="utf-8"))

    def test_a_missing_file_is_made_and_goes_with_the_entry(self) -> None:
        self.install()
        for path in (self.claude, self.codex):
            self.assertEqual(len(self.ours(path)), 1)
        self.install("--uninstall")
        self.assertFalse(self.claude.exists() or self.codex.exists())

    def test_a_second_run_adds_nothing(self) -> None:
        self.settings(self.claude, self.sample())
        self.install()
        before = snapshot(self.home)
        self.assertNotIn("trust", self.install())
        self.assertEqual(snapshot(self.home), before)

    def test_uninstall_gives_the_same_bytes_back(self) -> None:
        for document, options in (
            (self.sample(), {"ensure_ascii": False}),
            (self.sample(), {"ensure_ascii": False, "indent": "\t"}),
            ({"theme": "dark"}, {}),
            ({"hooks": {}}, {}),
            ({"hooks": {"SessionStart": []}}, {}),
            ({}, {}),
        ):
            with self.subTest(document=document, options=options):
                before = self.settings(self.claude, document, **options)
                self.install()
                self.assertEqual(len(self.ours(self.claude)), 1)
                self.install("--uninstall")
                self.assertEqual(self.claude.read_bytes(), before)

    def test_windows_line_ends_stay(self) -> None:
        before = self.settings(self.claude, self.sample(), ensure_ascii=False)
        before = before.replace(b"\n", b"\r\n")
        self.claude.write_bytes(before)
        self.install()
        content = self.claude.read_bytes()
        self.assertEqual(content.count(b"\n"), content.count(b"\r\n"))
        self.install("--uninstall")
        self.assertEqual(self.claude.read_bytes(), before)

    def test_a_file_that_cannot_be_merged_stays_and_is_reported(self) -> None:
        for text in (
            "{", "", "[]", '{"hooks": []}', '{"hooks": {"SessionStart": {}}}',
            '{"theme": "a", "theme": "b"}', '{} // note',
        ):
            with self.subTest(text=text):
                self.claude.parent.mkdir(exist_ok=True)
                self.claude.write_text(text, encoding="utf-8")
                self.assertIn(self.claude.as_posix(), self.install(code=1))
                self.assertEqual(self.claude.read_text(encoding="utf-8"), text)
                self.assertEqual(len(self.ours(self.codex)), 1)

    def test_uninstall_keeps_a_file_that_it_cannot_read_and_tries_again(self) -> None:
        self.settings(self.claude, self.sample())
        self.install()
        good = self.claude.read_bytes()
        self.claude.write_bytes(good + b"!")
        self.assertIn(self.claude.as_posix(), self.install("--uninstall", code=1))
        self.assertEqual(self.claude.read_bytes(), good + b"!")
        self.claude.write_bytes(good)
        self.install("--uninstall")
        self.assertEqual(self.ours(self.claude), [])

    def test_uninstall_keeps_what_the_owner_added_later(self) -> None:
        self.install()
        document = json.loads(self.claude.read_text(encoding="utf-8"))
        document["hooks"]["SessionStart"][0]["hooks"].append(self.OTHER)
        self.settings(self.claude, document)
        self.install("--uninstall")
        self.assertEqual(
            json.loads(self.claude.read_text(encoding="utf-8")),
            {"hooks": {"SessionStart": [{"hooks": [self.OTHER]}]}},
        )

    def test_an_entry_that_the_owner_removed_is_no_problem(self) -> None:
        self.install()
        before = self.settings(self.claude, self.sample())
        self.claude.with_name("keep").touch()
        self.codex.unlink()
        self.install("--uninstall")
        self.assertEqual(self.claude.read_bytes(), before)
        self.assertFalse(self.codex.exists())

    def test_a_moved_vault_changes_the_entry_in_its_place(self) -> None:
        self.install()
        document = json.loads(self.claude.read_text(encoding="utf-8"))
        document["hooks"]["SessionStart"].append({"hooks": [self.OTHER]})
        self.settings(self.claude, document)
        before = self.claude.read_bytes()
        moved = self.root / "moved"
        self.vault.rename(moved)
        self.install(vault=moved)
        self.assertEqual(self.claude.read_bytes(), before)
        self.assertIn(self.launcher.as_posix(), before.decode())
        self.assertIn(moved.as_posix(), self.launcher.read_text(encoding="utf-8"))

    def test_a_change_of_another_program_at_the_same_time_is_kept(self) -> None:
        self.settings(self.claude, self.sample())
        settings = install_agents.Settings(self.claude)
        settings.add("our command")
        newer = self.settings(self.claude, {"theme": "light"})
        with self.assertRaises(install_agents.Skipped):
            settings.save(settings.render())
        self.assertEqual(self.claude.read_bytes(), newer)

    def test_a_hook_that_the_owner_added_or_changed_stays(self) -> None:
        for case in ("after", "before", "changed"):
            for change in ({"timeout": 45}, {}):
                with self.subTest(case=case, change=change):
                    self.settings(self.claude, {"theme": "dark"})
                    self.install()
                    document = json.loads(self.claude.read_text(encoding="utf-8"))
                    (ours,) = document["hooks"]["SessionStart"]
                    mine = {"matcher": "resume", "hooks": [ours["hooks"][0] | change]}
                    document["hooks"]["SessionStart"] = {
                        "after": [ours, mine], "before": [mine, ours], "changed": [mine]}[case]
                    self.settings(self.claude, document)
                    self.assertIn("a hook that you added", self.install("--uninstall", code=1))
                    self.assertEqual(json.loads(self.claude.read_text(encoding="utf-8")),
                                     {"theme": "dark", "hooks": {"SessionStart": [mine]}})
                    self.assertFalse(self.config.exists())

    def test_a_new_command_does_not_bring_old_settings_back(self) -> None:
        self.settings(self.claude, {"theme": "dark"})
        for is_changed in (False, True):
            with self.subTest(changed=is_changed):
                with mock.patch.object(install_agents, "hook_command", lambda *_words: "old"):
                    self.assertEqual(self.in_process(), 0)
                if is_changed:
                    self.add_setting()
                self.assertEqual(self.in_process(), 0)
                self.assertNotIn('"old"', self.claude.read_text(encoding="utf-8"))
                self.assertEqual(self.in_process("--uninstall"), 0)
                self.assertEqual(json.loads(self.claude.read_text(encoding="utf-8")),
                                 {"theme": "dark"} | ({"later": True} if is_changed else {}))

    def test_a_foreign_file_in_the_place_of_the_copy_stays(self) -> None:
        self.settings(self.claude, {"theme": "dark"})
        before = self.claude.read_bytes()
        with mock.patch.dict(os.environ, self.environment(), clear=True):
            kept = install_agents._copy_of(self.claude)
        write(kept.parent, kept.name, "mine")
        self.assertIn(kept.name, self.install(code=1))
        self.assertEqual(self.claude.read_bytes(), before)
        self.install("--uninstall")
        self.assertEqual(kept.read_text(encoding="utf-8"), "mine")

    def test_a_damaged_copy_is_not_restored(self) -> None:
        self.settings(self.claude, {"theme": "dark"})
        self.install()
        (kept,) = self.config.glob("*.copy")
        kept.write_text("damaged", encoding="utf-8")
        self.install("--uninstall")
        self.assertEqual(json.loads(self.claude.read_text(encoding="utf-8")), {"theme": "dark"})
        self.assertFalse(self.config.exists())

    def in_process(self, *words: str, vault: Path | None = None) -> int:
        """Run the installer here, so that a test can change one of its steps."""
        options = argparse.Namespace(
            vault=str(vault or self.vault), uninstall="--uninstall" in words)
        output = io.StringIO()
        with mock.patch.dict(os.environ, self.environment(), clear=True), (
                contextlib.redirect_stdout(output)), contextlib.redirect_stderr(output):
            return install_agents.run(options)

    def test_a_save_during_each_change_of_the_settings_stays(self) -> None:
        exchange = install_agents.vaultlib.exchange_file
        for has_file in (True, False):
            for word, moment in (("", "before"), ("", "after"), ("--uninstall", "before")):
                with self.subTest(has_file=has_file, word=word, moment=moment):
                    self.claude.unlink(missing_ok=True)
                    if has_file:
                        self.settings(self.claude, {"theme": "dark"})
                    if word:
                        self.assertEqual(self.in_process(), 0)

                    def save(path: Path, *words: object) -> None:
                        if path == self.claude and moment == "before":
                            self.add_setting()
                        exchange(path, *words)
                        if path == self.claude and moment == "after":
                            self.add_setting()

                    with mock.patch.object(install_agents.vaultlib, "exchange_file", save):
                        code = self.in_process(word)
                    self.assertEqual(code, int(moment == "before"))
                    self.in_process("--uninstall")
                    document = json.loads(self.claude.read_text(encoding="utf-8"))
                    self.assertTrue(document.pop("later"))
                    self.assertEqual(document, {"theme": "dark"} if has_file else {})
                    self.assertFalse(self.config.exists())

    def add_setting(self) -> None:
        """Save as an agent does: read all settings, add one, and write them."""
        text = self.claude.read_text(encoding="utf-8") if self.claude.exists() else "{}"
        self.settings(self.claude, json.loads(text) | {"later": True})

    @unittest.skipIf(WINDOWS, "makes links")
    def test_a_stop_after_each_step_leaves_nothing_unknown(self) -> None:
        """A second installation repairs it, and an uninstall removes everything."""
        self.settings(self.claude, {"theme": "dark"})
        self.stop_after_each_step(self.vault)

    @unittest.skipIf(WINDOWS, "makes links")
    def test_a_stop_during_the_installation_of_a_second_vault(self) -> None:
        """Then the launcher and the links change from one version to the next."""
        self.settings(self.claude, {"theme": "dark"})
        newer = make_tool_vault(self.root / "newer")
        write(newer, "pyproject.toml", '[project]\nversion = "9.0"\n[tool.loreloom]\n')
        self.stop_after_each_step(newer, self.vault)

    def stop_after_each_step(self, vault: Path, *first: Path) -> None:
        before = self.contents()
        library, steps = install_agents.vaultlib, 1
        while True:
            for words in (("",), ()):
                for other in first:
                    self.assertEqual(self.in_process(vault=other), 0)
                count = 0

                def stopping(real: Callable[..., object]) -> Callable[..., object]:
                    def step(*given: object, **options: object) -> object:
                        nonlocal count
                        if count >= steps:  # The process does not live any more.
                            raise KeyboardInterrupt
                        count += 1
                        result = real(*given, **options)
                        if count == steps:
                            raise KeyboardInterrupt
                        return result
                    return step

                with contextlib.ExitStack() as patches:
                    for place, name in (
                        (os, "replace"), (os, "rename"), (os, "unlink"), (os, "symlink"),
                        (os, "link"), (library, "_swap"),
                    ):
                        patches.enter_context(mock.patch.object(
                            place, name, stopping(getattr(place, name))))
                    try:
                        self.in_process(vault=vault)
                    except KeyboardInterrupt:
                        is_stopped = True
                    else:
                        is_stopped = False
                with self.subTest(steps=steps, next=words):
                    if "" in words:
                        self.assertEqual(self.in_process(vault=vault), 0)
                        self.assertEqual(len(self.ours(self.claude)), 1)
                        self.assertNotIn("before", self.record.read_text(encoding="utf-8"))
                    for place in (vault, *first):
                        self.assertEqual(self.in_process("--uninstall", vault=place), 0)
                    self.assertEqual(self.contents(), before)
            if not is_stopped:
                break
            steps += 1
        self.assertGreater(steps, 15)

    def contents(self) -> dict[str, bytes | str]:
        """Return each file and link. A stopped command can leave a temporary file."""
        return {
            path.relative_to(self.home).as_posix():
                os.readlink(path) if path.is_symlink() else path.read_bytes()
            for path in self.home.rglob("*")
            if (path.is_symlink() or path.is_file()) and ".loreloom-" not in str(path)}

    @unittest.skipIf(WINDOWS, "uses file modes and links")
    def test_the_mode_and_a_link_to_the_file_stay(self) -> None:
        real = self.root / "dotfiles" / "settings.json"
        self.settings(real, self.sample())
        real.chmod(0o640)
        self.claude.parent.mkdir()
        self.claude.symlink_to(real)
        self.install()
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(real.stat().st_mode & 0o777, 0o640)
        self.assertEqual(len(self.ours(real)), 1)
        self.assertEqual([path.name for path in real.parent.iterdir()], ["settings.json"])

    @unittest.skipIf(WINDOWS, "runs the command in the shell")
    def test_the_command_runs_and_never_fails(self) -> None:
        write(self.vault, "pyproject.toml", vault_config(HANDOFF_CONFIG))
        app = make_repository(self.root / "notes")
        write(self.vault, "Handoffs/projects/notes/20261201T100000Z-a-tea.md",
              handoff("Fix the login test", owner="notes"))
        self.install()
        command = self.ours(self.claude)[0]["hooks"][0]["command"]  # type: ignore[index]
        for state in ("installed", "without the environment"):
            with self.subTest(state=state):
                result = subprocess.run(
                    ["sh", "-c", command], input=json.dumps({"cwd": str(app)}),
                    env=self.environment(), capture_output=True, encoding="utf-8", check=False,
                )
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual("Fix the login test" in result.stdout, state == "installed")
                self.assertEqual((self.vault / ".venv").exists(), state == "installed")
            (self.vault / ".venv").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
