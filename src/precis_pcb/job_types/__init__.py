"""The job types of the pcb kind: ``pcb_place``, ``pcb_argue``, ``pcb_review``.

Each module's ``SPEC`` is registered through the ``precis.job_types``
entry-point group. Without this package installed precis leaves queued rows
of these types unclaimed.
"""

# Each SPEC carries its service row (``JobTypeSpec.service``), and
# ``precis.workers.registry`` merges the rows of every plugin job type when
# it is first imported, by loading these modules. Importing it here, before
# a module of this package starts, keeps that load from meeting a
# half-initialised module when the job types are asked for first.
import precis.workers.registry  # noqa: F401

# The executors call the pcb_* store operations.
import precis_pcb.plugin  # noqa: F401
