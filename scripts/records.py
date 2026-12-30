"""The format of a handoff and of a work item: read, check, change, render, and show it.

A name is the path below `Handoffs/`, such as `projects/demo/1.md` or `work-items/1.md`.
The validator, the publishing code, and the commands use the same `problems`, so a record
that a command publishes always passes the validator.
"""

from __future__ import annotations

import json
import re
import secrets
import sys
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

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
ITEM_SCHEMA_PATH = "schemas/work-item.schema.json"
ITEM_FOLDER = vaultlib.WORK_ITEMS
# The order in the file. A field that is not here belongs to the person, and comes last.
ITEM_FIELDS = (
    "type", "id", "title", "status", "product", "component", "assignee", "created", "updated",
    "updated_by", "completed", "tracker", "summary", "blocked_by", "result", "links",
)
REQUIRED_ITEM_FIELDS = ("type", "id", "title", "status", "product", "created", "updated")
ITEM_SLUG_LENGTH = 40
# A field of an address that gives access, by a word in its name. `author` is no such
# word, and `issueKey` is only a number.
_ACCESS_RE = re.compile(
    r"token|secret|passw|passphrase|passcode|^pass$|pwd|credential|signature|^sig$|jwt|session"
    r"|sessid|^sid$|bearer|auth(?!or(?!iz)|user)|key(?:s|id)?$")
# A field that names a project or an issue, such as `projectKey=SHOP`. Only its value is
# screened, so a token in it is still found.
_NUMBER_KEY_RE = re.compile(
    r"(?:selected)?(?:board|component|epic|group|issue|item|page|parent|project|sort|space"
    r"|sprint|story|task|ticket)keys?")
MAX_MESSAGE_CHARS = 300
SHOWN_CHARS = 120
# A comment after a value on the same line. A # inside quotes is not one.
_COMMENT_RE = re.compile(
    r"""["']?\w+["']?\s*:\s*(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^"'#\s](?:[^#]|(?<!\s)#)*?)(\s+#.*)""")
# These values are plain words, true, or false. Every other value is quoted, because
# YAML reads an unquoted 0123456 as a number.
PLAIN_FIELDS = ("type", "kind", "status", "created", "updated", "completed", "dirty")
_PLAIN_RE = re.compile(r"(?!(?:true|false|null|yes|no|on|off|y|n)\Z)[a-z][a-z-]*|\d{4}-\d\d-\d\d[T\d:.Z+-]*")
# --- An address in a text ---
# The screen reads the text as it is. What it finds never goes out. The rules here only say
# how much waits: the complete sync, or in doubt only this item. So a mistake here cannot
# publish what the screen finds, and a harmless address costs one item.
_MARK = (
    "\"'`<>" r"\u2018-\u201f\u2026\u3000-\u3003\u3008-\u3011\u3014-\u301b"
    r"\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65")
# From the scheme to the next space, with everything between.
_RUN_RE = re.compile(r"[a-z][a-z0-9+.-]{1,20}://\S*", re.IGNORECASE)
_FIELD_RE = re.compile(r"(?<=[?&;#/])([\w.%$+\[\]-]+)(?==)", re.ASCII)
_USER_RE = re.compile(rf"https?://[^\s/?#{_MARK}]*@", re.IGNORECASE)
# What divides an address or ends it: before a field, and at a mark.
_BETWEEN_RE = re.compile(rf"[?&;#](?=/?[\w.%$+\[\]-]+=)|[{_MARK}]", re.ASCII)
# The screen can take an address with an `@` for a password. It is clear only when it has exactly
# the form `://name:password@host` or `://token@host`. A short name is no token.
_NO_PASSWORD_RE = re.compile(
    r"://(?=\S{0,500}@)(?![\w.~%!$&*+=:-]{0,500}@(?:(?:[\w-]{1,99}\.)+\w|[\w-]{1,99}[:/]\w))"
    r"|://[\w.%+-]{1,11}(?=@)", re.ASCII)
# What ends a text before an address, as in `[key=SHOP](https://...)`.
_BEFORE_RE = re.compile(r"[|，。、；]|(?=https?://)", re.IGNORECASE)


def kind(name: str) -> str | None:
    """Return "record", "keep", or None for a file that does not belong in the branch."""
    if name in KEEP_FILES:
        return "keep"
    parts = name.split("/")
    plain = is_item(name) and len(parts) == 2 or parts[0] in HANDOFF_FOLDERS and len(parts) == 3
    return "record" if plain and parts[-1].endswith(".md") else None


def is_item(name: str) -> bool:
    """Say if a name is one of the folder of the work items, also when it is a wrong one."""
    return name.startswith(f"{ITEM_FOLDER}/")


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
def _item_check(schema: str) -> Any:
    from jsonschema import Draft202012Validator

    document = json.loads(schema)
    Draft202012Validator.check_schema(document)
    return Draft202012Validator(document)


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


def _load(root: Path, path: str, what: str, make: Callable[[str], Any]) -> Any:
    try:
        from jsonschema import SchemaError
    except ImportError:
        raise vaultlib.ToolError(
            "Missing dependency jsonschema. Run: uv sync --locked --dev") from None
    try:
        return make((root / path).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, SchemaError):
        raise vaultlib.ToolError(f"{path}: missing or invalid {what} schema") from None


def _violation(violation: Any) -> str:
    """Render one broken rule of a schema. It can repeat the value, so a secret is hidden."""
    place = ".".join(str(part) for part in violation.absolute_path) or "frontmatter"
    text = violation.message[:MAX_MESSAGE_CHARS]
    if violation.validator == "pattern" and "description" in violation.schema:
        shown = vaultlib.json_text(violation.instance)[:SHOWN_CHARS]  # A pattern helps nobody.
        text = f"{shown} is not valid. It needs: {violation.schema['description']}"
    return f"{place}: {vaultlib.MASK if hides(violation.message) else text}"


def _field_name(name: str) -> str:
    return re.sub(r"[^a-z]", "", unquote(name).lower())


def _without_projects(text: str) -> str:
    """Return a text without the names of fields such as `projectKey`.

    This is the only thing that the screen of a work item does not read. So a name with a
    number in it stays, and the text keeps its length.
    """
    def plain(name: re.Match[str]) -> str:
        is_project = re.fullmatch(r"[A-Za-z_-]+", name[1]) and _NUMBER_KEY_RE.fullmatch(
            _field_name(name[1]))
        return "x" * len(name[1]) if is_project else name[1]

    return _RUN_RE.sub(lambda run: _FIELD_RE.sub(plain, run[0]), text)


def _apart(text: str) -> str:
    """Return a text in which each field of an address, and each text around it, is alone."""
    # The fields are first, because a space ends an address.
    text = _RUN_RE.sub(lambda run: _BETWEEN_RE.sub(" | ", run[0]), text)
    return _BEFORE_RE.sub(" | ", _NO_PASSWORD_RE.sub(r"\g<0> | ", text))


def hides(text: str) -> bool:
    """Say if no output may show a text: it holds a secret, personal data, or access."""
    return bool(vaultlib.screen(_without_projects(text)) or _access_problem(text))


def printable(text: str) -> str:
    """Return a message without a value that no output may show.

    Each error, note, and problem goes through this function, so no other place has to
    think of it. A message can repeat a file name, a value, or a text of Git.
    """
    def line(shown: str) -> str:
        if not hides(shown):
            return shown
        rest = ""
        for part in reversed(re.split(r"(\s+)", shown)):
            if hides(part):
                # The end of this word can say that the next one is a secret, as in `x/token: abc`.
                ends = (part[start:] for start in range(max(0, len(part) - 100), len(part)))
                if hides(next((end for end in ends if not hides(end)), "") + rest):
                    return vaultlib.MASK
                part = vaultlib.MASK
            rest = part + rest
        return vaultlib.MASK if hides(rest) else rest

    return "\n".join(map(line, text.split("\n")))


def problem_text(problem: str | None) -> str:
    """Render a problem as one line. It can repeat a value or a name of the person."""
    text = vaultlib.one_line(problem)
    if not hides(text):
        return text
    place = text.partition(": ")[0]
    return vaultlib.MASK if hides(place) or place == text else f"{place}: {vaultlib.MASK}"


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def item_fields(metadata: dict[str, Any]) -> dict[str, Any]:
    """Return the fields of a work item that have a value, the known ones in their order.

    Obsidian leaves the name of an optional property when a person clears it. YAML reads
    a time as an object, so a known field becomes text again.
    """
    known = {name: normalize_yaml_scalars(metadata[name]) for name in ITEM_FIELDS
             if name in metadata
             and (name in REQUIRED_ITEM_FIELDS or not _is_empty(metadata[name]))}
    for name in ("created", "updated", "completed"):
        if isinstance(known.get(name), str):
            known[name] = re.sub(r"\+00:00$", "Z", known[name])
    return known | {name: value for name, value in metadata.items() if name not in ITEM_FIELDS}


def _address_problem(address: str) -> str:
    """Say why an address must not be in a record, or "". It never repeats the address."""
    try:
        parts = urlsplit(address)
        is_address = bool(parts.scheme == "https" and parts.hostname)
    except ValueError:
        is_address = False
    if not is_address or not address.isprintable() or " " in address:
        return "must be one https address"
    return _access_problem(address)


def _access_problem(text: str) -> str:
    """Say why an address in a text can give access, or "".

    This looks at the name of each field, because a short token looks like every other
    word. It also counts what the screen finds only because an address is not divided. So
    it is a suspicion, and it stops only its own item. `require_clean` finds a clear secret.
    """
    if _USER_RE.search(text):
        return "the address must have no user name and no password"
    for run in _RUN_RE.findall(text):
        # An address inside a field is often written as `%3Ftoken%3Dabc`. Markdown has `a\_b`.
        for name in map(_field_name, _FIELD_RE.findall(run) + _FIELD_RE.findall(
                unquote(run.replace("\\", "")))):
            if _ACCESS_RE.search(name) and not _NUMBER_KEY_RE.fullmatch(name):
                return "the address must not hold a token, a key, or a password"
    text = _without_projects(text)
    if vaultlib.screen(text) and not vaultlib.screen(_apart(text)):
        return "it looks like an address with a token, a key, or a password"
    return ""


def normal_address(address: str) -> str:
    """Return a tracker address in the form that decides if two are the same."""
    try:
        parts = urlsplit(address.strip())
    except ValueError:
        return address
    host = parts.netloc.lower().removesuffix(":443")  # The port of every https address.
    return parts._replace(netloc=host, path=parts.path.rstrip("/")).geturl()


def tracker_of(data: str | bytes) -> str:
    """Return the tracker address of a work item in its normal form, or ""."""
    tracker = (read(data)[0] or {}).get("tracker")
    return normal_address(tracker) if isinstance(tracker, str) else ""


def _item_problems(name: str, data: str | bytes, root: Path, config: Any) -> list[str]:
    """Return each problem of a work item. `config` is registry.VaultConfig, or None."""
    check = _load(root, ITEM_SCHEMA_PATH, "work item", _item_check)
    if kind(name) != "record":
        return [f"a work item must be directly in {ITEM_FOLDER}/"]
    metadata, _body, problem = read(data)
    if metadata is None:
        return [problem_text(problem)]
    try:
        fields = normalize_yaml_scalars(item_fields(metadata))
    except RecursionError:
        return ["frontmatter: a value contains itself"]
    found = [f"{twice}: this field is there more than one time" for twice in _twice(data)]
    found += map(_violation, check.iter_errors(fields))
    file_id = name.partition("/")[2].removesuffix(".md")
    if isinstance(fields.get("id"), str) and fields["id"] != file_id:
        found.append(f"id: must match the name of the file '{file_id}'")
    if "completed" in fields and fields.get("status") != "done":
        found.append("completed: only an item with the status done has this field")
    addresses = {"tracker": fields.get("tracker")}
    if isinstance(fields.get("links"), list):
        addresses |= {f"links.{number}": link for number, link in enumerate(fields["links"])
                      if isinstance(link, str) and link.startswith("https://")}
    wrong = [f"{place}: {reason}" for place, address in addresses.items()
             if isinstance(address, str) and (reason := _address_problem(address))]
    found += wrong
    if not wrong:
        # Each other text can hold an address too, also one that YAML writes with an escape.
        text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
        lines = [(f"line {number}", line) for number, line in enumerate(text.split("\n"), start=1)]
        found += [f"{place}: {reason}" for place, line in [*lines, ("frontmatter", str(metadata))]
                  if (reason := _access_problem(line))][:1]
        if vaultlib.screen(_without_projects(str(metadata))) and not vaultlib.screen(
                _without_projects(text)):
            found.append("frontmatter: a value with an escape holds a secret or personal data")
    if config is not None:
        if config.kind == "work" and "updated_by" not in fields:
            found.append("updated_by: a work vault requires this field")
        if config.tracker == "required" and "tracker" not in fields:
            found.append("tracker: this vault requires an address")
    return list(map(problem_text, found))


def problems(
    name: str, data: str | bytes, root: Path = SCRIPT_DIR.parent, config: Any = None
) -> list[str]:
    """Return each problem of a record: the field and the rule, without the name.

    `config` is registry.VaultConfig. A work item has rules that depend on the vault.
    """
    if is_item(name):
        return _item_problems(name, data, root, config)
    checks = _load(root, HANDOFF_SCHEMA_PATH, "handoff", _checks)
    parts = name.split("/")
    expected, field = HANDOFF_FOLDERS.get(parts[0], ("", ""))
    if kind(name) != "record":
        if not expected:
            return ["a handoff must be in projects/ or bots/"]
        return [f"a handoff must be directly in {parts[0]}/<{field}>/"]
    metadata, _body, problem = read(data)
    if metadata is None:
        return [problem_text(problem)]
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
        found.append(_violation(violation))
    owner = metadata.get(field)
    if isinstance(owner, str) and owner != parts[1]:
        found.append(f"{field}: must match the folder '{parts[1]}' (found '{owner}')")
    # A handoff can hold text that a terminal obeys.
    return list(map(problem_text, found))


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


def require_clean(name: str, data: str | bytes, shown: str = "") -> None:
    """Refuse a record with a secret or personal data, in any field or in the body.

    A work item has no exception. Its place decides, and also what it says that it is. So
    `name` is the real name, and `shown` is the name for the message.
    """
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    metadata = read(text)[0] or {}
    is_work_item = is_item(name) or metadata.get("type") == "work-item"
    if not is_work_item:
        vaultlib.require_clean(text, shown or name, allowed_patterns(metadata))
        return
    text = _without_projects(text)
    if vaultlib.screen(text):  # In doubt, it is only a problem of this item.
        vaultlib.require_clean(_apart(text), shown or name)



def _line(name: str, value: Any) -> str:
    plain = name in PLAIN_FIELDS and isinstance(value, str) and _PLAIN_RE.fullmatch(value)
    return f"{name}: {value if plain else vaultlib.json_text(value)}"


def render(fields: dict[str, Any], body: str) -> str:
    lines = _item_lines(fields) if fields["type"] == "work-item" else "\n".join(
        _line(name, value) for name, value in fields.items())
    return f"---\n{lines}\n---\n{text_below(fields['title'], body)}"


def text_below(title: str, body: str) -> str:
    """Return the text of a record below its frontmatter."""
    return f"\n# {title}\n\n{body}" if body else f"\n# {title}\n"


def _item_lines(metadata: dict[str, Any]) -> str:
    """Render the fields of a work item. A field of the person can have any YAML value."""
    return "\n".join(
        _line(name, value) if name in ITEM_FIELDS else yaml.safe_dump(
            {name: value}, allow_unicode=True, sort_keys=False, width=float("inf")).rstrip("\n")
        for name, value in item_fields(metadata).items())


def _end_of(value: yaml.Node) -> int:
    """Return where a value ends. YAML counts the comments after a list to the list."""
    leaf = value
    while isinstance(leaf, yaml.CollectionNode) and not leaf.flow_style and leaf.value:
        leaf = leaf.value[-1] if isinstance(leaf, yaml.SequenceNode) else leaf.value[-1][1]
        if not value.start_mark.index <= leaf.start_mark.index <= value.end_mark.index:
            return value.end_mark.index  # It is the name of a value in another place.
    return leaf.end_mark.index


def _changed_block(block: str, old: dict[str, Any], wanted: dict[str, Any]) -> str:
    """Change only the known fields that are different. All other text stays as it is.

    YAML says where each field begins and ends. The caller reads the result again, because
    a person can write a field in a form that this does not know.
    """
    line_end = "\r\n" if "\r\n" in block else "\n"
    node = yaml.compose(block, yaml.SafeLoader)
    present, places = {key.value for key, _value in node.value}, []
    for key, value in node.value:
        name, start, end = key.value, key.start_mark.index, _end_of(value)
        if name not in ITEM_FIELDS or name in wanted and old.get(name) == wanted[name]:
            continue
        end = start + len(re.sub(r"(?:\r?\n[ \t]*)+\Z", "", block[start:end]))
        if name not in wanted:
            end = re.compile(r"[^\n]*\n?").match(block, end).end()
        places.append((start, end, _line(name, wanted[name]) if name in wanted else ""))
    for start, end, text in sorted(places, reverse=True):
        block = block[:start] + text + block[end:]
    new = [_line(name, wanted[name]) for name in ITEM_FIELDS if name in wanted and name not in present]
    return line_end.join([*([block.removesuffix(line_end)] if block.strip() else []), *new])


def problem_of_change(data: str | bytes) -> str:
    """Say why the frontmatter of a work item cannot be changed, or ""."""
    metadata, _body, problem = read(data)
    if metadata is None:
        return problem_text(problem or "it cannot be read")
    try:
        bool(metadata == read(data)[0])  # Each later comparison would stop here too.
    except RecursionError:
        return "a value contains itself, or is nested too deep"
    return "a field is there more than one time" if _twice(data) else ""


def change_item(text: str, updates: dict[str, Any]) -> str:
    """Set fields of a work item. An empty value removes an optional field.

    Obsidian can write the frontmatter again in another style. So this compares values and
    not lines. The other fields, the comments, and the body keep each byte. A frontmatter
    in a form that cannot be changed in its place is written again in one form.
    """
    mark = "\ufeff" if text.startswith("\ufeff") else ""
    text = text.removeprefix("\ufeff")
    problem = problem_of_change(text)
    if problem:
        raise vaultlib.ToolError(f"cannot change this work item: {problem}")
    try:
        return mark + _changed_text(text, updates)
    except (RecursionError, TypeError, ValueError, yaml.YAMLError):
        raise vaultlib.ToolError(
            "cannot change this work item: a value has a form that cannot be written again") from None


def _changed_text(text: str, updates: dict[str, Any]) -> str:
    metadata, body, _problem = vaultlib.parse_frontmatter(text)
    wanted = item_fields(metadata | updates)
    whole = vaultlib.FRONTMATTER_RE.match(text)
    start, end = whole.span(1)
    try:
        new = text[:start] + _changed_block(whole[1], item_fields(metadata), wanted) + whole[0][end:]
        if item_fields(vaultlib.parse_frontmatter(new)[0] or {}) == wanted:
            return new + body
    except (yaml.YAMLError, ValueError, AttributeError, TypeError, RecursionError):
        pass
    block = whole[0]
    head = f"---\n{_item_lines(wanted)}\n---\n"
    if item_fields(vaultlib.parse_frontmatter(head)[0] or {}) != wanted:
        raise vaultlib.ToolError("cannot change this work item: a value would not stay the same")
    if not block.endswith("\n"):
        head = head.removesuffix("\n")
    return (head.replace("\n", "\r\n") if "\r\n" in block else head) + body


def new_item_id(title: str, moment: datetime, is_taken: Callable[[str], bool]) -> str:
    """Return an id for a new work item. It is also the name of the file."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower())[:ITEM_SLUG_LENGTH].strip("-") or "item"
    while True:
        name = f"{moment:%Y%m%dT%H%M%SZ}-{slug}-{secrets.token_hex(4)}"
        if not is_taken(name):
            return name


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
