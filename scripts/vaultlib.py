"""Shared rules for the loreloom tools.

This module holds what recall, handoff, index, log, install, and migrate all
need: finding the vault, reading its config, parsing frontmatter, counting
tokens, and rendering paths. It uses only the standard library and PyYAML.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import math
import os
import re
import subprocess
import sys
import time
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import IO, Any, Iterable, Iterator, Mapping, NamedTuple
from urllib.parse import unquote, urlsplit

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


def one_line(value: str | None) -> str:
    """Render a value for text output: one line, no control characters."""
    text = "".join(char if char.isprintable() else " " for char in value or "")
    return " ".join(text.split()) or "-"


def json_text(document: Any, indent: int | None = None) -> str:
    """Render JSON with readable CJK text, but escape what a terminal may obey.

    The result is also a YAML value. YAML refuses control characters without an escape.
    """
    text = json.dumps(document, ensure_ascii=False, indent=indent)
    return "".join(
        char if char.isprintable() or char == "\n" else json.dumps(char)[1:-1]
        for char in text
    )


def first_line(error: Exception) -> str:
    return (str(error).splitlines() or ["unknown error"])[0]

SECRET_CATEGORIES = ("api-key", "private-key", "jwt", "national-id", "card-number")
PERSONAL_CATEGORIES = ("email", "phone")
MASK = "[已遮罩]"

# The end of a label and the start of its value. A variable, a function call, a
# placeholder, a link, and the path of a file are not a value.
_ASSIGNED = (
    r"[\"'`*]*[ \t]*[:=]>?[ \t\"'`*]*"
    r"(?![$<{\[]|https?://|(?:Wiki|Sources|Handoffs|Assets|Inbox)/|[A-Za-z_][\w.]*\("
    r"|(?:[\w.-]+/)+[\w.-]+\.[a-z]{1,5}(?![\w/]))(?=[^\s\"'`]{16})"
)
_SCREEN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api-key", re.compile(
        r"(?<![A-Za-z0-9])(?:sk-[\w-]{16}|gh[pousr]_[A-Za-z0-9]{16}|github_pat_\w{16}"
        r"|A[KS]IA[A-Z0-9]{12}|xox[abprs]-[\w-]{10}|AIza[\w-]{30}|glpat-[\w-]{16}"
        r"|[rs]k_(?:live|test)_[A-Za-z0-9]{16}|(?:npm|hf)_[A-Za-z0-9]{30})", re.ASCII)),
    # An assignment such as `API_KEY=...`, `"token": "..."`, or `**Password:** ...`.
    ("api-key", re.compile(
        r"(?:(?<![a-z])key|(?-i:[a-z]Key)|(?:api|access|secret)key|token|金鑰)"
        + _ASSIGNED + r"(?![a-z]+(?:[._][a-z]+)+(?:[\s\"'`,;:)\]}]|\.?$))[!-~]{16}",
        re.IGNORECASE)),
    ("api-key", re.compile(
        r"(?:secret|password|密碼)" + _ASSIGNED + r"[!-~]{16}", re.IGNORECASE)),
    ("api-key", re.compile(r"\bbearer[ \t]+[\w.~+/-]{16}", re.IGNORECASE | re.ASCII)),
    ("api-key", re.compile(r"://[^\s/:@]{0,200}:[^\s/@]{1,200}@")),
    # A token can stand alone in front of the host. A user name is shorter.
    ("api-key", re.compile(r"https?://[^\s/:@]{12,200}@", re.IGNORECASE)),
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY")),
    ("jwt", re.compile(r"(?<![\w-])eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8}", re.ASCII)),
    ("national-id", re.compile(r"(?<![A-Za-z0-9])[A-Z][1289]\d{8}(?![A-Za-z0-9])", re.ASCII)),
    # A password in front of a host is not an e-mail address, and neither is the
    # user name of a Git remote.
    ("email", re.compile(
        r"(?<![\w.%+-])(?!git@[\w.-]+[:/])[\w.%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2}", re.ASCII)),
    ("phone", re.compile(
        r"(?<![A-Za-z0-9])09\d{2}[ -]?\d{3}[ -]?\d{3}(?![A-Za-z0-9])", re.ASCII)),
    # A line that a diff adds can start with +2026-12-27 or with a time stamp.
    ("phone", re.compile(
        r"(?<![A-Za-z0-9])\+(?!20\d\d-?\d\d-?\d\d(?!\d))"
        r"(?:1(?:[ ().-]{0,2}\d){10}|[2-9](?:[ ().-]{0,2}\d){7,14})(?![A-Za-z0-9])", re.ASCII)),
)
# The groups that cards use, or one run of digits. A run that starts with a year,
# such as a time stamp, is not a card. Neither is the number of a post in a link.
_CARD_RE = re.compile(
    r"(?<![A-Za-z0-9/])(?!20\d\d)"
    r"([2-68]\d{12,18}|[2-68]\d{3}([ -])(?:\d{4}\2\d{4}\2\d{4}(?:\2\d{3})?|\d{6}\2\d{4,5}))"
    r"(?![A-Za-z0-9])", re.ASCII)


class Finding(NamedTuple):
    """Where the screen found something. It never holds the value."""

    category: str
    line: int


def _passes_luhn(digits: str) -> bool:
    total = 0
    for position, digit in enumerate(reversed(digits)):
        number = int(digit) * (1 + position % 2)
        total += number - 9 if number > 9 else number
    return total % 10 == 0


def screen(text: str) -> list[Finding]:
    """Find secrets and direct personal data. It cannot find every one."""
    findings: dict[Finding, None] = {}
    for number, line in enumerate(text.split("\n"), start=1):
        # Full-width digits and letters look the same to a reader.
        line = unicodedata.normalize("NFKC", line)
        for category, rule in _SCREEN_RULES:
            if rule.search(line):
                findings[Finding(category, number)] = None
        if any(
            _passes_luhn(re.sub(r"\D", "", card.group(1)))
            for card in _CARD_RE.finditer(line)
        ):
            findings[Finding("card-number", number)] = None
    return sorted(findings, key=lambda finding: finding.line)


def require_clean(text: str, name: str, allowed: Iterable[str] = ()) -> None:
    """Refuse text with a finding. Only a personal-data category can be allowed."""
    allowed = set(allowed)
    wrong = sorted(allowed - set(PERSONAL_CATEGORIES))
    if wrong:
        raise ToolError(
            f"--allow-pattern accepts only {' and '.join(PERSONAL_CATEGORIES)}, "
            f"not {', '.join(map(repr, wrong))}"
        )
    findings = [item for item in screen(text) if item.category not in allowed]
    if findings:
        places = "".join(
            f"\n  {category} in line {line}: {MASK}" for category, line in findings
        )
        raise ToolError(
            f"refused: {name} holds a secret or personal data.{places}\n"
            "Remove each value and try again.",
            EXIT_SCREEN,
        )


def parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """Return (metadata, body, error). Never raises on bad input."""
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None, text, "no frontmatter block at the top of the file"
    body = text[match.end() :]
    try:
        metadata = yaml.load(match.group(1), Loader=_YAML_LOADER)
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: a time such as month 13.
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


MAX_INTERVAL_HOURS = 24 * 366
HANDOFF_TABLE = "[tool.loreloom.handoffs]"
# A project, a bot, and a run are also a folder or a part of a file name.
# Windows drops a space or a dot at the end, and it reserves some names for devices.
_NAME_RE = re.compile(
    r"(?!\s)(?!.*[\s.]\Z)(?!(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|\Z))"
    r'[^/\\:*?"<>|\x00-\x1f\x7f-\x9f]+', re.IGNORECASE)
_BRANCH_RE = re.compile(r"(?!-)[\w./-]+", re.ASCII)
# A hook or another worktree can leave these set. Git would then use the wrong
# repository, or read a path in another way.
_GIT_LOCATION_VARIABLES = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_NAMESPACE",
    "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS",
    "GIT_ICASE_PATHSPECS",
)


@dataclass(frozen=True)
class BotSettings:
    name: str
    routine: str
    interval_hours: float


@dataclass(frozen=True)
class HandoffSettings:
    vault: Path
    enabled: bool = False
    auto_push: bool = False
    branch: str = "handoffs"
    private_remote: str = ""
    repositories: tuple[str, ...] = ()
    bots: tuple[BotSettings, ...] = ()

    @property
    def place(self) -> str:
        return f"{HANDOFF_TABLE} in {to_posix(self.vault / 'pyproject.toml')}"


def is_name(value: Any) -> bool:
    return isinstance(value, str) and _NAME_RE.fullmatch(value) is not None


def handoff_settings(vault: Path) -> HandoffSettings:
    """Read the handoff settings. A wrong value is an error, never a default."""
    table = load_config(vault).get("handoffs", {})

    def wrong(key: str, need: str) -> ToolError:
        place = to_posix(vault / "pyproject.toml")
        return ToolError(f"tool.loreloom.handoffs.{key} in {place} must be {need}")

    if not isinstance(table, dict):
        raise ToolError(f"{HANDOFF_TABLE} must be a table")
    defaults = HandoffSettings(vault)
    values: dict[str, Any] = {}
    for key in ("enabled", "auto_push"):
        values[key] = table.get(key, getattr(defaults, key))
        if not isinstance(values[key], bool):
            raise wrong(key, "true or false")
    branch = values["branch"] = table.get("branch", defaults.branch)
    if (
        not isinstance(branch, str)
        or not _BRANCH_RE.fullmatch(branch)
        or branch.casefold() in ("master", "main", "head")
    ):
        raise wrong("branch", "the name of a branch that holds only handoffs")
    values["private_remote"] = table.get("private_remote", defaults.private_remote)
    if not isinstance(values["private_remote"], str):
        raise wrong("private_remote", 'text such as "owner/repository"')
    repositories = table.get("repositories", [])
    if not isinstance(repositories, list) or not all(map(is_name, repositories)):
        raise wrong("repositories", "a list of repository names without an owner")
    values["repositories"] = tuple(repositories)

    bots = table.get("bots", {})
    if not isinstance(bots, dict) or not all(map(is_name, bots)):
        raise wrong("bots", "tables with a plain name, such as [...handoffs.bots.my-bot]")
    entries = []
    for name, bot in bots.items():
        routine = bot.get("routine") if isinstance(bot, dict) else None
        interval = bot.get("interval_hours") if isinstance(bot, dict) else None
        if not isinstance(routine, str) or not routine.strip():
            raise wrong(f"bots.{name}.routine", "the name of the routine")
        if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not (
                0 < interval <= MAX_INTERVAL_HOURS):
            raise wrong(
                f"bots.{name}.interval_hours",
                f"a number of hours above 0 and at most {MAX_INTERVAL_HOURS}")
        entries.append(BotSettings(name, routine, interval))
    return HandoffSettings(vault, bots=tuple(entries), **values)


def run_git(
    folder: Path, *arguments: str, seconds: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Run git in a folder. It never asks a question, and it never raises."""
    environment = {
        name: value for name, value in os.environ.items()
        if name not in _GIT_LOCATION_VARIABLES
    } | {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    command = ["git", "-C", str(folder), *arguments]
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", env=environment, timeout=seconds,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            command, 124, "", f"fatal: no answer after {seconds:g} seconds"
        )
    except OSError as error:
        return subprocess.CompletedProcess(command, 127, "", error.__class__.__name__)


def origin_name(origin: str) -> str:
    """Return the last part of the path in a Git remote, or "" without a path.

    The host, the user, the query, and the fragment are never returned, because
    each of them can hold a credential.
    """
    if "://" in origin:
        try:
            path = urlsplit(origin).path
        except ValueError:
            return ""
    else:
        path = re.split(r"[?#]", origin)[0]
    path = to_posix(path).rstrip("/")
    path = path.removesuffix("/.git").removesuffix(".git")
    name = re.split(r"[/:@]", path)[-1]
    return unquote(name) if "://" in origin else name


def repository_name(folder: Path) -> str | None:
    """Name the Git repository of a folder: from origin, else the top folder.

    Return None outside a repository. A credential in the address is never returned.
    """
    top = run_git(folder, "rev-parse", "--show-toplevel").stdout.strip()
    if not top:
        return None
    origin = run_git(folder, "remote", "get-url", "origin").stdout.strip()
    return origin_name(origin) or Path(top).name


def _refuse_writer(settings: HandoffSettings, reason: str) -> ToolError:
    return ToolError(f"refused: {reason}. See {settings.place}.", EXIT_REFUSED)


def require_enabled(settings: HandoffSettings) -> None:
    if not settings.enabled:
        raise _refuse_writer(settings, "handoffs are disabled")


def require_repository(settings: HandoffSettings, folder: Path) -> str:
    """Return the listed name of the calling repository, or refuse the writer."""
    require_enabled(settings)
    name = repository_name(folder)
    if name is None:
        raise _refuse_writer(
            settings, f"{to_posix(folder)} is not inside a Git repository"
        )
    for listed in settings.repositories:
        if listed.casefold() == name.casefold():
            return listed
    raise _refuse_writer(settings, f'repository "{name}" is not in the repositories list')


def require_bot(settings: HandoffSettings, name: str) -> BotSettings:
    """Return the settings of a listed bot, or refuse the writer.

    The name is a label. It does not prove who calls.
    """
    require_enabled(settings)
    for bot in settings.bots:
        if bot.name.casefold() == name.casefold():
            return bot
    raise _refuse_writer(settings, f'bot "{name}" has no table under bots')


HANDOFFS_FOLDER = "Handoffs"
HANDOFF_ROOTS = ("projects", "bots")
# A remote that hangs must not stop a bot for ever.
NETWORK_SECONDS = 60
# The hooks of the vault check master, so they do not run for the handoffs branch.
NO_HOOKS = ("-c", f"core.hooksPath={os.devnull}")


def git_message(result: subprocess.CompletedProcess[str]) -> str:
    """Return the main line of a git error without a credential in an address."""
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
    # Advice for the reader often follows the error.
    errors = [line for line in lines if line.startswith(("fatal:", "error:"))]
    text = (errors or lines or [f"git exit status {result.returncode}"])[-1].rstrip(".")
    # A password can hold an @, and a query can hold a token.
    text = re.sub(r"://[^\s'\"]*@", "://", text)
    return one_line(re.sub(r"(://[^\s'\"?#]*)[?#][^\s'\"]*", r"\1", text))


def _common_git_folder(folder: Path) -> Path | None:
    shown = run_git(folder, "rev-parse", "--git-common-dir").stdout.strip()
    return (folder / shown).resolve() if shown else None


def git_path(folder: Path, name: str) -> Path | None:
    shown = run_git(folder, "rev-parse", "--git-path", name).stdout.strip()
    return folder / shown if shown else None


def checkout_problem(settings: HandoffSettings) -> str | None:
    """Say why Handoffs/ is not the checkout of the handoffs branch, or return None."""
    folder = settings.vault / HANDOFFS_FOLDER
    if not os.path.lexists(folder):
        return "it does not exist; run `loreloom handoff setup`"
    top = run_git(folder, "rev-parse", "--show-toplevel").stdout.strip()
    if folder.is_symlink() or not top or Path(top).resolve() != folder.resolve():
        return "it is not a Git worktree"
    if _common_git_folder(folder) != _common_git_folder(settings.vault):
        return "it belongs to another repository"
    branch = run_git(folder, "symbolic-ref", "--short", "HEAD").stdout.strip()
    if branch != settings.branch:
        state = git_path(folder, "rebase-merge")
        if not branch and state is not None and state.exists():
            return (
                "a rebase in it did not finish; when no other handoff command runs, "
                "run `git rebase --abort` in that folder"
            )
        return f'it is on {branch or "no branch"}, not on "{settings.branch}"'
    return None


def require_checkout(settings: HandoffSettings) -> Path:
    folder = settings.vault / HANDOFFS_FOLDER
    problem = checkout_problem(settings)
    if problem:
        raise ToolError(f"cannot use {to_posix(folder)}: {problem}")
    return folder


LOCK_SECONDS = 180


def _lock(stream: IO[str]) -> None:
    """Lock an open file, or raise OSError. The lock ends with the process."""
    if sys.platform == "win32":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextlib.contextmanager
def handoffs_lock(settings: HandoffSettings) -> Iterator[None]:
    """Let one command at a time change the handoffs on this computer.

    Two sessions share the checkout. One could stop the rebase of the other, or both
    could change the same file.
    """
    common = _common_git_folder(settings.vault)
    if common is None:
        yield  # The command itself names this problem.
        return
    path = common / "loreloom-handoffs.lock"
    try:
        stream = open(path, "a", encoding="utf-8")
    except OSError as error:
        raise ToolError(f"cannot lock {to_posix(path)}: {error.strerror}") from None
    with stream:
        end = time.monotonic() + LOCK_SECONDS
        while True:
            try:
                _lock(stream)
                break
            except OSError:
                if time.monotonic() > end:
                    raise ToolError(
                        "another handoff command still runs in this vault; try again later"
                    ) from None
                time.sleep(LOCK_WAIT)
        yield  # Closing the file ends the lock.


def has_origin(folder: Path) -> bool:
    return run_git(folder, "remote", "get-url", "origin").returncode == 0


def fetch_handoffs(settings: HandoffSettings) -> str | None:
    """Fetch the handoffs branch. Return the reason when the remote gives no answer.

    A remote without the branch is a normal answer.
    """
    vault, branch = settings.vault, settings.branch
    if not has_origin(vault):
        return None
    listed = run_git(
        vault, "ls-remote", "--heads", "origin", f"refs/heads/{branch}",
        seconds=NETWORK_SECONDS,
    )
    if listed.returncode:
        return git_message(listed)
    if not listed.stdout.strip():
        return None
    fetched = run_git(
        vault, "fetch", "--quiet", "origin",
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}", seconds=NETWORK_SECONDS,
    )
    return git_message(fetched) if fetched.returncode else None


PUSH_TRIES = 3
# Two sessions on one computer share the checkout. Git lets one of them write.
LOCK_TRIES = 25
LOCK_WAIT = 0.2


def _in_scope(name: str) -> bool:
    root, separator, rest = name.partition("/")
    return root in HANDOFF_ROOTS and bool(separator and rest)


def handoff_name(folder: Path, path: Path) -> str | None:
    """Return the name of a handoff file in the checkout, or None for anything else."""
    try:
        relative = path.relative_to(folder)
    except ValueError:
        return None
    name = relative.as_posix()
    # A link on the way would let a file from another place in.
    plain = ".." not in relative.parts and path.resolve() == folder.resolve() / relative
    return name if plain and _in_scope(name) and path.is_file() else None


def _names(result: subprocess.CompletedProcess[str]) -> list[str]:
    if result.returncode:
        return []
    return [name for name in result.stdout.split("\0") if name]


class Change(NamedTuple):
    """One file that a commit or the index adds, changes, or deletes."""

    name: str
    mode: str
    blob: str


# The settings of the owner must not hide a commit from the check. `log.diffMerges` is
# stronger than `-m`.
_WHOLE_LOG = (
    "-c", "log.showRoot=true", "-c", "log.diffMerges=separate",
    "-c", "log.showSignature=false",
)
_RAW_CHANGE_RE = re.compile(r":[0-7]{6} ([0-7]{6}) [0-9a-f]+ ([0-9a-f]+) [A-Z][0-9]*")


def _changes(folder: Path, *arguments: str) -> list[Change] | None:
    """Read the output of `git diff` or `git log`, or return None when that fails."""
    result = run_git(
        folder, *_WHOLE_LOG, *arguments, "--raw", "-z", "--no-abbrev", "--no-renames",
        "--ignore-submodules=none",
    )
    if result.returncode:
        return None
    changes = []
    parts = iter(result.stdout.split("\0"))
    for part in parts:
        facts = part.lstrip("\n")  # `git log` puts a line break between two commits.
        if not facts:
            continue
        found = _RAW_CHANGE_RE.fullmatch(facts)
        name = next(parts, "")  # A name can hold a line break.
        if not found or not name:
            return None
        changes.append(Change(name, *found.groups()))
    return changes


def _unpushed_range(settings: HandoffSettings, folder: Path) -> str | None:
    """Name the commits that the remote does not have, or None without a commit."""
    if run_git(folder, "rev-parse", "--verify", "--quiet", "HEAD").returncode:
        return None
    remote = f"refs/remotes/origin/{settings.branch}"
    known = run_git(folder, "rev-parse", "--verify", "--quiet", remote).returncode == 0
    return f"{remote}..HEAD" if known else "HEAD"


def _allowed_patterns(text: str) -> list[str]:
    metadata, _body, _error = parse_frontmatter(text)
    allowed = (metadata or {}).get("allowed_patterns")
    if not isinstance(allowed, list):
        return []
    return [name for name in PERSONAL_CATEGORIES if name in allowed]


def _check_push(settings: HandoffSettings, folder: Path, paths: Iterable[Path]) -> list[str]:
    """Refuse a commit that would carry anything but clean handoffs to a private remote."""

    def refuse(reason: str) -> ToolError:
        return ToolError(f"not pushed: {reason}", EXIT_PUSH_SCOPE)

    problem = checkout_problem(settings)
    if problem:
        raise refuse(f"cannot use {to_posix(folder)}: {problem}")
    names = []
    for path in paths:
        name = handoff_name(folder, path)
        if name is None:
            raise refuse(f"{to_posix(path)} is not a file under projects/ or bots/")
        names.append(name)
    staged = _changes(folder, "diff", "--cached")
    unpushed = _unpushed_range(settings, folder)
    committed = _changes(folder, "log", "-m", "--format=", unpushed) if unpushed else []
    if staged is None or committed is None:
        raise refuse(f"git cannot list the changes in {to_posix(folder)}")
    texts = {}
    for change in staged + committed:
        if not _in_scope(change.name):
            raise refuse(
                f"the branch {settings.branch} holds a change outside projects/ and "
                f"bots/: {one_line(change.name)}"
            )
        if change.mode == "000000":
            continue  # The file is deleted.
        if change.mode not in ("100644", "100755"):
            raise refuse(f"{one_line(change.name)} is a link or a repository, not a file")
        place = one_line(change.name)
        if change in committed:
            place += " in a commit that is not pushed"
        texts[place, change.blob] = run_git(folder, "cat-file", "blob", change.blob).stdout
    for name in names:
        texts[name, ""] = (folder / name).read_text(encoding="utf-8", errors="replace")
    for (place, _blob), text in texts.items():
        require_clean(text, place, _allowed_patterns(text))
    doctor = importlib.import_module(
        f"{__package__}.doctor_vault" if __package__ else "doctor_vault"
    )
    privacy = doctor._origin_check(settings.vault, folder)
    if privacy.status != "PASS":
        raise refuse(
            f"the {privacy.name} check does not pass: {privacy.detail}. "
            f"See private_remote in {settings.place}"
        )
    return names


def _change_git(folder: Path, *arguments: str) -> None:
    """Run a git command that writes. Wait while another session holds the lock."""
    for attempt in range(LOCK_TRIES):
        result = run_git(folder, *arguments)
        if not result.returncode:
            return
        if "index.lock" not in result.stderr or attempt == LOCK_TRIES - 1:
            break
        time.sleep(LOCK_WAIT)
    raise ToolError(f"the handoff is not committed: {git_message(result)}", EXIT_PUSH_FAILED)


def keep_files(folder: Path) -> list[Path]:
    """Return the empty files that keep projects/ and bots/ in the branch."""
    paths = [folder / name / ".keep" for name in HANDOFF_ROOTS]
    return [path for path in paths if path.is_file()]


def _rebase(folder: Path, *arguments: str) -> str | None:
    result = run_git(
        folder, *NO_HOOKS, "-c", "rebase.autoStash=true", "-c", "commit.gpgSign=false",
        "rebase", "--quiet", *arguments,
    )
    if result.returncode:
        run_git(folder, "rebase", "--abort")
        return git_message(result)
    return None


def _keep_edits(folder: Path) -> str | None:
    """Repair the folder when an unsaved edit has a conflict with a newer handoff.

    Git reports a rebase with such a conflict as a success, and it keeps the edit in the
    stash. Without a repair, no later command could commit.
    """
    unmerged = sorted(set(_names(run_git(
        folder, "diff", "--name-only", "--diff-filter=U", "-z"))))
    if not unmerged:
        return None
    problem = _restore(folder, unmerged)
    print(
        f"note: an unsaved edit of {one_line(', '.join(unmerged))} has a conflict with a "
        "newer change on the remote. The edit is in `git stash`"
        + ("." if problem else ", and the folder has the newer state."),
        file=sys.stderr,
    )
    return problem


def _restore(folder: Path, names: list[str]) -> str | None:
    """Give files the state of the last commit. Return the reason when it fails."""
    # The remote can have a file where the edit needs a folder.
    folders = {
        parent.as_posix() for name in names for parent in PurePosixPath(name).parents
    } - {"."}
    listed = run_git(
        folder, "--literal-pathspecs", "ls-tree", "-r", "-z", "--name-only", "HEAD", "--",
        *names, *sorted(folders))
    if listed.returncode:
        return git_message(listed)
    kept = [name for name in _names(listed) if name in folders or name in names]
    result = run_git(folder, "reset", "--quiet")
    if result.returncode:
        return git_message(result)
    try:
        for name in set(names) - set(kept):
            path = folder / name
            if path.is_symlink() or path.is_file():
                path.unlink()
    except OSError as error:
        return f"cannot delete {one_line(name)}: {error.strerror}"
    if kept:
        # One name that the commit does not have would stop the whole checkout. A folder
        # in the place of a file goes away. All that it holds came from the stash.
        result = run_git(
            folder, *NO_HOOKS, "--literal-pathspecs", "checkout", "--quiet", "HEAD", "--", *kept)
        if result.returncode:
            return git_message(result)
    return None


def take_newer(settings: HandoffSettings) -> str | None:
    """Put the fetched commits below the local ones. Return the reason when it fails."""
    folder = settings.vault / HANDOFFS_FOLDER
    remote = f"refs/remotes/origin/{settings.branch}"
    if run_git(folder, "rev-parse", "--verify", "--quiet", remote).returncode:
        return None
    for path in keep_files(folder):
        name = path.relative_to(folder).as_posix()
        if run_git(folder, "ls-files", "--error-unmatch", name).returncode:
            path.unlink()  # Git refuses to write over a file that it does not know.
    if run_git(folder, "rev-parse", "--verify", "--quiet", "HEAD").returncode:
        result = run_git(folder, *NO_HOOKS, "merge", "--quiet", "--ff-only", remote)
        return git_message(result) if result.returncode else None
    problem = _rebase(folder, remote)
    if problem:
        # Two computers can pick up the same run handoff. The status on the remote
        # wins, so that one bot does not stop until the owner repairs the branch.
        # During a rebase, "ours" is the remote side.
        changed = _changes(folder, "log", "-m", "--format=", f"{remote}..HEAD")
        if changed and all(change.name.startswith("bots/") for change in changed):
            problem = _rebase(folder, "--strategy-option=ours", remote)
    return problem or _keep_edits(folder)


def _push(settings: HandoffSettings, folder: Path) -> str:
    """Push the unpushed commits. Put them on top of newer ones when needed."""
    branch = settings.branch

    def failed(reason: str) -> ToolError:
        return ToolError(
            f"the handoff is committed on this computer but not pushed: {reason}. "
            "The next handoff command pushes it.",
            EXIT_PUSH_FAILED,
        )

    unpushed = _unpushed_range(settings, folder)
    if not unpushed or run_git(folder, "rev-list", "--count", unpushed).stdout.strip() == "0":
        return "nothing to push"
    for attempt in range(1, PUSH_TRIES + 1):
        # The upstream lets the owner run `git pull` in the checkout.
        result = run_git(
            folder, *NO_HOOKS, "push", "--quiet", "--set-upstream", "--no-follow-tags",
            "origin", f"refs/heads/{branch}:refs/heads/{branch}", seconds=NETWORK_SECONDS,
        )
        if not result.returncode:
            return f"pushed to {branch}"
        newer = "[rejected]" in result.stderr or "cannot lock ref" in result.stderr
        if not newer or attempt == PUSH_TRIES:
            break
        problem = fetch_handoffs(settings)
        if problem:
            raise failed(problem)
        problem = take_newer(settings)
        if problem:
            raise failed(f"a conflict with a newer handoff on the remote; {problem}")
    raise failed(git_message(result))


def commit_and_push(settings: HandoffSettings, paths: Iterable[Path], message: str) -> str:
    """Commit the given handoffs and push every unpushed one. Return what happened.

    This is the only code that runs `git commit` or `git push`. It works only in the
    handoffs checkout, and only when the vault turns auto_push on. Every check comes
    before the first change. Without paths it pushes the commits of an earlier call.
    """
    if not settings.auto_push:
        return "not pushed: auto_push is off"
    folder = settings.vault / HANDOFFS_FOLDER
    names = _check_push(settings, folder, paths)
    if names:
        _change_git(folder, "--literal-pathspecs", "add", "--force", "--", *names)
    if run_git(folder, "diff", "--cached", "--quiet", "--no-ext-diff").returncode:
        _change_git(folder, *NO_HOOKS, "commit", "--quiet", "--no-gpg-sign", "--message", message)
    return _push(settings, folder)


def handoff_guard(vault: Path) -> list[str]:
    """Return each way in which real handoffs could reach master or a public framework."""
    listed = run_git(vault, "ls-files", "-z", "--", f":(top,icase){HANDOFFS_FOLDER}")
    if listed.returncode:
        return [f"cannot list the tracked files: {git_message(listed)}"]
    problems = [
        f"this branch tracks {name}; handoffs belong only on their own branch"
        for name in _names(listed)
    ]
    try:
        settings = handoff_settings(vault)
    except ToolError as error:
        return [*problems, str(error)]
    branch = f"refs/heads/{settings.branch}"
    if not settings.enabled and not run_git(
        vault, "rev-parse", "--verify", "--quiet", branch
    ).returncode:
        problems.append(f'the branch "{settings.branch}" exists, but handoffs are off')
    return problems
