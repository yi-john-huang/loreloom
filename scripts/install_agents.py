"""Connect the coding agents of this computer to the vault, and disconnect them.

The installer makes user-level files outside the vault: links to three skills, the
`loreloom` launcher, and the path of the vault. It also adds one session hook to the
settings of each agent. It writes each item that it makes to `installed.json`. It
changes or removes an item only when the item is still exactly what the record says.
Everything else belongs to the owner.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Callable

import vaultlib

VAULT = Path(__file__).resolve().parent.parent
SKILLS = ("recall", "handoff", "pickup")
AGENT_FOLDERS = (".claude", ".codex")
CODEX_HOOKS = ".codex/hooks.json"
HOOK_FILES = (".claude/settings.json", CODEX_HOOKS)
HOOK_EVENT = "SessionStart"
# The hook stops recall itself after 2 seconds. This is the limit of the agent.
HOOK_SECONDS = 10
RECORD_FILE = "installed.json"
TEMPORARY = ".loreloom-"
FOREIGN = "it exists, and it is not what the installer made"


class Skipped(Exception):
    """One item cannot be made or removed. The other items still can."""


def _hash_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _hash_folder(folder: Path) -> str:
    """Hash every entry, also an empty folder and a link that the owner added."""
    entries = []
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():  # A copy holds no link, so each link is the owner's.
            kind, content = "link", ""
        elif path.is_file():
            kind, content = "file", _hash_file(path)
        else:  # A folder, or a pipe, which must not be read.
            kind, content = "other", ""
        entries.append([kind, path.relative_to(folder).as_posix(), content])
    return hashlib.sha256(json.dumps(entries).encode("ascii")).hexdigest()


def _is_unchanged(item: dict[str, str]) -> bool:
    """Say whether the path still holds exactly what the record says."""
    path = Path(item["path"])
    if item["kind"] == "link":
        return path.is_symlink() and os.readlink(path) == item["target"]
    if path.is_symlink():
        return False
    if item["kind"] == "copy":
        return path.is_dir() and _hash_folder(path) == item["sha256"]
    return path.is_file() and _hash_file(path) == item["sha256"]


def _require_ours(path: Path, known: dict[str, Any] | None) -> None:
    if os.path.lexists(path) and not (known and _is_unchanged(known)):
        raise Skipped(FOREIGN)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def replace_file(path: Path, content: bytes, mode: int) -> None:
    """Write a file in one step, so that a reader never sees half of it."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=TEMPORARY)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class Skill:
    """A skill of the vault in the skill folder of one agent."""

    path: Path
    source: Path

    def is_current(self) -> bool:
        if not self.path.exists():
            return False
        return self.path.resolve() == self.source.resolve() or (
            self.path.is_dir() and not self.path.is_symlink()
            and _hash_folder(self.path) == _hash_folder(self.source)
        )

    def make(self, known: dict[str, Any] | None) -> dict[str, Any]:
        _require_ours(self.path, known)
        if not (self.source / "SKILL.md").is_file():
            raise Skipped(f"the vault has no skill at {self.source.as_posix()}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        waiting = Path(tempfile.mkdtemp(dir=self.path.parent, prefix=TEMPORARY))
        new = waiting / self.path.name
        try:
            try:
                new.symlink_to(self.source, target_is_directory=True)
                item = {"kind": "link", "target": os.readlink(new)}
            except (OSError, NotImplementedError):  # Windows can refuse a link.
                shutil.copytree(self.source, new)
                item = {"kind": "copy", "sha256": _hash_folder(new)}
            if os.path.lexists(self.path):
                _remove(self.path)
            new.rename(self.path)
        finally:
            shutil.rmtree(waiting, ignore_errors=True)
        return item


@dataclass(frozen=True)
class TextFile:
    """A small file with fixed content."""

    path: Path
    content: bytes
    mode: int

    def is_current(self) -> bool:
        return self.path.is_file() and self.path.read_bytes() == self.content

    def make(self, known: dict[str, Any] | None) -> dict[str, Any]:
        _require_ours(self.path, known)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        replace_file(self.path, self.content, self.mode)
        return {"kind": "file", "sha256": _hash_file(self.path)}


def _without_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a name occurs two times in one object")
    return result


class Settings:
    """A JSON settings file of the owner. Only one hook in it is ours."""

    def __init__(self, path: Path) -> None:
        self.path = Path(os.path.realpath(path))  # A link to the file must stay a link.
        self.document: dict[str, Any] = {}
        self.raw = self._read()
        if self.raw is not None:
            try:
                self.document = json.loads(
                    self.raw.decode("utf-8"), object_pairs_hook=_without_repeats
                )
            except ValueError as error:
                raise Skipped(f"it is not valid JSON: {vaultlib.first_line(error)}") from error
        if not isinstance(self.document, dict) or not isinstance(self._hooks(), dict) or (
            not isinstance(self.groups(), list)
        ):
            raise Skipped(f"its hooks.{HOOK_EVENT} is not a list of hooks")

    def _read(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def _hooks(self) -> Any:
        return self.document.get("hooks", {})

    def groups(self) -> Any:
        return self._hooks().get(HOOK_EVENT, [])

    def find(self, command: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Return each group with the hook in it that runs the command."""
        return [
            (group, hook)
            for group in self.groups()
            if isinstance(group, dict) and isinstance(group.get("hooks"), list)
            for hook in group["hooks"]
            if isinstance(hook, dict) and hook.get("command") == command
        ]

    def add(self, command: str) -> list[str]:
        """Add the hook after the others. Return the parts that did not exist before."""
        made = [] if self.raw is not None else ["file"]
        if "hooks" not in self.document:
            self.document["hooks"] = {}
            made.append("hooks")
        if HOOK_EVENT not in self.document["hooks"]:
            self.document["hooks"][HOOK_EVENT] = []
            made.append(HOOK_EVENT)
        hook = {"type": "command", "command": command, "timeout": HOOK_SECONDS}
        self.groups().append({"hooks": [hook]})
        return made

    def remove(self, command: str, made: list[str]) -> bool:
        """Remove the hook, and each part that the installer made and that is now empty."""
        found = self.find(command)
        for group, hook in found:
            group["hooks"].remove(hook)
            if not group["hooks"]:
                self.groups()[:] = [item for item in self.groups() if item is not group]
        if found and HOOK_EVENT in made and not self.groups():
            del self.document["hooks"][HOOK_EVENT]
        if found and "hooks" in made and not self._hooks():
            del self.document["hooks"]
        return bool(found)

    def save(self) -> None:
        """Write the file in one step. Keep its mode, indentation, and line ends."""
        raw = b"\n" if self.raw is None else self.raw
        indent = re.search(rb"\n([ \t]+)", raw)
        text = json.dumps(
            self.document, ensure_ascii=False, indent=indent[1].decode() if indent else 2
        )
        if raw.endswith(b"\n"):
            text += "\n"
        if b"\r\n" in raw:
            text = text.replace("\n", "\r\n")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = 0o600 if self.raw is None else stat.S_IMODE(self.path.stat().st_mode)
        if self._read() != self.raw:  # A running agent writes its settings too.
            raise Skipped("another program changed it at the same time; run this again")
        replace_file(self.path, text.encode("utf-8"), mode)


def hook_command() -> str:
    """Return the command that both agents run. It must never fail."""
    if sys.platform == "win32":
        python = VAULT / ".venv" / "Scripts" / "python.exe"
        return f'"{python.as_posix()}" "{(VAULT / "scripts/session_hook.py").as_posix()}"'
    words = (f"{VAULT}/.venv/bin/python", f"{VAULT}/scripts/session_hook.py")
    return f"{' '.join(map(shlex.quote, words))} 2>/dev/null || :"


@dataclass(frozen=True)
class Hook:
    """The session hook in the settings of one agent."""

    path: Path
    command: str

    def is_current(self) -> bool:
        return bool(Settings(self.path).find(self.command))

    def make(self, known: dict[str, Any] | None) -> dict[str, Any]:
        settings = Settings(self.path)
        old = settings.find(known["command"]) if known else []
        if known and old:  # The vault moved. The place of the hook stays.
            made = known["made"]
            for _group, hook in old:
                hook["command"] = self.command
        else:
            made = settings.add(self.command)
        settings.save()
        return {"kind": "hook", "command": self.command, "made": made}


def _undo_hook(item: dict[str, Any]) -> bool:
    settings = Settings(Path(item["path"]))
    if not settings.remove(item["command"], item["made"]):
        return False
    if "file" in item["made"] and not settings.document:
        settings.path.unlink()
    else:
        settings.save()
    return True


def shell_launcher(vault: str) -> str:
    return (
        "#!/bin/sh\n"
        "# The Loreloom installer made this file. It runs the tools of one vault.\n"
        f"vault={shlex.quote(vault)}\n"
        'if [ -x "$vault/.venv/bin/python" ]; then\n'
        '  exec "$vault/.venv/bin/python" "$vault/scripts/loreloom.py" "$@"\n'
        "fi\n"
        'exec uv run --project "$vault" --locked python "$vault/scripts/loreloom.py" "$@"\n'
    )


def windows_launcher(vault: str) -> str:
    lines = (
        "@echo off",
        "rem The Loreloom installer made this file. It runs the tools of one vault.",
        "setlocal",
        f'set "VAULT={vault.replace("%", "%%")}"',
        r'if not exist "%VAULT%\.venv\Scripts\python.exe" goto uv',
        r'"%VAULT%\.venv\Scripts\python.exe" "%VAULT%\scripts\loreloom.py" %*',
        "exit /b %errorlevel%",
        ":uv",
        r'uv run --project "%VAULT%" --locked python "%VAULT%\scripts\loreloom.py" %*',
        "exit /b %errorlevel%",
    )
    return "".join(f"{line}\r\n" for line in lines)


def launcher() -> TextFile:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        folder = Path(base) if base else Path.home() / "AppData" / "Local"
        # The command shell reads the file in the code page of the computer.
        try:
            content = windows_launcher(str(VAULT)).encode("oem")
        except UnicodeEncodeError as error:
            raise vaultlib.ToolError(
                f"the command shell cannot read the path {VAULT.as_posix()}; "
                "move the vault to a folder with a plain name"
            ) from error
        return TextFile(folder / "Programs" / "loreloom" / "loreloom.cmd", content, 0o755)
    content = os.fsencode(shell_launcher(str(VAULT)))
    return TextFile(Path.home() / ".local" / "bin" / "loreloom", content, 0o755)


def vault_setting() -> TextFile:
    text = f"vault = {vaultlib.json_text(VAULT.as_posix())}\n"
    path = vaultlib.user_config_dir() / vaultlib.CONFIG_FILE
    return TextFile(path, text.encode("utf-8"), 0o644)


# The value that says what one kind of item must still be.
NEEDS = {"link": "target", "copy": "sha256", "file": "sha256", "hook": "command"}


class Record:
    """The list of what the installer made on this computer."""

    def __init__(self) -> None:
        self.path = vaultlib.user_config_dir() / RECORD_FILE
        self.items: dict[str, dict[str, Any]] = {}
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
            for item in document["items"]:
                need = NEEDS[item["kind"]]
                if not all(isinstance(item[key], str) for key in ("path", need)) or (
                    item["kind"] == "hook" and not isinstance(item["made"], list)
                ):
                    raise ValueError("an item is not complete")
                self.items[item["path"]] = item
        except (FileNotFoundError, NotADirectoryError):
            pass
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise vaultlib.ToolError(
                f"cannot read {self.path.as_posix()}: {vaultlib.first_line(error)}\n"
                "Nothing was changed. The file lists what the installer made. Restore it, "
                "or move it away and remove the old items by hand."
            ) from error

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            text = vaultlib.json_text({"items": list(self.items.values())}, indent=2) + "\n"
            replace_file(self.path, text.encode("utf-8"), 0o644)
        except (OSError, ValueError) as error:
            raise vaultlib.ToolError(
                f"cannot write {self.path.as_posix()}: {vaultlib.first_line(error)}"
            ) from error

    def close(self) -> None:
        """Remove a record that lists nothing, and its folder when that is empty."""
        if not self.items:
            with contextlib.suppress(OSError):
                self.path.unlink(missing_ok=True)
                self.path.parent.rmdir()


def _make(wanted: Skill | TextFile | Hook, record: Record) -> bool:
    """Make one item. Return False when nothing has to change."""
    if wanted.is_current():
        return False
    path = str(wanted.path)
    record.save()  # An item that no record can list could never be removed later.
    record.items[path] = {"path": path, **wanted.make(record.items.get(path))}
    record.save()
    return True


def _undo(item: dict[str, Any], record: Record) -> bool:
    """Remove one recorded item. Return False when it is not there."""
    path = Path(item["path"])
    changed = False
    if item["kind"] == "hook":
        removed = _undo_hook(item)
    else:
        exists = os.path.lexists(path)
        changed = exists and not _is_unchanged(item)
        removed = exists and not changed
        if removed:
            _remove(path)
    # An item that the owner changed is theirs from now on.
    del record.items[item["path"]]
    record.save()
    if changed:
        raise Skipped(FOREIGN)
    return removed


def _wanted_items() -> list[Skill | TextFile | Hook]:
    home = Path.home()
    return [
        vault_setting(),
        launcher(),
        *(
            Skill(home / agent / "skills" / name, VAULT / ".agents" / "skills" / name)
            for agent in AGENT_FOLDERS for name in SKILLS
        ),
        *(Hook(home / name, hook_command()) for name in HOOK_FILES),
    ]


def install(record: Record) -> list[tuple[str, Callable[[], bool]]]:
    if not vaultlib.load_config(VAULT):
        raise vaultlib.ToolError(
            f"{VAULT.as_posix()} is not a vault: its pyproject.toml has no settings "
            "in a [tool.loreloom] table"
        )
    return [
        (str(item.path), partial(_make, item, record)) for item in _wanted_items()
    ]


def uninstall(record: Record) -> list[tuple[str, Callable[[], bool]]]:
    return [(path, partial(_undo, item, record)) for path, item in record.items.items()]


def run(options: argparse.Namespace) -> int:
    record = Record()
    steps = uninstall(record) if options.uninstall else install(record)
    done = "removed" if options.uninstall else "made"
    changed: list[str] = []
    skipped = 0
    for path, step in steps:
        shown = vaultlib.one_line(Path(path).as_posix())
        try:
            if step():
                print(f"{done}: {shown}")
                changed.append(path)
        except (Skipped, OSError, ValueError) as error:
            print(f"skipped: {shown}: {vaultlib.first_line(error)}", file=sys.stderr)
            skipped += 1
    record.close()
    if skipped:
        print(f"{skipped} item(s) stay as they are. Look at each one.", file=sys.stderr)
    elif not changed:
        print("Nothing to change.")
    if not options.uninstall:
        folder = launcher().path.parent
        if str(folder) not in os.environ.get("PATH", "").split(os.pathsep):
            print(f"note: add {folder.as_posix()} to PATH to run `loreloom` by its name")
        if str(Path.home() / CODEX_HOOKS) in changed:
            print(
                "note: Codex may ask you to trust the new session hook. "
                "It does not run before you agree."
            )
    return vaultlib.EXIT_CLASH if skipped else vaultlib.EXIT_OK


def add_commands(commands: Any) -> None:
    parser = commands.add_parser(
        "install",
        help="connect the coding agents of this computer to this vault",
        description=(
            "Link the recall, handoff, and pickup skills for Claude Code and Codex, add the "
            "session hook to their settings, write the `loreloom` launcher, and record the "
            "path of this vault. A file that the installer did not make stays as it is."
        ),
    )
    parser.add_argument(
        "--uninstall", action="store_true",
        help="remove only the items that the installer made and that did not change",
    )
    parser.set_defaults(run=run)
