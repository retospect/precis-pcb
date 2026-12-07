---
id: precis-pcb-review-help
family: pcb
title: PCB checklist evidence and verdicts
summary: Read open PCB judgments with review_items and record one verdict per item using the revisions that came with its evidence.
answers:
  - how do I review a pcb design against the tapeout checklist?
  - what does the Review button on the quest board do?
  - why does an item say not checkable, and how do I make it checkable?
  - when does a review verdict go stale?
  - how do I re-run the review for one item?
applies-to: pcb/get, pcb/put
status: active
tags: [design]
kinds: [pcb, checklist]
---

# precis-pcb-review-help — the review pass

`get {"path":"pcb/get","id":"<slug>","view":"review_items"}` returns one
entry per unchecked or stale judgment on the applicable checklists. Give
each item a fresh context. The reviewer is not the context that designed
the board. The evidence includes a fresh read-only DRC/ERC check.

Return the item's name and its `revisions` object unchanged with
`create {"path":"pcb/put","id":"<slug>","op":"verdict","item":"<name>","revisions":{},"answer":{"verdict":"pass","quote":"...","reason":"...","anchors":["U1"],"inputs":[]}}`.
Replace the empty revisions in this example with those from the item.
If the design or evidence has moved, read the item again.
`op='review'` shows the two calls.

## The walk (what each item's reviewer sees)

Each item gets one fresh-context call: the reviewer did not design the
board or extract its facts. Its evidence block:

- the current design's DRC/ERC findings — fix `netlist` ERC findings
  first (`"view": "check", "phase": "netlist"` shows them), since the
  review reads them;
- every part with its datasheet facts (`get {"path": "part/get", "id": "C…", "view": "facts"}`): per pin domain, levels and current, required
  externals, strap/address tables — or `no datasheet facts for C…`;
- the nets with their members.

Per IC the reviewer works: part facts → per pin domain, levels, current,
strap/address → required externals present and adequate → a verdict
anchored to the refdes/nets it is about.

## What gets written

- **pass / fail / n/a** — a `machine`-origin verdict, `checked_by=
  'pcb_review'`, anchors narrowed to the named refdes/nets, `evidence`
  `{reason, quote, revisions}`. A `fail` also records `correction` — the
  smallest change that would make the item pass, which the checklist row
  shows as `fix: …` and the verdict response echoes; a fail
  answer without one is refused and retried. `inputs` records `part:<C#>` (datasheet-facts
  rev) for each anchored part — every part for a whole-board verdict —
  and `margin:fixed-derating` when the reviewer used the margin policy.
- **not checkable** — a `machine`-origin verdict `not checkable` with
  `evidence` with the reason and revisions, the same anchors and
  `inputs` as a pass/fail. It is never a pass: the status line reads
  `not checkable`, evidence `missing: <reason>`, and a blocking item
  holding one keeps tape-out open (INCOMPLETE). It is a current record,
  so the item is not re-asked until the verdict goes stale like any
  other (item revised, anchors changed, or an input moves — e.g. a
  `datasheet_facts` job lands for the missing part), then reviewed again.

Read the result: `get {"path": "checklist/get", "id": "pcb-tapeout", "target": "pcb:<slug>"}`.

## Mechanical / environment checklist

To activate `pcb-mech-env`, declare the board's flex process
(`board.meta.process = 'flex-…'`), `fold_lines`, or the applicable fab
features: `bend_zone`, `stiffener`, `coverlay_opening` or `tape_mask`
(coating keep-off). These declarations are authorable through the MCP today.

Declare board conditions with
`create {"path": "pcb/put", "id": "<slug>", "args_meta": {"coating": "parylene", "enclosure": true, "environment": "outdoor"}}`.
`coating`: `none`, `parylene`, `conformal-acrylic`, `conformal-silicone`,
`potting`; `environment`: `indoor`, `outdoor`, `wet`, `submerged`;
`enclosure`: bool or a nonblank single-line string up to 120 characters.
Omitted keys keep their values. Board scripts can supply the same dict as
`Board(<slug>, meta={...})` and upload `to_batch()`.
Explicit `coating='none'`, `enclosure=False`, `environment='indoor'` do
not activate review. Legacy `flex`, `outdoor`, `wet` and incomplete
declarations still trigger it by presence. Plain rigid indoor boards have
no implicit mechanical checklist; explicit assignment still works.

The eight judgment items ask about bend zones clear of vias/parts, stiffener
support, coverlay openings ≥ pad + 0.1 mm and ≥ 0.15 mm from the next trace,
coating keep-off, test/programming access after coating, mounting and strain
relief, every part's operating temperature, and condensation/ingress.

`review_items` lists both ledgers. Read `get {"path": "checklist/get", "id": "pcb-mech-env", "target": "pcb:<slug>"}`.
The reviewer also receives board declarations, fab features, stored copper,
footprints and instance poses.
Missing geometry records `not checkable` with reason
`not checkable (gr520329): …`. Missing footprints/placements and unrepresented
assembled enclosure/access geometry cannot support a pass. A clean electrical
DRC never proves mechanical compliance.

Mechanical verdicts cover the whole board and consume `pcb:mech-env`, a
revision of its declarations, features and copper. Changing the environment
or a mask makes them stale even when no refdes or net changed.

## Staleness and re-runs

A verdict goes `stale` when its anchors change (`target changed`), the
item is revised, or a recorded input moves (`input changed: part:C…` /
`margin:fixed-derating`). The next review re-works exactly those.
Settled items are never re-asked, so a re-run on an unchanged design
costs no model call.

Human verdicts (`create {"path": "checklist/edit", "op": "verdict", "origin": "human"}`)
are kept: a stale human verdict is shown stale and re-reviewed, never
dropped. `create {"path": "checklist/edit", "op": "forget", "target": "<target>"}` retires
machine verdicts only, so the next pass recomputes them.

## Margin policy (`fixed-derating`, revision 1)

Capacitor rated voltage ≥ 2 × the working voltage for X5R/X7R, ≥ 1.5 ×
for C0G/NP0; resistor dissipation ≤ 50 % of rated power. Dielectric rank
C0G > X7R > X5R > Y5V/Z5U against the part fact's minimum. The
deterministic `passive_rating` rule (precis-pcb-check-help) applies the
same revision; a bump marks every verdict that recorded it stale.

## Cite the DB in the board script

A change argued off a review verdict keeps the evidence it rested on
in the script — `# <handle> (<why>)` on the deciding line, same
convention as every other precis-sourced number. Full convention:
[[precis-workspace-help]] §Cite the DB in the script (gr514049).

## Not here

The review proposes, it does not edit the board — argue changes with
`view='argue'` (precis-pcb-help). Part-fact extraction is
precis-datasheet-help.
