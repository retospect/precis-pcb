# precis-pcb

The printed circuit board kind of [precis](https://github.com/retospect/precis-mcp),
as a plugin package: an assistant authors a board as a netlist, places and
routes it, checks it against a fabricator's rules and writes the fabrication
files. The call surface is [mcp-dispatch](https://github.com/retospect/mcp-dispatch)'s.

The 0.4 handler keeps each design as documents under its slug. The host
binds the PCB namespace to a revisioned document store with design record
numbers and search. The hub or job context supplies records for parts,
tags, links, events, checklists, verdicts and placement runs. The
coordinator manages language models and submits placement work. A shared
transaction covers edits to both documents and records. See `precis_pcb.host`.

The handler, job types, web routes and kind hooks can be registered before
a host is available. PCB calls require the host. A directory store can be
copied independently with `precis pcb export-files ROOT --from SOURCE`.

## Parts catalogue

Set `PRECIS_PCB_JLCPARTS` to the directory containing `cache.sqlite3` from
your own [jlcparts download](https://yaqwsx.github.io/jlcparts/). PCB reads
the database in place, read-only. Catalogue data is never shipped with the
package. For live stock and price refreshes, set `JLCPCB_APP_ID`,
`JLCPCB_ACCESS_KEY` and `JLCPCB_SECRET_KEY` in the server environment.
Local part lookups and footprint reads only need the download. Every setting and secret the kind reads is declared in
`precis_pcb.needs`; without one, the calls that need it answer
`Unavailable` with what to set.

## What is in it

| Path | What |
|---|---|
| `src/precis_pcb/` | The package. The board kernel (`ir`, `drc`, `place`, `topoplace/`, `export`, `local`, ...) imports without precis. `handler.py` (the kind), `job_types/`, `cli/`, `web/` and `ingest/` are the parts that run inside precis. |
| `src/precis_geom/pcb*.py` | The board-script API (`import precis_geom.pcb`). precis-mcp's `precis_geom` extends its package path, so these four files join it under the name scripts already import. |
| `src/precis_pcb/skills/` | Fifteen guides: the ten `precis-pcb-*-help` and the five pattern guides of the pcb family (`precis-measures-help`, `precis-decoupling-help`, `precis-i2c-help`, `precis-net-class-help`, `precis-spi-help`). |
| `src/precis_pcb/data/` | Fabricator capabilities and profiles, the two review checklists, skill-eval cases, the schema of the design files. |
| `src/precis_pcb/web/` | The pages under `/pcb`, their templates and scripts (served at `/ext/pcb/`). |
| `examples/boards/` | Board scripts the tests build. |
| `docs/design-files.md` | A pcb design as files: the documents, the revision rule, the store they are written through. `precis_pcb.design_files` and the package `mcp-dispatch-store` read and write the form and import nothing of precis; `precis pcb export-files` copies designs between directory stores; `precis_pcb.design_ops` moves, places, routes and checks a design in it without a database. |
| `examples/designs/` | One worked design in that form (`blinky`) and the script that made it. |
| `scripts/pcb-*` | Developer tools (batch to board script). |

## How precis finds it

Only through entry points; precis-mcp does not import this package.

| Group | Entry |
|---|---|
| `precis.handlers` | `pcb = precis_pcb.handler:PcbHandler` |
| `precis.mcpd_kinds` | `pcb = precis_pcb.mcpd:Pcb` |
| `precis.job_types` | `pcb_place` |
| `precis.skills` | `precis_pcb = precis_pcb.skills` |
| `precis.cli` | `pcb = precis_pcb.cli:COMMANDS` (`precis pcb`, `precis door`) |
| `precis.web` | `pcb = precis_pcb.web:register` |

The handler carries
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

Tests run against a memory host and frozen answers in precis-mcp's dev container:

```sh
PRECIS_MCP_DIR=<precis-mcp checkout> scripts/test            # everything
PRECIS_MCP_DIR=<precis-mcp checkout> scripts/test --fast     # skip slow tests
scripts/test --help
```

The runner mounts the checkout read-only, installs this repository into the
throwaway container and queues with the test runs of precis-mcp's own
worktrees. Lint and format: `uvx ruff@0.17.3 check` and `uvx ruff@0.17.3 format`.

`scripts/ci` is what `.github/workflows/check.yml` runs, step by step: lint,
build, the wheel against `pyproject.toml`, an install into an empty
environment with precis-mcp from the index, the entry points, and the full test suite. It needs uv and node, no container and no checkout
(`scripts/ci --help`).

## Versions

Plain semantic versions. 0.1.0 is the first release with code; 0.0.1 was the
empty placeholder that reserved the name. A version that ends in `.dev0` is
a branch before its release and is not on the index.

## Licence

GPL-3.0-or-later, as precis-mcp.
