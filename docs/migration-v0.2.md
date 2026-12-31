# Move a vault to v0.2

This guide moves an existing Loreloom vault to the v0.2 layout: page summaries, a generated `index.md`, and monthly log files under `log/`.

## Before you start

1. Create a new branch in your vault repository. Do not work directly on `master`.
2. Confirm that no nightly bot run is active and no nightly pull request is open.
3. Check `git -C Handoffs status`. If an older tool left an uncommitted handoff, commit it by hand before updating the tools.
4. Keep your existing strict-mode files in place.

## Step 1: Record hashes

Run this command in the vault checkout:

```sh
uv run --locked python scripts/loreloom.py migrate check --before
```

- It refuses to start when a run in `.loreloom/runs/` has no matching run handoff in `Handoffs/bots/`.
- It writes baseline SHA-256 hashes for `Sources/`, `Assets/`, and `Wiki/` to `.loreloom/migrate-before.json`. Git ignores `.loreloom/`.

## Step 2: Copy eligible summaries

Start with a dry run (writes nothing):

```sh
uv run --locked python scripts/loreloom.py migrate summaries
```

Then apply it:

```sh
uv run --locked python scripts/loreloom.py migrate summaries --apply
```

The command copies a summary of 1 to 200 characters unchanged from `index.md` into the page frontmatter only when all of these hold:

- the page exists and the link is unambiguous;
- the page has no `summary` field yet;
- the page is not protected (`status: evergreen`, `reviewed_by: owner`, or a listed reviewer in a work vault).

An identical `summary` already on the page counts as done. All other cases go to `migrations/index-decisions.yaml` with an empty `decision`:

- summaries longer than 200 characters;
- protected pages;
- summaries that differ from the page's current `summary`;
- index links with no matching page or multiple matching pages.

Running `migrate summaries --apply` a second time changes nothing.

## Step 3: Settle open decisions

Open `migrations/index-decisions.yaml`. For each entry, set `decision` to either:

- `skip`, or
- the summary text (1 to 200 characters) that you added to the page.

`loreloom index build` stops until every entry has a non-empty `decision`.

## Step 4: Split the log and build the index

```sh
uv run --locked python scripts/loreloom.py log split
uv run --locked python scripts/loreloom.py index build
```

If you customized framework files (such as `CLAUDE.md` or `AGENTS.md`), merge them using three versions: the commit your vault started from, the new framework version, and your vault's current file. Do not overwrite local customizations blindly.

## Step 5: Update automation for monthly logs

After splitting the log, update any custom automation that still names only `log.md`:

- **Check script exclusions:** exclude only monthly files with the strict pattern `':(exclude,top,glob)log/[0-9][0-9][0-9][0-9]-[0-9][0-9].md'`. Do **not** exclude the whole `log/` folder, because a non-month file or script under `log/` must still trigger the full test suite.
- **Merge-bot allowlist:** allow `log/YYYY-MM.md` with status `A` (new month) or `M` (append), and reject deletes, replacements, symlinks, or other files under `log/`.
- **Bot instructions:** tell scheduled bots to run `loreloom log append` and `loreloom index build`.

`log.md` stays as the page of links and still changes whenever a new month starts.

## Step 6: Verify

```sh
uv run --locked python scripts/loreloom.py migrate check --after
uv run --locked python scripts/validate_vault.py --mode daily
scripts/check_local.sh
```

`migrate check --after` passes only when every file in `Sources/`, `Assets/`, and `Wiki/` keeps its exact bytes, except for one added `summary` line in a Wiki page frontmatter. Any other change exits `1` and prints the path.

## Go back

- Before merging the pull request: delete the migration branch.
- After merging: run `git revert` on the merge commit to restore the old `index.md` and `log.md` (and revert any automation updates made in Step 5). The `handoffs` branch is not affected.
