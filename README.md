# precis-pcb

The printed circuit board kind of [precis](https://github.com/retospect/precis-mcp),
as a plugin package: an assistant authors a board as a netlist, places and
routes it, checks it against a fabricator's rules and writes the fabrication
files. The call surface is [mcp-dispatch](https://github.com/retospect/mcp-dispatch)'s.

**Status: 0.1.0.dev0, not released.** The code was moved out of precis-mcp on
5 Dec 2026 and runs as a plugin of it. The release on PyPI is still 0.0.1, the
empty placeholder. No released precis-mcp has the plugin seams this package
registers through, so the dependency `precis-mcp` carries no lower bound yet;
installing this package beside a released precis-mcp does not work.
`SPLIT-NOTES.md` has the details of the move.

## What is in it

| Path | What |
|---|---|
| `src/precis_pcb/` | The package. The board kernel (`ir`, `drc`, `place`, `topoplace/`, `export`, `local`, ...) imports without precis. `handler.py` (the kind), `store_ops.py` (the `pcb_*` database operations), `job_types/`, `cli/`, `web/` and `ingest/` are the parts that run inside precis. |
| `src/precis_geom/pcb*.py` | The board-script API (`import precis_geom.pcb`). precis-mcp's `precis_geom` extends its package path, so these four files join it under the name scripts already import. |
| `src/precis_pcb/skills/` | Fifteen guides: the ten `precis-pcb-*-help` and the five pattern guides of the pcb family (`precis-measures-help`, `precis-decoupling-help`, `precis-i2c-help`, `precis-net-class-help`, `precis-spi-help`). |
| `src/precis_pcb/data/` | Fabricator capabilities and profiles, the two review checklists, skill-eval cases. |
| `src/precis_pcb/web/` | The pages under `/pcb`, their templates and scripts (served at `/ext/pcb/`). |
| `examples/boards/` | Board scripts the tests build. |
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

Not registered by anything yet, because precis-mcp has no seam for it:

- The checklist definitions (`pcb-tapeout`, `pcb-mech-env`). precis syncs only
  its own bundled directory at boot. `precis_pcb.checklists.sync(store)` does
  it by hand.
- The skill-eval cases in `src/precis_pcb/data/skill-evals/`.
- The plan templates `pcb-pipeline` and `route-loop` with their loop bodies
  `pcb-fix` and `route-fix` (`precis_pcb.plan_templates`).
  `put(kind='todo', mode='plan')` does not offer them.

## Development

There is no index to install the matching precis-mcp from, so work against a
checkout of it (the branch that has the plugin seams):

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

## Versions

Plain semantic versions. 0.1.0 will be the first release with code.

## Licence

GPL-3.0-or-later, as precis-mcp.
