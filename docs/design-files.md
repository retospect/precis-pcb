# A pcb design as files

A design is a set of named documents. On disk that is one directory per
design under a root, named by the design's slug. This page says what the
documents are; `src/precis_pcb/data/design-files.schema.json` is the schema,
and `precis_pcb.design_files` reads and writes the form and checks every
document against that schema. `examples/designs/blinky` is a worked design;
`examples/designs/make.py` is how it was made.

This is form 1. It is read and written by `precis_pcb.design_files` and
`precis_pcb.docstore`, which import nothing of precis. The plugin still
keeps its designs in the database, and nothing reads the form back into it.

## The documents

| Document | What it is | Who writes it |
|---|---|---|
| `<slug>/board.json` | The authored design: a title and the batch that `put(kind='pcb')` takes and `Board.to_batch()` gives, without the poses. The source of truth. | the author |
| `<slug>/placement.json` | The pose of each placed part, by refdes, and the fixed copper. | the author, the placer |
| `<slug>/main.py` | Optional. The board script, when the design is authored as one; `board.json` is then what `build().to_batch()` gave. | the author |
| `<slug>/footprints.json` | Optional. The catalogue footprints the design uses, so that it builds without a catalogue. | the export, the author |
| `<slug>/routes.json` | Optional, derived. The router's output and the revision it was computed for. | the router |
| `<slug>/checks/<n>.json` | One check run each: its findings, the revision they judge and, when the check looked at routes, which routes. | the checker |
| `<slug>/snapshots/<n>.json` | Resolved netlists. | the netlist resolver |
| `<slug>/notes.jsonl` | Design notes, one JSON object per line. | people and agents |
| `<slug>/log.jsonl` | One line per accepted change: the operation, the time, the revision before and after. | every writer |

Anything else under `<slug>/` is not part of the form and is left alone:
`out/` with the fabrication files, a README, what a tool keeps there.
`<n>` is a number written with four digits (`0001.json`); the order of the
numbers is the order of the runs.

`board.json` and `placement.json` are apart because they change at
different times and by different hands: a placer run rewrites every pose and
leaves the design as authored. The keys of a `components[]` row that are its
pose (`x`, `y`, `rot`, `layer`, `fixed`) are in `placement.json` and may not
be in `board.json`; `split_batch` and `join_batch` go between the two and
are each other's inverse. `max_travel_mm`, `edge_mate`, `group` and the
other placement constraints are part of the design and stay in `board.json`.

`footprints.json` is one document and not a directory of them. It is the
document that `get(kind='pcb', view='footprints', format='json')` gives, and
a board script (`precis_geom.pcb.catalog_part`) and the offline kernel
(`precis_pcb.local`) already read a file of that name beside `main.py`, so a
design directory with a `main.py` builds as it is.

## Revision

The revision of a design is the SHA-256 of the canonical JSON of
`board.json`, a newline, and the canonical JSON of `placement.json`.
Canonical JSON is sorted keys, no spaces, non-ASCII characters as
themselves: the form `precis_geom.pcb.canonical_json` writes. The revision
is taken of the content, so it does not depend on how a document is spelled
at rest or on which store holds it.

Derived documents name what they belong to:

- `routes.json` has `for`: the revision it was computed for.
- A check has `for`, and `routes`: the SHA-256 of the canonical JSON of the
  `routes.json` it judged, or null when it judged no routes.

A derived document is stale when what it names is not what is there now. A
`for` of null is stale: unknown is not current. `Design.stale()` lists the
stale documents. This is the whole of the rule that holds the documents
together, so no store needs a transaction over several documents: a writer
changes the design in memory, and writes the derived documents before
`placement.json` and `board.json`.

`write_design(store, design, expect=<revision>)` writes only when the stored
design is at that revision, and replaces `board.json` and `placement.json`
only if they are still the documents it compared. Of two writers that
expected the same revision, one is refused.

## Each document

The schema file has one entry per document and says which keys are required
and which are allowed. In short:

- **`board.json`**: `form`, `title`, `batch`. The batch has `components`,
  `nets`, `connections` and, when the design has them, `features`,
  `planes`, `footprints`, `net_classes`, `roles`, `generators`, `measures`,
  `meta`, `profile`. No other key is allowed. What is inside a component, a
  net or a feature is the contract of `put(kind='pcb')` and is not repeated
  in the schema.
- **`placement.json`**: `form`, `poses` (`{refdes: {x, y, rot, layer,
  fixed}}`, millimetres and degrees; `fixed` is the lock, for example
  `both`), `fixed_copper` (a list of copper rows). A pose for a refdes that
  `board.json` does not have is an error.
- **`routes.json`**: `form`, `for`, `routes` (per net: its status and what
  the router recorded), `copper` (the copper rows the router produced),
  `planes` (the planes it derived), and optionally `last_route` (the
  summary of the run).
- **`checks/<n>.json`**: `form`, `for`, `routes`, `run` (the run's name),
  `phase`, `scope`, `pads_only`, `at`, `findings` (a list of objects).
- **`snapshots/<n>.json`**: `form`, `content_hash`, `pins`, `prior`, `meta`,
  `at`.
- **`notes.jsonl`**, each line: `name`, `kind`, `body`, and optionally `re`
  (the note it answers), `about` (handles), `origin`, `at`.
- **`log.jsonl`**, each line: `op`, and optionally `at`, `before`, `after`
  and what the operation wants to record.

Times are ISO 8601 with a zone offset.

## The store

The form is written against an interface, `precis_pcb.docstore.DocumentStore`,
and not against a file system:

- A document has a name: a relative path of plain segments
  (`blinky/checks/0001.json`).
- A document is JSON or bytes, and the name says which: a name that ends in
  `.json` is a JSON value, every other name is bytes.
- A document has a revision, an opaque string that is another after every
  change. A write may name the revision it expects to replace (`expect=`),
  or `None` for "must not exist yet", and is refused when the document is at
  another.
- The operations are `names(prefix)`, `revision`, `read_json`, `read_bytes`,
  `write_json`, `write_bytes`, `delete`. There are no directories, no
  modification times, no partial reads and no appending: `notes.jsonl` and
  `log.jsonl` are replaced whole.

Two stores are written. `DirectoryStore` keeps each document as a file under
a root; `MemoryStore` keeps them in a dict and is the working copy a change
is tried in: `round_trip(design)` writes a design there and reads it back,
and refuses a design that does not come back as it went in. A store over
records of a database (JSON in a json column,
bytes in a blob, the record's version as the revision) fits the interface
and is not written.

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
```

`from-script` runs a board script and writes its design: `board.json`,
`placement.json`, `main.py`, and `footprints.json` when the script has one
beside it. The design goes through a store in memory first (`round_trip`). `show` loads a design, checks every document against the schema
and says what the design holds and what is stale; without a slug it lists
the designs. Neither needs precis.

## Not in form 1

- Reading the form back into the database.
- The kernel's operations on files (place, route and check as commands that
  read and write a design directory). `examples/designs/make.py` shows the
  shape with the offline functions of `precis_pcb.local`.
- Retired rows and the history of a design before its export: the files
  hold the live design.
- A lock held by an editor or by `git`. A writer that must not lose such a
  change passes the revision it read.
