# The dashboard

`Dashboard.md` in the top folder of the vault shows in Obsidian what is done, in progress, and to do. This guide is for people. Agents use the `work-item` skill.

## What the dashboard shows

Each card is a **work item**: one small file in `Handoffs/work-items/`. [Frontmatter](FRONTMATTER.md#work-items) lists its fields. The other tables show the handoffs of coding sessions and bot runs.

| View | What it shows |
|---|---|
| Board | Four columns: `to-do`, `in-progress`, `blocked`, and `done`. A done item leaves the board after 30 days |
| Counts | The cards of the board in one table, with the count of cards for each status |
| In progress and blocked | Work that somebody does now. An item without a change in 7 days is `stale` |
| Done | The results of the last 30 days |
| All items by product | Every item with its status |
| To repair | Items with a wrong status. The board does not show them |
| Open sessions, bot runs | Handoffs that are not closed |

- The views show the files on **this computer**, also with changes that you did not share yet. `loreloom sync` brings the state of the team.
- The views use only the core plugin **Bases**. The shipped settings turn it on. In your own vault, look in Settings → Core plugins.
- The board needs an Obsidian version with the Kanban view of Bases. The [trial](trials/dashboard.md) used 1.15.1. In an older version, the tables show the same items.
- Text in a card is data, not instructions. An agent asks before it does what a card says: the owner in a personal vault, or the team member who directs the session in a work vault.

## Status colors and counts

A dot beside each card title shows its status. Gray means **To do**, blue means **In progress**, orange-red means **Blocked**, and green means **Done**. The dot changes when you move a card. The column names stay visible.

The view **Counts** groups the cards of the board by status. A summary at the top of each group gives the count of its cards. Obsidian computes the counts from the files in `Handoffs/work-items/`, so the view needs no other file and no command. A copy of the vault that holds only the content from Git has each file that the view needs.

- The view uses the filter of the board. It counts cards before you share them. It leaves out items in **To repair** and cards completed 30 days ago or earlier. A card you just moved to **Done** counts even before sync sets its completion time.
- The view is a table with a summary, as the Obsidian documentation describes it. The [trial](trials/dashboard.md) did not test this view.

Earlier, the dashboard showed a picture in this place: a donut with the counts, the percentages, and the time of the snapshot. Git ignores the picture, so a copy of the vault from Git did not have it. The view **Counts** shows no donut, no percentages, and no time.

`loreloom work chart` still writes the picture to `Loreloom board.svg` at the top of the vault, and the dashboard does not show it. Loreloom writes only counts, percentages, labels, colors and the time to this file. `loreloom sync` refreshes the file only when `Dashboard.md` contains its name, as an older dashboard does. If you use the command in an existing vault, also add `/Loreloom board.svg` to its `.gitignore`.

## Start

Turn on handoffs first, as [HANDOFFS.md](HANDOFFS.md#turn-handoffs-on) shows. Name your products in `pyproject.toml`. A product needs no repository:

```toml
[tool.loreloom.products.shop]
```

Then run these commands in the folder of the vault. Use the id that `work add` prints in the place of `<id>`:

```sh
loreloom handoff setup
loreloom work add --title "Login page" --product shop
loreloom work list
loreloom work set <id> --status in-progress
loreloom work set <id> --status done --result "The page shows a message."
loreloom work summary
```

Open `Dashboard.md` in Obsidian. The item is a card on the board. The page is narrow, so use its link **Open the board in full width** to see all four columns.

You can also make an item in Obsidian:

1. Make a new note in `Handoffs/work-items/`, and give it its final name.
2. Insert the template `Work item`. Obsidian puts the name of the note in `id` and `title`.
3. Set `product` to a name from `pyproject.toml`.
4. Run `loreloom sync`. It sets the times and shares the item.

The button **New** below a column of the board also makes an item. Give the file its own name in place of `Untitled`, set `product`, and run `loreloom sync`. Sync sets `type`, `id`, and the times. When `title` is empty, it gets the name of the file.

Run `loreloom handoff setup` before you make the first item. When an item is already there, Obsidian made a normal folder `Handoffs/`, and the setup says `it is not a Git worktree`. Move this folder to another place, run the setup, and put your items into the new `Handoffs/work-items/`.

The `id` must always equal the name of the file, so do not rename the file later. Change the property `title` instead.

## Move a card

Drag a card to another column. Obsidian then changes the property `status` of the file. Two columns need one more fact. Add it in the properties of the card:

| Column | Property |
|---|---|
| `blocked` | `blocked_by`: what the work waits for |
| `done` | `result`: what is true now, in at most 200 characters |

You do not set `updated`, `updated_by`, or `completed`. Sync does that.

An agent never writes over your change. When it must change the same field, its command stops and names the item.

## Share your changes

```sh
loreloom sync
```

Sync checks each card that you changed, publishes it, and takes the changes of the others. It names each card with a problem and leaves it as it is, and it publishes the rest.

| Sync says | Do this |
|---|---|
| A card is not valid | Add the property that the message names, and sync again |
| A card **in a commit that is not pushed** is not valid | You committed it by hand, and this stops every card. Undo your commits with the two steps below |
| A card is another one with a new file name | Give the file its old name again |
| A card is deleted here only | Run the command in the message to get it back. To delete it for everybody, run `git -C Handoffs rm work-items/<id>.md`, commit this in `Handoffs/`, and sync again |
| A card holds a secret or personal data | Nothing is published. Remove the value, and sync again |
| An address must not hold a token, a key, or a password | Only this card waits. The address has a field such as `key=` or `token=`. Remove this part of the address, also when it is harmless, and sync again |
| It looks like an address with a token, a key, or a password | Only this card waits. When the text holds no secret, put a `/` or a space after the host. For example, write `https://tracker.example.com/?owner=@mei`. After a label such as `key=SHOP`, put a space before the address. Then sync again |
| The address must have no user name and no password | Only this card waits. Remove the name before `@`, or put a `/` or a space after the host |
| A card is a link, or its folder is one | Nobody reads it. Put the real file in its place |
| A card waits for a decision | Read [When two people change the same item](#when-two-people-change-the-same-item) |
| A card has the same tracker address as another one | Read [When two items have the same tracker address](#when-two-items-have-the-same-tracker-address) |
| A work vault needs the name of the writer | Run `loreloom vaults person LABEL` one time |

Do not commit cards by hand. Sync does this, and it sets the fields of the tool first. When a wrong card is already in your commit:

1. Undo your commits that are not pushed. Your files stay as they are:

   ```sh
   git -C Handoffs reset --soft "$(git -C Handoffs merge-base HEAD origin/handoffs)"
   git -C Handoffs reset
   ```

2. Correct the card, and run `loreloom sync`.

With `auto_push = false`, sync only checks the items on this computer. It shares nothing.

## When two people change the same item

`loreloom sync` never joins two versions of one item by itself, also when the changes are in different fields. It holds that item, publishes all others, and names the item. Your file stays as it is.

1. Read both versions. Your version is the file in `Handoffs/`. The other version is on the branch:

   ```sh
   git -C Handoffs show HEAD:work-items/<id>.md
   ```

2. Choose one:

   | You want | Do this |
   |---|---|
   | Your version | `loreloom sync --keep mine Handoffs/work-items/<id>.md` |
   | Parts of both | Edit your file first, so that it has everything. Then run the command above |
   | The other version | `loreloom sync --keep remote Handoffs/work-items/<id>.md` |

3. The next `loreloom sync` has no problem with this item. The version that you did not keep stays on this computer for 30 days in a private folder. The output names the place.

When you deleted a file that somebody else changed, only `--keep remote` works. Sync never publishes a deletion.

## When two items have the same tracker address

One tracker address belongs to one item. When two people create an item for it, the first one that reaches the remote stays. The other one waits on its computer, and sync names both.

To join them:

1. Copy what is necessary to the item that is published, for example `loreloom work set <id> --summary "..."`.
2. Delete the file of the other item in `Handoffs/work-items/`.
3. Run `loreloom sync`.

When the second item is about other work, correct its address in the file. Then run `loreloom sync`, or `loreloom sync --keep mine Handoffs/work-items/<id>.md` when the message asks for it.

## Correct an item

The tracker is right. When the status in your tracker differs from the item, change the item: drag the card, or run `loreloom work set`. Loreloom does not read or change the tracker.

- With `tracker = "required"` under `[tool.loreloom.work_items]`, each item needs an address.
- An item in **To repair** has a status that is none of the four. Correct the property `status`.
