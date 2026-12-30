# Dashboard

The board shows cards on **this computer**. Run `loreloom sync` to share your changes and get the team's updates. See the [dashboard guide](docs/DASHBOARD.md) for setup and conflicts.

## Board

**[Open the board in full width](Work%20items.base#Board)** to see all four columns. The dots change as you move cards. Refresh the donut with `loreloom sync` or use `loreloom work chart` to keep changes local.

```base
filters: file.path == "Loreloom board.svg"
formulas:
  chart: image(file)
views:
  - type: list
    name: Board snapshot
    markers: none
    order:
      - formula.chart
```

Drag a card to change its status. Add a `result` for **done** or a `blocked_by` reason for **blocked**.

![[Work items.base#Board]]

## In progress and blocked

![[Work items.base#In progress]]

## Done in the last 30 days

![[Work items.base#Done]]

## All items by product

![[Work items.base#By product]]

## To repair

The status of these items is none of the four, so the board does not show them. Correct the property `status`.

![[Work items.base#To repair]]

## Open handoffs of coding sessions

![[Handoffs.base#Open sessions]]

## Bot runs that are not closed

![[Handoffs.base#Bot runs]]
