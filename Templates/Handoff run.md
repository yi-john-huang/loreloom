---
type: handoff
kind: run
title: "{{title}}"
agent: "{{agent}}"
status: open
created: {{created}}
updated: {{updated}}
bot: "{{bot}}"
run_id: "{{run_id}}"
routine: "{{routine}}"
vault_commit: "{{vault_commit}}"
---

# {{title}}

## Run summary

What this run did, in one or two sentences.

## Processed ({{processed_count}})

- One item that the run finished.

## Pending ({{pending_count}})

- One item that waits for the next run.

## Failures ({{failures_count}})

- One item that failed, and the reason.

## Carry-over for the next run ({{carry_over_count}})

- One fact that the next run needs.
