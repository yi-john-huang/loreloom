"""Write, pick up, and close handoffs on their own branch.

The handoffs branch is checked out at `Handoffs/` in the vault, as a second Git
worktree. `master` ignores that folder, so no handoff reaches `master`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import recall  # noqa: E402
import vaultlib  # noqa: E402

FOLDER = vaultlib.HANDOFFS_FOLDER
SESSION_SECTIONS = (
    "Goal", "Verified state", "Unverified state", "Next step", "Decisions",
    "Failed attempts", "Questions for the owner",
)
RUN_LISTS = {  # Key in the state file: section of the handoff.
    "processed": "Processed",
    "pending": "Pending",
    "failures": "Failures",
    "carry_over": "Carry-over for the next run",
}
STATE_KEYS = ("summary", *RUN_LISTS, "ignored")
RUNS_FOLDER = Path(".loreloom") / "runs"
NO_PRIOR_STATE = "no prior state: fetch failed"
SLUG_LENGTH = 40
# These values are plain words, true, or false. Every other value is quoted, because
# YAML reads an unquoted 0123456 as a number.
PLAIN_FIELDS = ("type", "kind", "status", "created", "updated", "dirty")


def _branch_exists(vault: Path, name: str) -> bool:
    return vaultlib.run_git(vault, "rev-parse", "--verify", "--quiet", name).returncode == 0


def _add_worktree(settings: vaultlib.HandoffSettings) -> None:
    """Check out the handoffs branch: the local one, the remote one, or a new one."""
    vault, branch = settings.vault, settings.branch

    def git(folder: Path, *arguments: str) -> None:
        result = vaultlib.run_git(folder, *arguments)
        if result.returncode:
            raise vaultlib.ToolError(
                f"cannot create {vaultlib.to_posix(vault / FOLDER)}: "
                f"{vaultlib.git_message(result)}"
            )

    # Git still lists a checkout whose folder is gone. The folder does not exist
    # here, so this only removes that entry. A relative name could match a checkout
    # in another place.
    vaultlib.run_git(vault, "worktree", "remove", str(vault / FOLDER))
    if _branch_exists(vault, f"refs/heads/{branch}"):
        git(vault, "worktree", "add", "--quiet", FOLDER, branch)
        return
    if _branch_exists(vault, f"refs/remotes/origin/{branch}"):
        git(vault, "worktree", "add", "--quiet", "--track", "-b", branch,
            FOLDER, f"origin/{branch}")
        return
    new = vaultlib.run_git(
        vault, "worktree", "add", "--quiet", "--orphan", "-b", branch, FOLDER
    )
    if new.returncode:
        # Git before 2.42 has no --orphan here. Empty a detached checkout instead.
        git(vault, "worktree", "add", "--quiet", "--detach", FOLDER)
        git(vault / FOLDER, "checkout", "--quiet", "--orphan", branch)
        git(vault / FOLDER, "rm", "-r", "--force", "--quiet", ".")


def set_up(settings: vaultlib.HandoffSettings) -> Path:
    """Make Handoffs/ the checkout of the handoffs branch. Repeating it is safe."""
    vaultlib.require_enabled(settings)
    vault, folder = settings.vault, settings.vault / FOLDER
    if vaultlib.checkout_problem(settings) is None:
        return folder
    if folder.is_symlink() or folder.exists():
        return vaultlib.require_checkout(settings)  # It names the problem.
    probe = f"{FOLDER}/projects/probe.md"
    if vaultlib.run_git(vault, "check-ignore", "--quiet", probe).returncode:
        raise vaultlib.ToolError(
            f"{vaultlib.to_posix(vault)} must be a Git repository that ignores the "
            f"checkout: add the line /{FOLDER}/ to its .gitignore first"
        )
    problem = vaultlib.fetch_handoffs(settings)
    if problem:
        _note(
            f"could not reach the remote ({problem}); the branch stays on this "
            "computer until the next push"
        )
    _add_worktree(settings)
    for name in vaultlib.HANDOFF_ROOTS:
        root = folder / name
        if not root.is_dir():
            root.mkdir()
            (root / ".keep").touch()
    return folder


def _keep_files(folder: Path) -> list[Path]:
    """Return the empty files that keep projects/ and bots/ in the branch."""
    paths = [folder / name / ".keep" for name in vaultlib.HANDOFF_ROOTS]
    return [path for path in paths if path.is_file()]


def _take_newer(settings: vaultlib.HandoffSettings) -> str | None:
    """Put the fetched commits below the local ones. Return the reason when it fails."""
    folder = settings.vault / FOLDER
    remote = f"refs/remotes/origin/{settings.branch}"
    if not _branch_exists(settings.vault, remote):
        return None
    for path in _keep_files(folder):
        name = path.relative_to(folder).as_posix()
        if vaultlib.run_git(folder, "ls-files", "--error-unmatch", name).returncode:
            path.unlink()  # Git refuses to write over a file that it does not know.
    if not _branch_exists(folder, "HEAD"):
        result = vaultlib.run_git(folder, "merge", "--quiet", "--ff-only", remote)
        return vaultlib.git_message(result) if result.returncode else None

    def rebase(*arguments: str) -> str | None:
        result = vaultlib.run_git(
            folder, "-c", "rebase.autoStash=true", "-c", "commit.gpgSign=false",
            "rebase", "--quiet", *arguments, remote,
        )
        if not result.returncode:
            return None
        vaultlib.run_git(folder, "rebase", "--abort")
        return vaultlib.git_message(result)

    problem = rebase()
    if problem:
        changed = vaultlib.run_git(
            folder, "log", "--no-renames", "--format=", "--name-only", f"{remote}..HEAD"
        ).stdout.split("\n")
        # Two computers can pick up the same run handoff. The status on the remote
        # wins, so that one bot does not stop until the owner repairs the branch.
        # During a rebase, "ours" is the remote side.
        if all(name.startswith("bots/") for name in changed if name):
            problem = rebase("--strategy-option=ours")
    return problem


def sync(settings: vaultlib.HandoffSettings) -> None:
    """Take newer handoffs before a session step. Offline, the local state is used."""
    if not settings.auto_push:
        return
    vaultlib.require_checkout(settings)
    problem = vaultlib.fetch_handoffs(settings) or _take_newer(settings)
    if problem:
        _note(f"could not take newer handoffs from the remote: {problem}")


def _note(text: str) -> None:
    print(f"note: {text}", file=sys.stderr)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _moment(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text: str) -> str:
    """Return the text as a part of a file name that is safe on every system."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower())[:SLUG_LENGTH]
    return slug.strip("-") or "handoff"


def require_name(value: str, label: str) -> str:
    if not vaultlib.is_name(value):
        raise vaultlib.ToolError(
            f"the {label} {value!r} must be a plain name without a path separator"
        )
    return value


def _one_line(value: str, label: str) -> str:
    text = " ".join(value.split())
    if not text:
        raise vaultlib.ToolError(f"the {label} is empty")
    return text


def read_draft(path: Path, allowed: Sequence[str]) -> str:
    """Read the body of a session handoff. Every section must be there once."""
    name = vaultlib.to_posix(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise vaultlib.ToolError(f"cannot read {name}: {error.__class__.__name__}") from None
    if text.startswith("---\n"):
        raise vaultlib.ToolError(
            f"{name} must hold only the sections; the tool writes the frontmatter"
        )
    found = []
    fence = ""
    for line in text.splitlines():
        mark = re.match(r" {0,3}(```+|~~~+)", line)
        if mark and not fence:
            fence = mark[1]
        elif mark and line.strip().startswith(fence) and not line.strip(" `~"):
            fence = ""
        elif not fence and (heading := re.match(r"## +(.+?)[ #]*$", line)):
            found.append(heading[1])
    for problem, count in (("no section", 0), ("twice the section", 2)):
        names = [
            f'"## {item}"' for item in SESSION_SECTIONS if min(found.count(item), 2) == count
        ]
        if names:
            raise vaultlib.ToolError(f"{name} has {problem} {', '.join(names)}")
    # This check names a line of the draft, which the writer can look up.
    vaultlib.require_clean(text, name, allowed)
    # The tool writes the title. A copy of the template also starts with one.
    return re.sub(r"\A\s*(?:# [^\n]*\n)?\s*", "", text).rstrip() + "\n"


def render(fields: dict[str, Any], body: str) -> str:
    lines = []
    for name, value in fields.items():
        plain = name in PLAIN_FIELDS and not isinstance(value, bool)
        lines.append(f"{name}: {value if plain else json.dumps(value, ensure_ascii=False)}")
    return "---\n" + "\n".join(lines) + f"\n---\n\n# {fields['title']}\n\n{body}"


def create(
    settings: vaultlib.HandoffSettings, relative: str, text: str, allowed: Sequence[str] = ()
) -> Path:
    """Write a new handoff. It never replaces a file, and a refusal leaves nothing."""
    vaultlib.require_clean(text, "the handoff", allowed)
    path = vaultlib.require_checkout(settings) / relative
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except FileExistsError:
        raise vaultlib.ToolError(
            f"{vaultlib.to_posix(path)} exists; nothing is written", vaultlib.EXIT_CLASH
        ) from None
    except OSError as error:
        raise vaultlib.ToolError(
            f"cannot write {vaultlib.to_posix(path)}: {error.strerror}"
        ) from None
    return path


def _git_facts(folder: Path) -> dict[str, Any]:
    """Return branch, commit, and dirty of the calling repository."""
    commit = vaultlib.run_git(folder, "rev-parse", "HEAD")
    if commit.returncode:
        raise vaultlib.ToolError(
            f"{vaultlib.to_posix(folder)} is in a repository with no commit"
        )
    branch = vaultlib.run_git(folder, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    status = vaultlib.run_git(folder, "status", "--porcelain")
    if status.returncode:
        raise vaultlib.ToolError(f"git status failed: {vaultlib.git_message(status)}")
    return {
        "branch": "detached" if branch == "HEAD" else branch,
        "commit": commit.stdout.strip()[:40],
        "dirty": bool(status.stdout),
    }


def run_write_session(options: argparse.Namespace) -> int:
    settings = vaultlib.handoff_settings(vaultlib.resolve_vault().path)
    here = Path.cwd()
    repository = vaultlib.require_repository(settings, here)
    vaultlib.require_checkout(settings)
    project = repository if options.project is None else options.project
    require_name(project, "project")
    title = _one_line(options.title, "title")
    agent = _one_line(options.agent, "agent")
    body = read_draft(options.draft, options.allow_pattern)
    now = _now()
    fields = {
        "type": "handoff", "kind": "session", "title": title, "agent": agent,
        "status": "open", "created": _moment(now), "updated": _moment(now),
        "project": project, "repository": repository, **_git_facts(here),
    }
    if options.allow_pattern:
        fields["allowed_patterns"] = sorted(set(options.allow_pattern))
    name = f"{now:%Y%m%dT%H%M%SZ}-{_slug(agent)}-{_slug(title)}.md"
    path = create(
        settings, f"projects/{project}/{name}", render(fields, body), options.allow_pattern
    )
    print(vaultlib.to_posix(path))
    print(vaultlib.commit_and_push(settings, [path], f"Add handoff {path.stem}"))
    return vaultlib.EXIT_OK


def find(settings: vaultlib.HandoffSettings, given: str) -> Path:
    """Return a handoff from a full path, a path in the vault, or a relative path."""
    folder = vaultlib.require_checkout(settings)
    path = Path(given)
    if path.parts[:1] == (FOLDER,):
        path = settings.vault / path
    path = Path.cwd() / path
    if vaultlib.handoff_name(folder, path) is None:
        raise vaultlib.ToolError(
            f"{vaultlib.to_posix(given)} is not a handoff under "
            f"{vaultlib.to_posix(folder)}/projects or /bots"
        )
    return path


def read(path: Path) -> tuple[dict[str, Any], str]:
    """Return the frontmatter and the whole text, with its line ends unchanged."""
    try:
        with open(path, encoding="utf-8", newline="") as stream:
            text = stream.read()
    except (OSError, UnicodeError) as error:
        raise vaultlib.ToolError(
            f"cannot read {vaultlib.to_posix(path)}: {error.__class__.__name__}"
        ) from None
    metadata, _body, problem = vaultlib.parse_frontmatter(text)
    if metadata is None or metadata.get("type") != "handoff":
        reason = problem or "its frontmatter is not of type handoff"
        raise vaultlib.ToolError(f"{vaultlib.to_posix(path)}: {reason}")
    return metadata, text


def change(path: Path, updates: dict[str, str], extra: str = "") -> None:
    """Set frontmatter lines and add text at the end. Every other byte stays."""
    metadata, text = read(path)
    block = vaultlib.FRONTMATTER_RE.match(text)[1]
    line_end = "\r\n" if "\r\n" in block else "\n"
    lines = block.split(line_end)
    for name, value in updates.items():
        plain = name in PLAIN_FIELDS
        line = f"{name}: {value if plain else json.dumps(value, ensure_ascii=False)}"
        places = [i for i, old in enumerate(lines) if old.startswith(f"{name}:")]
        if places:
            lines[places[0]] = line
        else:
            lines.append(line)
    start = text.index(block)
    body = text[start + len(block) :]
    if extra:
        body += ("" if body.endswith("\n") else "\n") + extra
    new = text[:start] + line_end.join(lines) + body
    # Hand-written frontmatter can spread a value over several lines.
    result = vaultlib.parse_frontmatter(new)[0] or {}
    if {name: value for name, value in result.items() if name not in updates} != {
        name: value for name, value in metadata.items() if name not in updates
    } or not set(updates) <= set(result):
        raise vaultlib.ToolError(
            f"{vaultlib.to_posix(path)}: cannot change {', '.join(updates)} in this frontmatter"
        )
    allowed = metadata.get("allowed_patterns")
    allowed = [name for name in vaultlib.PERSONAL_CATEGORIES
               if isinstance(allowed, list) and name in allowed]
    vaultlib.require_clean(new, "the handoff", allowed)
    temporary = path.with_name(f".{path.name}.new")
    try:
        with open(temporary, "w", encoding="utf-8", newline="") as stream:
            stream.write(new)
        temporary.replace(path)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise vaultlib.ToolError(
            f"cannot write {vaultlib.to_posix(path)}: {error.strerror}"
        ) from None


def require_state(path: Path, metadata: dict[str, Any], kind: str, status: str) -> None:
    name = vaultlib.to_posix(path)
    if metadata.get("kind") != kind:
        raise vaultlib.ToolError(f"{name} is not a {kind} handoff")
    if metadata.get("status") != status:
        raise vaultlib.ToolError(
            f'{name} has status "{metadata.get("status")}"; this step needs "{status}"'
        )


def compare(metadata: dict[str, Any], folder: Path) -> tuple[str, list[str]]:
    """Compare the recorded Git facts with the repository of a folder."""
    recorded = [str(metadata.get(name, "-")) for name in ("repository", "branch", "commit")]
    repository = vaultlib.repository_name(folder)
    if repository is None:
        current = ["-", "-", "-"]
    else:
        branch = vaultlib.run_git(folder, "symbolic-ref", "--quiet", "--short", "HEAD")
        commit = vaultlib.run_git(folder, "rev-parse", "--verify", "--quiet", "HEAD")
        current = [
            repository, branch.stdout.strip() or "detached", commit.stdout.strip() or "-",
        ]
    same = (
        recorded[0].casefold() == current[0].casefold(),
        recorded[1] == current[1],
        len(recorded[2]) >= 7 and current[2].startswith(recorded[2]),
    )
    verdict = "match"
    for name, equal in zip(("repository", "branch", "commit"), same, strict=True):
        if not equal:
            verdict = f"{name} differs"
            break
    lines = [
        f"{name}: recorded {vaultlib.one_line(old)}, current {vaultlib.one_line(new)}"
        for name, old, new in zip(
            ("repository", "branch", "commit"), recorded, current, strict=True)
    ]
    if metadata.get("dirty") is True:
        lines.append("note: the writer had changes that are not in the recorded commit")
    return verdict, lines


def run_pickup(options: argparse.Namespace) -> int:
    settings = vaultlib.handoff_settings(vaultlib.resolve_vault().path)
    vaultlib.require_enabled(settings)
    here = Path.cwd()
    if options.check:
        path = find(settings, options.path)
        metadata, _text = read(path)
        if metadata.get("kind") != "session":
            raise vaultlib.ToolError(f"{vaultlib.to_posix(path)} is not a session handoff")
        verdict, lines = compare(metadata, here)
        print("\n".join([verdict, *lines]))
        return vaultlib.EXIT_OK
    vaultlib.require_repository(settings, here)
    agent = _one_line(options.by, "name of the agent")
    sync(settings)
    path = find(settings, options.path)
    require_state(path, read(path)[0], "session", "open")
    change(path, {"status": "picked-up", "updated": _moment(_now()), "picked_up_by": agent})
    print(vaultlib.to_posix(path))
    print(vaultlib.commit_and_push(settings, [path], f"Pick up handoff {path.stem}"))
    return vaultlib.EXIT_OK


def _wiki_link(page: str) -> str:
    name = vaultlib.to_posix(page).removesuffix(".md")
    if not re.fullmatch(r"Wiki(?:/(?!\.)[^/\[\]|#^\x00-\x1f]+){2,}", name):
        raise vaultlib.ToolError(f"{page!r} is not the path of a Wiki page")
    return f"[[{name}]]"


def run_close(options: argparse.Namespace) -> int:
    settings = vaultlib.handoff_settings(vaultlib.resolve_vault().path)
    vaultlib.require_repository(settings, Path.cwd())
    sync(settings)
    path = find(settings, options.path)
    require_state(path, read(path)[0], "session", "picked-up")
    links = [f"- {_wiki_link(page)}" for page in options.promoted] or ["- None"]
    change(
        path,
        {"status": "closed", "updated": _moment(_now())},
        "\n## Promoted\n\n" + "\n".join(links) + "\n",
    )
    print(vaultlib.to_posix(path))
    print(vaultlib.commit_and_push(settings, [path], f"Close handoff {path.stem}"))
    return vaultlib.EXIT_OK


def _plain_line(value: Any) -> str | None:
    """Return text as one line that cannot start a heading, or None for other values."""
    if not isinstance(value, str) or not value.strip():
        return None
    return re.sub(r"\A(?=#)", r"\\", " ".join(value.split()))


def read_state(path: Path, allowed: Sequence[str]) -> dict[str, Any]:
    """Read what a bot run reports. Every key must be there, with the right type."""
    name = vaultlib.to_posix(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError) as error:
        raise vaultlib.ToolError(f"cannot read {name}: {error.__class__.__name__}") from None
    except ValueError:
        raise vaultlib.ToolError(f"{name} is not valid JSON") from None
    if not isinstance(data, dict):
        raise vaultlib.ToolError(f"{name} must hold one JSON object")
    state: dict[str, Any] = {}
    for key in STATE_KEYS:
        value = data.get(key)
        if key == "summary":
            state[key] = _plain_line(value)
            valid = state[key] is not None
            need = "text"
        else:
            state[key] = [_plain_line(item) for item in value] if isinstance(value, list) else None
            valid = state[key] is not None and None not in state[key]
            need = "a list of text; use [] when it is empty"
        if not valid:
            raise vaultlib.ToolError(f'"{key}" in {name} must be {need}')
        vaultlib.require_clean(
            state[key] if key == "summary" else "\n".join(state[key]),
            f'"{key}" in {name}', allowed,
        )
    unknown = sorted(set(data) - set(STATE_KEYS))
    if unknown:
        raise vaultlib.ToolError(f'"{unknown[0]}" in {name} is not a known key')
    return state


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items or ["None"]) + "\n"


def run_body(state: dict[str, Any]) -> str:
    """Render the sections. The tool counts the items, so a count is never free text."""
    parts = [f"## Run summary\n\n{state['summary']}\n"]
    if state["ignored"]:
        parts.append(
            f"Ignored because it is not part of the routine ({len(state['ignored'])}):\n\n"
            + _bullets(state["ignored"])
        )
    for key, heading in RUN_LISTS.items():
        parts.append(f"## {heading} ({len(state[key])})\n\n{_bullets(state[key])}")
    return "\n".join(parts)


def run_handoffs(folder: Path, bot: str) -> list[tuple[Path, dict[str, Any]]]:
    """Return the readable run handoffs of one bot, oldest first."""
    found = []
    for path in sorted((folder / "bots" / bot).glob("*.md")):
        metadata, _body, _problem = vaultlib.load_frontmatter(path)
        if metadata and metadata.get("type") == "handoff" and metadata.get("kind") == "run":
            found.append((path, metadata))
    return found


def _relative(settings: vaultlib.HandoffSettings, path: Path) -> str:
    return path.relative_to(settings.vault).as_posix()


def _run_file(settings: vaultlib.HandoffSettings, bot: str, run_id: str) -> Path:
    return settings.vault / RUNS_FOLDER / bot / f"{run_id}.json"


def read_run(settings: vaultlib.HandoffSettings, bot: str, run_id: str) -> dict[str, Any]:
    """Return what start-run recorded for this run, or an empty dict."""
    try:
        data = json.loads(_run_file(settings, bot, run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_run_record(
    settings: vaultlib.HandoffSettings, bot: str, run_id: str, run: dict[str, Any]
) -> None:
    path = _run_file(settings, bot, run_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        # end-run finds the handoffs by their picked_up_by field, so it still works.
        _note(f"cannot write {vaultlib.to_posix(path)}: {error.strerror}")


def _uncommitted(folder: Path, bot: str, runs: Sequence[Path]) -> list[Path]:
    """Return the handoffs of the bot that an earlier run could not commit."""
    names = vaultlib.run_git(
        folder, "--literal-pathspecs", "ls-files", "-z", "--modified", "--others",
        "--", f"bots/{bot}", *(f"{name}/.keep" for name in vaultlib.HANDOFF_ROOTS),
    ).stdout.split("\0")
    known = {*runs, *_keep_files(folder)}
    return [path for path in map(folder.joinpath, filter(None, names)) if path in known]


def _master_commit(vault: Path) -> str | None:
    result = vaultlib.run_git(
        vault, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/master"
    )
    return result.stdout.strip()[:40] or None


def _require_bot_run(
    settings: vaultlib.HandoffSettings, options: argparse.Namespace
) -> vaultlib.BotSettings:
    require_name(options.bot, "bot")
    require_name(options.run_id, "run ID")
    return vaultlib.require_bot(settings, options.bot)


def write_run(
    settings: vaultlib.HandoffSettings, bot: vaultlib.BotSettings,
    options: argparse.Namespace, run: dict[str, Any],
) -> Path:
    """Write the handoff of one bot run from its state file."""
    folder = vaultlib.require_checkout(settings)
    given = options.vault_commit
    if given is not None and not re.fullmatch(r"[0-9a-f]{7,40}", given):
        raise vaultlib.ToolError("--vault-commit must be a commit of 7 to 40 hex characters")
    commit = run.get("vault_commit") or given or _master_commit(settings.vault)
    if not commit:
        raise vaultlib.ToolError(
            "the vault has no origin/master; pass the commit of the run with --vault-commit"
        )
    state = read_state(options.state, options.allow_pattern)
    if run.get("fetch_failed"):
        state["summary"] += f"\n\nNote: {NO_PRIOR_STATE}."
    for path, metadata in run_handoffs(folder, bot.name):
        if str(metadata.get("run_id")) == options.run_id:
            raise vaultlib.ToolError(
                f"run {options.run_id} already has the handoff {vaultlib.to_posix(path)}",
                vaultlib.EXIT_CLASH,
            )
    now = _now()
    fields = {
        "type": "handoff", "kind": "run", "title": f"{bot.name} run {options.run_id}",
        "agent": bot.name, "status": "open", "created": _moment(now),
        "updated": _moment(now), "bot": bot.name, "run_id": options.run_id,
        "routine": bot.routine, "vault_commit": commit,
    }
    if options.allow_pattern:
        fields["allowed_patterns"] = sorted(set(options.allow_pattern))
    name = f"{now:%Y%m%dT%H%M%SZ}-{_slug(bot.name)}-{_slug(options.run_id)}.md"
    return create(
        settings, f"bots/{bot.name}/{name}", render(fields, run_body(state)),
        options.allow_pattern,
    )


def pick_up_runs(
    settings: vaultlib.HandoffSettings, bot: str, run_id: str
) -> list[recall.Record]:
    """Mark the handoffs that this run continues. Return them, oldest first."""
    runs = run_handoffs(settings.vault / FOLDER, bot)
    ended = {str(metadata.get("run_id")) for _path, metadata in runs}
    picked = []
    for path, metadata in runs:
        status, reader = metadata.get("status"), str(metadata.get("picked_up_by"))
        # A run that never wrote a handoff did not finish the work that it picked up.
        if status == "open" or status == "picked-up" and reader not in ended:
            picked.append(recall.build_record(_relative(settings, path), metadata, ""))
            if status == "open" or reader != run_id:
                updates = {
                    "status": "picked-up", "updated": _moment(_now()), "picked_up_by": run_id,
                }
                try:
                    change(path, updates)
                except vaultlib.ToolError as error:
                    _note(str(error))
    return sorted(picked, key=lambda record: (record.created or "", record.path))


def run_start(options: argparse.Namespace) -> int:
    settings = vaultlib.handoff_settings(vaultlib.resolve_vault().path)
    bot = _require_bot_run(settings, options).name
    folder = set_up(settings)
    run_id = options.run_id
    offline = vaultlib.fetch_handoffs(settings)
    problem = None if offline else _take_newer(settings)
    if problem:
        _note(f"could not take newer handoffs from the remote: {problem}")
    runs = run_handoffs(folder, bot)
    if any(str(metadata.get("run_id")) == run_id for _path, metadata in runs):
        raise vaultlib.ToolError(
            f"run {run_id} of {bot} has ended; start with a new run ID, "
            f"for example {run_id}-2", vaultlib.EXIT_CLASH,
        )
    run = read_run(settings, bot, run_id)
    commit = run.get("vault_commit") or _master_commit(settings.vault)
    records: list[recall.Record] = []
    if offline:
        _note(f"could not reach the remote: {offline}")
        # A start that worked before keeps its list.
        given = run.get("picked_up") or []
        records = [
            recall.build_record(name, metadata, "") for path, metadata in runs
            if (name := _relative(settings, path)) in given
        ]
        records.sort(key=lambda record: (record.created or "", record.path))
    else:
        records = pick_up_runs(settings, bot, run_id)
        try:
            vaultlib.commit_and_push(
                settings, _uncommitted(folder, bot, [path for path, _metadata in runs]),
                f"Pick up handoffs of {bot} for run {run_id}",
            )
        except vaultlib.ToolError as error:
            _note(str(error))
    failed = bool(offline) and run.get("fetch_failed") is not False
    names = [record.path for record in records]
    write_run_record(settings, bot, run_id, {
        "vault_commit": commit, "picked_up": names, "fetch_failed": failed,
    })
    if failed:
        print(NO_PRIOR_STATE)
    invalid = sum(1 for _path in (folder / "bots" / bot).glob("*.md")) - len(runs)
    print(recall.build_brief(
        f"bot {bot}", [("Handoffs that this run continues, oldest first", records)], invalid,
    ), end="")
    print(json.dumps(
        {"bot": bot, "run_id": run_id, "vault_commit": commit, "handoffs": names},
        ensure_ascii=False,
    ))
    return vaultlib.EXIT_OK


def close_runs(settings: vaultlib.HandoffSettings, bot: str, run_id: str) -> list[Path]:
    """Close the handoffs that this run picked up."""
    closed = []
    for path, metadata in run_handoffs(settings.vault / FOLDER, bot):
        if metadata.get("status") == "picked-up" and str(metadata.get("picked_up_by")) == run_id:
            try:
                change(path, {"status": "closed", "updated": _moment(_now())})
            except vaultlib.ToolError as error:
                _note(str(error))
            else:
                closed.append(path)
    return closed


def run_end(options: argparse.Namespace) -> int:
    """Print one result line, which the bot copies to its pull request."""
    try:
        settings = vaultlib.handoff_settings(vaultlib.resolve_vault().path)
        bot = _require_bot_run(settings, options)
        path = write_run(settings, bot, options, read_run(settings, bot.name, options.run_id))
        # The new handoff exists now. Before this point the old ones stay picked up.
        closed = close_runs(settings, bot.name, options.run_id)
        outcome = vaultlib.commit_and_push(
            settings, [path, *closed], f"Add handoff {path.stem}")
    except vaultlib.ToolError as error:
        print(f"handoff: FAILED (exit {error.code}) {vaultlib.one_line(str(error))}")
        raise
    name = _relative(settings, path)
    if settings.auto_push:
        print(f"handoff: pushed {name}")
    else:
        print(f"handoff: written {name} ({outcome})")
    return vaultlib.EXIT_OK


def run_setup(_options: argparse.Namespace) -> int:
    settings = vaultlib.handoff_settings(vaultlib.resolve_vault().path)
    folder = set_up(settings)
    try:
        outcome = vaultlib.commit_and_push(
            settings, _keep_files(folder), "Create the handoffs branch"
        )
    except vaultlib.ToolError as error:
        if error.code != vaultlib.EXIT_PUSH_FAILED:
            raise
        outcome = f"the push comes later: {error}"
    print(f"{vaultlib.to_posix(folder)} is ready on branch {settings.branch}; {outcome}")
    return vaultlib.EXIT_OK


def _add_allow_pattern(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allow-pattern", action="append", default=[], metavar="CATEGORY",
        help="accept one kind of personal data: " + " or ".join(vaultlib.PERSONAL_CATEGORIES),
    )


def _add_run_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--bot", required=True, help="a bot that the vault lists")
    parser.add_argument(
        "--run-id", required=True, help="the name of this run, for example 2026-12-27"
    )


def add_commands(commands: Any) -> None:
    """Add `handoff` and its subcommands to the loreloom parser."""
    parser = commands.add_parser("handoff", help="write and pick up handoffs")
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")

    setup = actions.add_parser(
        "setup", help="check out the handoffs branch at Handoffs/ in the vault"
    )
    setup.set_defaults(run=run_setup)

    write = actions.add_parser("write", help="write a new handoff")
    kinds = write.add_subparsers(dest="kind", required=True, metavar="KIND")
    session = kinds.add_parser(
        "session",
        help="hand a coding session over",
        description="Run it inside the repository that you worked in. The tool fills the "
        "repository, the branch, the commit, and the state of the working tree.",
    )
    session.add_argument("--agent", required=True, help="your name, for example codex")
    session.add_argument("--title", required=True)
    session.add_argument(
        "--from", dest="draft", required=True, type=Path, metavar="DRAFT.md",
        help="a file with the sections: " + ", ".join(SESSION_SECTIONS),
    )
    session.add_argument("--project", help="default: the name of the repository")
    _add_allow_pattern(session)
    session.set_defaults(run=run_write_session)

    pickup = actions.add_parser(
        "pickup",
        help="compare a session handoff with this repository, or mark it as picked up",
        description="Run it inside the repository where the work continues.",
    )
    pickup.add_argument("path")
    step = pickup.add_mutually_exclusive_group(required=True)
    step.add_argument(
        "--check", action="store_true",
        help="print match, repository differs, branch differs, or commit differs",
    )
    step.add_argument("--by", metavar="AGENT", help="set the status to picked-up")
    pickup.set_defaults(run=run_pickup)

    close = actions.add_parser("close", help="close a session handoff that is picked up")
    close.add_argument("path")
    close.add_argument(
        "--promoted", nargs="+", default=[], metavar="PAGE",
        help="Wiki pages that took over lasting facts, for example Wiki/concepts/Tables",
    )
    close.set_defaults(run=run_close)

    start = actions.add_parser(
        "start-run",
        help="start a bot run: mark and list the handoffs of its earlier runs",
        description="The last line of the output is one JSON object with the paths. "
        "A remote that gives no answer does not stop the run.",
    )
    _add_run_options(start)
    start.set_defaults(run=run_start)

    end = actions.add_parser(
        "end-run",
        help="write the handoff of a bot run and close the ones that it continued",
        description="The state file is one JSON object with the keys "
        + ", ".join(STATE_KEYS)
        + ". The summary is text, and every other value is a list of text.",
    )
    _add_run_options(end)
    end.add_argument("--state", required=True, type=Path, metavar="FILE.json")
    end.add_argument(
        "--vault-commit", metavar="COMMIT",
        help="master commit that the run started from, when start-run did not record it",
    )
    _add_allow_pattern(end)
    end.set_defaults(run=run_end)
