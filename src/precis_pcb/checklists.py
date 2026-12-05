"""The shipped checklist definitions of the pcb kind, and their sync.

The YAML files (``pcb-tapeout.yaml``, ``pcb-mech-env.yaml``) are in
``precis_pcb/data/checklists/``. precis reconciles checklist definitions into
its database with ``precis.jobs.checklist_sync.sync_all``; at boot it reads
only its own bundled directory, and no entry-point group names a plugin's
directory. Until precis-mcp reads one, nothing syncs these two files on its
own: call :func:`sync` (a database that held the pcb kind before the split
already has both checklists; they stay, but no longer follow the files).
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any


def checklists_dir() -> Path:
    """The directory of the checklist YAML files this package ships."""
    return Path(str(resources.files("precis_pcb.data").joinpath("checklists")))


def sync(store: Any, *, force: bool = False) -> dict[str, Any]:
    """Reconcile this package's checklist definitions into the database.

    The result is ``precis.jobs.checklist_sync.sync_all``'s: ``status`` is
    one of ``no_store``, ``no_data``, ``locked``, ``error``, ``ok``. Never
    raises. Idempotent: an unchanged file is a no-op unless ``force``.
    """
    from precis.jobs.checklist_sync import sync_all

    return sync_all(store, src_dir=checklists_dir(), force=force)


__all__ = ["checklists_dir", "sync"]
