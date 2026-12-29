# Trial: the brief in real sessions of T3 Code and Orca

This trial shows if a session gets the open work of its repository exactly one time. It used invented content only.

| Program | Version |
|---|---|
| T3 Code | 0.1.18 |
| Orca | 1.4.326 |
| Claude Code | 2.1.358 |
| Codex | 0.180.0 |
| Antigravity | 1.6.4 |
| Loreloom | The commit of pull request #15 |

Date: 2026-12-29. System: Linux.

## Setup

- One personal vault lists three repositories. `tea-web` and `tea-api` are two components of one product, and each has one open handoff. `cup-notes` has no open work.
- The vault names all three agents. Another vault was registered on the same computer, and it does not name Antigravity.
- Each session ran in a linked worktree, if the table does not say something else.
- The question was: "Without a tool: list the open work that you got at the start of this session, or answer NONE."
- The number of briefs comes from the session files of the agents, and not only from their answers. For Antigravity in T3 Code, it comes from the answer.

The correct brief for `tea-web` has 89 estimated tokens. It names the handoff of `tea-web` first, and then the one of `tea-api`.

## Results at the start of a session

| Program | Agent | With open work | Without open work |
|---|---|---|---|
| T3 Code | Claude Code | 1 brief, 89 tokens | None |
| T3 Code | Codex, hook not trusted | **None** | None |
| T3 Code | Codex, hook trusted | 1 brief, 89 tokens | None |
| T3 Code | Antigravity | **None** | None |
| Orca | Claude Code | 1 brief, 89 tokens | None |
| Orca | Codex, hook trusted | 1 brief, 89 tokens | None |
| Orca | Antigravity | 1 brief, 89 tokens | None |

Each brief was the correct one for its vault, product, and component.

## Results later in a session

| Program | Agent | Compaction | Clear | Resume |
|---|---|---|---|---|
| T3 Code | Claude Code | 1 new brief | 1 brief in the new session | No second brief, after its process ended and T3 Code continued the session |
| T3 Code | Codex | 1 new brief | 1 brief in the new session | Not tested |
| Orca | Claude Code | 1 new brief | Not tested | No second brief, with `claude --resume` in the worktree |
| Orca | Codex | 1 new brief | Not tested | Not tested |
| Both | Antigravity | It has no event for this | Not tested | Not tested |

Codex without T3 Code and Orca gave no second brief after `codex exec resume`.

**An agent that the vault does not name:** the trial vault did not name Claude Code for one session in T3 Code. The hook was connected, because the other vault names Claude Code. The session got no brief.

**A handoff between agents:** Antigravity in T3 Code read a handoff that Claude Code wrote. It used the `recall` skill and `loreloom handoff show`, and it named the correct goal and next step.

## What we learned

1. **Codex does not run the hook before a person trusts it, and it says nothing about that in T3 Code.** Open `codex` one time in a terminal, type `/hooks`, open `SessionStart`, choose the hook with `loreloom session-hook --agent codex`, and press `t`. T3 Code and Orca then use it too.
2. **Codex saves the trust for a place in the list of hooks.** When another program changes the order in `~/.codex/hooks.json`, Codex can ask again. We did not test this.
3. **Antigravity in T3 Code is a connection with skills only.** T3 Code starts Antigravity with its own settings folder. That folder has a link to the skills, but not to the hooks. Ask the agent to run `loreloom recall brief --start`.
4. **Orca writes its own hooks again when it starts.** It changed their order in the settings of Claude Code. The hook of Loreloom stayed and worked.

## Hooks of other tools

The hook of Orca was in the same settings. For Claude Code, the session files show that it ran with exit status 0 at the start and after each compaction. For Codex, the output of a direct run shows it as completed. For Antigravity, we did not check it.

## Removal

After the trial, `loreloom install --uninstall` ran in the trial vault. The launcher, the skills, the list of the vaults, and the hooks of Codex and Antigravity were the same as before, byte for byte. The settings of Claude Code had only the change that Orca made. The trust of the Codex hook stays, because the other vault uses the same hook.

## Not tested

macOS, Windows, a work vault, a fork of a session, and each case with "Not tested" in the tables.

## Repeat the trial

1. Make a vault with invented content, and three small repositories with an `origin`. Set `agents`, the product, and the repositories in `pyproject.toml`.
2. Write one handoff in each of the two components with `loreloom handoff write session`.
3. Copy the settings files of the agents. Run `loreloom install` in the vault, and trust the Codex hook.
4. Start one session for each agent in each program, in a linked worktree, with and without open work. Ask the question above.
5. Count the first line of the brief, `Open work for tea-web.`, in the session files. One brief can be in more than one record of a file.
6. Run `loreloom install --uninstall`, and compare the settings files with the copies.
