"""Follow docs/WORK_VAULT.md in a temporary home with two people and a personal vault."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import handoff, ingest_gate, validate_vault
from tests.test_handoff_transport import SSH_COMMAND
from tests.vault_fixtures import git, make_repository, make_vault, wiki_page, write

REPOSITORY = Path(__file__).resolve().parents[1]
TOOL = REPOSITORY / "scripts" / "loreloom.py"

WORK_CONFIG = """[tool.loreloom]
validation_mode = "daily"
kind = "work"
agents = ["claude-code", "codex"]
reviewers = ["mei", "noor"]

[tool.loreloom.handoffs]
enabled = true
auto_push = true
branch = "handoffs"
private_remote = "git.example.com/shop/shop-wiki"
repositories = ["git.example.com/shop/shop-tools"]

[tool.loreloom.products.shop.components.web]
repository = "git.example.com/shop/shop-web"

[tool.loreloom.products.shop.components.api]
repository = "git.example.com/shop/shop-api"
folder = "services/api"
"""

PERSONAL_CONFIG = """[tool.loreloom]
validation_mode = "daily"
kind = "personal"
agents = ["claude-code", "codex"]

[tool.loreloom.handoffs]
enabled = true
auto_push = false
branch = "handoffs"
repositories = ["git.example.com/mei/garden"]
"""

DRAFT = "".join(f"## {name}\n\nSynthetic text.\n\n" for name in handoff.SESSION_SECTIONS)


@unittest.skipIf(sys.platform == "win32", "the test transport needs a POSIX shell")
class WorkVaultGuideTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

        self.remote = self.root / "shop" / "shop-wiki.git"
        self.remote.mkdir(parents=True)
        git(self.remote, "init", "--quiet", "--bare", "--initial-branch=master")

        self.ssh = write(self.root / "bin", "test-ssh", SSH_COMMAND)
        self.ssh.chmod(0o755)
        self.remote_url = "git@git.example.com:shop/shop-wiki.git"

        self.base_env = {
            k: v for k, v in os.environ.items()
            if not k.startswith(("GIT_", "LORELOOM_"))
        } | {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "tests@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "tests@example.invalid",
            "GIT_SSH_COMMAND": str(self.ssh),
            "GIT_SSH_VARIANT": "ssh",
            "TEST_REMOTES": str(self.root),
        }

        self.mei_home = self.root / "home-mei"
        self.noor_home = self.root / "home-noor"
        self.mei_home.mkdir()
        self.noor_home.mkdir()

        # Create the work vault repository as described in docs/WORK_VAULT.md.
        self.mei_vault = make_vault(self.root / "mei-shop-wiki")
        self._seed_template(self.mei_vault)
        write(self.mei_vault, "pyproject.toml", WORK_CONFIG)
        write(self.mei_vault, ".gitignore", "/Handoffs/\n/.loreloom/\n")
        write(self.mei_vault, "Sources/Spec.md", "# Spec\n\nSynthetic spec.\n")
        write(
            self.mei_vault,
            "Wiki/concepts/Checkout.md",
            "---\n"
            "title: Checkout\n"
            "summary: Checkout flow for shop.\n"
            "type: concept\n"
            "status: reviewed\n"
            "confidence: high\n"
            "reviewed_by: mei\n"
            'sources:\n  - "[[Sources/Spec]]"\n'
            "updated: 2026-12-01\n"
            "---\n\n"
            "Checkout takes 3 steps.\n",
        )
        git(self.mei_vault, "init", "--quiet", "--initial-branch=master")
        git(self.mei_vault, "remote", "add", "origin", str(self.remote))
        git(self.mei_vault, "add", "--all")
        git(self.mei_vault, "commit", "--quiet", "--message", "init work vault")
        git(self.mei_vault, "push", "--quiet", "origin", "master")
        git(self.mei_vault, "remote", "set-url", "origin", self.remote_url)

        # Second clone for Noor.
        self.noor_vault = self.root / "noor-shop-wiki"
        git(self.root, "clone", "--quiet", str(self.remote), str(self.noor_vault))
        git(self.noor_vault, "remote", "set-url", "origin", self.remote_url)

        # Component repositories for both people.
        self.mei_web = make_repository(self.root / "mei-shop-web", "https://git.example.com/shop/shop-web")
        write(self.mei_web, "README.md", "# web\n")
        git(self.mei_web, "add", "--all")
        git(self.mei_web, "commit", "--quiet", "--message", "init web")

        self.noor_api_repo = make_repository(self.root / "noor-shop-api", "https://git.example.com/shop/shop-api")
        self.noor_api = self.noor_api_repo / "services" / "api"
        self.noor_api.mkdir(parents=True)
        write(self.noor_api, "README.md", "# api\n")
        git(self.noor_api_repo, "add", "--all")
        git(self.noor_api_repo, "commit", "--quiet", "--message", "init api")

        # Separate personal vault on Mei's computer.
        self.personal = make_vault(self.root / "mei-garden-vault")
        self._seed_template(self.personal)
        write(self.personal, "pyproject.toml", PERSONAL_CONFIG)
        write(self.personal, ".gitignore", "/Handoffs/\n/.loreloom/\n")
        write(self.personal, "Sources/Notes.md", "# Garden\n\nTomato planting notes.\n")
        write(self.personal, "Wiki/concepts/Tomatoes.md", wiki_page("Tomatoes"))
        git(self.personal, "init", "--quiet", "--initial-branch=master")
        git(self.personal, "remote", "add", "origin", "https://git.example.com/mei/garden-vault")
        git(self.personal, "add", "--all")
        git(self.personal, "commit", "--quiet", "--message", "init personal")
        git(self.personal, "update-ref", "refs/remotes/origin/master", "HEAD")

        self.garden_repo = make_repository(self.root / "mei-garden", "https://git.example.com/mei/garden")
        write(self.garden_repo, "README.md", "# garden\n")
        git(self.garden_repo, "add", "--all")
        git(self.garden_repo, "commit", "--quiet", "--message", "init garden")

    def run_cli(
        self,
        *args: str,
        cwd: Path,
        config_dir: Path,
        script: Path = TOOL,
        expect: int = 0,
    ) -> subprocess.CompletedProcess[str]:
        res = subprocess.run(
            [sys.executable, str(script), *args],
            cwd=cwd,
            env=self.base_env | {
                "LORELOOM_CONFIG_DIR": str(config_dir),
                "HOME": str(config_dir),
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(res.returncode, expect, f"{args} in {cwd}:\n{res.stdout}\n{res.stderr}")
        return res

    def _seed_template(self, vault: Path) -> None:
        shutil.copytree(REPOSITORY / "schemas", vault / "schemas", dirs_exist_ok=True)
        (vault / "scripts").mkdir(exist_ok=True)
        for name in ("loreloom.py", "registry.py"):
            shutil.copy2(REPOSITORY / "scripts" / name, vault / "scripts" / name)
        for skill in ("recall", "handoff", "pickup", "work-item"):
            shutil.copytree(
                REPOSITORY / ".agents" / "skills" / skill,
                vault / ".agents" / "skills" / skill,
                dirs_exist_ok=True,
            )

    def _register_and_setup(self, vault: Path, config_dir: Path, person: str) -> None:
        self.run_cli("install", cwd=vault, config_dir=config_dir)
        self.run_cli("vaults", "person", person, cwd=vault, config_dir=config_dir)
        self.run_cli("handoff", "setup", cwd=vault, config_dir=config_dir)

    def test_two_people_share_handoff_and_card_while_personal_stays_separate(self) -> None:
        # Follow section 5 of docs/WORK_VAULT.md for Mei and Noor, plus Mei's personal vault.
        self._register_and_setup(self.mei_vault, self.mei_home, "mei")
        self._register_and_setup(self.personal, self.mei_home, "mei")
        self._register_and_setup(self.noor_vault, self.noor_home, "noor")

        # Mei adds a work item and writes a session handoff from shop-web.
        add_res = self.run_cli(
            "work", "add", "--title", "Login flow", "--status", "in-progress",
            "--tracker", "https://tracker.example.com/SHOP-10",
            cwd=self.mei_web, config_dir=self.mei_home,
        )
        self.assertIn("pushed", add_res.stdout + add_res.stderr)

        draft = write(self.mei_web, ".draft.md", DRAFT)
        handoff_res = self.run_cli(
            "handoff", "write", "session", "--title", "Start login flow",
            "--agent", "codex", "--from", str(draft),
            cwd=self.mei_web, config_dir=self.mei_home,
        )
        self.assertIn("pushed", handoff_res.stdout + handoff_res.stderr)

        # Noor syncs and sees both from the api component repository.
        self.run_cli("sync", cwd=self.noor_vault, config_dir=self.noor_home)
        items = self.run_cli("work", "list", "--product", "shop", cwd=self.noor_api, config_dir=self.noor_home)
        self.assertIn("Login flow", items.stdout)
        brief = self.run_cli("recall", "brief", cwd=self.noor_api, config_dir=self.noor_home)
        self.assertIn("Start login flow", brief.stdout)

        # Personal vault on Mei's computer stays completely separate.
        garden_search = self.run_cli("recall", "search", "Checkout", cwd=self.garden_repo, config_dir=self.mei_home)
        self.assertIn('No match for "Checkout".', garden_search.stdout)
        self.assertNotIn("Wiki/concepts/Checkout", garden_search.stdout)
        work_search = self.run_cli("recall", "search", "Tomatoes", cwd=self.mei_web, config_dir=self.mei_home)
        self.assertIn('No match for "Tomatoes".', work_search.stdout)
        self.assertNotIn("Wiki/concepts/Tomatoes", work_search.stdout)
        garden_items = self.run_cli("work", "list", cwd=self.garden_repo, config_dir=self.mei_home)
        self.assertNotIn("Login flow", garden_items.stdout)

    def test_listed_reviewer_page_is_protected_and_unlisted_reviewer_fails(self) -> None:
        # Listed reviewer page passes validation and is protected by ingest_gate --check.
        with (
            mock.patch.object(validate_vault, "ROOT", self.mei_vault),
            mock.patch.object(ingest_gate, "ROOT", self.mei_vault),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop(validate_vault.VALIDATION_MODE_ENV, None)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(validate_vault.main(["--mode", "daily"]), 0, out.getvalue())
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(ingest_gate.main(["Wiki/concepts/Checkout.md", "--check"]), 0, out.getvalue())
            self.assertIn("only a person changes this page", out.getvalue())

            # Unlisted reviewer fails validation.
            write(
                self.mei_vault,
                "Wiki/concepts/Bad.md",
                "---\n"
                "title: Bad\n"
                "summary: Unlisted reviewer.\n"
                "type: concept\n"
                "status: reviewed\n"
                "confidence: high\n"
                "reviewed_by: mallory\n"
                'sources:\n  - "[[Sources/Spec]]"\n'
                "updated: 2026-12-01\n"
                "---\n\n"
                "Body text.\n",
            )
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(validate_vault.main(["--mode", "daily"]), 1, out.getvalue())
            self.assertIn("mallory", out.getvalue())


if __name__ == "__main__":
    unittest.main()
