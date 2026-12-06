"""The recorded answers of the database path, frozen as golden data.

Each directory under ``tests/data/port`` holds what one recorder of
``tests/test_pcb_port_*.py`` wrote on the database. The comparisons of
the document path read them from there; an environment variable naming
another recording still takes precedence. ``MANIFEST`` lists every file
with its SHA-256, and ``tests/test_pcb_port_data.py`` holds the directory
to it: run ``python tests/port_data.py --write`` in the commit that
changes an answer on purpose.
"""

from __future__ import annotations

import argparse
import datetime
import decimal
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).with_name("data") / "port"
MANIFEST = ROOT / "MANIFEST"
#: Recording directory, the environment variable that overrides it.
RECORDINGS = {
    "reads": "PRECIS_PCB_JUDGE_DIR",
    "writes": "PRECIS_PCB_WRITES_DIR",
    "puts": "PRECIS_PCB_PUTS_DIR",
    "ops": "PRECIS_PCB_OPS_DIR",
    "jobs": "PRECIS_PCB_JOBS_DIR",
    "web": "PRECIS_PCB_WEB_DIR",
    "hooks": "PRECIS_PCB_HOOKS_DIR",
}
_OWN = {"MANIFEST", "README.md"}


def recording(name: str) -> str:
    """The directory of the recording ``name``."""
    return os.environ.get(RECORDINGS[name]) or str(ROOT / name)


def converted(root: Path, slug: str | None = None):
    """Read an immutable recording through the production converter."""
    from mcp_dispatch_store import DirectoryStore, MemoryStore

    from precis_pcb.convert_designs import convert_designs

    store = MemoryStore()
    # A design that is gone has no board.json in its recording (a deleted
    # design keeps only its archive, which the recordings leave out).
    if root.is_dir() and (slug is None or (root / slug / "board.json").is_file()):
        assert (
            convert_designs(DirectoryStore(root), store, [slug] if slug else None) == 0
        )
    return store


def log_rows(store, slug):
    name = f"{slug}/log.jsonl"
    if store.revision(name) is None:
        return []
    return [
        json.loads(row) for row in store.read_bytes(name).splitlines() if row.strip()
    ]


def files() -> list[Path]:
    """Every recorded file, by path relative to the root."""
    return sorted(
        p.relative_to(ROOT)
        for p in ROOT.rglob("*")
        if p.is_file() and p.relative_to(ROOT).as_posix() not in _OWN
    )


def manifest_text() -> str:
    lines = []
    for rel in files():
        digest = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()
        lines.append(f"{digest}  {rel.as_posix()}\n")
    return "".join(lines)


def plain(value):
    """A value of a store reader as JSON carries it: a time as ISO 8601, a
    decimal as a float, a tuple as a list."""
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(key): plain(member) for key, member in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(member) for member in value]
    return value


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="rewrite MANIFEST")
    if parser.parse_args().write:
        MANIFEST.write_text(manifest_text(), encoding="utf-8")
    else:
        print(manifest_text(), end="")
