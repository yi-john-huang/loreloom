"""Publish what waits, take newer records, and resolve a held record.

`sync` publishes each work item that a person changed, for example a card that moved in
Obsidian. It never publishes an edit that a person made in a handoff. It names each file
that it does not publish, and leaves it as it is.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import board_chart  # noqa: E402
import handoff  # noqa: E402
import publish  # noqa: E402
import records  # noqa: E402
import registry  # noqa: E402
import results  # noqa: E402
import vaultlib  # noqa: E402
import work_items  # noqa: E402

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
        return _report(work_items.local_problems(settings), settings)
    # A refused remote changes nothing, also not the state of an interrupted command.
    if publish.refused(settings):
        return _report(publish.look(settings), settings)
    with publish.opened(settings) as engine:
        try:
            details = engine.fetch()
        except publish.RemoteRefused as error:
            return _report([results.Problem("B3", str(error))], settings, engine)
        except vaultlib.ToolError as error:  # An old commit that cannot be forgotten.
            details = str(error)
        if details:
            silent = results.Problem("B8", f"could not fetch: {details}")
            return _report([*engine.check(), silent], settings, engine)
        mine, remote = ([name for name in sides if sides[name] == side] for side in SIDES)
        decided = {name for name in mine if records.is_item(name) and name in engine.held}
        cards, found, named = work_items.cards(engine, engine.plan(), chosen, decided, remote)
        # One secret stops everything. A card that is not written stays an edit of the
        # person, so no later command publishes it.
        stopped = engine.check(without=remote)
        if any(problem.case == "B4" for problem in found):
            return _report([*stopped, *found], settings, engine)
        texts = {card.name: card.text for card in cards}
        # A wrong file cannot be chosen, and an item that is not held needs no decision.
        mine = [name for name in mine if name not in (named if name in decided else texts)]
        problems = engine.resolve(mine=mine, remote=remote, cards=texts)
        if not problems:
            # An item can still wait, when the remote changed again after the decision.
            for card in [card for card in cards if card.name not in engine.held] if (
                    not stopped) else ():
                if not engine.save_card(card.name, card.text, card.present):
                    named.add(card.name)
                    found.append(results.Problem("C1", (
                        f"{publish.safe_name(card.name)} changed during this command; sync again")))
            outcome = engine.publish([], "Publish records that waited")
            # B10 is an edit of a person. The lines below name it with the real reason.
            problems = outcome.problems + [
                problem for problem in outcome.others if problem.case != "B10"]
            if outcome.pushed:
                print("every record of the tool that has no problem is published")
        return _report(problems + found + engine.unshared(without=named), settings, engine)


def _report(
    problems: list[results.Problem], settings: vaultlib.HandoffSettings,
    engine: publish.Engine | None = None,
) -> int:
    """Print one line for each problem, and then the times and the counts.

    The most important problem gives the exit code.
    """
    problems = results.in_order(problems)
    for problem in problems:
        print(f"problem: {records.printable(problem.text)}")
    print(records.printable("\n".join(work_items.summary_lines(settings, engine))))
    if problems:
        return results.code(problems[0].case, "sync")
    try:
        board_chart.refresh_if_used(settings.vault)
    except vaultlib.ToolError as error:
        # A local display problem must not change the result of a successful sync.
        print(records.printable(f"warning: {error}"), file=sys.stderr)
    return vaultlib.EXIT_OK


def add_commands(commands: Any) -> None:
    """Add `sync` to the loreloom parser."""
    parser = commands.add_parser(
        "sync",
        help="publish moved cards and what waits, take newer records, and resolve a held one",
        description="It publishes each work item that a person changed, for example in Obsidian. "
        "It changes no handoff that a person edited.",
    )
    parser.add_argument(
        "--keep", nargs=2, action="append", default=[], metavar=("mine|remote", "PATH"),
        help="resolve a handoff or a work item that waits for a decision. mine: publish the "
        "text of the tool, or your file of a work item. remote: take the version of the remote; the version here stays for 30 days "
        "in a private folder",
    )
    parser.set_defaults(run=run_sync)
