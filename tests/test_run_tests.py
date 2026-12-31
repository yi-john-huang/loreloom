"""Tests for scripts/run_tests.py parallel class-level runner."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import run_tests

ROOT = Path(__file__).resolve().parents[1]


class RunTestsTests(unittest.TestCase):
    def test_resolve_jobs_defaults_auto_env_and_invalid(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LORELOOM_TEST_JOBS", None)
            self.assertEqual(run_tests.resolve_jobs(None), 1)
            with mock.patch.object(os, "cpu_count", return_value=16):
                self.assertEqual(run_tests.resolve_jobs("auto"), 8)
            with mock.patch.object(os, "cpu_count", return_value=2):
                self.assertEqual(run_tests.resolve_jobs("auto"), 2)
            self.assertEqual(run_tests.resolve_jobs("4"), 4)
            os.environ["LORELOOM_TEST_JOBS"] = "3"
            self.assertEqual(run_tests.resolve_jobs(None), 3)
            self.assertEqual(run_tests.resolve_jobs("5"), 5)
            for bad in ("0", "-1", "abc"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    run_tests.resolve_jobs(bad)

    def test_sort_targets_puts_heavy_modules_first(self) -> None:
        targets = [
            "tests.test_vaultlib.VaultTests",
            "tests.test_work_items.AddTests",
            "tests.test_item_table.FileTests",
            "tests.test_contracts.DocTests",
            "tests.test_sequences.SeqTests",
        ]
        ordered = run_tests.sort_targets(targets)
        self.assertEqual(ordered[0], "tests.test_item_table.FileTests")
        self.assertEqual(ordered[1], "tests.test_sequences.SeqTests")
        self.assertEqual(ordered[2], "tests.test_work_items.AddTests")
        self.assertEqual(set(ordered[3:]), {
            "tests.test_vaultlib.VaultTests",
            "tests.test_contracts.DocTests",
        })

    def test_parallel_run_passes_and_reports_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "__init__.py").write_text("", encoding="utf-8")
            (tests_dir / "test_alpha.py").write_text(
                "import unittest\n"
                "class OneTests(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n"
                "class TwoTests(unittest.TestCase):\n"
                "    def test_ok(self): self.assertEqual(2, 1 + 1)\n",
                encoding="utf-8",
            )
            with mock.patch.object(run_tests, "ROOT", root), mock.patch.object(
                run_tests, "venv_python", return_value=Path(sys.executable)
            ):
                code, output = self._capture(run_tests.main, ["--jobs", "2", "tests.test_alpha"])
        self.assertEqual(code, 0, output)
        self.assertIn("OK   tests.test_alpha.OneTests", output)
        self.assertIn("OK   tests.test_alpha.TwoTests", output)
        self.assertIn("Summary: 2/2 target(s) passed", output)

    def test_parallel_discover_prefixes_tests_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "__init__.py").write_text("", encoding="utf-8")
            (tests_dir / "test_gamma.py").write_text(
                "import unittest\n"
                "class GammaTests(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            with mock.patch.object(run_tests, "ROOT", root), mock.patch.object(
                run_tests, "venv_python", return_value=Path(sys.executable)
            ):
                code, output = self._capture(run_tests.main, ["--jobs", "2"])
        self.assertEqual(code, 0, output)
        self.assertIn("OK   tests.test_gamma.GammaTests", output)
        self.assertIn("Summary: 1/1 target(s) passed", output)

    def test_parallel_run_reports_failing_target_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "__init__.py").write_text("", encoding="utf-8")
            (tests_dir / "test_beta.py").write_text(
                "import unittest\n"
                "class PassTests(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n"
                "class FailTests(unittest.TestCase):\n"
                "    def test_boom(self): self.fail('expected-boom')\n",
                encoding="utf-8",
            )
            with mock.patch.object(run_tests, "ROOT", root), mock.patch.object(
                run_tests, "venv_python", return_value=Path(sys.executable)
            ):
                code, output = self._capture(run_tests.main, ["--jobs", "2", "tests.test_beta"])
        self.assertEqual(code, 1, output)
        self.assertIn("FAIL tests.test_beta.FailTests", output)
        self.assertIn("expected-boom", output)
        self.assertIn("Summary: 1/2 target(s) passed, 1 failed", output)

    def test_invalid_jobs_exits_2(self) -> None:
        res = subprocess.run(
            [sys.executable, str(ROOT / "scripts/run_tests.py"), "--jobs", "0"],
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(res.returncode, 2)
        self.assertIn("--jobs", res.stderr)

    def test_fallback_when_discovery_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.object(run_tests, "ROOT", root),
                mock.patch.object(run_tests, "venv_python", return_value=Path(sys.executable)),
            ):
                targets = run_tests.discover_targets(
                    Path(sys.executable), ["tests.nonexistent_target_xyz"]
                )
        self.assertEqual(targets, ["tests.nonexistent_target_xyz"])

    @staticmethod
    def _capture(func, argv: list[str]) -> tuple[int, str]:
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = func(argv)
        return code, buf.getvalue()


if __name__ == "__main__":
    unittest.main()
