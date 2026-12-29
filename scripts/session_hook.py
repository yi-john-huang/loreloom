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
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
HOOK_SECONDS = 2


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Stop recall together with every process that it started."""
    if sys.platform == "win32":
        process.kill()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


def brief(data: bytes, agent: str | None = None, vault: str | None = None) -> str | None:
    """Return the text for the session, or None. Wrong input raises an exception.

    Only an agent that the vault names gets it. The hook of an older installer does not say
    which agent runs it, so then the vault must name both agents of that installer.
    """
    end = time.monotonic() + HOOK_SECONDS
    payload = json.loads(data)
    folder = Path(payload.get("cwd", os.getcwd()))

    # The import needs PyYAML. A failure must stay as silent as every other one.
    sys.path.insert(0, str(SCRIPT_DIR))
    import registry
    import vaultlib

    # Until the vault is known, a slow Git is an error like every other one: no text.
    with vaultlib.git_limit(end - time.monotonic()):
        chosen = registry.select(folder, vault)
        needed = {agent} if agent else {"claude-code", "codex"}
        if not needed.issubset(registry.vault_config(chosen.checkout).agents):
            return None
        project = registry.require_writer(chosen, folder)
    command = [
        sys.executable, str(SCRIPT_DIR / "loreloom.py"),
        "recall", "brief", f"--project={project}",
    ]
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        cwd=folder, env=os.environ | {vaultlib.VAULT_ENV: str(chosen.checkout)},
        start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=max(end - time.monotonic(), 0.001))
        except subprocess.TimeoutExpired:
            _stop(process)
            return f"loreloom brief timed out after {HOOK_SECONDS} s"
    return output.decode("utf-8") if process.returncode == 0 else None


def main(agent: str | None = None, vault: str | None = None) -> int:
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            text = brief(sys.stdin.buffer.read(), agent, vault)
        if text:
            answer = {"hookEventName": "SessionStart", "additionalContext": text}
            print(json.dumps({"hookSpecificOutput": answer}), flush=True)
    except (Exception, SystemExit):  # vaultlib exits when a package is missing.
        pass
    return 0


def add_commands(commands: Any) -> None:
    parser = commands.add_parser(
        "session-hook", help="print the brief for a new agent session; an agent runs it",
        description=__doc__)
    parser.add_argument("--agent", metavar="NAME", help="the agent that runs the hook")
    parser.set_defaults(run=lambda options: main(options.agent, options.vault))


if __name__ == "__main__":
    sys.exit(main())
