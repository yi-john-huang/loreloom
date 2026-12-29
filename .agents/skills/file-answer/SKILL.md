---
name: file-answer
description: Save a good answer from the current conversation as a Loreloom synthesis page in Wiki/synthesis/, link it from related pages, then build index.md and add a log entry. Use after the query skill when the owner says file it, save this answer, or keep this. Applies the same auto-accept rule as ingest.
---

# File answer

Turn the answer that the owner wants to keep into one synthesis page.

## Steps

1. Read `CLAUDE.md`. Read the sdd-mcp `output-clarity-ladder` skill (`~/.claude/skills/output-clarity-ladder/SKILL.md`; source: https://github.com/yi-john-huang/sdd-mcp/blob/master/skills/output-clarity-ladder/SKILL.md) before you write prose. For Traditional Chinese prose, also read its `references/zh-TW.md`.
2. Identify the answer to file. Use the most recent answer unless the owner names another one. Keep its claims and citations. Do not add new claims.
3. Search for a page that answers the same question. Do not read the whole index.

   ```sh
   uv run --locked python scripts/loreloom.py recall search "<key terms>" --type wiki
   ```

   Update that page when one exists and it does not have `status: evergreen` or a person in `reviewed_by` (`owner`, or a reviewer of a work vault). For such a page, write the proposed change to `Wiki/_review/` instead. Create a new page only when no page exists.
4. Write `Wiki/synthesis/<Title>.md`. Use a short title that names the question or topic. Use this shape:

   ```markdown
   ---
   title: <Title>
   summary: <one sentence>
   type: synthesis
   status: draft
   confidence: high|medium|low
   sources:
     - "[[Wiki/concepts/<page used>]]"
     - "[[Sources/<source used>]]"
   updated: YYYY-MM-DD
   agent: <your agent name>
   ---

   # <Title>

   ## Question

   ## Answer

   ## Limits

   ## Sources
   ```

   - `summary` is one sentence of at most 200 characters that says what the page answers.
   - `sources` lists every Wiki page and Source that the answer cites. A synthesis page with no sources stays a draft.
   - `confidence` is no higher than the lowest confidence among the pages that the answer relies on.
   - Rewrite the answer so that it follows the `output-clarity-ladder` skill. Keep every number, condition, and uncertainty.
   - Remove any statement that was marked "not from the vault", or keep it under `## Limits` with that label.
5. Run the gate and set the status from the result:

   ```sh
   uv run --locked python scripts/ingest_gate.py "Wiki/synthesis/<Title>.md"
   ```

   - `accept`: set `status: reviewed` and `reviewed_by: agent`.
   - `review`: keep `status: draft` and add a `Needs review:` line to the log entry.
   - Never set `status: evergreen`, and never write the name of a person in `reviewed_by`.
6. Link the new page. Add one line under a `## Related` section on up to three of the most related Wiki pages. Skip a page that only a person changes, and report the skipped link to the owner.
7. Build the index with `uv run --locked python scripts/loreloom.py index build`. Never change it by hand. When the command says that somebody wrote the index, leave the file as it is, and tell the owner.
8. Add one log entry. The command writes the heading, the file of the month, and its link. It reads the text from the lines before `ENTRY`:

   ```sh
   uv run --locked python scripts/loreloom.py log append --action query --subject "<Title>" --body - <<'ENTRY'
   - Filed: [[Wiki/synthesis/<Title>]] with status reviewed.
   - Linked from: [[Wiki/concepts/<page>]]
   ENTRY
   ```

9. Run `uv run --locked python scripts/validate_vault.py --mode daily`. Fix every error. Report every warning.

## Output

Report the page path, its status, the pages that now link to it, each `Needs review:` item, and the validator result. Do not commit or push unless the owner asks.
