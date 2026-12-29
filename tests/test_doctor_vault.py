from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import doctor_vault, validate_vault, vaultlib


class DoctorVaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repo = Path(self.temporary.name) / "vault"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "master"], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "config", "user.name", "Loreloom Tests"], cwd=self.repo, check=True
        )
        subprocess.run(
            ["git", "config", "user.email", "tests@example.invalid"],
            cwd=self.repo,
            check=True,
        )
        self.make_framework_layout()
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "fixture"], cwd=self.repo, check=True
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative_path: str, content: str) -> Path:
        path = self.repo / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def make_framework_layout(self) -> None:
        for directory in (*validate_vault.MANAGED_ROOTS, "Assets", "Templates", "schemas", "scripts"):
            (self.repo / directory).mkdir(parents=True, exist_ok=True)
        self.write(".python-version", "3.13\n")
        self.write(
            "pyproject.toml",
            '[project]\nrequires-python = ">=3.11"\ndependencies = []\n\n'
            '[dependency-groups]\ndev = ["jsonschema==4.25.1", "pyyaml==6.0.2"]\n',
        )
        self.write("uv.lock", "version = 1\n")
        self.write("schemas/frontmatter.schema.json", "{}\n")
        self.write(".agents/policies/vault-policy.md", "# Policy\n")
        self.write("Templates/Source.md", "# Source\n")
        self.write("Templates/Concept.md", "# Concept\n")
        self.write("Templates/Daily.md", "# Daily\n")
        self.write("scripts/validate_vault.py", "# validator\n")
        self.write(
            ".obsidian/app.json",
            json.dumps({"alwaysUpdateLinks": True, "attachmentFolderPath": "Assets"}),
        )
        self.write(
            ".obsidian/templates.json",
            json.dumps(
                {"folder": "Templates", "dateFormat": "YYYY-MM-DD", "timeFormat": "HH:mm"}
            ),
        )
        self.write(
            ".obsidian/daily-notes.json",
            json.dumps(
                {"folder": "Daily", "format": "YYYY-MM-DD", "template": "Templates/Daily"}
            ),
        )
        self.write(
            ".obsidian/core-plugins.json",
            json.dumps({"properties": True, "daily-notes": True, "templates": True}),
        )


    def run_core(self) -> list[doctor_vault.Check]:
        with mock.patch.object(doctor_vault.shutil, "which", return_value="/usr/bin/tool"), mock.patch.object(
            doctor_vault.importlib.metadata,
            "version",
            side_effect=lambda name: {"jsonschema": "4.25.1", "pyyaml": "6.0.2"}[name.lower()],
        ), mock.patch.object(validate_vault, "main", return_value=0):
            return doctor_vault.core_checks(self.repo)

    @staticmethod
    def by_name(checks: list[doctor_vault.Check]) -> dict[str, doctor_vault.Check]:
        return {check.name: check for check in checks}

    def test_fresh_framework_layout_is_ready_and_read_only(self) -> None:
        before = {
            path.relative_to(self.repo).as_posix(): path.read_bytes()
            for path in self.repo.rglob("*")
            if path.is_file() and ".git" not in path.parts
        }

        checks = self.run_core()

        self.assertFalse([check for check in checks if check.status == "FAIL"], checks)
        after = {
            path.relative_to(self.repo).as_posix(): path.read_bytes()
            for path in self.repo.rglob("*")
            if path.is_file() and ".git" not in path.parts
        }
        self.assertEqual(after, before)

    def test_missing_tool_and_framework_path_fail(self) -> None:
        shutil.rmtree(self.repo / "Knowledge")
        with mock.patch.object(
            doctor_vault.shutil,
            "which",
            side_effect=lambda name: None if name == "uv" else "/usr/bin/tool",
        ), mock.patch.object(validate_vault, "main", return_value=0):
            checks = self.by_name(doctor_vault.core_checks(self.repo))
        self.assertEqual(checks["uv"].status, "FAIL")
        self.assertEqual(checks["framework-layout"].status, "FAIL")

    def test_python_before_311_fails(self) -> None:
        with mock.patch.object(doctor_vault.sys, "version_info", (3, 10)):
            check = doctor_vault._python_check()
        self.assertEqual(check.status, "FAIL")

    def test_missing_git_fails(self) -> None:
        with mock.patch.object(
            doctor_vault.shutil,
            "which",
            side_effect=lambda name: None if name == "git" else "/usr/bin/tool",
        ), mock.patch.object(
            doctor_vault.importlib.metadata,
            "version",
            return_value="4.25.1",
        ), mock.patch.object(validate_vault, "main", return_value=0):
            checks = self.by_name(doctor_vault.core_checks(self.repo))
        self.assertEqual(checks["git"].status, "FAIL")

    def test_missing_dependency_fails(self) -> None:
        with mock.patch.object(doctor_vault.shutil, "which", return_value="/usr/bin/tool"), mock.patch.object(
            doctor_vault.importlib.metadata, "version", side_effect=doctor_vault.importlib.metadata.PackageNotFoundError
        ), mock.patch.object(validate_vault, "main", return_value=0):
            checks = self.by_name(doctor_vault.core_checks(self.repo))
        self.assertEqual(checks["locked-dependencies"].status, "FAIL")

    def test_public_framework_origin_is_rejected_for_all_supported_transports(self) -> None:
        remotes = (
            "https://github.com/yi-john-huang/loreloom.git",
            "git@github.com:yi-john-huang/loreloom.git",
            "ssh://git@github.com/yi-john-huang/loreloom/",
            "ssh://git@ssh.github.com:443/yi-john-huang/loreloom.git",
        )
        for remote in remotes:
            with self.subTest(remote=remote):
                subprocess.run(
                    ["git", "remote", "remove", "origin"],
                    cwd=self.repo,
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                subprocess.run(
                    ["git", "remote", "add", "origin", remote], cwd=self.repo, check=True
                )
                checks = self.by_name(self.run_core())
                self.assertEqual(checks["remote-privacy"].status, "FAIL")

    def test_private_or_missing_origin_is_privacy_unverified_warning(self) -> None:
        for remote in ("git@example.com:owner/private.git", None):
            with self.subTest(remote=remote):
                subprocess.run(
                    ["git", "remote", "remove", "origin"],
                    cwd=self.repo,
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                if remote:
                    subprocess.run(
                        ["git", "remote", "add", "origin", remote], cwd=self.repo, check=True
                    )
                checks = self.by_name(self.run_core())
                self.assertEqual(
                    checks["remote-privacy"],
                    doctor_vault.Check(
                        "WARN",
                        "remote-privacy",
                        "repository visibility is not verifiable locally; confirm the remote is private",
                    ),
                )

    def test_a_declared_private_origin_passes(self) -> None:
        token = "to" + "ken123"
        self.write("pyproject.toml", '[tool.loreloom.handoffs]\nprivate_remote = "Owner/Vault"\n')
        subprocess.run(["git", "remote", "add", "origin", "x"], cwd=self.repo, check=True)

        def status(address: str, push: str | None = None) -> str:
            for name, value in (("url", address), ("pushurl", push or address)):
                subprocess.run(
                    ["git", "config", f"remote.origin.{name}", value], cwd=self.repo, check=True
                )
            check = doctor_vault._origin_check(self.repo)
            self.assertNotIn(token, check.detail)
            return check.status

        private = "https://github.com/owner/vault.git"
        other = "https://github.com/owner/other.git"
        framework = "https://github.com/yi-john-huang/loreloom.git"
        self.assertEqual(status(private), "PASS")
        self.assertEqual(status("git" + "@" + "github.com:OWNER/vault"), "PASS")
        self.assertEqual(status(f"https://user:{token}" + "@" + "github.com/owner/vault"), "PASS")
        self.assertEqual(status(other), "WARN")
        self.assertEqual(status(private, push=other), "WARN")
        self.assertEqual(status(private.replace("github.com", "example.invalid")), "WARN")
        self.assertEqual(status(private, push=framework), "FAIL")
        self.assertEqual(status(f"https://{token}" + "@" + framework[8:]), "FAIL")
        for text in ("", '[tool.loreloom.handoffs]\nprivate_remote = ""\n',
                     "[tool.loreloom.handoffs]\nprivate_remote = 7\n", "not toml"):
            self.write("pyproject.toml", text)
            self.assertEqual(status(private), "WARN", text)
        self.write("pyproject.toml",
                   '[tool.loreloom.handoffs]\nprivate_remote = "yi-john-huang/loreloom"\n')
        self.assertEqual(status(framework), "FAIL")

    def test_the_kind_of_the_vault_is_shown_and_checked(self) -> None:
        for settings, status, words in (
            ("", "PASS", "personal"),
            ('kind = "work"\nreviewers = ["mei"]', "PASS", "work"),
            ('kind = "team"', "FAIL", '"team"'),
            ('kind = "work"', "FAIL", "tool.loreloom.reviewers"),
        ):
            with self.subTest(settings=settings):
                self.write("pyproject.toml", f"[tool.loreloom]\n{settings}\n")
                found = [check for check in doctor_vault.core_checks(self.repo)
                         if check.name == "vault-kind"]
                self.assertEqual([check.status for check in found], [status])
                self.assertIn(words, found[0].detail)

    def test_a_declared_private_origin_on_another_host_passes(self) -> None:
        def check(declared: str, address: str) -> doctor_vault.Check:
            self.write("pyproject.toml",
                       f'[tool.loreloom.handoffs]\nprivate_remote = "{declared}"\n')
            subprocess.run(
                ["git", "config", "remote.origin.url", address], cwd=self.repo, check=True)
            return doctor_vault._origin_check(self.repo)

        ssh = "git" + "@"
        for declared, address, status in (
            ("git.example.com/team/vault", f"{ssh}git.example.com:Team/vault.git", "PASS"),
            ("git.example.com/a/b/vault", "https://git.example.com/a/b/vault.git", "PASS"),
            ("git.example.com:8443/team/vault", "https://git.example.com:8443/team/vault", "PASS"),
            ("git.example.com/team/vault", "https://git.example.com:8443/team/vault", "WARN"),
            ("team/vault", f"{ssh}git.example.com:team/vault.git", "WARN"),
            ("team/vault", f"{ssh}github.com-work:team/vault.git", "WARN"),
            (f"demo{'@'}git.example.com/team/vault", "https://git.example.com/team/vault", "WARN"),
        ):
            with self.subTest(declared=declared, address=address):
                found = check(declared, address)
                self.assertEqual(found.status, status, found.detail)
                self.assertNotIn("@", found.detail)
        self.assertIn("alias", check("team/vault", f"{ssh}work:team/vault.git").detail)

    def test_the_doctor_reports_when_the_registry_cannot_load(self) -> None:
        with mock.patch.object(
            doctor_vault.importlib, "import_module", side_effect=SystemExit(2)
        ):
            checks = self.by_name(doctor_vault.core_checks(self.repo))
        self.assertEqual(checks["remote-privacy"].status, "WARN")
        self.assertIn("dependencies", checks["remote-privacy"].detail)

    @unittest.skipIf(
        os.name == "nt" or not shutil.which("bash"), "the local checks need a POSIX shell")
    def test_the_local_checks_know_every_form_and_print_no_credential(self) -> None:
        tools = Path(self.temporary.name) / "bin"
        tools.mkdir()
        uv = tools / "uv"
        uv.write_text(
            f'#!/bin/sh\n[ "$3" = python ] || exit 0\nshift 3\nexec "{sys.executable}" "$@"\n',
            encoding="utf-8")
        uv.chmod(0o755)
        script = Path(__file__).resolve().parents[1] / "scripts" / "check_local.sh"
        token = "to" + "ken123"
        at = "@"

        def run(command: str) -> str:
            result = subprocess.run(
                ["bash", "-c",
                 'cd "$VAULT" && source "$CHECKS" && cd "$VAULT" && ' + command],
                env=os.environ | {
                    "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "VAULT": str(self.repo),
                    "CHECKS": str(script), "CHECK_LOCAL_SOURCE_ONLY": "1",
                },
                capture_output=True, encoding="utf-8",
            )
            return result.stdout + result.stderr

        self.assertEqual(run("classify_origin").strip(), "absent")
        subprocess.run(["git", "remote", "add", "origin", "x"], cwd=self.repo, check=True)
        public = f"https://demo:{token}{at}github.com/Yi-John-Huang/loreloom.git"
        for address, kind in (
            (public, "public"), (public.replace("https", "ssh"), "public"),
            ("https://git.example.com/yi-john-huang/loreloom", "other"), ("x", "other"),
        ):
            with self.subTest(address=address):
                subprocess.run(
                    ["git", "remote", "set-url", "origin", address], cwd=self.repo, check=True)
                self.assertEqual(run("classify_origin").strip(), kind)
        subprocess.run(["git", "remote", "set-url", "origin", public], cwd=self.repo, check=True)
        output = run("run_doctor_isolated")
        self.assertIn("public Loreloom framework", output)
        self.assertNotIn(token, output)
        self.assertNotIn("demo", output)

    def test_the_doctor_and_the_transport_ignore_the_same_git_variables(self) -> None:
        self.assertEqual(
            doctor_vault.GIT_LOCATION_VARIABLES, vaultlib._GIT_LOCATION_VARIABLES)

    def test_malformed_or_unsafe_obsidian_settings_fail(self) -> None:
        self.write(".obsidian/app.json", "not-json")
        checks = self.by_name(self.run_core())
        self.assertEqual(checks["obsidian-settings"].status, "FAIL")

    def test_validator_failure_is_one_stable_check(self) -> None:
        output = io.StringIO()
        with mock.patch.object(doctor_vault.shutil, "which", return_value="/usr/bin/tool"), mock.patch.object(
            doctor_vault.importlib.metadata, "version", return_value="4.25.1"
        ), mock.patch.object(validate_vault, "main", side_effect=lambda argv=None: print("private/path.md") or 1), contextlib.redirect_stdout(output):
            checks = self.by_name(doctor_vault.core_checks(self.repo))
        self.assertEqual(checks["vault-validation"].status, "FAIL")
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn("private/path.md", checks["vault-validation"].detail)

    def test_normalize_github_remote(self) -> None:
        self.assertEqual(
            doctor_vault.normalize_github_remote(
                "ssh://git@ssh.github.com:443/YI-JOHN-HUANG/LORELOOM.git/"
            ),
            ("github.com", "yi-john-huang/loreloom"),
        )
        self.assertIsNone(doctor_vault.normalize_github_remote("https://example.com/a/b"))
        self.assertIsNone(doctor_vault.normalize_github_remote("ssh://git@ssh.github.com:22/a/b"))
        self.assertIsNone(
            doctor_vault.normalize_github_remote("ssh://git@github.com:not-a-port/a/b")
        )

    def test_cli_output_and_exit_codes_are_stable(self) -> None:
        passing = [doctor_vault.Check("PASS", "one", "ok"), doctor_vault.Check("WARN", "two", "check")]
        failing = [doctor_vault.Check("FAIL", "one", "broken")]
        for checks, expected_code, readiness in (
            (passing, 0, "READY"),
            (failing, 1, "NOT READY"),
        ):
            with self.subTest(readiness=readiness), mock.patch.object(
                doctor_vault, "core_checks", return_value=checks
            ), contextlib.redirect_stdout(io.StringIO()) as output:
                code = doctor_vault.main([])
            self.assertEqual(code, expected_code)
            self.assertEqual(output.getvalue().splitlines()[-1], f"Core readiness: {readiness}")
        with self.assertRaises(SystemExit) as raised:
            doctor_vault.parse_args(["--unknown"])
        self.assertEqual(raised.exception.code, 2)

    def test_advanced_checks_are_opt_in(self) -> None:
        core = [doctor_vault.Check("PASS", "core", "ready")]
        with mock.patch.object(
            doctor_vault,
            "core_checks",
            return_value=core,
        ), mock.patch.object(
            doctor_vault,
            "advanced_checks",
            side_effect=AssertionError("advanced checks ran without --advanced"),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(doctor_vault.main([]), 0)

        with mock.patch.object(
            doctor_vault,
            "core_checks",
            return_value=core,
        ), mock.patch.object(
            doctor_vault,
            "advanced_checks",
            return_value=[doctor_vault.Check("FAIL", "advanced", "not ready")],
        ), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(doctor_vault.main(["--advanced"]), 1)
        self.assertEqual(
            output.getvalue().splitlines()[-1],
            "Advanced readiness: NOT READY",
        )


    @unittest.skipUnless(os.name == "posix" and shutil.which("openssl"), "requires POSIX and OpenSSL")
    def test_advanced_keys_must_parse_and_match_without_leaking_paths(self) -> None:
        key_root = Path(self.temporary.name) / "owner-keys"
        key_root.mkdir()
        private_key = key_root / "owner-private.pem"
        other_key = key_root / "wrong-private.pem"
        public_key = key_root / "owner-public.pem"
        for key in (private_key, other_key):
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key)],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            key.chmod(0o600)
        subprocess.run(
            ["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        approval_dir = Path(
            subprocess.run(
                ["git", "rev-parse", "--git-path", "loreloom-approvals"],
                cwd=self.repo,
                check=True,
                text=True,
                stdout=subprocess.PIPE,
            ).stdout.strip()
        )
        if not approval_dir.is_absolute():
            approval_dir = self.repo / approval_dir
        approval_dir.mkdir(parents=True)
        trusted = approval_dir / "approval-public-key.pem"
        digest = approval_dir / "approval-public-key.sha256"
        trusted.write_bytes(public_key.read_bytes())
        digest.write_text(hashlib.sha256(trusted.read_bytes()).hexdigest() + "\n", encoding="utf-8")
        trusted.chmod(0o600)
        digest.chmod(0o600)

        private_key_link = key_root / "owner-private-link.pem"
        private_key_link.symlink_to(private_key)

        cases = (
            (private_key, "PASS"),
            (other_key, "FAIL"),
            (private_key_link, "FAIL"),
        )
        for candidate, expected in cases:
            with self.subTest(candidate=candidate.name), mock.patch.dict(
                os.environ, {"LORELOOM_APPROVAL_PRIVATE_KEY": str(candidate)}, clear=False
            ):
                checks = self.by_name(doctor_vault.advanced_checks(self.repo))
            self.assertEqual(checks["approval-private-key"].status, expected)
            rendered = "\n".join(check.detail for check in checks.values())
            self.assertNotIn(str(candidate), rendered)
            self.assertNotIn(candidate.read_text(encoding="utf-8")[:30], rendered)

        with mock.patch.dict(
            os.environ,
            {"LORELOOM_APPROVAL_PRIVATE_KEY": ""},
            clear=False,
        ):
            checks = self.by_name(doctor_vault.advanced_checks(self.repo))
        self.assertEqual(checks["approval-private-key"].status, "FAIL")

        trusted.chmod(0o644)
        with mock.patch.dict(
            os.environ,
            {"LORELOOM_APPROVAL_PRIVATE_KEY": str(private_key)},
            clear=False,
        ):
            checks = self.by_name(doctor_vault.advanced_checks(self.repo))
        self.assertEqual(checks["approval-public-key"].status, "FAIL")
        trusted.chmod(0o600)

        trusted.unlink()
        with mock.patch.dict(
            os.environ,
            {"LORELOOM_APPROVAL_PRIVATE_KEY": str(private_key)},
            clear=False,
        ):
            checks = self.by_name(doctor_vault.advanced_checks(self.repo))
        self.assertEqual(checks["approval-public-key"].status, "FAIL")
        trusted.write_bytes(public_key.read_bytes())
        trusted.chmod(0o600)

        trusted.unlink()
        trusted.symlink_to(public_key)
        with mock.patch.dict(
            os.environ,
            {"LORELOOM_APPROVAL_PRIVATE_KEY": str(private_key)},
            clear=False,
        ):
            checks = self.by_name(doctor_vault.advanced_checks(self.repo))
        self.assertEqual(checks["approval-public-key"].status, "FAIL")
        trusted.unlink()
        trusted.write_bytes(public_key.read_bytes())
        trusted.chmod(0o600)

        trusted.write_text("malformed public key", encoding="utf-8")
        trusted.chmod(0o600)
        digest.write_text(
            hashlib.sha256(trusted.read_bytes()).hexdigest() + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(
            os.environ,
            {"LORELOOM_APPROVAL_PRIVATE_KEY": str(private_key)},
            clear=False,
        ):
            checks = self.by_name(doctor_vault.advanced_checks(self.repo))
        self.assertEqual(checks["approval-public-key"].status, "FAIL")

        trusted.write_bytes(public_key.read_bytes())
        trusted.chmod(0o600)
        digest.write_text(
            hashlib.sha256(trusted.read_bytes()).hexdigest() + "\n",
            encoding="utf-8",
        )

        private_key.write_text("malformed", encoding="utf-8")
        private_key.chmod(0o600)
        with mock.patch.dict(
            os.environ, {"LORELOOM_APPROVAL_PRIVATE_KEY": str(private_key)}, clear=False
        ):
            checks = self.by_name(doctor_vault.advanced_checks(self.repo))
        self.assertEqual(checks["approval-private-key"].status, "FAIL")

    def test_advanced_native_windows_requires_wsl(self) -> None:
        with mock.patch.object(doctor_vault.os, "name", "nt"):
            checks = doctor_vault.advanced_checks(self.repo)
        self.assertEqual(
            checks,
            [
                doctor_vault.Check(
                    "FAIL",
                    "advanced-platform",
                    "guarded changes require POSIX descriptor and permission semantics; use Linux, macOS, or WSL",
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
