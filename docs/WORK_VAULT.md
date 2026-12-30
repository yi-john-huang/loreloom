# Set up a work vault

A work vault is the shared memory of the products of one company: decisions, designs, releases, and handoffs between coding sessions. Several people read it and write it. A personal vault stays a separate repository, also on the same computer.

| | Personal vault | Work vault |
|---|---|---|
| Setting | `kind = "personal"`, the default | `kind = "work"` |
| Content | One life: learning, health, travel, money, hobbies | The products of one company, in a repository that the company permits |
| Who reviews a page | The owner | Each person in `reviewers` |
| Repositories in the lists | Short names or full names | Full names only, such as `git.example.com/shop/shop-web` |
| Who writes a session handoff | No label | The label of the person |

- Company content belongs only in a work vault.
- Private life content belongs only in a personal vault.
- No secret and no personal data of another person belongs in any vault.

## 1. Get the written permission

Ask your company for a written permission before you put real content in the vault. It must name:

- the Git host and the repository;
- each AI tool that may read the vault. An AI tool can send what it reads to its provider;
- the content that is not permitted, for example data of customers.

Loreloom cannot check this permission. Without it, use synthetic content only.

## 2. Create the repository

1. Create a private repository from the Loreloom template on the Git host of the company. On another host than github.com, clone the template, remove its `origin`, and push it to the new repository.
2. Give access only to the people of the products.
3. Clone it on your computer. Do not use a folder inside your personal vault.

## 3. Write the settings

Replace the `[tool.loreloom]` tables in `pyproject.toml`, and keep the other tables. This example is for one product with two components:

```toml
[tool.loreloom]
validation_mode = "daily"
kind = "work"
agents = ["claude-code", "codex"]
reviewers = ["mei", "noor"]

[tool.loreloom.handoffs]
enabled = true
auto_push = false
branch = "handoffs"
private_remote = "git.example.com/shop/shop-wiki"
repositories = ["git.example.com/shop/shop-tools"]

[tool.loreloom.products.shop.components.web]
repository = "git.example.com/shop/shop-web"

[tool.loreloom.products.shop.components.api]
repository = "git.example.com/shop/shop-api"
folder = "services/api"
```

| Setting | Meaning |
|---|---|
| `agents` | The coding agents that this vault connects. Name only the tools in the permission |
| `reviewers` | The people who can review a page. A label is a plain name, and not an email address |
| `products.<product>.components.<component>` | One repository, or one folder in it. Several addresses of the same repository are a list. The vault lists each of these repositories |
| `handoffs.repositories` | More repositories that belong to no component |
| `private_remote`, `auto_push` | [HANDOFFS.md](HANDOFFS.md#turn-handoffs-on) explains them. Set `auto_push = true` when the team is ready to share handoffs |

## 4. Protect `master`

Let the Git host ask for one approval of each change to `master`. Loreloom does not enforce this: it shows a wrong reviewer, but it cannot stop a push.

| Host | Steps |
|---|---|
| GitHub | **Settings → Branches → Add classic branch protection rule**. Write `master` as the pattern. Turn on **Require a pull request before merging**, **Require approvals** with 1, and **Do not allow bypassing the above settings** |
| GitLab | **Settings → Repository → Branch rules → Add branch rule** for `master`. Set **Allowed to push and merge** to **No one**. Then **Settings → Merge requests → Merge request approvals → Add approval rule** with 1 in **Approvals required**. Required approvals need the Premium or Ultimate tier |

- The plan of your company can limit these settings for a private repository. Ask the person who manages the Git host.
- Do not protect the `handoffs` branch with this rule. The tool pushes handoffs directly to it.

## 5. Connect your computer

Run these commands in the folder of the work vault:

```sh
uv run --locked python scripts/loreloom.py install
loreloom vaults person mei
loreloom vaults
loreloom handoff setup
```

1. `install` adds the vault to the list of this computer. When you also have a personal vault, it first names each short repository name that stops working. Write the full name of those repositories in the personal vault.
2. `vaults person` sets your label. A new session handoff in a work vault needs it.
3. `vaults` shows every vault with its kind, its folder, and its agents.
4. `handoff setup` makes the checkout for the handoffs.

When a component repository has no `origin`, run `loreloom vaults tie shop-wiki` in that repository.

## 6. See the work of the team

`Dashboard.md` shows the work items of all products as a board in Obsidian. [DASHBOARD.md](DASHBOARD.md) explains it. Each change needs your label, and `loreloom sync` shares the cards that you moved. To ask for the address in your tracker for each item, write `tracker = "required"` under `[tool.loreloom.work_items]`.

## Which vault does a command use?

The first rule that matches decides:

```text
1. the folder is in a checkout of a vault        -> this vault
2. a vault lists the repository of the folder    -> that vault
3. loreloom --vault NAME, or LORELOOM_VAULT      -> the named vault
4. exactly one vault, and it is personal         -> this vault
5. the folder is in the public framework         -> its synthetic pages
6. otherwise                                     -> stop with exit status 2
```

- A name cannot replace the vault of rule 1 or rule 2. The command stops with exit status 3.
- When two vaults list the same repository, every command there stops with exit status 3. Remove the repository from one list. One exception: `start-run` and `end-run` of a bot work inside the checkout of their vault.
- A command never reads or writes a file of another vault, also not through a link or an argument. A checkout of its handoffs branch and a vault with a damaged `pyproject.toml` are still protected.
- Search skips a folder under `Wiki/` that is a Git repository of its own, such as a submodule, and names it.
- When the address of `origin` of a vault changes, also when it gets its first one, the other repositories cannot use this vault until you run `loreloom install` in its folder again. The ties of repositories without an address then end, because another vault could be in that folder now.

## The limits of the protection

- The commands keep the vaults apart. An agent with access to your files can still open the folder of another vault without a command. Start an agent for work in the folder of the work repository, and limit its file access when your agent has such a setting.
- A label of a person, a bot, or a repository is not an authentication. The Git host controls who can read and write.
- The search for secrets knows common shapes only.
- When you leave the company or the product, delete the clone of the work vault, and run `loreloom install --uninstall` in its folder before that.
