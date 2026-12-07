"""Load a JSON-lines export of the host's part_footprints table."""

import json
from collections.abc import Iterable
from datetime import datetime

from mcp_dispatch_store import DocumentStore

from precis_pcb.catalog import _footprint_name
from precis_pcb.rows import EXPORT_FOOTPRINT_KEYS, export_footprint_row

_COLUMNS = {
    *EXPORT_FOOTPRINT_KEYS,
    "lcsc",
    "raw",
    "escape",
    "kicad_mod",
    "model_3d",
    "source",
    "fetched_at",
}


def _validate(row):
    if not isinstance(row, dict):
        raise ValueError("expected an object")
    name = _footprint_name(row.get("lcsc"))
    missing = _COLUMNS - row.keys()
    if missing:
        raise ValueError("missing " + ", ".join(sorted(missing)))
    unknown = row.keys() - _COLUMNS
    if unknown:
        raise ValueError("unexpected columns: " + ", ".join(sorted(unknown)))
    for key in ("source", "kicad_mod", "model_3d"):
        if row[key] is not None and not isinstance(row[key], str):
            raise ValueError(f"{key} must be text or null")
    if (
        not isinstance(row["fetched_at"], str)
        or datetime.fromisoformat(row["fetched_at"]).tzinfo is None
    ):
        raise ValueError("fetched_at must be an ISO 8601 timestamp with zone")
    for key in ("pin_map", "centroid", "courtyard"):
        if row[key] is not None and not isinstance(row[key], dict):
            raise ValueError(f"{key} must be an object or null")
    export_footprint_row(row["lcsc"], row)
    return name


def load_footprints(
    lines: Iterable[str | bytes], dest: DocumentStore, *, source_name: str | None = None
) -> int:
    failed = False
    for line_number, line in enumerate(lines, 1):
        label = f"line {line_number}"
        try:
            row = json.loads(line)
            if isinstance(row, dict) and "lcsc" in row:
                label = row["lcsc"]
            name = _validate(row)
            if name == source_name:
                raise ValueError("the footprint would replace the input file")
            dest.write_json(name, row, expect=dest.revision(name))
        except (
            ValueError,
            KeyError,
            TypeError,
            OverflowError,
            AttributeError,
            OSError,
            RuntimeError,
        ) as exc:
            print(f"FAIL {label}: {exc}")
            failed = True
        else:
            print(f"PASS {label}")
    return int(failed)
