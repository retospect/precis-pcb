# SPLIT-NOTES — precis-pcb, phase 1 (move)

Source: precis-mcp commit `018eb3def9d1ef60c29140c8bcb7a80f8566a448` (origin/main at the time, 5 Dec 2026).
The files on this branch (`import/from-precis-mcp`) are that commit's pcb
files, copied unchanged except for one rename: `src/precis/pcb/` is
`src/precis_pcb/` here (minus the vendor modules listed below). Every other file
sits at its original relative path, so `src/precis/handlers/pcb.py`,
`src/precis/store/_pcb_ops.py`, `src/precis_geom/pcb.py`,
`src/precis_web/routes/pcb.py`, `tests/...` are where they were. `main` is the
placeholder commit; `pyproject.toml`, `LICENSE`, the workflows and `.gitignore`
are the placeholder's and untouched. git filter-repo was refused in the
agent's sandbox, so file history was not carried over: use `git log <path>` in
precis-mcp at the commit above. precis-mcp side: branch `split/pcb-se-out`, worktree
a checkout of that branch.

**Nothing here imports or runs yet.** That is the next agent's job.

## What moved

- `src/precis/pcb/**` (minus the vendor modules) to `src/precis_pcb/**`: 115 Python
  files and the data files that were beside them, in total with the below 115 src
  Python files / about 135,900 lines.
- Handler `src/precis/handlers/pcb.py`; wrapper `src/precis/mcpd/kinds/pcb.py`;
  store mixin `src/precis/store/_pcb_ops.py` (7,573 lines at the source commit; the
  second commit on this branch cuts the parts-catalogue methods, now core);
  job types `workers/job_types/pcb_{argue,place,review}.py`; `cli/pcb.py` and
  `cli/door.py`; `checklist/pcb.py` (the checklist bridge); `ingest/pcb_epro.py`,
  `ingest/pcb_workspace.py`; auto-check evaluators `placement_legal`,
  `route_complete`, `netlist_drc_clean`; `precis_geom/pcb.py`, `pcb_motifs.py`,
  `pcb_region.py`, `pcb_shape.py`; `precis_web/pcb_design.py`, `pcb_hover.py`,
  `pcb_parts.py`, `quest_board.py`, `routes/pcb.py`.
- Data: `src/precis/data/{pcb_capabilities,pcb_profiles}.json`, the two
  `data/checklists/pcb-*.yaml`, skill evals, the ten `precis-pcb-*-help.md` skills.
- Web assets: `templates/pcb/`, `templates/refs/_quest_board.html.j2`, static
  `pcb-*.js`.
- about 280 test files (all test files that import a moved module, plus the
  `*pcb*`-named ones), `tests/fixtures/pcb*`, `tests/_pcb_outline.py`,
  `tests/workspaces/data/pcb_*goldens.json`; ten `scripts/pcb*` files; four docs.
- `src/precis_web/design_turn.py`: the PRE-SPLIT original, for its `kind == "pcb"`
  branches (digest, vet, dry run, apply, transcript). precis-mcp keeps a reduced
  `design_turn.py` that serves `structure` only; the pcb chat needs its own engine
  (the branches call `precis_web.pcb_design`).

## Deviations from the contract

- `rows`, `padplace`, `clearance`, `pose` moved here (see above).
- `quest_board.py` (+ template), `door.py`, `placement_legal.py` moved here too:
  pcb-only; the core reaches them through hooks.
- The three auto-check evaluators the contract lists as "stays: calls route_state"
  moved here (they import `precis.pcb.route_state`).
- `.github/workflows/check.yml` names `tests/test_pcb_ewod_dogfood.py` and
  `tests/test_pcb_examples_route.py` (lines ~801-951) and `scripts/ship` names
  `tests/test_pcb_dead_exports.py`; left alone, reported to the coordinator.

## Do first (known breakage)

1. `from precis.pcb.<vendor module>` (40 modules) becomes `from precis.vendor.<m>`.
   `precis.pcb` itself becomes `precis_pcb`.
2. `src/precis/store/_pcb_ops.py`: the parts-catalogue methods that now live in
   precis-mcp were cut in this branch's second commit (`parts_import`,
   `parts_bulk_replace`, `_parts_update_availability*`, `parts_search`, `part_row`,
   `part_ref_id`, `ensure_part_ref`, `part_footprint_*`, `parts_by_mpns`,
   `parts_in_package`, and the module helpers `_part_query_soft` etc.). Point the
   judged-transaction context var at `precis.store._parts_ops.AMBIENT_CONN`
   (`_pcb_conn`/`_pcb_tx` stay here). The pcb mixin calls `self.part_ref_id`,
   `self.ensure_part_ref` and friends: they are core `Store` methods now. If this
   package stays an in-process plugin, attach with
   `Store.attach_ops(PcbMixin, prefix="pcb_")` in `precis_pcb/__init__.py`.
3. Handler: mix `hooks.py` (`PcbKindHooks`, in this branch, extracted from the
   core's old call sites) into `PcbHandler`.
4. Register everything in `pyproject.toml` (placeholder today): `precis.handlers`
   (`pcb`), `precis.job_types` (`pcb_place`, `pcb_argue`, `pcb_review`),
   `precis.migrations` (`precis_pcb` namespace: no migrations yet; the 15 sealed pcb
   ones stay in the core), `precis.skills`, `precis.cli` (`pcb`, `door`),
   `precis.handle_codes` if needed (the core still registers `pb`), `precis.mcpd_kinds`
   (`pcb`), `precis.web`.
5. Checklist definitions: the core no longer ships `pcb-tapeout.yaml` /
   `pcb-mech-env.yaml` and its sync (`jobs/checklist_sync.py`) reads only the
   core's `data/checklists`. Rows already in the database stay. There is no group
   for plugin-shipped checklists yet.
6. `precis_geom/pcb*.py`: the core's `precis_geom/__init__.py` now extends its
   package path (`pkgutil.extend_path`), so a distribution can contribute
   `precis_geom/pcb.py` etc.; `precis_geom._board` finds `Board` through
   `sys.modules["precis_geom.pcb"]`. `out.probe(board, ...)` calls `board.probe(selector, label=...)`:
   attach it to `Board`. The precis-geom wheel (`packaging/geom` in precis-mcp)
   still carries the pcb kernel; that packaging is not touched.
7. `precis_web.pcb_design` imports `precis_web.design_turn` (core, reduced now).
8. The core's `precis_web.deps` used to register the Jinja filter `pcb_handle`
   (`precis.pcb.argue.display_handle`); register it from `register(app)` with
   `precis_web.plugins.add_template_filter`.
9. Plan templates in the core (`precis/plans/templates.py`) still mint
   `pcb_place` / `pcb_review` jobs; without this package those rows wait queued.

## Which way this goes (read first)

The core's seams below were built on the assumption that this package would be an
in-process precis plugin (entry points, `Store.attach_ops`, handler hooks). After the
branch was cut the owner said he is happy to use just the mcp-dispatch interface, with
state in files, even as a separate server: the likelier shape is a stand-alone
mcp-dispatch plugin package on the pattern of precis-static (entry-point group
`mcp_dispatch.plugins`, no import of `precis`). The core therefore does NOT carry
a hook for anything that was cut after that message: those branches were simply removed
(see the list in precis-mcp's report: design_turn's se and pcb branches, the se
package route, ...). Treat the "seams" table as what exists in precis-mcp today, not
as a recommendation; which of them stay is decided in precis-mcp phase 2. Seams that
nothing in precis-mcp uses: `precis.mcpd_kinds`, `precis.web`, `Store.attach_ops`.
Seams that only this package would use: `kind_hook`/`iter_kind_hooks` and the hooks
in `hooks.py`, `precis_geom._board`, `precis_geom.mol._generators`.

## The seams the core now offers (as built, phase 1)

All are in the precis-mcp branch `split/pcb-se-out` (worktree a checkout of that branch, head `ed08f35d358d59fd838b262d19c48ab4ee987aac`).
Install it beside this package with `uv pip install -e <checkout of that branch>` (or
`uv add --editable`); nothing is published.

| Seam | Group / API | Signature | Example entry |
|---|---|---|---|
| kind handler | entry-point group `precis.handlers` | name = `pkg.mod:HandlerClass` (a `precis.protocol.Handler` with `spec: KindSpec`, `__init__(self, *, hub)`) | `pathway = "precis_pathway.handler:PathwayHandler"` |
| job types | `precis.job_types` | name = `pkg.mod:SPEC` (a `JobTypeSpec`, or a factory returning one) | `autocatpath_seed = "precis_pathway.seed_job:SPEC"` |
| migrations | `precis.migrations` | name (the ledger namespace) = `pkg.migrations` (a package of `NNNN_name.sql`, forward-only) | `autocatpath = "precis_pathway.migrations"` |
| skills | `precis.skills` | name = `pkg.skills` (a package holding `*.md`; core slugs win a clash) | `precis_pathway = "precis_pathway.skills"` |
| CLI | `precis.cli` | name = `pkg.cli:COMMANDS` (a sequence of `precis.cli.registry.Command`) | `pathway = "precis_pathway.cli:COMMANDS"` |
| handle codes | `precis.handle_codes` | name = `pkg.handles` (module) | `pathway = "precis_pathway.handles"` |
| call-form wrapper | **new** `precis.mcpd_kinds` | name (the kind) = `pkg.mod:WrapperClass` (an `mcp_dispatch.Plugin`, like the classes in `precis/mcpd/kinds/`); built-in `KINDS` wins a clash; read by `precis.mcpd.kinds.plugin_kinds()` / `all_kinds()` | `pcb = "precis_pcb.mcpd:Pcb"` |
| web routes | **new** `precis.web` | name = `pkg.web:register`, `register(app: FastAPI) -> None`, called once after the core routers by `precis_web.app.create_app` through `precis_web.plugins.load_web_plugins`. Helpers in `precis_web.plugins`: `add_template_dir(path)`, `add_template_filter(name, fn)`, `add_static_dir(app, name, path)` (serves at `/ext/<name>`) | `pcb = "precis_pcb.web:register"` |
| store operations | `precis.store.Store.attach_ops(mixin, *, prefix=None) -> list[str]` | call once at import of the package `__init__` (every entry point imports it first). Copies every attribute of the plain mixin class onto `Store`; refuses a name the core or another plugin owns (`TypeError`); `prefix` restricts public names. | `Store.attach_ops(PcbMixin, prefix="pcb_")` |
| optional handler methods | `precis.dispatch.kind_hook(kind, name, *, hub=None)` and `iter_kind_hooks(name, *, hub=None)`; the hook list and call shapes are in `precis.protocol.KindHooks` | `staticmethod`s (or classmethods) on the handler class, callable with no Hub | `PcbHandler.drc_clean_verdict(store, ref_id, *, board) -> (bool, str)` |
| auto-check evaluators | hook `auto_check_evaluators() -> {type: evaluator}` on any handler (merged by `precis.workers.auto_check_evaluators.evaluators()`; core types win) | | |
| test fixtures | `pytest_plugins = ["precis.testing"]` in the top `conftest.py` (see below) | | |

`precis.testing` gives a plugin repository the database fixtures precis-mcp's
own suite uses: `store`, `hub`, `hub_no_embedder`, `runtime_with_store`,
`fresh_db`, `drop_public_objects`, plus the session clone of the
`precis_test` template database and the environment pins. It reads
`PRECIS_TEST_PG_URL` (database name must start with `precis_test`), builds the
template from the core migrations plus those of every plugin installed in the
interpreter (so install this package first and its tables are in the test
database), and keeps its cached schema dump in the current directory
(`PRECIS_TEST_ROOT` overrides). Run it the way precis-mcp does: a Postgres
with pgvector, btree_gist and pgcrypto reachable at `PRECIS_TEST_PG_URL`.
Helpers mirrored from precis-mcp's `tests/conftest.py`: `id_of`, `denonce`,
`unframe`, `record_handle`, `chunk_handle`, `PG_TEST_DSN`, `MIGRATIONS_DIR`,
`_active_dsn`. They are importable from `precis.testing` (private names too).

## What the core does when this package is not installed

- A `get` of a ref of a kind with no handler answers `<kind>:<slug> (<handle>) —
  <title>` and `kind not installed on this server; data intact`
  (`precis.runtime.dispatch.PrecisRuntime._absent_kind_get`).
- Queued job rows whose `meta.job_type` has no installed spec are not claimed
  (SQL gate in `claim_executor_jobs`), and each process logs one status line
  per six hours naming the types and row counts.
- The migrator ignores applied ledger rows and tables of a plugin it does not
  know; the fresh-database baseline loads without any plugin.
- The sealed migrations in `src/precis/migrations` stay in the core,
  including the pcb ones (15) and the se ones that live there (6). New
  migrations of this package go in its own `migrations/` package under its own
  namespace.

## Vendor catalogue modules that stayed in precis-mcp (`precis.vendor`)

These modules of the former `src/precis/pcb/` stay in the core (the kinds
`part`, `datasheet` and `component` use them). Import them from their new path:

| Was | Now |
|---|---|
| `precis.pcb._http` | `precis.vendor._http` |
| `precis.pcb.catalog` | `precis.vendor.catalog` (also holds `lcsc_id`, formerly `precis.pcb.rows.lcsc_id`) |
| `precis.pcb.jlc_api` | `precis.vendor.jlc_api` |
| `precis.pcb.jlc_library` | `precis.vendor.jlc_library` |
| `precis.pcb.datasheets` | `precis.vendor.datasheets` |
| `precis.pcb.datasheet_facts` | `precis.vendor.datasheet_facts` |
| `precis.pcb.passive` | `precis.vendor.passive` |
| `precis.pcb.PIN_ETYPES`, `precis.pcb.CAP_DIELECTRIC_RANK` | defined in `precis.vendor` (re-export them from the pcb package root; the copies in `precis_pcb/__init__.py` duplicate them today) |

`rows`, `padplace`, `clearance` and `pose` (named in the contract as vendor
neighbours) were NOT kept: `catalog` needed only `lcsc_id` from `rows`, so the
cut was made there and those four moved with the pcb package.

Store operations: the parts-catalogue ops that lived in `PcbMixin`
(`parts_import`, `parts_bulk_replace`, `parts_search`, `part_row`,
`part_ref_id`, `ensure_part_ref`, `part_footprint_get`/`_put`/`_many`,
`parts_by_mpns`, `parts_in_package`, and the `_parts_update_availability*`
helpers) are now `precis.store._parts_ops.PartsMixin` in the core, composed
into `Store`. The judged-transaction connection context var is
`precis.store._parts_ops.AMBIENT_CONN` (was `_AMBIENT_CONN` in `_pcb_ops.py`);
the pcb mixin must use that one object so board and part reads in one judged
transaction share a connection.

Core callers of `store.pcb_*` that were guarded rather than moved:
`precis/workspace/budget.py` (needs `store.pcb_apply`, refuses with a clear
`BadInput` when absent), `precis/handlers/job.py` (`view='run-files'` needs
`store.pcb_job_run_files`), `precis/bom_nudge.py` (`pcb_items`/`pcb_footer`
and the "used in N other designs" count call `store.pcb_bom_components` /
`store.pcb_part_design_count`; the count is inside a `try`).

