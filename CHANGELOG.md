# Changelog

## 0.4.0 (9 Dec 2026)

The kind lives on documents only. A design is one `design.json` in the
host's document store, and the database path, its migration entry point
and the database driver are gone. Placement and datasheet work go back to
the coordinator as work items; the design chat and its Apply routes are
gone. A host hands the kind its documents, models and jobs; what the kind
needs where it runs is declared in `precis_pcb.needs`.

Breaking: a 0.3.0 directory store is converted with
`precis pcb convert-designs` before 0.4.0 reads it, and the host's
catalogue footprints are loaded with `precis pcb load-footprints`
(`docs/upgrading.md`). Designs still in the database are exported with
0.3.0 first. The package requires `mcp-dispatch-store` 0.2.

- Each block of `profile.json` and of `view='mechanical'` carries the
  part's resolved keep-out height: `height_mm` (always a number),
  `height_from` (`user`, `package` or `fallback`) and `height_source`
  (the package table's note, null for the part's own height), so a reader
  needs no package table. `precis_geom.pcb_shape.derive_shape` keeps the
  origins of a resolved profile.

- `precis_pcb.needs` declares what the kind needs where it runs: its
  document store, the jlcparts download directory and the JLCPCB
  credentials, as `Documents`, `Setting` and `Secret`. The catalogue and
  the JLCPCB client read their settings there. The module imports the
  standard library only; a test holds it to that.

- PCB returns placement and datasheet work to the coordinator. `pcb_place` runs the placement. `review_items` supplies evidence and `verdict` records each judgment. `argue` resolves a question and `note` saves the answer. The design chat and Apply routes have been removed. The host supplies `documents()`. The hub and job context supply part records.

- `precis_pcb.catalog` reads the user's jlcparts download. The document store
  holds shared footprints under `pcb-catalog/footprints/`. The command
  `precis pcb load-footprints` imports the host's exported footprint rows.

- `put` with `op='mechanical'` publishes the mechanical export
  in `<slug>/profile.json` at the loaded design revision. The design
  summary and `view='mechanical'` show how to refresh a missing or stale profile.

- `design.json` holds the board, placement, script, trace, routes, footprints and parts. History and undo use its store versions. Every store records changes in `log.jsonl`. `precis pcb convert-designs` converts 0.3.0 directory stores.

- The document store is the package `mcp-dispatch-store` (0.2): the
  interface, the memory and directory stores, canonical JSON and the
  contract test `mcp_dispatch_store.testing.check_store`.
  `precis_pcb.docstore` is gone; import from `mcp_dispatch_store`. One
  behaviour differs: a directory store whose lock another writer holds
  gives up with `TimeoutError` after 30 seconds, where the package's own
  copy waited without limit.

- PCB designs now live only in the host's document store. The database
  operations, migration entry point and database driver dependency are
  gone. The PCB command copies current documents with `export-files`.
  The database import, copper report and catalogue maintenance commands
  are gone. The upload door remains available.

- With a host, repeating an unchanged PCB edit writes no documents, head or
  log entry. Repeating `place` with the same inputs returns the same job.
  `routes.json` keeps the optional per-net `note` so topo route summaries
  count dangling nets separately.

- With a host, `import_epro` commits an EasyEDA update in one `put` and
  reports its census. `board_batch` reads a design back for script emission
  with the refdes and net names in provenance comments.
  `pcb_loop` widens derived power copper in one `route` write.

- With a host, `PcbBridge` computes the whole-board fingerprint and the
  `pcb:mech-env` input revision from design documents. Moving the same
  documents to another store or reordering feature and copper rows
  preserves both values.

- Chat Apply records the proposal's `turn` on the `move` head and, on a
  store without history, in `log.jsonl`. The chat panel stops offering
  the proposal, and a second Apply reports "proposal already applied".

- PCB kind hooks accept a keyword-only `host`. Checklist checks, DRC gates
  and auto-check evaluators read design documents. Sandbox import uses
  `PcbHandler.put` and keeps the producing job's trace in `trace.json`.

- PCB pages registered with `register(app, host=host)` read the design
  documents and use the host model for notes and chat. Notes, placement
  locks, imports and applied moves write against the loaded design.
  The quest board panel accepts the same host.

- A dispatch context with a host runs `pcb_review`, `pcb_argue` and
  `pcb_place` on design documents. Checks, answer notes, placements,
  slot assignments and routes are written against the head the job read.
  The host supplies the model and keeps the checklist verdicts and job record.

- A host-backed `PcbHandler` edits pins, parts, pads, mounting nuts and the
  stackup on design documents. It resolves title and tag edits, links and
  upload requests against those documents. It uses the host catalogue for
  footprints, queues `datasheets` and `review` jobs through the host,
  records supplier orders in `order.json` and compares EasyEDA imports
  with stored boards. A fork starts its own history. Deleting a design
  preserves its earlier document versions. A design put under the slug of
  a deleted one is a new thing with a new number
  (`docs/design-files.md`, "A handler given a host").

- A host-backed `PcbHandler.put` creates and extends a design in one
  document write. It judges the batch before publishing it, keeps the
  construction trace with the design, and uses the host for catalogue
  facts, tags and queued jobs.

- A handler given a host runs `put` with `op` `move`, `plane_net`,
  `class_rules`, `profile`, `phase`, `rip` and `check` on the design's
  documents: the judging and the answer are those of the database path,
  and the design and its head are written as one unit. A write that finds
  the design changed since it was loaded is refused and writes nothing.
  `route` is refused as before; `place` and the other operations are not
  moved yet.
- With a host, `put` with `op='undo'` puts the design back to the state
  before, or to the state after the change `args.to` names, and
  `get` with `view='history'` lists the changes, newest first
  (`args.limit`, 20 by default). Without a host both are refused: earlier
  states are kept only for a design in a document store.

## 0.3.0 (6 Dec 2026)

The first part of the move of the kind onto documents, and an export that
carries all of a design. The kind `pcb` that precis-mcp serves reads and
writes the database as in 0.2.0: nothing gives the handler a host yet, and
without one it behaves as before. What is new for a service of today is
the export: it now writes the trace of a board script (`trace.json`), the
maker binding of a part and a `head.json`, so designs exported with 0.2.0
are to be exported again before they are taken into a document store.

- The construction trace of a board script is a document of the design,
  `trace.json`, and the export writes it: the trace the board's meta
  names, from the design's record or from the record of the job that ran
  the script. It is a design document for `head.json`, so `undo` puts it
  back together with the board. Older traces that no board names are not
  exported.
- The export writes the maker binding of a part, `frame` on its row in
  `batch.components` of `board.json`, from the instance or else from its
  part type. Without it the frames view counted no bound part on an
  exported design. A design without bindings exports byte for byte as
  before.
- `PcbHandler(hub=..., host=...)` answers `get` for one design from the
  host's documents: every view, alias and inspection view runs the view
  code of the database path over a reader of the design's documents, with
  the parts from `host.catalog`. Tags, links and job records still come
  from the host's own store. Without a host the handler behaves as
  before. `put`, the list of designs and `search` are not moved yet.

- Each design write records a form 1 `head.json` with its change number,
  operation and document revisions. A design copied in from files gains a
  head on its next change.
- `history` lists recent changes and marks the current design state.
  On a store with earlier states, `undo` restores the preceding design
  state or a numbered change and keeps checks, notes and orders.
  Head versions carry the operation log there. Directory stores append
  operations to `log.jsonl`.

- `precis_pcb.host` says what the kind asks of its host once a design is
  documents, as Protocols: `Namespace` and `Things` for the host's own
  record of a design, `Catalog`, `Jobs`, `Models`, and `Host` that holds
  them. `NAMESPACE` is what the kind hands the host: with it the host
  finds the design of a document and describes it (title, search text,
  counts) for its record, which the kind never writes.

- The document store (`precis_pcb.docstore`) has earlier states.
  `versions(name)` lists the states of a document, newest first, each a
  `Version` with its revision, its time and its author; `read(name,
  revision)` gives an earlier state; `restore(name, revision, expect=)`
  makes one the current state again, and `Restore` does so as a change of
  `apply`, in one unit with writes and deletes. A removed document keeps
  its states and can be brought back. `history` says whether a store keeps
  them: the memory store does, the directory store has the current state
  alone.
- The revision of a document is fixed and no longer opaque: the SHA-256
  of its bytes, for a `.json` name of its canonical JSON, whose spelling
  is written out in the text of `DocumentStore` so that a store in another
  package gives the same revisions. No revision changed. A string with a
  surrogate code point alone is refused as `BadDocument` (was a
  `UnicodeEncodeError`).
- `tests/docstore_contract.py` holds a store to both, with fixed examples
  of the revision.

## 0.2.0 (6 Dec 2026)

The plugin of 0.1.0 and, beside it, the stored designs as files: the
export (`precis pcb export-files`), the form of the files (form 1, first
released here) and work on them without a database
(`precis_pcb.design_ops`). It is not a file backend: the kind `pcb` that
precis-mcp serves reads and writes the database as in 0.1.0, and serving
the kind from files is the release after this one.

- Needs precis-mcp 9.0.1 or later (0.1.0: 9.0.0). With it the summary of a
  sandbox job says that its run was imported as a design, or that the
  import was refused and why, and the upload door takes the `planes` of a
  batch.
- `check` of `precis_pcb.design_ops` is the check of the database. It runs
  `check_run.run`, with the electrical rules, over
  `precis_pcb.design_reader.DesignReader`, which answers the store's
  reading methods from the documents of one design. The document of a
  check has the scope `netlist`, `placed` or `full` (was `geometric`) and
  the checker's id of the run, and a check of the netlist runs before the
  parts are placed. Proof: for five designs the reader gives what the
  readers of the database give, and the check finds the same at the phases
  netlist, placed and routed, word for word
  (`test_design_reader_matches_every_store_read_and_check_phase`); what
  the two give differently is listed there, each with its reason.
- The form, changed in place (form 1 is first released here): `parts.json`,
  optional, with the description, the parameters and the Basic flag of the
  catalogue parts a design uses; `generated` in `board.json`, the stored
  output of a generator (version, refdes, ledger, features, measures),
  which the kernel on files takes in place of running the recipe again;
  every check names the routes that were there when it ran (`routes`, null
  when there were none) and is stale when routes appear, change or go.
  `precis pcb export-files` writes both and prints `generator behind:`
  under a design whose stored output is older than the code. New store
  reader `pcb_catalog_parts_for(ref_id)`.
- The batch of a stored design leaves out a row of `pcb_features` with the
  type `plane_net`: it is from before a put filed such a feature as a row
  of `pcb_planes`, names no net, is read by nothing, and a put refuses it.
  In an export a measure that names a feature by its database number has
  the point of the feature in its place, and one that names a feature that
  is not there is left out. `precis pcb export-files` prints `not in
  board.json:` under such a design; the archive has the rows.
- Known: `put(kind='pcb')` of a batch that names another `supply` for a
  part that is there keeps the part's own and does not say so: `supply`
  is not among the keys a second put compares and names under "ignored on
  re-put".
- The batch of a stored design (`board_script.board_batch`, the batch of
  `board.json` in an export) carries what it dropped: of a part
  `polarized`, `supply`, the pad overrides of `op='pad'`, and
  `label_spot`, `fixed_side` and `group_fixed` of `op='move'`; of a role
  its `fanout` when that is not 1; of a design-local footprint its `note`.
  The archive of an export had them all; the design a person or the kernel
  works on did not, so a check on the files judged the pads of the
  catalogue where the design had moved one.
- `put(kind='pcb')` takes `pad_overrides`, `label_spot`, `fixed_side` and
  `group_fixed` for a new part and judges each by its shape
  (`padplace.pad_overrides_problem` for the first). For a part that is
  there it keeps what the part has and names the key under "ignored on
  re-put" with the operation that writes it.
- `put(kind='pcb')` takes `roles` as the mapping by name that
  `Board.to_batch()` and the batch of a stored design give
  (`{name: {voltage, fanout}}`), beside the list. It refused the mapping,
  so a board script with a role and an exported design with one could not
  be put.
- The engines that run on a batch read a part's pad overrides, its label
  spot and its `supply` (`rows.instance_row`).
- The script of a batch (`board_script.emit`) names a role's `fanout` as
  something it cannot write, where it dropped it.
- Proof: the exported batch, put under another name, gives the same rows
  as the design, table by table and column by column without ids and
  times; three columns and one `meta` key are not in a batch and are named
  with their reasons (`docs/design-files.md`, "What the batch carries of a
  part").
- `precis pcb export-files` writes the designs that were deleted too. A
  retired design is its archive alone, `<name>/archive/` with no
  `board.json`: the delete retired its rows, so there is no design to write
  in the form, and the archive has every row with the time it went. The
  name is the slug, or `retired-<ref id>` when a later design took the
  slug. `archive/events.json` holds its events, the delete among them, and
  `archive/ref.json` the time it was deleted. An earlier export of it from when it lived loses its
  documents of the form. New: `export_files.export_retired(store,
  documents, ref_id)` and `retired_ids(store)`, the store reader
  `pcb_retired_ref_ids()`, and `design_files.remove_design(store, slug, *,
  expect)`. `Exported.revision` is None for a retired design, and the last
  line of the command counts them.
- The row of the kind for the overview:
  `precis_pcb/skills/overview-rows.txt` holds the row of `pcb` for the
  kinds table of the guide `precis-overview`, as the table had it before
  the kind left precis-mcp. precis-mcp does not read the file yet, so its
  overview lists no `pcb`.
- A pcb design as files, form 1 (`docs/design-files.md`, schema in
  `src/precis_pcb/data/design-files.schema.json`): `board.json` (the authored
  design: the batch of a board script, `Board.to_batch()`, without the
  poses, and the claimed phase), `placement.json`, and optionally `main.py`, `footprints.json`,
  `routes.json`, `checks/<n>.json`, `snapshots/<n>.json`, `notes.jsonl` and
  `log.jsonl`. The revision of a design is a hash of `board.json` and
  `placement.json`; the routes and each check name the revision they belong
  to and are stale when it is not the current one.
- `precis_pcb.design_files`: the loader and the writer of that form, with a
  check of every document against the schema, and the commands
  `python -m precis_pcb.design_files from-script` and `show`. It imports
  nothing of precis.
- `precis_pcb.docstore`: the store the form is written through, an interface
  over named documents. A name is a relative path in lower case; a document
  is JSON or bytes by its name; `read` gives the content with its revision;
  every write and delete names what it expects to replace (`expect=`: a
  revision, `None` or `ANY`, no default); `apply` makes several changes
  (`Write`, `Delete`) as one unit that is checked whole before anything is
  changed, and `atomic` says whether the unit survives a crash whole. The
  name of one document is not a directory of another's (`a` and
  `a/b.json`): such a write is `BadName` in every store. Two
  implementations: a directory on disk (not atomic) and a dict in memory.
  Standard library only. `tests/docstore_contract.py` is the contract as
  one function over a store factory, `check_store(make, api)`, written to
  be copied to where another store is built.
- `design_files.write_design` and `write_archive` take `expect=` without a
  default and write a design as one unit. A design that was loaded is
  written back only if none of its documents was changed, added or removed
  since (`Design.stored`), also those the revision does not cover: two
  check runs of one revision no longer overwrite each other.
- `precis pcb export-files --root DIR [SLUG ...]`
  (`precis_pcb.export_files`): writes the designs of the database as design
  files, every live design or the named ones. It reads through a read-only
  session and writes a design only when its documents give back the batch
  the database gives and the design did not change while it was read. A
  design that cannot be written is reported, the others are
  written, and the status of the command is then not zero.
- The store operation `pcb_drc_runs_list(board_id)`: every recorded check
  run of a board, oldest first.
- Changed: `precis pcb export-files` writes a complete copy of a design.
  The form (still form 1: 0.1.0 did not carry it) gains `fold_lines` and
  `board_meta` (the keys of the board row's `meta` that are exported as
  nothing else) in `board.json`, both part of the revision; `order.json`, the record of an order
  (`jlc_order`), not part of the revision; and `archive/`, documents that
  are kept and not read (`design_files.write_archive`). The export writes
  to the archive every row of every `pcb_` table of the design, live and
  retired, with every column (`archive/rows/<table>.json`), what
  `precis.design.history` holds of it (`archive/history.json`) and its ref
  row (`archive/ref.json`). `export_files.NOT_EXPORTED` names the columns
  that go to no document; it is empty, and a test holds the archive against
  the columns the database has. In the output, `not in the files:` now
  names only a `pcb_` table the export does not know. New
  store readers: `pcb_archive_rows(ref_id)` and `pcb_table_columns()`.
- `precis_pcb.design_ops`: work on a design that lives as files, with no
  database. `run(store, slug, args)` loads the design from a
  `DocumentStore`, does one operation and writes it back naming the
  revision it read; `python -m precis_pcb.design_ops --root DIR SLUG OP
  [KEY=VALUE ...]` is the command. The operations have the names and the
  argument keys of `put(kind='pcb')`: `move`, `plane_net`, `class_rules`,
  `profile`, `phase`, `place` (the anneal), `route`, `rip` and `check` (the
  geometric rules; `scope: geometric`). See `docs/design-files.md`.
- Changed: the offline kernel (`precis_pcb.local`) reads the `planes`
  section and the top-level `profile` of a batch, as `Board.to_batch()`
  and `board_script.board_batch` give them. Before, a plane given with
  `plane_assignment` was not poured offline and a `prototype` board was
  routed and checked by the rules of `prod`. The model the kernel checks
  and renders has the board's fixed copper, as the database's has. New:
  `local.authored(board)`, the board as placed by its batch with the plane
  assignments applied, for `route(placement=)` and `drc`; `local.pose_ir`;
  `local.drc(placement, copper=, unrouted=, phase=)` to check routes read
  back from where they were kept; `realize.to_gerber_model(copper_rows=,
  fixed_copper=)`. `optimize.pose_delta` is the judge of a moved pose that
  `op='move'` uses, moved out of the handler.
- Fixed: the batch of a stored design (`board_script.board_batch`, and so
  `view='script'` and `board.json`) names what a generator emitted once.
  It held the recipe and also the generator's features and measures; these
  have no key, so a put of the batch wrote them a second time (one
  `mask_open` became two, five measures became ten). They are now left to
  the recipe.
- Fixed: the offline kernel (`precis_pcb.local`) reads what a generator
  emits. `batch_to_graph` expanded a recipe for the graph only, so
  `place`, `route` and `drc` saw the generated part without its footprint,
  its fixed copper, its features and its measures. And a batch that holds
  a recipe together with the stored components of its expansion, as
  `board_batch` gives it, got every generated part twice: a component the
  batch already has is now the stored one, and stored fixed copper that
  names its generator stands in for the expansion's.
- Changed: `pcb_fixed_copper_list` also gives, of each row, the kind of
  what made it (`generator`), its version (`generator_version`) and the
  row's own `meta`; `placement.json` carries them. New store operation
  `pcb_fixed_copper_restore(ref_id, board_id, rows)`: it makes the fixed
  copper of a board the rows given, in the shape the reader returns, each
  run of rows under the name, kind and version it carries. Fixed copper of
  an import can so be written back from the files; before, the reader lost
  what the writer needs.
- Changed: `put(kind='pcb')` takes the `planes` section of a batch, the
  plane assignments as `board_script.board_batch` and `Board.to_batch()`
  give them. 0.1.0 read such a batch without the section and said nothing,
  so a design read back and put again lost its plane assignments. Each row
  goes through the checks of `op='plane_net'` inside the transaction of
  the put, and a plane the board cannot carry refuses the whole put. A row
  marked `source: derived` (what a route run assigned) is stored as derived
  and never replaces an authored one. The run import (`put` with `run`,
  `precis pcb import-run`) no longer refuses a board with plane
  assignments. New store operation `pcb_apply_planes`. The upload door
  (`batch_ref`) takes the section too: its list of keys is precis-mcp's,
  and `planes` is among them since 9.0.1.
- `examples/designs/blinky`: one worked design, made by
  `examples/designs/make.py` from the board script
  `examples/boards/blinky_led/main.py`, routed and checked offline.

## 0.1.0 (5 Dec 2026)

The pcb kind of precis, moved out of precis-mcp (its commit `018eb3def`,
5 Dec 2026) and made to run as a plugin of it. The first release with code.

- One package, `precis_pcb`: the board kernel, the handler, the `pcb_*`
  database operations, the job types `pcb_place`, `pcb_argue` and
  `pcb_review`, the commands `precis pcb` and `precis door`, the pages under
  `/pcb` with their templates and scripts, fifteen guides, two review checklists
  and the fabricator capability data. The four `precis_geom/pcb*.py` files
  ship beside it and keep their import name.
- precis finds the package through entry points only (`precis.handlers`,
  `precis.mcpd_kinds`, `precis.job_types`, `precis.migrations`,
  `precis.skills`, `precis.cli`, `precis.web`). The database operations are
  attached to `precis.store.Store` on import; the handler carries the hooks
  precis calls by name.
- The three job types declare their service rows (label, model use, cost
  source, guide) on `JobTypeSpec.service`; precis-mcp merges them into its
  service table.
- `precis_pcb.plan_templates`: the plan templates `pcb-pipeline` and
  `route-loop` and their loop bodies `pcb-fix` and `route-fix`, which
  precis-mcp cut with the kind. The slicer brief of `route-fix` is written
  for this repository: the factory builds router slices here. Not
  registered with precis-mcp yet, so `put(kind='todo', mode='plan')` does
  not offer them.
- The page scripts are served at `/ext/pcb/` (were `/static/pcb-*.js`).
- The design chat of the board page has its own engine,
  `precis_pcb.web.design_turn`. Its conversations are named
  `pcb-design-chat-<slug>` as before; precis-mcp's engine serves `structure`
  only.
- `precis_geom.pcb.Board.probe(selector, label=)`: what
  `precis_ws.out.probe(board, ...)` calls.
- `precis_pcb.checklists.sync(store)` reconciles the two shipped checklists
  into the database. They are not registered with precis-mcp's boot sync
  yet.
- No migration: the tables were created by migrations that stay in
  precis-mcp. The namespace `precis_pcb` is registered and empty.
- Needs precis-mcp 9.0.0 or later: the first release that has the plugin
  seams and no pcb kind of its own. Beside an older precis-mcp the two write
  the same files.
- Known with precis-mcp 9.0.0: the summary of a sandbox job does not say
  that its run was imported as a design, or that the import was refused
  and why. The import itself is done. The cause is in precis-mcp
  (`SPLIT-NOTES.md`, "To settle with precis-mcp").
- `scripts/test` runs the tests in precis-mcp's dev container against a
  throwaway PostgreSQL, with a precis-mcp checkout named by `PRECIS_MCP_DIR`.
- `scripts/ci` holds the checks before a tag, one step each: lint, build,
  the wheel against `pyproject.toml` (`scripts/check_wheel.py`), an install
  into an empty environment, the entry points, and the tests that need no
  database. `.github/workflows/check.yml` calls these steps and nothing
  else.

## 0.0.1 (3 Dec 2026)

The name and the publishing path: a tag `v*` runs the checks, builds the wheel
and the sdist, refuses a tag that is not the version, and publishes through
PyPI's trusted publishing in the environment `pypi`. No code.
