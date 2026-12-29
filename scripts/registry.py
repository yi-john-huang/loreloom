"""Say which repository a folder or an address means, and what a vault is for.

Two addresses mean the same repository when they have the same identity, such as
`github.com/owner/vault`. An identity never holds a user name, a token, or a query.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import stat
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import IO, Any, NamedTuple
from urllib.parse import unquote, urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

if __package__:
    from . import vaultlib
else:
    import vaultlib

PUBLIC_FRAMEWORK = "github.com/yi-john-huang/loreloom"
STANDARD_PORTS = {"https": 443, "ssh": 22}
# A full host name holds a dot. A last part with a hyphen, as in github.com-work, is
# an SSH host alias and not a domain.
_HOST_RE = re.compile(
    r"(?:[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?\.)+(?:xn--[a-z0-9-]+|[a-z0-9]+)")
_PATH_RE = re.compile(r"(?!\.\.?(?:/|\Z))[\w.~+-]+(?:/(?!\.\.?(?:/|\Z))[\w.~+-]+)*", re.ASCII)
_SCP_RE = re.compile(r"(?:[^/:]*@)?([^/:@\[\]]+):(.*)")


class Identity(NamedTuple):
    """`host[:port]/path` of a remote repository, or the path of a local Git folder."""

    text: str
    is_remote: bool


class _Address(NamedTuple):
    scheme: str
    host: str
    port: int | None
    path: str


def _split(address: str) -> _Address | None:
    """Split an HTTPS or SSH address. The user name is dropped.

    A query of an HTTPS address is dropped too. In an SSH address, `?` and `#` are part of
    the path that Git asks for, so they stay, and such a path has no identity.
    """
    if not address.isprintable() or re.search(r"[\s\\]", address):
        return None
    if "://" not in address:
        found = _SCP_RE.fullmatch(address)
        return _Address("ssh", found[1].lower(), None, found[2]) if found else None
    try:
        parts = urlsplit(address)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in STANDARD_PORTS:
        return None
    if parts.scheme == "ssh" and re.search(r"[?#]", address):
        return None
    return _Address(parts.scheme, parts.hostname or "", port, unquote(parts.path))


def _identity(host: str, port: int | None, path: str) -> str | None:
    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    if port is not None and not 0 < port < 65536:
        return None
    if not _HOST_RE.fullmatch(host) or not _PATH_RE.fullmatch(path):
        return None
    return f"{host}{'' if port is None else f':{port}'}/{path.lower()}"


def address_identity(address: str) -> str | None:
    """Return the identity of a Git address, or None when it names no known repository."""
    parts = _split(address)
    if parts is None:
        return None
    scheme, host, port, path = parts
    if (scheme, host, port) == ("ssh", "ssh.github.com", 443):
        host, port = "github.com", None
    return _identity(host, None if port == STANDARD_PORTS[scheme] else port, path)


def setting_identity(value: str, key: str) -> str:
    """Read `host[:port]/path` from a setting. A wrong value is an error.

    The message does not repeat the value, because it can hold a token.
    """
    found = re.fullmatch(r"([^/:]+)(?::(\d{1,5}))?/(.+)", value.strip())
    identity = None
    if found:
        host, port = found[1].lower(), int(found[2]) if found[2] else None
        if (host, port) == ("ssh.github.com", 443):
            host, port = "github.com", None
        identity = _identity(host, port, found[3])
    if identity is None:
        raise vaultlib.ToolError(
            f"{key} must be a repository such as git.example.com/team/repository: the full "
            "name of the host and the path, without https://, a user name, or a query"
        )
    return identity


def private_identity(value: str) -> str:
    """Read `private_remote`, or return "" when it is not set.

    Only this setting has the short form `owner/repository`. It means github.com.
    """
    value = value.strip()
    if not value:
        return ""
    if re.fullmatch(r"[\w-]+/[^/]+", value, re.ASCII):
        value = f"github.com/{value}"
    return setting_identity(value, "tool.loreloom.handoffs.private_remote")


def _main_origin(common: Path) -> str:
    """Return the fetch address of the main worktree. A linked one can have its own.

    A failure of Git is an error. It must not look like a repository without an address.
    """
    found = vaultlib.run_git(common, f"--git-dir={common}", "remote", "get-url", "origin")
    if found.returncode and "No such remote" not in found.stderr:
        raise vaultlib.git_failed(found)
    return found.stdout.strip()


def _top_folder(folder: Path) -> Path | None:
    """Return the top folder of a worktree, or None outside of one."""
    found = vaultlib.run_git(folder, "rev-parse", "--show-toplevel")
    if found.returncode == 0:
        return Path(found.stdout.removesuffix("\n"))
    if "must be run in a work tree" in found.stderr or (
            vaultlib._common_git_folder(folder) is None):
        return None
    raise vaultlib.git_failed(found)


def identity(folder: Path) -> Identity:
    """Return the identity of the repository of a folder.

    It is local without `origin`, and also when the tool cannot see which repository
    `origin` means: a path, or an SSH host alias.
    """
    common = vaultlib._common_git_folder(folder)  # Every worktree shares it.
    if common is None:
        return Identity(folder.resolve().as_posix(), False)
    remote = address_identity(_main_origin(common))
    return Identity(remote, True) if remote else Identity(common.as_posix(), False)


def short_name(folder: Path) -> str | None:
    """Name the repository of a folder: from origin, else the main folder.

    Return None outside a repository.
    """
    common = vaultlib._common_git_folder(folder)  # Every worktree shares it.
    if common is None:
        return None
    name = vaultlib.origin_name(_main_origin(common))
    if name:
        return name
    return common.parent.name if common.name == ".git" else common.name.removesuffix(".git")


def origin_addresses(folder: Path) -> list[str]:
    """Return every fetch and push address of origin, as Git uses it in this folder.

    The list is empty when Git cannot show both kinds, so nobody trusts a part of them.
    """
    addresses = []
    for direction in ((), ("--push",)):
        shown = vaultlib.run_git(folder, "remote", "get-url", *direction, "--all", "origin")
        if shown.returncode or not shown.stdout.strip():
            return []
        addresses += shown.stdout.removesuffix("\n").split("\n")
    return addresses


def remote_problem(private_remote: str, folder: Path) -> str | None:
    """Say why Git must not contact origin from this folder, or return None.

    The check needs no network. The answer never holds an address.
    """
    declared = private_identity(private_remote)
    addresses = origin_addresses(folder)
    found = [address_identity(address) for address in addresses]
    if PUBLIC_FRAMEWORK in (declared, *found):
        return "the public Loreloom framework is never a private remote"
    if not declared:
        return "private_remote is not set"
    if not addresses:
        return "origin has no address"
    host = declared.partition("/")[0].partition(":")[0]
    for address, name in zip(addresses, found):
        if name == declared:
            continue
        parts = _split(address)
        if parts and parts.scheme == "ssh" and parts.host != host:
            return (
                "origin has an SSH address with another host than private_remote; when it is "
                "an SSH host alias, use the real host name"
            )
        return "origin has an address that is not the repository in private_remote"
    return None


# --- The settings of a vault ----------------------------------------------------------

KINDS = ("personal", "work")
AGENTS = ("claude-code", "codex", "antigravity")
TRACKER_RULES = ("optional", "required")
STAGES = ("plan", "requirements", "design", "build", "test", "release", "operate")
RESERVED_LABELS = ("agent", "owner")  # `reviewed_by` gives them another meaning.


class Component(NamedTuple):
    """A repository, or one folder in it. All identities mean the same repository."""

    product: str
    name: str
    repositories: tuple[str, ...]
    folder: str  # Relative to the top folder, or "" for the whole repository.


class VaultConfig(NamedTuple):
    """The settings that say what a vault is for."""

    kind: str = "personal"
    agents: tuple[str, ...] = ("claude-code", "codex")
    reviewers: tuple[str, ...] = ()
    tracker: str = "optional"
    products: tuple[str, ...] = ()
    components: tuple[Component, ...] = ()
    repositories: tuple[str, ...] = ()  # Each listed repository: an identity, or a short name.


_TABLE = "tool.loreloom"


def _wrong(key: str, value: Any, need: str) -> vaultlib.ToolError:
    """Say which setting has which wrong value, and what it must be.

    A value with a slash can be an address, and an address can hold a token.
    """
    shown = _shown(json.dumps(value, ensure_ascii=False, default=str))
    return vaultlib.ToolError(
        f"{vaultlib.one_line(key)} in pyproject.toml is {shown[:80]}; it must be {need}")


def _shown(text: str) -> str:
    """Render a text of the settings, but not one that can be an address with a token."""
    is_address = re.search(r"://|@.*[:/]|/.*[#?]|[#?].*/", text, re.DOTALL)
    return "an address" if is_address else vaultlib.one_line(text)


def _table(parent: dict[str, Any], key: str, name: str) -> dict[str, Any]:
    table = parent.get(name, {})
    if not isinstance(table, dict):
        raise _wrong(f"{key}.{name}".lstrip("."), table, "a table")
    return table


def _only(table: dict[str, Any], key: str, *known: str) -> None:
    """Refuse an unknown key. A typing error must not look like a missing setting."""
    for name in table:
        if name not in known:
            raise vaultlib.ToolError(
                f"{vaultlib.one_line(key)} in pyproject.toml has the unknown key "
                f"{_shown(name)}; it can have {' and '.join(known)}")


def _choice(table: dict[str, Any], key: str, name: str, choices: tuple[str, ...]) -> str:
    value = table.get(name, choices[0])
    if not isinstance(value, str) or value not in choices:
        raise _wrong(f"{key}.{name}", value, " or ".join(f'"{choice}"' for choice in choices))
    return value


def is_label(value: Any) -> bool:
    """Say if a text can name a person. An address and a reserved word cannot."""
    return vaultlib.is_name(value) and "@" not in value and (
        value.casefold() not in RESERVED_LABELS)


def _names(
    table: dict[str, Any], name: str, default: tuple[str, ...], check: Callable[[Any], bool],
    need: str,
) -> tuple[str, ...]:
    """Read a list of different names."""
    values, key = table.get(name, list(default)), f"{_TABLE}.{name}"
    if not isinstance(values, list):
        raise _wrong(key, values, f"a list of {need}")
    seen = set()
    for value in values:
        if not check(value):
            raise _wrong(key, value, f"a list of {need}")
        if value.casefold() in seen:
            raise _wrong(key, value, "a list without a name two times")
        seen.add(value.casefold())
    return tuple(values)


def _folder(key: str, value: Any) -> str:
    """Read a folder in a repository. It is written as Git shows it."""
    folder = value.removesuffix("/") if isinstance(value, str) else None
    parts = folder.split("/") if folder else []
    if folder is None or value == "/" or not all(map(vaultlib.is_name, parts)):
        raise _wrong(key, value, 'a folder in the repository, such as "apps/web"')
    return folder


def _component(product: str, name: str, table: dict[str, Any], key: str) -> Component:
    _only(table, key, "repository", "folder")
    if "repository" not in table:
        raise vaultlib.ToolError(
            f"{key}.repository in pyproject.toml is missing; it must be a repository "
            "such as git.example.com/team/repository")
    value = table["repository"]
    addresses = value if isinstance(value, list) else [value]
    if not addresses or not all(isinstance(address, str) for address in addresses):
        raise _wrong(f"{key}.repository", value, "one repository, or a list of its addresses")
    repositories = dict.fromkeys(
        setting_identity(address, f"{key}.repository") for address in addresses)
    return Component(
        product, name, tuple(repositories), _folder(f"{key}.folder", table.get("folder", "")))


def _components(products: dict[str, Any]) -> tuple[Component, ...]:
    """Read every component. One place in a repository belongs to one of them."""
    found: list[Component] = []
    for product in products:
        key = f"{_TABLE}.products"
        if not vaultlib.is_name(product):
            raise _wrong(key, product, "tables with a plain name")
        table, key = _table(products, key, product), f"{key}.{product}"
        _only(table, key, "components")
        components, key = _table(table, key, "components"), f"{key}.components"
        for name in components:
            if not vaultlib.is_name(name):
                raise _wrong(key, name, "tables with a plain name")
            found.append(_component(
                product, name, _table(components, key, name), f"{key}.{name}"))
    return _with_all_addresses(found)


def _with_all_addresses(components: list[Component]) -> tuple[Component, ...]:
    """Give each component every address of its repository, and refuse a place with two.

    A list of addresses means one repository, for each component that names one of them.
    """
    same: list[set[str]] = []
    for component in components:
        own = set(component.repositories)
        for group in [group for group in same if group & own]:
            own |= group
            same.remove(group)
        same.append(own)
    owners: dict[tuple[str, str], str] = {}
    found = []
    for component in components:
        group = next(group for group in same if component.repositories[0] in group)
        here = f"{component.product}.components.{component.name}"
        other = owners.setdefault((min(group), component.folder), here)
        if other != here:
            raise vaultlib.ToolError(
                f"{_TABLE}.products.{other} and {_TABLE}.products.{here} in pyproject.toml "
                "have the same repository and folder; one place belongs to one component")
        others = sorted(group.difference(component.repositories))
        found.append(component._replace(repositories=(*component.repositories, *others)))
    return tuple(found)


def _listed(
    table: dict[str, Any], kind: str, components: tuple[Component, ...]
) -> tuple[str, ...]:
    """Return every listed repository. Only a personal vault can use a short name.

    `vaultlib.handoff_settings` names the other wrong values of a personal vault.
    """
    key = f"{_TABLE}.handoffs.repositories"
    values = _table(table, _TABLE, "handoffs").get("repositories", [])
    is_work = kind == "work"
    if not isinstance(values, list):
        if is_work:
            raise _wrong(key, values, "a list of repositories")
        values = []
    found = []
    for value in values:
        if vaultlib.is_name(value) and not is_work:
            found.append(value)
        elif isinstance(value, str) and "/" in value:
            found.append(setting_identity(value, key))
        elif is_work:
            raise _wrong(key, value, "a list such as git.example.com/team/repository")
    return tuple(dict.fromkeys(
        found + [name for component in components for name in component.repositories]))


def vault_config(checkout: Path) -> VaultConfig:
    """Read what a vault is for. A wrong value is an error, never a default."""
    try:
        text = (checkout / "pyproject.toml").read_text(encoding="utf-8")
    except FileNotFoundError:
        return VaultConfig()
    except (OSError, UnicodeError) as error:
        raise vaultlib.ToolError(
            f"cannot read pyproject.toml of the vault: {error.__class__.__name__}") from None
    try:
        project = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise vaultlib.ToolError(
            f"pyproject.toml of the vault is not valid: {vaultlib.one_line(str(error))}") from None
    table = _table(_table(project, "", "tool"), "tool", "loreloom")
    kind = _choice(table, _TABLE, "kind", KINDS)
    known = " or ".join(f'"{agent}"' for agent in AGENTS)
    agents = _names(table, "agents", AGENTS[:2], AGENTS.__contains__, known)
    if not agents:
        raise _wrong(f"{_TABLE}.agents", [], f"a list with at least one of {known}")
    reviewers = _names(
        table, "reviewers", (), is_label,
        'plain names without "@"; "agent" and "owner" are reserved')
    if kind == "work" and not reviewers:
        raise _wrong(f"{_TABLE}.reviewers", [], "a list with at least one name in a work vault")
    work_items = _table(table, _TABLE, "work_items")
    _only(work_items, f"{_TABLE}.work_items", "tracker")
    products = _table(table, _TABLE, "products")
    components = _components(products)
    return VaultConfig(
        kind, agents, reviewers,
        _choice(work_items, f"{_TABLE}.work_items", "tracker", TRACKER_RULES),
        tuple(products), components, _listed(table, kind, components))


def is_person(config: VaultConfig, reviewer: Any) -> bool:
    """Say if `reviewed_by` names a person: the owner, or a reviewer of a work vault."""
    return reviewer in (config.reviewers if config.kind == "work" else ("owner",))


def is_protected(metadata: dict[str, Any], config: VaultConfig) -> bool:
    """Say if only a person may change this Wiki page."""
    return metadata.get("status") == "evergreen" or is_person(config, metadata.get("reviewed_by"))


def review_problem(metadata: dict[str, Any], config: VaultConfig) -> str:
    """Say which wrong reviewer a Wiki page has, or return ""."""
    reviewer = metadata.get("reviewed_by")
    if isinstance(reviewer, str) and reviewer != "agent" and not is_person(config, reviewer):
        need = "agent or a listed reviewer" if config.kind == "work" else "agent or owner"
        return f'reviewed_by is "{vaultlib.one_line(reviewer)}"; it must be {need}'
    if config.kind == "work" and metadata.get("status") == "evergreen" and (
            not is_person(config, reviewer)):
        return "status evergreen needs a listed reviewer in reviewed_by in a work vault"
    return ""


def _in_repository(
    config: VaultConfig, is_it: Callable[[str], bool]
) -> list[Component]:
    """Return the components of one repository."""
    return [component for component in config.components
            if any(map(is_it, component.repositories))]


def caller_component(config: VaultConfig, folder: Path) -> Component | None:
    """Return the component of a folder. The longest folder in a repository wins."""
    top, own = _top_folder(folder), identity(folder)
    if top is None or not own.is_remote:
        return None
    place = f"{folder.resolve().relative_to(top.resolve()).as_posix()}/"
    found = [
        component for component in _in_repository(config, own.text.__eq__)
        if not component.folder or place.startswith(f"{component.folder}/")]
    return max(found, key=lambda component: len(component.folder), default=None)


def component_of(config: VaultConfig, repository: str) -> Component | None:
    """Return the only component of a repository that a handoff names, or None.

    An old handoff has only the last part of the address.
    """
    found = _in_repository(config, _is_named(repository))
    return found[0] if len(found) == 1 else None


def _is_named(repository: str) -> Callable[[str], bool]:
    """Compare identities with a full name, or with the last part of one."""
    wanted = repository.casefold()
    return lambda known: wanted == (known if "/" in wanted else known.rpartition("/")[2])


def is_other_address(config: VaultConfig, repository: str, folder: Path) -> bool:
    """Say if the settings give the repository of a folder also the recorded name."""
    own = identity(folder).text
    return any(own in component.repositories
               for component in _in_repository(config, _is_named(repository)))


def unknown_place(config: VaultConfig, product: str | None, component: str | None) -> str:
    """Say which product or component is not in the settings, or return ""."""
    if product and product.casefold() not in map(str.casefold, config.products):
        return f'the settings have no product "{vaultlib.one_line(product)}"'
    if component and not any(
            component.casefold() == known.name.casefold()
            and (not product or product.casefold() == known.product.casefold())
            for known in config.components):
        place = f' of "{vaultlib.one_line(product)}"' if product else ""
        return f'the settings have no component "{vaultlib.one_line(component)}"{place}'
    return ""


# --- The vaults of this computer ------------------------------------------------------

_HEADER = "# Loreloom writes this file. It keeps every value, and no comment.\n"
_LOCK_SECONDS = 10
_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")


class RegisteredVault(NamedTuple):
    """One vault of the user file, with its present settings or the last known ones."""

    name: str
    path: Path
    kind: str
    agents: tuple[str, ...]
    repositories: tuple[str, ...]
    local_repositories: tuple[str, ...]  # Local identities that a person tied to it.
    identity: str  # Of the repository of the vault itself, or "" when an old file has none.
    problem: str  # Why these are the last known values, or "".


def _toml_key(key: str) -> str:
    return key if _BARE_KEY_RE.fullmatch(key) else _toml_value(key)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, list):
        return f"[{', '.join(map(_toml_value, value))}]"
    if isinstance(value, dict):
        rows = (f"{_toml_key(key)} = {_toml_value(item)}" for key, item in value.items())
        return f"{{{', '.join(rows)}}}"
    return value.isoformat() if hasattr(value, "isoformat") else repr(value)


def _toml_text(table: dict[str, Any], place: tuple[str, ...] = ()) -> str:
    """Render what tomllib reads. Python has no writer for TOML."""
    rows = [f"[{'.'.join(map(_toml_key, place))}]"] if place else []
    rows += [f"{_toml_key(key)} = {_toml_value(value)}"
             for key, value in table.items() if not isinstance(value, dict)]
    parts = ["".join(f"{row}\n" for row in rows)] if rows else []
    parts += [_toml_text(value, (*place, key))
              for key, value in table.items() if isinstance(value, dict)]
    return "\n".join(parts)


def _comparable(table: dict[str, Any]) -> str:
    """Render values without their order. Unlike `==`, it also accepts nan."""
    return json.dumps(table, sort_keys=True, default=repr)


class UserFile:
    """`config.toml` in the settings folder of the user. It names every vault."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / vaultlib.CONFIG_FILE
        self._raw: bytes | None = None
        try:
            self._raw = self.path.read_bytes()
            self._written = tomllib.loads(self._raw.decode("utf-8"))
        except FileNotFoundError:
            if any(place.is_symlink() and not place.exists() for place in (self.path, folder)):
                raise self._damaged("it is a link to a file that is missing") from None
            self._written = {}
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
            raise self._damaged(vaultlib.first_line(error)) from None
        self.data = copy.deepcopy(self._written)
        # The file of an older version names one vault. That version knew no other kind.
        old = self.data.pop("vault", None)
        self.is_old = old is not None
        self._check(old)
        if old and not any(Path(old) == Path(entry["path"]) for entry in self._entries().values()):
            self._put(Path(old), {"path": old, "kind": KINDS[0]})

    def _damaged(self, reason: str) -> vaultlib.ToolError:
        return vaultlib.ToolError(
            f"cannot use {vaultlib.to_posix(self.path)}: {reason}. Correct it, or remove it "
            "and run `loreloom install` in each vault again")

    def _check(self, old: Any) -> None:
        """Refuse a wrong value. A vault that nobody sees could mix two vaults."""
        if not isinstance(old, (str, type(None))):
            raise self._damaged("vault must be a path")
        if "person" in self.data and not is_label(self.data["person"]):
            raise self._damaged("person must be a plain name")
        vaults = self.data.get("vaults", {})
        if not isinstance(vaults, dict):
            raise self._damaged("vaults must be a table")
        for name, entry in vaults.items():
            key = f"vaults.{vaultlib.one_line(name)}"
            if not isinstance(entry, dict):
                raise self._damaged(f"{key} must be a table")
            path = entry.get("path")
            if not isinstance(path, str) or not path or "\0" in path:
                raise self._damaged(f"{key}.path must be a path")
            if entry.get("kind") not in KINDS:
                raise self._damaged(f"{key}.kind must be {' or '.join(KINDS)}")
            if not isinstance(entry.get("identity", ""), str):
                raise self._damaged(f"{key}.identity must be a text")
            for part in ("agents", "repositories", "local_repositories"):
                values = entry.get(part, [])
                if not isinstance(values, list) or not all(
                        isinstance(value, str) for value in values):
                    raise self._damaged(f"{key}.{part} must be a list of texts")

    def _entries(self) -> dict[str, dict[str, Any]]:
        return self.data.get("vaults", {})

    @property
    def person(self) -> str:
        """Return the label of the person who uses this computer, or ""."""
        return self.data.get("person", "")

    def vaults(self) -> tuple[RegisteredVault, ...]:
        found = []
        for name, entry in self._entries().items():
            path, problem = Path(entry["path"]), ""
            values = {part: tuple(entry.get(part, ()))
                      for part in ("agents", "repositories", "local_repositories")}
            kind = entry["kind"]
            if not vaultlib._has_loreloom_table(path):
                problem = "its folder is not a vault" if path.is_dir() else "its folder is missing"
            else:
                try:
                    config, own = vault_config(path), identity(path)
                except vaultlib.ToolError as error:
                    problem = str(error)
                else:
                    if _Vault(path, "", entry.get("identity", "")).is_at(path.resolve(), own):
                        kind = config.kind
                        values |= {"agents": config.agents, "repositories": config.repositories}
                    else:  # Another vault can have the folder now, with other owners.
                        problem = ("its folder has another repository address than before; run "
                                   "`loreloom install` in the folder of this vault")
            found.append(RegisteredVault(
                name, path, kind, **values, identity=entry.get("identity", ""), problem=problem))
        return tuple(found)

    def require(self, name: str) -> dict[str, Any]:
        if name not in self._entries():
            known = ", ".join(map(vaultlib.one_line, self._entries())) or "none"
            raise vaultlib.ToolError(
                f"no vault has the name {vaultlib.one_line(name)}. The registered vaults: {known}")
        return self._entries()[name]

    def add(self, checkout: Path) -> str:
        """Add a vault, or bring its values up to date. Return its name.

        Two folders with the same repository are one vault, and the later one counts.
        """
        checkout, config = checkout.resolve(), vault_config(checkout)
        found, entries = identity(checkout), self._entries()
        # First the vault that was registered, then one with the same Git folder, and then
        # the folder: its address changed, or another vault has it now.
        same = [name for name, entry in entries.items() if entry.get("identity") == found.text]
        same += [name for name, entry in entries.items()
                 if not (found.is_remote and entry.get("identity"))
                 and _identity_at(Path(entry["path"])) == found.text]
        same += [name for name, entry in entries.items()
                 if Path(entry["path"]).resolve() == checkout]
        for name in same[:1]:  # A tie never goes over to another repository.
            entry = entries[name]
            if not _Vault(Path(entry["path"]), "", entry.get("identity", "")).is_at(
                    checkout, found):
                entry.pop("local_repositories", None)
        return self._put(checkout, {
            "path": checkout.as_posix(), "kind": config.kind, "agents": list(config.agents),
            "repositories": list(config.repositories), "identity": found.text,
        }, *same[:1])

    def remove(self, name: str) -> None:
        del self._entries()[name]
        if not self._entries():
            del self.data["vaults"]

    def _put(self, checkout: Path, values: dict[str, Any], name: str = "") -> str:
        entries = self.data.setdefault("vaults", {})
        if not name:
            used, first = {known.casefold() for known in entries}, checkout.name or "vault"
            name, number = first, 1
            while name.casefold() in used:
                number += 1
                name = f"{first}-{number}"
        entries.setdefault(name, {}).update(values)
        return name

    def refresh(self) -> None:
        """Write down the present values, for the day when a folder is missing."""
        for vault in self.vaults():
            if not vault.problem:
                self._entries()[vault.name] |= {
                    "kind": vault.kind, "agents": list(vault.agents),
                    "repositories": list(vault.repositories),
                    "identity": identity(vault.path).text}

    def save(self) -> None:
        if self.data == self._written:
            return
        text = _HEADER + _toml_text(self.data)
        if _comparable(tomllib.loads(text)) != _comparable(self.data):
            raise self._damaged("a value in it cannot be written again")
        place, data = self.path.resolve(), text.encode("utf-8")  # A link to the file stays.
        try:
            mode = 0o600 if self._raw is None else stat.S_IMODE(place.stat().st_mode)
            vaultlib.exchange_file(place, self._raw, data, mode)
        except OSError as error:
            raise vaultlib.ToolError(
                f"cannot write {vaultlib.to_posix(self.path)}: {error.strerror}") from None
        except vaultlib.FileChanged:
            raise vaultlib.ToolError(
                f"another program changed {vaultlib.to_posix(self.path)} at the same time; run "
                "this again", vaultlib.EXIT_CLASH) from None
        self._raw, self._written = data, copy.deepcopy(self.data)

    def remove_empty(self) -> None:
        """Remove the file when it holds nothing and this tool wrote it. A link stays."""
        if not self.data and self._raw == _HEADER.encode() and not self.path.is_symlink():
            with contextlib.suppress(OSError, vaultlib.FileChanged):
                vaultlib.exchange_file(self.path, self._raw, None)


def user_file(folder: Path) -> UserFile:
    """Read which vaults this computer has. A damaged file is an error."""
    return UserFile(folder)


def _open_lock(folder: Path) -> IO[str]:
    """Lock the settings folder of the user. Closing the file ends the lock."""
    lock, end = folder / "config.lock", time.monotonic() + _LOCK_SECONDS
    while True:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            stream = open(lock, "a", encoding="utf-8")
        except OSError as error:
            raise vaultlib.ToolError(
                f"cannot write in {vaultlib.to_posix(folder)}: {error.strerror}") from None
        with contextlib.suppress(OSError):
            vaultlib._lock(stream)
            # The last command removes the file, and then this lock would protect nothing.
            if os.path.samestat(os.fstat(stream.fileno()), os.stat(lock)):
                return stream
        stream.close()
        if time.monotonic() > end:
            raise vaultlib.ToolError(
                "another loreloom command changes the list of the vaults; try again")
        time.sleep(0.05)


@contextlib.contextmanager
def user_lock(folder: Path) -> Iterator[None]:
    """Let one command at a time change what this computer has. It leaves no empty folder."""
    with _open_lock(folder) as stream:
        try:
            yield
        finally:
            if not os.path.lexists(folder / vaultlib.CONFIG_FILE):
                with contextlib.suppress(OSError):
                    if not os.fstat(stream.fileno()).st_size:
                        (folder / "config.lock").unlink()
                    folder.rmdir()


@contextlib.contextmanager
def changed_user_file(folder: Path) -> Iterator[UserFile]:
    """Give the file to one command at a time, and write it at the end of the block."""
    with user_lock(folder):
        found = UserFile(folder)
        yield found
        found.save()


# --- One vault for each command -------------------------------------------------------


class Selection(NamedTuple):
    """The vault of one command."""

    checkout: Path  # Its Wiki pages and its settings.
    home: Path  # The folder that holds `Handoffs/`. A linked worktree can use the main one.
    reason: str
    is_inside: bool  # The calling folder is in a checkout of this vault.
    has_short_names: bool  # A repository name without a host counts.
    local_repositories: tuple[str, ...]
    vaults: tuple[RegisteredVault, ...]  # Every vault that this computer knows.
    knows_all: bool  # The user file could be read.
    person: str  # The label of the person who uses this computer, or "".

    def settings(self) -> vaultlib.HandoffSettings:
        return replace(vaultlib.handoff_settings(self.checkout), vault=self.home)


class _Vault(NamedTuple):
    """A vault that somebody names, or that the user file has."""

    path: Path
    label: str
    identity: str = ""
    problem: str = ""

    def is_at(self, checkout: Path, own: Identity) -> bool:
        """Say if this is the vault of a checkout, also as another clone or worktree.

        The folder alone is not enough: another vault can have it now. Without an address
        on both sides, nobody can see that, so the folder decides.
        """
        if self.path.resolve() == checkout and not (own.is_remote or _is_address(self.identity)):
            return True
        if self.path.resolve() == checkout and not self.identity:
            return True  # An old file does not say it.
        known = self.identity or _identity_at(self.path)
        return bool(known) and own.text == known


def _is_address(known: str) -> bool:
    """Say if an identity is one of a remote repository, and not a local folder."""
    return bool(known) and not Path(known).is_absolute()


def _identity_at(path: Path) -> str:
    """Return the identity of a folder, or "" when it is missing or Git cannot read it.

    `UserFile.vaults` names that problem. It must not stop the other vaults.
    """
    try:
        return identity(path).text if path.is_dir() else ""
    except vaultlib.ToolError:
        return ""


def _enclosing_vault(
    folder: Path, vaults: Iterable[RegisteredVault] = ()
) -> tuple[Path | None, bool]:
    """Return the vault checkout of a folder, and if it is the public framework.

    In a Git repository, only its top folder counts. So a repository in the folder of a
    vault is not the vault. A checkout can also belong to a vault without having its
    settings: the branch of the handoffs has none, and a file can be damaged. Then the
    main worktree or the list of the registered vaults says which vault it is.
    """
    common = vaultlib._common_git_folder(folder)
    if common is None:
        registered = {vault.path.resolve() for vault in vaults}
        return next((place for place in (folder, *folder.parents)
                     if vaultlib._has_loreloom_table(place) or place in registered), None), False
    top, own = _top_folder(folder), identity(folder)
    main = common.parent if common.name == ".git" else None
    for checkout in (top.resolve() if top else None, main):
        if checkout is not None and vaultlib._has_loreloom_table(checkout):
            return checkout, own.text == PUBLIC_FRAMEWORK
    place = top.resolve() if top else main
    mine = next((vault.path.resolve() for vault in vaults if vault.path.resolve() in (place, main)
                 or _Vault(vault.path, "", vault.identity).is_at(place or common, own)), None)
    return mine, False


def _home(checkout: Path) -> Path:
    """Return the worktree whose `Handoffs/` this checkout uses: its own, or the main one."""
    common = vaultlib._common_git_folder(checkout)
    if common is None or os.path.lexists(checkout / vaultlib.HANDOFFS_FOLDER):
        return checkout
    is_shared = common.name == ".git" and os.path.lexists(
        common.parent / vaultlib.HANDOFFS_FOLDER)
    return common.parent if is_shared else checkout


def _named(
    option: str | None, environment: Mapping[str, str], vaults: Iterable[RegisteredVault]
) -> tuple[list[tuple[str, _Vault]], vaultlib.ToolError | None]:
    """Return what the option and the variable name, each with its source.

    The second part says what is wrong with the variable. It counts only when somebody
    needs the variable.
    """
    registered = {vault.name: _Vault(vault.path, vault.name, vault.identity, vault.problem)
                  for vault in vaults}

    def at(path: Path) -> _Vault:
        """A path means the vault that is there now, and not one that was there."""
        place = path.resolve()
        own = _identity_at(place)
        return next((vault for vault in registered.values() if vault.path.resolve() == place
                     and vault.is_at(place, Identity(own, _is_address(own)))),
                    _Vault(place, "another vault"))

    found = []
    if option is not None:
        if option in registered:
            found.append(("--vault", registered[option]))
        elif vaultlib._has_loreloom_table(Path(option)):
            found.append(("--vault", at(Path(option))))
        else:
            known = ", ".join(map(vaultlib.one_line, registered)) or "none"
            raise vaultlib.ToolError(
                f"--vault {vaultlib.one_line(option)} is not the name or the folder of a "
                f"vault. The registered vaults: {known}")
    raw = environment.get(vaultlib.VAULT_ENV)
    if raw:
        if not vaultlib._has_loreloom_table(Path(raw)):
            return found, vaultlib.ToolError(
                f"{vaultlib.VAULT_ENV} points to {vaultlib.to_posix(raw)}, which is not a "
                "vault (no pyproject.toml with a [tool.loreloom] table).")
        found.append((vaultlib.VAULT_ENV, at(Path(raw))))
    return found, None


def _refused(reason: str) -> vaultlib.ToolError:
    return vaultlib.ToolError(f"refused: {reason}", vaultlib.EXIT_REFUSED)


def _full_name(own: Identity) -> str:
    """Say how a vault can list a repository while a short name does not count."""
    if own.is_remote:
        return (f"This repository is {own.text}. While a work vault is registered, only this "
                "full name counts in the list of a vault")
    return ("This repository has no address. While a work vault is registered, tie it to its "
            "vault with `loreloom vaults tie NAME`")


def _lists(vault: RegisteredVault, own: Identity, name: str, has_short_names: bool) -> bool:
    if own.text in (*vault.repositories, *vault.local_repositories):
        return True
    return has_short_names and vault.kind == "personal" and name.casefold() in {
        listed.casefold() for listed in vault.repositories if "/" not in listed}


def select(
    folder: Path, option: str | None = None, *, bot: bool = False, write: bool = False,
    environment: Mapping[str, str] | None = None, config_dir: Path | None = None,
) -> Selection:
    """Choose the one vault of a command, or refuse. Every command gets its vault here.

    The first rule that matches wins: the checkout around the folder, the vault that lists
    the repository, a name, the only registered vault, and the public framework. `option`
    is a registered name or a path. `bot` is set only by start-run and end-run.
    """
    environment = os.environ if environment is None else environment
    folder = folder.resolve()
    directory = vaultlib.user_config_dir(environment) if config_dir is None else config_dir
    try:
        known = user_file(directory)
        vaults, person = known.vaults(), known.person
    except vaultlib.ToolError as error:
        enclosing, is_framework = _enclosing_vault(folder)
        if not bot or enclosing is None or is_framework:
            raise  # A vault that nobody sees could mix two vaults.
        print(f"note: {error}", file=sys.stderr)
        vaults, person, knows_all = (), "", False
    else:
        knows_all = True
        enclosing, is_framework = _enclosing_vault(folder, vaults)
    inside = None if is_framework else enclosing
    has_short_names = all(vault.kind != "work" for vault in vaults)
    named, wrong_name = _named(option, environment, vaults)

    def chosen(checkout: Path, reason: str, is_inside: bool = False) -> Selection:
        config, own = vault_config(checkout), identity(checkout)
        return Selection(
            checkout, _home(checkout), reason, is_inside,
            has_short_names and config.kind == "personal",
            tuple(name for vault in vaults for name in vault.local_repositories
                  if not vault.problem
                  and _Vault(vault.path, "", vault.identity).is_at(checkout, own)),
            vaults, knows_all, person)

    def require_same(checkout: Path, own: Identity, label: str) -> None:
        if wrong_name:
            raise wrong_name
        for source, vault in named:
            if not vault.is_at(checkout, own):
                raise _refused(f"this folder belongs to {label}, and {source} names {vault.label}")

    if inside is not None:
        # The folder of a registered vault can be missing, while a clone of it is here.
        place = inside if inside.is_dir() else folder
        own, name = identity(place), short_name(place) or ""
        mine = [vault for vault in vaults
                if _Vault(vault.path, "", vault.identity).is_at(inside, own)]
        label = mine[0].name if mine else "its own vault"
        require_same(inside, own, label)
        if not vaultlib._has_loreloom_table(inside):
            _require_usable(label, next((vault.problem for vault in mine), "") or "it is damaged")
        # An entry for this folder with an older address is no other vault.
        others = [vault.name for vault in vaults
                  if vault not in mine and vault.path.resolve() != inside
                  and _lists(vault, own, name, has_short_names)]
        if others and not bot:
            raise _refused(f"{label} is a vault, and {', '.join(others)} also lists its "
                           "repository. One repository belongs to one vault")
        return chosen(inside, "current repository", True)

    in_git = vaultlib._common_git_folder(folder) is not None
    own, name = identity(folder), short_name(folder) or ""
    listing = [vault for vault in vaults if _lists(vault, own, name, has_short_names)]
    if len(listing) > 1:
        raise _refused(f"the vaults {', '.join(vault.name for vault in listing)} list this "
                       "repository. One repository belongs to one vault")
    if listing:
        vault = listing[0]
        place = vault.path.resolve()
        known = vault.identity or _identity_at(place)
        require_same(place, Identity(known, _is_address(known)), vault.name)
        _require_usable(vault.name, vault.problem)
        return chosen(place, "listed repository")
    if wrong_name and not named:
        raise wrong_name
    if named:
        source, first = named[0]
        _require_usable(first.label, first.problem)
        return chosen(first.path.resolve(), source)
    if len(vaults) == 1 and vaults[0].kind == "personal":
        _require_usable(vaults[0].name, vaults[0].problem)
        return chosen(vaults[0].path.resolve(), "install record")
    if is_framework and enclosing is not None:
        return chosen(enclosing, "public framework")
    raise _no_vault(directory, vaults, write and in_git and not has_short_names, (
        _full_name(own) if in_git and not has_short_names else ""))


def _require_usable(name: str, problem: str) -> None:
    if problem:
        raise vaultlib.ToolError(f"cannot use the vault {vaultlib.one_line(name)}: {problem}")


def _no_vault(
    directory: Path, vaults: tuple[RegisteredVault, ...], is_refused: bool, hint: str
) -> vaultlib.ToolError:
    code = vaultlib.EXIT_REFUSED if is_refused else vaultlib.EXIT_USAGE
    if vaults:
        names = ", ".join(vaultlib.one_line(vault.name) for vault in vaults)
        return vaultlib.ToolError(
            f"no vault belongs to this folder. The registered vaults: {names}. Name one with "
            f"`loreloom --vault NAME`, or list the repository in its vault. {hint}".rstrip(), code)
    config = vaultlib.to_posix(directory / vaultlib.CONFIG_FILE)
    return vaultlib.ToolError(
        "No vault found. Use one of these:\n"
        f"  1. set {vaultlib.VAULT_ENV} to the vault folder;\n"
        f"  2. run the installer, which records the vault in {config};\n"
        "  3. run the command inside the vault repository.", code)


def require_person(chosen: Selection) -> str:
    """Return the label of the writer in a work vault, or "" in a personal one."""
    if vault_config(chosen.checkout).kind != "work":
        return ""
    if not chosen.person:
        raise vaultlib.ToolError(
            "a work vault needs the name of the writer. Set your label one time with "
            "`loreloom vaults person LABEL`, such as mei; it is not an email address")
    return chosen.person


def read_path(chosen: Selection, path: Path, argument: str) -> bytes:
    """Read a given file, but not one of another vault.

    The check and the reading are about one open file. So a link that changes between
    them cannot give the text of another file.
    """
    try:
        stream = open(path, "rb")
    except OSError as error:
        require_path(chosen, path, argument)  # A refusal comes first.
        raise vaultlib.ToolError(
            f"cannot read {vaultlib.to_posix(path)}: {error.__class__.__name__}") from None
    with stream:
        place, opened = require_path(chosen, path, argument), os.fstat(stream.fileno())
        if stat.S_ISREG(opened.st_mode):  # A pipe has no place, and it is in no vault.
            try:
                is_same = os.path.samestat(opened, place.stat())
            except OSError:
                is_same = False
            if not is_same:
                raise vaultlib.ToolError(
                    f"{argument} changed during this command; try again", vaultlib.EXIT_CLASH)
        return stream.read()


def require_path(chosen: Selection, path: Path, argument: str) -> Path:
    """Refuse a path of another vault, before anybody reads or writes it.

    Return the real place. The message holds no path, because a path can be the title of
    a record.
    """
    try:
        place = path.resolve()  # This follows each link, also to a file that is not there yet.
    except (OSError, RuntimeError):
        raise vaultlib.ToolError(f"{argument} is a link that never ends") from None
    folder = next(parent for parent in (place, *place.parents) if parent.is_dir())
    refused = _refused(f"{argument} belongs to another vault")
    own, here = identity(chosen.checkout), identity(folder)
    enclosing, is_framework = _enclosing_vault(folder, chosen.vaults)
    if enclosing is not None and not is_framework:
        # Outside Git, only the folder of the vault itself says what it is.
        if own.text in (here.text, _identity_at(enclosing)):
            return place
        raise refused
    if not chosen.knows_all and not place.is_relative_to(Path(tempfile.gettempdir()).resolve()):
        raise vaultlib.ToolError(
            f"{argument} must be in this vault or in the temporary folder of this computer, "
            "because the list of the vaults cannot be read")
    has_short_names = all(vault.kind != "work" for vault in chosen.vaults)
    name = short_name(folder) or ""
    for vault in chosen.vaults:
        if _lists(vault, here, name, has_short_names) and (vault.problem or not _Vault(
                vault.path, "", vault.identity).is_at(chosen.checkout, own)):
            raise refused
    return place


def require_writer(chosen: Selection, folder: Path) -> str:
    """Return the name of the calling repository, or refuse the writer.

    A vault always lists its own repository. Another one must be in its list.
    """
    settings, name = chosen.settings(), short_name(folder)
    vaultlib.require_enabled(settings)
    if name is not None:
        listed = {known.casefold(): known for known in settings.repositories}
        full = (*vault_config(chosen.checkout).repositories, *chosen.local_repositories)
        if chosen.is_inside or identity(folder).text in full:
            return listed.get(name.casefold(), name)
        if not chosen.has_short_names:
            raise _refused(
                f"{settings.place} does not list this repository. {_full_name(identity(folder))}")
    return vaultlib.require_repository(settings, folder)
