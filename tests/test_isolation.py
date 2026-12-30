"""Every command uses exactly one vault, and two vaults never mix."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import loreloom, registry

from tests.vault_fixtures import (
    git, handoff, make_repository, make_vault, wiki_page, write,
)

SCRIPTS = Path(registry.__file__).resolve().parent
DRAFT = "".join(f"## {name}\n\nText.\n\n" for name in loreloom.handoff.SESSION_SECTIONS)
HANDOFFS = """[tool.loreloom.handoffs]
enabled = true
repositories = [{repositories}]
[tool.loreloom.handoffs.bots.demo-bot]
routine = "digest"
interval_hours = 24
"""
STATE = {"summary": "One digest was made.", "processed": [], "pending": [], "failures": [],
         "carry_over": [], "ignored": []}


class IsolationCase(unittest.TestCase):
    """Two vaults with the same page and the same bot, and one repository for each."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.config = self.root / "config"
        self.garden = self.vault("garden", "personal", '"Plants", "git.example.com/mei/seeds"')
        self.shop = self.vault("shop-wiki", "work", '"git.example.com/shop/shop-web"')
        self.seeds = self.repository("seeds", "https://git.example.com/mei/seeds")
        self.web = self.repository("web", "https://git.example.com/shop/shop-web")
        self.outside = self.root / "outside"
        self.outside.mkdir()

    def vault(self, name: str, kind: str, repositories: str) -> Path:
        vault = make_vault(self.root / name)
        write(vault, "pyproject.toml", (
            f'[tool.loreloom]\nkind = "{kind}"\nreviewers = ["mei"]\n'
            + HANDOFFS.format(repositories=repositories)))
        write(vault, "Wiki/concepts/Tea.md", wiki_page(f"Tea of {name}"))
        write(vault, ".gitignore", "Handoffs/\n.loreloom/\n")
        self.commit(make_repository(vault, f"https://git.example.com/{name}/vault"))
        git(vault, "update-ref", "refs/remotes/origin/master", "HEAD")
        self.run_tool("handoff", "setup", cwd=vault)
        return vault

    def commit(self, folder: Path) -> Path:
        git(folder, "add", ".")
        git(folder, "commit", "--quiet", "--message", "a")
        return folder

    def repository(self, name: str, origin: str | None = None) -> Path:
        folder = make_repository(self.root / name, origin)
        write(folder, "a.txt", "a\n")
        return self.commit(folder)

    def register(self, *vaults: Path) -> None:
        for vault in vaults:
            with registry.changed_user_file(self.config) as file:
                file.data["person"] = "mei"
                file.add(vault)

    def run_tool(
        self, *words: str, cwd: Path, code: int | None = 0, script: str = "loreloom.py",
        data: str = "", **extra: str,
    ) -> str:
        """Run a command, and return its output. With `code=None`, each code is good."""
        kept = {name: value for name, value in os.environ.items()
                if not name.startswith(("LORELOOM_", "GIT_"))}
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / script), *words], cwd=cwd, input=data,
            capture_output=True, encoding="utf-8", env=kept | {
                "LORELOOM_CONFIG_DIR": str(self.config), "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull} | extra)
        if code is not None:
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout + result.stderr

    def brief(self, folder: Path, **extra: str) -> str:
        return self.run_tool(
            cwd=self.outside, script="session_hook.py", data=json.dumps({"cwd": str(folder)}), **extra)

    def commands(self) -> dict[str, tuple[str, ...]]:
        """One call of each command that chooses a vault."""
        draft = write(self.root, "outside/draft.md", DRAFT)
        bench = write(self.root, "outside/bench.yaml", (
            "- question: tea\n  expected: [Wiki/concepts/Tea.md]\n"))
        return {
            "search": ("recall", "search", "tea"),
            "brief": ("recall", "brief", "--project", "x"),
            "owner": ("recall", "brief", "--owner"),
            "bench": ("recall", "bench", str(bench)),
            "write": ("handoff", "write", "session", "--agent", "codex", "--title", "T",
                      "--from", str(draft)),
            "check": ("handoff", "pickup", "Handoffs/projects/x/1.md", "--check"),
            "pickup": ("handoff", "pickup", "Handoffs/projects/x/1.md", "--by", "codex"),
            "close": ("handoff", "close", "Handoffs/projects/x/1.md"),
            "setup": ("handoff", "setup"),
            "sync": ("sync",),
            "work add": ("work", "add", "--title", "W", "--product", "x"),
            "work set": ("work", "set", "Handoffs/work-items/1.md", "--status", "done"),
            "work list": ("work", "list"),
            "work summary": ("work", "summary"),
        }

    def files(self, *vaults: Path) -> dict[str, bytes]:
        """Return each file. The own cache can change, so it counts only for a given vault."""
        return {
            str(path): path.read_bytes() for vault in vaults or (self.garden, self.shop)
            for path in vault.rglob("*") if path.is_file() and ".git" not in path.parts
            and (vaults or ".loreloom" not in path.parts)}


class CommandTests(IsolationCase):
    def test_each_command_uses_the_vault_of_its_repository(self) -> None:
        self.register(self.garden, self.shop)
        for folder, vault, other in (
            (self.seeds, self.garden, "shop-wiki"), (self.web, self.shop, "garden"),
            (self.garden, self.garden, "shop-wiki"), (self.shop, self.shop, "garden"),
        ):
            with self.subTest(folder=folder.name):
                shown = self.run_tool("recall", "search", "tea", cwd=folder)
                self.assertIn(f"Tea of {vault.name}", shown)
                self.assertNotIn(f"Tea of {other}", shown)
                before = self.files()
                for name, words in self.commands().items():
                    with self.subTest(command=name):
                        for refused in (
                            self.run_tool("--vault", other, *words, cwd=folder, code=3),
                            self.run_tool(*words, cwd=folder, code=3,
                                          LORELOOM_VAULT=str(self.root / other)),
                        ):
                            self.assertIn("refused", refused)
                            self.assertNotIn("Tea", refused)
                            self.assertNotIn(str(self.root), refused)
                self.assertEqual(self.files(), before)
                path = self.run_tool(*self.commands()["write"], cwd=folder).splitlines()[0]
                self.assertTrue(path.startswith(f"{vault.as_posix()}/Handoffs/projects/"), path)
                given = Path(path).relative_to(vault).as_posix()
                self.run_tool("handoff", "pickup", given, "--by", "codex", cwd=folder)
                self.run_tool("handoff", "close", given, cwd=folder)

    def test_open_work_of_a_component_is_found_from_the_other_components(self) -> None:
        settings = (self.shop / "pyproject.toml").read_text(encoding="utf-8")
        write(self.shop, "pyproject.toml", settings + "".join(
            f'[tool.loreloom.products.shop.components.{name}]\n'
            f'repository = "git.example.com/shop/{repository}"\n{folder}'
            for name, repository, folder in (
                ("web", "shop-web", ""), ("api", "shop-core", 'folder = "api"\n'),
                ("jobs", "shop-core", 'folder = "jobs"\n'))))
        core = self.repository("core", "https://git.example.com/shop/shop-core")
        places = {"web": self.web, "api": core / "api", "jobs": core / "jobs"}
        self.register(self.garden, self.shop)
        core.joinpath("api").mkdir()
        for place, words, expected in (
            (self.web, (), ("shop", "web")), (core / "api", (), ("shop", "api")),
            (core / "api", ("--component", "jobs"), ("shop", "jobs")),
            (core / "api", ("--product", "other"), ("other", None)),
            (self.shop, ("--product", "shop"), ("shop", None)),
        ):
            with self.subTest(work_item=expected):
                self.run_tool("work", "add", "--title", "W", *words, cwd=place)
                (newest, *_rest) = json.loads(self.run_tool("work", "list", "--json", cwd=place))
                self.assertEqual((newest["product"], newest["component"]), expected)
                self.assertEqual(newest["updated_by"], "mei")
                (self.shop / newest["path"]).unlink()
        self.run_tool("work", "add", "--title", "W", cwd=self.shop, code=2)
        write(self.root, "outside/draft.md", DRAFT)
        search = ("recall", "search", "digest", "--product", "shop", "--status", "open", "--json")
        for place in places.values():
            place.mkdir(exist_ok=True)
        for name, place in places.items():
            with self.subTest(component=name):
                path = Path(self.run_tool(
                    "handoff", "write", "session", "--agent", "codex", "--title",
                    f"Digest of {name}", "--from", str(self.root / "outside/draft.md"),
                    cwd=place).splitlines()[0])
                given = path.relative_to(self.shop).as_posix()
                for other in places.values():
                    for words, expected in (
                        ((), [given]), (("--component", name), [given]),
                        (("--component", "web" if name != "web" else "api"), []),
                    ):
                        found = json.loads(self.run_tool(*search, *words, cwd=other))["results"]
                        self.assertEqual([item["path"] for item in found], expected)
                    self.run_tool("handoff", "pickup", given, "--check", cwd=other)
                self.assertNotIn(given, self.run_tool(*search, cwd=self.seeds))
                self.run_tool("handoff", "pickup", given, "--by", "codex", cwd=place)

    def test_each_command_works_in_its_own_vault(self) -> None:
        self.register(self.garden, self.shop)
        for folder, vault, other, project in (
            (self.seeds, self.garden, self.shop, "seeds"),
            (self.web, self.shop, self.garden, "shop-web"),
        ):
            with self.subTest(folder=folder.name):
                before = self.files(other)
                words = self.commands()
                path = Path(self.run_tool(*words["write"], cwd=folder).splitlines()[0])
                given = path.relative_to(vault).as_posix()
                self.assertIn(given, self.run_tool("recall", "brief", cwd=folder))
                self.assertIn(given, self.run_tool(*words["owner"], cwd=folder))
                self.assertIn(f"{project} | T", self.run_tool(
                    *words["owner"], cwd=folder).replace("/", " | ").replace(path.name, "T"))
                self.assertIn("top1=yes", self.run_tool(*words["bench"], cwd=folder))
                self.assertIn(vault.as_posix(), self.run_tool(*words["setup"], cwd=folder))
                self.assertIn("nothing is shared", self.run_tool("sync", cwd=folder))
                self.assertTrue(self.run_tool(
                    "handoff", "pickup", given, "--check", cwd=folder).startswith("match"))
                for step in (("pickup", given, "--by", "codex"), ("close", given)):
                    self.run_tool("handoff", *step, cwd=folder)
                item = Path(self.run_tool(*words["work add"], cwd=folder).splitlines()[0])
                self.assertTrue(item.is_relative_to(vault), item)
                self.run_tool("work", "set", str(item), "--status", "in-progress", cwd=folder)
                self.assertIn(item.stem, self.run_tool(*words["work list"], cwd=folder))
                self.assertIn("1 in-progress", self.run_tool(*words["work summary"], cwd=folder))
                self.assertIn("status: closed", path.read_text(encoding="utf-8"))
                self.assertEqual(self.files(other), before)

    def test_the_option_comes_before_a_stale_variable(self) -> None:
        self.register(self.garden, self.shop)
        stale = {"LORELOOM_VAULT": str(self.root / "missing")}
        search = ("recall", "search", "tea")
        self.assertIn("Tea of garden", self.run_tool(
            "--vault", "garden", *search, cwd=self.outside, **stale))
        for words, folder in ((search, self.outside), (("--vault", "garden", *search), self.seeds)):
            self.assertIn("LORELOOM_VAULT", self.run_tool(*words, cwd=folder, code=2, **stale))

    def test_the_hook_refuses_the_name_of_another_vault(self) -> None:
        self.register(self.garden, self.shop)
        write(self.shop, "Handoffs/projects/shop-web/1.md", handoff("Plan", owner="shop-web"))
        for name, is_shown in (("shop-wiki", True), ("garden", False)):
            shown = self.run_tool("--vault", name, "session-hook", "--agent", "codex",
                                  cwd=self.outside, data=json.dumps({"cwd": str(self.web)}))
            self.assertEqual("Plan" in shown, is_shown)
            self.assertEqual(bool(shown), is_shown)

    def test_another_vault_in_the_folder_of_a_vault_is_never_used(self) -> None:
        """The ties and the lists of the first vault do not go over to the second one."""
        self.register(self.garden, self.shop)
        notes = self.repository("notes")
        self.run_tool("vaults", "tie", "garden", cwd=notes)
        self.garden.rename(self.root / "away")
        self.shop.rename(self.garden)
        for folder, words in (
            (notes, ()), (self.seeds, ()), (self.outside, ("--vault", "garden")),
        ):
            with self.subTest(folder=folder.name):
                self.assertIn("loreloom install", self.run_tool(
                    *words, "recall", "search", "tea", cwd=folder, code=2))
        draft = write(notes, "draft.md", DRAFT)
        self.assertEqual(registry.select(self.garden, config_dir=self.config).local_repositories, ())
        self.run_tool("handoff", "write", "session", "--agent", "codex", "--title", "T",
                      "--from", str(draft), cwd=self.garden, code=3)
        self.register(self.garden)  # The person says that this is right.
        self.assertIn("Tea of shop-wiki", self.run_tool("recall", "search", "tea", cwd=self.web))
        self.assertIn("cannot use the vault garden", self.run_tool(
            "recall", "search", "tea", cwd=notes, code=2))

    def test_the_name_of_the_vault_that_was_here_is_refused(self) -> None:
        self.register(self.garden, self.shop)
        self.garden.rename(self.root / "away")
        self.shop.rename(self.garden)
        search = ("recall", "search", "tea")
        for is_registered in (False, True):
            with self.subTest(registered=is_registered):
                if is_registered:
                    self.register(self.garden)
                self.assertIn("garden", self.run_tool(
                    "--vault", "garden", *search, cwd=self.garden, code=3))
                # A path means the vault that is there now.
                for words, extra in (
                    ((), {}), ((), {"LORELOOM_VAULT": str(self.garden)}),
                    (("--vault", str(self.garden)), {}),
                ):
                    self.assertIn("Tea of shop-wiki", self.run_tool(
                        *words, *search, cwd=self.garden, **extra))

    def test_a_vault_without_an_address_is_not_the_next_one_in_its_folder(self) -> None:
        """Its ties never lead into the other vault, before and after an installation."""
        write_note = (*self.commands()["write"],)
        for number, (old, new) in enumerate((("work", self.garden), ("personal", self.shop))):
            slot = self.vault(f"slot-{number}", old, "")
            git(slot, "remote", "remove", "origin")
            self.register(slot, new)
            notes = self.repository(f"notes-{number}")
            self.run_tool("vaults", "tie", slot.name, cwd=notes)
            slot.rename(self.root / f"away-{number}")
            new.rename(slot)
            before = self.files(slot)
            for is_installed in (False, True):
                with self.subTest(old=old, installed=is_installed):
                    if is_installed:
                        self.register(slot)
                    for words in (("recall", "search", "tea"), write_note):
                        self.assertIn(slot.name, self.run_tool(*words, cwd=notes, code=2))
                    self.assertEqual(self.files(slot), before)
            self.assertIn(f"Tea of {new.name}", self.run_tool("recall", "search", "tea", cwd=slot))

    def test_a_tie_in_an_old_list_does_not_go_over_to_another_vault(self) -> None:
        """The list of an older version does not say which repository the vault is."""
        git(self.garden, "remote", "remove", "origin")
        write(self.config, "config.toml", f'vault = "{self.garden.as_posix()}"\n')
        notes = self.repository("notes")
        self.run_tool("vaults", "tie", "garden", cwd=notes)
        self.garden.rename(self.root / "away")
        self.shop.rename(self.garden)
        before = self.files(self.garden)
        for words in (("recall", "search", "tea"), self.commands()["write"]):
            self.assertIn("garden", self.run_tool(*words, cwd=notes, code=2))
        self.assertEqual(self.files(self.garden), before)

    def test_a_path_means_the_vault_that_is_there_now(self) -> None:
        self.register(self.garden, self.shop)
        self.garden.rename(self.root / "away")
        self.shop.rename(self.garden)
        self.register(self.garden)
        search, place = ("recall", "search", "tea"), str(self.garden)
        for folder, code in ((self.outside, 0), (self.root / "away", 3), (self.seeds, 3)):
            with self.subTest(folder=folder.name):
                for shown in (
                    self.run_tool("--vault", place, *search, cwd=folder, code=code),
                    self.run_tool(*search, cwd=folder, code=code, LORELOOM_VAULT=place),
                ):
                    self.assertIn("names shop-wiki" if code else "Tea of shop-wiki", shown)

    def test_a_new_address_does_not_stop_the_work_in_the_vault(self) -> None:
        settings = (self.garden / "pyproject.toml").read_text(encoding="utf-8")
        write(self.garden, "pyproject.toml", settings.replace('"Plants"', '"new-garden"'))
        self.register(self.garden)
        git(self.garden, "remote", "set-url", "origin", "https://git.example.com/mei/new-garden")
        for extra in ({}, {"LORELOOM_VAULT": str(self.garden)}):
            self.assertIn("Tea of garden", self.run_tool(
                "recall", "search", "tea", cwd=self.garden, **extra))
        self.assertIn("loreloom install", self.run_tool(
            "recall", "search", "tea", cwd=self.seeds, code=2))

    @unittest.skipIf(os.name == "nt", "runs as root on some systems")
    def test_a_vault_that_git_cannot_read_stops_only_itself(self) -> None:
        for vault, other in ((self.garden, self.shop), (self.shop, self.garden)):
            git(vault, "remote", "remove", "origin")
            self.register(self.garden, self.shop)
            config = vault / ".git/config"
            text = config.read_text(encoding="utf-8")
            config.write_text("[damaged\n", encoding="utf-8")
            own, foreign = (self.web, self.seeds) if vault is self.garden else (self.seeds, self.web)
            with self.subTest(damaged=vault.name):
                for folder in (other, own):
                    self.assertIn(f"Tea of {other.name}", self.run_tool(
                        "recall", "search", "tea", cwd=folder))
                self.run_tool("handoff", "start-run", "--bot", "demo-bot", "--run-id",
                              "r1", cwd=other)
                self.assertIn(vault.name, self.run_tool(
                    "recall", "search", "tea", cwd=foreign, code=2))
                self.assertIn("Git cannot", self.run_tool("vaults", cwd=self.outside))
                draft = write(vault, "draft.md", DRAFT)
                self.run_tool(
                    "handoff", "write", "session", "--agent", "codex", "--title", "T",
                    "--from", str(draft), cwd=own, code=2)
            config.write_text(text, encoding="utf-8")

    def test_a_list_that_is_a_broken_link_is_damaged(self) -> None:
        self.register(self.garden, self.shop)
        company = self.repository("plants", "https://git.example.com/company/plants")
        write(self.garden, "Handoffs/projects/Plants/1.md", handoff("Private", owner="Plants"))
        file = self.config / "config.toml"
        file.rename(self.config / "real.toml")
        file.symlink_to(self.config / "real.toml")
        place = {"LORELOOM_VAULT": str(self.garden)}
        self.assertEqual(self.brief(company, **place), "")
        (self.config / "real.toml").rename(self.config / "away.toml")
        self.assertEqual(self.brief(company, **place), "")
        self.assertIn("config.toml", self.run_tool("recall", "search", "tea", cwd=company, code=2))

    def test_a_failed_git_command_never_opens_the_other_vault(self) -> None:
        self.register(self.garden, self.shop)
        draft = write(self.web, "draft.md", DRAFT)
        real, once = shutil.which("git"), self.root / "once"
        for part in ("remote get-url origin", "--git-common-dir", "--show-toplevel"):
            tool = write(self.root, "bin/git", (
                f'#!/bin/sh\ncase "$*" in *"/web"*"{part}"*) if [ ! -e "{once}" ]; then\n'
                f'touch "{once}"; exit 128; fi;; esac\nexec "{real}" "$@"\n'))
            tool.chmod(0o755)
            before = self.files()
            with self.subTest(part=part):
                self.run_tool(
                    "handoff", "write", "session", "--agent", "codex", "--title", "T", "--from",
                    str(draft), cwd=self.seeds, code=2,
                    PATH=f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
                self.assertTrue(once.exists())
                self.assertEqual(self.files(), before)
            once.unlink(missing_ok=True)

    def test_two_vaults_with_one_repository_stop_each_command(self) -> None:
        self.register(self.garden, self.shop, self.vault(
            "third", "personal", '"git.example.com/shop/shop-web"'))
        before = self.files()
        for name, words in self.commands().items():
            with self.subTest(command=name):
                self.assertIn("third", self.run_tool(*words, cwd=self.web, code=3))
        self.assertEqual(self.files(), before)

    def test_another_place_needs_a_name(self) -> None:
        self.register(self.garden, self.shop)
        self.assertIn("shop-wiki", self.run_tool("recall", "search", "tea", cwd=self.outside, code=2))
        for name in ("garden", "shop-wiki"):
            self.assertIn(f"Tea of {name}", self.run_tool(
                "--vault", name, "recall", "search", "tea", cwd=self.outside))

    def test_a_short_name_writes_nothing_beside_a_work_vault(self) -> None:
        self.register(self.garden)
        company = self.repository("company", "https://git.example.com/company/plants")
        self.run_tool(*self.commands()["write"], cwd=company)
        self.register(self.shop)
        before = self.files()
        for words in (self.commands()["write"], ("--vault", "garden", *self.commands()["write"])):
            shown = self.run_tool(*words, cwd=company, code=3)
            self.assertIn("git.example.com/company/plants", shown)
        self.assertEqual(self.brief(company), "")
        self.assertEqual(self.files(), before)

    def test_the_session_start_gets_the_brief_of_its_vault(self) -> None:
        self.register(self.garden, self.shop)
        for vault, project in ((self.garden, "seeds"), (self.shop, "shop-web")):
            write(vault, f"Handoffs/projects/{project}/1.md", handoff(
                f"Work in {vault.name}", owner=project))
        self.assertIn("Work in garden", self.brief(self.seeds))
        self.assertIn("Work in shop-wiki", self.brief(self.web))
        self.assertEqual(self.brief(self.web, LORELOOM_VAULT=str(self.garden)), "")
        self.assertEqual(self.brief(self.repository("unknown")), "")
        self.shop.rename(self.root / "away")
        self.assertEqual(self.brief(self.web), "")

    def test_a_linked_worktree_has_its_own_pages_and_the_shared_handoffs(self) -> None:
        linked = self.root / "review"
        git(self.garden, "worktree", "add", "--quiet", "-b", "review", str(linked))
        write(linked, "Wiki/concepts/Moss.md", wiki_page("Moss"))
        write(self.garden, "Handoffs/projects/garden/1.md", handoff("Moss again", owner="garden"))
        shown = self.run_tool("recall", "search", "moss", cwd=linked)
        self.assertIn("Wiki/concepts/Moss.md", shown)
        self.assertIn("Handoffs/projects/garden/1.md", shown)
        self.assertNotIn("Wiki/concepts/Moss.md", self.run_tool(
            "recall", "search", "moss", cwd=self.garden))
        path = self.run_tool(*self.commands()["write"], cwd=linked).splitlines()[0]
        self.assertTrue(path.startswith(f"{self.garden.as_posix()}/Handoffs/"), path)


class PathTests(IsolationCase):
    """A path in an argument never reads or changes the other vault."""

    def places(self, vault: Path, component: Path) -> dict[str, Path]:
        """Return folders that belong to a vault, by what they are."""
        name = vault.name
        linked, clone = self.root / f"{name}-linked", self.root / f"{name}-clone"
        git(vault, "worktree", "add", "--quiet", "-b", "side", str(linked))
        git(self.root, "clone", "--quiet", str(vault), str(clone))
        git(clone, "remote", "set-url", "origin", f"https://git.example.com/{name}/vault")
        git(vault / "Handoffs", "commit", "--quiet", "--allow-empty", "--message", "a")
        moved, branch = self.root / f"{name}-moved", self.root / f"{name}-branch"
        git(vault, "worktree", "add", "--quiet", "-b", "inspect", str(moved), "handoffs")
        git(self.root, "clone", "--quiet", "--branch", "handoffs", str(vault), str(branch))
        git(branch, "remote", "set-url", "origin", f"https://git.example.com/{name}/vault")
        return {
            "a worktree of the handoffs": moved, "a clone of the handoffs": branch,
            "the vault": vault, "its handoffs": vault / "Handoffs/projects",
            "its git folder": vault / ".git", "a linked worktree": linked,
            "an unregistered clone": clone, "a component": component,
        }

    def test_a_path_of_the_other_vault_is_refused(self) -> None:
        self.register(self.garden, self.shop)
        secret = "Private plan of the other vault"
        for own, folder, places in (
            (self.garden, self.seeds, self.places(self.shop, self.web)),
            (self.shop, self.web, self.places(self.garden, self.seeds)),
        ):
            link = self.root / f"link-from-{own.name}"
            for name, place in places.items():
                write(place, "inner/secret-title.md", DRAFT.replace("Text.", secret))
                link.symlink_to(place / "inner")
                target = place / "inner/secret-title.md"
                before = self.files()
                for given in (
                    str(target), os.path.relpath(target, folder), str(link / target.name),
                ):
                    commands = {
                        "write": ("handoff", "write", "session", "--agent", "codex", "--title",
                                  "T", "--from", given),
                        "bench": ("recall", "bench", given),
                        "check": ("handoff", "pickup", given, "--check"),
                        "pickup": ("handoff", "pickup", given, "--by", "codex"),
                        "close": ("handoff", "close", given),
                        "sync": ("sync", "--keep", "mine", given),
                        "work set": ("work", "set", given, "--status", "done"),
                        "work add": ("work", "add", "--title", "T", "--product", "x", "--body", given),
                        "item": ("handoff", "write", "session", "--agent", "codex", "--title", "T",
                                 "--from", str(target), "--item", given),
                    }
                    for command, words in commands.items():
                        with self.subTest(own=own.name, place=name, given=given, command=command):
                            shown = self.run_tool(*words, cwd=folder, code=3)
                            self.assertIn("another vault", shown)
                            self.assertNotIn("secret", shown)
                            self.assertNotIn("Private", shown)
                    with self.subTest(own=own.name, place=name, given=given, command="end-run"):
                        given = os.path.relpath(target, own) if ".." in given else given
                        shown = self.run_tool(
                            "handoff", "end-run", "--bot", "demo-bot", "--run-id", "r1",
                            "--state", given, cwd=own, code=3)
                        self.assertNotIn("secret", shown)
                self.assertEqual(self.files(), before)
                link.unlink()

    def test_a_work_item_that_is_a_link_to_the_other_vault(self) -> None:
        self.register(self.garden, self.shop)
        ids = {}
        for vault in (self.garden, self.shop):
            address = "7" if vault == self.shop else "8"
            shown = self.run_tool("work", "add", "--title", f"Private {vault.name}", "--product", "x",
                                  "--tracker", f"https://tracker.example.com/{address}", cwd=vault)
            ids[vault] = Path(shown.splitlines()[0])
        own, other = ids[self.garden], ids[self.shop]
        draft = write(self.garden, "draft.md", DRAFT)
        commands = {
            "set": ("work", "set", own.stem, "--status", "done", "--result", "x"),
            "item": ("handoff", "write", "session", "--agent", "codex", "--title", "T",
                     "--from", str(draft), "--item", own.stem),
            "add": ("work", "add", "--title", "T", "--product", "x", "--tracker",
                    "https://tracker.example.com/7"),
            "list": ("work", "list"), "summary": ("work", "summary"), "sync": ("sync",),
            "brief": ("recall", "brief"), "start": ("recall", "brief", "--start"),
        }
        with other.open("a", encoding="utf-8") as stream:
            stream.write("Secret plan\n")
        text = other.read_bytes()
        for place in (own, own.parent, self.garden / "Handoffs"):
            place.rename(self.root / "away")
            place.symlink_to(self.shop / place.relative_to(self.garden)
                             if place != own else other)
            for command, words in commands.items():
                with self.subTest(place=place.name, command=command):
                    is_strict = command in ("set", "item") and place.name != "Handoffs"
                    code = 3 if is_strict else 0 if place == own and command == "add" else None
                    shown = self.run_tool(*words, cwd=self.garden, code=code)
                    if command in ("set", "item"):
                        self.assertIn("not saved", shown)
                    self.assertNotIn("Private shop", shown)
                    self.assertNotIn(other.stem, shown)
                    self.assertTrue(place.is_symlink())
                    self.assertEqual(other.read_bytes(), text)
                    self.assertEqual(len(list(other.parent.glob("*.md"))), 1)
            place.unlink()
            (self.root / "away").rename(place)

    def test_a_folder_of_work_items_that_is_a_link_to_another_place(self) -> None:
        self.register(self.garden)
        folder, outside = self.garden / "Handoffs/work-items", self.root / "outside/items"
        write(outside, "SecretCard.md", "---\ntype: work-item\ntitle: Private plan\n---\n")
        before = (outside / "SecretCard.md").read_bytes()
        shutil.rmtree(folder, ignore_errors=True)
        folder.symlink_to(outside)
        draft = write(self.garden, "draft.md", DRAFT)
        for words in (("work", "set", "SecretCard", "--status", "in-progress"),
                      ("handoff", "write", "session", "--agent", "codex", "--title", "T",
                       "--from", str(draft), "--item", "SecretCard")):
            with self.subTest(command=words[0]):
                shown = self.run_tool(*words, cwd=self.garden, code=None)
                self.assertNotIn("Private plan", shown)
                if words[0] == "work":
                    self.assertIn("not saved", shown)
        self.assertEqual((outside / "SecretCard.md").read_bytes(), before)

    def write_from(self, path: Path, folder: Path, code: int) -> str:
        return self.run_tool("handoff", "write", "session", "--agent", "codex", "--title", "T",
                             "--from", str(path), cwd=folder, code=code)

    def test_a_damaged_vault_keeps_its_files(self) -> None:
        self.register(self.garden, self.shop)
        draft = write(self.shop, "draft.md", DRAFT)
        damaged = '[tool.loreloom]\nkind = "work"\nreviewers = [\n'
        for text in (damaged, "[broken\n", ""):
            with self.subTest(text=text):
                write(self.shop, "pyproject.toml", text)
                self.assertIn("another vault", self.write_from(draft, self.seeds, 3))
                self.run_tool("--vault", "garden", "recall", "search", "tea", cwd=self.shop, code=3)
                self.run_tool("recall", "search", "tea", cwd=self.shop, code=2)
        git(self.shop, "remote", "set-url", "origin", "https://git.example.com/shop/new-address")
        for text in (damaged, ""):
            write(self.shop, "pyproject.toml", text)
            for place in ("draft.md", "Handoffs/draft.md"):
                self.assertIn("another vault", self.write_from(
                    write(self.shop, place, DRAFT), self.seeds, 3))
        (self.config / "config.toml").unlink()
        self.register(self.garden)
        write(self.shop, "pyproject.toml", damaged)
        self.assertIn("another vault", self.write_from(draft, self.seeds, 3))

    def test_a_space_at_the_end_of_a_folder_is_a_part_of_its_name(self) -> None:
        self.register(self.garden, self.shop)
        draft = write(self.shop, "draft.md", DRAFT)
        other = self.vault("garden ", "personal", "")  # Another vault beside the first one.
        write(other, "Wiki/concepts/Tea.md", wiki_page("Tea with a space"))
        self.assertIn("with a space", self.run_tool("recall", "search", "tea", cwd=other))
        self.shop.rename(self.root / "shop-wiki ")
        self.write_from(self.root / "shop-wiki " / draft.name, self.seeds, 3)

    def test_a_link_that_changes_during_the_check_gives_no_other_file(self) -> None:
        self.register(self.garden, self.shop)
        own, other = write(self.garden, "own.md", "own"), write(self.shop, "other.md", "other")
        link = self.outside / "link.md"
        chosen = registry.select(self.garden, config_dir=self.config)
        check = registry.require_path

        def point_to(target: Path) -> None:
            link.unlink(missing_ok=True)
            link.symlink_to(target)

        def before(*words: object) -> Path:
            point_to(own)
            return check(*words)

        def after(*words: object) -> Path:
            place = check(*words)
            point_to(other)
            return place

        point_to(other)
        with mock.patch.object(registry, "require_path", before):
            with self.assertRaisesRegex(registry.vaultlib.ToolError, "changed during"):
                registry.read_path(chosen, link, "--from")
        point_to(own)
        with mock.patch.object(registry, "require_path", after):
            self.assertEqual(registry.read_path(chosen, link, "--from"), b"own")

    def test_a_pipe_is_read(self) -> None:
        draft = write(self.outside, "draft.md", DRAFT)
        result = subprocess.run(
            f'cat "{draft}" | "{sys.executable}" "{SCRIPTS / "loreloom.py"}" handoff write session '
            "--agent codex --title Pipe --from /dev/stdin", shell=True, cwd=self.garden,
            capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_linked_tool_folder_is_not_used(self) -> None:
        """The cache and the state of a run stay in their own vault."""
        self.register(self.garden, self.shop)
        other = self.garden / ".loreloom"
        write(other, "runs/demo-bot/r2.json", json.dumps(
            {"picked_up": [], "no_prior_state": "Private reason"}))
        (self.shop / ".loreloom").rename(self.root / "old") if (
            self.shop / ".loreloom").exists() else None
        (self.shop / ".loreloom").symlink_to(other)
        before = self.files(self.garden)
        for path in (self.shop / "Wiki").rglob("*.md"):
            os.utime(path, (1000, 1000))
        self.assertIn("Tea of shop-wiki", self.run_tool("recall", "search", "tea", cwd=self.web))
        state = write(self.outside, "state.json", json.dumps(STATE))
        names = ("--bot", "demo-bot", "--run-id")
        self.run_tool("handoff", "start-run", *names, "r1", cwd=self.shop)
        self.run_tool("handoff", "end-run", *names, "r2", "--state", str(state), cwd=self.shop)
        self.assertEqual(self.files(self.garden), before)
        for path in (self.shop / "Handoffs/bots").rglob("*.md"):
            self.assertNotIn("Private", path.read_text(encoding="utf-8"))

    def test_a_linked_folder_of_a_bot_is_not_read(self) -> None:
        self.register(self.garden, self.shop)
        write(self.shop, "Handoffs/bots/demo-bot/1.md", handoff(
            "Run", kind="run", owner="demo-bot", created="2035-02-20T12:34:56Z"))
        folder = self.garden / "Handoffs/bots/demo-bot"
        folder.symlink_to(self.shop / "Handoffs/bots/demo-bot")
        shown = self.run_tool("recall", "brief", "--owner", cwd=self.seeds)
        self.assertIn("demo-bot | no run handoff yet", shown)
        folder.unlink()
        write(folder, "1.md", handoff("Run", kind="run", owner="demo-bot"))
        self.assertIn("2026-12-01", self.run_tool("recall", "brief", "--owner", cwd=self.seeds))

    def test_a_vault_inside_the_pages_of_a_vault_is_not_searched(self) -> None:
        self.register(self.garden, self.shop)
        write(self.shop, "Wiki/concepts/Plan.md", wiki_page(
            "Tea plan", extra="projects: [seeds]\n"))
        self.commit(self.shop)
        for place in ("Wiki/concepts/shop", "Wiki/entities"):
            with self.subTest(place=place):
                folder = self.garden / place
                if folder.exists():
                    folder.rmdir()
                git(self.root, "clone", "--quiet", str(self.shop), str(folder))
                write(folder, "Tea.md", wiki_page("Tea of the other vault"))
                shown = self.run_tool("recall", "search", "tea", cwd=self.seeds)
                self.assertIn("Tea of garden", shown)
                for title in ("Tea of shop-wiki", "Tea of the other", "Tea plan"):
                    self.assertNotIn(title, shown)
                self.assertNotIn("Tea plan", self.brief(self.seeds))
                shutil.rmtree(folder)

    def test_pages_in_a_repository_of_their_own_are_not_searched(self) -> None:
        make_repository(self.garden / "Wiki", "https://git.example.com/shop-wiki/vault")
        shown = self.run_tool("recall", "search", "tea", cwd=self.garden)
        self.assertNotIn("Tea of garden", shown)
        self.assertIn("another Git repository", shown)

    def test_a_pickup_accepts_each_address_of_the_repository(self) -> None:
        settings = (self.shop / "pyproject.toml").read_text(encoding="utf-8")
        write(self.shop, "pyproject.toml", settings + (
            "[tool.loreloom.products.shop.components.web]\nrepository = "
            '["git.example.com/shop/shop-web", "git.example.com/mirror/web-copy"]\n'))
        self.register(self.garden, self.shop)
        path = self.run_tool(*self.commands()["write"], cwd=self.web).splitlines()[0]
        git(self.web, "remote", "set-url", "origin", "https://git.example.com/mirror/web-copy")
        shown = self.run_tool("handoff", "pickup", path, "--check", cwd=self.web)
        self.assertTrue(shown.startswith("match"), shown)

    def test_a_path_of_the_own_vault_and_an_ordinary_file_are_read(self) -> None:
        self.register(self.garden, self.shop)
        unknown = self.repository("unknown", "https://git.example.com/else/else")
        for place in (*self.places(self.shop, self.web).values(), self.outside, unknown):
            with self.subTest(place=place.name):
                draft = write(place, "inner/draft.md", DRAFT)
                self.run_tool("handoff", "write", "session", "--agent", "codex", "--title",
                              f"From {place.name}", "--from", str(draft), cwd=self.web)

    def test_a_link_that_never_ends_is_an_error(self) -> None:
        link = self.outside / "draft.md"
        link.symlink_to(link)
        self.run_tool("handoff", "write", "session", "--agent", "codex", "--title", "T",
                      "--from", str(link), cwd=self.garden, code=2)

    def test_a_file_in_a_repository_of_two_vaults_is_refused(self) -> None:
        self.register(self.garden, self.shop, self.vault(
            "third", "personal", '"git.example.com/shop/shop-web"'))
        draft = write(self.web, "draft.md", DRAFT)
        self.run_tool("handoff", "write", "session", "--agent", "codex", "--title", "T",
                      "--from", str(draft), cwd=self.shop, code=3)


class BotTests(IsolationCase):
    def run_bot(self, vault: Path, run_id: str, code: int = 0, **extra: str) -> str:
        """Run both commands as docs/BOT_RUNS.md shows them, in the checkout of the vault."""
        write(vault, ".loreloom/run-state.json", json.dumps(STATE))
        names = ("--bot", "demo-bot", "--run-id", run_id)
        shown = self.run_tool("handoff", "start-run", *names, cwd=vault, code=code, **extra)
        return shown + self.run_tool(
            "handoff", "end-run", *names, "--state", ".loreloom/run-state.json",
            cwd=vault, code=code, **extra)

    def test_a_bot_needs_no_installation(self) -> None:
        repository = '"git.example.com/garden/vault", "git.example.com/shop-wiki/vault"'
        others = [self.vault(name, "personal", repository) for name in ("one", "two")]
        for number in range(3):  # Zero, one, and two other vaults that list the checkout.
            self.register(*others[:number])
            for vault in (self.garden, self.shop):
                with self.subTest(others=number, vault=vault.name):
                    self.assertIn("handoff: ", self.run_bot(vault, f"r{number}"))
                    self.assertEqual(
                        len(list((vault / "Handoffs/bots/demo-bot").glob("*.md"))), number + 1)
                    before = self.files()
                    self.run_bot(vault, "refused", 3, LORELOOM_VAULT=str(others[0]))
                    self.assertEqual(self.files(), before)

    def test_a_damaged_user_file_stops_no_bot(self) -> None:
        write(self.config, "config.toml", "not toml")
        self.assertIn("config.toml", self.run_bot(self.garden, "r1"))
        for words in self.commands().values():
            self.assertIn("config.toml", self.run_tool(*words, cwd=self.garden, code=2))

    def test_a_bot_reads_only_its_checkout_with_a_damaged_user_file(self) -> None:
        """Nobody can say then if another place belongs to another vault."""
        write(self.config, "config.toml", "not toml")
        temporary = self.root / "temporary"
        temporary.mkdir()
        for number, (place, code) in enumerate((
            (self.garden, 0), (temporary, 0), (self.outside, 2), (self.shop, 3),
        )):
            with self.subTest(place=place.name):
                state = write(place, "secret-state.json", json.dumps(STATE))
                shown = self.run_tool(
                    "handoff", "end-run", "--bot", "demo-bot", "--run-id", f"r{number}",
                    "--state", str(state), cwd=self.garden, code=code, TMPDIR=str(temporary),
                    TEMP=str(temporary), TMP=str(temporary))
                self.assertNotIn("secret", shown)


if __name__ == "__main__":
    unittest.main()
