# Strict mode

Strict mode is optional. Use it only when the owner asks for it or has set `validation_mode = "strict"` under `[tool.loreloom]` in `pyproject.toml`. The rules below apply then, together with every rule in [`AGENTS.md`](../AGENTS.md). The safety rules there always win.

## Delegation

Use `$orchestrate-vault-work` only when the owner explicitly requests parallel or custom-agent execution, or explicitly accepts advanced delegation after the root explains the concrete benefit. When advanced delegation is enabled:

- keep every custom subagent read-only with exact, disjoint paths and a required return format;
- verify that no live permission override broadens child access;
- spawn no more than three subagents concurrently and prohibit recursive delegation;
- keep the root as the only writer and apply accepted proposals serially;
- reconcile factual disagreements against Sources; agent agreement is not evidence;
- never create, modify, or replace a gated approval receipt; only the owner or trusted approval UI may create one after reviewing the exact final diff.

If a requested custom role is unavailable, do not substitute another model or role silently. The root may continue sequentially for extraction and proposal work after disclosing reduced specialist coverage. Material synthesis or independent review without the requested specialist requires direct owner review and an explicit incomplete-specialist-coverage report.

## Skills

Strict-mode skills (optional; use when the owner asks for strict mode or names the skill):

- `$capture-vault-source` for exact existing Assets, URLs, or Inbox provenance into editable Source intake notes;
- `$triage-vault-inbox` for unprocessed Inbox captures;
- `$distill-vault-sources` for cited Concept drafts;
- `$connect-vault-notes` for bounded cross-topic linking;
- `$regenerate-vault-wiki` for generated synthesis;
- `$audit-vault-health` for read-only health reviews;
- `$orchestrate-vault-work` only for owner-approved advanced multi-agent coordination.

## Authority by directory

- `Sources/`: **Strict mode:** Sources are provenance-bound evidence records. New Sources require explicit `source_type`, `capture_method`, and `capture_mode`; use `unknown` when fidelity is not established. Agents may update an existing processing Source only when the user identifies the exact file and action. Reviewed Sources are append-only: agents may add an exact owner-authorized dated Amendment but never rewrite or fidelity-upgrade them. Rename or delete any Source only with exact approval.
- `Knowledge/`: **Strict mode:** canonical durable knowledge. Agents may create or update `status: draft` notes with citations. Only a human may approve `status: evergreen`.
- `Wiki/` pages with `type: wiki` (**strict mode**): generated synthesis. Agents may create and regenerate pages when `generated: true`; preserve any section between `<!-- human:start -->` and `<!-- human:end -->`.

## After making changes

- **strict mode:** for an owner-approved multi-agent mutation, record the immutable base commit and run `uv run python -I scripts/validate_change.py --check-clean --base <40-character-commit> --snapshot-file <absolute-temp-path>` with one exact `--allow` per authorized output path;
- **strict mode:** after a multi-agent mutation, run every final with `uv run python -I scripts/validate_change.py --target-root <candidate-vault-root> --base <40-character-commit> --snapshot-file <same-path>` from a separate clean detached worktree at the immutable base, with one exact `--allow` per changed path;
- **strict mode:** an owner may review a processing Source directly; the advanced agent-assisted/trusted-UI route requires matching exact `--allow PATH` and signed `--allow-source-review PATH`. Revalidate bound Assets immediately after either route and before distillation;
- **strict mode:** request a read-only `vault-reviewer` pass for material multi-agent changes when that role is available; otherwise require direct owner review and report incomplete specialist coverage;
