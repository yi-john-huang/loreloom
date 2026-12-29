#!/usr/bin/env python3
"""Show the open work when a session of Claude Code, Codex, or Antigravity starts.

Each agent runs this file at the start of a session. It sends a JSON document with the
folder of the session, and it adds the text of the answer to the session. The hook must
never disturb a session: it always exits with 0, and it prints nothing without open work,
when the repository is not listed, or when anything goes wrong.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
HOOK_SECONDS = 2
# Why a session starts. After the first ones it holds no brief, or none any more. A resumed
# or a forked session can still hold it.
NEW_SOURCES = ("startup", "clear", "compact")
CONTINUED_SOURCES = ("resume", "fork")
CHUNK = 1 << 20


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Stop recall together with every process that it started."""
    if sys.platform == "win32":
        process.kill()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


def _payload(end: float) -> dict[str, Any]:
    """Read the document of the agent. The agent can keep the input open after it."""
    chunks: queue.Queue[bytes] = queue.Queue()

    def read() -> None:
        with contextlib.suppress(OSError):
            while chunk := os.read(sys.stdin.fileno(), CHUNK):
                chunks.put(chunk)
        chunks.put(b"")

    threading.Thread(target=read, daemon=True).start()
    data = b""
    while True:
        chunk = chunks.get(timeout=max(end - time.monotonic(), 0.001))
        data += chunk
        try:
            return json.loads(data)
        except ValueError:
            if not chunk:
                raise


def _holds(transcript: Any, line: str, end: float, chosen: Any) -> bool:
    """Say if the transcript of a session has a brief with this first line.

    A transcript that nobody can read in time counts as one that has it: a missing brief
    costs one question, and a second one costs context in each further step.
    """
    if not isinstance(transcript, str):
        return True
    # A transcript is JSON, which can escape each letter that is not ASCII.
    forms = [json.dumps(line, ensure_ascii=is_ascii)[1:-1].encode() for is_ascii in (True, False)]
    keep = max(map(len, forms)) - 1
    path = Path(transcript)
    if not path.is_file():
        return True
    import registry

    with open(path, "rb") as stream:
        # A transcript in another vault is refused. The check is about the open file.
        place = registry.require_path(chosen, path, "the transcript")
        if not os.path.samestat(os.fstat(stream.fileno()), place.stat()):
            return True
        tail = b""
        while chunk := stream.read(CHUNK):
            part = tail + chunk
            if time.monotonic() > end or any(form in part for form in forms):
                return True
            tail = part[-keep:]
    return False


def brief(end: float, agent: str | None = None, vault: str | None = None) -> str | None:
    """Return the text for the session, or None. Wrong input raises an exception.

    Only an agent that the vault names gets it. The hook of an older installer does not say
    which agent runs it, so then the vault must name both agents of that installer.
    """
    payload = _payload(end)
    if agent == "antigravity":  # It runs a hook in the folder of its settings.
        folder = Path(payload.get("cwd") or payload["workspacePaths"][0])
    else:
        folder = Path(payload.get("cwd", os.getcwd()))
    source = payload.get("source", "startup")
    if source not in (*NEW_SOURCES, *CONTINUED_SOURCES):
        return None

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
        "recall", "brief", "--start", f"--project={project}",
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
    text = output.decode("utf-8") if process.returncode == 0 else ""
    if text and source in CONTINUED_SOURCES:
        with vaultlib.git_limit(end - time.monotonic()):
            if _holds(payload.get("transcript_path"), text.split("\n")[0], end, chosen):
                return None
    return text or None


def main(agent: str | None = None, vault: str | None = None) -> int:
    end = time.monotonic() + HOOK_SECONDS
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            text = brief(end, agent, vault)
        if text and agent == "antigravity":  # It refuses an answer with an unknown key.
            step = {"systemMessage": {"systemMessage": text}}
            print(json.dumps({"injectSteps": [step]}), flush=True)
        elif text:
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
