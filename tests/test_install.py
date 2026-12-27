from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import loreloom

from tests.vault_fixtures import (
    HANDOFF_CONFIG, handoff, make_repository, make_vault, vault_config, wiki_page, write,
)

install_agents = loreloom.install_agents

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ("recall", "handoff", "pickup")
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
    paths = [home / agent / "skills" / skill for agent in AGENTS for skill in SKILLS]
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
        self, *arguments: str, links: bool = True, vault: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        script = str((vault or self.vault) / "scripts" / "loreloom.py")
        start = [] if links else ["-c", NO_LINKS]
        return subprocess.run(
            [sys.executable, *start, script, "install", *arguments], cwd=self.root,
            env=self.environment(), capture_output=True, encoding="utf-8", check=False,
        )

    def install(self, *arguments: str, code: int = 0, **options: object) -> str:
        result = self.run_tool(*arguments, **options)  # type: ignore[arg-type]
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout + result.stderr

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
        self.assertIn("config.toml", self.install(code=1))
        self.assertEqual(config.read_text(encoding="utf-8"), 'vault = "/another/vault"\n')
        self.install("--uninstall")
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
            if any("session_hook.py" in hook["command"] for hook in group["hooks"])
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
        moved = self.root / "moved"
        self.vault.rename(moved)
        self.install(vault=moved)
        groups = json.loads(self.claude.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
        self.assertEqual(len(groups), 2)
        self.assertIn(moved.as_posix(), groups[0]["hooks"][0]["command"])
        self.assertEqual(groups[1], {"hooks": [self.OTHER]})

    def test_a_change_of_another_program_at_the_same_time_is_kept(self) -> None:
        self.settings(self.claude, self.sample())
        settings = install_agents.Settings(self.claude)
        settings.add("our command")
        newer = self.settings(self.claude, {"theme": "light"})
        with self.assertRaises(install_agents.Skipped):
            settings.save()
        self.assertEqual(self.claude.read_bytes(), newer)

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
            (self.vault / ".venv").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
