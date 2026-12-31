#!/usr/bin/env python3
"""Run unittest on the locked project interpreter, optionally in parallel.

Tools that cannot start `uv` (for example the SDD evidence recorder) call this
file with any interpreter. It re-runs `python -m unittest` on `.venv`, so the
tests see the locked dependencies. With no arguments it runs the whole suite.

Pass `--jobs N` (or `--jobs auto`, or set `LORELOOM_TEST_JOBS`) to split the
requested targets by test class and run them in isolated subprocesses.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_AUTO_JOBS = 8

# Known heavy modules scheduled first (longest-processing-time-first).
HEAVY_MODULES: tuple[str, ...] = (
    "test_item_table",
    "test_sequences",
    "test_sync",
    "test_publish",
    "test_random",
    "test_handoff_transport",
    "test_results",
    "test_isolation",
    "test_work_items",
)
_HEAVY_RANK = {name: idx for idx, name in enumerate(HEAVY_MODULES)}

_DISCOVER_SCRIPT = """
import json, sys, unittest
from pathlib import Path

targets = sys.argv[1:]
loader = unittest.TestLoader()
is_discover = not targets or targets == ["discover", "-s", "tests"]
if is_discover:
    suite = loader.discover("tests")
else:
    suite = loader.loadTestsFromNames(targets)

classes = []
seen = set()
def walk(item):
    if isinstance(item, unittest.TestSuite):
        for sub in item:
            walk(sub)
        return
    cls = item.__class__
    mod = cls.__module__
    qual = cls.__qualname__
    if mod == "unittest.loader" and qual == "_FailedTest":
        raise RuntimeError(f"failed to load test: {item}")
    if is_discover and not mod.startswith("tests."):
        mod = f"tests.{mod}"
    name = f"{mod}.{qual}"
    if name not in seen:
        seen.add(name)
        classes.append(name)

walk(suite)
print(json.dumps(classes))
"""


def venv_python() -> Path:
    candidates = (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise SystemExit("No .venv found. Run: uv sync --locked --dev")


def resolve_jobs(raw: str | None) -> int:
    value = raw if raw is not None else os.environ.get("LORELOOM_TEST_JOBS")
    if value is None or value == "":
        return 1
    if value == "auto":
        return min(max(os.cpu_count() or 1, 1), MAX_AUTO_JOBS)
    try:
        parsed = int(value)
    except ValueError as error:
        raise ValueError(f"--jobs must be a positive integer or 'auto', got {value!r}") from error
    if parsed < 1:
        raise ValueError(f"--jobs must be >= 1, got {parsed}")
    return parsed


def sort_targets(targets: list[str]) -> list[str]:
    def key(target: str) -> tuple[int, str]:
        parts = target.split(".")
        module = next((part for part in parts if part.startswith("test_")), "")
        rank = _HEAVY_RANK.get(module, len(HEAVY_MODULES))
        return rank, target

    return sorted(targets, key=key)


def discover_targets(python: Path, targets: list[str]) -> list[str]:
    fallback = targets or ["discover", "-s", "tests"]
    result = subprocess.run(
        [str(python), "-c", _DISCOVER_SCRIPT, *fallback],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        return fallback
    try:
        loaded = json.loads(result.stdout)
    except ValueError:
        return fallback
    if not isinstance(loaded, list) or not loaded or not all(isinstance(x, str) for x in loaded):
        return fallback
    return loaded


def run_one(python: Path, target: str) -> tuple[str, int, float, str]:
    start = time.monotonic()
    args = target.split() if target == "discover -s tests" else [target]
    result = subprocess.run(
        [str(python), "-m", "unittest", *args],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    elapsed = time.monotonic() - start
    output = result.stdout + result.stderr
    return target, result.returncode, elapsed, output


def run_parallel(python: Path, targets: list[str], jobs: int) -> int:
    discovered = discover_targets(python, targets)
    ordered = sort_targets(discovered)
    if ordered == ["discover", "-s", "tests"]:
        ordered = ["discover -s tests"]
    print(f"Running {len(ordered)} target(s) with {jobs} worker(s).")
    wall_start = time.monotonic()
    worker_total = 0.0
    failures: list[tuple[str, str]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        future_map = {pool.submit(run_one, python, target): target for target in ordered}
        for future in concurrent.futures.as_completed(future_map):
            target, code, elapsed, output = future.result()
            worker_total += elapsed
            if code == 0:
                print(f"OK   {target} ({elapsed:.1f}s)", flush=True)
            else:
                print(f"FAIL {target} ({elapsed:.1f}s)", flush=True)
                failures.append((target, output))

    wall = time.monotonic() - wall_start
    passed = len(ordered) - len(failures)
    for target, output in failures:
        print(f"\n=== FAIL: {target} ===\n{output}", flush=True)
    if failures:
        print(
            f"Summary: {passed}/{len(ordered)} target(s) passed, {len(failures)} failed "
            f"(wall {wall:.1f}s, worker sum {worker_total:.1f}s)."
        )
        return 1
    print(
        f"Summary: {passed}/{len(ordered)} target(s) passed "
        f"(wall {wall:.1f}s, worker sum {worker_total:.1f}s)."
    )
    return 0


def parse_args(argv: list[str]) -> tuple[str | None, list[str]]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-j", "--jobs", default=None)
    options, remaining = parser.parse_known_args(argv)
    return options.jobs, remaining


def main(argv: list[str]) -> int:
    raw_jobs, remaining = parse_args(argv)
    try:
        jobs = resolve_jobs(raw_jobs)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    python = venv_python()
    if jobs > 1:
        return run_parallel(python, remaining, jobs)
    targets = remaining or ["discover", "-s", "tests"]
    command = [str(python), "-m", "unittest", *targets]
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
