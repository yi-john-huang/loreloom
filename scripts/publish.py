"""Write records in the handoffs checkout, and publish them on their own branch.

The engine never runs `git commit`, `rebase`, `merge`, `stash`, `reset`, or `checkout`
there. It builds commits with a private index, so every staged, unstaged, and untracked
edit of a person stays where it is. `state.json` holds what Git cannot say: which text a
command wrote, and which record waits for a decision.

`network` is the only function that may run a Git command that uses the network.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Collection, Iterable, Iterator, NamedTuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

if __package__:
    from . import records, registry, vaultlib
    from .results import Outcome, Problem, in_order
else:
    import records
    import registry
    import vaultlib
    from results import Outcome, Problem, in_order

NETWORK_COMMANDS = ("ls-remote", "fetch", "push")


class RemoteRefused(vaultlib.ToolError):
    """The remote is not the declared one. Nothing was contacted."""

    def __init__(self, message: str) -> None:
        super().__init__(message, vaultlib.EXIT_PUSH_SCOPE)


def network(
    settings: vaultlib.HandoffSettings, command: str, *arguments: str,
    folder: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one network command after a check of every address of origin.

    It runs in the handoffs checkout, which can have its own address. Only the first
    fetch of setup gives the vault folder, because the checkout does not exist yet.
    Call it again for a retry: the address can change in between.
    """
    if command not in NETWORK_COMMANDS:
        raise ValueError(f"not a network command: {command}")
    if folder is None:
        folder = settings.vault / vaultlib.HANDOFFS_FOLDER
    for problem in refused(settings, folder):
        raise RemoteRefused(problem.text)
    return vaultlib.run_git(
        folder, *vaultlib.NO_HOOKS, command, *arguments, seconds=vaultlib.NETWORK_SECONDS)


STATE_VERSION = 1
KEEP_DAYS = 30
# The parts of the state that say that something is not finished.
OPEN_PARTS = ("saved", "held", "write", "move", "open", "stale")
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
LOST_STATE = "lost state"
CONFLICT = "conflict"
STILL_HERE = "a commit deletes it, but its file is still here"
STOPPED = "a decision about it was stopped"
SAME_RUN = "another computer already ended this run"
DUPLICATE = "the same tracker address as "  # The name of the other item follows.
BEFORE = "refs/loreloom/before/"
MARK = "Refuse a commit that started earlier"
REGULAR = ("100644", "100755")
File = tuple[str, str]  # The mode and the blob, as Git names them.
_FILES_PER_CALL = 200


# Two computers can change only these lines of a run handoff. The remote then wins, so
# that one bot does not stop until a person decides.
_STATE_LINES = re.compile(rb"^(?:status|updated|picked_up_by):.*\r?\n", re.MULTILINE)


class Change(NamedTuple):
    """One file that a commit adds, changes, or deletes."""

    name: str
    mode: str
    blob: str


# The settings of the owner must not hide a commit from the check. `log.diffMerges` is
# stronger than `-m`.
_WHOLE_LOG = (
    "-c", "log.showRoot=true", "-c", "log.diffMerges=separate",
    "-c", "log.showSignature=false",
)
_RAW_CHANGE_RE = re.compile(rb":[0-7]{6} ([0-7]{6}) [0-9a-f]+ ([0-9a-f]+) [A-Z][0-9]*")


@dataclass(frozen=True)
class Plan:
    """What the branch becomes. Nothing on this computer has changed yet."""

    old: str | None
    base: str | None  # The parent of a new commit: the last known commit of the remote.
    files: dict[str, File | None]  # The net change on top of the base.
    keeps_commits: bool  # The local commits can stay as they are.
    held: dict[str, dict[str, Any]]
    saved: dict[str, dict[str, Any]]
    replaced: dict[str, str]  # A saved text that the remote version replaces.
    commits: list[tuple[dict[str, File | None], str]]  # The files and message of each one.


def _blob_of(files: dict[str, File], name: str) -> str | None:
    return files.get(name, (None, None))[1]


def _difference(one: dict[str, File], two: dict[str, File]) -> set[str]:
    return {name for name in one.keys() | two.keys() if one.get(name) != two.get(name)}


def _without_state(data: bytes) -> bytes:
    """Return a handoff without the frontmatter lines that a pickup and a close change."""
    head, mark, body = data.replace(b"\r\n", b"\n").partition(b"\n---")
    return _STATE_LINES.sub(b"", head + b"\n") + mark + body


def note(text: str) -> None:
    print(f"note: {records.printable(text)}", file=sys.stderr)


def safe_name(name: str) -> str:
    """Render the name of a file for a message. A name can hold a secret too."""
    return "/".join(
        vaultlib.MASK if vaultlib.screen(part) else part and vaultlib.one_line(part)
        for part in name.split("/"))


def in_shell(name: str, before: str = f"{vaultlib.HANDOFFS_FOLDER}/") -> str:
    """Return a path as one word of a shell command that a person can copy."""
    return shlex.quote(before + safe_name(name))


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime(STAMP_FORMAT)


def _is_old(stamp: str) -> bool:
    try:
        moment = datetime.strptime(stamp, STAMP_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return False  # Not a name that the engine made.
    return datetime.now(timezone.utc) - moment > timedelta(days=KEEP_DAYS)


def _git(
    folder: Path, *arguments: str, data: bytes = b"", index: Path | None = None, moment: int = 0
) -> subprocess.CompletedProcess[bytes]:
    """Run git without a change of its output. It never raises."""
    environment = {
        name: value for name, value in os.environ.items()
        if name not in vaultlib._GIT_LOCATION_VARIABLES
    } | {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"}
    if index is not None:
        environment["GIT_INDEX_FILE"] = str(index)
    if moment:
        environment["GIT_COMMITTER_DATE"] = f"@{moment} +0000"
    command = ["git", "-C", str(folder), *vaultlib.NO_HOOKS, "-c", "core.safecrlf=false",
               "-c", "core.splitIndex=false", "-c", "i18n.logOutputEncoding=UTF-8", *arguments]
    try:
        return subprocess.run(command, input=data, capture_output=True, env=environment)
    except OSError as error:
        return subprocess.CompletedProcess(command, 127, b"", error.__class__.__name__.encode())


def _git_problem(stderr: str, status: int) -> str:
    """Return the main line of a git error, or say which old lock stops Git."""
    lock = re.search(r"Unable to create '([^'\n]+\.lock)'", stderr)
    if lock and os.path.lexists(lock[1]):
        return (
            "another git command works here. When no other git command runs, remove "
            f"{vaultlib.to_posix(lock[1])}")
    return vaultlib.git_message(subprocess.CompletedProcess([], status, "", stderr))


def _need(result: subprocess.CompletedProcess[bytes]) -> bytes:
    if result.returncode:
        raise vaultlib.ToolError(
            _git_problem(result.stderr.decode("utf-8", "replace"), result.returncode),
            vaultlib.EXIT_PUSH_FAILED)
    return result.stdout


def _case_of(error: vaultlib.ToolError) -> str:
    """Return the case of a failed check. Git can fail too, for example on a full disk."""
    cases = {vaultlib.EXIT_SCREEN: "B4", vaultlib.EXIT_PUSH_FAILED: "B7"}
    return cases.get(error.code, "B6")


def _change_git(
    folder: Path, *arguments: str, data: bytes = b"", index: Path | None = None, moment: int = 0
) -> str:
    """Run a git command that writes. Return its output, or raise with the git error."""
    return _need(_git(folder, *arguments, data=data, index=index, moment=moment)).decode().strip()


def _changes(
    folder: Path, *arguments: str, paths: Iterable[str] = ()
) -> list[Change] | None:
    """Read the output of `git log`, or return None when that fails.

    Names stay as Git has them, also with a line break or without valid text.
    """
    result = _git(
        folder, *_WHOLE_LOG, *arguments, "--raw", "-z", "--no-abbrev", "--no-renames",
        "--ignore-submodules=none", "--", *(f":(top,literal){path}" for path in paths))
    if result.returncode:
        return None
    changes = []
    parts = iter(result.stdout.split(b"\0"))
    for part in parts:
        facts = part.lstrip(b"\n")  # `git log` puts a line break between two commits.
        if not facts:
            continue
        found = _RAW_CHANGE_RE.fullmatch(facts)
        name = next(parts, b"")
        if not found or not name:
            return None
        mode, blob = (group.decode() for group in found.groups())
        changes.append(Change(os.fsdecode(name), mode, blob))
    return changes


def _reason(error: Exception) -> str:
    """Return the text of an error without a Python name."""
    if isinstance(error, OSError):
        return f"{error.strerror}: {vaultlib.to_posix(error.filename or 'the vault')}"
    return str(error)


def _write_file(path: Path, data: bytes) -> None:
    """Write a complete file, also when the computer stops right after."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def replace_file(path: Path, data: bytes) -> None:
    """Replace a file of this tool in one step."""
    new = path.with_name(f"{path.name}.new")
    _write_file(new, data)
    os.replace(new, path)


def _digest_of(name: str) -> str:
    return hashlib.sha256(os.fsencode(name)).hexdigest()[:12]


def _give_name(source: Path, target: Path) -> bool:
    """Move a file to a free name. Return False when somebody uses the name."""
    try:
        if sys.platform == "win32":
            os.rename(source, target)  # Windows refuses a name that is in use.
        else:
            os.link(source, target)
            os.unlink(source)
        return True
    except FileExistsError:
        return False
    except OSError:
        pass  # A file system without hard links.
    try:
        with open(target, "xb") as stream:
            stream.write(source.read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        shutil.copymode(source, target)
    except FileExistsError:
        return False
    os.unlink(source)
    return True


def refused(
    settings: vaultlib.HandoffSettings, folder: Path | None = None
) -> list[Problem]:
    """Return the reason why the remote must not be contacted, or an empty list."""
    folder = folder or settings.vault / vaultlib.HANDOFFS_FOLDER
    problem = registry.remote_problem(settings.private_remote, folder)
    if problem is None:
        return []
    return [Problem("B3", f"remote-privacy: {problem}. See private_remote in {settings.place}")]


def fetch(settings: vaultlib.HandoffSettings, folder: Path | None = None) -> str | None:
    """Fetch the branch. Return the reason when the remote gives no answer.

    A remote without the branch is a normal answer.
    """
    branch, place = settings.branch, folder or settings.vault / vaultlib.HANDOFFS_FOLDER
    listed = network(
        settings, "ls-remote", "--heads", "origin", f"refs/heads/{branch}", folder=folder)
    if listed.returncode:
        return _git_problem(listed.stderr, listed.returncode)
    tracking = f"refs/remotes/origin/{branch}"
    if not listed.stdout.strip():
        # Somebody deleted the branch. An old commit of it is no proof that the remote
        # has it, so every commit is checked again before it leaves this computer.
        if _git(place, "rev-parse", "--verify", "--quiet", tracking).returncode == 0:
            _change_git(place, "update-ref", "-d", tracking)
        return None
    result = network(
        settings, "fetch", "--quiet", "--no-tags", "origin",
        f"+refs/heads/{branch}:{tracking}", folder=folder)
    return _git_problem(result.stderr, result.returncode) if result.returncode else None


@contextlib.contextmanager
def nothing_saved() -> Iterator[None]:
    """Every error in this block comes before the local write. Say so."""
    try:
        yield
    except vaultlib.ToolError as error:
        text = str(error).removeprefix("not saved: ")
        raise vaultlib.ToolError(f"not saved: {text}", error.code) from None


@contextlib.contextmanager
def opened(
    settings: vaultlib.HandoffSettings, prepare: Callable[[], object] = lambda: None
) -> Iterator[Engine]:
    """Lock the handoffs of this vault, and finish what an earlier command began.

    `prepare` runs under the lock, before the checkout must exist.
    """
    with contextlib.ExitStack() as stack:
        with nothing_saved():
            try:
                stack.enter_context(vaultlib.handoffs_lock(settings))
                prepare()
                engine = Engine(settings)
            except OSError as error:
                raise vaultlib.ToolError(_reason(error)) from None
        stack.callback(engine.close)
        try:
            yield engine
        except OSError as error:  # A full disk, or a file that nobody may write.
            raise vaultlib.ToolError(_reason(error)) from None


def look(settings: vaultlib.HandoffSettings) -> list[Problem]:
    """Return every problem that stops a publication. No file and no state changes.

    Git can store the text of a waiting record as an unused object, to see what its filters do.
    """
    try:
        return Engine(settings, only_look=True).check()
    except vaultlib.ToolError:
        return refused(settings)


class Engine:
    """The handoffs checkout of one vault, while this command holds its lock.

    It also holds the index lock of Git from the start to the end. So no other Git command
    can commit, stage, or switch the branch in between. When another Git command has that
    lock for a long time, a record is still saved here, and it is published later.

    For one path, the *base* is the text that a command saved, or else the version in
    HEAD. A record *waits* when its saved text is not in HEAD. An *edit of a person* is a
    file or a staged version that differs from the base and from HEAD.
    """

    def __init__(self, settings: vaultlib.HandoffSettings, only_look: bool = False) -> None:
        self.settings = settings
        registry.private_identity(settings.private_remote)  # A wrong value is an error.
        self.folder = vaultlib.require_checkout(settings)
        self.branch = f"refs/heads/{settings.branch}"
        self.tracking = f"refs/remotes/origin/{settings.branch}"
        self.store = vaultlib._common_git_folder(settings.vault) / "loreloom"
        self._trees: dict[str, dict[str, File]] = {}
        self._moved: list[tuple[str, Path, Callable[[Path | None], bool]]] = []
        self._good: set[tuple[str, str]] = set()  # Committed versions that passed the check.
        self._addresses: dict[str, str] = {}  # The tracker address of each blob.
        self._normal: dict[tuple[str, str], tuple[str, bytes]] = {}
        self._has_index = False  # This command holds the index lock of Git.
        self._index_lock: contextlib.AbstractContextManager | None = None
        self._base: tuple[str | None] | None = None  # The last known commit of the remote.
        shown = _git(self.folder, "rev-parse", "--show-object-format").stdout.strip()
        self._null = "0" * (64 if shown == b"sha256" else 40)
        if only_look:
            self._state = self._read_state() or self._new_state()
            return
        self._token = ""
        self._arrived: dict[tuple[str | None, str], list[Change]] = {}
        self._mark: str | None = None  # The last place that this command gave the branch.
        self._busy = ""  # Why this command does not hold the index lock.
        self._release_index(of_any=True)  # An interrupted command can have left it.
        try:
            self._hold_index()
        except (OSError, vaultlib.ToolError) as error:
            self._busy = _reason(error)
            vaultlib.require_checkout(settings)  # It can be another branch now.
        try:
            self._state = self._load()
            self._begin()
            self._remove_old()
        except BaseException:
            self.close()
            raise

    def _hold_index(self) -> None:
        """Take the index lock of Git for the rest of this command."""
        lock = self._locked_index()
        lock.__enter__()
        self._index_lock, self._busy = lock, ""

    def _begin(self) -> None:
        """Freeze the branch when something is not finished, and then look at it.

        With the index lock and a new place of the branch, no commit of a person can end
        during this command. So every step sees the same commits. While another Git has the
        index, this command only saves its own text. It decides and forgets nothing.
        """
        if self.settings.auto_push and any(self._state[part] for part in OPEN_PARTS):
            with contextlib.suppress(OSError, vaultlib.ToolError):  # `publish` names it.
                self._refuse_open_commits()
        self._recover()
        self.refresh()

    def need_index(self) -> None:
        """Take the index now, when another Git had it at the start."""
        if self.busy:
            self._hold_index()
            self._begin()

    # --- State -----------------------------------------------------------------------

    @property
    def busy(self) -> str:
        """Say why this command does not have the index lock, or return ""."""
        return self._busy

    @property
    def held(self) -> dict[str, dict[str, Any]]:
        return self._state["held"]

    @property
    def _saved(self) -> dict[str, dict[str, Any]]:
        return self._state["saved"]

    @staticmethod
    def _new_state() -> dict[str, Any]:
        return {"version": STATE_VERSION, "saved": {}, "held": {}, "write": None, "move": None,
                "times": {}, "stale": {},
                "open": {}, "clock": 0}

    def _read_state(self) -> dict[str, Any] | None:
        """Return the state, a new one without a file, or None when the file is damaged."""
        path = self.store / "state.json"
        try:
            found = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._new_state()
        except (OSError, ValueError):
            return None
        version = found.get("version") if isinstance(found, dict) else None
        if isinstance(version, int) and version != STATE_VERSION:
            raise vaultlib.ToolError(
                f"{vaultlib.to_posix(path)} comes from a newer version of "
                "Loreloom; update this copy")
        return found if self._is_state(found) and self._knows_commits(found["move"]) else None

    def _load(self) -> dict[str, Any]:
        found = self._read_state()
        if found is not None:
            return found
        path = self.store / "state.json"
        damaged = path.with_name(f"state-damaged-{_stamp()}-{secrets.token_hex(2)}.json")
        os.replace(path, damaged)
        state, remote = self._new_state(), self.tree(self.remote())
        state["held"] = {
            name: {"reason": LOST_STATE, "remote": _blob_of(remote, name), "text": None}
            for name in self.changed_files() if records.kind(name) == "record"
        }
        note(
            f"the state file was damaged; it is now {vaultlib.to_posix(damaged)}. "
            f"{len(state['held'])} files that differ from the branch wait for a decision")
        self._store(state)
        return state

    @staticmethod
    def _is_state(found: Any) -> bool:
        """Say if every part of the state has the form that this version writes."""
        text = (str, type(None))

        def has(value: Any, **types: Any) -> bool:
            return isinstance(value, dict) and all(
                key in value and isinstance(value[key], kinds) for key, kinds in types.items())

        def is_saved(value: Any) -> bool:
            return has(value, text=str, blob=str, heads=list, texts=list, made=bool,
                       seen=text) and all(
                isinstance(head, text) for head in value["heads"] + value["texts"]
            ) and all(  # Version 1 had no `place` at first.
                isinstance(commit, text) and re.fullmatch(r"[0-9a-f]*", commit or "")
                for commit in (value["seen"], value.get("place")))

        def is_held(value: Any) -> bool:
            return has(value, reason=str, remote=text, text=text)

        def table(value: Any, check: Callable[[Any], bool]) -> bool:
            return isinstance(value, dict) and all(map(check, value.values()))

        def is_text(value: Any) -> bool:
            return isinstance(value, str)

        def is_write(value: Any) -> bool:
            return has(value, name=str, stamp=str, before=text, file=str, staged=bool) and is_saved(
                value.get("entry"))

        def is_move(value: Any) -> bool:
            return (
                has(value, old=text, new=text, stamp=str, files=bool)
                and table(value.get("held"), is_held) and table(value.get("saved"), is_saved)
                and table(value.get("replaced"), is_text)
                and table(value.get("stale"), lambda blobs: isinstance(blobs, list)))

        return (
            has(found, saved=dict, held=dict, times=dict, stale=dict, open=dict,
                clock=int, write=(dict, type(None)),
                move=(dict, type(None)))
            and table(found["saved"], is_saved) and table(found["held"], is_held)
            and table(found["times"], is_text)
            and table(found["stale"], lambda blobs: isinstance(blobs, list))
            and table(found["open"], lambda blobs: isinstance(blobs, list))
            and (found["write"] is None or is_write(found["write"]))
            and (found["move"] is None or is_move(found["move"]))
        )

    def _knows_commits(self, move: dict[str, Any] | None) -> bool:
        """Say if the commits of a journal are commits of this repository."""
        commits = [move["old"], move["new"]] if move else []
        return all(
            commit is None or re.fullmatch(r"[0-9a-f]+", commit) is not None
            and self._commit(commit) == commit for commit in commits)

    def _store(self, state: dict[str, Any] | None = None) -> None:
        """Replace the state file in one step."""
        path = self.store / "state.json"
        try:
            replace_file(path, json.dumps(state or self._state).encode())
        except OSError as error:
            raise vaultlib.ToolError(
                f"cannot write {vaultlib.to_posix(path)}: {error.strerror}") from None

    def _recover(self) -> None:
        """Finish or drop what an interrupted command left in its journal."""
        self._repair_write()
        for path in self.store.glob("*-index*.lock"):  # Private files of an interrupted Git.
            path.unlink()
        if self._busy:
            return
        self._settle(again=True)  # It has the holds from before the stop, so it comes first.
        for path in self.store.glob("new-*"):  # Only now: a second stop needs the same answer.
            path.unlink(missing_ok=True)
        if self._state["open"]:
            with contextlib.suppress(OSError, vaultlib.ToolError):  # `publish` names it.
                self._protect()
                self._store()
        self._clean_index()

    def _repair_write(self) -> None:
        """Finish or undo a write that stopped. The file has the new text, or the old one."""
        write = self._state["write"]
        if write:
            name, path, new = write["name"], self.folder / write["name"], write["file"].encode()
            is_missing = not os.path.lexists(path)
            was_replaced = bool(self._moved_places(write["stamp"], name))
            is_removed = self._is_removed(write["stamp"], name)
            self._move_part(name, new, write["stamp"], write["before"] is not None)
            if self._bytes(path) == new or is_removed:
                self._keep_entry(name, write["entry"])
            else:
                self._put_back(write["stamp"], name)
            for moved in self._moved_places(write["stamp"], name):
                if self._digest(self._bytes(moved)) != write["before"]:
                    self._name_moved(name, moved)
            self._state["write"] = None
            self._open(name, write["entry"])
            if is_missing and was_replaced and not is_removed and write["staged"]:
                # `git add --all` can have staged a deletion that nobody wants.
                self._state["stale"].setdefault(name, []).append(None)
            self._store()

    def _move_part(self, name: str, new: bytes, stamp: str, had_file: bool) -> None:
        """Move the first part of a version aside, when the copy of it did not end.

        An editor can hold the same file open at this moment, and an editor can have saved
        exactly this part. So the bytes are kept and named, and never deleted.
        """
        for part in self._moved_places(stamp, name, "-part"):
            self._name_moved(name, part)  # An earlier try can have stopped before this.
        path, moved = self.folder / name, self._moved_places(stamp, name)
        data = self._bytes(path)
        old = self._bytes(moved[-1]) if moved else None
        if data in (None, new, old) or not self._is_inside(name) or not (moved or not had_file):
            return
        if any(whole and whole.startswith(data) for whole in (new, old)):
            place = self._moved_place(
                stamp, name, len(self._moved_places(stamp, name, "-part")), "-part")
            place.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.rename(path, place)
            if data:
                self._name_moved(name, place)
            self._moved.append((name, place, lambda moved: self._bytes(moved) == data))

    def refresh(self) -> bool:
        """End each entry that has no meaning any more. Return False when it cannot."""
        if self._busy:
            return False
        head = self.tree(self.head())
        if self.settings.auto_push and any(
                _blob_of(head, name) not in known for name, known in self._state["open"].items()):
            return False  # Only `_protect` decides about this commit, and Git has a problem.
        ended, settled = self._ended()
        if (ended or settled) and self.settings.auto_push:
            # Before anything is forgotten. A commit that started earlier could still bring
            # an old version back, and nobody would know that it is old.
            try:
                self._refuse_open_commits()
            except vaultlib.ToolError:
                return False  # `publish` names it. The next command looks again.
            ended, settled = self._ended()
        for name in ended:
            entry, now = self._saved[name], _blob_of(self.tree(self.head()), name)
            versions = [blob for blob in (entry["blob"], *entry["texts"]) if blob != now]
            if versions:
                self._state["stale"].setdefault(name, []).extend(versions)
            is_missing = not os.path.lexists(self.folder / name)
            if self.settings.auto_push and is_missing and now not in (None, _blob_of(self.tree(self.remote()), name)):
                # The person removed the file, and a commit still has another version of it.
                self._hold_late(name, self.tree(self.remote()))
            else:
                del self._saved[name]
        for name in settled:
            text = self.held.pop(name)["text"]
            if text is not None and self._blob(name, text.encode()) != self.work([name])[name]:
                self._keep_copy(name, text.encode(), "the text that a command wrote for")
        if ended or settled:
            self._store()
        self._clean_index()
        return True

    def _ended(self) -> tuple[list[str], list[str]]:
        """Return the saved texts and the held records that have no meaning any more."""
        head, remote = self.tree(self.head()), self.tree(self.remote())
        ended = []
        for name, entry in self._saved.items():
            now = _blob_of(head, name)
            there = _blob_of(remote, name)
            done = now == entry["blob"] and (not self.settings.auto_push or there == now)
            # `_protect` decides about a commit that could be without this text.
            # After a commit with this text, each other version is a later decision.
            known = [] if self._was_committed(name, entry) else [
                *entry["heads"], *entry["texts"]]
            foreign = name not in self._state["open"] and now not in (entry["blob"], *known)
            # The person removed a new record. A commit can still have an earlier text of it.
            is_own = entry["made"] or not self.settings.auto_push
            gone = (
                not os.path.lexists(self.folder / name) and not any(entry["heads"])
                and now in (None, *entry["texts"], *([] if is_own else [entry["blob"]])))
            if done or foreign or gone:
                ended.append(name)
        # A held record is free when the file here and the branch here both have the
        # version of the remote. A commit that still has another version would undo it.
        source = remote if self.settings.auto_push else head
        work = self.work(self.held)
        staged = self.index() if self.held else {}
        settled = [
            name for name in self.held
            if work[name] == _blob_of(source, name) == _blob_of(head, name)
            # The next commit of a person would publish another version in the index.
            and staged.get(name) == source.get(name)]
        return ended, settled

    def _was_committed(self, name: str, entry: dict[str, Any]) -> bool:
        """Say if a commit got this text after the save. A person can have made it."""
        if not self.settings.auto_push:
            return False
        # An older commit can have the same text, and somebody can have taken it back. That is
        # true for the commits here, and for those of the remote that the text has seen.
        place, seen = entry.get("place", self.remote()), entry["seen"]
        if place is not None and self._commit(place) is None:
            place = self.remote()
        if seen is not None and self._commit(seen) is None:
            seen = None
        return any((change.name, change.blob) == (name, entry["blob"])
                   for change in self._unpushed(place, self.head(), seen))

    def _clean_index(self) -> None:
        """Replace staged versions that no person wants, as soon as the index is free.

        `stale` has them for each record: an earlier text of the tool, or None for a deletion
        that a stopped command caused.
        """
        stale = self._state["stale"]
        if not stale or self._busy:
            return
        if self.settings.auto_push:
            try:
                self._refuse_open_commits()  # An open commit can have the same version.
            except vaultlib.ToolError:
                return  # A problem of Git never stops a save. The next command does it.
        staged, head, remote = self.index(), self.tree(self.head()), self.tree(self.remote())
        for name, versions in stale.items():
            # A commit can already have it, when the index was busy until now.
            if _blob_of(head, name) in versions and head.get(name) != remote.get(name):
                self._hold_late(name, remote)
        if any(_blob_of(staged, name) in versions for name, versions in stale.items()):
            self._update_index(head, head, stale, stale)
        self._state["stale"] = {}
        self._store()

    def _remove_old(self) -> None:
        with contextlib.suppress(OSError):
            for path in (self.store / "moved").iterdir():
                if _is_old(path.name.partition("-")[0]):
                    path.unlink()
        listed = _need(_git(self.folder, "for-each-ref", "--format=%(refname)", BEFORE))
        for ref in listed.decode().split():
            if _is_old(ref.removeprefix(BEFORE).partition("-")[0]):
                _change_git(self.folder, "update-ref", "-d", ref)

    def close(self) -> None:
        """Look one more time at each file that was moved aside, and free the index."""
        try:
            self.finish()
        finally:
            lock, self._index_lock = self._index_lock, None
            if lock:
                lock.__exit__(None, None, None)

    def finish(self) -> None:
        """Name each moved file that another program changed."""
        for name, moved, is_same in self._moved:
            if not is_same(moved):
                self._name_moved(name, moved)
        self._moved = []

    @staticmethod
    def _name_moved(name: str, moved: Path) -> None:
        note(
            f"{safe_name(name)} was saved by another program at the same "
            f"time; those bytes are in {vaultlib.to_posix(moved)} for {KEEP_DAYS} days")

    # --- What Git knows --------------------------------------------------------------

    def _commit(self, name: str) -> str | None:
        shown = _git(self.folder, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        return shown.stdout.decode().strip() or None

    def head(self) -> str | None:
        """Return the commit of the handoffs branch, also when another one is checked out."""
        return self._commit(self.branch)

    def remote(self) -> str | None:
        """Return the last commit of the remote that this command knows.

        Another program can fetch at any moment. A decision and a push must be about the
        version that this command checked, so the answer changes only with an own fetch.
        """
        if self._base is None:
            self._base = (self._commit(self.tracking),)
        return self._base[0]

    def tree(self, commit: str | None) -> dict[str, File]:
        """Return the mode and the blob of each file in a commit."""
        if commit is None:
            return {}
        if commit not in self._trees:
            listed = _need(_git(self.folder, "ls-tree", "-r", "-z", "--full-tree", commit))
            files = {}
            for row in filter(None, listed.split(b"\0")):
                facts, _, name = row.partition(b"\t")
                mode, _type, blob = facts.decode().split(" ")
                files[os.fsdecode(name)] = (mode, blob)
            self._trees[commit] = files
        return self._trees[commit]

    def index(self) -> dict[str, File]:
        """Return the mode and the blob of each staged file."""
        listed = _need(_git(self.folder, "ls-files", "--stage", "-z"))
        files = {}
        for row in filter(None, listed.split(b"\0")):
            facts, _, name = row.partition(b"\t")
            mode, blob, stage = facts.decode().split(" ")
            files[os.fsdecode(name)] = (mode, blob if stage == "0" else "unmerged")
        return files

    def work(self, names: Iterable[str]) -> dict[str, str | None]:
        """Return the blob that each file would have, or None for a file that is gone."""
        found: dict[str, str | None] = {}
        files = []
        for name in names:
            if not os.path.lexists(self.folder / name):
                found[name] = None
            elif not self.is_own_file(name):
                found[name] = "not a file"
            else:
                files.append(name)
        for start in range(0, len(files), _FILES_PER_CALL):
            part = files[start : start + _FILES_PER_CALL]
            shown = _need(_git(self.folder, "hash-object", "--", *part)).decode().split()
            found.update(zip(part, shown, strict=True))
        return found

    def changed_files(self) -> list[str]:
        """Return each file that differs from HEAD, staged or not, and each new file."""
        listed = _need(_git(
            self.folder, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames"))
        return sorted(os.fsdecode(row[3:]) for row in listed.split(b"\0") if row)

    def _blob(self, name: str, data: bytes) -> str:
        """Return the blob of these bytes at this path, after the line end rules of Git."""
        return _need(_git(
            self.folder, "hash-object", f"--path={name}", "--stdin", data=data)).decode().strip()

    # --- One path --------------------------------------------------------------------

    def unpublished(self) -> set[str]:
        """Return each file whose newest version here is not on the remote."""
        there, ours = self.tree(self.remote()), self.tree(self.head())
        common = self.tree(self._common(self.head(), self.remote()))
        return set(self.changed_files()) | set(self._waiting()) | (
            _difference(common, ours) & _difference(there, ours))

    def saved_text(self, name: str) -> str | None:
        """Return the text that a command saved and that is not published yet."""
        entry = self._saved.get(name)
        return entry["text"] if entry else None

    def text(self, name: str, plan: Plan | None = None) -> bytes | None:
        """Return the bytes that a file has, or that it gets when the plan is applied."""
        if plan and self.arrives(name, plan):
            return self._file_bytes(name, self._planned(name, plan))
        return self._bytes(self.folder / name) if self.is_own_file(name) else None

    def own_text(self, name: str, plan: Plan | None = None) -> bytes | None:
        """Return the version of the tool: the base that a change starts from."""
        if plan and self.arrives(name, plan):
            return self._file_bytes(name, self._planned(name, plan))
        saved = self.saved_text(name)
        if saved is not None:
            return saved.encode()
        return self._file_bytes(name, self.tree(self.head()).get(name))

    def names(self, prefix: str, plan: Plan | None = None) -> list[str]:
        """Return each file below a folder, also one that the plan brings, but no link."""
        found = {
            path.relative_to(self.folder).as_posix()
            for path in (self.folder / prefix).glob("*.md")}
        if plan:
            found |= {name for name in self.tree(plan.base) if name.startswith(prefix)}
        return sorted(name for name in found if self.text(name, plan) is not None)

    def _planned(self, name: str, plan: Plan) -> File | None:
        if name in plan.files or plan.keeps_commits:
            return self.tree(plan.old).get(name)
        return self.tree(plan.base).get(name)

    def arrives(self, name: str, plan: Plan) -> bool:
        now, after = self.tree(plan.old).get(name), self._planned(name, plan)
        entry = plan.saved.get(name)
        waits = entry is not None and entry["blob"] not in {file[1] for file in (now, after) if file}
        return now != after and name not in plan.held and not waits

    def has_version(self, name: str, data: bytes | None, plan: Plan | None = None) -> bool:
        """Say if these bytes are the version of the tool, or the one that a plan brings."""
        now = _blob_of(self.tree(self.head()), name)
        if data is None:
            return now is None
        planned = self._planned(name, plan) if plan else None
        return self._blob(name, data) in {
            now, self._own_blob(name), planned[1] if planned else None}

    def _file_bytes(self, name: str, file: File | None) -> bytes | None:
        """Return a committed version with the line ends that Git gives its file."""
        if file is None or file[0] not in REGULAR:
            return None
        return _need(_git(self.folder, "cat-file", "--filters", f"--path={name}", file[1]))

    def versions(self, prefix: str) -> list[tuple[str, bytes]]:
        """Return each version of a record that is saved or committed, here or there.

        A file that a person changed or removed does not hide them.
        """
        found = [
            (name, entry["text"].encode()) for entries in (self._saved, self.held)
            for name, entry in entries.items()
            if name.startswith(prefix) and entry["text"] is not None]
        blobs = {
            (name, blob) for commit in (self.head(), self.remote())
            for name, (_mode, blob) in self.tree(commit).items()
            if name.startswith(prefix) and name.endswith(".md")}
        return found + [(name, self._content(blob)) for name, blob in sorted(blobs)]

    def way_back(self, name: str) -> str:
        """Return the command that gives a missing file its version again."""
        folder, head = vaultlib.HANDOFFS_FOLDER, self.tree(self.head())
        staged, there = _blob_of(self.index(), name), _blob_of(self.tree(self.remote()), name)
        path = in_shell(name, "")
        if staged not in (None, "unmerged"):
            # A staged edit can be the only copy of what a person wrote.
            return f"`git -C {folder} restore {path}`"
        if self.settings.auto_push and (
                name not in head or there and self._own_blob(name) in (None, there)):
            return f"`loreloom sync --keep remote {in_shell(name)}`"
        return f"`git -C {folder} restore --source=HEAD --staged --worktree {path}`"

    def exists(self, name: str) -> bool:
        """Say if this name is in use here or on the remote, as far as it is known."""
        return os.path.lexists(self.folder / name) or any(
            name in self.tree(commit) for commit in (self.head(), self.remote()))

    def _own_blob(self, name: str) -> str | None:
        entry = self._saved.get(name)
        return entry["blob"] if entry else _blob_of(self.tree(self.head()), name)

    def is_waiting(self, name: str) -> bool:
        now = _blob_of(self.tree(self.head()), name)
        return name in self._saved and self._saved[name]["blob"] != now

    def as_blob(self, name: str, data: bytes) -> bytes:
        """Return bytes after the line end rules of Git, as a staged version has them."""
        return self._content(_change_git(
            self.folder, "hash-object", "-w", f"--path={name}", "--stdin", data=data))

    def staged_edit(self, name: str) -> bytes | None:
        """Return the staged version when a person made it. A staged deletion is empty."""
        staged = _blob_of(self.index(), name)
        if staged in (self._own_blob(name), _blob_of(self.tree(self.head()), name),
                      *self._saved.get(name, {}).get("texts", [])):
            return None
        return b"" if staged in (None, "unmerged") else self._content(staged)

    def is_edited(self, name: str) -> bool:
        """Say if a person changed the file or its staged version."""
        known = [self._own_blob(name), _blob_of(self.tree(self.head()), name)]
        staged, texts = _blob_of(self.index(), name), self._saved.get(name, {}).get("texts", [])
        return self.work([name])[name] not in known or staged not in known + texts

    # --- Files ----------------------------------------------------------------------

    @staticmethod
    def _bytes(path: Path) -> bytes | None:
        try:
            return path.read_bytes()
        except OSError:
            return None

    def _is_inside(self, name: str) -> bool:
        """Say if a path stays in the checkout, also when a folder on the way is a link."""
        parts = PurePosixPath(name).parts
        parent = (self.folder / name).parent
        return (
            not PurePosixPath(name).is_absolute()
            and not {part.casefold() for part in parts} & {"..", ".git", "git~1"}
            and "\\" not in name
            and parent.resolve() == self.folder.resolve().joinpath(*parts[:-1])
        )

    def is_own_file(self, name: str) -> bool:
        """Say if a command may read this path: a file of the checkout, and no link.

        A link, also a folder on the way, can lead to another vault. So each reader of a
        record asks this first.
        """
        path = self.folder / name
        return self._is_inside(name) and not path.is_symlink() and path.is_file()

    @staticmethod
    def _digest(data: bytes | None) -> str | None:
        return None if data is None else hashlib.sha256(data).hexdigest()

    def _moved_place(self, stamp: str, name: str, number: int = 0, kind: str = "") -> Path:
        end = f"{kind}{f'-{number}' if number else ''}.md"
        return self.store / "moved" / f"{stamp}-{_digest_of(name)}{end}"

    def _moved_places(self, stamp: str, name: str, kind: str = "") -> list[Path]:
        """Return each file that one operation moved aside, the oldest first."""
        found: list[Path] = []
        while os.path.lexists(place := self._moved_place(stamp, name, len(found), kind)):
            found.append(place)
        return found

    def _put_back(self, stamp: str, name: str) -> None:
        """Undo an interrupted replacement: give the last moved file its name again."""
        moved, path = self._moved_places(stamp, name), self.folder / name
        if (moved and self._is_inside(name) and not os.path.lexists(path)
                and not self._has_file_above(name)):
            path.parent.mkdir(parents=True, exist_ok=True)  # A deletion can have removed it.
            _give_name(moved[-1], path)

    def _keep_copy(self, name: str, data: bytes, what: str) -> None:
        """Keep bytes that leave the checkout for some days, and say where."""
        place = self._moved_place(f"{_stamp()}-{secrets.token_hex(4)}", name)
        _write_file(place, data)
        note(f"{what} {safe_name(name)} is in {vaultlib.to_posix(place)} "
             f"for {KEEP_DAYS} days")

    def _replace(
        self, name: str, new: bytes | None, is_same: Callable[[Path | None], bool], stamp: str
    ) -> bool:
        """Put new bytes in a file, or remove it, when it still is what the caller read.

        The present file is moved aside first. So this takes every save up to that
        moment, and no save of another program is ever written over.
        """
        if not self._is_inside(name):
            return False
        path = self.folder / name
        # An earlier try can have moved another version aside. It is never written over.
        moved = self._moved_place(stamp, name, len(self._moved_places(stamp, name)))
        if path.is_dir() and not path.is_symlink() or self._has_file_above(name):
            return False
        # After a stop, an old name of this kind can be a second name of the file itself.
        fresh = self.store / f"new-{_digest_of(name)}-{secrets.token_hex(8)}"
        moved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        sign = self._moved_place(stamp, name, kind="-new")  # It says that the file was new.
        try:
            if new is not None:
                _write_file(fresh, new)
            try:
                os.rename(path, moved)
                present: Path | None = moved
            except FileNotFoundError:
                present = None
            if not is_same(present):
                if present and not _give_name(moved, path):
                    note(f"another version of {safe_name(name)} is in "
                         f"{vaultlib.to_posix(moved)}")
                return False
            if present:
                self._moved.append((name, moved, is_same))
            if new is None:
                self._remove_empty_folders(path.parent)
                return True
            if not present:
                _write_file(sign, b"")
            if present:
                with contextlib.suppress(OSError):
                    shutil.copymode(moved, fresh)
            path.parent.mkdir(parents=True, exist_ok=True)
            return _give_name(fresh, path)
        except OSError as error:
            with contextlib.suppress(OSError):
                if moved.exists():
                    _give_name(moved, path)
            raise vaultlib.ToolError(
                f"cannot write {vaultlib.to_posix(path)}: {error.strerror}") from None
        finally:
            # After Ctrl-C or a full disk, the file can be missing. Then the new text stays:
            # it says that no person removed the file.
            if new is None or os.path.lexists(path) or not (
                    os.path.lexists(moved) or os.path.lexists(sign)):
                with contextlib.suppress(OSError):
                    # Also those of an earlier stop, so that a second one is judged alone.
                    for old in self.store.glob(f"new-{_digest_of(name)}-*"):
                        old.unlink()

    def _has_file_above(self, name: str) -> bool:
        """Say if a file has the name of a folder that this path needs."""
        above = [self.folder / parent for parent in PurePosixPath(name).parents]
        return any(os.path.lexists(folder) and not folder.is_dir() for folder in above)

    def _remove_empty_folders(self, folder: Path) -> None:
        with contextlib.suppress(OSError):
            while folder.parent != self.folder and folder != self.folder:
                folder.rmdir()
                folder = folder.parent

    def _entry(self, name: str, text: str, place: str | None = "") -> dict[str, Any]:
        """Describe a saved text. It already contains the versions in the two lists.

        `heads` are versions of the branch, and `texts` are earlier texts that waited.
        `place` is where the branch was when the caller read the record. `made` says that this
        tool made a commit with the text. `seen` is the last commit of the remote whose
        version the text has. Only the changes after it are news for the text. `place` in the
        entry says which commits came after the save.
        """
        place = self.head() if place == "" else place
        last = self._saved.get(name) or {
            "heads": [], "texts": [], "seen": self._common(place, self.remote())}
        blob, head = self._blob(name, text.encode()), _blob_of(self.tree(place), name)
        texts = [*last["texts"], *([last["blob"]] if "blob" in last else [])]
        return {
            "text": text, "blob": blob, "heads": list(dict.fromkeys([*last["heads"], head])),
            "texts": [text for text in dict.fromkeys(texts) if text != blob], "made": False,
            "seen": last["seen"], "place": place}

    def adopt(self, name: str, text: str) -> None:
        """Record the text of a file that the caller wrote itself."""
        if name not in self.held:
            self._keep_entry(name, self._entry(name, text))
            self._store()

    def _protect(self) -> str | None:
        """Refuse each open commit that does not have a text in `open`.

        Return the place of the branch before. A commit that ended a moment ago can also be
        without that text. `git commit -a` can even have seen a missing file, and deletes the
        record then. A person decides about it. When Git has a problem, the next command
        does this, and until then, nothing is published.
        """
        if not self.settings.auto_push:
            self._state["open"] = {}
            return self.head()
        place = self._refuse_open_commits()
        for name, known in self._state["open"].items():
            if _blob_of(self.tree(place), name) not in known:
                self._hold_late(name, self.tree(self.remote()))
        self._state["open"] = {}
        return place

    def _secure(self) -> None:
        """Finish what a problem of Git stopped, or raise. Nothing leaves here before.

        No commit of a person may end between here and the commit of the tool. One that
        ended after a check is checked again before the push.
        """
        if self.settings.auto_push and any(self._state[part] for part in OPEN_PARTS):
            self._protect()
            self._store()
            self.refresh()

    def freeze(self, place: str | None) -> bool:
        """Refuse every commit that is open now. Return False when Git cannot do that.

        Then an open commit can still end, and the caller must look at the branch again.
        """
        if self.settings.auto_push:
            with contextlib.suppress(OSError, vaultlib.ToolError):  # `publish` names it.
                self._refuse_open_commits(place)
                return True
        return False

    def _open(self, name: str, entry: dict[str, Any]) -> None:
        """Remember which versions a commit may have without a question to a person."""
        known = self._state["open"].get(name, [*entry["heads"], *entry["texts"]])
        self._state["open"][name] = [*known, entry["blob"]]

    def _keep_entry(self, name: str, entry: dict[str, Any]) -> None:
        """Remember a saved text, also for the end of a move that waits for Git."""
        self._saved[name] = entry
        if self._state["move"]:
            self._state["move"]["saved"][name] = entry

    def save(
        self, name: str, text: str, expected: bytes | None, own: str | None = None,
        plan: Plan | None = None, place: str | None = "",
    ) -> bool:
        """Write one record on this computer. Return False when the file has other bytes.

        `expected` is what the file holds, or None for a new file. `own` is the text to
        publish when the file also has an edit of a person. A plan is applied after the
        write, so a refused record leaves the whole checkout as it was. `place` is where the
        branch was when the caller read the record.
        """
        try:
            self._repair_write()  # An earlier write of this command can have failed.
        except OSError as error:
            raise vaultlib.ToolError(_reason(error)) from None
        entry = self._entry(name, text if own is None else own, place)
        if plan:
            planned = (self._planned(name, plan) or (None, None))[1]
            if planned not in entry["heads"]:
                entry["heads"].append(planned)  # The text already contains this version.
            entry["seen"] = plan.base
        stamp = f"{_stamp()}-{secrets.token_hex(4)}"
        self._state["write"] = {
            "name": name, "stamp": stamp, "before": self._digest(expected), "file": text,
            "entry": entry, "staged": name in self.index()}
        self._store()

        def is_same(path: Path | None) -> bool:
            if path is None or expected is None:
                return path is None and expected is None
            return self._bytes(path) == expected

        done = self._replace(name, text.encode(), is_same, stamp)
        if done:
            self._keep_entry(name, entry)
            self._open(name, entry)
            held, first, plan = set(self.held), plan, None
            with contextlib.suppress(OSError, vaultlib.ToolError):  # It is saved anyway.
                # An old plan would end a new hold. The next command makes a new one.
                if self._protect() == (first and first.old) and held == set(self.held) and first:
                    plan = replace(first, old=self.head())
        self._state["write"] = None
        try:
            self._store()
            if done and plan:
                self.apply(replace(plan, saved=plan.saved | {name: entry}))
        except (OSError, vaultlib.ToolError) as error:
            if not done:
                raise
            note(_reason(error))  # The file and its journal are there: the record is saved.
        return done

    def save_card(self, name: str, text: str, present: bytes) -> bool:
        """Save a file that a person edited as a text of the tool. Only sync does this.

        The same staged version ends here, or the next commit would leave the record out.
        """
        staged = self.staged_edit(name)
        done = self.save(name, text, expected=present, place=self.head())
        if done and staged is not None:
            file = self.tree(self.head()).get(name)
            if staged == self.as_blob(name, present):
                self._change_index(lambda _staged: {name: file})
            else:
                self._reset_index(name, file)
        return done

    # --- Changes on the remote --------------------------------------------------------

    def fetch(self) -> str | None:
        """Fetch the branch. Return the reason when the remote gives no answer."""
        problem = fetch(self.settings)
        self._base = None
        if problem is None:
            self._state["times"]["fetch"] = _stamp()
            self._store_times()
        return problem

    def _store_times(self) -> None:
        """Write the times. They are only information, so an error stops nothing."""
        try:
            self._store()
        except vaultlib.ToolError as error:
            note(str(error))

    def _common(self, one: str | None, two: str | None) -> str | None:
        if one is None or two is None:
            return None
        return _git(self.folder, "merge-base", one, two).stdout.decode().strip() or None

    def _content(self, blob: str) -> bytes:
        return _need(_git(self.folder, "cat-file", "blob", blob))

    def _committed(self, files: dict[str, File], name: str) -> bytes | None:
        return self._content(files[name][1]) if name in files else None

    @staticmethod
    def _is_state_only(name: str, *versions: bytes | None) -> bool:
        """Say if these versions of a run handoff differ only in who works on it."""
        if not name.startswith("bots/") or None in versions:
            return False
        return len({_without_state(version) for version in versions if version}) == 1

    @staticmethod
    def _run_of(name: str, data: bytes | None) -> tuple[str, str] | None:
        """Return the folder and the run ID of a run handoff."""
        metadata = records.read(data)[0] if data and name.startswith("bots/") else None
        if not metadata or "run_id" not in metadata:
            return None
        return name.rpartition("/")[0], str(metadata["run_id"])

    @staticmethod
    def _blocked(names: Iterable[str], others: Iterable[str]) -> set[str]:
        """Return each name that needs a folder where another name is a file, or back."""
        others = set(others)
        folders = {
            parent.as_posix() for other in others for parent in PurePosixPath(other).parents}
        return {
            name for name in names
            if name in folders
            or any(parent.as_posix() in others for parent in PurePosixPath(name).parents)}

    def plan(
        self, drop: Iterable[str] = (), free: Iterable[str] = (),
        texts: dict[str, str] | None = None, is_last: bool = False,
    ) -> Plan:
        """Compare the branch here, the branch on the remote, and the files, in memory.

        `drop` names records whose version here must not be published. `free` names held
        records whose version is now a commit that the person chose. `texts` has the chosen
        texts of the tool. They go on top of the version of the remote. `is_last` is the plan
        directly before a push: only what is in a commit now is pushed.
        """
        old, base = self.head(), self.remote()
        common = self._common(old, base)
        first, ours, theirs = self.tree(common), self.tree(old), self.tree(base)
        # The remote can also have changed a record and gone back. Then the end is the same,
        # but it is still a decision of somebody.
        incoming = _difference(first, theirs) | {
            change.name for change in self._remote_changes(common, base)}
        held, saved = copy.deepcopy(self.held), copy.deepcopy(self._saved)
        drop, replaced = set(drop), {}
        for name in drop:
            held.pop(name, None)
            saved.pop(name, None)
        for name in free:
            held.pop(name, None)
        for name, text in (texts or {}).items():
            held.pop(name, None)
            saved[name] = {
                "text": text, "blob": self._blob(name, text.encode()), "texts": [], "made": False,
                "seen": base, "place": base,
                "heads": [_blob_of(theirs, name)]}

        def hold(name: str, reason: str = CONFLICT) -> None:
            entry = saved.pop(name, None)
            files.pop(name, None)
            held[name] = {
                "reason": reason, "remote": _blob_of(theirs, name),
                "text": entry["text"] if entry else None,
            }

        # Each saved text is compared with the changes that came after its own version.
        complete = {name for name, entry in saved.items() if self._contains(name, entry, base)}
        # A path that goes from A to B and back to A has no net change.
        files: dict[str, File | None] = {}
        changed = _difference(first, ours) | set(free)
        for name in changed - drop - held.keys() - (texts or {}).keys():
            if ours.get(name) == theirs.get(name):
                continue
            is_own = name in saved and saved[name]["blob"] == _blob_of(ours, name)
            if name in free or (name in complete if is_own else name not in incoming):
                files[name] = ours.get(name)
            elif not self._is_state_only(name, *(
                self._committed(side, name) for side in (first, ours, theirs))
            ):
                hold(name)

        # `git add --all` stages a deletion while a stopped command has the file moved aside.
        # Who really deletes a record deletes the file too.
        for name in [name for name, file in files.items() if file is None]:
            if os.path.lexists(self.folder / name):
                hold(name, STILL_HERE)

        for name in held:
            held[name]["remote"] = _blob_of(theirs, name)  # A decision is about this one.

        # A record that waits, or an edit of a person, where the remote changed the file.
        arriving = {name for name in incoming if ours.get(name) != theirs.get(name)}
        arriving = arriving - files.keys() | (saved.keys() - complete)
        index, work = self.index(), self.work(arriving)
        gone = {name for name in arriving if name not in theirs}
        blocked = self._blocked(arriving - gone, index.keys() - gone) | {
            name for name in arriving - gone if self._has_file_above(name)
            and not {parent.as_posix() for parent in PurePosixPath(name).parents} & gone}
        for name in arriving - drop - set(free) - (texts or {}).keys():
            if name in held:
                continue
            now, there = _blob_of(ours, name), _blob_of(theirs, name)
            own = saved[name]["blob"] if name in saved else now
            known = {now, there, own}
            if ours.get(name, REGULAR)[0] not in REGULAR:
                known.add(None)  # The engine makes no link, so there is no file.
            staged = known | set(saved[name]["texts"] if name in saved else ())
            if (
                work[name] not in known or _blob_of(index, name) not in staged
                or name in blocked
            ):
                hold(name)
            elif own not in (now, there) and name not in complete:
                if self._is_state_only(
                    name, self._committed(first, name), saved[name]["text"].encode(),
                    self._committed(theirs, name),
                ):
                    replaced[name] = own
                    del saved[name]
                else:
                    hold(name)
            elif own in (now, there):
                saved.pop(name, None)  # It is in a commit, and the remote has a newer one.

        # One tracker address belongs to one item. The item that has it on the remote stays.
        items = {name: self._committed(ours, name) for name, file in files.items()
                 if file and records.is_item(name)}
        items |= {name: entry["text"].encode() for name, entry in saved.items()
                  if records.is_item(name)}
        gone_items = {name for name, file in files.items() if file is None}
        stays = saved.keys() - files.keys() if is_last else set()
        for name, other in self._duplicates(items, theirs, gone_items, stays).items():
            hold(name, f"{DUPLICATE}{other}")

        # The same run ended on two computers, under two names.
        ended = {
            self._run_of(name, self._committed(theirs, name))
            for name in incoming if name in theirs and name not in first} - {None}
        if ended:
            new = {name: self._committed(ours, name) for name, file in files.items() if file}
            new |= {name: entry["text"].encode() for name, entry in saved.items()}
            for name, data in new.items():
                if name not in theirs and self._run_of(name, data) in ended:
                    files.pop(name, None)
                    hold(name, SAME_RUN)

        # Commits stay as they are only when each one adds exactly what is published.
        # Another version of a record in the history would leave the computer too.
        changes = self._unpushed(base, old)
        only_net = len(changes) == len(files) and files == {
            change.name: None if change.mode == "000000" else (change.mode, change.blob)
            for change in changes}
        # The empty commits of this tool stay here. Every other one is made again without them.
        commits, has_marks = [(files, "Publish records that waited")] if files else [], False
        if only_net and files:
            made = self._commits(base, old)
            kept = [commit for commit in made if commit[0] or not commit[1].startswith(MARK)]
            has_marks = kept != made
            commits = kept if has_marks else commits
        return Plan(
            old=old, base=base, files=files, held=held, saved=saved, replaced=replaced,
            commits=commits,
            keeps_commits=old is not None and common == base and only_net and not has_marks,
        )

    def _duplicates(
        self, items: dict[str, bytes | None], theirs: dict[str, File], gone: set[str],
        stays: Collection[str],
    ) -> dict[str, str]:
        """Return each new or changed item with the address of another item, and that item.

        The items in `stays` are not published now, so they also keep their address on the
        remote.
        """
        mine = {name: records.tracker_of(data or b"") for name, data in items.items()}
        if not any(mine.values()):
            return {}
        there = self._trackers(theirs)
        after = {name: address for name, address in there.items() if name not in gone} | mine
        pairs = [*after.items(), *((name, there[name]) for name in stays if name in there)]
        found = {}
        for name, address in mine.items():
            others = [other for other, one in pairs if one == address and other != name]
            if address and others and there.get(name) != address:
                found[name] = min(others)
        return found

    def _trackers(self, files: dict[str, File]) -> dict[str, str]:
        """Return the tracker address of each work item in a commit, or ""."""
        blobs = {name: file[1] for name, file in files.items()
                 if records.is_item(name) and file[0] in REGULAR}
        missing = sorted(set(blobs.values()) - self._addresses.keys())
        if missing:
            # One call for all: a vault can have a thousand items.
            data = _need(_git(self.folder, "cat-file", "--batch",
                              data="".join(f"{blob}\n" for blob in missing).encode()))
            for blob in missing:
                head, _, data = data.partition(b"\n")
                size = int(head.rsplit(b" ", 1)[1])
                self._addresses[blob] = records.tracker_of(data[:size])
                data = data[size + 1:]
        return {name: self._addresses[blob] for name, blob in blobs.items()}

    def tracker_on_remote(self, name: str) -> str:
        """Return the address that an item has on the remote, or ""."""
        return self._trackers(self.tree(self.remote())).get(name, "")

    def _contains(self, name: str, entry: dict[str, Any], base: str | None) -> bool:
        """Say if a saved text is newer than each change of its record on the remote.

        An earlier text of this tool can arrive there late, after the client gave up. When
        something else came in between, or an older text came back, somebody decided that.
        """
        there, seen = _blob_of(self.tree(base), name), entry["seen"]
        if base is None:
            return True
        if seen is not None and self._commit(seen) is None:
            seen = None  # Git removed it, after a push with force. So everything is new.
        versions = [change.blob for change in self._remote_changes(seen, base)
                    if change.name == name]
        if not versions:
            return there == _blob_of(self.tree(seen), name)
        own = [*entry["texts"], entry["blob"]]
        if not {there, *versions} <= set(own):
            return False
        places = [own.index(version) for version in [*versions, there]]
        return places == sorted(places) and not self._had(name, seen, versions)

    def _had(self, name: str, commit: str | None, versions: Iterable[str]) -> bool:
        """Say if the history of a commit has one of these versions of a record.

        Then the version did not arrive late: somebody went back to it.
        """
        if commit is None:
            return False
        changes = _changes(
            self.folder, "log", "-m", "--full-history", "--format=", commit, paths=[name])
        if changes is None:
            raise vaultlib.ToolError(
                f"git cannot list the changes in {vaultlib.to_posix(self.folder)}",
                vaultlib.EXIT_PUSH_FAILED)
        return bool({change.blob for change in changes} & set(versions))

    def _remote_changes(self, since: str | None, base: str | None) -> list[Change]:
        """Return each change that came to the remote after a commit, the oldest first.

        A merge is not listed: it has differences, but the commits in it made the changes.
        """
        if base is None or since == base:
            return []
        if (since, base) not in self._arrived:
            changes = _changes(
                self.folder, "log", "--reverse", "--topo-order", "--no-merges", "--format=",
                f"{since}..{base}" if since else base)
            if changes is None:
                raise vaultlib.ToolError(
                    f"git cannot list the changes in {vaultlib.to_posix(self.folder)}",
                    vaultlib.EXIT_PUSH_FAILED)
            self._arrived[since, base] = changes
        return self._arrived[since, base]

    def _commits(
        self, base: str | None, head: str | None
    ) -> list[tuple[dict[str, File | None], str]]:
        """Return each commit that the remote does not have, oldest first."""
        listed = _need(_git(
            self.folder, "rev-list", "--reverse", f"{base}..{head}" if base else head or "HEAD"))
        found = []
        for commit in listed.decode().split():
            message = _need(_git(
                self.folder, "log", "-1", "--no-show-signature", "--format=%B", commit))
            changes = _changes(self.folder, "log", "-1", "-m", "--format=", commit)
            if changes is None:
                raise vaultlib.ToolError(
                    f"git cannot read the commit {commit[:12]}", vaultlib.EXIT_PUSH_FAILED)
            files = {change.name: None if change.mode == "000000" else (change.mode, change.blob)
                     for change in changes}
            found.append((files, message.decode("utf-8", "replace").strip()))
        return found

    def _unpushed(
        self, base: str | None, old: str | None, seen: str | None = None
    ) -> list[Change]:
        """Return each change in each commit that `base` and `seen` do not have."""
        if old is None:
            return []
        changes = _changes(
            self.folder, "log", "-m", "--format=", old,
            *(f"^{commit}" for commit in (base, seen) if commit))
        if changes is None:
            raise vaultlib.ToolError(
                f"git cannot list the changes in {vaultlib.to_posix(self.folder)}",
                vaultlib.EXIT_PUSH_SCOPE)
        return changes

    def apply(self, plan: Plan) -> str | None:
        """Move the branch and the files to the planned state. Return the new commit."""
        if self.head() != plan.old:
            raise vaultlib.ToolError(
                "a commit was made during this command; try again", vaultlib.EXIT_PUSH_FAILED)
        new = plan.old
        if not plan.keeps_commits:
            new = plan.base
            for files, message in plan.commits:
                new = self._make_commit(new, files, message)
            if new != plan.old and self._was_here(new, plan.old):
                new = self._make_mark(new)  # The branch never goes back to an earlier place.
        if new == plan.old and not plan.replaced:
            if (plan.held, plan.saved) != (self.held, self._saved):
                self._state["held"], self._state["saved"] = plan.held, plan.saved
                self._store()
            return new
        if plan.old and self._common(plan.old, new) != plan.old:
            _change_git(
                self.folder, "update-ref", f"{BEFORE}{_stamp()}-{plan.old[:12]}", plan.old)
        self._move(plan.old, new, plan.held, plan.saved, plan.replaced)
        self.refresh()
        return new

    def _make_commit(
        self, parent: str | None, files: dict[str, File | None], message: str
    ) -> str:
        """Build a commit with a private index. It changes nothing else.

        Its time is always later than now and than the time of the last one. So it never has
        the ID of an earlier commit of this tool or of a person.
        """
        self._state["clock"] = max(int(time.time()), self._state["clock"]) + 1
        index = self.store / "commit-index"
        index.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        index.unlink(missing_ok=True)
        if parent:
            _change_git(self.folder, "read-tree", parent, index=index)
        self._put_in_index(index, files)
        tree = _change_git(self.folder, "write-tree", index=index)
        return _change_git(
            self.folder, "commit-tree", tree, *(("-p", parent) if parent else ()), "-m", message,
            moment=self._state["clock"])

    def _was_here(self, new: str | None, old: str | None) -> bool:
        """Say if the branch was at this place before. Git keeps a list of its places.

        A push can arrive after the client gave up. Then the remote has a commit that was
        an earlier place here.
        """
        return old is not None and (
            new in self._places() or self._common(new, old) == new or bool(_need(_git(
                self.folder, "for-each-ref", "--count=1", f"--contains={new}", BEFORE))))

    def _places(self) -> set[str]:
        """Return the places of the branch that Git remembers."""
        if self.head() is None:
            return set()
        return set(_need(_git(
            self.folder, "log", "-g", f"--format=%H", self.branch, "--")).decode().split())

    def _make_mark(self, parent: str | None) -> str:
        """Make an empty commit. It is never the same commit as an earlier one.

        It takes the place of an empty commit that is there. So there is never more than one.
        """
        if parent:
            shown = _need(_git(
                self.folder, "log", "-1", "--no-show-signature", "--format=%P%n%s", parent))
            above, _, subject = shown.decode("utf-8", "replace").partition("\n")
            if subject.startswith(MARK) and self.tree(parent) == self.tree(above or None):
                parent = above or None
        tree = f"{parent}^{{tree}}" if parent else _change_git(self.folder, "mktree")
        return _change_git(
            self.folder, "commit-tree", tree, *(("-p", parent) if parent else ()),
            "-m", f"{MARK} ({secrets.token_hex(4)})")

    def _refuse_open_commits(self, head: str | None = "") -> str | None:
        """Move the branch by an empty commit. Return the place where it was.

        `git commit` reads the files or the index, and then it can wait for an editor for a
        long time. At the end, it would undo what arrived in between. But Git refuses the
        commit when the branch is not where it was at the start. So this comes before the
        first change of a file, and the branch never goes back to an earlier place. With
        `head`, it is an error when the branch is at another place now.
        """
        while True:  # A commit can end at any moment.
            now = self.head() if head == "" else head
            if self._has_index and now and now == self._mark == self.head():
                return now  # Nobody could start a commit since this command did it.
            moved = _git(
                self.folder, "update-ref", "--create-reflog", "-m", "loreloom", self.branch,
                self._make_mark(now), now or self._null)
            if not moved.returncode:
                self._mark = self.head() if self._has_index else None
                return now
            if self.head() == now:
                _need(moved)
            if head != "":
                raise vaultlib.ToolError("a commit was made during this command; try again")

    def _put_in_index(self, index: Path, files: dict[str, File | None]) -> None:
        rows = b"".join(
            f"{mode} {blob}\t".encode() + os.fsencode(name) + b"\0"
            for name, (mode, blob) in (
                (name, file or ("0", self._null)) for name, file in sorted(files.items())))
        _change_git(
            self.folder, "update-index", "-z", "--replace", "--index-info", data=rows, index=index)

    def _move(
        self, old: str | None, new: str, held: dict[str, Any], saved: dict[str, Any],
        replaced: dict[str, str], files: bool = True,
    ) -> None:
        """Move the branch, the files, and the index.

        This holds the index lock of Git from the start. So no other Git command can
        commit in between, and a busy index stops the move before anything changed. The
        journal lets the next command finish an interrupted move.
        """
        self._finish_move()
        with self._locked_index():
            stale = {
                name: [entry["blob"], *entry["texts"]] for name, entry in self._saved.items()}
            self._state["move"] = {
                "old": old, "new": new, "stamp": f"{_stamp()}-{secrets.token_hex(4)}",
                "held": held, "saved": saved, "replaced": replaced, "files": files,
                "stale": stale,
            }
            self._store()
            try:
                _change_git(
                    self.folder, "update-ref", "--create-reflog", "-m", "loreloom", self.branch, new,
                    old or self._null)
            except vaultlib.ToolError:
                self._state["move"] = None
                self._store()
                raise
            self._mark = new  # Every commit that started before this is refused.
            self._settle()

    def _finish_move(self) -> None:
        """Finish a move that failed after the branch moved, before anything else."""
        self.need_index()
        if self._state["move"]:
            self._settle(again=True)
            self.refresh()

    def _settle(self, again: bool = False) -> None:
        """Finish or drop the move in the journal. `again`: an earlier try began it."""
        move = self._state["move"]
        if not move:
            return
        try:
            self._do_settle(move, again)
        except OSError as error:
            raise vaultlib.ToolError(
                f"cannot write in {vaultlib.to_posix(self.folder)}: {error.strerror}",
                vaultlib.EXIT_PUSH_FAILED) from None

    def _do_settle(self, move: dict[str, Any], again: bool) -> None:
        head, new = self.head(), move["new"]
        # A stop can come before the move. After the move, a person can also amend the new
        # commit or go back to the old place.
        if self._common(new, head) == new or new in self._places():
            if again:
                head = self._refuse_open_commits()
            before, after, now = self.tree(move["old"]), self.tree(new), self.tree(head)
            names = _difference(before, after) | move["replaced"].keys()
            self._state["held"], self._state["saved"] = move["held"], move["saved"]
            late = set()  # Without files, the saved texts say what still waits.
            if move["files"]:
                for name in names & before.keys():
                    if (again and not os.path.lexists(self.folder / name)
                            and self._moved_places(move["stamp"], name)
                            and not self._is_removed(move["stamp"], name)):
                        # The stop took the file away, and `git add --all` can have staged it.
                        move["stale"].setdefault(name, []).append(None)
                late = set(self._put_files(move, before, after, again))
                # A commit of a person in between can contain the old files. It would undo
                # the change on the remote. The hold ends by itself when the file is right.
                late |= {name for name in names if now.get(name) != after.get(name)}
            self._update_index(before, after, names, move["stale"])
            for name in late:
                self._hold_late(name, after)
        self._state["move"] = None
        self._store()

    def _hold_late(self, name: str, theirs: dict[str, File]) -> None:
        """Hold a record that a person changed while it got a new version."""
        entry = self._saved.pop(name, None)
        self.held.setdefault(name, {
            "reason": CONFLICT, "remote": _blob_of(theirs, name),
            "text": entry["text"] if entry else None,
        })

    def _put_files(
        self, move: dict[str, Any], before: dict[str, File], after: dict[str, File],
        again: bool,
    ) -> list[str]:
        """Give each file its new version. Return each one that a person changed."""
        late = []
        # A saved text can give way to a version that the branch already has.
        names = _difference(before, after) | move["replaced"].keys()
        names -= self.held.keys()
        work = self.work(names)
        # A file can take the name of a folder, so deletions come first.
        for name in sorted(names, key=lambda name: (name in after, name)):
            mode, blob = after.get(name, (None, None))
            if mode not in REGULAR:
                blob = None  # A link could lead out of the checkout. The engine makes none.
            is_same = self._matcher(move, before, name)
            if again:
                if blob is not None and self._is_removed(move["stamp"], name):
                    continue  # It had its new version, and then a person removed it.
                self._repair_file(move, before, after, name)
                work |= self.work([name])
            if work[name] == blob or self.is_waiting(name):
                continue  # A text that waits already contains this version.
            new = self._file_bytes(name, after.get(name))
            if not self._replace(name, new, is_same, move["stamp"]):
                late.append(name)
        return late

    def _is_removed(self, stamp: str, name: str) -> bool:
        """Say if a file had its new text, and a person removed it after the stop.

        The new text is in the store only until the file has it. So when it is there, the
        file is missing because of the stop. An earlier repair can also have moved the first
        part of a file aside.
        """
        return (not os.path.lexists(self.folder / name)
                and bool(self._moved_places(stamp, name)
                         or self._moved_places(stamp, name, "-new"))
                and not self._moved_places(stamp, name, "-part")
                and not any(self.store.glob(f"new-{_digest_of(name)}-*")))

    def _repair_file(
        self, move: dict[str, Any], before: dict[str, File], after: dict[str, File], name: str
    ) -> None:
        """Undo an interrupted replacement, and name each save that was moved aside."""
        new, stamp = self._file_bytes(name, after.get(name)), move["stamp"]
        if new is not None:
            self._move_part(name, new, stamp, before.get(name, ("",))[0] in REGULAR)
        self._put_back(stamp, name)
        is_same = self._matcher(move, before, name)
        for moved in self._moved_places(stamp, name):
            if not is_same(moved):
                self._name_moved(name, moved)

    def _matcher(
        self, move: dict[str, Any], before: dict[str, File], name: str
    ) -> Callable[[Path | None], bool]:
        """Return a check that a file still has a version that this move may replace."""
        known = {_blob_of(before, name), move["replaced"].get(name)} - {None}
        had_file = before.get(name, ("",))[0] in REGULAR

        def is_same(path: Path | None) -> bool:
            if path is None:
                return not had_file
            return not path.is_symlink() and self._has_blob(path, name, known)

        return is_same

    def _has_blob(self, path: Path, name: str, blobs: set[str]) -> bool:
        data = self._bytes(path)
        if data is None:
            return False
        for blob in blobs:  # Most files need no question to Git.
            kind = "sha1" if len(blob) == 40 else "sha256"
            if hashlib.new(kind, b"blob %d\0" % len(data) + data).hexdigest() == blob:
                return True
        return self._blob(name, data) in blobs

    # --- The index of the checkout ------------------------------------------------------

    def _index_paths(self) -> tuple[Path, Path, Path]:
        index = vaultlib.git_path(self.folder, "index")
        return index, index.with_name("index.lock"), self.store / "index-lock"

    def _release_index(self, of_any: bool = False) -> None:
        """Remove the lock that this command made, or with `of_any` an interrupted one.

        A lock that another Git holds is never removed. An error here changes no result:
        the mark stays, so the next command removes the lock.
        """
        _index, lock, mark = self._index_paths()
        try:
            if not mark.exists() or not of_any and mark.read_text() != self._token:
                return
            if os.path.lexists(lock) and self._is_own_lock(lock, mark):
                os.unlink(lock)
            os.unlink(mark)
        except OSError as error:
            note(f"cannot remove the index lock: {_reason(error)}")

    @staticmethod
    def _is_own_lock(lock: Path, mark: Path) -> bool:
        """Say if the lock is a second name of the mark, or has the text of the mark."""
        if os.path.lexists(lock) and lock.is_symlink():
            return os.readlink(lock).encode() == mark.read_bytes()
        return os.path.samefile(mark, lock) or lock.read_bytes() == mark.read_bytes() != b""

    @staticmethod
    def _take_index_lock(lock: Path, mark: Path, token: str) -> None:
        """Make the lock file of Git, and leave a mark that says who made it.

        A second name of the mark, or a link with its text, appears in one step. So a
        stop at any moment leaves a lock that the next command knows.
        """
        _write_file(mark, token.encode())
        for make in (
            lambda: os.link(mark, lock), lambda: os.symlink(token, lock),
        ):
            try:
                return make()
            except FileExistsError:
                raise
            except OSError:
                continue  # This file system does not have it.
        with open(lock, "xb") as stream:
            stream.write(token.encode())

    @contextlib.contextmanager
    def _locked_index(self) -> Iterator[None]:
        """Hold the index lock of Git. A block inside such a block changes nothing."""
        if self._has_index:
            yield
            return
        _index, lock, mark = self._index_paths()
        for attempt in range(vaultlib.LOCK_TRIES):
            try:
                self._token = f"loreloom {secrets.token_hex(16)}"
                self._take_index_lock(lock, mark, self._token)
                break
            except FileExistsError:
                if attempt == vaultlib.LOCK_TRIES - 1:
                    os.unlink(mark)
                    raise vaultlib.ToolError(
                        "another git command uses the index. When no other git command runs, "
                        f"remove {vaultlib.to_posix(lock)}", vaultlib.EXIT_PUSH_FAILED,
                    ) from None
                time.sleep(vaultlib.LOCK_WAIT)
            except OSError as error:
                with contextlib.suppress(OSError):
                    os.unlink(mark)
                raise vaultlib.ToolError(_reason(error), vaultlib.EXIT_PUSH_FAILED) from None
        self._has_index = True
        try:
            # Somebody can have changed the branch just before the lock.
            vaultlib.require_checkout(self.settings)
            yield
        finally:
            self._has_index, self._mark = False, None
            self._release_index()

    def _update_index(
        self, before: dict[str, File], after: dict[str, File], names: Iterable[str],
        stale: dict[str, list[str | None]],
    ) -> None:
        """Move each staged entry that still has an old version, and no other one.

        `stale` has more old versions of a record. None is a deletion.
        """
        def is_old(name: str, file: File | None) -> bool:
            return file in (before.get(name), after.get(name)) or (
                file[1] if file else None) in stale.get(name, ())

        self._change_index(lambda staged: {
            name: after.get(name) for name in names if is_old(name, staged.get(name))})

    def _change_index(
        self, choose: Callable[[dict[str, File]], dict[str, File | None]]
    ) -> None:
        """Change entries of the real index, while this command holds the lock of Git."""
        index, private = self._index_paths()[0], self.store / "private-index"
        with self._locked_index():
            with contextlib.suppress(FileNotFoundError):
                # Git compares the times of the files with the time of the index. With a
                # new time, it could miss an edit in the second of the last command.
                shutil.copy2(index, private)
            staged = self.index()
            files = choose(staged)
            # Git would remove a staged file that has the name of a needed folder.
            gone = {name for name, file in files.items() if file is None}
            blocked = self._blocked(files.keys() - gone, staged.keys() - gone)
            self._put_in_index(
                private, {name: file for name, file in files.items() if name not in blocked})
            # Without this, the next `git status` reads every file again.
            _git(self.folder, "update-index", "-q", "--refresh", index=private)
            os.replace(private, index)  # The lock stays until everything is done.

    # --- Commit and push ----------------------------------------------------------------

    def check(self, without: Iterable[str] = ()) -> list[Problem]:
        """Return each problem that stops every commit and every push.

        `without` names records that this command drops.
        """
        problems = refused(self.settings)
        problems += self._check_commits(self.remote(), self.head())
        for name in set(self._waiting()) - set(without):
            text = self._saved[name]["text"].encode()
            try:
                for data in {text, self._as_committed(name)[1]}:
                    records.require_clean(name, data, safe_name(name))
            except vaultlib.ToolError as error:
                problems.append(Problem(_case_of(error), str(error)))
        return in_order(problems)

    def _as_committed(self, name: str) -> tuple[str, bytes]:
        """Return the blob of a saved text, and its bytes after the filters of Git.

        A filter can change more than line ends, so these bytes are checked too.
        """
        text = self._saved[name]["text"]
        if (name, text) not in self._normal:
            blob = _change_git(
                self.folder, "hash-object", "-w", f"--path={name}", "--stdin",
                data=text.encode())
            self._normal[name, text] = blob, self._content(blob)
        return self._normal[name, text]

    def _check_commits(self, base: str | None, head: str | None) -> list[Problem]:
        """Check everything in the commits that the remote does not have."""
        if head is None or head == base:
            return []
        try:
            found = [
                problem for change in self._unpushed(base, head)
                for problem in self._check_change(change)]
            return found + self._check_messages(base, head)
        except vaultlib.ToolError as error:
            return [Problem(_case_of(error), str(error))]

    def _check_change(self, change: Change) -> list[Problem]:
        """Check one version. It can also be a version that a later commit replaces."""
        if change.mode == "000000":
            return []  # The file is deleted.
        place = f"{safe_name(change.name)} in a commit that is not pushed"
        if change.mode not in REGULAR:
            return [Problem("B5", f"{place} is a link or a repository, not a file")]
        if (change.name, change.blob) in self._good:
            return []
        found = [] if safe_name(change.name) == vaultlib.one_line(change.name) else [
            Problem("B4", f"refused: the name of {place} holds a secret or personal data")]
        kind = records.kind(change.name)
        if kind is None:
            return [*found, Problem("B5", f"{place} is not a record")]
        try:
            data = self._content(change.blob)
        except vaultlib.ToolError as error:
            return [*found, Problem("B6", f"git cannot read {place}: {error}")]
        try:
            records.require_clean(change.name, data, place)
        except vaultlib.ToolError as error:
            found.append(Problem("B4", str(error)))
        wrong = _wrong(self.settings, change.name, data) if kind == "record" else []
        if wrong:
            # The rule can repeat a wrong value, and that value can be the secret.
            rule = vaultlib.MASK if vaultlib.screen(wrong[0]) else wrong[0]
            found.append(Problem("B5", f"{place} is not valid: {rule}"))
        if not found:
            self._good.add((change.name, change.blob))
        return found

    def _check_messages(self, base: str | None, head: str) -> list[Problem]:
        """Find a secret in a commit message. An address of a person is normal there."""
        listed = _need(_git(
            self.folder, "log", "-z", "--format=%H%n%B", f"{base}..{head}" if base else head))
        found = []
        for part in filter(None, listed.decode("utf-8", "replace").split("\0")):
            commit, _, message = part.partition("\n")
            categories = {item.category for item in vaultlib.screen(message)}
            for category in sorted(categories & set(vaultlib.SECRET_CATEGORIES)):
                found.append(Problem(
                    "B4", f"refused: the message of the commit {commit[:12]} that is not "
                    f"pushed holds a secret. {category}: {vaultlib.MASK}"))
        return found

    def _version_of(self, name: str) -> str | None:
        """Return the blob that the remote must have after a publication."""
        if name in self._saved:
            return self._as_committed(name)[0]
        return _blob_of(self.tree(self.head()), name)

    def _waiting(self) -> list[str]:
        return [name for name in sorted(self._saved)
                if self.is_waiting(name) and name not in self.held]

    def is_stopped(self, without: Iterable[str] = ()) -> list[Problem]:
        """Return the problems that keep newer remote changes out, or an empty list.

        A commit with a problem that is not pushed is the only copy of what a person has
        to repair. So the branch does not move while there is one.
        """
        head, base = self.head(), self.remote()
        if head is None or self._common(head, base) == head:
            return []
        only_marks = all(
            not files and message.startswith(MARK) for files, message in self._commits(base, head))
        return [] if only_marks else self.check(without)

    def take(self, plan: Plan) -> bool:
        """Apply a plan when nothing keeps it out."""
        if self.is_stopped():
            return False
        self.apply(plan)
        return True

    def publish(self, names: Iterable[str], message: str) -> Outcome:
        """Commit every record that waits, and push. `names` are the own records.

        The records are saved before this. So an error here is a result, and no exception.
        """
        if not self.settings.auto_push:
            return Outcome(False, [])
        try:
            return self._publish(names, message)
        except (OSError, vaultlib.ToolError) as error:
            return Outcome(False, [Problem("B7", _reason(error))])

    def _publish(self, names: Iterable[str], message: str) -> Outcome:
        own = set(names)
        self.need_index()
        self._finish_move()
        problems, others = self.check(), []
        if not problems:
            self._secure()
        pushed = False
        if not problems:
            expected = {name: self._version_of(name) for name in own}
            ready = {}
            for name in self._waiting():
                if records.is_item(name) and self.is_edited(name):
                    (problems if name in own else others).append(Problem("B10", (
                        f"{safe_name(name)} also has an edit of a person, so it waits. "
                        "`loreloom sync` publishes both")))
                    continue
                blob, data = self._as_committed(name)
                wrong = _wrong(self.settings, name, data)
                if not wrong:
                    ready[name] = blob
                    continue
                text = f"{safe_name(name)} is not valid: {wrong[0]}"
                if name in own:
                    problems.append(Problem("B5", text))
                else:
                    others.append(Problem("C1", text))
            try:
                self._commit_records(ready, message)
            except vaultlib.ToolError as error:
                problems.append(Problem("B7", str(error)))
            else:
                stopped = self._push()
                there = self.tree(self.remote())
                missing = [
                    name for name, blob in expected.items()
                    if name not in self.held and _blob_of(there, name) != blob]
                if missing and not stopped and not problems:
                    stopped = [Problem("B8", f"{safe_name(missing[0])} is not on the remote yet")]
                problems += stopped
                pushed = not stopped
        for name, entry in sorted(self.held.items()):
            is_duplicate = entry["reason"].startswith(DUPLICATE)
            case = ("B10" if name in own else "C2") if is_duplicate else "B9"
            (problems if name in own else others).append(
                Problem(case, self.held_text(name, entry["reason"])))
        return Outcome(pushed, in_order(problems), in_order(others))

    @staticmethod
    def held_text(name: str, reason: str) -> str:
        """Name a held record, its two versions, and the two ways out."""
        shown = safe_name(name)
        folder = vaultlib.HANDOFFS_FOLDER
        path = in_shell(name)
        if reason == SAME_RUN:
            return (
                f"{shown} waits for a decision: {reason}. Run `loreloom sync --keep remote "
                f"{path}` to drop this record, or `loreloom sync --keep mine {path}` to "
                "publish it too")
        if reason.startswith(DUPLICATE):
            return Engine.duplicate_text(name, reason.removeprefix(DUPLICATE)) + (
                f". After a new address, run `loreloom sync --keep mine {path}`")
        cause = "a conflict with a newer version on the remote" if reason == CONFLICT else reason
        return (
            f"{shown} waits for a decision: {cause}. Compare {folder}/{shown} with "
            f"`git -C {folder} show {in_shell(name, 'HEAD:')}`, and then run "
            f"`loreloom sync --keep mine {path}` or `loreloom sync --keep remote {path}`")

    @staticmethod
    def duplicate_text(name: str, other: str) -> str:
        """Name two items with one address, and the way to join them."""
        shown = safe_name(name)
        return (
            f"{shown} waits, because it has {DUPLICATE}{other}. To join them, copy what is "
            f"necessary to the other item with `loreloom work set`, and delete "
            f"{vaultlib.HANDOFFS_FOLDER}/{shown}. Or give it another address")

    def _commit_records(self, blobs: dict[str, str], message: str) -> None:
        """Commit checked versions on top of HEAD. No file and no staged edit changes."""
        if not blobs:
            return
        head = self.head()
        files: dict[str, File | None] = {
            name: (self.tree(head).get(name, REGULAR)[0], blob) for name, blob in blobs.items()}
        new, saved = self._make_commit(head, files, message), copy.deepcopy(self._saved)
        for name in blobs:
            saved[name]["made"] = True
        self._move(head, new, self.held, saved, {}, files=False)

    def _push(self) -> list[Problem]:
        """Push the commits. Put them on top of newer ones when that is necessary."""
        reason = "the remote rejected the push"
        try:
            for _ in range(vaultlib.PUSH_TRIES):
                plan = self.plan(is_last=True)
                head, base = plan.old, plan.base
                if not plan.keeps_commits:
                    # A held, dropped, or older version leaves the commits before the push.
                    stopped = self._check_commits(base, head)
                    if stopped:
                        return in_order(stopped)
                    head = self.apply(plan)
                if head is None or head == base or not plan.files:
                    return []  # There is nothing to push.
                # A person can commit at any moment. So only the planned commit is pushed.
                stopped = self._check_commits(base, head)
                if stopped:
                    return in_order(stopped)
                # The remote compares its branch with the commit that this plan knows, and
                # refuses every other state, also a deleted branch. The new commit is on
                # top of it, so this can never remove a commit there.
                if base and self._common(base, head) != base:
                    return [Problem("B6", "the new commit is not on top of the remote")]
                result = network(
                    self.settings, "push", "--quiet", "--no-follow-tags",
                    f"--force-with-lease={self.branch}:{base or ''}", "origin",
                    f"{head}:{self.branch}")
                if not result.returncode:
                    try:
                        self._note_push(head)
                    except (OSError, vaultlib.ToolError) as error:
                        note(f"it is published, but this computer could not record it: {error}")
                    return []
                reason = _git_problem(result.stderr, result.returncode)
                if "[rejected]" not in result.stderr and "cannot lock ref" not in result.stderr:
                    break
                problem = self.fetch()
                if problem:
                    return [Problem("B8", problem)]
        except RemoteRefused as error:
            return [Problem("B3", str(error))]
        except vaultlib.ToolError as error:
            reason = str(error)
        return [Problem("B8", reason)]

    def _note_push(self, head: str) -> None:
        """Remember that the remote has this commit. It has it, also when this fails."""
        self._base = (head,)
        _change_git(self.folder, "update-ref", self.tracking, head)
        branch = self.settings.branch
        if _git(self.folder, "rev-parse", "--quiet", f"{branch}@{{upstream}}").returncode:
            # The upstream lets the owner run `git pull` in the checkout.
            _git(self.folder, "branch", "--quiet", f"--set-upstream-to=origin/{branch}", branch)
        self._state["times"]["push"] = _stamp()
        self._store()
        self.refresh()

    # --- Decisions of a person ------------------------------------------------------------

    @property
    def times(self) -> dict[str, str]:
        """Return the times of the last successful fetch and push."""
        return self._state["times"]

    def resolve(
        self, mine: Iterable[str], remote: Iterable[str], cards: dict[str, str] | None = None
    ) -> list[Problem]:
        """Carry out decisions about records that wait, and take newer remote changes.

        `cards` has the text of each held work item in `mine`: the file of the person.
        Return the problems that stop everything. A wrong use is an error, and nothing
        changes. The same is true when another Git command uses the index.
        """
        self._finish_move()
        with self._locked_index():
            self._secure()
            return self._resolve(list(mine), list(remote), cards or {})

    def _resolve(self, mine: list[str], remote: list[str], cards: dict[str, str]) -> list[Problem]:
        head = self.head()
        theirs, ours = self.tree(self.remote()), self.tree(head)
        texts: dict[str, str] = {}  # Texts of the tool that go on top of the remote.
        free = []  # Records whose version is now a commit of the person.
        waiting = []  # Records whose text is published without a decision.
        folder = vaultlib.HANDOFFS_FOLDER
        first = self.tree(self._common(head, self.remote()))
        for name in mine:
            entry, shown, path = self.held.get(name), safe_name(name), in_shell(name, "")
            now, there = _blob_of(ours, name), _blob_of(theirs, name)
            # A commit from before a repair can have another text than the person sees.
            is_shown = self.work([name])[name] == now
            if not os.path.lexists(self.folder / name) and now is not None:
                raise vaultlib.ToolError(
                    f"{shown} is deleted here, and sync does not publish a deletion. To delete "
                    f"it everywhere, run `git -C {folder} rm --cached {path}` and `git -C "
                    f"{folder} commit`, and then this command again")
            if entry is None:
                if self.is_waiting(name):
                    waiting.append(name)
                elif now == there:
                    raise vaultlib.ToolError(f"{shown} does not wait for a decision")
                elif now == _blob_of(first, name):
                    raise vaultlib.ToolError(
                        f"{shown} has no change here, and the remote has a newer version. "
                        "To take it, run `loreloom sync`")
                else:
                    waiting.append(name)  # Another staged version ends here.
                continue  # It is published without a decision.
            if entry["remote"] != there:
                continue  # The person did not see this version. It stays held.
            if name in cards:
                texts[name] = cards[name]
                continue
            text = entry["text"]
            own = None if text is None else self._blob(name, text.encode())
            if own and (now in (there, own) or self.work([name])[name] == own):
                texts[name] = text
            elif now != there and is_shown:
                free.append(name)  # A commit of the person is newer than the held text.
            else:
                raise vaultlib.ToolError(
                    f"no command wrote this version of {shown}. Commit it first: "
                    f"`git -C {folder} add {path}`, and then `git -C {folder} commit`. After "
                    f"that, run `loreloom sync --keep mine {in_shell(name)}` again")
        staged = self.index()
        for name in remote:
            if name not in theirs and name not in self.held and name not in self._saved:
                if name in ours or name in staged or os.path.lexists(self.folder / name):
                    raise vaultlib.ToolError(
                        f"{safe_name(name)} is not on the remote, and no command made it")
                note(f"{safe_name(name)} is not here and not on the remote")
            self._require_free(name, theirs)
        stopped = self.is_stopped(without=remote)
        if stopped:
            return stopped
        if mine or remote:
            self._refuse_open_commits(head)
        for name in [*free, *remote]:
            text = (self.held.get(name) or self._saved.get(name) or {}).get("text")
            if text is not None and text.encode() != self._bytes(self.folder / name):
                self._keep_copy(name, text.encode(), "the text that a command wrote for")
        for name in [*free, *texts, *waiting]:
            self._reset_index(name, ours.get(name))  # An older staged version ends here.
        for name in set(remote) - self.held.keys():
            # After a stop, a text that only waited must not be published.
            entry = self._saved.pop(name, None)
            self.held[name] = {"reason": STOPPED, "remote": _blob_of(theirs, name),
                               "text": entry["text"] if entry else None}
        for name in remote:
            self.held[name]["reason"] = STOPPED
        if remote:
            self._store()
        for name in remote:
            self._take_remote(name)
        # A stop or an error before this changes no decision: every record still waits.
        self.apply(self.plan(drop=remote, free=free, texts=texts))
        return []

    def _require_free(self, name: str, theirs: dict[str, File]) -> None:
        """Refuse a decision when another file or folder has the name that it needs."""
        if name not in theirs:
            return
        path, way = self.folder / name, None
        above = [parent.as_posix() for parent in PurePosixPath(name).parents]
        staged = self.index()
        if path.is_dir() and not path.is_symlink():
            way = name
        elif self._has_file_above(name) or set(above) & staged.keys():
            way = next(
                parent for parent in above if parent in staged
                or os.path.lexists(self.folder / parent) and not (self.folder / parent).is_dir())
        elif self._blocked([name], staged.keys() - {name}):
            way = name
        if way is not None:
            folder = vaultlib.HANDOFFS_FOLDER
            raise vaultlib.ToolError(
                f"{folder}/{safe_name(way)} is in the way of {safe_name(name)}. Move it to another "
                f"place, and remove it from the index with `git -C {folder} rm -r --cached "
                f"{in_shell(way, '')}` when it is staged. Then try again")

    def _take_remote(self, name: str) -> None:
        """Give the file and its index entry the version of the remote."""
        file = self.tree(self.remote()).get(name)
        stamp = f"{_stamp()}-{secrets.token_hex(4)}"
        # The hold ends by itself when the file is right. So the staged version comes first.
        self._reset_index(name, file)
        done = self._replace(name, self._file_bytes(name, file), lambda _path: True, stamp)
        for moved in self._moved_places(stamp, name):
            data = self._bytes(moved)
            if data is not None and self._blob(name, data) != (file[1] if file else None):
                note(f"the version of {safe_name(name)} that was here is in "
                     f"{vaultlib.to_posix(moved)} for {KEEP_DAYS} days")
            # An editor with an open file can still write to it.
            self._moved[-1] = (name, moved, lambda path, data=data: self._bytes(path) == data)
        if not done:
            raise vaultlib.ToolError(
                f"{safe_name(name)} changed during this command; try again")

    def _reset_index(self, name: str, file: File | None) -> None:
        """Give the index entry this version. Another staged version is copied."""
        head = self.tree(self.head())
        def choose(staged: dict[str, File]) -> dict[str, File | None]:
            blob = _blob_of(staged, name)
            # The file can have the same text now, and other text a moment later.
            known = (None, "unmerged", file[1] if file else None, _blob_of(head, name))
            if blob not in known:
                self._keep_copy(name, self._content(blob), "the staged version of")
            return {name: file}

        self._change_index(choose)

    def unshared(self, without: Iterable[str] = ()) -> list[Problem]:
        """Name each file that differs from the branch and that sync does not publish.

        `without` names records that the caller reports itself.
        """
        found = []
        for name in self.changed_files():
            if name in self.held or name in without or not self.is_edited(name):
                continue
            shown, folder = safe_name(name), vaultlib.HANDOFFS_FOLDER
            back = f"`loreloom sync --keep remote {in_shell(name)}`"
            if records.kind(name) != "record":
                text = f"{shown} is not a record; it is not shared"
            elif not os.path.lexists(self.folder / name):
                text = f"{shown} is deleted here only. To get it back, run {self.way_back(name)}"
            elif not self.is_own_file(name):
                text = f"{shown} is a link, or its folder is one. Nobody reads it, and it is not shared"
            elif records.is_item(name):
                text = f"{shown} has an edit of a person that is not shared yet"
            elif self._own_blob(name) is None:
                text = (f"no command made {shown}. When it is yours, publish it: "
                        f"`git -C {folder} add {in_shell(name, '')}`, and then `git -C {folder} commit`")
            else:
                text = (f"{shown} has an edit of a person that is not shared. Commit it by "
                        f"hand to share it, or run {back} to drop it")
            found.append(Problem("C1", text))
        return found


def _wrong(settings: vaultlib.HandoffSettings, name: str, data: bytes) -> list[str]:
    """Return each problem of a file on the branch. A work item needs the vault settings."""
    if records.kind(name) == "keep":
        return []
    config = registry.vault_config(settings.vault) if records.is_item(name) else None
    return records.problems(name, data, config=config)


def publish_files(
    settings: vaultlib.HandoffSettings, paths: Iterable[Path], message: str
) -> str:
    """Take over files that the caller wrote, and publish them. Return what happened."""
    if not settings.auto_push:
        return "not pushed: auto_push is off"

    def refuse(reason: str, code: int = vaultlib.EXIT_PUSH_SCOPE) -> vaultlib.ToolError:
        return vaultlib.ToolError(f"not pushed: {reason}", code)

    folder = settings.vault / vaultlib.HANDOFFS_FOLDER
    problem = vaultlib.checkout_problem(settings)
    if problem:
        raise refuse(f"cannot use {vaultlib.to_posix(folder)}: {problem}")
    texts = {}
    for path in paths:
        name = vaultlib.handoff_name(folder, path)
        if name is None:
            raise refuse(f"{vaultlib.to_posix(path)} is not a file under projects/, bots/, or {vaultlib.WORK_ITEMS}/")
        data = path.read_bytes()
        records.require_clean(name, data, safe_name(name))
        wrong = _wrong(settings, name, data)
        if wrong:
            raise refuse(f"{safe_name(name)} is not valid: {wrong[0]}")
        texts[name] = data.decode("utf-8")
    engine = Engine(settings)
    try:
        for name, text in texts.items():
            engine.adopt(name, text)
        outcome = engine.publish(texts, message)
    finally:
        engine.close()
    for problem in outcome.others:
        note(problem.text)
    if outcome.problems:
        details = "; ".join(problem.text for problem in outcome.problems)
        raise refuse(details, outcome.code("session"))
    return f"pushed to {settings.branch}"
