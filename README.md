# precis-pcb

The printed circuit board kind of [precis](https://github.com/retospect/precis-mcp),
as a plugin package: an assistant authors a board as a netlist, places and
routes it, checks it against a fabricator's rules and writes the fabrication
files. The call surface is [mcp-dispatch](https://github.com/retospect/mcp-dispatch)'s.

**Status: 0.3.0 (6 Dec 2026).** The code was moved out of precis-mcp on
5 Dec 2026 and runs as a plugin of it. 0.2.0 and 0.3.0 need precis-mcp
9.0.1 or later. 0.1.0 needs 9.0.0 or later, the first release that has the plugin
seams and no pcb kind of its own; beside an older precis-mcp the two write
the same files.

0.2.0 adds the stored designs as files: the export of every design
(`precis pcb export-files`), the form of the files (`docs/design-files.md`)
and work on them without a database (`precis_pcb.design_ops`). It is not a
file backend: the kind that precis-mcp serves keeps its designs in the
database, as in 0.1.0.

0.3.0 is the first part of the move of the kind onto documents in a store
that keeps earlier states: a design has a head document, `history` and
`undo` read it, the export carries the trace of a board script and the
bindings of its parts, and a handler that is given a host answers every
view of a design from its documents. Nothing gives it a host yet, so the
kind that precis-mcp serves still keeps its designs in the database.
Writes, jobs and the web pages follow in later releases.
`SPLIT-NOTES.md` has the details of the move.

## What is in it

| Path | What |
|---|---|
| `src/precis_pcb/` | The package. The board kernel (`ir`, `drc`, `place`, `topoplace/`, `export`, `local`, ...) imports without precis. `handler.py` (the kind), `store_ops.py` (the `pcb_*` database operations), `job_types/`, `cli/`, `web/` and `ingest/` are the parts that run inside precis. |
| `src/precis_geom/pcb*.py` | The board-script API (`import precis_geom.pcb`). precis-mcp's `precis_geom` extends its package path, so these four files join it under the name scripts already import. |
| `src/precis_pcb/skills/` | Fifteen guides: the ten `precis-pcb-*-help` and the five pattern guides of the pcb family (`precis-measures-help`, `precis-decoupling-help`, `precis-i2c-help`, `precis-net-class-help`, `precis-spi-help`). |
| `src/precis_pcb/data/` | Fabricator capabilities and profiles, the two review checklists, skill-eval cases, the schema of the design files. |
| `src/precis_pcb/web/` | The pages under `/pcb`, their templates and scripts (served at `/ext/pcb/`). |
| `examples/boards/` | Board scripts the tests build. |
| `docs/design-files.md` | A pcb design as files: the documents, the revision rule, the store they are written through. `precis_pcb.design_files` and `precis_pcb.docstore` read and write the form and import nothing of precis; `precis pcb export-files` writes the designs of the database in it; `precis_pcb.design_ops` moves, places, routes and checks a design in it without a database. |
| `examples/designs/` | One worked design in that form (`blinky`) and the script that made it. |
| `scripts/pcb-*` | Developer tools (batch to board script, snapshots, topology renders). |

## How precis finds it

Only through entry points; precis-mcp does not import this package.

| Group | Entry |
|---|---|
| `precis.handlers` | `pcb = precis_pcb.handler:PcbHandler` |
| `precis.mcpd_kinds` | `pcb = precis_pcb.mcpd:Pcb` |
| `precis.job_types` | `pcb_place`, `pcb_argue`, `pcb_review` |
| `precis.migrations` | `precis_pcb = precis_pcb.migrations` (no file yet: the tables were created by migrations that stay in precis-mcp) |
| `precis.skills` | `precis_pcb = precis_pcb.skills` |
| `precis.cli` | `pcb = precis_pcb.cli:COMMANDS` (`precis pcb`, `precis door`) |
| `precis.web` | `pcb = precis_pcb.web:register` |

Importing `precis_pcb.plugin` attaches the `pcb_*` operations to
`precis.store.Store`; every entry point above imports it. The handler carries
the hooks precis calls by name (`precis.protocol.KindHooks`): the checklist
bridge, the `drc-clean` plan gate, the quest board panel, the sandbox-run
import and three auto-check evaluators.

Not registered yet (precis-mcp has had entry-point groups for all three
since its commit `b3f849a0c`):

- The checklist definitions (`pcb-tapeout`, `pcb-mech-env`). precis syncs only
  its own bundled directory at boot. `precis_pcb.checklists.sync(store)` does
  it by hand.
- The skill-eval cases in `src/precis_pcb/data/skill-evals/`.
- The plan templates `pcb-pipeline` and `route-loop` with their loop bodies
  `pcb-fix` and `route-fix` (`precis_pcb.plan_templates`).
  `put(kind='todo', mode='plan')` does not offer them.

## Development

Work against a checkout of precis-mcp; the test runner needs its dev image
and its compose file as well:

```sh
uv pip install -e <precis-mcp checkout>
uv pip install -e .
```

Tests run in precis-mcp's dev container against a throwaway PostgreSQL:

```sh
PRECIS_MCP_DIR=<precis-mcp checkout> scripts/test            # everything
PRECIS_MCP_DIR=<precis-mcp checkout> scripts/test --fast     # no database
scripts/test --help
```

The runner mounts the checkout read-only, installs this repository into the
throwaway container and queues with the test runs of precis-mcp's own
worktrees. Lint and format: `uvx ruff@0.17.3 check` and `uvx ruff@0.17.3 format`.

`scripts/ci` is what `.github/workflows/check.yml` runs, step by step: lint,
build, the wheel against `pyproject.toml`, an install into an empty
environment with precis-mcp from the index, the entry points, and the tests
that need no database. It needs uv and node, no container and no checkout
(`scripts/ci --help`).

## Versions

Plain semantic versions. 0.1.0 is the first release with code; 0.0.1 was the
empty placeholder that reserved the name. A version that ends in `.dev0` is
a branch before its release and is not on the index.

## Licence

GPL-3.0-or-later, as precis-mcp.
