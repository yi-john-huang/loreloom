# Templates

These templates use readable `{{token}}` placeholders so they can be adapted to Obsidian core Templates, Templater, QuickAdd, or another tool.

Replace every token before validation. The repository validator skips this directory because placeholder dates are intentionally not schema-valid.

`Design decision.md` and `Release.md` are Wiki pages for a product of a work vault. Put a design decision in `Wiki/concepts/` and a release in `Wiki/synthesis/`. Remove `component` when a decision is about the whole product.

`Handoff session.md` and `Handoff run.md` show the two kinds of handoff. The handoff tool fills the frontmatter, so a draft for the tool needs only the sections.

`Work item.md` shows the smallest work item. Its file is `Handoffs/work-items/<id>.md`, and the `id` equals the name of the file. Set the `product`. `loreloom sync` sets the times. [Frontmatter](../docs/FRONTMATTER.md#work-items) lists every field.
