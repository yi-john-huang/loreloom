"""Shared rules for the loreloom tools.

This module holds what recall, handoff, index, log, install, and migrate all
need: finding the vault, reading its config, parsing frontmatter, counting
tokens, and rendering paths. It uses only the standard library and PyYAML.
"""

from __future__ import annotations

import contextlib
import errno
import importlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePath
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
    # PyYAML has no own error for a time such as month 13, a wrong tag, or 400 brackets.
    except (yaml.YAMLError, ValueError, AttributeError, TypeError, RecursionError) as exc:
        reason = first_line(exc)  # It can repeat a value.
        return None, body, f"invalid frontmatter YAML: {MASK if screen(reason) else reason}"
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


_LORELOOM_TABLE_RE = re.compile(r"^[ \t]*\[[ \t]*tool[ \t]*\.[ \t]*loreloom[ \t]*[\].]", re.MULTILINE)


def _has_loreloom_table(path: Path) -> bool:
    """Say if a folder is a vault. A typing error in its settings does not change that."""
    try:
        text = (path / "pyproject.toml").read_bytes().decode("utf-8", "replace")
    except OSError:
        return False
    try:
        project = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return _LORELOOM_TABLE_RE.search(text) is not None
    tool = project.get("tool")
    return isinstance(tool, dict) and isinstance(tool.get("loreloom"), dict)


def _registry() -> Any:
    """Return the module that knows the vaults. It imports this one, so it comes late."""
    return importlib.import_module(f"{__package__}.registry" if __package__ else "registry")


def resolve_vault(
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    config_dir: Path | None = None,
) -> VaultLocation:
    """Find the vault of a folder. This is a short call to `registry.select`."""
    found = _registry().select(
        Path.cwd() if cwd is None else cwd, environment=env, config_dir=config_dir)
    return VaultLocation(found.checkout, found.reason)


MAX_INTERVAL_HOURS = 24 * 366
HANDOFF_TABLE = "[tool.loreloom.handoffs]"
# A project, a bot, and a run are also a folder or a part of a file name.
# Windows drops a space or a dot at the end, and it reserves some names for devices.
# Git never adds a file from a folder with the name .git.
_NAME_RE = re.compile(
    r"(?!\s)(?!.*[\s.]\Z)(?!(?:\.git|git~1)\Z)(?!(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|\Z))"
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
    if not isinstance(repositories, list) or not all(
            is_name(name) or isinstance(name, str) and "/" in name for name in repositories):
        raise wrong("repositories", "a list of repository names without an owner")
    for name in repositories:
        if "/" in name:
            _registry().setting_identity(name, "tool.loreloom.handoffs.repositories")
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


_git_end: float | None = None  # The moment when every Git command must have ended.


@contextlib.contextmanager
def git_limit(seconds: float) -> Iterator[None]:
    """Give all Git commands of the block one common time limit."""
    global _git_end
    _git_end = time.monotonic() + seconds
    try:
        yield
    finally:
        _git_end = None


def run_git(
    folder: Path, *arguments: str, seconds: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Run git in a folder. It never asks a question, and it never raises."""
    if _git_end is not None:
        left = max(_git_end - time.monotonic(), 0.001)
        seconds = left if seconds is None else min(seconds, left)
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
    """Name the Git repository of a folder: from origin, else the main folder.

    Return None outside a repository. A credential in the address is never returned.
    """
    return _registry().short_name(folder)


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
WORK_ITEMS = "work-items"  # Its folder, on the same branch.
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


def git_failed(result: subprocess.CompletedProcess[str]) -> ToolError:
    """Return the error for a repository that Git cannot read now."""
    return ToolError(f"Git cannot say which repository a folder belongs to: {git_message(result)}")


def _common_git_folder(folder: Path) -> Path | None:
    """Return the Git folder that every worktree shares, or None outside a repository.

    A failure of Git is an error. It must not look like a folder without a repository.
    """
    found = run_git(folder, "rev-parse", "--git-common-dir")
    if found.returncode:
        if "not a git repository (or any" in found.stderr or not folder.is_dir():
            return None
        raise git_failed(found)
    return (folder / found.stdout.removesuffix("\n")).resolve()


def _swap(one: Path, other: Path) -> bool:
    """Exchange two files in one step. Return False when this system cannot."""
    if sys.platform != "linux":
        return False
    try:
        import ctypes

        call = ctypes.CDLL(None, use_errno=True).renameat2
    except (ImportError, OSError, AttributeError):
        return False
    call.argtypes = [
        ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    here, exchange = -100, 2  # AT_FDCWD and RENAME_EXCHANGE
    if call(here, os.fsencode(one), here, os.fsencode(other), exchange) == 0:
        return True
    code = ctypes.get_errno()
    if code in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM):
        return False
    raise OSError(code, os.strerror(code), str(other))


class FileChanged(Exception):
    """Another program saved the file at the same time. Its version is in place."""


def _give(new: Path, path: Path) -> None:
    """Move a file to a name that is free. Never replace another file."""
    try:
        os.link(new, path)
    except FileExistsError:
        raise FileChanged from None
    except OSError:  # A file system without hard links.
        if os.path.lexists(path):
            raise FileChanged from None
        os.replace(new, path)
    else:
        os.unlink(new)


def _put_back(spare: Path, path: Path, new: bytes) -> None:
    """Give a file the version again that another program saved. The newest one stays."""
    try:
        _swap(spare, path)
        if spare.read_bytes() != new:  # Somebody saved a newer one meanwhile.
            _swap(spare, path)
    except FileNotFoundError:
        _give(spare, path)


def exchange_file(path: Path, expected: bytes | None, new: bytes | None, mode: int = 0) -> None:
    """Change a file from `expected` to `new`, or raise FileChanged. None means no file.

    Another program knows no lock of this tool, so a check before the change is not
    enough. This function also looks at the version that it took away. When that is not
    the expected one, it comes back.
    """
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".loreloom-")
    spare = Path(name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(new or b"")
            stream.flush()
            os.fsync(stream.fileno())
        if new is not None:
            os.chmod(spare, mode)
        if expected is None:
            if new is not None:
                _give(spare, path)
            return
        try:
            if path.read_bytes() != expected:
                raise FileChanged
            if new is None:
                os.replace(path, spare)
                if spare.read_bytes() != expected:
                    _give(spare, path)
                    raise FileChanged
            elif _swap(spare, path):
                if spare.read_bytes() != expected:
                    _put_back(spare, path, new)
                    raise FileChanged
            else:
                _replace_checked(spare, path, expected)
        except FileNotFoundError:
            raise FileChanged from None
    finally:
        # A version that nobody expected is never thrown away.
        with contextlib.suppress(OSError):
            if spare.read_bytes() in (new or b"", expected):
                spare.unlink()


def _replace_checked(new: Path, path: Path, expected: bytes) -> None:
    """Replace a file on a system without an exchange. A link keeps the old version."""
    kept = new.with_name(f"{new.name}.old")
    try:
        os.link(path, kept)
    except OSError:  # A file system without hard links.
        os.replace(new, path)
        return
    try:
        os.replace(new, path)
        if kept.read_bytes() != expected:
            os.replace(kept, path)
            raise FileChanged
    finally:
        kept.unlink(missing_ok=True)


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
    merge = git_path(folder, "MERGE_HEAD")
    if merge is not None and merge.exists():
        return "a merge in it did not finish; run `git merge --abort` in that folder, or commit it"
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


def _publish() -> Any:
    """Return the publishing module. It imports this one, so the import comes late."""
    return importlib.import_module(f"{__package__}.publish" if __package__ else "publish")


PUSH_TRIES = 3
# Two sessions on one computer share the checkout. Git lets one of them write.
LOCK_TRIES = 25
LOCK_WAIT = 0.2


def _in_scope(name: str) -> bool:
    root, separator, rest = name.partition("/")
    return root in (*HANDOFF_ROOTS, WORK_ITEMS) and bool(separator and rest)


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


def commit_and_push(settings: HandoffSettings, paths: Iterable[Path], message: str) -> str:
    """Publish the given files and every record that waits. Return what happened.

    The caller holds the lock. Every check comes before the first change.
    """
    return _publish().publish_files(settings, paths, message)


def _is_shipped_example(vault: Path, name: str, text: str) -> bool:
    """Say if a tracked record is an example, a test fixture, or a template to fill."""
    top = name.split("/")[0]
    if top != "Templates":
        return top in ("examples", "tests")
    # A template has placeholders, so it is not valid. A record that is valid is real.
    records = importlib.import_module(f"{__package__}.records" if __package__ else "records")
    metadata = parse_frontmatter(text)[0] or {}
    if metadata.get("type") == "work-item":
        return bool(records.problems(f"{WORK_ITEMS}/{metadata.get('id')}.md", text))
    folder, owner = ("bots", "bot") if metadata.get("kind") == "run" else ("projects", "project")
    return bool(records.problems(f"{folder}/{metadata.get(owner)}/1.md", text))


def _tracked_records(vault: Path) -> list[str]:
    """Return each tracked handoff or work item, by its content, that must not be here.

    A clean file can hide a real record that Git holds, and the other way round. So this
    looks at both versions.
    """
    found = {}
    for source in (("--cached",), ()):
        # Git finds the word quickly. A large vault has thousands of pages.
        listed = run_git(vault, "grep", *source, "-z", "-l", "-a", "-E", "handoff|work-item",
                         "--", ":(top,icase)*.md", f":(top,icase,exclude){HANDOFFS_FOLDER}")
        if listed.returncode > 1:
            return [f"cannot read the tracked files: {git_message(listed)}"]
        for name in _names(listed):
            if source:
                shown = run_git(vault, "show", f":{name}")
                if shown.returncode:
                    return [f"cannot read the tracked files: {git_message(shown)}"]
                text = shown.stdout
            else:
                try:
                    text = (vault / name).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
            text = text.removeprefix("\ufeff")
            kind = (parse_frontmatter(text)[0] or {}).get("type")
            if kind in ("handoff", "work-item") and not _is_shipped_example(vault, name, text):
                found[name] = f"this branch tracks {name}, which is a real {kind}"
    return list(found.values())


def handoff_guard(vault: Path) -> list[str]:
    """Return each way in which real handoffs could reach master or a public framework."""
    listed = run_git(vault, "ls-files", "-z", "--", f":(top,icase){HANDOFFS_FOLDER}")
    if listed.returncode:
        return [f"cannot list the tracked files: {git_message(listed)}"]
    problems = [
        f"this branch tracks {name}; handoffs belong only on their own branch"
        for name in _names(listed)
    ] + _tracked_records(vault)
    try:
        settings = handoff_settings(vault)
    except ToolError as error:
        return [*problems, str(error)]
    branch = f"refs/heads/{settings.branch}"
    if not settings.enabled and not run_git(
        vault, "rev-parse", "--verify", "--quiet", branch
    ).returncode:
        problems.append(f'the branch "{settings.branch}" exists, but handoffs are off')
    registry = _registry()
    if settings.enabled and registry.identity(vault).text == registry.PUBLIC_FRAMEWORK:
        problems.append("handoffs are on in the public framework; it ships them off")
    return problems
