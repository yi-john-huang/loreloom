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
- `scripts/run_tests.py` now supports `--jobs N|auto` (and `LORELOOM_TEST_JOBS`) to run isolated unittest classes in parallel using the standard library only. `scripts/check_local.sh` uses `--jobs auto` and skips redundant portability runs when a version matches the default interpreter.
- `scripts/check_local.sh` now supports a strict, fail-safe note-only fast path (`NOTE_PATHS` including regular `log/YYYY-MM.md` files, merge-base comparison, full-repo untracked check, explicit `LONG_TESTS`/`SHORT_TESTS` lists, and per-gate elapsed seconds). Long engine tests (`item_table` and `work_items` added to `LONG_TESTS`) run whenever any non-note file or unsafe path changes.
- `scripts/ingest_gate.py` review output now tells agents to record exceptions with `loreloom log append` instead of `log.md`.
- `docs/migration-v0.2.md` now includes a post-migration checklist for updating check scripts, merge-bot allowlists, and bot instructions from `log.md` to `log/YYYY-MM.md`.
- `scripts/check_local.sh` runs every check of the removed CI before a push: `uv sync --locked --dev`, the doctor, daily and strict validation, the Wiki lint report, and the test suite (note-only changes run `SHORT_TESTS`). Strict validation is a gate. `--portability` repeats the doctor, both validation modes, and the portable test modules on Python 3.11 and 3.13. In the framework repository the doctor runs in a temporary copy of the working tree without `origin`; the script never changes Git remotes.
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
- Two kinds of vault. `kind = "personal"` is the default, and a vault without the setting works as before. `kind = "work"` is for the products of one company. It lists only full repository names, such as `git.example.com/team/repository`, and it names its `reviewers`. See `docs/WORK_VAULT.md`.
- Several vaults on one computer. `loreloom install` adds each vault to a registry, and one launcher and one session hook serve all of them. `loreloom vaults` shows the vaults. `vaults person` sets your label, and `vaults tie` connects a repository without `origin` to a vault.
- `loreloom --vault NAME` names the vault for a command in a folder that belongs to no vault.
- No command reads or writes a file of another vault, also not through a link, a clone, or a relative path. `tests/test_isolation.py` checks each command.
- Products and components: `[tool.loreloom.products.<product>.components.<component>]` maps each component to a repository, or to one folder in it. A new session handoff records both. Wiki pages accept the optional fields `product`, `component`, and `stage`, and `recall search` has a filter for each.
- A session handoff in a work vault records the label of the person who wrote it.
- `agents` in `[tool.loreloom]` names the coding agents that a vault connects.
- Templates for a design decision and a release, and three synthetic example pages for one product with two components.
- The doctor shows the kind of the vault and checks its settings.
- `loreloom handoff show PATH` prints what the next agent needs from a handoff, in at most 500 estimated tokens, and changes nothing. A parent agent passes only the path to a child agent. `--section NAME` prints one section in full.
- `loreloom recall brief --start` prints only the open work of a project and its product, in at most 300 estimated tokens. The session hook uses it.
- Antigravity can be connected: add `"antigravity"` to `agents`. The installer adds the three skills and one hook group, and keeps every other group.
- An optional `summary` of 1 to 200 characters for each Wiki page. The validator warns for a page without it.
- `loreloom index build` writes `index.md` from the pages. `--check` compares it, and `scripts/check_local.sh` runs this as a gate.
- `loreloom log append` adds an entry to the file of its month, such as `log/2026-12.md`. `--body -` reads the text from the standard input. `loreloom log split` moves the entries of an older `log.md` there, without a changed byte. `loreloom log backlog` lists what still waits for a person.
- `docs/STRICT_MODE.md` holds the rules of the optional strict mode, moved word for word from `AGENTS.md`.
- A contract test limits the text that each session loads: 600 estimated tokens in a listed repository, and 5,000 in the vault.
- Work items: one small file for each piece of work, in `Handoffs/work-items/` on the `handoffs` branch. An item has a status (`to-do`, `in-progress`, `blocked`, `done`), a product, and optional fields such as `component`, `assignee`, `tracker`, and `links`. See `docs/FRONTMATTER.md`.
- `loreloom work add`, `set`, `list`, and `summary`. `add` and `set` check, save, and publish one item. An agent uses them through the new `work-item` skill.
- A dashboard for people in Obsidian: `Dashboard.md`, `Work items.base`, and `Handoffs.base`. It shows a board, the open work of each product, and the handoffs. It uses only the Bases plugin of Obsidian. See `docs/DASHBOARD.md`.
- Cards show a colored dot for each status. `loreloom work chart` writes a donut picture with the counts and percentages of the cards on the board to `Loreloom board.svg` on this computer. It shares no changes.
- A person moves a card or changes an item in Obsidian, and `loreloom sync` publishes it. Comments, unknown fields, and the order of the fields stay. A wrong item stops only itself, and `sync` names it with the way to correct it. A secret in one item stops the whole `sync`. An address with a suspicious field or form, such as `?key=`, stops only its item.
- One tracker address belongs to one item. When two computers add an item with the same address, the item on the remote stays, and the other one waits for a decision of the person.
- `handoff write session --item` connects a handoff to its work item.
- The doctor checks that the dashboard files exist and that Bases is enabled.
- `Templates/Work item.md` for a new item in Obsidian: a person sets the product, and `sync` sets the times. For an item from the button **New** of the board, `sync` also sets `type`, `id`, and an empty title. Also four synthetic items in `examples/work-items/`.

### Changed

- The dashboard no longer shows the donut picture, and nothing replaces it. Git ignores the picture, so a copy of the vault from Git did not have it. The count of cards for each status is in the header of each column of the board, as Obsidian 1.14.4 and 1.15.1 showed it. Scroll the board, or open it in full width, to see the column `done`. The dashboard shows no percentages and no time of a snapshot. `loreloom work chart` still writes `Loreloom board.svg`. `loreloom sync` refreshes this file only when `Dashboard.md` contains its name.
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

- One rule chooses the vault for every command: first the vault around the current folder, then the vault that lists the repository. Only outside of both, `--vault`, then `LORELOOM_VAULT`, or a single registered personal vault can answer. A command that names another vault than its folder stops with exit status 3, and a command without a clear vault stops with exit status 2.
- **While a work vault is registered, a short repository name in a personal vault matches nothing.** Two repositories on different hosts can have the same short name. The installer names each entry that needs its full name.
- The session hook calls the launcher, and the launcher holds the list of vaults. Run `loreloom install` again after the update. It replaces its old entry and converts the old `config.toml`. The tools of a vault with an older framework do not run for several vaults, so update each vault.
- The uninstaller removes one vault. The last one also restores the earlier bytes of the agent settings, unless another program changed them. It removes only its own hook, and never one that you added or changed.
- The installer records each item before it makes it, so a stopped installation can be repeated or removed. When an agent saves its settings at the same moment, that version stays.
- The session hook stops after 2 seconds in every step, also when Git is slow.
- `install` refuses the public framework, because it is not a vault.
- The list of the vaults stores which repository each vault is. After the `origin` of a vault gets its first address or a new one, run `loreloom install` in it again. Until then, the other repositories cannot use it.
- The gate that keeps real handoffs out of `master` reads the version that Git holds and the file, and finds a handoff also after a byte order mark or a long header.
- `scripts/ingest_gate.py` gives one answer for a page that only a person changes.
- A command stops when Git cannot say which repository a folder belongs to. Earlier, it continued as if the folder had no repository.
- `reviewed_by` accepts a listed reviewer in a work vault. The validator checks the name.
- Rule 10 of `AGENTS.md` permits confidential work material only in the work vault that holds it.

  These present tests have a new result:

  | Test | New result | Reason |
  |---|---|---|
  | `test_environment_variable_wins`, `test_install_record_beats_the_current_repository` (`tests/test_vaultlib.py`) | The vault around the folder comes first | A command must not leave the vault of its folder |
  | `test_foreign_files_stay` | An old `config.toml` with another vault is converted, and both vaults are registered | One computer can have several vaults |
  | `HookTests`: the search for the own entry, and `test_a_moved_vault_changes_the_entry_in_its_place` | The hook command holds the launcher. After a move, only the launcher changes | One hook serves all vaults |
  | `test_a_moved_vault_is_followed` | The test uses a vault with `origin` | A vault without `origin` is known only by its path |
  | `test_a_change_of_another_program_at_the_same_time_is_kept`, `test_the_example_state_file_is_valid` | The same result. Only the setup changed | They call functions with a new form |
  | The JSON output of `recall search` has six `filters` | It has nine | New filters |
  | `test_the_frontmatter_guide_names_every_field` | Three more optional handoff fields | `product`, `component`, and `person` |

  Two tests list module names: the import check of recall, and the copied files of the session hook test. They now name the new modules.

- **The session hook prints only open work, and nothing without it.** Before, it printed up to 1,500 estimated tokens, also with Wiki pages. A resumed or a forked session gets the text only when its transcript has none. The full brief stays: `loreloom recall brief`. It now also has the open handoffs of the other components of the product.
- **Nobody edits `index.md` or the log by hand any more.** In a vault with an older index, `index build` stops until `migrations/index-decisions.yaml` has a decision for each text that would be lost. `log append` stops until `log split` ran one time. Before a command replaces a text of a person, it keeps a copy in `.loreloom/before/`.
- **A secret in a record is hidden.** `recall search`, both briefs, `handoff show`, `log backlog`, and the index print `[已遮罩]` for a text that looks like a token, a private key, a national ID, or a card number.
- The validator and the lint read no log of another vault, and no copy in `.loreloom/`.

  These present tests have a new result:

  | Test | New result | Reason |
  |---|---|---|
  | `test_a_listed_repository_gets_the_brief`, `test_a_session_in_the_vault_needs_no_installation` | The first line is `Open work for …`, and the second test has an open handoff | The hook prints open work only |
  | `test_valid_indexed_page_passes_both_modes_without_warnings`, and the validator tests that expect no warning | The page has a summary | A page without one gives a warning |

  Two tests list module names or folders, and now also name `wiki_files` and the folder of Antigravity. The search for instructions that read whole files now also covers `docs/`.

- `loreloom sync` also publishes the work items that a person changed. It still publishes no edit of a person in a handoff. At the end, it prints the number of items of each product, the time of the last fetch and push, and how many records wait.
- Both briefs also list the open work items, inside their present limits. `recall search` does not search work items.
- `loreloom install` links a fourth skill, `work-item`. Run it again after the update.
- `.obsidian/core-plugins.json` enables Bases.
- The validator reads no handoff through a link, and reports the link. It hides a secret in each message about a record.
- Each error, note, and problem line hides a value that looks like a secret or personal data.

  These present tests have a new result:

  | Test | New result | Reason |
  |---|---|---|
  | `test_the_frontmatter_guide_names_every_field` | One more optional handoff field | `work_item` |
  | The list of skills in `tests/test_install.py` | It has four names | The skill `work-item` |
  | The test of the order of the vaults in `tests/test_install.py` | The tools with work items are the newest | The newest tools serve all vaults |

  The import check of recall now also names `work_items`.

### Fixed

- Before each fetch, the tool checks the addresses of `origin`. Earlier, it checked them only before a push.
- `scripts/check_local.sh` does not print the address of `origin` any more, because it can hold a token.
- A pickup of a handoff whose status covers two lines is refused. Earlier, it wrote a wrong status.
- A handoff that has a frontmatter field two times is reported, also when one name has quotes. Earlier, YAML used the last one, and no tool said so.
- A page with an impossible date, such as month 13, no longer stops `recall` or the validator. Both tools name the page and continue.
- Three tests failed on a Mac with a disk that ignores letter case and an environment that uv 0.11.26 made. They pass there now. Two handoff guard tests need Git to track a file in `handoffs/`, and on such a disk Git tracked nothing. In `tests/test_contracts.py` the cause was that `/Handoffs/` in `.gitignore` also ignores `handoffs/`; the test now adds its file with `git add --force`. In `tests/test_handoff_transport.py` the cause was that the file landed in the `Handoffs` checkout; the test now writes the index entry directly. The import check of recall in `tests/test_recall.py` accepts the `_virtualenv` module that Python loads at its start when uv wrote `_virtualenv.pth` into the environment. It runs each command with and without that module, and it has a test of the check itself.

### Removed

- The GitHub Actions workflow `.github/workflows/validate.yml`. The repository has no hosted CI. Run `scripts/check_local.sh` before a push, and `scripts/check_local.sh --portability` when a change touches the portable core. The macOS and Windows legs of the old matrix cannot be reproduced on one machine; contributors on those systems run `--portability` there.

[Unreleased]: https://github.com/yi-john-huang/loreloom/compare/v0.1.0...HEAD
