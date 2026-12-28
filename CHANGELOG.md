# Changelog

All notable framework changes will be documented here.

The format is based on Keep a Changelog, and the project follows semantic versioning once the first release is tagged.

## [Unreleased]

### Added

- Lifecycle-based vault structure for a multi-topic knowledge base.
- Human/agent authority model and prompt-injection boundaries.
- Note templates and machine-readable frontmatter schema.
- Starter Codex prompts and repeatable agent workflows.
- Example notes demonstrating cross-topic links.
- Local and GitHub Actions validation.
- Project-scoped Sol, Terra, and Luna specialist agents with bounded orchestration.
- Repository skills for capture triage, source distillation, cross-topic linking, Wiki regeneration, vault auditing, and multi-agent routing.
- Multi-agent model, safety, and single-writer guidance.
- Diff-aware, snapshot-bound mutation guardrails, protected human-approval receipts, and adversarial validator tests.
- Optional, default-OFF Jev advisory helper (`scripts/jev_advisory.py`) for Inbox triage and draft Concept claim support, with local schema-validated sidecars under the gitignored `.loreloom/jev/`. Advisories never change notes, review state, or approvals.

- Lightweight agent-first flow as the default: root `CLAUDE.md`, `index.md`, `log.md`, and `Wiki/sources`, `entities`, `concepts`, `synthesis`, and `_review` sections with six-field page frontmatter (`schemas/wiki-page.schema.json`, `Templates/Wiki page.md`).
- `ingest`, `query`, `file-answer`, and `lint` skills, plus the read-only helpers `scripts/ingest_gate.py` (auto-accept rule) and `scripts/lint_wiki.py` (Wiki health report).
- `scripts/migrate_knowledge_to_wiki.py` (dry run by default, `--apply` to write) and `docs/migration-lightweight.md` for gradual migration of `Knowledge/` notes.
- A pointer to the sdd-mcp [`output-clarity-ladder` skill](https://github.com/yi-john-huang/sdd-mcp/blob/master/skills/output-clarity-ladder/SKILL.md) (installed with `npx -y sdd-mcp-server@latest setup-global`) as the writing style for Wiki prose, with its `references/zh-TW.md` for Traditional Chinese. The repository keeps no copy of the skill. Also a "Scope of use" section in `README.md` and `CLAUDE.md`.
- `scripts/check_local.sh` runs every check of the removed CI before a push: `uv sync --locked --dev`, the doctor, daily and strict validation, the Wiki lint report, and the full test suite. Strict validation is a gate. `--portability` repeats the doctor, both validation modes, and the portable test modules on Python 3.11 and 3.13. In the framework repository the doctor runs in a temporary copy of the working tree without `origin`; the script never changes Git remotes.
- Optional `scripts/install-hooks.sh` installs a pre-push hook that runs `scripts/check_local.sh`. Nothing installs it automatically; `--force` replaces a hook that it did not write.
- `scripts/loreloom.py recall`, a local ranked keyword search over Wiki pages and agent handoffs in Chinese, Japanese, and English. `recall search` has filters and `--json` output, `recall brief` lists open handoffs and recent pages of a project or a bot in at most 1,500 estimated tokens, and `recall bench` measures how often the expected page is in the top 5. Rare words and words in the title or summary count more, and only the two best pages of a daily series keep their full score, so one series cannot fill the top of the list. It needs no new dependency and no network. Its only file is a cache under the gitignored `.loreloom/`.
- `recall` skill, and `examples/recall-bench.yaml` with 25 mock benchmark questions.
- Handoffs between coding sessions and between bot runs, with `scripts/loreloom.py handoff`. They live on their own `handoffs` branch, checked out at `Handoffs/`, so `master` never holds one. The framework ships them off. A writer must be on a list, the tool screens each handoff for secrets and personal data, and it pushes only when `auto_push` is on and `origin` is the declared private repository. See `docs/HANDOFFS.md`.
- `handoff` and `pickup` skills for coding agents, and `docs/BOT_RUNS.md` for bots. A session pickup waits for the owner. A bot run continues the state of its last run and stays in its routine.
- `recall brief --owner` lists the open sessions of every project and flags each bot that missed a run. `scripts/lint_wiki.py` reports the same bots.
- The validator checks each handoff when the branch is checked out. Without the checkout, it accepts a Wiki link to a handoff.
- A gate in `scripts/check_local.sh` fails when `master` tracks a handoff, or when a vault with handoffs off holds their branch.
- `loreloom install` connects Claude Code and Codex on one computer to the vault. It links the `recall`, `handoff`, and `pickup` skills, writes a `loreloom` launcher that works from every folder, records the path of the vault, and adds one session hook to the settings of each agent. It keeps every file and hook that it did not make, and `--uninstall` removes only its own unchanged items. See `docs/HANDOFFS.md`.
- `scripts/session_hook.py` shows the brief of a listed repository when a session starts. In every other repository, and after an error, it prints nothing.
- `private_remote` accepts a repository on another Git host, such as `git.example.com/team/repository`, also with a port. HTTPS and SSH addresses of one repository count as the same repository.
- `loreloom sync` publishes what waits, takes newer handoffs, and names each file that is not shared. `--keep mine` and `--keep remote` resolve a handoff that has a conflict.
- `scripts/run_tests.py`, which runs the unit tests in the project environment from any Python 3.

### Changed

- The `ingest`, `query`, and `file-answer` skills start with a recall search. No skill reads the whole `index.md` or `log.md`, and a contract test fails when such an instruction returns.
- The `recall`, `handoff`, and `pickup` skills use the `loreloom` command, so they work in every repository of a connected computer.
- `scripts/validate_vault.py` does not scan `.spec/` for wikilinks, because specifications hold example links.
- `scripts/validate_vault.py` now has `--mode daily` (default: basic frontmatter, required fields, broken wikilinks) and `--mode strict` (every earlier check). Set the default with `[tool.loreloom] validation_mode` or `LORELOOM_VALIDATION_MODE`. Run `--mode strict` to get the earlier behavior.
- `scripts/doctor_vault.py` reports the configured validation mode with a recommendation, runs the validator in that mode, and warns when the lightweight layout is missing.
- The existing `*-vault-*` skills, `Knowledge/`, and generated `type: wiki` pages are now the optional strict mode. `AGENTS.md` points to `CLAUDE.md` for the default flow.
- CI validates the vault in both modes and added `pytest` to the locked dev dependencies.
- Replaced pip requirements with a locked uv project for local validation and CI.
- Renamed the default branch from `main` to `master`.
- Routed bounded source extraction and classification to Luna High while retaining Terra Max for knowledge distillation.

- A handoff command commits only text that a command wrote. It uses low-level Git commands with a private index, so a staged, unstaged, or untracked edit of a person stays where it is and stops nothing. The Git stash and `git rebase` are not used any more. **Before you update a vault with `auto_push`, commit the handoffs that an older version left uncommitted**; see `docs/HANDOFFS.md`.
- A conflict holds only the handoff that has it. All other handoffs are shared as before.
- A `git commit` that was open during a decision, or during the repair of a stopped command, cannot undo a newer version. The command moves the branch by an empty local commit, so Git refuses the open one.
- `sync` publishes the deletion of a handoff only when its file is gone too.
- Every write command says where the handoff is: `pushed to …`, `written on this computer`, `saved, not published`, or `not saved`. The exit statuses keep their meaning.
- `start-run` lists every handoff that no run has closed, records the list before it marks one, and gives the same list again after a stop, without a network, and in another worktree. `end-run` closes only handoffs that the run received.

  These present tests have a new result:

  | Test | New result | Reason |
  |---|---|---|
  | `setup` fetches without a declared remote (`SetupTests`) | It contacts only a declared remote | No contact without a check |
  | `setup` with a refused remote exits 0 | The checkout exists, and the exit status is 5 | The person sees that nothing is shared |
  | `start-run` with a refused remote lists the local handoff | `no prior state: the remote is refused` | The local state can be old |
  | A staged file, link, or repository outside the record folders stops the push | It stays, and it stops nothing | Only text of the tool is committed |
  | The push tests write plain text files | They write valid handoffs | Each record is checked before a push |
  | A conflict in a session handoff that is committed by hand gives exit 6 | An invalid handoff in a commit gives exit 5 first | Each record is checked before a push |
  | An edit with a conflict moves all edits to the stash | Only that handoff is held | One conflict must not move other work |
  | After a conflict of the own handoff, `HEAD` keeps the local commit | `HEAD` has the version of the remote. The file keeps the local text, and the old commit stays under `refs/loreloom/before/` | One record must not stop the others |
  | `start-run` marks run handoffs that somebody wrote by hand | It lists them with a warning until a person commits them | A command commits only its own records |

### Fixed

- Before each fetch, the tool checks the addresses of `origin`. Earlier, it checked them only before a push.
- `scripts/check_local.sh` does not print the address of `origin` any more, because it can hold a token.
- A pickup of a handoff whose status covers two lines is refused. Earlier, it wrote a wrong status.
- A handoff that has a frontmatter field two times is reported, also when one name has quotes. Earlier, YAML used the last one, and no tool said so.
- A page with an impossible date, such as month 13, no longer stops `recall` or the validator. Both tools name the page and continue.

### Removed

- The GitHub Actions workflow `.github/workflows/validate.yml`. The repository has no hosted CI. Run `scripts/check_local.sh` before a push, and `scripts/check_local.sh --portability` when a change touches the portable core. The macOS and Windows legs of the old matrix cannot be reproduced on one machine; contributors on those systems run `--portability` there.

[Unreleased]: https://github.com/yi-john-huang/loreloom/compare/v0.1.0...HEAD
