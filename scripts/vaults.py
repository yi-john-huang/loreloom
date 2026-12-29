"""Show and change which vaults this computer knows."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import registry  # noqa: E402
import vaultlib  # noqa: E402


def _line(vault: registry.RegisteredVault, width: int) -> str:
    agents = ", ".join(map(vaultlib.one_line, vault.agents)) or "-"
    line = (f"{vaultlib.one_line(vault.name):<{width}}  {vault.kind:<8}  "
            f"{vaultlib.one_line(vaultlib.to_posix(vault.path))}  {agents}")
    return f"{line}  ({vault.problem})" if vault.problem else line


def run_list(_options: argparse.Namespace) -> int:
    folder = vaultlib.user_config_dir()
    file = registry.user_file(folder)
    vaults = file.vaults()
    if not vaults:
        print("No vault is registered. Run `loreloom install` in the folder of a vault.")
        return vaultlib.EXIT_OK
    if not file.is_old:  # Only a change converts the file of an older version.
        try:
            with registry.changed_user_file(folder) as changed:
                changed.refresh()
        except vaultlib.ToolError as error:
            print(f"note: {error}", file=sys.stderr)
    width = max(len(vaultlib.one_line(vault.name)) for vault in vaults)
    for vault in vaults:
        print(_line(vault, width))
    if file.person:
        print(f"You are {vaultlib.one_line(file.person)} in a work vault.")
    return vaultlib.EXIT_OK


def run_person(options: argparse.Namespace) -> int:
    folder = vaultlib.user_config_dir()
    registry.user_file(folder)  # A damaged file is the first problem to solve.
    if not registry.is_label(options.label):
        raise vaultlib.ToolError(
            "the label must be a plain name, such as mei. It cannot be an email address, "
            "agent, or owner")
    with registry.changed_user_file(folder) as file:
        file.data["person"] = options.label
    print(f"Your label is {options.label}.")
    return vaultlib.EXIT_OK


def _calling_repository() -> str:
    """Return the local identity of the repository of this folder."""
    here = Path.cwd()
    common = vaultlib._common_git_folder(here)
    if common is None:
        raise vaultlib.ToolError("this folder is not in a Git repository")
    found = registry.identity(here)
    if found.is_remote:
        raise vaultlib.ToolError(
            f"this repository has the address {found.text}. List that address in "
            "pyproject.toml of the vault")
    top = vaultlib.run_git(here, "rev-parse", "--show-toplevel").stdout.strip()
    if any(vaultlib._has_loreloom_table(folder) for folder in (common.parent, Path(top or here))):
        raise vaultlib.ToolError("this repository is a vault, and a vault belongs to itself")
    return found.text


def run_tie(options: argparse.Namespace) -> int:
    folder = vaultlib.user_config_dir()
    registry.user_file(folder).require(options.name)
    place = _calling_repository()
    with registry.changed_user_file(folder) as file:
        file.refresh()
        wanted = file.require(options.name)
        for vault in file.vaults():
            if vault.name == options.name and not vault.identity:
                # Another vault in this folder could get the tie later.
                raise vaultlib.ToolError(
                    f"cannot use the vault {vaultlib.one_line(vault.name)}: {vault.problem}")
            if place not in vault.local_repositories:
                continue
            if vault.name != options.name:
                raise vaultlib.ToolError(
                    f"this repository is tied to {vaultlib.one_line(vault.name)}. Run "
                    "`loreloom vaults untie` first", vaultlib.EXIT_CLASH)
            print(f"This repository is already tied to {vaultlib.one_line(vault.name)}.")
            return vaultlib.EXIT_OK
        wanted["local_repositories"] = [*wanted.get("local_repositories", []), place]
    print(f"This repository is tied to {vaultlib.one_line(options.name)}.")
    return vaultlib.EXIT_OK


def run_untie(_options: argparse.Namespace) -> int:
    folder = vaultlib.user_config_dir()
    vaults = registry.user_file(folder).vaults()
    # A tie can be older than the address of the repository, so it needs no other check.
    common = vaultlib._common_git_folder(Path.cwd())
    place = common.as_posix() if common else ""
    names = []
    if any(place in vault.local_repositories for vault in vaults):
        with registry.changed_user_file(folder) as file:
            for vault in file.vaults():
                if place in vault.local_repositories:
                    names.append(vaultlib.one_line(vault.name))
                    file.require(vault.name)["local_repositories"] = [
                        name for name in vault.local_repositories if name != place]
    print(f"This repository is no longer tied to {', '.join(names)}."
          if names else "This repository is not tied to a vault.")
    return vaultlib.EXIT_OK


def add_commands(commands: Any) -> None:
    parser = commands.add_parser(
        "vaults", help="show the vaults of this computer, and set who you are",
        description=__doc__)
    parser.set_defaults(run=run_list)
    actions = parser.add_subparsers(dest="action", metavar="ACTION")
    person = actions.add_parser(
        "person", help="set your label for the handoffs and work items of a work vault")
    person.add_argument("label", help="a plain name, and not an email address")
    person.set_defaults(run=run_person)
    tie = actions.add_parser("tie", help="tie this repository without origin to a vault")
    tie.add_argument("name", help="the name of the vault in `loreloom vaults`")
    tie.set_defaults(run=run_tie)
    untie = actions.add_parser("untie", help="remove that tie")
    untie.set_defaults(run=run_untie)
