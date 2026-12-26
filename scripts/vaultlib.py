"""Shared rules for the loreloom tools.

This module holds what recall, handoff, index, log, install, and migrate all
need: finding the vault, reading its config, parsing frontmatter, counting
tokens, and rendering paths. It uses only the standard library and PyYAML.
"""

from __future__ import annotations

import math
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Mapping

try:
    import yaml
except ImportError as exc:  # pragma: no cover - environment problem
    print(
        "Missing dependency. Run: uv sync --locked --dev, "
        "then use uv run python scripts/loreloom.py",
        file=sys.stderr,
    )
    raise SystemExit(2) from exc

EXIT_OK = 0
EXIT_CLASH = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_SCREEN = 4
EXIT_PUSH_SCOPE = 5
EXIT_PUSH_FAILED = 6

VAULT_ENV = "LORELOOM_VAULT"
CONFIG_DIR_ENV = "LORELOOM_CONFIG_DIR"
CONFIG_FILE = "config.toml"

FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class ToolError(Exception):
    """An expected failure. The command-line wrapper prints it and exits with code."""

    def __init__(self, message: str, code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class VaultLocation:
    path: Path
    source: str

    def describe(self) -> str:
        return f"vault: {to_posix(self.path)} (from {self.source})"


def estimate_tokens(text: str) -> int:
    """Count each CJK character once and every other character as a quarter."""
    cjk = len(CJK_RE.findall(text))
    other = len(text) - cjk
    return cjk + math.ceil(other / 4)


def to_posix(value: str | PurePath) -> str:
    return str(value).replace("\\", "/")


def first_line(error: Exception) -> str:
    return (str(error).splitlines() or ["unknown error"])[0]


def parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """Return (metadata, body, error). Never raises on bad input."""
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None, text, "no frontmatter block at the top of the file"
    body = text[match.end() :]
    try:
        metadata = yaml.load(match.group(1), Loader=_YAML_LOADER)
    except yaml.YAMLError as exc:
        return None, body, f"invalid frontmatter YAML: {first_line(exc)}"
    if not isinstance(metadata, dict):
        return None, body, "frontmatter is not a mapping"
    return metadata, body, None


def load_frontmatter(path: Path) -> tuple[dict[str, Any] | None, str, str | None]:
    try:
        # Some Windows editors start a UTF-8 file with a byte order mark.
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return None, "", f"cannot read file: {exc.__class__.__name__}"
    return parse_frontmatter(text)


def user_config_dir(env: Mapping[str, str] | None = None) -> Path:
    environment = os.environ if env is None else env
    override = environment.get(CONFIG_DIR_ENV)
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = environment.get("APPDATA")
        if base:
            return Path(base) / "loreloom"
    base = environment.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / "loreloom"
    return Path.home() / ".config" / "loreloom"


def load_config(vault: Path) -> dict[str, Any]:
    """Return the [tool.loreloom] table, or an empty dict when unreadable."""
    try:
        project = tomllib.loads((vault / "pyproject.toml").read_text(encoding="utf-8"))
        table = project["tool"]["loreloom"]
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        return {}
    return table if isinstance(table, dict) else {}


def _has_loreloom_table(path: Path) -> bool:
    try:
        project = tomllib.loads((path / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return False
    tool = project.get("tool")
    return isinstance(tool, dict) and isinstance(tool.get("loreloom"), dict)


def _recorded_vault(config_dir: Path) -> Path | None:
    try:
        data = tomllib.loads((config_dir / CONFIG_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return None
    raw = data.get("vault")
    return Path(raw) if isinstance(raw, str) and raw else None


def _enclosing_vault(start: Path) -> Path | None:
    current = start.resolve()
    for candidate in (current, *current.parents):
        if _has_loreloom_table(candidate):
            return candidate
    return None


def resolve_vault(
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    config_dir: Path | None = None,
) -> VaultLocation:
    """Find the vault: environment variable, install record, then current repository."""
    environment = os.environ if env is None else env
    here = Path.cwd() if cwd is None else cwd

    raw = environment.get(VAULT_ENV)
    if raw:
        candidate = Path(raw)
        if not _has_loreloom_table(candidate):
            raise ToolError(
                f"{VAULT_ENV} points to {to_posix(candidate)}, which is not a vault "
                "(no pyproject.toml with a [tool.loreloom] table)."
            )
        return VaultLocation(candidate.resolve(), VAULT_ENV)

    directory = config_dir if config_dir is not None else user_config_dir(environment)
    recorded = _recorded_vault(directory)
    if recorded is not None and _has_loreloom_table(recorded):
        return VaultLocation(recorded.resolve(), "install record")

    enclosing = _enclosing_vault(here)
    if enclosing is not None:
        return VaultLocation(enclosing, "current repository")

    raise ToolError(
        "No vault found. Use one of these:\n"
        f"  1. set {VAULT_ENV} to the vault folder;\n"
        f"  2. run the installer, which records the vault in {to_posix(directory / CONFIG_FILE)};\n"
        "  3. run the command inside the vault repository."
    )
