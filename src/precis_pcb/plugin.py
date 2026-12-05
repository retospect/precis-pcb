"""Attaches the pcb store operations to precis's ``Store``.

Before the split ``Store`` composed :class:`~precis_pcb.store_ops.PcbMixin`
itself. Now the SQL for the ``pcb_*`` tables lives here and is attached at
import time through ``Store.attach_ops``, so ``store.pcb_apply(...)`` and
every other ``pcb_*`` operation exist on any ``Store`` of a process that has
imported this module.

Every module precis loads through an entry point imports it first (the
handler, the call-form wrapper, the job types, the commands, the web routes),
and so does every other module of this package that needs ``store.pcb_*``.
It is deliberately not imported by ``precis_pcb/__init__.py``: the kernel
modules (``ir``, ``drc``, ``local``, ...) run in a script sandbox that has
no store and no database driver, and they must keep importing there.

Attaching is idempotent. A public operation not named ``pcb_*`` and a name
the core or another plugin already owns are both refused by ``attach_ops``
with a ``TypeError``.
"""

from __future__ import annotations

from precis.store import Store
from precis_pcb.store_ops import PcbMixin

#: The names attached to ``Store`` (sorted), for tests and diagnostics.
ATTACHED: list[str] = Store.attach_ops(PcbMixin, prefix="pcb_")

__all__ = ["ATTACHED"]
