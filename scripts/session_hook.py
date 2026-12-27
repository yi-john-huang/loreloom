#!/usr/bin/env python3
"""Show the open handoffs when a Claude Code or Codex session starts.

Both agents run this file at the start of each session. They send a JSON document with
the folder of the session, and they add `additionalContext` of the answer to the
session. The hook must never disturb a session: it always exits with 0, and it prints
nothing when the repository is not listed or when anything goes wrong.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
RECALL_SECONDS = 2


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Stop recall together with every process that it started."""
    if sys.platform == "win32":
        process.kill()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


def brief(data: bytes) -> str | None:
    """Return the text for the session, or None. Wrong input raises an exception."""
    payload = json.loads(data)
    folder = Path(payload.get("cwd", os.getcwd()))

    # The import needs PyYAML. A failure must stay as silent as every other one.
    sys.path.insert(0, str(SCRIPT_DIR))
    import vaultlib

    vault = vaultlib.resolve_vault(cwd=folder).path
    project = vaultlib.require_repository(vaultlib.handoff_settings(vault), folder)
    command = [
        sys.executable, str(SCRIPT_DIR / "loreloom.py"),
        "recall", "brief", f"--project={project}",
    ]
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=os.environ | {vaultlib.VAULT_ENV: str(vault)}, start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=RECALL_SECONDS)
        except subprocess.TimeoutExpired:
            _stop(process)
            return f"loreloom brief timed out after {RECALL_SECONDS} s"
    return output.decode("utf-8") if process.returncode == 0 else None


def main() -> int:
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            text = brief(sys.stdin.buffer.read())
        if text:
            answer = {"hookEventName": "SessionStart", "additionalContext": text}
            print(json.dumps({"hookSpecificOutput": answer}), flush=True)
    except (Exception, SystemExit):  # vaultlib exits when a package is missing.
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
