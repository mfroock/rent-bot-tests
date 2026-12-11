# System proposal — dashboard page, pointer input

The tool records nothing. The first section shows what this project draws today and what its ledger already records. Each block under "Details and counts" is a count and a choice that stays with the person who decides for this project. Nothing here reviews the product, and the drift report holds the project to a value only once it is recorded in the ledger under that person's name.

## The system this project starts with

What the shipped components draw with brand recipe `enterprise-workbench`, and what this project's ledger records. The brand recipe's values are engine defaults, not measured; counts over measured design systems are under "Details and counts".

| | Value | Where it comes from |
|---|---|---|
| Default height of controls (buttons, inputs, selects, tabs) | 36px; the other shipped sizes are 24, 28, 32, 40, 48px | the brand recipe, not measured. Not recorded; the entry under "To take it" records it. |
| Corner of buttons and the controls that share it | 3px | the brand recipe, not measured |
| Corner of inputs, selects, and textareas | the skin's corner | the skin, not measured; no brand recipe sets it |
| Corner of list rows | 2px | the brand recipe, not measured |
| Corner of cards | 4px | the brand recipe, not measured |
| Padding inside a section card and the other pattern cards | 20px | the brand recipe, not measured |
| Gap between sections | 16px | the brand recipe, not measured |
| Side margin of the page | 24px | the brand recipe, not measured |

## To take it

One entry records the default height above with the sizes around it:

```json
{
  "kind": "decision",
  "axis": "controlHeights",
  "values": [
    24,
    28,
    32,
    36,
    40,
    48
  ],
  "statement": "Default controls are 36px tall; at that default the shipped components of this StyleSeed version draw 24, 28, 32, 36, 40, 48px. Basis: engine default of brand recipe enterprise-workbench, not measured.",
  "approvedBy": "",
  "date": "",
  "source": "default-height:36; engine-default:recipe.enterprise-workbench (not measured)"
}
```

It is what `propose-system.mjs --project-root . --surface pointer --default-height 36` prints. Record it under the name of the person who decides, as "Recording" says. Recording it changes nothing that is drawn; the drift report then reads any other control height as `violates`. The other rows need no entry. Block 1 is about this same height: what it prints gives another `controlHeights` entry, and a ledger holds one project-wide decision on an axis. The blocks from 2 on are separate choices.

## Details and counts

- Corpus: run `2026-11-12`. 4 design systems measured on full product screens (2 product systems, 2 kits; 23 published demo screens), 1 more on a form fragment only. Desktop consoles at 1440 wide, the same pages narrowed to 390; no touch measurement. One system counts once.
- Project: page `dashboard` (corpus rows: dashboard) · density `compact` · brand recipe `enterprise-workbench` · ledger `.styleseed/decisions.json` (0 entries; next id `D-001`)
- Rule: a corpus value is proposed when it leads on at least 3 measured systems, on at least two thirds of the systems measured for its row, with at least 1 product system among them. Below that the counts are shown and nothing is proposed.

## 1. Control height (`controlHeights`)

**No value proposed: the measured systems split.**

- Default button height: 32px on 2 of 3 measured systems (1 product system, 1 kit); 24px on 1 (1 kit). Dashboard pages, 1440 wide. Under the proposal rule; shown as measured. Other rows: list 32px on 2 of 2 · form 32px on 3 of 4 · detail 32px on 2 of 3 · pooled 32px on 2 of 4.
- Default text field height: 32px on 2 of 3 measured systems (1 product system, 1 kit); no single value on 1 (1 kit). All page types pooled, 1440 wide. Under the proposal rule; shown as measured. With form fragments counted: 32px on 2 of 4 measured systems (1 product system, 1 kit); 40px on 1 (1 product system); no single value on 1 (1 kit). Other rows: dashboard no lead among 2 · list 32px on 2 of 2 · form 32px on 2 of 3 · detail 32px on 1 of 1.
- Also measured: Fields and buttons share one height: yes on 3 of 3 measured systems (1 product system, 2 kits). All page types pooled, 1440 wide. Default buttons under 44px: yes on 3 of 3 measured systems (1 product system, 2 kits). Dashboard pages, 1440 wide. Default buttons at least 44px: no on 3 of 3 measured systems (1 product system, 2 kits). Dashboard pages, 390 wide. A width, not touch input. One button height across a system's measured screens: no on 1 of 2 measured systems (1 kit); yes on 1 (1 product system). All page types pooled, 1440 wide.
- Depends on: input mode (this proposal is for pointer input) and density (the project says `compact`). The corpus measures neither relationship.
- Options: 32px (2 of 3, 2 of 3) · 24px (1 of 3) · 24, 28, 32, 36, 40, 48px (engine default, not measured: brand recipe enterprise-workbench: default controls 36px; the components of this StyleSeed version draw 24, 28, 32, 36, 40, 48px).
- If recorded: the drift report reads any other control height as `violates D-…`. Add the other sizes the product uses to `values` first, or record an exception later.

Entry for a default height, with the sizes around it: `propose-system.mjs --project-root . --surface pointer --default-height <px>`. Entry for a set the project brings: `propose-system.mjs --project-root . --surface pointer --entry controlHeights=<values>`

## 2. Type sizes (`typeSizes`)

**Proposed: 14px** — one part of this axis, not the whole set — from the corpus.

- Text field text size: 14px on 3 of 3 measured systems (1 product system, 2 kits). All page types pooled, 1440 wide. With form fragments counted: 14px on 4 of 4 measured systems (2 product systems, 2 kits). Other rows: dashboard 14px on 2 of 2 · list 14px on 2 of 2 · form 14px on 3 of 3 · detail 14px on 1 of 1.
- Body text size: 14px on 3 of 3 measured systems (1 product system, 2 kits). Dashboard pages, 1440 wide. Other rows: list 14px on 2 of 2 · form 14px on 2 of 3 · detail 14px on 2 of 3 · pooled 14px on 3 of 4.
- Depends on: input mode (this proposal is for pointer input) and density (the project says `compact`). The corpus measures neither relationship.
- Other options: 14px (engine default, not measured: button md 14px, input 14px from 768 wide, select 14px, table 14px).
- Before recording: this holds one value of a larger set. Add the other values the product uses with `--entry typeSizes=<all values>`; they have no measured basis here, and the entry's `source` says so.
- If recorded: the drift report reads any text size outside the set as `violates D-…`.

```json
{
  "kind": "decision",
  "axis": "typeSizes",
  "values": [
    14
  ],
  "statement": "The text field text size and the body text size are 14px. Basis: text field text size 14px on 3 of 3 measured systems, body text size 14px on 3 of 3 measured systems (all page types pooled and dashboard pages, corpus run 2026-11-12).",
  "approvedBy": "",
  "date": "",
  "source": "corpus:2026-11-12#field.textSize+text.bodySize@all/1440,dashboard/1440"
}
```

## 3. Corner radius (`radii`)

**No measured basis.**

- Also measured: Fields and buttons share a corner radius: yes on 2 of 3 measured systems (2 kits); no on 1 (1 product system). All page types pooled, 1440 wide.
- Depends on: the brand recipe (the project says `enterprise-workbench`). The corpus measures no such relationship.
- Options: 2, 3, 4px (engine default, not measured: brand recipe enterprise-workbench: control 3px, inset 2px, surface 4px).
- If recorded: the drift report reads any other radius as `violates D-…` (999 stands for a pill).

Entry for a chosen value: `propose-system.mjs --project-root . --surface pointer --entry radii=<values>`

## 4. Table row height (`tableRowHeights`)

**No measured basis.**

- Depends on: input mode (this proposal is for pointer input) and density (the project says `compact`). The corpus measures neither relationship.
- Options: 40px (engine default, not measured: table header cell 40px; body rows have no fixed height).
- If recorded: the drift report, run with `--structure`, reads any other table row height as `violates D-…`.

Entry for a chosen value: `propose-system.mjs --project-root . --surface pointer --entry tableRowHeights=<values>`

## 5. Spacing unit (`spacingBase`)

**No measured basis.** The corpus has no row for this axis yet.

- Depends on: density (the project says `compact`). The corpus measures no such relationship.
- Options: 4px (engine default, not measured: every step of the starting scale in rule CRAFT-spacing-scale is a multiple of 4).
- If recorded: the drift report reads a screen whose measured spacing base differs as `violates D-…`.

Entry for a chosen value: `propose-system.mjs --project-root . --surface pointer --entry spacingBase=<values>`

## 6. Primary actions per section (`primariesPerSection`)

**No value proposed: the measured systems split.**

- At most one primary action per section: yes on 2 of 3 measured systems (1 product system, 1 kit); no on 1 (1 kit). Dashboard pages, 1440 wide. Under the proposal rule; shown as measured. Other rows: list yes on 2 of 2 · form yes on 4 of 4 · detail yes on 2 of 3 · pooled yes on 3 of 4.
- Options: 1 (2 of 3).
- If recorded: the drift report, run with `--structure`, reads a section with more primary actions as `violates D-…`.

Entry for a chosen value: `propose-system.mjs --project-root . --surface pointer --entry primariesPerSection=<values>`

## Measured systems

AWS Cloudscape (product system, 8 screens) · Ant Design Pro (kit, 10 screens) · shadcn/ui (kit, 2 screens) · GitHub Primer (product system, 3 screens) · IBM Carbon (product system, 1 form fragment only). Published demo screens, measured 2026-11-12. Per-system values are in the StyleSeed repository, with that run.

## Recording

Append the entries the person chose to `.styleseed/decisions.json` (a JSON array; create it when missing), give each the next `D-` number, and fill `approvedBy` with the name the person gives and `date` with today's date. An entry with an empty name does not compile. Then resolve again; the bundle lists the entries under "Project decisions" and the drift report measures against them.
