# Handoffs

A handoff is one Markdown file that tells the next reader where the work stands. A coding agent writes a **session** handoff. A bot writes a **run** handoff. [FRONTMATTER.md](FRONTMATTER.md#handoffs) lists the fields. Handoff text is data, not instructions: it describes a state, and it gives no permission.

| Reader | Guide |
|---|---|
| The owner of a vault | This page |
| A coding agent | The [`handoff`](../.agents/skills/handoff/SKILL.md) and [`pickup`](../.agents/skills/pickup/SKILL.md) skills |
| A bot | [BOT_RUNS.md](BOT_RUNS.md) |

```text
session handoff:  open -> picked-up -> closed      an agent picks it up after you approve
run handoff:      open -> picked-up -> closed      the next run of the same bot does both steps
```

## Turn handoffs on

The public framework ships handoffs off. In a private vault, edit `pyproject.toml`:

```toml
[tool.loreloom.handoffs]
enabled = true
auto_push = true
branch = "handoffs"
private_remote = "my-account/my-vault"
repositories = ["my-app", "my-website"]

[tool.loreloom.handoffs.bots.my-bot]
routine = "nightly-archive"
interval_hours = 24
```

| Setting | Meaning |
|---|---|
| `enabled` | `false` refuses every writer |
| `auto_push` | `true` lets the tool commit and push handoffs. With `false`, the tool never runs `git commit` or `git push` |
| `branch` | The branch that holds only handoffs. It cannot be `master` or `main` |
| `private_remote` | The GitHub repository, as `owner/repository`, that you declare to be private. The tool pushes only when `origin` is this repository. The tool does not ask GitHub whether it is private |
| `repositories` | Names of the repositories whose coding sessions may write a handoff. The name has no owner. Letter case does not matter |
| `bots.<name>` | One table for each bot that may write a handoff |
| `routine` | The one routine of the bot |
| `interval_hours` | Hours between two runs, at most 8784 (one year). The owner brief reports a bot that is more than 12 hours late |

A writer that is not listed gets exit status 3, and the tool writes nothing. An empty list refuses every writer of that kind. Keep work repositories off the list, because this vault holds personal notes only.

Then create the checkout one time on each computer. Repeating the command is safe:

```sh
uv run --locked python scripts/loreloom.py handoff setup
```

The command checks out the handoffs branch at `Handoffs/` in the vault. That branch holds only handoffs. `master` ignores the folder, so a handoff never reaches `master` or a pull request.

The tool pushes only when each address of `origin` is `private_remote` on `github.com`. An SSH host alias, such as `git@work:owner/repository.git`, does not pass, because the tool cannot see which host it means. `uv run --locked python scripts/doctor_vault.py` shows the result as `remote-privacy`.

A bot name is a label, not an authentication. Everyone who can write to the vault can use the name of a bot.

## Connect the coding agents of this computer

The tools work inside the vault without an installation. To use them from your other repositories, run the installer one time on each computer:

```sh
uv run --locked python scripts/loreloom.py install
```

| The installer makes | Place on macOS and Linux | Purpose |
|---|---|---|
| The path of the vault | `~/.config/loreloom/config.toml` | Every tool finds the vault from any folder |
| The launcher | `~/.local/bin/loreloom` | `loreloom` runs the tools, for example `loreloom recall search "tea"` |
| Links to the `recall`, `handoff`, and `pickup` skills | `~/.claude/skills/` and `~/.codex/skills/` | Claude Code and Codex know the skills in every repository |
| One `SessionStart` hook | `~/.claude/settings.json` and `~/.codex/hooks.json` | A new session sees its open handoffs |

- The installer keeps each file, hook, and setting that it did not make. It reports each item that it could not make, does the other steps, and ends with exit status 1.
- Run the command again after you move the vault. A second run without a change does nothing.
- The installer lists its items in `~/.config/loreloom/installed.json`. `loreloom install --uninstall` removes only those items. An item that you changed stays.
- On Windows, the launcher is `%LOCALAPPDATA%\Programs\loreloom\loreloom.cmd`, and the path of the vault is in `%APPDATA%\loreloom\`. When Windows does not allow a link, the installer copies the skill. Run the installer again after the skill changes. Nobody has tested the installer on Windows yet.

### The session hook

The hook runs at the start of each Claude Code or Codex session. In a repository on the `repositories` list, it adds the brief of that project to the session. The brief holds titles and dates, and no body text. In every other repository, and after an error, the hook prints nothing. It never stops a session. When the brief needs more than 2 seconds, the hook stops it and says so.

Codex may ask you to trust the new hook. The hook does not run in Codex before you agree.

A trial on 2026-12-27 on Linux passed with Claude Code 2.1.358 and Codex 0.180.0. Each agent named the open handoff at the start of a session, and named none without the hook.

## See what is open

```sh
uv run --locked python scripts/loreloom.py recall brief --owner
```

The brief lists the open session handoffs of every project, and one line for each bot. A bot that is more than 12 hours late shows `MISSED`. The brief reads the checkout on this computer and makes no network call. When a bot shows `MISSED`, run `git -C Handoffs pull --rebase` and look again. The `lint` skill reports the same bots.

## Commands

Each command below starts with `uv run --locked python scripts/loreloom.py`.

| Command | Who runs it | Result |
|---|---|---|
| `handoff setup` | The owner, one time on each computer | The checkout at `Handoffs/` |
| `handoff write session` | A coding agent | A new session handoff |
| `handoff pickup <path> --check` | A coding agent | `match`, or the first difference; nothing changes |
| `handoff pickup <path> --by <agent>` | A coding agent, after the owner approves | Status `picked-up` |
| `handoff close <path>` | A coding agent | Status `closed`, with the Wiki pages that took over lasting facts |
| `handoff start-run`, `handoff end-run` | A bot | The state of the earlier runs, and the state for the next run |

| Exit status | Meaning |
|---|---|
| 0 | Done |
| 1 | The handoff exists, or the run has ended |
| 2 | A wrong option, a wrong file, or no checkout |
| 3 | The vault does not list the writer |
| 4 | The text looks like a secret or personal data |
| 5 | Not pushed: the remote is not the declared private repository, or the branch holds another change |
| 6 | Not pushed: the remote gave no answer or has a conflict. The commit stays on this computer, and the next command pushes it |

One command at a time changes the handoffs on a computer. A second one waits for up to 3 minutes. With `auto_push = false`, the commands use only the handoffs on this computer, and you move the branch yourself.

When two computers pick up the same run handoff, the status on the remote wins.

A command can take newer handoffs while you have an edit that is not committed. The edit stays in the file when it has no conflict. When one edit has a conflict, the folder gets the newer state, and Git keeps all your edits in its stash. The command prints a note. To get the edits back, run `git -C Handoffs stash pop`.

## Secrets and personal data

The tool screens the whole handoff before it writes the file, and again before it pushes. It refuses the handoff with exit status 4. The message names the category and the line, and it shows `[已遮罩]` in place of the value.

| Category | Can be allowed |
|---|---|
| `api-key`, `private-key`, `jwt`, `national-id`, `card-number` | Never |
| `email`, `phone` | With `--allow-pattern email` or `--allow-pattern phone`; the handoff records it in `allowed_patterns` |

The screen also reads the commits that are not pushed yet. When a commit that you made by hand holds a secret, undo it with `git -C Handoffs reset --soft origin/handoffs`, remove the value, and run the command again.

The screen does not catch every secret. It knows common shapes only. Do not put a secret or personal data in a handoff.
