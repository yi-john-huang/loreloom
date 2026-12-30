# Frontmatter schemas

Loreloom has four frontmatter contracts:

- **Lightweight Wiki pages** under `Wiki/sources/`, `Wiki/entities/`, `Wiki/concepts/`, `Wiki/synthesis/`, and `Wiki/_review/` use six required fields. Both validator modes check them. The contract is in [`schemas/wiki-page.schema.json`](../schemas/wiki-page.schema.json).
- **Handoffs** under `Handoffs/projects/` and `Handoffs/bots/` record the state of one coding session or one bot run. The contract is in [`schemas/handoff.schema.json`](../schemas/handoff.schema.json).
- **Work items** under `Handoffs/work-items/` record the status of one piece of work. The contract is in [`schemas/work-item.schema.json`](../schemas/work-item.schema.json).
- **Lifecycle notes** everywhere else use the full contract in [`schemas/frontmatter.schema.json`](../schemas/frontmatter.schema.json). Strict mode checks all of it. Daily mode checks only that `type`, `title`, and `status` exist, that `type` matches the folder, and that `created` and `updated` are dates when present. Daily mode accepts any Markdown file in `Sources/`, with or without frontmatter.

## Lightweight Wiki pages

```yaml
---
title: Page title
summary: One sentence that says what the page holds.
type: source|entity|concept|synthesis
status: draft|reviewed|evergreen
confidence: high|medium|low
sources:
  - "[[Sources/Raw file name]]"
updated: YYYY-MM-DD
---
```

| Field | Required | Meaning |
|---|---:|---|
| `title` | yes | Display name. Strict mode requires it to match the file name |
| `type` | yes | `source`, `entity`, `concept`, or `synthesis`; it must match the section folder. A page in `Wiki/_review/` may use any of the four |
| `status` | yes | `draft`, `reviewed`, or `evergreen`. New pages start as `draft`. The auto-accept rule may set `reviewed`. Only the owner sets `evergreen` |
| `confidence` | yes | `high`: the source states the claim and the vault holds the source text. `medium`: the source is a paraphrase, an excerpt, or a reference only. `low`: the claim is an inference |
| `sources` | yes | List of wikilinks or absolute HTTP(S) URLs. It may be empty only on a `draft` page |
| `updated` | yes | Date of the last material edit, `YYYY-MM-DD` |
| `summary` | no | One sentence of 1 to 200 characters that says what the page holds. The index and the search show it. A page without it gives a warning |
| `reviewed_by` | no | `agent` when the auto-accept rule set `reviewed`. Else the person who reviewed the page: `owner` in a personal vault, or a name in `reviewers` of `pyproject.toml` in a work vault. Agents never edit a page of a person. In a work vault, `evergreen` needs such a name |
| `contradicts` | no | List of pages or sources that this page conflicts with. A non-empty list sends the page to review |
| `migrated_from` | no | Path of the Knowledge note that the migration script copied |
| `product` | no | A product in `[tool.loreloom.products]` of `pyproject.toml`. An unknown name gives a warning |
| `component` | no | A component of the product. An unknown name gives a warning |
| `stage` | no | `plan`, `requirements`, `design`, `build`, `test`, `release`, or `operate` |

Other fields such as `tags`, `aliases`, `created`, and `agent` are allowed.

Rules that both modes enforce:

- a page in `Wiki/_review/` keeps `status: draft`;
- a `reviewed` or `evergreen` page has at least one source;
- every `sources` entry is a wikilink or an HTTP(S) URL, and every wikilink resolves.

Rules that only strict mode adds:

- `title` matches the file name;
- a wikilink source points to `Sources/`, `Daily/`, or `Assets/`; a synthesis page may also cite `Wiki/` pages;
- a `reviewed` or `evergreen` page cites only owner-reviewed Sources.

The auto-accept rule is in [`CLAUDE.md`](../CLAUDE.md). `scripts/ingest_gate.py` applies it.

## Handoffs

A handoff has `kind: session` or `kind: run`. The handoff tool writes the frontmatter. [`Templates/Handoff session.md`](../Templates/Handoff%20session.md) and [`Templates/Handoff run.md`](../Templates/Handoff%20run.md) show each kind, and [`examples/handoffs/`](../examples/handoffs/) holds one invented example of each.

| Field | Kind | Meaning |
|---|---|---|
| `type` | both | `handoff` |
| `kind` | both | `session` for a coding session, `run` for a bot run |
| `title` | both | Display name |
| `agent` | both | The agent or the bot that wrote the handoff |
| `status` | both | `open`, then `picked-up`, then `closed` |
| `created` | both | UTC time, for example `2026-12-27T09:00:00Z` |
| `updated` | both | UTC time of the last status change |
| `project` | session | Project name; it matches the folder |
| `repository` | session | Repository name without the address. In a work vault, the full name, such as `git.example.com/team/repository` |
| `product` | session, optional | Product of the calling folder. A handoff without it gets the product of its repository in a search |
| `component` | session, optional | Component of the calling folder |
| `work_item` | session, optional | Path of the work item that this session is about |
| `person` | session, optional | Label of the person who directed the session. The tool writes it in a work vault |
| `branch` | session | Git branch, or `detached` |
| `commit` | session | Commit that was checked out, 7 to 40 hex characters |
| `dirty` | session | `true` when the working tree had uncommitted changes |
| `bot` | run | Bot name; it matches the folder |
| `run_id` | run | Name of the run, unique for the bot |
| `routine` | run | The routine that the bot runs |
| `vault_commit` | run | `master` commit that the run started from |
| `picked_up_by` | both, optional | The agent or the run that continued the work |
| `allowed_patterns` | both, optional | Personal-data categories that the writer allowed: `email`, `phone` |
| `promoted` | both, optional | Wiki pages that took over lasting facts |

A field of the other kind is an error. Quote names and commits, because YAML reads an unquoted `0123456` as a number.

## Work items

A work item is one small record of work: what must be done, its status, and its result. Its file is `Handoffs/work-items/<id>.md` on the handoffs branch, never on `master`. The contract is in [`schemas/work-item.schema.json`](../schemas/work-item.schema.json). [`examples/work-items/`](../examples/work-items/) holds one invented example of each status.

| Field | Needed | Meaning |
|---|---|---|
| `type` | always | `work-item` |
| `id` | always | The name of the file without `.md` |
| `title` | always | Display name |
| `status` | always | `to-do`, `in-progress`, `blocked`, or `done` |
| `product` | always | The product that the work is for |
| `component` | optional | Component of the product |
| `assignee` | optional | The person who does the work |
| `created` | always | UTC time, for example `2026-01-05T09:00:00Z` |
| `updated` | always | UTC time of the last change |
| `updated_by` | in a work vault | Label of the person whose computer made the last change |
| `completed` | with `done` only | UTC time when the work was done |
| `tracker` | when the vault requires it | One `https` address in the tracker, without a user name, a password, or a token |
| `summary` | optional | One sentence of at most 200 characters |
| `blocked_by` | with `blocked` | What the work waits for |
| `result` | with `done` | What is true now, in at most 200 characters |
| `links` | optional | A list of `https` addresses, or files under `Handoffs/` and `Wiki/`, as a path or a wikilink |

- An optional field without a value counts as missing, because Obsidian keeps the name of a property that you clear.
- You can add your own fields, such as `tags` or `due`. The tools keep them.
- A secret, an e-mail address, or a phone number is refused in every field and in the text. A work item has no `allowed_patterns`.
- An address in any text must have no field that can give access, such as `?token=`, `?key=`, or `;jsessionid=`. The name of the field decides, because a short token looks like every other word. Names of projects and issues are accepted, such as `projectKey`, `spaceKey`, and `issueKey`.
- When only the form of an address looks like a secret, only this item waits. An address without a `/` after the host and with an `@` later is the most usual one, such as `https://tracker.example.com?owner=@mei` or `請看https://tracker.example.com找@mei`. Put a `/` or a space after the host. A label directly before an address is another one, such as `[key=SHOP](https://tracker.example.com/1)`. Put a space before the address.
- This check knows common forms only. It does not find a short token in an address without `https://`, in an address with a space in it, or in a field that is not on its list, such as `pw`. It also does not find a password that has a `/` in it, or a token directly after a letter or a digit. So read a text before you share it.
- `tracker = "required"` under `[tool.loreloom.work_items]` makes the tracker address necessary.
- A product or a component that the settings do not have gives a warning.

The rest of this document describes lifecycle notes. Strict mode enforces it.

## Common fields

| Field | Required | Meaning |
|---|---:|---|
| `type` | yes | Note kind: `inbox`, `source`, `concept`, `wiki`, `moc`, `project`, `area`, or `daily` |
| `title` | yes | Human-readable canonical title |
| `status` | yes | Controlled lifecycle value |
| `created` | yes | Creation date, `YYYY-MM-DD` |
| `updated` | yes | Last material edit, `YYYY-MM-DD` |
| `tags` | yes | List of lowercase topic facets |
| `aliases` | yes | Alternate names, possibly empty |
| `agent` | no | Agent responsible for a material generated change |

Unknown fields are permitted for local extension, but templates and agents should use established fields when possible.

## Type-specific fields

### Inbox

- `captured_from`: `manual`, `web`, `email`, `meeting`, `chat`, `file`, or `other`

### Source

- `source_type`: semantic evidence type: `article`, `book`, `documentation`, `paper`, `video`, `podcast`, `meeting`, `personal-observation`, `dataset`, or `other`
- `capture_method`: intake route: `asset`, `url-reference`, `web-clipper`, `manual-entry`, `file-extraction`, `ocr`, `transcription`, `import`, or `mixed`
- `capture_mode`: representation relationship: `preserved-original`, `verbatim-excerpt`, `extracted`, `transcribed`, `paraphrased`, `firsthand-observation`, `reference-only`, `unknown`, or `mixed`
- `source_url`: absolute HTTP(S) URL with a hostname, or empty string for Asset/Inbox-backed evidence; recorded only and never fetched
- `inbox_source`: optional existing `[[Inbox/...]]` provenance link
- `author`: string or list of names
- `published`: `YYYY-MM-DD` or null when unknown
- `captured`: `YYYY-MM-DD`
- `review_status`: `needs-review` or `reviewed`
- `reviewed`: `YYYY-MM-DD` after owner review, otherwise null
- `assets`: list of local asset objects; each object requires `path`, `media_type`, `role`, `sha256`, and `extraction_status`

Asset objects use vault-relative paths such as `Assets/report.pdf`. `media_type` describes the file representation, not the semantic evidence type. `role` is `primary`, `supporting`, or `derived`; `sha256` is a required lowercase hexadecimal digest of the referenced file; and `extraction_status` is `not-requested`, `extracted`, `partial`, or `unavailable`. Every Source needs at least one valid non-empty HTTP(S) URL, verified Asset binding, or existing Inbox provenance link.

The three axes are independent:

```text
source_type = what the evidence is
capture_method = how it entered the vault
capture_mode = how the captured representation relates to the original evidence
```

For example:

```yaml
source_type: paper
capture_method: asset
capture_mode: preserved-original
```

```yaml
source_type: paper
capture_method: manual-entry
capture_mode: unknown
```

```yaml
source_type: paper
capture_method: manual-entry
capture_mode: paraphrased
```

```yaml
source_type: video
capture_method: transcription
capture_mode: transcribed
```

Classify conservatively because the risks are asymmetric: a false low-fidelity label can be reviewed and upgraded by the owner, while a false high-fidelity label can launder a summary into apparent evidence. Manual entry therefore defaults to `unknown`; writing style, quotation marks, file extension, tool name, a hash, and owner confidence do not prove semantic fidelity.

Cross-field validation checks only mechanically observable facts:

- `asset` requires a declared Asset; `preserved-original` requires a primary Asset whose current hash is validated.
- `url-reference` and `reference-only` require a valid HTTP(S) `source_url`.
- `file-extraction`, `ocr`, and `extracted` require an Asset with `extraction_status: extracted` or `partial` and a populated `Extracted or transcribed material` boundary.
- `transcription` and `transcribed` require audio/video Asset provenance, or a valid URL with `source_type: video` or `podcast`, plus the extraction/transcription boundary. Quoted transcript passages require timestamps.
- `verbatim-excerpt` requires a Key-passages list item ending in `— page <value>`, `— timestamp <value>`, `— frame <value>`, `— line <value>`, `— section <value>`, or `— region <value>`.
- `firsthand-observation` requires `source_type: personal-observation`.
- `paraphrased` requires a populated `Paraphrased material` boundary and forbids quoted Key-passages evidence.
- `mixed` requires at least two populated concrete categories in `## Capture boundary`.
- `web-clipper`, `manual-entry`, `import`, and `unknown` make no stronger mechanically provable claim. Existing Asset, URL, or Inbox provenance remains mandatory.

Every Source uses this exact body contract:

```markdown
## Capture boundary

- Capture method:
- Capture mode:
- Original evidence preserved:
- Verbatim material:
- Extracted or transcribed material:
- Paraphrased material:
- Unknown or unavailable evidence:
```

The validator ignores fenced code and treats blank values, `None`, `N/A`, HTML comments, template tokens, and angle-bracket placeholders as empty. It validates structure, provenance, hashes, locators, and internal consistency; it cannot prove that prose is semantically faithful.

#### Manual migration

Inventory legacy Sources by running `uv run --locked python scripts/validate_vault.py --mode strict`; missing-field diagnostics name both fields and state that no value was inferred. For each Source, inspect the original evidence, add `capture_method` and `capture_mode`, update `updated`, and complete the Capture Boundary. For a reviewed Source, append a dated Amendment recording the classification and its evidence basis. Use `capture_mode: unknown` when fidelity cannot be established. If the intake method itself is ambiguous, the owner must classify it rather than accepting an invented value. Agents must not bulk-rewrite legacy personal Sources, and there is intentionally no automatic migration script.

Body references to bound Assets may use Obsidian embeds or links. For filenames containing spaces, use `![[Assets/report file.pdf]]`, `[[Assets/report file.pdf]]`, `[report](<Assets/report file.pdf>)`, or percent-encoded destinations such as `[report](Assets/report%20file.pdf)`; raw unbracketed spaces and Markdown link titles are unsupported.

Source state is intentionally gated: `status: processing` requires `review_status: needs-review` and `reviewed: null`; `status: captured` requires `review_status: reviewed` and a non-null review date. The owner performs this transition directly by default; an exact signed `source_review` is an advanced trusted-UI/multi-agent alternative. Agents never attest review. Revalidate current Asset bytes immediately afterward and before distillation. The legacy `processed` field is invalid.

### Concept

- `confidence`: `low`, `medium`, or `high`
- `reviewed`: `YYYY-MM-DD` or null
- `sources`: non-empty list of Source/Daily wikilinks or allowed evidence markers

Only a human may set `status: evergreen` and a non-null `reviewed` date.

When a draft or evergreen Concept cites a Source whose `capture_mode` is `unknown`, `paraphrased`, or `reference-only`, retain a non-empty `## Evidence limitations` section. The validator warns without failing when it is absent and emits a stronger warning when an evergreen Concept relies exclusively on those modes. A Daily citation or a stronger Source suppresses only the exclusive-evidence warning. Human-only evergreen promotion plus review of the retained section is the acceptance mechanism; there is no separate acceptance field.

### Wiki (legacy generated pages)

These fields apply to `type: wiki` pages that sit directly under `Wiki/`, outside the five lightweight sections.

- `generated`: must be `true`
- `generated_at`: `YYYY-MM-DD`
- `generator`: agent or workflow name
- `inputs`: non-empty list of Knowledge wikilinks
- `review_status`: `unreviewed`, `reviewed`, or `needs-review`

### MOC

- `scope`: short description of the navigation boundary
- `curation`: `human`, `assisted`, or `generated`

### Project

- `outcome`: a testable desired result
- `started`: `YYYY-MM-DD`
- `due`: `YYYY-MM-DD` or null
- `area`: Area wikilink or null

### Area

- `review_cycle`: `weekly`, `monthly`, `quarterly`, `yearly`, or `ad-hoc`
- `owner`: person or role responsible

### Daily

- `date`: must match the note's `YYYY-MM-DD` filename

## Empty values

Use `null` for an unknown date or link and `[]` for an empty list. Use `""` only where the schema explicitly permits an empty string, such as `source_url` for an offline source.

## Template tokens

Files under `Templates/` use `{{date}}`, `{{title}}`, and similar readable placeholders. The validator intentionally excludes templates because placeholder values are not valid instances of the schema.
