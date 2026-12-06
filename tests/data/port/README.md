# Frozen answers of the database path

Each directory holds what the database path of precis-pcb answered and
wrote for the cases of one recorder, before that path was removed:

| Directory | Cases | Recorder |
|---|---|---|
| `reads` | `DESIGNS` of `tests/port_reads.py` | `test_the_judge_is_recorded` of `tests/test_pcb_port_reads.py` |
| `writes` | `WRITES` of `tests/port_writes.py` | `test_the_writes_are_recorded` of `tests/test_pcb_port_writes.py` |
| `puts` | `PUTS` of `tests/port_puts.py` | `test_the_puts_are_recorded` of `tests/test_pcb_port_puts.py` |
| `ops` | `OPS` of `tests/port_ops.py` | `test_the_ops_are_recorded` of `tests/test_pcb_port_ops.py` |
| `jobs` | `JOBS` of `tests/port_jobs.py` | `test_the_jobs_are_recorded` of `tests/test_pcb_port_jobs.py` |
| `web` | `WEB` of `tests/port_web.py` | `test_the_pages_are_recorded` of `tests/test_pcb_port_web.py` |
| `hooks` | `HOOKS` of `tests/port_hooks.py` | `test_the_hooks_are_recorded` of `tests/test_pcb_port_hooks.py` |

All seven were recorded in one run of the recorders at commit `2743694`
of the branch `port`, against the test database of `scripts/test` with
precis-mcp 9.0.1. The designs are those the cases build from test
fixtures; nothing comes from a production database. The `archive/`
directories of the exports were left out: no code of the document path
reads them.

The files are frozen. The tests of the document path compare their
answers and documents with them, and `tests/test_pcb_port_data.py`
fails when a file is added, missing or changed against `MANIFEST`
(SHA-256 per file), when a case of a recorder has no directory, or when
a file holds a path, address, host name, token or email address.

To change an answer on purpose, edit the file in the same commit as the
behaviour that changes it, say why in the commit message, and rewrite
the manifest with `python tests/port_data.py --write`. A new case needs
its directory written the same way, by hand or from the document path,
since the database path is gone.
