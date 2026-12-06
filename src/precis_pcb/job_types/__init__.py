"""The job types of the pcb kind: ``pcb_place``, ``pcb_argue``, ``pcb_review``.

Each module's ``SPEC`` is registered through the ``precis.job_types``
entry-point group. Without this package installed precis leaves queued rows
of these types unclaimed.
"""

# A precis-mcp that discovers the job types while its service table
# (``precis.workers.registry``) is being imported loads a module of this
# package half-initialised when that module is the first import of the
# process, and then does not know its job type. Imported here, before a
# module of this package starts, that discovery never meets such a module.
#
# REMOVABLE: precis-mcp discovers the job types at first use since its commit
# "plugin job types survive any import order" (5 Dec 2026), and the five
# orders of tests/test_plugin_registration.py pass against it without this
# import. It stays for 0.1.0 and goes once the lower bound of precis-mcp is a
# release with that commit.
import precis.workers.registry  # noqa: F401

# The executors call the pcb_* store operations.
import precis_pcb.plugin  # noqa: F401


def _job_store(ctx, number):
    host = getattr(ctx, "host", None)
    if host is None:
        return ctx.store
    from precis_pcb.design_jobs import JobEdit

    return JobEdit.for_number(host, ctx.store, number)


def _changed(ctx, store, name, failure_class):
    ctx.record_failure(
        f"{name}: {store.design.slug} changed while the job ran; nothing written",
        failure_class=failure_class,
    )
