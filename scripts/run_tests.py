#!/usr/bin/env python3
"""Run unittest on the locked project interpreter.

Tools that cannot start `uv` (for example the SDD evidence recorder) call this
file with any interpreter. It re-runs `python -m unittest` on `.venv`, so the
tests see the locked dependencies. With no arguments it runs the whole suite.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def venv_python() -> Path:
    candidates = (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise SystemExit("No .venv found. Run: uv sync --locked --dev")


def main(argv: list[str]) -> int:
    targets = argv or ["discover", "-s", "tests"]
    command = [str(venv_python()), "-m", "unittest", *targets]
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
