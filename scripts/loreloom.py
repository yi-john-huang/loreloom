#!/usr/bin/env python3
"""One entry point for the loreloom tools.

Run it from any folder: uv run --project <vault> python <vault>/scripts/loreloom.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import handoff  # noqa: E402
import install_agents  # noqa: E402
import migrate_vault  # noqa: E402
import recall  # noqa: E402
import session_hook  # noqa: E402
import sync  # noqa: E402
import vaultlib  # noqa: E402
import vaults  # noqa: E402
import wiki_files  # noqa: E402
import work_items  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="loreloom", description=__doc__)
    parser.add_argument(
        "--vault", metavar="NAME",
        help="a name in `loreloom vaults`, or the folder of a vault; it cannot replace the "
        "vault that the calling folder belongs to")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    recall.add_commands(commands)
    handoff.add_commands(commands)
    work_items.add_commands(commands)
    sync.add_commands(commands)
    wiki_files.add_commands(commands)
    migrate_vault.add_commands(commands)
    vaults.add_commands(commands)
    install_agents.add_commands(commands)
    session_hook.add_commands(commands)
    return parser


def main(arguments: list[str] | None = None) -> int:
    # Notes hold Chinese and Japanese text; the Windows console default cannot print it.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # A caller may pass its own stream.
            stream.reconfigure(encoding="utf-8")
    options = build_parser().parse_args(arguments)
    try:
        return options.run(options)
    except vaultlib.ToolError as error:
        import records  # `session_hook` starts faster without it.

        print(f"error: {records.printable(str(error))}", file=sys.stderr)
        return error.code


if __name__ == "__main__":
    sys.exit(main())
