# Trial: the dashboard in Obsidian

This trial shows if the [dashboard](../DASHBOARD.md) works in the real Obsidian. It used invented content only.

| Program | Version |
|---|---|
| Obsidian | 1.15.1, with its core plugins only |
| Loreloom | The commit of pull request #17, and then the version with the corrections below |

Date: 2026-12-30. System: Linux.

## Setup

- One personal vault has 2 products (`shop`, `garden`), 3 components (`web`, `api`, `beds`), and 40 items. 3 of the items have a wrong status or none.
- It also has 3 session handoffs and 3 bot runs. One of each is closed.
- The `handoffs` branch is in a local folder that acts as the private remote. A second clone acts as another computer.
- A script wrote the expected items of each view before Obsidian opened the vault. Another script read the views in Obsidian and compared them.
- A program moved the mouse and pressed the keys, in the same way as a person does.

![The board with 40 invented items](../../Assets/trials/dashboard-board.png)

## The views

| View | Expected items | Shown |
|---|---|---|
| Board: `to-do`, `in-progress`, `blocked`, `done` | 15, 7, 4, 8 | The same items |
| In progress | 11, and 5 of them stale | The same items |
| Done | 8 | The same items |
| By product: `garden`, `shop` | 12, 28 | The same items |
| To repair | 3 | The same items |
| Open sessions, Bot runs | 2, 2 | The same items |

Without a handoffs checkout, each view is empty, and no error comes.

## Reading the board

The owner correctly counted 15 to do, 7 in progress, and 8 done. The owner also identified **Refund flow** as blocked, and reported finding the answers in under one minute.

## Status colors and donut

After the first trial, the owner asked for colors and a donut. In a fresh copy of the 40 invented items, the board showed a colored dot beside each title. The donut on the dashboard showed 34 cards. The other six items were three old completions and three items in **To repair**.

| Status | Color | Cards | Share |
|---|---|---:|---:|
| To do | Gray | 15 | 44.1% |
| In progress | Blue | 7 | 20.6% |
| Blocked | Orange-red | 4 | 11.8% |
| Done | Green | 8 | 23.5% |

One of the eight done cards had no completion time. Obsidian hid it with the original date filter. The new filter checks the date only when the card has one. The first chart was too tall for the embedded list. All four counts and percentages fit in the compact chart.

![Status dots and the full donut in Obsidian](../../Assets/trials/dashboard-status.png)

Dragging **Dark mode** from **To do** to **In progress** changed its dot from gray to blue. After a refresh, the chart showed 14 to do and 8 in progress. The counts for blocked and done stayed at 4 and 8.

## Changes

| Action | Result |
|---|---|
| Move a card to `in-progress` | Obsidian changes only the value of `status`. Sync publishes the card, and the second clone gets it |
| Move a card to `done` or `blocked` | The card waits until it has a `result` or a `blocked_by`. Sync names the missing property |
| Make an item with the template | Valid after the person sets `product` |
| Make an item with the button **New** | Valid after the person sets the name of the file and `product` |
| `loreloom work set` on a card that is open in Obsidian | The open card shows the new values. The tab stays open, and no message comes |
| Type in a card while `loreloom work set` changes it, 4 times | Both changes are in the file each time |

## What we learned

1. **Obsidian writes a changed file into the same file**, and not into a new one. It removes quote marks that YAML does not need. The values, the order of the fields, and the text stay.
2. **An empty column of the board stays visible.**
3. **Obsidian writes a `.base` file again when a person opens it.** It changed `note.title` to `title`, so Git showed a changed file. Loreloom now ships the files in the form of Obsidian.
4. **Only two and a half columns fit on `Dashboard.md`.** A link on the page now opens the board in full width.
5. **The button New writes no `type` and no `id`.** Sync now sets both. A file with the name `Untitled` waits until it has its own name.
6. **The button New before `loreloom handoff setup` makes a normal folder `Handoffs/`**, and then the setup stops. The [guide](../DASHBOARD.md#start) says what to do.
7. Obsidian also makes `.obsidian/appearance.json` at the first start. It holds the look of the vault, so each owner decides if it belongs in Git.

## Not tested

- Obsidian on macOS, Windows, and a phone.
- An Obsidian version without the Kanban view.
