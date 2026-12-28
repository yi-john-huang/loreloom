"""The result of each command that writes: one case, one exit code.

Tables A to C of the design. The meaning of the codes is in docs/HANDOFFS.md. A cases
come before the local write, so nothing is saved. B cases come after it. C cases concern
only other records.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterable, NamedTuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

if __package__:
    from . import vaultlib
else:
    import vaultlib

COMMANDS = ("session", "end-run", "start-run", "setup", "sync")
_OK, _CLASH, _USAGE, _REFUSED, _SCREEN, _SCOPE, _FAILED = (
    vaultlib.EXIT_OK, vaultlib.EXIT_CLASH, vaultlib.EXIT_USAGE, vaultlib.EXIT_REFUSED,
    vaultlib.EXIT_SCREEN, vaultlib.EXIT_PUSH_SCOPE, vaultlib.EXIT_PUSH_FAILED,
)
# None: this case does not exist for the command.
_ROWS = {
    # case: (session, end-run, start-run, setup, sync)
    "A1": (_REFUSED,) * 5,  # Another vault.
    "A2": (_USAGE,) * 5,  # No vault matches.
    "A3": (_REFUSED,) * 5,  # The writer is not listed, or handoffs are off.
    "A4": (_USAGE,) * 5,  # A wrong option, input, or setting.
    "A5": (_SCREEN, _SCREEN, _SCREEN, None, None),  # The own text fails the screen.
    "A6": (_CLASH, _CLASH, _CLASH, None, None),  # The record or the run is not free.
    "A7": (_USAGE, None, None, None, None),  # The handoff has another status.
    "A8": (_USAGE,) * 5,  # No lock, no usable checkout, or the local write failed.
    "B1": (_OK,) * 5,  # Published.
    "B2": (_OK, _OK, _OK, _OK, None),  # Published, and another record has a problem.
    "B3": (_SCOPE, _SCOPE, _OK, _SCOPE, _SCOPE),  # The remote is refused.
    "B4": (_SCREEN, _SCOPE, _OK, _SCREEN, _SCREEN),  # A secret in earlier content.
    "B5": (_SCOPE, _SCOPE, _OK, _SCOPE, _SCOPE),  # Something that is not a valid record.
    "B6": (_SCOPE, _SCOPE, _OK, _SCOPE, _SCOPE),  # Git cannot read what it would publish.
    "B7": (_FAILED, _FAILED, _OK, _OK, _FAILED),  # Git cannot make the commit.
    "B8": (_FAILED, _FAILED, _OK, _OK, _FAILED),  # No answer, or a rejected push.
    "B9": (_FAILED, _FAILED, _OK, _OK, _FAILED),  # A record is held.
    "B10": (_SCOPE, None, None, None, None),  # The own item waits for sync.
    # Another record or file that sync does not publish. For the other commands it is
    # never an own record, so it is only a note.
    "C1": (None, None, None, None, _USAGE),  # Invalid, edited by a person, or no record.
    "C2": (None, None, None, None, _CLASH),  # A duplicate.
}
TABLE = {case: dict(zip(COMMANDS, row, strict=True)) for case, row in _ROWS.items()}
CASES = tuple(TABLE)
# When several cases of a publication apply, the first one here gives the code.
ORDER = ("B3", "B5", "B6", "B4", "B9", "B10", "B7", "B8", "C1", "C2")


class Problem(NamedTuple):
    """One case, and the text for the person."""

    case: str
    text: str


def code(case: str, command: str) -> int | None:
    """Return the exit code of a case for one kind of command."""
    return TABLE[case][command]


def in_order(problems: Iterable[Problem]) -> list[Problem]:
    return sorted(dict.fromkeys(problems), key=lambda problem: ORDER.index(problem.case))


class Outcome(NamedTuple):
    """What a publication did. `problems` concern the own records of the command."""

    pushed: bool
    problems: list[Problem]
    others: list[Problem] = []

    def code(self, command: str) -> int:
        return code(self.problems[0].case, command) if self.problems else _OK
