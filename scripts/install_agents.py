"""Connect the coding agents of this computer to its vaults, and disconnect them.

The user file `config.toml` names every vault. The installer adds the calling vault to it,
or removes it. Then it makes what the vaults in the file need together, one time for each
computer: links to three skills, the `loreloom` launcher, and one session hook in the
settings of each agent. It removes an item that no vault needs any more.

It writes each item that it makes to `installed.json`. It changes or removes an item only
when the item is still exactly what the record says. Everything else belongs to the owner.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterable

import registry
import vaultlib

VAULT = Path(__file__).resolve().parent.parent
SKILLS = ("recall", "handoff", "pickup", "work-item")
CODEX_HOOKS = ".codex/hooks.json"
ANTIGRAVITY = ".gemini/config"
# Claude Code and Codex have one table of hooks. Antigravity has one group for each program.
SHARED_GROUP, OWN_GROUP = "hooks", "loreloom"
AGENTS = {  # The folder for the skills, the file for the hook, and the place in it.
    "claude-code": (".claude/skills", ".claude/settings.json", SHARED_GROUP),
    "codex": (".codex/skills", CODEX_HOOKS, SHARED_GROUP),
    "antigravity": (f"{ANTIGRAVITY}/skills", f"{ANTIGRAVITY}/hooks.json", OWN_GROUP),
}
HOOK_EVENT = "SessionStart"
# The hook stops recall itself after 2 seconds. This is the limit of the agent.
HOOK_SECONDS = 10
RECORD_FILE = "installed.json"
TEMPORARY = ".loreloom-"
FOREIGN = "it exists, and it is not what the installer made"
# The launcher prints it, so it holds no sign that a command shell reads.
MISSING = (
    "note: the folder of a registered vault is missing. "
    "Run loreloom install in a vault that is still here")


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


def _versions(item: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return what an item can be. After a stop, it is the new version or the one before."""
    return [version for version in (item, (item or {}).get("before")) if version]


def _present(item: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the version of a recorded item that the path holds now, or None."""
    return next(filter(_is_unchanged, _versions(item)), None)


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
    if os.path.lexists(path) and not _present(known):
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


Announce = Callable[[dict[str, Any]], None]  # It records an item before the change.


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

    def make(self, known: dict[str, Any] | None, announce: Announce) -> None:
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
            announce(item)
            if os.path.lexists(self.path):
                _remove(self.path)
            new.rename(self.path)
        finally:
            shutil.rmtree(waiting, ignore_errors=True)


@dataclass(frozen=True)
class TextFile:
    """A small file with fixed content."""

    path: Path
    content: bytes
    mode: int

    def is_current(self) -> bool:
        return self.path.is_file() and self.path.read_bytes() == self.content

    def make(self, known: dict[str, Any] | None, announce: Announce) -> None:
        _require_ours(self.path, known)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        announce({"kind": "file", "sha256": _hash(self.content)})
        replace_file(self.path, self.content, self.mode)


def _without_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a name occurs two times in one object")
    return result


class Settings:
    """A JSON settings file of the owner. Only one hook in it is ours."""

    def __init__(self, path: Path, place: str = SHARED_GROUP) -> None:
        self.path = Path(os.path.realpath(path))  # A link to the file must stay a link.
        self.place = place  # The name of the object with the events.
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
            raise Skipped(f"its {self.place}.{HOOK_EVENT} is not a list of hooks")

    def _read(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def _hooks(self) -> Any:
        return self.document.get(self.place, {})

    def groups(self) -> Any:
        """Return the entries of the event. In an own group, an entry is the hook itself."""
        return self._hooks().get(HOOK_EVENT, [])

    def find(self, command: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Return each group with the hook in it that runs the command."""
        if self.place == OWN_GROUP:
            return [({}, hook) for hook in self.groups()
                    if isinstance(hook, dict) and hook.get("command") == command]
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
        if self.place not in self.document:
            self.document[self.place] = {}
            made.append(self.place)
        if HOOK_EVENT not in self._hooks():
            self._hooks()[HOOK_EVENT] = []
            made.append(HOOK_EVENT)
        entry = self._entry(command)
        self.groups().append(entry if self.place == OWN_GROUP else {"hooks": [entry]})
        return made

    @staticmethod
    def _entry(command: str) -> dict[str, Any]:
        return {"type": "command", "command": command, "timeout": HOOK_SECONDS}

    def remove(self, command: str, made: list[str]) -> bool:
        """Remove the hook, and each part that the installer made and that is now empty.

        The owner can have changed the hook, or added a second one with this command. So
        only one entry goes, and only when it is exactly what the installer writes.
        """
        entry = self._entry(command)
        if self.place == OWN_GROUP:
            if entry not in self.groups():
                return False
            self.groups().remove(entry)
        else:
            group = next((group for group, hook in self.find(command)
                          if hook == entry and set(group) == {"hooks"}), None)
            if group is None:
                return False
            group["hooks"].remove(entry)
            if not group["hooks"]:
                self.groups()[:] = [item for item in self.groups() if item is not group]
        if HOOK_EVENT in made and not self.groups():
            del self._hooks()[HOOK_EVENT]
        if self.place in made and not self._hooks():
            del self.document[self.place]
        return True

    def render(self) -> bytes:
        """Return the new content. Keep the indentation and the line ends."""
        raw = b"\n" if self.raw is None else self.raw
        indent = re.search(rb"\n([ \t]+)", raw)
        text = json.dumps(
            self.document, ensure_ascii=False, indent=indent[1].decode() if indent else 2
        )
        if raw.endswith(b"\n"):
            text += "\n"
        if b"\r\n" in raw:
            text = text.replace("\n", "\r\n")
        return text.encode("utf-8")

    def save(self, content: bytes | None) -> None:
        """Write the file in one step, or remove it. Keep its mode.

        A running agent writes its settings too, and its version always stays.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            mode = 0o600 if self.raw is None else stat.S_IMODE(self.path.stat().st_mode)
            vaultlib.exchange_file(self.path, self.raw, content, mode)
        except (vaultlib.FileChanged, FileNotFoundError):
            raise Skipped(
                "another program changed it at the same time; run this again") from None


def hook_command(program: Path, agent: str) -> str:
    """Return the command that an agent runs. It must never fail.

    It holds no path of a vault, so it stays the same when a vault comes or goes.
    """
    if sys.platform == "win32":
        return f'"{program.as_posix()}" session-hook --agent {agent}'
    return f"{shlex.quote(str(program))} session-hook --agent {agent} 2>/dev/null || :"


def _copy_of(path: Path) -> Path:
    """Return the place for the earlier bytes of a settings file."""
    name = hashlib.sha256(os.fsencode(path)).hexdigest()[:12]
    return vaultlib.user_config_dir() / f"settings-{name}.copy"


@dataclass(frozen=True)
class Hook:
    """The session hook in the settings of one agent."""

    path: Path
    command: str
    program: TextFile
    place: str = SHARED_GROUP

    def is_current(self) -> bool:
        return bool(Settings(self.path, self.place).find(self.command))

    def make(self, known: dict[str, Any] | None, announce: Announce) -> None:
        if not self.program.is_current():
            raise Skipped(f"no hook is added, because {self.program.path.as_posix()} is not "
                          "the program of the installer")
        settings, kept = Settings(self.path, self.place), _copy_of(self.path)
        item: dict[str, Any] = {"kind": "hook", "command": self.command, "place": self.place}
        old = next((version for version in _versions(known)
                    if settings.find(version["command"])), None)
        has_new_copy = old is None and settings.raw is not None
        if old:  # Its place stays. The copy counts only when nobody changed the file.
            item["made"] = old["made"]
            if "copy" in old and _hash(settings.raw) == old.get("sha256"):
                item["copy"] = old["copy"]
            for _group, hook in settings.find(old["command"]):
                hook["command"] = self.command
        else:
            item["made"] = settings.add(self.command)
            if has_new_copy:
                if os.path.lexists(kept) and not _is_own_copy(kept, known):
                    raise Skipped(f"no hook is added, because {kept.as_posix()} exists, and the "
                                  "installer did not make it")
                item["copy"] = _hash(settings.raw)
        content = settings.render()
        announce(item | {"sha256": _hash(content)})
        if has_new_copy:
            kept.parent.mkdir(parents=True, exist_ok=True)
            replace_file(kept, settings.raw or b"", 0o600)
        try:
            settings.save(content)
        except (Skipped, OSError):
            if has_new_copy:
                kept.unlink(missing_ok=True)
            raise


def _is_own_copy(kept: Path, item: dict[str, Any] | None) -> bool:
    """Say if the record has a copy at this place. After a stop, it can be the one before."""
    return not kept.is_symlink() and kept.is_file() and any(
        "copy" in version for version in _versions(item))


def _hash(data: bytes | None) -> str:
    return hashlib.sha256(data or b"").hexdigest()


def _settings_of(item: dict[str, Any]) -> Settings:
    """Read the file of a recorded hook. An older record does not name the place."""
    return Settings(Path(item["path"]), item.get("place", SHARED_GROUP))


def _undo_hook(item: dict[str, Any]) -> bool:
    """Remove the hook. Give the earlier bytes back when nobody changed the file since."""
    settings, kept = _settings_of(item), _copy_of(Path(item["path"]))
    has_copy = _is_own_copy(kept, item)
    found = next((version for version in _versions(item)
                  if settings.remove(version["command"], version["made"])), None)
    if found:
        earlier = kept.read_bytes() if has_copy else b""
        if "file" in found["made"] and not settings.document:
            settings.save(None)
        elif has_copy and _hash(settings.raw) == found.get("sha256") and (
                _hash(earlier) == found.get("copy")):
            settings.save(earlier)
        else:
            settings.save(settings.render())
    if has_copy:
        kept.unlink(missing_ok=True)
    return found is not None


def shell_launcher(*vaults: str) -> str:
    """Return a program that runs the tools of the first vault that is there."""
    return (
        "#!/bin/sh\n"
        "# The Loreloom installer made this file. It runs the tools of the newest vault.\n"
        f"for vault in {' '.join(map(shlex.quote, vaults))}; do\n"
        '  if [ -f "$vault/scripts/loreloom.py" ]; then\n'
        '    if [ -x "$vault/.venv/bin/python" ]; then\n'
        '      exec "$vault/.venv/bin/python" "$vault/scripts/loreloom.py" "$@"\n'
        "    fi\n"
        "    # The hook of a session waits for no installation of packages.\n"
        '    [ "$1" = session-hook ] && continue\n'
        '    exec uv run --project "$vault" --locked python "$vault/scripts/loreloom.py" "$@"\n'
        "  fi\n"
        f'  [ "$1" = session-hook ] || echo "{MISSING}" >&2\n'
        "done\n"
        "exit 2\n"
    )


def windows_launcher(*vaults: str) -> str:
    lines = [
        "@echo off",
        "rem The Loreloom installer made this file. It runs the tools of the newest vault.",
        "setlocal",
    ]
    for vault in vaults:
        lines += [
            f'set "VAULT={vault.replace("%", "%%")}"',
            r'if exist "%VAULT%\scripts\loreloom.py" goto run',
            f'if not "%1"=="session-hook" echo {MISSING} 1>&2',
        ]
    lines += [
        "exit /b 2",
        ":run",
        r'if not exist "%VAULT%\.venv\Scripts\python.exe" goto uv',
        r'"%VAULT%\.venv\Scripts\python.exe" "%VAULT%\scripts\loreloom.py" %*',
        "exit /b %errorlevel%",
        ":uv",
        "rem The hook of a session waits for no installation of packages.",
        'if "%1"=="session-hook" exit /b 2',
        r'uv run --project "%VAULT%" --locked python "%VAULT%\scripts\loreloom.py" %*',
        "exit /b %errorlevel%",
    ]
    return "".join(f"{line}\r\n" for line in lines)


def launcher_path() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        folder = Path(base) if base else Path.home() / "AppData" / "Local"
        return folder / "Programs" / "loreloom" / "loreloom.cmd"
    return Path.home() / ".local" / "bin" / "loreloom"


def launcher(vaults: Iterable[Path]) -> TextFile:
    if sys.platform == "win32":
        # The command shell reads the file in the code page of the computer.
        try:
            content = windows_launcher(*map(str, vaults)).encode("oem")
        except UnicodeEncodeError as error:
            raise vaultlib.ToolError(
                "the command shell cannot read the path of a vault; "
                "move the vault to a folder with a plain name"
            ) from error
    else:
        content = os.fsencode(shell_launcher(*map(str, vaults)))
    return TextFile(launcher_path(), content, 0o755)


# The value that says what one kind of item must still be.
NEEDS = {"link": "target", "copy": "sha256", "file": "sha256", "hook": "command"}


class Record:
    """The list of what the installer made on this computer."""

    @staticmethod
    def _check(item: dict[str, Any], path: Any) -> None:
        need = NEEDS[item["kind"]]
        if not all(isinstance(value, str) for value in (path, item[need])) or (
            item["kind"] == "hook" and not isinstance(item["made"], list)
        ):
            raise ValueError("an item is not complete")

    def __init__(self) -> None:
        self.path = vaultlib.user_config_dir() / RECORD_FILE
        self.items: dict[str, dict[str, Any]] = {}
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
            for item in document["items"]:
                self._check(item, item["path"])
                for version in _versions(item):
                    self._check(version, item["path"])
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
    """Make one item. Return False when nothing has to change.

    The record has the new version together with the one before, until the change is done.
    So a stop at any point leaves nothing that the installer does not know.
    """
    path = str(wanted.path)
    known = record.items.get(path)
    if wanted.is_current():
        if not known or "before" not in known:
            return False
        done = known if isinstance(wanted, Hook) else _present(known) or known
        _finish(record, path, done)
        return True
    record.save()  # An item that no record can list could never be removed later.
    old = _versions(known)
    present = next((version for version in old if isinstance(wanted, Hook) or
                    _is_unchanged(version)), None)

    def announce(item: dict[str, Any]) -> None:
        before = {key: value for key, value in (present or {}).items() if key != "before"}
        record.items[path] = {"path": path, **item, "before": before or None}
        record.save()

    try:
        wanted.make(known, announce)
    except (Skipped, OSError, ValueError):
        if known:
            record.items[path] = known
        else:
            record.items.pop(path, None)
        record.save()
        raise
    _finish(record, path, record.items[path])
    return True


def _finish(record: Record, path: str, item: dict[str, Any]) -> None:
    record.items[path] = {key: value for key, value in item.items() if key != "before"}
    record.save()


def _undo(item: dict[str, Any], record: Record) -> bool:
    """Remove one recorded item. Return False when it is not there."""
    path = Path(item["path"])
    changed = False
    reason = FOREIGN
    if item["kind"] == "hook":
        removed = _undo_hook(item)
        if any(_settings_of(item).find(version["command"]) for version in _versions(item)):
            changed, reason = True, "a hook that you added or changed runs `loreloom`; it stays"
    else:
        exists = os.path.lexists(path)
        changed = exists and not _present(item)
        removed = exists and not changed
        if removed:
            _remove(path)
    # An item that the owner changed is theirs from now on.
    del record.items[item["path"]]
    record.save()
    if changed:
        raise Skipped(reason)
    return removed


def _version(vault: Path) -> tuple[int, ...]:
    """Return the version of the framework in a vault, or () when nobody can read it."""
    try:
        project = tomllib.loads((vault / "pyproject.toml").read_text(encoding="utf-8"))
        return tuple(map(int, re.findall(r"\d+", project["project"]["version"])))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        return ()


def _knows_vaults(vault: Path) -> bool:
    """Say if the framework of a vault knows several vaults. An older one would mix them."""
    return (vault / "scripts" / "loreloom.py").is_file() and (
        vault / "scripts" / "registry.py").is_file() and (
        vault / "scripts" / "vaults.py").is_file()


def _rank(vault: Path) -> tuple[tuple[int, ...], int]:
    """Return what says how new a framework is. Two states can have the same version."""
    later = ("wiki_files.py", "work_items.py")  # Phase 2 and phase 3 added these files.
    return _version(vault), sum((vault / "scripts" / name).is_file() for name in later)


def _in_order(vaults: Iterable[registry.RegisteredVault]) -> list[Path]:
    """Return the vaults whose tools can run for all: the newest first, missing ones last."""
    paths = sorted(sorted(vault.path for vault in vaults), key=_rank, reverse=True)
    ready = [path for path in paths if _knows_vaults(path)]
    missing = [path for path in paths if not (path / "scripts" / "loreloom.py").is_file()]
    return [*ready, *missing] if ready else paths


def _misses_antigravity(vaults: Iterable[registry.RegisteredVault]) -> bool:
    """Say if a vault names Antigravity, and this computer has no folder of its settings."""
    return any("antigravity" in vault.agents for vault in vaults) and not (
        Path.home() / ANTIGRAVITY).is_dir()


def _wanted_items(
    vaults: tuple[registry.RegisteredVault, ...]
) -> list[Skill | TextFile | Hook]:
    """Return what the vaults need together. Without a vault, this is nothing."""
    if not vaults:
        return []
    # The newest framework runs for every vault. The order of the installs does not count.
    ordered = _in_order(vaults)
    program = launcher(ordered)
    named = {agent for vault in vaults for agent in vault.agents}
    if _misses_antigravity(vaults):
        named.discard("antigravity")
    agents = [(Path.home() / skills, Path.home() / hooks, agent, place)
              for agent, (skills, hooks, place) in AGENTS.items() if agent in named]
    return [
        program,
        *(Skill(skills / name, ordered[0] / ".agents" / "skills" / name)
          for skills, _hooks, _agent, _place in agents for name in SKILLS),
        *(Hook(hooks, hook_command(program.path, agent), program, place)
          for _skills, hooks, agent, place in agents),
    ]


def _target(options: argparse.Namespace, file: registry.UserFile) -> tuple[str, Path]:
    """Return the name, or "" when it is not registered, and the folder of the vault."""
    vaults = file.vaults()
    enclosing, is_framework = registry._enclosing_vault(Path.cwd().resolve(), vaults)
    if options.vault is not None:
        for vault in vaults:
            if vault.name == options.vault:
                return vault.name, vault.path
        path = Path(options.vault)
        if not vaultlib._has_loreloom_table(path):
            file.require(options.vault)  # It names the registered vaults in its error.
    elif enclosing is not None and not is_framework:
        path = enclosing
    elif len(vaults) > 1:
        names = ", ".join(vaultlib.one_line(vault.name) for vault in vaults)
        raise vaultlib.ToolError(
            f"which vault do you mean? The registered vaults: {names}. Run the command in the "
            "folder of the vault, or name it with `loreloom --vault NAME install`")
    else:
        path = VAULT
    path = path.resolve()
    own = registry.identity(path)
    # The vault that is here now comes before an older one that had this folder.
    names = [vault.name for vault in vaults if registry._Vault(
        vault.path, "", vault.identity).is_at(path, own)]
    names += [vault.name for vault in vaults if vault.path.resolve() == path]
    return names[0] if names else "", path


def _name_lost_names(
    before: tuple[registry.RegisteredVault, ...], after: tuple[registry.RegisteredVault, ...]
) -> None:
    """Name each short repository name that a new work vault turns off."""
    if any(vault.kind == "work" for vault in before) or not any(
            vault.kind == "work" for vault in after):
        return
    for vault in after:
        names = [name for name in vault.repositories if "/" not in name]
        if vault.kind == "personal" and names:
            print(
                f"note: while a work vault is registered, these short names of "
                f"{vaultlib.one_line(vault.name)} select no vault: "
                f"{', '.join(map(vaultlib.one_line, names))}. List the full name of each "
                "repository, such as git.example.com/team/repository", flush=True)


def _change_vaults(
    options: argparse.Namespace, record: Record, file: registry.UserFile, *, save: bool = True
) -> bool:
    """Add the vault to the user file, or remove it. Return False without a change.

    Without `save`, this only finds what is wrong, before anything is written.
    """
    before, earlier = file.vaults(), copy.deepcopy(file.data)
    name, path = _target(options, file)
    if options.uninstall and not name:
        return False
    file.refresh()  # The last known values count when a folder is missing one day.
    if options.uninstall:
        file.remove(name)
    elif not vaultlib._has_loreloom_table(path):
        raise vaultlib.ToolError(
            f"{path.as_posix()} is not a vault: its pyproject.toml has no settings "
            "in a [tool.loreloom] table")
    elif registry.identity(path).text == registry.PUBLIC_FRAMEWORK:
        raise vaultlib.ToolError(
            "this is the public Loreloom framework, and not a vault. Create your own "
            "repository from it, and run the command there")
    else:
        name = file.add(path)
    if not save or file.data == earlier:
        return False
    record.save()  # An item that no record can list could never be removed later.
    file.save()
    if options.uninstall:
        print(f"removed: the vault {vaultlib.one_line(name)}")
        return True
    _name_lost_names(before, file.vaults())
    entry, old = file.data["vaults"][name], earlier.get("vaults", {}).get(name, {})
    if old.get("local_repositories") and "local_repositories" not in entry:
        print(f"note: the address of {vaultlib.one_line(name)} changed, so no repository is tied "
              "to it any more. Run `loreloom vaults tie` in each one again")
    if entry != old:
        kind = registry.vault_config(path).kind
        print(f"registered: the {kind} vault {vaultlib.one_line(name)}")
    return True


def _steps(
    vaults: tuple[registry.RegisteredVault, ...], record: Record
) -> list[tuple[str, str, Callable[[], bool]]]:
    """Return each item to make, and each recorded item that no vault needs."""
    wanted = {str(item.path): item for item in _wanted_items(vaults)}
    # An older installer listed the user file as an item. It is not one any more.
    record.items.pop(str(vaultlib.user_config_dir() / vaultlib.CONFIG_FILE), None)
    return [
        ("made", path, partial(_make, item, record)) for path, item in wanted.items()
    ] + [
        ("removed", path, partial(_undo, item, record))
        for path, item in record.items.items() if path not in wanted]


def run(options: argparse.Namespace) -> int:
    folder = vaultlib.user_config_dir()
    record = Record()
    if os.path.lexists(folder) and not folder.is_dir():
        record.save()  # It names the problem.
    _change_vaults(options, record, registry.user_file(folder), save=False)
    with registry.user_lock(folder):  # Another command can have changed both files.
        return _run(options, Record(), registry.user_file(folder))


def _run(options: argparse.Namespace, record: Record, file: registry.UserFile) -> int:
    is_changed = _change_vaults(options, record, file)
    vaults = file.vaults()
    changed: list[str] = []
    skipped = 0
    for done, path, step in _steps(vaults, record):
        shown = vaultlib.one_line(Path(path).as_posix())
        try:
            if step():
                print(f"{done}: {shown}")
                changed.append(path)
        except (Skipped, OSError, ValueError) as error:
            print(f"skipped: {shown}: {vaultlib.first_line(error)}", file=sys.stderr)
            skipped += 1
    if options.uninstall:
        file.remove_empty()
    record.close()
    if skipped:
        print(f"{skipped} item(s) stay as they are. Look at each one.", file=sys.stderr)
    elif not changed and not is_changed:
        print("Nothing to change.")
    if not options.uninstall:
        folder = launcher_path().parent
        if str(folder) not in os.environ.get("PATH", "").split(os.pathsep):
            print(f"note: add {folder.as_posix()} to PATH to run `loreloom` by its name")
        if str(Path.home() / CODEX_HOOKS) in changed:
            print(
                "note: Codex may ask you to trust the new session hook. "
                "It does not run before you agree."
            )
        for vault in vaults:
            if not vault.path.is_dir():
                name = shlex.quote(vaultlib.one_line(vault.name))
                print(f"note: the folder of the vault {name} is missing, and other vaults cannot "
                      "use its repositories. When it does not come back, run `loreloom --vault "
                      f"{name} install --uninstall`")
        old = [vaultlib.one_line(vault.name) for vault in vaults
               if vault.path.is_dir() and not _knows_vaults(vault.path)]
        if old:
            print(f"note: {', '.join(old)} has an older Loreloom that knows only one vault, so "
                  "its tools do not run. Update it")
        if _misses_antigravity(vaults):
            print(f"note: Antigravity is not connected, because {(Path.home() / ANTIGRAVITY).as_posix()} "
                  "is missing. Start Antigravity one time, and run this command again")
    return vaultlib.EXIT_CLASH if skipped else vaultlib.EXIT_OK


def add_commands(commands: Any) -> None:
    parser = commands.add_parser(
        "install",
        help="connect the coding agents of this computer to this vault",
        description=(
            "Register the vault of this folder. Link the recall, handoff, and pickup skills "
            "for each agent that a registered vault names, add the session hook to its "
            "settings, and write the `loreloom` launcher. A file that the installer did not "
            "make stays as it is."
        ),
    )
    parser.add_argument(
        "--vault", metavar="NAME", default=argparse.SUPPRESS,
        help="a name in `loreloom vaults`, or the folder of a vault",
    )
    parser.add_argument(
        "--uninstall", action="store_true",
        help="remove this vault from the list, and each item that no other vault needs",
    )
    parser.set_defaults(run=run)
