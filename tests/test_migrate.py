"""Tests for migrating an older vault layout without losing sources or pages."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

REPOSITORY = Path(__file__).resolve().parent.parent
LORELOOM = REPOSITORY / "scripts" / "loreloom.py"


def _write(root: Path, rel: str, text: str | bytes, newline: str | None = None) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        with path.open("w", encoding="utf-8", newline=newline) as handle:
            handle.write(text)
    return path


def _make_vault(root: Path, *, kind: str = "personal", reviewers: list[str] | None = None) -> Path:
    extra = f"reviewers = {reviewers!r}\n" if reviewers else ""
    _write(
        root,
        "pyproject.toml",
        f'[tool.loreloom]\nkind = "{kind}"\nvalidation_mode = "daily"\n{extra}',
    )
    for section in ("sources", "entities", "concepts", "synthesis", "_review"):
        (root / "Wiki" / section).mkdir(parents=True, exist_ok=True)
    (root / "Sources").mkdir(parents=True, exist_ok=True)
    (root / "Assets").mkdir(parents=True, exist_ok=True)
    return root


def _page(
    title: str,
    *,
    page_type: str = "concept",
    status: str = "draft",
    summary: str | None = None,
    reviewed_by: str | None = None,
    body: str = "\nBody text.\n",
    eol: str = "\n",
) -> str:
    lines = [
        "---",
        f"title: {title}",
    ]
    if summary is not None:
        lines.append(f"summary: {summary}")
    lines.extend([
        f"type: {page_type}",
        f"status: {status}",
        "confidence: high",
    ])
    if reviewed_by is not None:
        lines.append(f"reviewed_by: {reviewed_by}")
    lines.extend([
        'sources:',
        '  - "[[Sources/Raw]]"',
        "updated: 2026-12-01",
        "---",
    ])
    return eol.join(lines) + eol + body.replace("\n", eol)


class MigrateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vault = _make_vault(self.root / "vault")
        self.home = self.root / "config"
        self.home.mkdir()
        _write(self.vault, "Sources/Raw.md", "# Raw source\n\nOriginal bytes.\n")
        _write(self.vault, "Assets/pic.bin", b"\x00\x01\x02\x03")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "LORELOOM_CONFIG_DIR": str(self.home)}
        env.pop("LORELOOM_VAULT", None)
        return subprocess.run(
            [sys.executable, str(LORELOOM), *args],
            cwd=self.vault,
            capture_output=True,
            encoding="utf-8",
            env=env,
        )

    def _snapshot_tree(self) -> dict[str, bytes]:
        result: dict[str, bytes] = {}
        for path in sorted(self.vault.rglob("*")):
            if path.is_file():
                result[path.relative_to(self.vault).as_posix()] = path.read_bytes()
        return result

    def test_check_before_and_after_accepts_only_one_added_summary_line(self) -> None:
        _write(self.vault, "Wiki/concepts/Alpha.md", _page("Alpha"))
        _write(self.vault, "Wiki/concepts/Beta.md", _page("Beta", eol="\r\n"))

        before = self.run_cli("migrate", "check", "--before")
        self.assertEqual(before.returncode, 0, before.stderr)
        self.assertTrue((self.vault / ".loreloom" / "migrate-before.json").is_file())

        # Adding one summary line (LF and CRLF) passes.
        _write(self.vault, "Wiki/concepts/Alpha.md", _page("Alpha", summary="Short alpha summary."))
        _write(self.vault, "Wiki/concepts/Beta.md", _page("Beta", summary="Short beta summary.", eol="\r\n"))
        after_ok = self.run_cli("migrate", "check", "--after")
        self.assertEqual(after_ok.returncode, 0, after_ok.stderr)

        # Changing a byte in a Source fails with exit 1 and names the path.
        _write(self.vault, "Sources/Raw.md", "# Raw source\n\nChanged bytes.\n")
        after_src = self.run_cli("migrate", "check", "--after")
        self.assertEqual(after_src.returncode, 1, after_src.stdout + after_src.stderr)
        self.assertIn("Sources/Raw.md", after_src.stdout + after_src.stderr)

    def test_check_after_rejects_extra_changes_to_wiki_and_assets(self) -> None:
        _write(self.vault, "Wiki/concepts/Alpha.md", _page("Alpha"))
        before = self.run_cli("migrate", "check", "--before")
        self.assertEqual(before.returncode, 0, before.stderr)

        # Changing body text alongside summary fails.
        _write(
            self.vault,
            "Wiki/concepts/Alpha.md",
            _page("Alpha", summary="Short summary.", body="\nEdited body.\n"),
        )
        res = self.run_cli("migrate", "check", "--after")
        self.assertEqual(res.returncode, 1)
        self.assertIn("Wiki/concepts/Alpha.md", res.stdout + res.stderr)

        # Restore Wiki page, change Asset -> fails naming Asset.
        _write(self.vault, "Wiki/concepts/Alpha.md", _page("Alpha"))
        _write(self.vault, "Assets/pic.bin", b"\x00\x01\x02\xff")
        res2 = self.run_cli("migrate", "check", "--after")
        self.assertEqual(res2.returncode, 1)
        self.assertIn("Assets/pic.bin", res2.stdout + res2.stderr)

        # Restore Asset, add extra file -> fails naming new file.
        _write(self.vault, "Assets/pic.bin", b"\x00\x01\x02\x03")
        _write(self.vault, "Wiki/concepts/Extra.md", _page("Extra"))
        res3 = self.run_cli("migrate", "check", "--after")
        self.assertEqual(res3.returncode, 1)
        self.assertIn("Wiki/concepts/Extra.md", res3.stdout + res3.stderr)

    def test_summaries_dry_run_changes_nothing_and_apply_is_idempotent(self) -> None:
        _write(self.vault, "Wiki/concepts/Normal.md", _page("Normal"))
        _write(self.vault, "Wiki/concepts/Crlf.md", _page("Crlf", eol="\r\n"))
        _write(self.vault, "Wiki/concepts/Same.md", _page("Same", summary="Already matches."))
        _write(self.vault, "Wiki/concepts/Long.md", _page("Long"))
        _write(self.vault, "Wiki/concepts/Evergreen.md", _page("Evergreen", status="evergreen"))
        _write(self.vault, "Wiki/concepts/Owned.md", _page("Owned", reviewed_by="owner"))
        _write(self.vault, "Wiki/concepts/Diff.md", _page("Diff", summary="Page summary."))
        long_text = "L" * 201
        _write(
            self.vault,
            "index.md",
            "\n".join([
                "# Index",
                "",
                "- [[Wiki/concepts/Normal]] — Summary: with colon and 中文.",
                "- [[Wiki/concepts/Crlf]] — CRLF page summary.",
                "- [[Wiki/concepts/Same]] — Already matches.",
                f"- [[Wiki/concepts/Long]] — {long_text}",
                "- [[Wiki/concepts/Evergreen]] — Evergreen summary.",
                "- [[Wiki/concepts/Owned]] — Owner reviewed summary.",
                "- [[Wiki/concepts/Diff]] — Index summary.",
                "- [[Wiki/concepts/Missing]] — Orphan line.",
                "",
            ]),
        )

        # Record baseline hash snapshot first.
        self.assertEqual(self.run_cli("migrate", "check", "--before").returncode, 0)

        # Dry run changes nothing.
        snap_before = self._snapshot_tree()
        dry = self.run_cli("migrate", "summaries")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(self._snapshot_tree(), snap_before)
        self.assertIn("Normal", dry.stdout)

        # Apply copies eligible summaries and records all decision cases.
        applied = self.run_cli("migrate", "summaries", "--apply")
        self.assertEqual(applied.returncode, 0, applied.stderr)

        # check --after passes: only one added summary line on Normal & Crlf.
        after = self.run_cli("migrate", "check", "--after")
        self.assertEqual(after.returncode, 0, after.stdout + after.stderr)

        # Verify CRLF kept intact on Crlf.md.
        crlf_bytes = (self.vault / "Wiki/concepts/Crlf.md").read_bytes()
        self.assertNotIn(b"\n", crlf_bytes.replace(b"\r\n", b""))

        # Verify Normal.md parsed summary equals exact text.
        normal_text = (self.vault / "Wiki/concepts/Normal.md").read_text(encoding="utf-8")
        fm = yaml.safe_load(normal_text.split("---", 2)[1])
        self.assertEqual(fm["summary"], "Summary: with colon and 中文")

        # Verify protected / differing / long / missing were not modified.
        for name in ("Long", "Evergreen", "Owned", "Diff"):
            self.assertEqual(
                (self.vault / f"Wiki/concepts/{name}.md").read_bytes(),
                snap_before[f"Wiki/concepts/{name}.md"],
            )

        # Verify decisions file contains all 5 cases with empty decision.
        decisions_path = self.vault / "migrations/index-decisions.yaml"
        self.assertTrue(decisions_path.is_file())
        decisions = yaml.safe_load(decisions_path.read_text(encoding="utf-8"))
        pages = {item["page"] for item in decisions}
        self.assertEqual(
            pages,
            {
                "Wiki/concepts/Long",
                "Wiki/concepts/Evergreen",
                "Wiki/concepts/Owned",
                "Wiki/concepts/Diff",
                "Wiki/concepts/Missing",
            },
        )
        self.assertTrue(all(item["decision"] == "" for item in decisions))

        # index build refuses while decisions are open.
        idx = self.run_cli("index", "build")
        self.assertEqual(idx.returncode, 1)

        # Second apply changes nothing.
        snap_after_first = self._snapshot_tree()
        applied2 = self.run_cli("migrate", "summaries", "--apply")
        self.assertEqual(applied2.returncode, 0, applied2.stderr)
        self.assertEqual(self._snapshot_tree(), snap_after_first)

        # Resolving all decisions lets index build succeed.
        for item in decisions:
            item["decision"] = "skip"
        decisions_path.write_text(yaml.safe_dump(decisions, allow_unicode=True, sort_keys=False), encoding="utf-8")
        idx2 = self.run_cli("index", "build")
        self.assertEqual(idx2.returncode, 0, idx2.stderr)

    def test_refuses_to_start_while_a_bot_run_is_open(self) -> None:
        _write(self.vault, "Wiki/concepts/Alpha.md", _page("Alpha"))
        _write(self.vault, "index.md", "# Index\n\n- [[Wiki/concepts/Alpha]] — Summary.\n")
        _write(
            self.vault,
            ".loreloom/runs/nightly/run-42.json",
            '{"step": 1, "vault_commit": "abc1234", "reason": null, "is_current": true, "handoffs": [], "printed": []}\n',
        )
        res_check = self.run_cli("migrate", "check", "--before")
        self.assertEqual(res_check.returncode, 1)
        self.assertIn("run-42", res_check.stdout + res_check.stderr)

        res_sum = self.run_cli("migrate", "summaries")
        self.assertEqual(res_sum.returncode, 1)
        self.assertIn("run-42", res_sum.stdout + res_sum.stderr)

        # Adding the matching run handoff closes it, so migrate proceeds.
        _write(
            self.vault,
            "Handoffs/bots/nightly/20261230T000000Z-nightly-run-42.md",
            "---\ntype: handoff\nhandoff_kind: run\nbot: nightly\nrun_id: run-42\nstatus: open\n---\n",
        )
        self.assertEqual(self.run_cli("migrate", "check", "--before").returncode, 0)

    def test_work_vault_protects_listed_reviewer_pages(self) -> None:
        work = _make_vault(self.root / "work", kind="work", reviewers=["mei"])
        _write(work, "Wiki/concepts/Spec.md", _page("Spec", reviewed_by="mei"))
        _write(work, "index.md", "# Index\n\n- [[Wiki/concepts/Spec]] — Work summary.\n")
        env = {**os.environ, "LORELOOM_CONFIG_DIR": str(self.home)}
        env.pop("LORELOOM_VAULT", None)
        res = subprocess.run(
            [sys.executable, str(LORELOOM), "migrate", "summaries", "--apply"],
            cwd=work,
            capture_output=True,
            encoding="utf-8",
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        text = (work / "Wiki/concepts/Spec.md").read_text(encoding="utf-8")
        self.assertNotIn("summary:", text)
        decisions = yaml.safe_load((work / "migrations/index-decisions.yaml").read_text(encoding="utf-8"))
        self.assertEqual(decisions[0]["page"], "Wiki/concepts/Spec")


if __name__ == "__main__":
    unittest.main()
