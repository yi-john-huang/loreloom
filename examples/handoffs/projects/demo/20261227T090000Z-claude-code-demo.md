---
type: handoff
kind: session
title: "Table parser rejects empty tables"
agent: "claude-code"
status: open
created: 2026-12-27T09:00:00Z
updated: 2026-12-27T09:00:00Z
project: "demo"
repository: "demo"
branch: "fix/empty-tables"
commit: "0123456789abcdef0123456789abcdef01234567"
dirty: true
---

# Table parser rejects empty tables

This is an invented example.

## Goal

The parser must accept a table that has a header and no rows.

## Verified state

- The parser fails on an empty table. (check: `python -m unittest tests.test_parser`, 1 failure)
- A table with one row works. (check: the same command)

## Unverified state

- The CSV export may have the same fault.

## Next step

Change `read_rows()` so that it returns an empty list, then run the parser tests.

## Decisions

- An empty table is valid input, because the export writes one when no data exists.

## Failed attempts

- Skipping the header row also dropped the header of a normal table.

## Questions for the owner

- None
