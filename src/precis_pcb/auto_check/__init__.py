"""``meta.auto_check`` evaluators of the pcb kind: ``placement_legal``,
``route_complete``, ``netlist_drc_clean``.

precis asks the kind's handler for them
(``PcbHandler.auto_check_evaluators``, see :mod:`precis_pcb.hooks`).
"""

# The evaluators call the pcb_* store operations.
import precis_pcb.plugin  # noqa: F401


def _design_target(store, spec, name, host):
    """Resolve the evaluator's PCB independently of the todo that called it."""
    from precis.errors import BadInput
    from precis.utils.slug_ref import resolve_live_slug_ref
    from precis_pcb.design_hooks import hook_store
    from precis_pcb.design_reader import DocumentRefs

    raw = spec.get("pcb")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise BadInput(
            f"{name} needs a pcb design",
            next="meta.auto_check.pcb='sensor-node' (slug, or a ref id)",
        )
    if isinstance(raw, bool):
        raise BadInput(f"{name}.pcb must be a slug string or ref id")
    if isinstance(raw, int):
        number = raw
    elif (slug := str(raw).strip()).isdigit():
        number = int(slug)
    else:
        # DocumentRefs supplies thing/slug_of and the live board check to
        # the same resolver, including its handle and missing-slug messages.
        refs = store if host is None else DocumentRefs(host.documents(), None)
        number = resolve_live_slug_ref(refs, kind="pcb", id=slug).id
    return hook_store(store, host, number), number


def bind_evaluator(name, check, host=None):
    """The worker passes the todo number separately from the design spec."""

    def evaluate(store, spec, **_kw):
        reader, number = _design_target(store, spec, name, host)
        return check(reader, number)

    return evaluate
