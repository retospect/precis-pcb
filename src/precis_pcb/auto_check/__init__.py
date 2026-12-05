"""``meta.auto_check`` evaluators of the pcb kind: ``placement_legal``,
``route_complete``, ``netlist_drc_clean``.

precis asks the kind's handler for them
(``PcbHandler.auto_check_evaluators``, see :mod:`precis_pcb.hooks`).
"""

# The evaluators call the pcb_* store operations.
import precis_pcb.plugin  # noqa: F401
