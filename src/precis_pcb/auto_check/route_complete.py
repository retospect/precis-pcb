"""``type='route_complete'`` — pcb-guided-place-route routing gate.

Resolves ``True`` when every net on the design's board has reached
``pcb_routes.status = 'realized'`` — none left ``unrouted``, ``sketched``,
or ``failed``. A pure state read, the same shape as every other
``auto_check`` evaluator: the underlying guarantees this gate is named
for — every net realized, no unrouted connections, no unresolved
same-layer crossing left standing — are enforced by the ``pcb_route``
worker job at WRITE time, not recomputed here. A route whose net still has
a residual same-layer crossing (or an over-capacity gap the realizer
cannot clear) is written ``'failed'`` with the offending participants
named in ``pcb_routes.fail``, never ``'realized'`` — so "latest status is
realized" already means "this net actually routed cleanly."

Feeds the pcb-guided-place-route phase machine's routing gate (Slice 10 of
the retired pcb-guided-place-route spec; ADR 0042 Slice 9's
"route_complete" wording, superseded in shape by that spec's slice 10).

Spec
====

```json
{"type": "route_complete", "pcb": "sensor-node"}
```

``pcb`` names the design by slug (or accepts a bare ref id string/int).
The verdict is :func:`precis_pcb.route_state.route_state`'s ``routed``:
``None`` ("not yet") for a design with no nets or no route run yet,
``False`` while any net is not realized, ``True`` once every net is. DRC
findings over realized copper are ``netlist_drc_clean``'s gate, not this
one.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from precis_pcb.auto_check import bind_evaluator
from precis_pcb.route_state import route_state

if TYPE_CHECKING:
    from precis.store import Store


def _check(store: Store, ref_id: int) -> bool | None:
    return route_state(store, ref_id, drc=False).routed


for_host = partial(bind_evaluator, "route_complete", _check)
evaluate = for_host()
