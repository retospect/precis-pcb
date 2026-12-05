# SPLIT-NOTES: precis-pcb after phase 3

The pcb kind of precis, moved out of precis-mcp at its commit
`018eb3def9d1ef60c29140c8bcb7a80f8566a448` (5 Dec 2026) and made to run as a
plugin of it. This file says what is where, what was changed beyond moving,
what is not wired up, and what the package still needs from precis-mcp.

Branch: `import/from-precis-mcp`. `main` is the placeholder commit (0.0.1, no
code). Nothing is released. File history was not carried over: for the past of
a file, run `git log <old path>` in precis-mcp at the commit above; the old
paths are in the table below.

## State

- The package imports, its entry points load, and precis-mcp serves the kind
  when both are installed in one interpreter.
- Tests: see "Tests" below for the counts and for every test that was cut,
  deleted or is skipped.
- The matching precis-mcp is its branch `split/pcb-se-out`, which is not
  released. `pyproject.toml` therefore names `precis-mcp` without a lower
  bound. Set it to the first precis-mcp release that has the seams (and no
  pcb kind of its own) before this package is released.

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
   `doc_skill`). precis-mcp adds the rows to its service table when it has
   loaded the job types of the plugins, whichever of the two a process
   imports first (its commit `2848631df`; a test here runs both orders).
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
  in the wheel, but precis-mcp's boot sync (`precis/jobs/checklist_sync.py`)
  reads only its own bundled directory. Rows already in a database stay.
  Until precis-mcp has a seam, `precis_pcb.checklists.sync(store)` reconciles
  them by hand.
- **Skill-eval cases** (`data/skill-evals/`): precis-mcp's runner reads only
  its own directory.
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
  `_todo_ids`). **Nothing registers it**: at precis-mcp's commit `2848631df`
  there is no seam for a plugin's rows, so `put(kind='todo', mode='plan',
  template='pcb-pipeline')` answers `unknown plan template`, and the
  dispatcher closes a loop whose body is `pcb-fix` or `route-fix`. Changed
  against the original: the slicer brief of `route-fix` names
  `src/precis_pcb/topoplace/wires.py` (was `src/precis/pcb/...`); the loop
  cap of `pcb-pipeline` and the task class `pcb` are defined here. Before
  `route-loop` is registered, its slicer brief needs a reading: it was
  written for precis-mcp's repository (it measures `origin/main` and asks
  each slice for `scripts/test --typecheck`, which the runner here does not
  have). The plan gate `drc-clean` works: it is the hook `drc_clean_verdict`.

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

At the end of phase 3, against precis-mcp's branch `split/pcb-se-out`
(head `2848631df`, with uncommitted work of 5 Dec 2026 on top): **7,356
passed, 0 failed, 132 skipped, 6 expected failures** (7,494 tests in 270
files), eight to nine minutes on six workers.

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

- `tests/test_plugin_registration.py` (27 cases, new): the entry points
  load, precis resolves the handler and each hook, the store operations are
  attached, the three job types have their service rows whichever of the job
  types and the service table a process imports first, the web registration
  adds routes, templates, filter and scripts, and the two shared vocabularies
  equal precis-mcp's copies.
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
  `test_route_fix_brief_names_files_of_this_repository`.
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
  caller. Nothing reads the tables (see "Not wired up").
- `tests/test_mcp_slim_schema.py`, `tests/test_web_pcb_drc_badge.py`,
  `tests/test_pcb_rows.py`, `tests/test_pcb_review_job.py`: set-up only (a
  local fixture for the server profile, the template directory, a path, the
  checklist directory).
- Everywhere: the import paths.

### Expected failures

Three are new and strict (they fail the run when they start passing).

`tests/test_pcb_workspace_import.py::test_sandbox_harvest_binds_trace_to_producing_job_only_on_success[True]`
and `::test_sandbox_import_refusal_keeps_artifacts_and_is_in_summary`:
precis-mcp's harvest summary says `pcb run ...` since the split; the tests
expect `PCB run ...`. Open with precis-mcp.

`tests/test_pcb_plan_templates.py::test_put_mode_plan_route_loop_passes_its_args`:
the todo handler answers `unknown plan template 'route-loop'` until this
package registers its plan templates (see "Not wired up").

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

A release first:

- **A precis-mcp release with the plugin seams and without the pcb kind.**
  The newest release on PyPI (8.37.0) still has the kind and ships its own
  `precis_geom/pcb.py`; installed beside this wheel the two write the same
  files. Until that release exists the dependency has no lower bound, and
  the package can be installed only against a checkout of precis-mcp's
  branch `split/pcb-se-out`.

Seams precis-mcp does not have yet:

- **Checklist definitions of a plugin.** The boot sync reads its own
  directory only (see "Not wired up").
- **Skill-eval cases of a plugin.**
- **Plan templates of a plugin**: a way to add rows to the templates and the
  loop bodies that `put(kind='todo', mode='plan')` and the dispatcher read,
  and for a template's own arguments (`board`, `iterations`, `after`,
  `context`) to reach it through the todo handler, the mcp-dispatch kind and
  the tool schema (see "Not wired up").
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

- The harvest summary of a sandbox run says `pcb run imported:` since the
  split (was `PCB run imported:`). Two tests expect the old text and are
  marked as expected failures (strict) until precis-mcp says which is meant.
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

`.github/workflows/check.yml` and `workflow.yml` are the placeholder's and
were not edited. `check.yml` builds the wheel and checks that it installs
under its name and version; it runs no test.

What they need, in the order it matters:

1. **`check.yml`, the install check.** `uv run --with dist/*.whl` resolves
   `precis-mcp` from PyPI. Today that is 8.37.0, which has the pcb kind: the
   check passes and proves only that the wheel builds and carries its name
   and version. Once the precis-mcp release with the seams exists, set the
   lower bound in `pyproject.toml`; the check then also proves that the two
   install together. Add a step that imports the package and loads its
   entry points (what `tests/test_plugin_registration.py` does).
2. **`check.yml`, the tests.** None runs. To run the suite the job needs:
   precis-mcp from the index (see 1); a PostgreSQL service with pgvector and
   `PRECIS_TEST_PG_URL` pointing at it; node (the page-script tests); the
   `dev` dependency group; and a timeout well above the present 10 minutes
   (the suite takes about 9 minutes on 6 workers of a laptop). The tests
   that need no database (`pytest -m "not db and not slow"`, what
   `scripts/test --fast` runs) need no service and are the smallest useful
   first step.
3. **`check.yml`, lint.** `uvx ruff@0.17.3 check` and `format --check`.
4. **A `long-boards` job.** precis-mcp ran the long example boards in a job
   of that name. `tests/test_pcb_examples_route.py::test_long_boards_job_runs_exactly_the_long_boards`
   checks the job against the boards and is skipped while `check.yml` has no
   such job.
5. **`workflow.yml`.** The publishing path needs no change. Before the first
   `v*` tag: the version is `0.1.0` (the tag must equal it; `0.1.0.dev0`
   would publish a development release), the lower bound of 1 is set, and
   the branch is on `main`.

## Which way this goes

The plugin form above is the first step either way. The owner said on
5 Dec 2026 that he is happy for pcb to use just the mcp-dispatch interface
with its state in files, possibly as a separate server. Under that reading
the package would depend on `mcp-dispatch` and not on `precis-mcp`, keep a
design as a directory of files, and declare what only a host can give (jobs,
web pages, the parts catalogue, search and links). None of that is started;
the proposal for it was sent to the coordinating session.
