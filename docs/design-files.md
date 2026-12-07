# A pcb design as files

A design is a set of named documents. On disk that is one directory per
design under a root, named by the design's slug. This page says what the
documents are; `src/precis_pcb/data/design-files.schema.json` is the schema,
and `precis_pcb.design_files` reads and writes the form and checks every
document against that schema. `examples/designs/blinky` is a worked design;
`examples/designs/make.py` is how it was made.

In 0.4.0 a live design has one readable JSON document, `<slug>/design.json`.
Its store versions are the undo list. The loader reads this layout. A named
design in the earlier layout needs conversion before it can be loaded.

## Shared catalogue footprints

The reserved `pcb-catalog` namespace holds one shared document per part.
For example, `pcb-catalog/footprints/c123.json` holds the footprint for
`C123`. Document names require lowercase letters. The row preserves the
C-number, pads, pin map, courtyard, centroid, holes, graphics, raw and
escape data, KiCad text, 3-D reference, source and fetch time. A footprint
write checks the previous document revision. The host assigns no design
record to this namespace. Both `export-files` and `convert-designs`
skip it because they operate on designs. A design's own pinned footprint
data travels with its `design.json`.

## The documents

| Document | What it is | Who writes it |
|---|---|---|
| `<slug>/design.json` | Form 1 object with required `form`, `board` and `placement`. Optional members are `script`, `trace`, `routes`, `footprints` and `parts`. Absent members are omitted. | the author and design operations |
| `<slug>/profile.json` | Derived mechanical geometry for structural-engineering readers. | `put` with `op='mechanical'` |
| `<slug>/checks/<n>.json` | One check run each: its findings, the revision they judge and which routes were present when they ran. | the checker |
| `<slug>/snapshots/<n>.json` | Resolved netlists. | the netlist resolver |
| `<slug>/notes.jsonl` | Design notes, one JSON object per line. | people and agents |
| `<slug>/log.jsonl` | Exported events and one JSON line per accepted write, including undo. | the converter and design operations |
| `<slug>/runs/...` | Job run records and their artifacts. | the job |
| `<slug>/order.json` | Optional. The record of an order placed with a fabricator. | the order operation |
| `<slug>/archive/...` | Optional. What the design had where it lived before and the form gives no meaning. Kept, not read. | the export |

Anything else under `<slug>/` is not part of the form and is left alone:
`out/` with the fabrication files, a README, what a tool keeps there.
`<n>` is a number written with four digits (`0001.json`); the order of the
numbers is the order of the runs.

Within `design.json`, `board` contains the authored batch. The keys of a
`components[]` row that are its pose (`x`, `y`, `rot`, `layer`, `fixed`)
belong to `placement`. `split_batch` and `join_batch` go between the two
and are each other's inverse. `max_travel_mm`, `edge_mate`, `group` and
the other placement constraints stay in the board's component rows.

The optional `script` is the text of `main.py`. Each JSON member holds
the complete value of its corresponding 0.3 document, including its own
`form` where that document had one. The `footprints` member holds the
catalogue footprint cache returned by `view='footprints', format='json'`.

## The trace member

The trace is the document that `precis_geom.trace_schema` writes, including
its own schema version, run information and list of frame objects.
`view='frames'` uses it to show which call made a part or net. The export
takes the newest readable trace matching `batch.meta.generated.trace.root`
from the job named by `run_job`, or from the design's own record when
`run_job` is absent or null. A null root selects the newest readable trace.
If the board names no trace or no stored trace matches, the member is absent.

## Revision

The revision of a design is the SHA-256 of the canonical JSON of
`board`, a newline, and the canonical JSON of `placement`.
When `trace` is present, another newline and its canonical JSON follow.
Canonical JSON is sorted keys, no spaces, non-ASCII characters as
themselves: the form `precis_geom.pcb.canonical_json` writes. The revision
is taken of the content, so it does not depend on how a document is spelled
at rest or on which store holds it.

Derived documents name what they belong to:

- `profile.json` has `for`, the design revision used to compute its geometry.
- `routes` has `for`: the revision it was computed for.
- A check has `for`, and `routes`: the SHA-256 of the canonical JSON of the
  `routes` present when it ran, or null when there were none, whatever
  the scope of the check.

A derived document is stale when what it names is not what is there now. A
`for` of null is stale: unknown is not current. `Design.stale()` lists the
stale entries (`profile.json` for the mechanical profile, `routes.json` for
the routes member, and `checks/<run>` by the name of the run). The writer
submits `design.json`, its side documents and the
log in one store unit. A directory replaces whole files in order, with
the log last. A process interrupted between files can leave a derived
document stale.

The fold lines are in `board` and so of the revision: they say what
the board is. `order.json` is not of the revision: an order is placed for a
board and does not change it. Nothing under `archive/` is of the revision.

Every write says what it replaces. `write_design(store, design, expect=...)`
takes `ANY` (whatever is there), `None` (the design must not exist yet) or
the revision the stored design must be at; otherwise it raises
`RevisionConflict` and writes nothing.

With a revision, each document is also expected in the state it was read
in. `load_design` keeps the store's revision of every document it read
(`Design.stored`), and the write is refused when one of them was changed,
added or removed since, also one the revision does not cover: a second
check run, other routes. Of two writers that loaded the same design one is
refused, whatever they changed. The one refused loads again. A design that
was built and not loaded is compared with what the store has when the
revision is checked.

## Each document

The schema file has one entry per document and says which keys are required
and which are allowed. In short:

- **`board`**: `form`, `title`, `batch`, and optionally `phase` (the
  phase the author claims: `netlist`, `placed`, `routed` or `fab`; absent
  when the phase is derived), `fold_lines` (a list: the lines a flexible
  board folds along; absent when it has none) and `board_meta` (an object:
  what the board row says of the board beside the batch, such as the
  fabrication `process`, `placement_sides` and `stackup_preset`; absent
  when there is nothing), and optionally `generated`: a map by generator
  name to `{version, refdes, ledger, features, measures}`. These are the
  stored output of the recipe: features whose `note` is `generator:<name>`
  and measures whose `meta.generator` is the name, in batch row shape.
  This output is in the revision. The batch has `components`,
  `nets`, `connections` and, when the design has them, `features`,
  `planes`, `footprints`, `net_classes`, `roles`, `generators`, `measures`,
  `meta`, `profile`. No other key is allowed. What is inside a component, a
  net or a feature is the contract of `put(kind='pcb')` and is not repeated
  in the schema. `put` takes every one of these sections; `planes` since
  the release after 0.1.0, which read the batch without it.
- **`parts`**: `form`, `parts` (a map by part number to
  `{description, params, basic}`), `missing` (the catalogue part numbers
  the design uses that the catalogue did not have). Like `footprints`
  it is not of the revision and has no `for`. The reader uses it for
  `part_description`, `part_params` when present, and `extended_part` (not
  `basic`). A design authored without this document gets null description,
  no parameters and false extended status.
- **`placement`**: `form`, `poses` (`{refdes: {x, y, rot, layer,
  fixed}}`, millimetres and degrees; `fixed` is the lock, for example
  `both`), `fixed_copper` (a list of copper rows), and optionally
  `last_place` (the summary of the last placer run). A pose for a refdes
  that `board` does not have is an error. A fixed copper row is
  `ctype`, `layer`, `net`, the fields of its geometry beside them, and
  `generator_name`, `generator`, `generator_version` (what made the row:
  an import or a generator of the batch), `envelope`, `meta` and
  `fixed_id` (the name a finding of a check uses for the row).
- **`routes`**: `form`, `for`, `routes` (per net: its status and what
  the router recorded; a net that is not listed is unrouted), `copper` (the
  copper rows the router produced), `planes` (the planes it assigned), and
  optionally `last_route` (the summary of the run). In form 1 each net may
  also have a `note` with the router's reason for its status. Older records
  can omit it. The topo route summary uses it to count dangling nets separately.
- **`profile.json`** holds the geometry from `view='mechanical'` plus two
  required fields. `form` is the integer 1 and `for` is the 64-character
  lowercase hexadecimal design revision ("The design revision": SHA-256 over
  the canonical JSON of the `board`, `placement` and, when present, `trace`
  members of `design.json`, joined by newlines; not the store revision of
  `design.json`, which also covers routes, footprints, parts and the
  script). `units` is the string `"mm"`.
  All coordinates, lengths and heights are numbers in millimetres.
  - `thickness_mm` is the board thickness (the mechanical export uses 1.6 mm).
  - `outline` is an ordered array of `[x, y]` points in board coordinates.
    The export uses the outline feature when present and otherwise a bounding box.
  - `holes` is an array of objects with numeric `x`, `y` and `diameter`.
    These are the routing model's mounting holes, including footprint holes
    transformed to each placed part's board coordinates.
  - `blocks` is an array of placed parts with string `refdes` and `layer`,
    numeric `x` and `y`, and the part's resolved keep-out height:
    `height_mm` (a number), `height_from` (`"user"`: the part's own
    height, set on it or stamped from its catalogue part; `"package"`:
    the package-height table's row for its footprint; `"fallback"`: the
    table's largest value, for a footprint no row matches) and
    `height_source` (the table row's note, null for `"user"`). A reader
    takes the height as given; it does not need the table.
  - `keepouts` is an array of objects with `poly` (an ordered array of
    `[x, y]` points), `layers` (an array of strings) and `reason` (string or null).
- **`checks/<n>.json`**: `form`, `for`, `routes`, `run` (the run's name),
  `phase`, `scope`, `pads_only`, `at`, `findings` (a list of objects).
- **`snapshots/<n>.json`**: `form`, `content_hash`, `pins`, `prior`, `meta`,
  `at`.
- **`notes.jsonl`**, each line: `name`, `kind`, `body`, and optionally `re`
  (the note it answers), `about` (handles), `origin`, `at`.
- **`log.jsonl`** holds exported events and operation records. Every new
  operation supplies `op`, `at`, `before` and `after`. The latter two are
  design revisions. Creation has `before: null`. A write that produces
  a design version also records `version`, the store digest of
  `design.json`. Older lines can carry a proposing handle in `turn`. The optional `check_stamps` maps each
  affected run to its original `[for, routes]` stamps. A catalogue footprint
  replacement keeps its old check stale across undo. Log lines survive undo.
- **`order.json`**: `form`, `jlc_order` (an object: what `op='order'`
  recorded when the board was ordered).
- **`archive/...`**: each a JSON object with `form`; see "The archive".

Times are ISO 8601 with a zone offset.

## History and undo

`history` lists the store versions of `design.json` since the most recent
deletion, newest first. Version numbers start at 1. Each row gives the
operation recorded for that occurrence of the digest, its time and its
author where known, the full version digest, and its before and after design
revisions and stale check stamps where recorded. The newest
version is current. Publishing the mechanical profile, checking, adding a
note or snapshot, and placing an order append log facts without creating
a design version. Changing routes can create a version at the same design
revision.

`undo` restores the preceding version. `undo to=3` restores version 3.
Both restore the entire document, including optional members, and append
an `undo` line in the same unit. The restore becomes the newest version.
The mechanical profile, check runs, snapshots, orders, notes and job artifacts
survive. Undo reprojects check freshness from the recorded stamps when applicable.
A directory store has only its current version and refuses undo.

## The archive

`<slug>/archive/` holds what a design had where it lived before and what
the form gives no meaning. `load_design` does not read it, `write_design`
does not touch it, and the revision does not cover it.
`write_archive(store, slug, documents)` replaces it whole. It is there so
that nothing is lost when the database a design came from is gone; it is not
there to be worked with.

The export writes these:

| Document | What it holds |
|---|---|
| `archive/rows/<table>.json` | `table`, and `rows`: every row of that `pcb_` table that belongs to the design, live and retired, with every column, as PostgreSQL's `to_jsonb` gives it (a time is ISO 8601 text). One document per table in which the design has a row. |
| `archive/history.json` | What `precis.design.history` holds of the design: `revisions` (each with its operations), `checkpoints` with their payloads, `branch` (the record of the branch the design is), `branches` (those made off it) and `envelope_revisions`. Absent when there is none of them. |
| `archive/ref.json` | `ref`: the design's row in `refs`, as the store gives it. The archived rows name it by `ref_id`. |
| `archive/events.json` | Of a retired design only: `events`, the events precis recorded for it, oldest first, each as a line of `log.jsonl`. Absent when there is none. |

The archive includes retired rows, netlist snapshots before the latest,
every id and every time. The database export also keeps the route status
notes there. The rows of the live design are there a second
time.
That is the price of a copy whose completeness is a list of columns and not
an argument: `export_files.NOT_EXPORTED` names the columns of `pcb_` tables
that go to no document, each with the reason, and it is empty. A test holds
the archive against the tables and columns the database has, so a table or
a column that is added later is either exported or named there.

Not in the archive, because they are not in `pcb_` tables: what precis keeps
about the ref of a design in its own tables (tags, links to other refs,
jobs), and the rest of the part catalogue (the facts the graph reads are in
`parts`). The events of the design are in `log.jsonl`. The export leaves out
older construction traces and traces from runs the board does not name.

### A retired design

A design that was deleted in the database is exported as its archive alone:
`<name>/archive/` and no document of the form. There is no `design.json`, so
`list_designs` does not list it and `load_design` says there is no such
design. `archive/ref.json` holds the time it was deleted (`retired_at`), and
`archive/events.json` its events. The delete is among them: `agent/deleted`
with the reason when one was given, else `db/retired`, which the database
records itself.

The form has nothing to say of it. Deleting a design retires its ref and, in
the same transaction, every row of `pcb_instances`, `pcb_components`,
`pcb_nets`, `pcb_measures`, `pcb_features` and `pcb_notes` that was live;
the readers of a design then give an empty one. The archive has every row.
The rows the delete retired carry the `retired_at` of the ref, a row that
went before carries an earlier time, and the other tables are as they were.
So the design as it was when it was deleted is in the archive. Nothing here
reads it back.

The name in the files is the slug. In the database a design that is made
later under the name of a deleted one takes the slug, and the deleted one
has none: it is written as `retired-<ref id>`.

When the files hold an earlier export of the same design, from when it
lived, its documents of the form are removed
(`design_files.remove_design`, `design.json` first) and every other document
under the name stays. When they hold a design of that name that is not an
export of it, the retired design is reported as not written and that design
is left as it is.

## The store

The form is written against an interface, `mcp_dispatch_store.DocumentStore`,
and not against a file system:

- A document has a name: a relative path (`blinky/checks/0001.json`). A
  segment starts with a lower-case letter or a digit and holds lower-case
  letters, digits, `.`, `_` and `-`. No capitals: two names that differ only
  in case are one file in a directory of macOS or Windows. The name of a
  design is the first segment, so a design is named by the same rule.
- The name of one document is not a directory of another's: `a` and
  `a/b.json` are not both documents. A write that would make it so is
  refused (`BadName`) by every store, also by one that could hold both, so
  that any set of documents can be written to a directory. The name is
  compared with the documents that are there before the unit, also with
  one the unit removes, and with the other names the unit writes: putting
  `a/b.json` where `a` was takes two units.
- A document is JSON or bytes, and the name says which: a name that ends in
  `.json` is a JSON value, every other name is bytes.
- A document's revision is the lower-case hexadecimal SHA-256 of its bytes.
  For JSON it hashes the UTF-8 bytes of the canonical value, with no byte
  order mark or trailing newline. The module text gives the exact spelling.
  For example, changing the order of object keys keeps the revision, while
  changing `1` to `1.0` gives a different revision.
- `read(name)` gives the current content and revision together.
  `read(name, revision)` gives that state if the store holds it for that
  name, and raises `DocumentMissing` otherwise.
- `versions(name)` lists states newest first. Each has a revision, a UTC
  time and an author when known. A store with `history` records a removal
  with revision `None`. Writing the same revision twice in succession
  gives one entry. Writing A, B and then A gives three. A name never
  written has an empty list.
- `restore(name, revision, expect=...)` writes a held revision again and
  returns it. Restoring the current revision just checks the expectation.
  A removed document can be brought back with `expect=None`.
- Every write, delete and restore says what it expects to replace (`expect=`,
  which has no default): a revision, `None` for "must not exist yet", or
  `ANY`. It is refused (`RevisionConflict`) when the document is in another
  state.
- `apply(changes)` makes writes, deletes and restores as one unit. Everything
  is checked before anything is changed, so a unit that is refused changes
  nothing. A store says with `atomic` whether a unit also survives the
  death of the process whole or not at all.
- The operations are `names(prefix)`, `revision`, `read`, `read_json`,
  `read_bytes`, `write_json`, `write_bytes`, `delete`, `versions`, `restore`
  and `apply`. Even `notes.jsonl` and `log.jsonl` are replaced whole.

Two stores are written. `DirectoryStore` keeps each document as a file under
a root and is not atomic: the files of a unit are replaced one after the
other, under a lock; a writer that waits more than 30 seconds for it gives up
with `TimeoutError`. A file there whose path is not a legal name (a
`README.md`, a file that starts with a dot) is not a document: it is not
listed and it is left alone. A name that is a directory there cannot be
written, whatever the directory holds. Its `history` is false. It lists
only the current file, with its modification time in UTC and no author,
and gives an empty list after removal.

`MemoryStore` keeps all states for its lifetime. Each unit records one
time for all its changes, with an optional author. It is the working copy
in which `round_trip(design)` writes a design and reads it back to check
that it comes back as it went in. A store over records of a database (a JSON value or a
blob per record, the record's hash as the revision, a unit in one
transaction) fits the interface and is not written here.

The interface is meant to be the same in every package that keeps
documents; it is the package `mcp-dispatch-store` (MIT, standard library
only), with a memory store, a directory store and the contract as one
function, `mcp_dispatch_store.testing.check_store(make, api)`: `make()`
gives a fresh, empty store and `api` is the module with `ANY`, `Write`,
`Delete`, `Restore`, `Document`, `Version` and the four errors.

On disk a JSON document is written with sorted keys, one member per line,
and a list or an object on one line when it fits in 100 characters, so that
a diff shows what changed. Its revision is taken of the value: editing the
file without changing the value changes nothing. A file is replaced by
writing a temporary file beside it and renaming it. Names that start with a
dot are not documents.

## Commands

```
python -m precis_pcb.design_files from-script SCRIPT --root DIR [--slug NAME] [--title TEXT]
python -m precis_pcb.design_files show [SLUG] --root DIR
precis pcb export-files ROOT --from SOURCE [--force] [SLUG ...]
```

`from-script` writes the script, board and placement into `design.json`,
including the footprint cache when the script has one beside it. The design goes through a store in memory first (`round_trip`). `show` loads a design, checks every document against the schema
and says what the design holds and what is stale; without a slug it lists
the designs. Neither needs precis.

`export-files` copies every current document of each selected design from
the directory store SOURCE into ROOT, keeping its name. Without slugs it
copies all designs, including archived designs. Use `--force` to replace
an existing copy. Unrelated files in its directory stay in place.

### Convert a 0.3 directory store

```
precis pcb convert-designs --from SOURCE --to DEST [SLUG ...]
```

With no slugs the converter selects all old designs. It validates each
design and the documents its current head names before writing anything
for that slug. It copies an existing `profile.json`, checks, snapshots, notes,
orders, runs and archive documents, preserves the existing log bytes and appends a
`convert` line. The line has `at: null` and `before: null`, so converting
the same input gives the same output. Its `after` is the source design
revision. Conversion creates the first destination version. The source
and its old heads stay in place. A refusal prints `FAIL <slug>: <reason>`
and conversion continues. Each success prints `PASS <slug>`. Any failure
makes the exit status nonzero.

### Exports made by 0.2 and 0.3

The earlier exporter mapped database rows to documents as follows.

| In the database | In the files |
|---|---|
| the design as `put` took it (`board_script.board_batch`), without what a run derived | `board.json`, and the poses in `placement.json` |
| the authored phase (`op='phase'`) | `board.json`, `phase` |
| the fold lines of the board row | `board.json`, `fold_lines` |
| every other key of the board row's `meta` (`process`, `placement_sides`, `stackup_preset`, …), unless the batch's `meta` holds the same key with the same value | `board.json`, `board_meta` |
| the record of an order (`jlc_order` in the board row's `meta`) | `order.json` |
| the fixed copper, each row with the name, the kind and the version of what made it, its envelope and its `meta` | `placement.json`, `fixed_copper` |
| the summary of the last placer run (`meta.last_place`) | `placement.json`, `last_place` |
| the newest matching `ws_trace` on the record named by the board | `trace.json` |
| the catalogue footprints of the parts used | `footprints.json` |
| catalogue description, parameters and Basic flag of the parts used | `parts.json` |
| stored generator version, refdes and ledger, and its features and measures | `board.json`, `generated` |
| the route sketch of each net the router touched, the router's copper, the planes it assigned (marked `source`), the summary of its last run (`meta.last_route`) | `routes.json` |
| each recorded check run with its findings | `checks/<n>.json`, oldest first |
| the latest netlist snapshot | `snapshots/0001.json` |
| the live design notes | `notes.jsonl` |
| the design's events | `log.jsonl`: `op`, `source`, `at` and the payload; `before` and `after` are not known |
| every row of every `pcb_` table of the design, live and retired; its history in `precis.design.history`; its ref row | `archive/` |
| a design that was deleted: the same, and its events | `archive/` alone, under its slug, or under `retired-<ref id>` when a later design took the slug |

### What the batch carries of a part

The row of a part in `batch.components` has what a put stored for it and
what the operations wrote on it since:

| Key | Written by | Read by |
|---|---|---|
| `frame` (optional) | the script run that made the part | the frames view |
| `polarized` (true or false) | a put | the silk's pin-1 mark, the polarity rules of the check |
| `supply` | a put | the bill of materials and the other exporters |
| `pad_overrides` | `op='pad'`: a pad moved, resized, re-drilled, removed or added, and the holes of the footprint | everything that places the part's pads: the check, the router, the fabrication files |
| `label_spot` | `op='move'` | the silk |
| `fixed_side`, `group_fixed` | `op='move'` | the placer |

The export writes the maker binding in `board.json` on the row in
`batch.components` for that refdes. It uses `pcb_instances.meta.frame`,
falling back to `pcb_components.meta.frame` when the instance has none.
An unbound part needs no field. A net carries its binding on its row in
`batch.nets`. The export keeps `pcb_nets.meta.frame` in `meta.frame`, and
the reader also accepts the `frame` field that a script writes.

A role in `batch.roles` has its `fanout` when that is not 1 (null: any
number), and a design-local footprint in `batch.footprints` its `note`.
`put` takes each of these keys for a new part and judges it by its shape,
as the operation would have; for a part that is there it keeps what the
part has and names the key in its reply. `put` takes `roles` as the list
it always took and as the mapping by name that a batch has.

So the batch of the documents, put under another name, gives the rows the
design has. The test of the export compares them table by table and column
by column, without the numbers the database gave the rows and without the
times (`test_a_design_put_back_from_its_export_has_the_same_rows`). It
names what the batch leaves out, and the archive has each:

| Not in the batch | Why |
|---|---|
| `pcb_instances.room_id` | It names a feature by its database id, and a feature has no name in a batch. No engine reads it. |
| `pcb_components.courtyard`, `centroid` | A snapshot on the component that no engine reads: courtyard and centroid come from the footprint. A put stamps the catalogue's again. |
| a row of `pcb_features` with the type `plane_net` | A put files a `plane_net` feature of a batch as a row of `pcb_planes`. A row of `pcb_features` with that type is from before it did: it has no column for the net, pours nothing, no engine reads it, and a put refuses a `plane_net` feature that names no net. |

The verdict of a design-local footprint against the catalogue's
(`local_fp_lcsc`, `local_fp_diff` in an instance's `meta`) is not in the
batch either: a put works it out again. It is worked out from two things
the files have, the footprint in `board.json` and the catalogue's in
`footprints.json`. No check reads it, and nothing that runs on the files
does.

A measure can name a feature by the number the database gave it
(`{"feature_id": n}`), and a feature has no number in the files. The export
writes the point of the feature in its place (`{"point": [x, y]}`), which
is what every engine reads such an operand as: a feature does not move. So
a put of the batch stores the point where the design had the number. A
measure that names a feature that is not there resolves to nothing in the
database; it is not in `board.json`. In a design written by hand a measure
names the point. A `feature_id` there names no feature: the reader of the
files numbers its features itself and must not take the number for one of
its own.

`log.jsonl` of an export holds the events precis recorded for the design,
and that is little: the plugin writes an event only when a design is
deleted, so the document holds what the core recorded (a job that ran, a
change of the ref) and is often absent. It is not the history of the design.
What history there is, the operations of the design chat and their
checkpoints, is in `archive/history.json`.

After each design the command prints its revision and, when there is
something to say, lines for `generator behind: <name>, stored version N,
code M` (one per generator behind the code), `not in board.json:` (live
rows the batch does not carry: `plane_net` rows of `pcb_features`, measures
that name a feature that is not there; the archive has them), `stale:` (the
derived documents that do not describe the design as exported) and `not in
the files:` (a `pcb_` table the export does not know). The last is not printed
for a database of the schema this package has; it is there for a schema
that has grown past it. For a retired design it prints `retired: its archive
only` where the revision would be. The last line counts the designs written,
the retired designs written as their archive, and those not written.

The export reads a design with many statements, not in one transaction. It
takes the database's revision of the design before and after, and a design
that changed in between is reported and not written.

Before anything is written the design goes through a store in memory and
back, and the documents that come back must give the batch the database
gave (`export_files.stored_batch` joins the poses in and puts the derived
planes and the two run summaries back). A design that does not is reported
and not written; the command goes on with the next and ends with a non-zero
status.

The database has one state of a design, and its routes are the routes of
that state, so the export stamps `routes.json` with the revision of what it
exported. A check run is stamped only when the database says it is fresh
(`pcb_drc_run_freshness`); a run the design has moved on from gets `for:
null` and reads as stale. Every fresh run names the routes present at
export, whatever its scope. A check becomes stale when routes appear,
change or disappear, including a check made before any routes existed.

Rows that the database gives in no order (copper, fixed copper, planes) are
written in the order of their canonical JSON, so a design that has not
changed exports to the same documents and the same revision. The revision
of the files is not the revision the database keeps for a design
(`pcb_design_revision`, a hash over its rows): neither can be computed from
the other.

## Working on a design in files

`precis_pcb.design_ops` does one operation on a design in a store: it loads
the design, changes it, and writes it back naming the revision it read, so
a design that was changed meanwhile is not overwritten
(`docstore.RevisionConflict`). It reads and writes no database. Each
accepted change appends a line to `log.jsonl`.

```
python -m precis_pcb.design_ops --root DIR SLUG OP [KEY=VALUE ...]
```

`design_ops.run(store, slug, args)` is the same from Python, on any
`DocumentStore`; `args` is what `put(kind='pcb')` takes for the operation,
with `op` in it. A change returns a `Done` with its report and the design
revisions before and after. `history` returns the report as text.

| Operation | Arguments | Changes |
|---|---|---|
| `move` | `refdes` and any of `x`, `y`, `rot`, `side`, `fixed`; or `moves`, a list of `{refdes, x, y, rot}` | `placement` |
| `plane_net` | `layer`, `net`, optionally `priority` | `board` (`batch.planes`) |
| `class_rules` | `name`, `rules` | `board` (`batch.net_classes`) |
| `profile` | `profile` | `board` (`batch.profile`) |
| `phase` | `phase`, or null to withdraw the claim | `board` (`phase`) |
| `place` | optionally `seed`, `iters`, `groups` | `placement` (the poses, `last_place`) |
| `route` | optionally `hv_weight` | `routes` |
| `rip` | `net` | `routes` |
| `check` | optionally `phase` | a new document under `checks/` |
| `history` | optionally `limit` (default 20) | shows the latest changes |
| `undo` | optionally `to` (a change number) | restores a version of `design.json` and logs the undo |

The first six change the revision. By the rule of the form `routes`
and the checks of the revision before are then stale; nothing is ripped,
because nothing has to be: `route` and `check` read `routes` only when
it is of the current revision. `route`, `rip` and `check` leave the
revision as it is, unless the router had to push a part to make room: then
the poses it reports are written and the routes are of that revision.

A `move` is judged as the database judges it (`optimize.pose_delta`): a
conflict the move adds or deepens refuses it, one that stood before does
not. A part that a generator made is not moved alone; its fixed copper
would have to move with it, and that needs the database.

`place` runs the anneal of the offline kernel and `route` its router, on
the board as `placement` places it, with the plane assignments
applied. `check` calls `check_run.run` through `design_reader.DesignReader`,
with ERC enabled: the same electrical rules, geometry, measures, board
furniture and delta against the previous phase baseline as the database.
The scope is `netlist`, `placed` or `full`; an explicit netlist check also
works before placement. Only current routes supply derived copper and
planes; fixed copper remains visible when routes are stale. A recorded
check appends a document and the caller writes the design with `expect=`.

What the reader gives differently from the database is listed, each with
its reason, in the test that holds the two together
(`test_design_reader_matches_every_store_read_and_check_phase`,
`_READER_DIFFERENCES`). In short:

- The numbers of the design, its board, a feature, a measure and a
  snapshot are the reader's own, and times are text.
- The graph has no room of a part (`room_id` names a feature by its
  database number; no engine reads it) and no verdict of a design-local
  footprint against the catalogue's (`local_fp_lcsc`, `local_fp_diff`; no
  check reads it).
- A measure that named a feature by its number has the point of the
  feature (see above), and a measure stored in the builder's spelling
  (`near`, `apart`, bare names of parts) reads in today's (`proximity`,
  `separation`, `{"instance": ...}`), as the kernel reads it. Its strength
  is as stored: a gauge stays a gauge.
- Copper is in the order of the documents. The database gives it in no
  order, and the checker names the two nearest points of a clearance and
  the witnesses of a split net in the order of the rows. With the copper in
  one order the findings of the two are the same word for word.

The kernel builds the board from the batch of `board` with the poses
and the fixed copper of `placement`; the keys of `board_meta` are laid
over the batch's `meta`, where the kernel reads what the database reads off
the board row. From a part's row it reads the pad overrides, the two locks,
the label spot, `polarized` and `supply`, as the engines on the database
read them off the instance. When `generated` names a recipe the kernel
adds its stored features and measures and leaves that recipe out of the
expansion list. Other recipes expand as before. `batch()` itself is
unchanged, so putting it back still expands generators as a put always did.
`move` does not set `max_travel_mm`,
`label_spot`, `fixed_side` or `group_fixed`: they are keys of the part's
row in `board` and are changed there.

## The PCB handler

PCB supplies `precis_pcb.host.NAMESPACE`. Its host gives it
`documents(*, tx=None)` for that namespace, including the design numbers
and search. A call without a host raises `BadInput`. The hub's store or
job context supplies other records. PCB calls `part_ref_id(lcsc)` for a
part's number and `get_ref(kind="part", id=number)` for its record.
It reads selection decisions through `links_for` and `get_ref` and
resolves linked datasheets through `fetch_refs_by_ids`. Where a link
requires a new part record it calls `ensure_part_ref`.

A write validates the loaded design and publishes the documents and log
in one unit. An unchanged operation skips the write. A saved note and a
recorded check each add a log line even at the same design revision.

- `put op='place'` validates the request and returns a JSON block with
  `operation="pcb_place"`, `design` (slug) and `params` (design number
  and placement options). The coordinator submits that work.
- `get view='review_items'` returns a JSON list of open judgments on
  `pcb-tapeout` and applicable `pcb-mech-env`, each with `item`,
  `evidence` and `revisions`. Evidence includes a read-only DRC/ERC check
  on the loaded design. The coordinator gives each item a fresh
  context. The reviewer is not the context that designed the board.
  `put op='verdict'` accepts `item`, the returned `revisions` and an
  `answer` object with `verdict`, `reason`, `quote`, `anchors` and
  `inputs`. A fail requires `correction`. Stale evidence is refused by
  item name. `put op='review'` renders the two calls.
- `get view='argue' question=<name>` returns the open question with
  its resolved handles, DRC findings, measures and part distances.
  `put op='note'` takes `kind` (question or answer), `body`, optional
  `re` (note name) and `about` (handles). It returns the new note name.
- An authoring put lists the C-numbers missing a datasheet or extracted
  facts. `put op='datasheets'` returns that list, including an empty
  list when all parts have both.

`put` with `op='mechanical'` publishes `<slug>/profile.json`
and a `profile` log entry in one store unit. An identical document at the
same revision skips the write. Passing a named fabrication `profile` to
the operation still sets the board's fabrication rules.
A stored mechanical profile is stale whenever its `for` differs from the
current design revision, including after an undo to a different revision.
The design summary and mechanical export response give the refresh call
when the document is missing or stale.

The following differences are relative to 0.3.

- An EasyEDA update compares the source with the loaded import, commits its parts, poses, rules, footprints and provenance in one `put`, and reports matched, merged and new nets and orphaned pads.
- `board_batch(store, slug, host=host)` reads the batch, pins, footprint geometry, rules, environment and current planes into an annotated script batch.
- The `pcb_loop` widen stage publishes changed derived power copper in `routes` with its two DRC runs in one `route` unit. An already-wide route writes nothing.

What it does differently from the database:

- Only routes stamped for the loaded design revision are eligible for widening.
- A legacy hole measure keeps its fixed point when the hole moves onto its footprint. The warning identifies the metric, point and part.
- Script provenance uses `refdes='R1'` and `net='GND'` in the positions occupied by `instance_id=<row>` and `net_id=<row>` on the database. The board and catalogue part handles still come from their records.
- A design's number is the host's. A design put under the slug of a
  deleted one is a new thing with a new number, and no tag or link of the
  old one comes back with the name.
- `delete` removes the documents of the form. Their earlier versions and
  the archive stay in the store. The host retires the thing when
  `design.json` is gone; a reason goes to the host's store as the event
  `agent/deleted`.
- The search card is the host's, made from what `describe` gives. The
  handler neither refreshes nor drops it.
- `fork` copies the design and its outbound links and adds
  `derived-from`. It does not copy the authors, the provider or the
  ownership of the record, nor the creation time and the trust of a
  copied link. The counts it reports leave out retired rows, older
  snapshots and empty route rows.
- `pin_remove` of a pin that was removed before the kept history answers
  as for a pin that never was there.
- A `move` that names a room by its database number is refused.
- Copper is in the order of the documents (see above), so a check lists
  the witnesses of one finding in that order.
- Made anew on every run, and so never the database's: the run and the
  times of a check, the time of a fork, the time an order went to the
  cart, the number of a job, the numbers of fixed copper.
- Tags, links, events, checklist items with their assignments and
  verdicts, job records and part records are read and written in the
  host's own store.
- The manifest of a topo run names its board by a hash over the graph
  the job read. That graph has the number of the board row on the
  database and the design's number on documents, so `board_hash` and the
  `run_hash` over it differ between the two for the same design. A run
  made on the database keeps the hashes it has.

A job given a host finds its design by number and works on its documents.
`pcb_place` writes the poses and any slot assignment
together, then the routing result in its own unit. Each write names the
design the job loaded or last wrote. The job reports through its context.
Job dispatch requires a host on the context.

A web app passes the same host to `precis_pcb.web.register(app, host=host)`
and to the `PcbHandler(hub=hub, host=host)` in its dispatch runtime.
Registration includes a fresh `make_router(host=host)`. The quest page
calls `quest_board_panel(store, live_servers, host=host)` and
`quest_board_declares_objectives(quest_meta, host=host)`.

A page loads the board by slug. The host gives it the design's number.
The workbench, schematic, board picture, hover, downloads and board panel
read that design. The hover takes its source locations from `trace`.
A saved question writes one `note`. The design chat and its Apply flow
have been removed. Older log entries remain readable. A placement lock
writes one `pin`. An import writes the board in one `put` and any
calculated pours in a second `put`.
Create, linked views and panel operations dispatch through the web runtime.

- Each design holds its own rows. The cross-owner table checks have no document counterpart.
- The selection token binds the loaded log revision and its view. Instance, pin and net numbers belong to that view.
- The log records each write and retains the stamps of checks made stale by a move or pin.
- Copper paints in export order. Selectable nets are numbered by name.
- Locally calculated pour polygons and holes differ from the recorded coordinates by at most 2e-14 mm in the import case.
- The inner Gerber ZIP includes its creation time and the order of the film geometry.
- Note and import times and job numbers come from their writers.
- Caching a thumbnail through `update_ref` also stamps the part's update time.
- The quest template prints a process-local dictionary address in the review count on both paths.

The core can pass the host to the PCB kind hooks.

- `checklist_default_applies(store, checklist, ref_id, *, host=None)` checks the board metadata, fold lines and features for the mechanical checklist.
- `drc_clean_verdict(store, ref_id, *, board, host=None)` reads the latest check, its freshness and its unwaived errors.
- `import_sandbox_run(store, out_dir, *, run_job, host=None)` validates the run and its producing job and gives the host-backed handler one design put.
- `checklist_bridge(*, host=None)` binds fingerprints, tool checks, anchor lookups and input revisions to the document reader. Part facts and selection decisions come from host records.
- `auto_check_evaluators(*, host=None)` binds `placement_legal`, `route_complete` and `netlist_drc_clean` to the design named in the spec.
- `quest_board_panel(store, live_servers, *, host=None)` reads the served designs from documents and their jobs, checklist and serving todos from host records.
- `quest_board_declares_objectives(quest_meta, *, host=None)` reads only the quest's objectives.

Differences for hooks on a migrated design include the following.

- The whole-board fingerprint hashes the job graph of the loaded documents:
  `board`, `instances` by refdes, `nets` by name with members by
  `(refdes, pin)`, `net_classes`, `roles`, `unconnected` by
  `(refdes, pin)`, and `route_status` (counts from current routes).
  To reproduce it, build `local.batch_to_graph` from the kernel batch
  with poses and generator output as described above. Use the batch's
  local footprints for pins. Take instance description, parameters and
  Extended status from `parts` as described above. Omit
  `label_spot`, `supply` and `room_id` from instances. The graph has
  no instance, pin or net row numbers. It retains `n_pins` because
  it counts distinct pin names.
- In both hashes the board has its stackup, `name` equal to `"main"`,
  `fold_lines` (default `[]`) and `meta`. Start with kernel board
  metadata, overlay the fields of the order document except `form`,
  then the board's phase when present. Keep `slug`, `last_place` and
  `last_route` only as authored in batch metadata or its `board_meta`
  overlay. Omit `board_id`. From `meta` remove `drc_runs_by_phase`,
  `drc_revisions`, `drc_scopes`, `forked_from.ref_id` and
  `generated.trace.run_job`. Keep the other fields of the fork and trace.
- The `pcb:mech-env` input hashes an object with five keys:
  `board` as above, `features`, `copper`, `footprints` and
  `local_footprints`. Use the expanded feature rows of
  `DesignReader.pcb_features_list` (`ftype`, `x`, `y`, `layer`,
  `fixed`, `note`, `rot`, `geom`), omitting `feature_id`. Combine
  `placement`'s fixed copper with `routes`'s copper when
  `for` matches the design revision. Omit each row's `fixed_id`. Sort
  features and combined copper separately by ascending `docstore.canonical_json`
  of the remaining row (sorted keys, compact separators, literal Unicode).
  Keep duplicates and the order inside each row. Take saved footprints for
  the used part numbers from `footprints`, keyed by LCSC number.
  Take normalized local footprints from the expanded batch, keyed by name.
  Both maps carry `pads`, `pin_map`, `courtyard`, `centroid`, `holes`
  and `graphics`. Missing catalogue fields are null except for `holes`
  and `graphics`, which default to empty lists.
- For both payloads, `_digest` returns the lowercase hexadecimal SHA-256
  of the UTF-8 bytes of `json.dumps(payload, sort_keys=True, default=str,
  separators=(",", ":"), ensure_ascii=True)`.
- Verdicts that recorded either value on the database read stale once when the design moves to documents.
- A gate message or tool result quotes the check's stored run ID. Export preserves it. An independently run check has its own ID.
- A deleted design number gives the same answer as a number that never held a board. A surviving database check can report stale where documents report no run. Whole-board and mechanical hashes then describe an absent board.
- Sandbox import keeps the trace in `trace`. The handler publishes the design and its log together. The host owns the search description and record identity. Import writes no trace chunk or search card.
- Import at a retired slug receives a new thing number. Replaying a successful import with identical content writes nothing.

## Not in form 1

- Reading the form back into the database as a command. The batch of the
  documents goes to `put` as it is; the test of the export does so.
- A meaning for what is under `archive/`: nothing reads it.
- The other operations of `put(kind='pcb')` from the command line on a
  directory (`design_ops`): the batch put, the pin and pad operations,
  `stackup`, `footprint`, `part`, `corner_nuts`, `order`, `review`, `fork`
  and the imports run in a handler given a host (see above). The topo
  placer, the placement operation and the move of a part a generator made need
  the database.
- A lock held by an editor or by `git`. A writer that must not lose such a
  change passes the revision it read.
