"""The job types of the pcb kind: ``pcb_place``, ``pcb_argue``, ``pcb_review``.

Each module's ``SPEC`` is registered through the ``precis.job_types``
entry-point group. Without this package installed precis leaves queued rows
of these types unclaimed.
"""

# The executors call the pcb_* store operations.
import precis_pcb.plugin  # noqa: F401
