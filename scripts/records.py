"""The format of a handoff: read, check, change, render, and show it.

A name is the path below `Handoffs/`, such as `projects/demo/1.md`. The validator, the
publishing code, and the commands use the same `problems`, so a record that a command
publishes always passes the validator.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

if __package__:
    from . import vaultlib
else:
    import vaultlib

HANDOFF_SCHEMA_PATH = "schemas/handoff.schema.json"
# Root folder: the kind of its handoffs and the field that repeats the folder name.
HANDOFF_FOLDERS = {"projects": ("session", "project"), "bots": ("run", "bot")}
KEEP_FILES = tuple(f"{root}/.keep" for root in HANDOFF_FOLDERS)
MAX_MESSAGE_CHARS = 300
SHOWN_CHARS = 120
# A comment after a value on the same line. A # inside quotes is not one.
_COMMENT_RE = re.compile(
    r"""["']?\w+["']?\s*:\s*(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^"'#\s](?:[^#]|(?<!\s)#)*?)(\s+#.*)""")
# These values are plain words, true, or false. Every other value is quoted, because
# YAML reads an unquoted 0123456 as a number.
PLAIN_FIELDS = ("type", "kind", "status", "created", "updated", "dirty")


def kind(name: str) -> str | None:
    """Return "record", "keep", or None for a file that does not belong in the branch."""
    if name in KEEP_FILES:
        return "keep"
    parts = name.split("/")
    plain = len(parts) == 3 and parts[0] in HANDOFF_FOLDERS and parts[2].endswith(".md")
    return "record" if plain else None


def normalize_yaml_scalars(value: Any) -> Any:
    """Convert PyYAML date objects to the ISO strings stored in Markdown."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: normalize_yaml_scalars(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_yaml_scalars(item) for item in value]
    return value


def read(data: str | bytes) -> tuple[dict[str, Any] | None, str, str | None]:
    """Return (metadata, body, problem). It never raises on bad input."""
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8")
        except UnicodeError as error:
            return None, "", f"cannot read file: {error.__class__.__name__}"
    # Some Windows editors start a UTF-8 file with a byte order mark.
    return vaultlib.parse_frontmatter(data.removeprefix("\ufeff"))


@lru_cache(maxsize=4)
def _checks(schema: str) -> dict[str, tuple[Any, list[str]]]:
    """Return for each kind the schema check and the fields of the other kind."""
    # Only a command that writes needs this package.
    from jsonschema import Draft202012Validator

    document = json.loads(schema)
    Draft202012Validator.check_schema(document)
    definitions = document["$defs"]
    # One schema for each kind names the wrong field. The oneOf of both does not.
    return {
        kind: (
            Draft202012Validator({"$defs": definitions, "$ref": f"#/$defs/{kind}"}),
            [name for name, rule in definitions[kind]["properties"].items() if rule is False],
        )
        for kind, _field in HANDOFF_FOLDERS.values()
    }


def _load_checks(root: Path) -> dict[str, tuple[Any, list[str]]]:
    try:
        from jsonschema import SchemaError
    except ImportError:
        raise vaultlib.ToolError(
            "Missing dependency jsonschema. Run: uv sync --locked --dev") from None
    try:
        return _checks((root / HANDOFF_SCHEMA_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, SchemaError):
        raise vaultlib.ToolError(
            f"{HANDOFF_SCHEMA_PATH}: missing or invalid handoff schema") from None


def problems(name: str, data: str | bytes, root: Path = SCRIPT_DIR.parent) -> list[str]:
    """Return each problem of a handoff: the field and the rule, without the name."""
    checks = _load_checks(root)
    parts = name.split("/")
    expected, field = HANDOFF_FOLDERS.get(parts[0], ("", ""))
    if kind(name) != "record":
        if not expected:
            return ["a handoff must be in projects/ or bots/"]
        return [f"a handoff must be directly in {parts[0]}/<{field}>/"]
    metadata, _body, problem = read(data)
    if metadata is None:
        return [vaultlib.one_line(problem)]
    try:
        metadata = normalize_yaml_scalars(metadata)
    except RecursionError:
        return ["frontmatter: a value contains itself"]
    if metadata.get("kind") != expected:
        return [f"kind: a handoff in {parts[0]}/ must have kind '{expected}'"]
    check, foreign = checks[expected]
    # YAML takes the last one of two fields with one name, and says nothing.
    found = [f"{twice}: this field is there more than one time" for twice in _twice(data)]
    found += [
        f"{other}: a {expected} handoff does not have this field"
        for other in foreign if other in metadata
    ]
    for violation in check.iter_errors(metadata):
        if violation.validator is None:
            continue  # A field of the other kind. Its violation has no field name.
        place = ".".join(str(part) for part in violation.absolute_path)
        found.append(f"{place or 'frontmatter'}: {violation.message[:MAX_MESSAGE_CHARS]}")
    owner = metadata.get(field)
    if isinstance(owner, str) and owner != parts[1]:
        found.append(f"{field}: must match the folder '{parts[1]}' (found '{owner}')")
    # A handoff can hold text that a terminal obeys.
    return [vaultlib.one_line(item) for item in found]


def _twice(data: str | bytes) -> list[str]:
    """Return each field name that the frontmatter has more than one time.

    YAML decides what a name is: `status:`, `status :`, and `"status":` are one name.
    """
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    block = vaultlib.FRONTMATTER_RE.match(text.removeprefix("\ufeff"))
    try:
        node = yaml.compose(block[1], yaml.SafeLoader) if block else None
    except (yaml.YAMLError, ValueError, RecursionError):
        return []  # Another check reports it.
    fields = node.value if isinstance(node, yaml.MappingNode) else []
    names = [str(key.value) for key, _value in fields]
    return sorted({name for name in names if names.count(name) > 1})


def allowed_patterns(metadata: dict[str, Any] | None) -> list[str]:
    """Return the kinds of personal data that the writer accepted. A secret is never one."""
    allowed = (metadata or {}).get("allowed_patterns")
    if not isinstance(allowed, list):
        return []
    return [name for name in vaultlib.PERSONAL_CATEGORIES if name in allowed]


def require_clean(name: str, data: str | bytes) -> None:
    """Refuse a record with a secret or personal data, in any field or in the body."""
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    vaultlib.require_clean(text, name, allowed_patterns(read(text)[0]))


def _line(name: str, value: Any) -> str:
    plain = name in PLAIN_FIELDS and not isinstance(value, bool)
    return f"{name}: {value if plain else vaultlib.json_text(value)}"


def render(fields: dict[str, Any], body: str) -> str:
    lines = "\n".join(_line(name, value) for name, value in fields.items())
    return f"---\n{lines}\n---\n\n# {fields['title']}\n\n{body}"


def change(text: str, updates: dict[str, str], extra: str = "") -> str:
    """Set frontmatter lines and add text at the end. Every other byte stays."""
    if text.startswith("\ufeff"):  # Some Windows editors start a file with this mark.
        return "\ufeff" + change(text[1:], updates, extra)
    wrong = vaultlib.ToolError(f"cannot change {', '.join(updates)} in this frontmatter")
    metadata = vaultlib.parse_frontmatter(text)[0]
    if metadata is None:
        raise wrong
    if _twice(text):
        raise wrong
    block = vaultlib.FRONTMATTER_RE.match(text)[1]
    # A file can have different line ends. Each line keeps its own one.
    parts = re.split(r"(\r?\n)", block)
    lines, ends = parts[::2], parts[1::2]
    line_end = "\r\n" if "\r\n" in ends else "\n"
    for name, value in updates.items():
        places = [i for i, old in enumerate(lines) if re.match(rf"([\"']?){name}\1\s*:(?:\s|$)", old)]
        if places:
            comment = _COMMENT_RE.fullmatch(lines[places[0]])
            lines[places[0]] = _line(name, value) + (comment[1] if comment else "")
        else:
            lines.append(_line(name, value))
            ends.append(line_end)
    start = text.index(block)
    body = text[start + len(block) :]
    if extra:
        body += ("" if body.endswith("\n") else line_end) + extra.replace("\n", line_end)
    changed = "".join(line + end for line, end in zip(lines, [*ends, ""], strict=True))
    new = text[:start] + changed + body
    # Hand-written frontmatter can spread a value over several lines.
    lines = "\n".join(_line(name, value) for name, value in updates.items())
    wanted = vaultlib.parse_frontmatter(f"---\n{lines}\n---\n")[0]
    if vaultlib.parse_frontmatter(new)[0] != metadata | wanted or _twice(new):
        raise wrong
    return new


def shown(value: Any, limit: int = SHOWN_CHARS) -> str:
    """Render a record value for text output: one short line, no control characters."""
    text = vaultlib.one_line(None if value is None else str(value))
    return text if len(text) <= limit else text[: limit - 1] + "…"
