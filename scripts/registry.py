"""Say which repository a folder or an address means.

Two addresses mean the same repository when they have the same identity, such as
`github.com/owner/vault`. An identity never holds a user name, a token, or a query.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import NamedTuple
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
    """Return the fetch address of the main worktree. A linked one can have its own."""
    return vaultlib.run_git(
        common, f"--git-dir={common}", "remote", "get-url", "origin").stdout.strip()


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
