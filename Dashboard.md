# Dashboard

These views show the files on **this computer**, also with your changes that are not shared yet. Run `loreloom sync` to publish the cards that you moved and to get the state of the team. The views are empty before `loreloom handoff setup` made the folder `Handoffs/`. The [guide of the dashboard](docs/DASHBOARD.md) explains the board, conflicts, and duplicates.

## Board

Drag a card to change its status. A card in **done** needs a `result`, and a card in **blocked** needs a `blocked_by`. Add them in the properties of the card.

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
