# SPLIT-NOTES: precis-pcb, prepared for 0.1.0

The pcb kind of precis, moved out of precis-mcp at its commit
`018eb3def9d1ef60c29140c8bcb7a80f8566a448` (5 Dec 2026) and made to run as a
plugin of it. This file says what is where, what was changed beyond moving,
what is not wired up, and what the package still needs from precis-mcp.

Branch: `import/from-precis-mcp`. `main` is the placeholder commit (0.0.1, no
code). The version is 0.1.0. File history was not carried over: for the
past of a file, run `git log <old path>` in precis-mcp at the commit above; the old
paths are in the table below.

## State

- The package imports, its entry points load, and precis-mcp serves the kind
  when both are installed in one interpreter.
- Tests: see "Tests" below for the counts and for every test that was cut,
  deleted or is skipped.
- The matching precis-mcp is 9.0.0, released on 5 Dec 2026: the first
  release that has the seams and no pcb kind of its own. 0.1.0 requires
  `precis-mcp>=9.0.0`. 0.2.0 (the branch `standalone`)
  requires `precis-mcp>=9.0.1`, which settled two points this package
  waited for (see "What the package needs from precis-mcp").
  `scripts/ci wheel` fails when the bound is
  missing or a line still carries the mark of something to settle before a
  release (`TODO` followed by `(release)`).

## Where things went

One package directory, `src/precis_pcb`. Nothing ships into `precis` or
`precis_web`.

| Was (precis-mcp) | Is |
|---|---|
| `src/precis/pcb/**` (without the vendor modules, see below) | `src/precis_pcb/**` |
| `src/precis/handlers/pcb.py` | `src/precis_pcb/handler.py` |
| `src/precis/mcpd/kinds/pcb.py` | `src/precis_pcb/mcpd.py` |
| `src/precis/store/_pcb_ops.py` | `src/precis_pcb/store_ops.py` |
| `src/precis/workers/job_types/pcb_{argue,place,review}.py` | `src/precis_pcb/job_types/` |
| `src/precis/workers/auto_check_evaluators/{placement_legal,route_complete,netlist_drc_clean}.py` | `src/precis_pcb/auto_check/` |
| `src/precis/cli/{pcb,door}.py` | `src/precis_pcb/cli/` |
| `src/precis/checklist/pcb.py` | `src/precis_pcb/checklist_bridge.py` |
| `src/precis/ingest/pcb_{epro,workspace}.py` | `src/precis_pcb/ingest/` |
| `src/precis/data/pcb_{capabilities,profiles}.json` | `src/precis_pcb/data/` |
| `src/precis/data/checklists/pcb-*.yaml` | `src/precis_pcb/data/checklists/` |
| `src/precis/data/skill-evals/**/pcb*.yaml` | `src/precis_pcb/data/skill-evals/` |
| `src/precis/data/skills/precis-pcb-*.md` (10) and the five pattern guides of the pcb family: `precis-measures-help.md`, `precis-decoupling-help.md`, `precis-i2c-help.md`, `precis-net-class-help.md`, `precis-spi-help.md` | `src/precis_pcb/skills/` |
| `src/precis_web/routes/pcb.py` | `src/precis_pcb/web/routes.py` |
| `src/precis_web/{pcb_design,pcb_hover,pcb_parts,quest_board}.py` | `src/precis_pcb/web/` |
| `src/precis_web/design_turn.py` (the pre-split file) | `src/precis_pcb/web/design_turn.py`, cut down to the pcb engine |
| `src/precis_web/templates/pcb/`, `templates/refs/_quest_board.html.j2` | `src/precis_pcb/web/templates/` |
| `src/precis_web/static/pcb-*.js` (8) | `src/precis_pcb/web/static/`, served at `/ext/pcb/` |
| `src/precis_geom/pcb.py`, `pcb_motifs.py`, `pcb_region.py`, `pcb_shape.py` | unchanged path: see "precis_geom" |
| `examples/boards/` | `examples/boards/` (copied in phase 3: the tests build these boards) |

New files: `plugin.py` (attaches the store operations), `hooks.py` (the code
precis-mcp used to run for pcb at its own call sites, now methods precis calls
by name), `checklists.py`, `web/__init__.py` (`register`), `web/design_chat.py`
(the chat routes of the board page), the `__init__.py` of `cli`, `job_types`,
`auto_check`, `ingest`, `skills`, `data` and `migrations`.

## What was changed beyond moving

1. Imports: `precis.pcb.<m>` is `precis_pcb.<m>`, and for the vendor modules
   that stayed in precis-mcp `precis.vendor.<m>`.
2. Store: `PcbMixin` no longer holds the parts-catalogue operations (they are
   `precis.store._parts_ops.PartsMixin` in precis-mcp). The pcb operations
   call `self.part_ref_id`, `self.ensure_part_ref` and the others as methods
   of `Store`, and share precis-mcp's context variable
   `precis.store._parts_ops.AMBIENT_CONN` so that board reads and part reads
   of one judged transaction use one connection. `precis_pcb.plugin` runs
   `Store.attach_ops(PcbMixin, prefix="pcb_")` once; `ATTACHED` lists what it
   added.
3. Handler: `class PcbHandler(PcbKindHooks, Handler)`. The hooks are static
   methods, so precis can call them without a hub: `checklist_bridge`,
   `checklist_default_applies`, `drc_clean_verdict`, `quest_board_panel`,
   `quest_board_declares_objectives`, `import_sandbox_run`,
   `auto_check_evaluators`.
4. Web: `precis_pcb.web.register(app)` adds the router, the template
   directory, the Jinja filter `pcb_handle` and the script directory. The
   templates load the scripts from `/ext/pcb/` (was `/static/`).
5. Design chat: precis-mcp's `precis_web.design_turn` now serves `structure`
   only, so the board page has its own engine in `precis_pcb.web.design_turn`
   and its own two routes in `precis_pcb.web.design_chat`. Conversations keep
   the name `pcb-design-chat-<slug>`.
6. `precis_geom.pcb.Board.probe(selector, label=)` exists:
   `precis_ws.out.probe(board, ...)` calls it.
7. Job types: each `SPEC` carries the row precis-mcp's service table had
   for it (`JobTypeSpec.service`: label, `uses_model`, `cost_sources`,
   `doc_skill`). precis-mcp reads the job types of the plugins the first
   time its job types or its service rows are read, and adds the rows then
   (its commits `2848631df` and `0b5336359`; a test here runs five import
   orders).
8. `precis_pcb.PIN_ETYPES` and `precis_pcb.CAP_DIELECTRIC_RANK` are defined
   here and again in `precis.vendor` (the board kernel imports without
   precis). `tests/test_plugin_registration.py` fails when the two copies
   differ.

## precis_geom

`src/precis_geom/pcb*.py` are in this wheel under the import name
`precis_geom`, because board scripts say `import precis_geom.pcb`.
precis-mcp's `precis_geom/__init__.py` extends its package path
(`pkgutil.extend_path`), so the four files join the package that precis-mcp
ships. They need precis-mcp's `precis_geom` beside them; alone they do not
import. precis-mcp's `precis_geom._board` finds `Board` through
`sys.modules["precis_geom.pcb"]`.

## Not wired up

- **Checklist definitions.** `pcb-tapeout.yaml` and `pcb-mech-env.yaml` ship
  in the wheel. precis-mcp's boot sync reads the directories of plugins
  since its commit `b3f849a0c` (entry-point group `precis.checklists`); this
  package has no entry in it yet. Rows already in a database stay. Until it
  is registered, `precis_pcb.checklists.sync(store)` reconciles them by
  hand.
- **Skill-eval cases** (`data/skill-evals/`): the same, group
  `precis.skill_evals`.
- **The row of the kind in the overview.** The guide `precis-overview` of
  precis-mcp lost the row of `pcb` in its kinds table with the kind. The
  shape is decided (5 Dec 2026): the skill root of a plugin carries
  `overview-rows.txt`, one table row per line, and precis-mcp appends the
  rows to its table. The file is here on the branch `standalone`
  (`precis_pcb/skills/overview-rows.txt`, the row as the table had it at
  `018eb3def`) and not in 0.1.0; precis-mcp does not read it yet. It is
  not an `.md` file because precis-mcp takes every `*.md` file of a skill
  root for a guide.
- **Handle code.** The universal handle prefix `pb` for the kind is still in
  precis-mcp's built-in table (`precis/utils/handle_registry.py`), so this
  package registers nothing under `precis.handle_codes`. If precis-mcp drops
  the row, add a module with `RECORD_CODES = {"pcb": "pb"}` and the entry
  point.
- **Migrations.** The 15 migrations that created the `pcb_*` tables stay
  sealed in precis-mcp. The namespace `precis_pcb` is registered and empty;
  the first schema change made here is `0001`.
- **Plan templates.** precis-mcp cut the templates `pcb-pipeline` and
  `route-loop`, their loop bodies `pcb-fix` and `route-fix` and the todo
  arguments `board`, `iterations`, `after` and `context` with the kind, in
  its commit `57e70f37a`. The code is in `precis_pcb/plan_templates.py` as
  it was at `018eb3def`: `mint_pcb_pipeline`, `mint_route_loop`,
  `mint_pcb_fix`, `mint_route_fix`, their helpers and constants, and the
  rows precis-mcp's two tables had, as `TEMPLATES` and `BODIES`. It runs on
  the minter helpers of `precis.plans.templates`, which are private names
  there (`_Minter`, `_run`, `_run_body`, `_phase`, `_task`, `_generate`,
  `_reviewer`, `_reviewer_brief`, `_loop_context`, `_iteration_suffix`,
  `_todo_ids`). **Nothing registers it yet**: precis-mcp has the seam since
  its commit `b3f849a0c` (entry-point group `precis.plan_templates`), and
  this package has no entry in it, so `put(kind='todo', mode='plan',
  template='pcb-pipeline')` answers `unknown plan template`, and the
  dispatcher closes a loop whose body is `pcb-fix` or `route-fix`.
  Registered, the templates would still not get their own arguments (see
  "What the package needs from precis-mcp"). Changed against the original:
  the loop cap of `pcb-pipeline` and the task class `pcb` are defined here,
  and the slicer brief of `route-fix` is rewritten for this repository,
  where the factory builds router slices. It names the runner here
  (`scripts/test`, which needs `PRECIS_MCP_DIR` on the slice host), asks
  each slice for a clean `scripts/ci lint` and for the dead-export gate
  (was `scripts/test --typecheck`), and names the router's
  files under `src/precis_pcb/topoplace/`. The plan gate `drc-clean` works:
  it is the hook `drc_clean_verdict`.

## What stays in precis-mcp and is used from here

| Group | Used for |
|---|---|
| `precis.vendor` (`catalog`, `jlc_api`, `jlc_library`, `datasheets`, `datasheet_facts`, `passive`, `_http`) | the parts catalogue, datasheets and the fabricator's API. 11 files here import it. |
| `precis.store` (`Store`, `_parts_ops.AMBIENT_CONN`, `types`) | the database. All `pcb_*` operations are SQL on the 20 `pcb_*` tables plus `refs`, `links`, `chunks`, `ref_identifiers`, `parts`, `part_footprints`, `part_availability`. |
| `precis.protocol`, `precis.dispatch`, `precis.errors`, `precis.response`, `precis.format`, `precis.handlers._*` (shared view renderers) | the handler |
| `precis.mcpd` | the call-form wrapper and the verb renderer |
| `precis.workers` (`job_types.JobTypeSpec`, `registry.ServiceSpec`, `executors._context`, `parts_refresh`) | the three job types |
| `precis.checklist.status`, `precis.jobs.checklist_sync` | the checklist bridge and the review job |
| `precis.plans` (`templates`: the minter helpers, `Template`, `PlanMint`; `gates.resolve_board`) | the plan templates |
| `precis.utils` (`llm.router`, `http`, `safe_fetch`, `text`, `units`, `slug_ref`, `link_tag_ops`, `search_merge`, ...) | helpers |
| `precis.design.history`, `precis.handlers.conversation`, `precis_web.deps`, `precis_web.plugins`, `precis_web.timefmt`, `precis_web.drive_redirects` | the web pages and the design chat |
| `precis.cli.registry`, `precis.batch_door` | the commands |
| `precis_geom` (without the pcb files), `precis_diag` | the script kernel and the diagnostics the offline run writes |

51 of the 129 Python files import `precis` or `precis_web`. The board kernel
(`ir`, `drc`, `place`, `optimize`, `topoplace/`, `gerber`, `export`, `local`
and their neighbours) does not.

precis-mcp callers of `store.pcb_*` that were guarded there instead of moved:
`precis/workspace/budget.py` (`pcb_apply`), `precis/handlers/job.py`
(`view='run-files'`, `pcb_job_run_files`), `precis/bom_nudge.py`
(`pcb_bom_components`, `pcb_part_design_count`).

When this package is not installed, precis-mcp answers a `get` of a pcb ref
with its handle, title and `kind not installed on this server; data intact`,
leaves `pcb_*` jobs unclaimed, and ignores the tables.

## Tests

Run with `PRECIS_MCP_DIR=<precis-mcp checkout> scripts/test`: pytest in
precis-mcp's dev container, the checkout mounted read-only, this repository
installed beside it, a throwaway PostgreSQL.

On 5 Dec 2026, at the commit that names the bound, against a checkout of
precis-mcp 9.0.0 (`d2c1a15e5`): **7,361 passed, 0 failed, 132 skipped, 6
expected failures** (7,499 tests in 270 files), eight to nine minutes on six
workers. 1,359 of the
tests need the database, 149 more are marked `slow`, and 5,991 are neither.

### Which tests are here: measured, not sorted by file name

272 test files with 4,737 test functions came over. Each test case (8,222 as
pytest counts parameters) was run once under a trace (`sys.monitoring`) that
recorded which functions of `precis_pcb` and `precis_geom/pcb*.py` it ran,
and its source was read for what it names. A case is a pcb test when one of
these holds, and a core test otherwise:

- it ran a function of this package beyond the five that a hub boot, a
  web-app boot or a search across kinds runs whatever the test is about
  (`PcbHandler.__init__`, `PcbHandler.search_hits`,
  `PcbHandler._card_search`, `web.register`,
  `PcbKindHooks.auto_check_evaluators`);
- its source, or a helper, fixture or constant of its file that it uses,
  names something imported from this package;
- it reads a file of this package (scripts, templates, guides, data, example
  boards) or names the kind, a `/pcb` route, a `pcb_*` table, operation or
  job type in a string.

In the three files that run one function over many kinds
(`test_log_view_kinds.py`, `test_raw_view_handler_kinds.py`,
`test_diag_conformance.py`) the trace and the parameter decide each case.
Eleven functions were decided by reading, against the rule: nine are pcb
tests (they check helpers of pcb test files and run nothing of the package)
and two are core tests (they import a parts-catalogue function that is
`precis.store._parts_ops` now).

Result: **7,439 pcb tests and 783 core tests**, and 11 more core tests in
`tests/workspaces/test_geom_wheel_imports.py`, which never left precis-mcp.
The pcb tests are here. The core tests were cut here and are precis-mcp's to
keep. 239 files hold pcb tests only; the other 33:

| File | core | pcb | Here |
|---|---:|---:|---|
| `tests/precis_web/test_refs_drive_kind_detail.py` | 4 | 4 | yes, the pcb tests |
| `tests/test_auto_check.py` | 50 | 9 | yes, the pcb tests |
| `tests/test_bom_nudge.py` | 14 | 2 | yes, the pcb tests |
| `tests/test_checklist_pcb.py` | 2 | 23 | yes, the pcb tests |
| `tests/test_checklist_verdict_inputs.py` | 1 | 11 | yes, the pcb tests |
| `tests/test_chem_polite_fetch.py` | 12 | 0 | no: deleted, the whole file is core |
| `tests/test_datasheet_facts.py` | 34 | 3 | yes, the pcb tests |
| `tests/test_datasheet_handler.py` | 48 | 0 | no: deleted, the whole file is core |
| `tests/test_diag_conformance.py` | 19 | 4 | yes, the pcb tests |
| `tests/test_linkable_parts.py` | 25 | 5 | yes, the pcb tests |
| `tests/test_log_view_kinds.py` | 21 | 2 | yes, the pcb tests |
| `tests/test_mcp_slim_schema.py` | 58 | 3 | yes, the pcb tests |
| `tests/test_pcb_batch_door.py` | 8 | 15 | yes, the pcb tests |
| `tests/test_pcb_catalog.py` | 20 | 8 | yes, the pcb tests |
| `tests/test_pcb_catalog_v2.py` | 6 | 0 | no: deleted, the whole file is core |
| `tests/test_pcb_datasheet_pull.py` | 50 | 7 | yes, the pcb tests |
| `tests/test_pcb_design_chat.py` | 2 | 38 | yes, the pcb tests |
| `tests/test_pcb_easyeda_polite.py` | 4 | 2 | yes, the pcb tests |
| `tests/test_pcb_footprint_op.py` | 1 | 25 | yes, the pcb tests |
| `tests/test_pcb_jlc_api.py` | 33 | 0 | no: deleted, the whole file is core |
| `tests/test_pcb_jlc_library.py` | 15 | 0 | no: deleted, the whole file is core |
| `tests/test_pcb_jlc_pacing.py` | 3 | 6 | yes, the pcb tests |
| `tests/test_pcb_jlc_safety.py` | 10 | 3 | yes, the pcb tests |
| `tests/test_pcb_part_live.py` | 57 | 5 | yes, the pcb tests |
| `tests/test_pcb_passive_rating.py` | 6 | 21 | yes, the pcb tests |
| `tests/test_pcb_rows.py` | 1 | 27 | yes, the pcb tests |
| `tests/test_plans_gates.py` | 105 | 8 | yes, the pcb tests |
| `tests/test_raw_view_handler_kinds.py` | 10 | 1 | yes, the pcb tests |
| `tests/test_sandbox_read_mcp_socket.py` | 47 | 10 | yes, the pcb tests |
| `tests/test_supply_vendor.py` | 42 | 0 | no: deleted, the whole file is core |
| `tests/workers/test_card_describe.py` | 49 | 1 | yes, the pcb tests |
| `tests/workspaces/test_geom_trace.py` | 26 | 1 | yes, the pcb tests |
| `tests/workspaces/test_geom_wheel_imports.py` | 11 | 0 | no: never left precis-mcp |
| **33 files** | **794** | **244** | |

In a file that is still here, the core tests are the test functions of the
file at precis-mcp's commit `018eb3def` that this repository's file no
longer has. Six functions run over kinds (`test_log_advertised`,
`test_log_view_shows_event`, `test_raw_renders_stored_record`,
`test_diag_is_wire_valid`, `test_failure_yields_one_anchored_error`,
`test_probe_returns_count_digest_sample`): they are here with the pcb
parameters only, and precis-mcp keeps them with the others.
`tests/test_tool_args_reachability.py` checks `PcbHandler` only (precis-mcp's
copy samples its own handlers), and three tests of
`tests/test_pcb_design_chat.py` lost the parameter `se`.

### Tests that are not from the import

- `tests/test_plugin_registration.py` (30 cases, new): the entry points
  load, precis resolves the handler and each hook, the store operations are
  attached, the web registration adds routes, templates, filter and scripts,
  and the two shared vocabularies equal precis-mcp's copies. Five cases start
  a fresh interpreter each and check that precis knows the three job types
  and holds their service rows whichever is imported first: precis's service
  table, its job types, or one of the three modules here.
- `tests/test_pcb_plan_templates.py` (20 cases): the 13 test functions
  precis-mcp had for the two plan templates and their loop bodies at
  `018eb3def`, 7 in `tests/test_plans_templates.py` and 6 in
  `tests/test_plan_dispatch.py`, and one new test. Those two files were not
  part of the import and are not in the measured table; precis-mcp cut the
  functions in `57e70f37a`. Each test calls the minter of this package where
  the original went through precis-mcp's `TEMPLATES` or `mint_body`.
  `test_childless_route_loop_mints_its_first_iteration_once_unblocked` runs
  precis-mcp's dispatcher and puts `route-fix` into its table of loop bodies
  for its own length. `test_put_mode_plan_route_loop_passes_its_args` goes
  through the todo handler and cannot pass while nothing is registered (see
  "Expected failures"). New:
  `test_route_fix_brief_is_written_for_this_repository`: the brief of the
  route-fix slicer names files that exist here, this repository's runner and
  its two lint commands, and no check this repository does not have.
- On the branch `standalone`: `tests/docstore_contract.py` is the contract
  of a document store as one function over a store factory
  (`check_store(make, api)`, 16 rules, standard library only, nothing of
  this package), written to be copied to where another store is built.
  `tests/test_pcb_docstore.py` (55 cases) runs it against both stores, one
  case per rule, and has what is of these two stores only.
  `tests/test_pcb_design_files.py` (53 cases) covers the form: the batch
  and its two halves, every document through both stores, the revision and
  staleness rules, the unit a design is written as, two writers, the
  messages of the schema check, the two commands, and the worked design
  against its generator. `tests/test_pcb_export_files.py` (29 cases,
  database) is the proof of the export, and `tests/test_pcb_design_ops.py`
  (17 cases, no database) of the work on a design in files; see "Which
  way this goes".
- Four pcb tests that sat in test files of the se kind, handed over by the
  session that split precis-se: `tests/test_pcb_group_offset_rot.py` (1),
  `tests/workspaces/test_pcb_steps.py` (2),
  `tests/workspaces/test_pcb_out_run.py` (1).

### Changed tests

- `tests/test_pcb_dead_exports.py`: the gate reads this package's modules
  and treats the entry-point modules as reached by the host. Three
  allow-list entries for modules that are `precis.vendor` now were removed;
  two were added (`local.py::probe`, called by name through the lazy door of
  `precis_geom.pcb`, and `checklists.py::sync`, see "Not wired up"). The
  four minters of `plan_templates.py` are four more cases, and they pass:
  the two tables of that module name them, which the gate counts as a
  caller. Nothing reads the tables (see "Not wired up"). On `standalone`
  twelve entries more (87 skipped cases of the gate): `read_json`,
  `write_json`, `write_bytes` and `delete` of the document store and its
  two implementations. They are part of the interface the packages share,
  and no module here calls them, because `design_files` reads with `read`
  and writes a design as one unit with `apply`.
- `tests/test_mcp_slim_schema.py`, `tests/test_web_pcb_drc_badge.py`,
  `tests/test_pcb_rows.py`, `tests/test_pcb_review_job.py`: set-up only (a
  local fixture for the server profile, the template directory, a path, the
  checklist directory).
- `tests/test_pcb_pinout.py`, `tests/test_pcb_pinout_preview.py`: three
  assertions compared a list of coordinate pairs with one `pytest.approx`.
  pytest 9.2 refuses a nested sequence there (`TypeError`); each pair has
  its own `approx` now. Found by `scripts/ci`, which resolves the newest
  pytest; the dev container has 9.1.
- `tests/test_pcb_geometry_round11.py`: the stand-in design of
  `test_offline_model_exports_the_placed_slot_to_excellon` has
  `fixed_copper=[]`. The kernel's model reads the fixed copper of the
  design since the work on files (`standalone`), and the stand-in did not
  have the field the real one always has.
- Everywhere: the import paths.

### Expected failures

One is new and strict (it fails the run when it starts passing).

`tests/test_pcb_plan_templates.py::test_put_mode_plan_route_loop_passes_its_args`:
the todo handler answers `unknown plan template 'route-loop'` until this
package registers its plan templates (see "Not wired up").

`tests/test_pcb_workspace_import.py::test_the_summary_of_the_job_says_what_became_of_the_run`,
both cases, was a strict expected failure in 0.1.0: precis-mcp 9.0.0 leaves
the import of a run out of the summary of its sandbox job. 9.0.1 names it,
and both cases are plain tests on `standalone`.

Three came with the import, with their reasons in the files:
`tests/test_pcb_examples_route.py::test_example_routes_fully_at_drc_zero`
for `esp32c3` and `usbc_attiny` (the router does not finish these boards
yet) and `tests/test_pcb_topoplace_route.py::test_build_wires_rate_printed`.

### Skipped

| Tests | Count | Why |
|---|---:|---|
| `tests/test_pcb_dead_exports.py` | 76 | The allow list of the dead-export gate: one case per export that nothing calls yet, each with its reason in the file. 74 came with the import. |
| `tests/test_pcb_topoplace_invariant.py` | 45 | They read board exports from `scratch/`, which is not in git; they skipped in precis-mcp for the same reason. |
| `tests/test_pcb_examples_route.py`, the long boards | 3 | Opt-in with `PRECIS_PCB_LONG_BOARDS=1`; meant for a nightly job. |
| `tests/test_pcb_examples_route.py::test_long_boards_job_runs_exactly_the_long_boards` | 1 | New skip: `check.yml` here has no `long-boards` job (see "The two workflow files"). |
| `tests/test_pcb_epro_export.py`, `test_pcb_epro_import.py`, `test_pcb_epro_reader.py` | 4 | They need an EasyEDA Pro project file that is not in git (`PRECIS_EPRO_FIXTURE`). |
| `tests/test_pcb_render_fixture.py`, `tests/test_pcb_topo_bench.py` | 2 | Tools run by hand, opt-in by environment variable. |
| `tests/workspaces/test_pcb_shape.py::test_se_binding_is_the_same_derivation` | 1 | New skip: it compares with `precis_se.board`, and precis-se is not installed in the test container. It runs where both packages are. |

## What the package needs from precis-mcp

A release, which exists since 5 Dec 2026:

- **precis-mcp 9.0.0, with the plugin seams and without the pcb kind.**
  The release before it on PyPI (8.37.0) has the kind and ships its own
  `precis_geom/pcb.py`; installed beside this wheel the two write the same
  files. The dependency of 0.1.0 is therefore `precis-mcp>=9.0.0`.
- **precis-mcp 9.0.1 for 0.2.0 (`standalone`).** Its job summary says what became
  of the run of a sandbox job, and its upload door takes the `planes` of a
  batch. The tests hold it to both, so the dependency there is
  `precis-mcp>=9.0.1`.
- **That release does not admit mcp 2.** precis-mcp at `6ef67956e` required
  `mcp[cli]>=1.0,<3`. An install without its lock file took mcp 2.3.0,
  which has no `mcp.server.fastmcp`, and `precis.server` did not import:
  ten cases of `tests/test_sandbox_read_mcp_socket.py` failed and
  `tests/test_mcp_slim_schema.py` was not collected. Reported on 5 Dec 2026
  and answered the same day: precis-mcp requires `mcp[cli]>=1.30,<2` since
  `125a1f159`, and so does 9.0.0. This package sets no cap of its own.

Asked of precis-mcp on 5 Dec 2026 and answered in its commit `0b5336359`:

- **Discovery of the job types at first use.** precis loaded the plugin job
  types when its service table was first imported and kept the result. When
  that first import came from one of the three modules here, precis loaded
  that module half-initialised, logged `failed to load` and did not know the
  job type for the life of the process. Since `0b5336359` the discovery
  happens when the job types or the service rows are first read, and
  `registry.all_services()` lists the built-in rows with the plugins'.
  `precis_pcb/job_types/__init__.py` still imports
  `precis.workers.registry` before its modules, which prevented the loss
  with the older precis-mcp; the import is marked `REMOVABLE`, and the five
  import orders pass against `125a1f159` without it.
- **Three warnings at every start.** precis merged the service rows of the
  plugin job types twice and warned the second time (`a built-in service row
  already has the name`). Since `0b5336359` the rows are merged once and
  the warnings are gone.

Seams precis-mcp does not have yet:

- **The arguments of a plugin's plan template.** At `b3f849a0c` the todo
  handler passes a fixed set of names to a template (`gripe_id`, `section`,
  `lane`, `repo`, `slices`, `glue`, `bump`, `pr`, `title`, `summary`,
  `vendor`, `head`). `pcb-pipeline` requires `board` and `route-loop` takes
  `iterations`, `after` and `context`; none of the four reaches the
  template, through the handler, the mcp-dispatch kind or the tool schema.
- **Test helpers as importable modules.** `precis.testing` gives the
  database fixtures. The suite also uses helper modules of precis-mcp's
  `tests/` (`_fakes.py`, `_timing.py`, `_script.py`, `hintcheck.py`,
  `_canon.py`, `_refs.py`, `_node.py`, `_network.py`,
  `workspaces/_script.py`, `workers/_helpers.py`, `precis_web/conftest.py`)
  and five autouse fixtures of its `tests/conftest.py`. They are copies
  here, taken at `018eb3def`, and will drift.
- **`scripts/coderef`.** `tests/test_pcb_dead_exports.py` loads it from the
  precis-mcp checkout the runner mounts.

To settle with precis-mcp:

- Settled in precis-mcp 9.0.1: with 9.0.0 the summary of a sandbox job
  says nothing of the import of its run. The harvest of 9.0.0 writes the
  message with the kind as the manifest spells it (`pcb run imported:
  ...`, `pcb run import refused: ...`), and its `summarize` keeps the
  messages that begin `PCB run import`
  (`precis/workers/executors/_sandbox_harvest.py`). The summary is the
  only place the messages go, so a job whose run was refused looks like
  one that was imported. The design is imported and the trace bound either
  way. 9.0.1 keeps the messages of the import apart and puts them in the
  summary.
- Settled in precis-mcp 9.0.1: the upload door (`precis.batch_door`)
  refused a batch with `planes`, the section `put(kind='pcb')` takes since
  the work on `standalone`. `planes` is among its keys now.
- `examples/boards/` is copied here; precis-mcp still has it.
- The record code `pb` (see "Not wired up").
- `precis_pcb.web.design_turn` is a copy of the chat engine cut down to pcb.
  If precis-mcp offers the kind-neutral part of `precis_web.design_turn` for
  import, the copy goes.
- `PIN_ETYPES` and `CAP_DIELECTRIC_RANK` exist twice (here and in
  `precis.vendor`); a test keeps them equal.
- The allow list of the dead-export gate had three entries for modules that
  are `precis.vendor` now (`jlc_api.py::reset_live_cache`,
  `catalog.py::refresh_parts_from_sqlite`,
  `datasheet_facts.py::PinFact.missing`). They were removed here and belong
  to whatever gate precis-mcp keeps for those modules.
- The tests with the verdict `core` in the measured table (see "Tests") were
  cut here and are precis-mcp's to keep.
- The dev image has neither `mcp-dispatch` nor `precis-static`;
  `scripts/test` adds them for each run.
- Three scripts call scripts of precis-mcp that are not in this repository:
  `scripts/pcb-loop` and the usage text of `scripts/pcb-topo-render` call
  `scripts/dev`, and `scripts/pcb-snapshot export-prod` calls
  `scripts/prod-psql`.

## The two workflow files

`.github/workflows/check.yml` was rewritten on 5 Dec 2026, on the owner's
word in the session that prepared 0.1.0. `workflow.yml` is the
placeholder's, was not edited, and needs no change to publish 0.1.0: it
calls `check.yml`, refuses a tag that is not the version, builds and
publishes.

`check.yml` is one job. It sets up node 24 and uv, then calls the six steps
of `scripts/ci` and nothing else, so the same checks run on a developer's
machine (`scripts/ci`, or `scripts/ci <step>`):

| Step | What it proves |
|---|---|
| `lint` | `ruff check` and `ruff format --check` pass, with the ruff of the dev group. |
| `build` | The wheel and the sdist build. |
| `wheel` | `scripts/check_wheel.py`, standard library only: the changelog has a heading for the version; no line carries the mark of something to settle before a release; the requirement on precis-mcp has a lower bound; name, version, requirements and entry points of the wheel are those of `pyproject.toml`; the wheel holds every file under `src/` and nothing else, and of `precis_geom` only the four pcb modules. |
| `install` | The wheel, its `web` extra and the dev group install into an empty environment. This resolves precis-mcp and all it needs from the index. |
| `entry-points` | Every entry point loads from the installed wheel; precis knows the three job types and resolves the handler; the four `precis_geom/pcb*.py` files are in the `precis_geom` package and precis-mcp ships none of them (an older precis-mcp does, and fails here). |
| `test` | `pytest -m "not db and not slow"`: the tests that need no database. |

Measured on 5 Dec 2026 in a `python:3.13-slim` container (Linux, arm64,
Python 3.13.18, uv 0.13.10 as in `check.yml`, node 20 from the distribution
where `check.yml` sets up node 24), on a copy of the tree, with `CI=true`.
The install step took precis-mcp 9.0.0 from the index; its packages were
in uv's cache from the run before, which took 5 s for the step:

| Step | Result | Time |
|---|---|---:|
| `lint` | passed | under 1 s |
| `build` | passed: the wheel and the sdist | 2 s |
| `wheel` | passed: 14 checks | under 1 s |
| `install` | passed: precis-mcp 9.0.0 | under 1 s |
| `entry-points` | passed: 9 entry points loaded, the 4 modules found | 3 s |
| `test` | passed: 5,175 passed, 35 skipped (5,210 tests) | 75 s |

The checkout must not be at `/work`: that path is the default work root of
the tracer in `precis_geom` (`PRECIS_WS_WORK_DIR`), and 72 tests of script
traces fail in a tree there. GitHub checks out elsewhere.

What `check.yml` does not run:

1. **The tests that need a database** (1,359 of the 7,499, in 107 files).
   They need a PostgreSQL with pgvector, `PRECIS_TEST_PG_URL`, and
   precis-mcp's migrations; `scripts/test` runs them in precis-mcp's dev
   container.
2. **The tests marked `slow`** that need no database (149). `scripts/test`
   runs them.
3. **The dead-export gate** (`tests/test_pcb_dead_exports.py`, 782 cases).
   It loads `scripts/coderef` from a precis-mcp checkout named by
   `PRECIS_MCP_DIR` and is skipped as a whole without one. A second
   checkout step (precis-mcp at the tag of the lower bound) would add it.
4. **The long example boards.** precis-mcp ran them nightly in a job named
   `long-boards`.
   `tests/test_pcb_examples_route.py::test_long_boards_job_runs_exactly_the_long_boards`
   checks such a job against the boards and is skipped while `check.yml`
   has none.

Nothing fails the job on purpose. Until precis-mcp 9.0.0 was on the index
two steps did: `wheel`, because the bound was missing, and `entry-points`,
because the `install` step took precis-mcp 8.37.0, which ships the pcb
modules of `precis_geom` itself.

For the tag `v0.1.0`: precis-mcp 9.0.0 is released and is the bound; the
date and the version are in `CHANGELOG.md` and `README.md`; `scripts/ci`
passed whole against that release in a clean Linux container (the table
above). What is left is that the branch is on `main`. To run `scripts/ci`
against a precis-mcp that is not on the index, name a wheel built from its
checkout in `PRECIS_PCB_CI_WITH` (`scripts/ci --help`).

## Which way this goes

The plugin form above is the first step either way. The owner said on
5 Dec 2026 that he is happy for pcb to use just the mcp-dispatch interface
with its state in files, possibly as a separate server. Under that reading
the package would depend on `mcp-dispatch` and not on `precis-mcp`, keep a
design as a directory of files, and declare what only a host can give (jobs,
web pages, the parts catalogue, search and links). The proposal for it was
sent to the coordinating session, and its first steps are 0.2.0, the branch
`standalone`, cut from the commit that prepares 0.1.0:

1. **The file form, written down.** `docs/design-files.md` describes it and
   `src/precis_pcb/data/design-files.schema.json` is its schema.
   `precis_pcb.design_files` loads and writes a design and checks every
   document against the schema; `precis_pcb.docstore` is the store it writes
   through. Neither imports precis (a test starts a fresh interpreter and
   looks). `examples/designs/blinky` is a worked design and
   `examples/designs/make.py` makes it again, byte for byte.

   The store is an interface over named documents: a relative name in
   lower case, JSON or bytes by the name's ending, a revision per document
   that is read with the content in one call and that every write names as
   the one it replaces, and several changes as one unit (`apply`), which a
   store makes whole or not at all when it says it is atomic. A directory
   on disk is one implementation (not atomic) and a dict in memory the
   other. Records of a database (a JSON value or a blob per record, the
   record's hash as the revision, a unit in one transaction) fit the
   interface and are not written here. Nothing in the form needs a file
   system: no directories, no modification times, no appending. It does
   not need an atomic unit either, because each derived document names the
   design revision it belongs to: a design written halfway reads as a
   design with stale documents. The interface is one shape for the
   packages that keep documents (precis-se has the same); the contract is
   `tests/docstore_contract.py`, and the interface with its two plain
   stores is meant to move to mcp-dispatch.

   A design name with a capital is not a document name, and the database
   has no such rule for the name of a pcb design. `precis pcb export-files`
   reports such a design and does not write it; how it is to be named in
   files is not settled here.

   Where the form differs from the proposal: `footprints.json` is one
   document and not a directory (it is the file a board script and the
   offline kernel already read beside `main.py`); a check names the routes
   it judged as well as the design revision; on disk a JSON document is
   written to be read and compared (sorted keys, a member per line, short
   containers on one line), and its revision is taken of the value, not of
   the spelling; the worked design is `blinky` (two parts, routed in under
   two seconds), and the tests take the larger `nano` board through both
   stores.

2. **The export, on the plugin as it is.** `precis pcb export-files --root
   DIR [SLUG ...]` (`precis_pcb.export_files`) reads designs through the
   store operations and writes each in the file form. Its session is
   read-only, so PostgreSQL refuses a write whatever the code does. Before
   a design is written it goes through a store in memory and back, and the
   documents that come back must give the batch `board_batch` gives for it;
   a design that does not is reported and skipped.

   Proven on the test database (`tests/test_pcb_export_files.py`, 13
   cases) with a design that has fixed copper, an authored and a derived
   plane, router copper, both run summaries, a claimed phase, two check
   runs, a snapshot and notes: the documents give back the stored batch and
   each other document equals what its store reader returns; the database
   is the same before and after; an unchanged design exports to the same
   documents; and the exported batch, put back under another name and
   exported again, gives the same `board.json` batch and the same poses,
   and the two designs get the same findings from the checker. It has not
   been run on the production database.

   What the export showed about the form: the authored phase and the
   summary of the last placer run needed a place (`board.json` `phase`,
   `placement.json` `last_place`); the batch the database gives carries
   what runs derived (planes marked `source`, `meta.last_route`,
   `meta.last_place`), and the export takes that out of `board.json`;
   check runs had no reader that lists them (`pcb_drc_runs_list` is new);
   `put` dropped the `planes` section of a batch without a word, so a batch
   read with `board_batch` and put back lost its plane assignments unless
   each went through `op='plane_net'` (it takes the section since step 3,
   see below); this package writes an event only
   when a design is deleted, so `log.jsonl` holds what the core recorded
   for the design and is often absent;
   and five things had no reader or no place and were not exported: the
   order record of the board row (`jlc_order`), fold lines, netlist
   snapshots before the latest, the note beside a net's route status, and
   of a fixed copper row the kind and version of what made it and the
   row's own `meta` (`pcb_fixed_copper_put` wants the first two, so fixed
   copper from an import could not be written back from the files as they
   were). The export named the first two in its output when a design had
   them. Step 3, below, closes all five.

3. **The export as a complete copy, and the two gaps of `put`.** By the
   ruling that designs live as files after the port, the `pcb_` tables are
   not carried into the new layout, so what the export leaves out exists
   only in a dump.

   `put(kind='pcb')` takes the `planes` section of a batch
   (`pcb_apply_planes`, under the checks of `op='plane_net'`), and a batch
   from `board_batch` put back keeps its plane assignments.
   `pcb_fixed_copper_list` gives the kind, the version and the `meta` of a
   row, `placement.json` carries them, and `pcb_fixed_copper_restore`
   writes such rows back: the test compares the columns of the table.

   The form stays form 1, because 0.1.0 did not carry it. Fold lines are in
   `board.json` (`fold_lines`) and of the revision: they say what the board
   is. So is `board_meta`, every key of the board row's `meta` that is
   exported as nothing else (`process`, `placement_sides`,
   `stackup_preset`): the checker and the engines read them. The record of an order is its own document, `order.json`, and not of
   the revision: it is written when a board is ordered and changes nothing
   of the board. Everything else goes to `archive/`, which the loader does
   not read and the revision does not cover: `archive/rows/<table>.json`
   holds every row of every `pcb_` table of the design, live and retired,
   with every column (`pcb_archive_rows`, one statement, built from the
   list of tables `op='fork'` copies); `archive/history.json` what
   `precis.design.history` holds; `archive/ref.json` the ref row. The live
   rows are so in the files twice. That was chosen over an archive of only
   what the form lacks because completeness is then a list to check and
   not an argument per column: `export_files.NOT_EXPORTED` is the list of
   columns that go to no document, it is empty, and
   `test_every_column_of_every_pcb_table_is_in_a_document` holds the
   archive against `information_schema`.

   Not `pcb_` tables and not in the files: what precis keeps about a
   design's ref in its own tables (tags, links, jobs; the events are in
   `log.jsonl`), the other `design_` tables of the core, and the part
   catalogue.

   Retired designs. A design that was deleted is exported too, because
   after the port the export is the only copy of it. It is written as its
   archive alone, under its slug, with no `board.json`: `pcb_delete`
   retires the ref and, in the same transaction, the live rows of six
   tables, so `board_batch` gives an empty board for it and a `board.json`
   would say something false. What the design was is in the archive: the
   rows the delete retired carry the ref's `retired_at`. The events go to
   `archive/events.json`, since there is no `log.jsonl` without a design.
   The slug is not a safe name for every retired design: the core gives the
   slug of a retired ref to a later ref of the same name
   (`insert_ref`, "reclaim on conflict"), and the retired one then has
   none. Such a design is written as `retired-<ref id>`. So the export
   lists retired designs by ref id (`pcb_retired_ref_ids`), not by slug.
   Nothing reads a retired design back from its archive.

   The batch against the rows. The proof of step 2 compared two batches
   (the design's and that of its copy), so it could not see what
   `board_batch` drops, and it dropped facts of a part: `polarized`,
   `supply`, the pad overrides of `op='pad'`, `label_spot`, `fixed_side`
   and `group_fixed` of `op='move'`; and a role's `fanout` and a
   footprint's `note`. `put` also refused the `roles` section in the shape
   the batch has, so a design with a role did not go back at all. The
   archive had every one of these; the living form did not. Now the batch
   carries them, `put` takes them for a new part and takes both shapes of
   `roles`, and the proof compares the rows of the design with the rows of
   its copy, table by table and column by column, without ids and times
   (`test_a_design_put_back_from_its_export_has_the_same_rows`; the
   generator design is compared the same way). What a batch leaves out is
   a list in that test, each with its reason and each shown to be in the
   archive: `pcb_instances.room_id`, the courtyard and centroid snapshot
   on a component, and the `frame` stamp of a script run. The test design
   has what the fixtures of this repository know. A database that has
   lived may hold a key in a `meta` that no fixture has, so at the
   rehearsal the keys of every `meta` in the archived rows are to be
   listed against the keys the batch carries or is known to leave.

   Reading back. `precis_pcb.design_ops` works on a design in a
   `DocumentStore` with no row in a `pcb_` table: `move`, `plane_net`,
   `class_rules`, `profile`, `phase`, `place`, `route`, `rip` and `check`,
   each loaded, done and written with `expect=` the revision read
   (`tests/test_pcb_design_ops.py`, no database). For a design from files
   to be the board its database twin is, the kernel had to learn four
   things: the `planes` section of a batch, its top-level `profile`, the
   fixed copper in the model it checks, and a generator whose expansion
   the batch already holds (it was expanded a second time).

   The whole check. `check` on files is the database's check
   (`check_run.run`: electrical rules, measures, furniture, the
   comparison with the run before), run unchanged over
   `precis_pcb.design_reader.DesignReader`, a reader over a `Design` with
   the store's reading methods. For five designs it gives what the
   readers of the database give and the check finds the same, word for
   word (`test_design_reader_matches_every_store_read_and_check_phase`;
   what differs is listed there with its reason).

   Still the database's: the batch put with its rules for extending a
   design, the pin and pad operations, `stackup`, `footprint`, `part`,
   `corner_nuts`, `order`, `review`, `fork`, the imports, the topo
   placer, queued jobs, and every `get` view. The views could run over
   the same reader; none does yet.

The package still depends on precis-mcp and the plugin still keeps its
designs in the database: 0.2.0 is not a file backend, and neither is
0.3.0, which moves the reads of a design onto documents for a handler that
is given a host (none is given yet), adds `head.json` with `history` and
`undo`, and completes the export (`trace.json`, the bindings of parts).
Not finished: the kind served from documents (writes, jobs, web pages).
Not started: the server on mcp-dispatch. No command reads the form back into the database.
