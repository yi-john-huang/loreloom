"""Publish what waits, take newer records, and resolve a held record.

`sync` never publishes an edit that a person made in a handoff. It names each file that
it does not publish, and leaves it as it is.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import handoff  # noqa: E402
import publish  # noqa: E402
import registry  # noqa: E402
import results  # noqa: E402
import vaultlib  # noqa: E402

SIDES = ("mine", "remote")


def _decisions(
    settings: vaultlib.HandoffSettings, given: list[list[str]]
) -> dict[str, str]:
    """Return the side to keep for each named record."""
    sides: dict[str, str] = {}
    for side, path in given:
        if side not in SIDES:
            raise vaultlib.ToolError(f"--keep needs mine or remote before the path, not {side!r}")
        name = handoff.name_of(settings, path)
        if sides.setdefault(name, side) != side:
            raise vaultlib.ToolError(f"--keep names {publish.safe_name(name)} for both sides")
    return sides


def _moment(stamp: str | None) -> str:
    """Render a time of the state file, such as 20261228T090000Z."""
    if not stamp:
        return "never"
    return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:11]}:{stamp[11:13]}:{stamp[13:]}"


def run_sync(options: argparse.Namespace) -> int:
    chosen = registry.select(Path.cwd(), options.vault)
    for _side, path in options.keep:
        handoff.require_path(chosen, path)
    settings = chosen.settings()
    vaultlib.require_enabled(settings)
    registry.private_identity(settings.private_remote)  # A wrong value is an error.
    vaultlib.require_checkout(settings)
    sides = _decisions(settings, options.keep)
    if not settings.auto_push:
        if sides:
            raise vaultlib.ToolError("--keep needs auto_push = true. Commit the file by hand")
        print("auto_push is off, so nothing is shared")
        return vaultlib.EXIT_OK
    # A refused remote changes nothing, also not the state of an interrupted command.
    if publish.refused(settings):
        return _report(publish.look(settings))
    with publish.opened(settings) as engine:
        try:
            details = engine.fetch()
        except publish.RemoteRefused as error:
            return _report([results.Problem("B3", str(error))])
        except vaultlib.ToolError as error:  # An old commit that cannot be forgotten.
            details = str(error)
        if details:
            silent = results.Problem("B8", f"could not fetch: {details}")
            return _report([*engine.check(), silent])
        problems = engine.resolve(
            mine=[name for name, side in sides.items() if side == "mine"],
            remote=[name for name, side in sides.items() if side == "remote"])
        if not problems:
            outcome = engine.publish([], "Publish records that waited")
            problems = outcome.problems + outcome.others
            if outcome.pushed:
                print("every record of the tool that has no problem is published")
        code = _report(problems + engine.unshared())
        times = engine.times
        print(f"last fetch: {_moment(times.get('fetch'))}")
        print(f"last push: {_moment(times.get('push'))}")
        return code


def _report(problems: list[results.Problem]) -> int:
    """Print one line for each problem. The most important one gives the exit code."""
    problems = results.in_order(problems)
    for problem in problems:
        print(f"problem: {problem.text}")
    return results.code(problems[0].case, "sync") if problems else vaultlib.EXIT_OK


def add_commands(commands: Any) -> None:
    """Add `sync` to the loreloom parser."""
    parser = commands.add_parser(
        "sync",
        help="publish what waits, take newer handoffs, and resolve a held one",
        description="Without an option it changes no handoff that a person edited.",
    )
    parser.add_argument(
        "--keep", nargs=2, action="append", default=[], metavar=("mine|remote", "PATH"),
        help="resolve a handoff that waits for a decision. mine: publish the text of the "
        "tool. remote: take the version of the remote; the version here stays for 30 days "
        "in a private folder",
    )
    parser.set_defaults(run=run_sync)
