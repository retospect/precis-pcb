# Changelog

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
