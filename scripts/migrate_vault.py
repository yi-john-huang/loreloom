#!/usr/bin/env python3
"""Move an older vault to the v0.2 layout without changing sources or page content.

`loreloom migrate check --before` records hashes of `Sources/`, `Assets/`, and `Wiki/`
in `.loreloom/migrate-before.json`. `--after` compares them and accepts only one added
`summary` line inside a Wiki page's frontmatter.

`loreloom migrate summaries` reads an older `index.md`. Without `--apply`, it is a dry
run and writes nothing. With `--apply`, it copies eligible summaries (1 to 200 characters,
unprotected page, no summary yet) and writes every other case to
`migrations/index-decisions.yaml`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import recall  # noqa: E402
import records  # noqa: E402
import registry  # noqa: E402
import vaultlib  # noqa: E402
import wiki_files  # noqa: E402
import yaml  # noqa: E402

BEFORE_PATH = f"{wiki_files.RUNTIME}/migrate-before.json"
CHECK_FOLDERS = ("Sources", "Assets", "Wiki")
SUMMARY_LIMIT = 200
_SUMMARY_LINE_RE = re.compile(rb"summary[ \t]*:")
_OPEN_FM_RE = re.compile(rb"(?:\xef\xbb\xbf)?---(\r?\n)")
_CLOSE_FM_RE = re.compile(rb"---(?:\r?\n|$)")
_RUNS_REL = f"{wiki_files.RUNTIME}/runs"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_out(text: str) -> str:
    return records.printable(vaultlib.one_line(text))


def _scan_files(root: Path, folder: str) -> list[str]:
    """Return sorted relative POSIX paths under folder, refusing links and foreign repos."""
    found: list[str] = []
    try:
        base = wiki_files._own(root, folder)
        entries = sorted(os.scandir(base), key=lambda entry: entry.name)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise wiki_files._cannot("read", folder, error) from None
    for entry in entries:
        rel = f"{folder}/{entry.name}"
        if entry.is_dir(follow_symlinks=False):
            found.extend(_scan_files(root, rel))
        elif entry.is_symlink():
            raise vaultlib.ToolError(
                f"{_safe_out(rel)} is a link; this command uses only files of its own vault"
            )
        elif entry.is_file(follow_symlinks=False):
            found.append(rel)
    return found


def _run_handoff_ids(root: Path, bot: str) -> set[str]:
    ids: set[str] = set()
    folder = root / "Handoffs" / "bots" / bot
    if not folder.is_dir():
        return ids
    try:
        entries = sorted(os.scandir(folder), key=lambda entry: entry.name)
    except OSError:
        return ids
    for entry in entries:
        if not entry.name.endswith(".md") or not entry.is_file(follow_symlinks=False):
            continue
        try:
            text = (folder / entry.name).read_text(encoding="utf-8-sig")
            metadata = vaultlib.parse_frontmatter(text)[0] or {}
        except (OSError, UnicodeError):
            continue
        run_id = metadata.get("run_id")
        if isinstance(run_id, str) and run_id.strip():
            ids.add(run_id.strip())
    return ids


def _open_bot_runs(root: Path) -> list[tuple[str, str]]:
    """Return sorted (bot, run_id) pairs whose run state has no matching run handoff."""
    run_roots = [root / _RUNS_REL]
    common = vaultlib._common_git_folder(root)
    if common is not None:
        store_runs = common / "loreloom-handoffs" / "runs"
        if store_runs.is_dir() and store_runs.resolve().is_relative_to(common.resolve()):
            run_roots.append(store_runs)

    seen: set[tuple[str, str]] = set()
    handoffs_by_bot: dict[str, set[str]] = {}
    for runs_dir in run_roots:
        if not runs_dir.is_dir():
            continue
        try:
            bots = sorted(os.scandir(runs_dir), key=lambda entry: entry.name)
        except OSError:
            continue
        for bot_entry in bots:
            if not bot_entry.is_dir(follow_symlinks=False):
                continue
            bot = bot_entry.name
            if bot not in handoffs_by_bot:
                handoffs_by_bot[bot] = _run_handoff_ids(root, bot)
            try:
                files = sorted(os.scandir(bot_entry.path), key=lambda entry: entry.name)
            except OSError:
                continue
            for run_file in files:
                if not run_file.name.endswith(".json") or not run_file.is_file(follow_symlinks=False):
                    continue
                run_id = run_file.name.removesuffix(".json")
                if run_id not in handoffs_by_bot[bot]:
                    seen.add((bot, run_id))
    return sorted(seen)


def _require_no_open_runs(root: Path) -> None:
    open_runs = _open_bot_runs(root)
    if not open_runs:
        return
    names = ", ".join(f"{bot}/{run_id}" for bot, run_id in open_runs)
    raise vaultlib.ToolError(
        f"cannot start migration while bot run(s) have no run handoff: {_safe_out(names)}. "
        "Finish or close those runs first",
        vaultlib.EXIT_CLASH,
    )


def _frontmatter_bounds(raw: bytes) -> tuple[list[bytes], int, bytes] | None:
    """Return (lines, close_index, eol) for a YAML frontmatter block, or None."""
    lines = raw.splitlines(keepends=True)
    if not lines:
        return None
    open_match = _OPEN_FM_RE.fullmatch(lines[0])
    if not open_match:
        return None
    eol = open_match[1]
    for index in range(1, len(lines)):
        if _CLOSE_FM_RE.fullmatch(lines[index]):
            return lines, index, eol
    return None


def _is_only_one_added_summary_line(old_hash: str, new_raw: bytes) -> bool:
    bounds = _frontmatter_bounds(new_raw)
    if bounds is None:
        return False
    lines, close_index, _eol = bounds
    summary_indices = [
        idx for idx in range(1, close_index) if _SUMMARY_LINE_RE.match(lines[idx])
    ]
    if len(summary_indices) != 1:
        return False
    idx = summary_indices[0]
    without = b"".join(lines[:idx] + lines[idx + 1 :])
    if _sha256(without) != old_hash:
        return False
    try:
        metadata = vaultlib.parse_frontmatter(new_raw.decode("utf-8-sig"))[0]
    except UnicodeError:
        return False
    if not isinstance(metadata, dict):
        return False
    value = metadata.get("summary")
    return isinstance(value, str) and 1 <= len(value) <= SUMMARY_LIMIT


def _insert_summary_line(raw: bytes, summary: str) -> bytes:
    bounds = _frontmatter_bounds(raw)
    if bounds is None:
        raise vaultlib.ToolError("cannot add summary: missing YAML frontmatter")
    lines, close_index, eol = bounds
    dumped = yaml.safe_dump(
        {"summary": summary}, allow_unicode=True, sort_keys=False, width=10**6
    ).rstrip("\n")
    if "\n" in dumped or "\r" in dumped:
        raise vaultlib.ToolError("cannot add summary: value spans multiple lines")
    added = dumped.encode("utf-8") + eol
    updated = b"".join(lines[:close_index] + [added] + lines[close_index:])
    metadata = vaultlib.parse_frontmatter(updated.decode("utf-8-sig"))[0] or {}
    if metadata.get("summary") != summary:
        raise vaultlib.ToolError("cannot add summary: round-trip check failed")
    return updated


def check_before(root: Path) -> int:
    _require_no_open_runs(root)
    files: dict[str, str] = {}
    for folder in CHECK_FOLDERS:
        for rel in _scan_files(root, folder):
            data = wiki_files._read(root, rel)
            if data is None:
                continue
            files[rel] = _sha256(data)
    payload = json.dumps({"version": 1, "files": files}, indent=2, sort_keys=True) + "\n"
    runtime_dir = wiki_files._own(root, wiki_files.RUNTIME)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    old = wiki_files._read(root, BEFORE_PATH)
    wiki_files._write(root / BEFORE_PATH, old, payload.encode("utf-8"))
    print(f"Recorded {len(files)} file hash(es) in {BEFORE_PATH}.")
    return vaultlib.EXIT_OK


def check_after(root: Path) -> int:
    raw = wiki_files._read(root, BEFORE_PATH)
    if raw is None:
        raise vaultlib.ToolError(
            f"{BEFORE_PATH} is missing; run `loreloom migrate check --before` first",
            vaultlib.EXIT_CLASH,
        )
    try:
        snapshot = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise vaultlib.ToolError(
            f"{BEFORE_PATH} cannot be read: {vaultlib.first_line(error)}",
            vaultlib.EXIT_CLASH,
        ) from None
    before: dict[str, str] = snapshot.get("files") if isinstance(snapshot, dict) else {}
    if not isinstance(before, dict):
        raise vaultlib.ToolError(f"{BEFORE_PATH} is invalid", vaultlib.EXIT_CLASH)

    now_paths: set[str] = set()
    problems: list[str] = []
    for folder in CHECK_FOLDERS:
        for rel in _scan_files(root, folder):
            now_paths.add(rel)
            data = wiki_files._read(root, rel)
            if data is None:
                continue
            if rel not in before:
                problems.append(f"added: {_safe_out(rel)}")
                continue
            digest = _sha256(data)
            if digest == before[rel]:
                continue
            if rel.startswith("Wiki/") and rel.endswith(".md"):
                if _is_only_one_added_summary_line(before[rel], data):
                    continue
                problems.append(f"changed beyond one added summary line: {_safe_out(rel)}")
            else:
                problems.append(f"changed: {_safe_out(rel)}")

    for rel in sorted(set(before) - now_paths):
        problems.append(f"missing: {_safe_out(rel)}")

    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return vaultlib.EXIT_CLASH

    print(f"Check passed: {len(before)} file(s) preserved.")
    return vaultlib.EXIT_OK


def _protection_reason(metadata: dict[str, Any], vault_config: registry.VaultConfig) -> str:
    if metadata.get("status") == "evergreen":
        return "protected page (evergreen)"
    reviewer = metadata.get("reviewed_by")
    if isinstance(reviewer, str):
        label = reviewer.strip()
        if vault_config.kind == "personal" and label == "owner":
            return "protected page (owner review)"
        if vault_config.kind == "work" and label in vault_config.reviewers:
            return "protected page (reviewer review)"
    return ""


def _resolve_pages(root: Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    by_path: dict[str, list[str]] = {}
    by_stem: dict[str, list[str]] = {}
    for section in wiki_files.SECTIONS:
        for rel in wiki_files._page_names(root, f"Wiki/{section}"):
            without_ext = rel.removesuffix(".md")
            by_path.setdefault(without_ext.casefold(), []).append(rel)
            stem = without_ext.rpartition("/")[2].casefold()
            by_stem.setdefault(stem, []).append(rel)
    return by_path, by_stem


def _load_decisions(root: Path) -> list[dict[str, Any]]:
    raw = wiki_files._read(root, wiki_files.DECISIONS)
    if raw is None:
        return []
    try:
        loaded = yaml.safe_load(raw.decode("utf-8-sig"))
    except (UnicodeError, yaml.YAMLError) as error:
        raise vaultlib.ToolError(
            f"{wiki_files.DECISIONS} cannot be read: {vaultlib.first_line(error)}",
            vaultlib.EXIT_CLASH,
        ) from None
    if loaded is None:
        return []
    if not isinstance(loaded, list) or not all(isinstance(entry, dict) for entry in loaded):
        raise vaultlib.ToolError(
            f"{wiki_files.DECISIONS} must be a list of mappings", vaultlib.EXIT_CLASH
        )
    return loaded


def migrate_summaries(root: Path, *, apply: bool) -> int:
    _require_no_open_runs(root)
    old_raw = wiki_files._read(root, wiki_files.INDEX)
    if old_raw is None or not old_raw.strip():
        print(f"Nothing to migrate: {wiki_files.INDEX} is absent or empty.")
        return vaultlib.EXIT_OK
    if wiki_files._MARKED_RE.match(old_raw):
        print(f"Nothing to migrate: {wiki_files.INDEX} is already generated.")
        return vaultlib.EXIT_OK

    vault_config = registry.vault_config(root)
    old_text = old_raw.decode("utf-8-sig")
    by_path, by_stem = _resolve_pages(root)
    existing_decisions = _load_decisions(root)
    seen_decisions = {
        (str(entry.get("page", "")), str(entry.get("old", "")))
        for entry in existing_decisions
    }

    to_write: list[tuple[str, bytes, bytes]] = []
    new_decisions: list[dict[str, str]] = []
    already_done = 0

    for link, words in wiki_files._old_entries(old_text):
        if not words:
            continue
        key = link.casefold()
        matches = by_path.get(key) or by_stem.get(key) or []
        if not matches:
            item = {"page": link, "old": words, "reason": "page not found", "decision": ""}
            if (item["page"], item["old"]) not in seen_decisions:
                new_decisions.append(item)
                seen_decisions.add((item["page"], item["old"]))
            continue
        if len(matches) > 1:
            item = {"page": link, "old": words, "reason": "ambiguous link", "decision": ""}
            if (item["page"], item["old"]) not in seen_decisions:
                new_decisions.append(item)
                seen_decisions.add((item["page"], item["old"]))
            continue

        rel = matches[0]
        raw = wiki_files._read(root, rel)
        if raw is None:
            continue
        try:
            metadata = vaultlib.parse_frontmatter(raw.decode("utf-8-sig"))[0]
        except UnicodeError:
            metadata = None
        if not isinstance(metadata, dict):
            item = {"page": link, "old": words, "reason": "missing frontmatter", "decision": ""}
            if (item["page"], item["old"]) not in seen_decisions:
                new_decisions.append(item)
                seen_decisions.add((item["page"], item["old"]))
            continue

        existing = metadata.get("summary")
        if isinstance(existing, str) and (
            existing == words or wiki_files._words(existing) == words
        ):
            already_done += 1
            continue

        reason = _protection_reason(metadata, vault_config)
        if not reason and len(words) > SUMMARY_LIMIT:
            reason = f"longer than {SUMMARY_LIMIT} characters"
        if not reason and "summary" in metadata:
            reason = "differs from page summary"
        if reason:
            item = {"page": link, "old": words, "reason": reason, "decision": ""}
            if (item["page"], item["old"]) not in seen_decisions:
                new_decisions.append(item)
                seen_decisions.add((item["page"], item["old"]))
            continue

        updated = _insert_summary_line(raw, words)
        to_write.append((rel, raw, updated))

    mode = "Applying" if apply else "Dry run"
    print(
        f"{mode}: {len(to_write)} summary line(s) to copy, {already_done} already matching, "
        f"{len(new_decisions)} new decision(s)."
    )
    for rel, _old, _new in to_write:
        print(f"  copy: {_safe_out(rel)}")
    for item in new_decisions:
        print(f"  decision: {_safe_out(item['page'])} ({_safe_out(item['reason'])})")

    if not apply:
        return vaultlib.EXIT_OK

    for rel, old, new in to_write:
        wiki_files._write(root / rel, old, new)
    if new_decisions:
        combined = existing_decisions + new_decisions
        text = yaml.safe_dump(combined, allow_unicode=True, sort_keys=False, width=10**6)
        dec_path = root / wiki_files.DECISIONS
        dec_path.parent.mkdir(parents=True, exist_ok=True)
        old_dec = wiki_files._read(root, wiki_files.DECISIONS)
        wiki_files._write(dec_path, old_dec, text.encode("utf-8"))
        print(f"written: {wiki_files.DECISIONS}")
    return vaultlib.EXIT_OK


def _vault(options: argparse.Namespace) -> Path:
    return registry.select(Path.cwd(), options.vault).checkout


def run_check(options: argparse.Namespace) -> int:
    root = _vault(options)
    return check_before(root) if options.before else check_after(root)


def run_summaries(options: argparse.Namespace) -> int:
    return migrate_summaries(_vault(options), apply=options.apply)


def add_commands(commands: Any) -> None:
    parser = commands.add_parser(
        "migrate", help="move an older vault to the v0.2 layout without losing data"
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")

    check = actions.add_parser(
        "check", help="record or verify hashes of Sources/, Assets/, and Wiki/"
    )
    which = check.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--before", action="store_true", help="write baseline hashes to .loreloom/"
    )
    which.add_argument(
        "--after",
        action="store_true",
        help="compare current files; allow only one added summary line in Wiki/",
    )
    check.set_defaults(run=run_check)

    summaries = actions.add_parser(
        "summaries", help="copy eligible summaries from an older index.md"
    )
    summaries.add_argument(
        "--apply",
        action="store_true",
        help="write Wiki pages and migrations/index-decisions.yaml (default is dry run)",
    )
    summaries.set_defaults(run=run_summaries)
