"""The PCB link door's host-record lookups and edge transaction.

The generic link door looks up numeric kinds, constrained endpoint kinds
and part-pin chunk positions directly in tables. Here the source kind is
known, and the target, its selector and its graph are host records.
"""

from contextlib import nullcontext
from dataclasses import replace

from precis import profiles
from precis.errors import BadInput, NotFound
from precis.hints import Hint, merged_redirect_hint
from precis.mcpd.verbcall import render_verb
from precis.utils import handle_registry
from precis.utils import link_tag_ops as links
from precis.utils import link_target as targets
from precis.vendor import catalog, datasheet_facts


def _part_pin(records, ref, raw, number, selector):
    facts = datasheet_facts.part_facts_for_ref(records, ref.id)
    if facts is None:
        raise BadInput(
            f"link target {raw!r}: part {number} has no extracted datasheet facts yet",
            next="the datasheet_facts job runs after the pull; then this selector resolves to the pin's datasheet row",
        )
    fallback = f"link the part itself: part:{number}"
    try:
        pin = datasheet_facts.pin_fact(facts, selector)
    except BadInput as exc:
        raise BadInput(f"link target {raw!r}: {exc}", next=fallback) from exc
    if pin is None:
        valid = {p.pin for pkg in facts.packages.values() for p in pkg.pins}
        raise BadInput(
            f"link target {raw!r}: part {number} has no pin {selector!r} in its pin table",
            options=sorted(valid, key=lambda s: (len(s), s)) or None,
            next=f"use one of the pin table's pin numbers, or {fallback}",
        )
    if pin.source is None or pin.source.chunk_id is None:
        raise BadInput(
            f"link target {raw!r}: pin {selector!r} of {number} has no page-cited provenance to resolve to",
            next=fallback,
        )
    chunk = pin.source.chunk_id
    handle = handle_registry.format_handle("datasheet", chunk, chunk=True)
    found = records.resolve_handle(handle)
    if found is None:
        raise BadInput(
            f"link target {raw!r}: the cited chunk {chunk} is gone", next=fallback
        )
    block = records.chunks.get_chunk(found.ref_id, pos=found.chunk_ord)
    page = block.page_first or pin.source.page or "?"
    detail = ", ".join(filter(None, (pin.name, pin.function, f"p.{page}")))
    records.emit_hint(
        Hint(
            text=f"{raw}: pin {pin.pin} ({detail}) cites datasheet chunk {chunk} — the link lands on that page, not the part ref",
            topic=f"part.pin.{number}.{pin.pin}",
        )
    )
    return targets.LinkTarget(found.ref_id, found.chunk_ord, "datasheet", raw)


def _lookup(records, kind, key, *, remove, raw):
    ref = records.get_ref(kind=kind, id=key)
    if ref is None and isinstance(key, str) and key.isdigit():
        ref = records.get_ref(kind=kind, id=int(key))
    if ref is not None:
        return ref
    if isinstance(key, str) and handle_registry.parse(key):
        match = records.resolve_handle(key)
        if match and match.kind == kind:
            return records.get_ref(kind=kind, id=match.ref_id)
    retired = records.get_ref(kind=kind, id=key, include_deleted=True)
    if retired is not None:
        survivor = records.follow_supersede(retired.id)
        if survivor is not None:
            records.emit_hint(
                merged_redirect_hint(raw, links._ref_label(survivor, kind))
            )
            return records.get_ref(kind=kind, id=survivor)
    return retired if remove else None


def _record_target(edit, raw, hub, remove):
    records = edit.records
    kind, colon, rest = raw.partition(":") if isinstance(raw, str) else ("", "", "")
    kind = kind.strip()
    if not colon or not kind or not rest:
        return targets.parse_link_target(raw, store=records, include_retired=remove)
    if kind in links._VALID_RELATIONS or kind in records.valid_relations():
        # The shared parser refuses this syntax before looking up any kind.
        return targets.parse_link_target(raw, store=records, include_retired=remove)
    identifier, tilde, selector = rest.partition("~")
    if kind == "part":
        identifier = catalog.lcsc_id(identifier) or identifier
        if not remove and identifier and not handle_registry.parse(identifier):
            if edit.catalog.record(identifier) is None:
                try:
                    records.ensure_part_ref(identifier)
                except NotFound as exc:
                    if catalog.lcsc_id(identifier) is None:
                        raise
                    status = edit.catalog.refresh(identifier)
                    if status != "hit":
                        note = (
                            f"the live jlcpcb.com listing was checked too — no {identifier} there either"
                            if status == "miss"
                            else f"the live jlcpcb.com lookup failed ({status.removeprefix('error: ')})"
                        )
                        exc.next = [
                            *([exc.next] if isinstance(exc.next, str) else []),
                            note,
                        ]
                        raise
                    records.ensure_part_ref(identifier)
    elif not remove:
        targets.mint_lazy_link_target(raw, store=records, hub=hub)
    if tilde and not selector:
        raise BadInput(
            f"link target {raw!r} has empty block selector after '~'",
            next="drop the trailing '~' for ref-level, or add a pos/slug",
        )
    if not identifier:
        raise BadInput(
            f"link target {raw!r} has empty identifier", next="link='kind:identifier'"
        )
    if kind == "orcid":
        from precis.ingest.orcid import normalize_orcid_id, slug_for

        try:
            identifier = slug_for(normalize_orcid_id(identifier))
        except BadInput:
            pass
    if kind == "python":
        _, identifier = targets._split_python_identifier(identifier)
    handler = hub.handler_for(kind) if hasattr(hub, "handler_for") else None
    numeric = handler is not None and handler.spec.is_numeric
    key = identifier
    if numeric:
        try:
            key = int(identifier)
        except ValueError:
            parsed = handle_registry.parse(identifier)
            if not parsed or parsed[:2] != (kind, False):
                raise BadInput(
                    f"kind {kind!r} is numeric - identifier must be an integer, got {identifier!r}",
                    next=f"link='{kind}:42' (numeric id) or a bare handle like 'me42'",
                ) from None
            key = parsed[2]
    ref = _lookup(records, kind, key, remove=remove, raw=raw)
    if ref is None:
        if handler is None and kind not in handle_registry.KIND_CODES:
            kinds = (
                [s.kind for s in hub.kind_specs()]
                if hasattr(hub, "kind_specs")
                else sorted(handle_registry.KIND_CODES)
            )
            raise BadInput(
                f"unknown kind {kind!r} in link target",
                options=sorted(
                    k for k in records.ref_kinds_present() if records.count_refs(kind=k)
                )
                or sorted(kinds),
                next="check the kind name; link='kind:identifier'",
            )
        lazy = kind in ("part", "skill", "python")
        forms = (
            ""
            if numeric or lazy
            else f" (a {kind} is '{kind}:<slug>' or '{kind}:<numeric ref id>')"
        )
        hint = (
            f"{render_verb('link', '<kind>', id='<id>', target=raw)} mints the {kind} ref on its first link; then this target resolves"
            if lazy
            else f"check it exists: {render_verb('get', kind, id=identifier)}"
        )
        raise NotFound(
            f"link target {raw!r} resolves to no live {kind} ref{forms}", next=hint
        )
    if kind == "profile" and not profiles.visible_to(
        ref, profiles.acting_login(records)
    ):
        raise NotFound(f"link target {raw!r} not found")
    if kind == "conv":
        from precis.handlers.conversation import deny_out_of_scope_conv_target

        deny_out_of_scope_conv_target(records, ref.id)
    target = targets.LinkTarget(ref.id, None, kind, raw)
    if not selector:
        return target
    if kind == "part":
        return _part_pin(records, ref, raw, identifier, selector)
    if selector.isdigit() or (selector.startswith("-") and selector[1:].isdigit()):
        pos = int(selector)
        if pos < 0:
            raise BadInput(
                f"link target {raw!r} has negative block pos {pos}",
                next="block positions are zero-indexed non-negative ints",
            )
        block = records.chunks.get_chunk(ref.id, pos=pos)
        where = f"at pos={pos}"
    else:
        block = records.chunks.get_chunk(ref.id, slug=selector)
        where = f"with slug={selector!r}"
    if block is None:
        raise NotFound(
            f"link target {raw!r} - no block {where} in {kind}:{identifier}",
            next=f"check available blocks: {render_verb('get', kind, id=identifier)}",
        )
    return replace(target, pos=block.ord)


def _guard(records, source, target, rel):
    label = links._ref_label
    if target.kind == "taxon" and rel in ("specialises", "generalises"):
        name = (source.meta or {}).get("name") or source.title or "?"
        raise BadInput(
            f"{rel!r} on a taxon needs a taxon at both ends: {label(source.id, 'pcb')} {name!r} is kind='pcb'",
            next="link taxon to taxon; to attach a non-taxon ref to a taxon use rel='instance-of'",
        )
    edge = links._constrained_edge(records, rel, source.id, target.ref_id)
    if edge is None:
        return
    rc, src, dst = edge
    kinds = {source.id: "pcb", target.ref_id: target.kind}
    for end, number, allowed, column in (
        ("source", src, rc.domain_kinds, "domain_kinds"),
        ("target", dst, rc.range_kinds, "range_kinds"),
    ):
        kind = kinds[number]
        if allowed is not None and kind not in allowed:
            why = f" — {rc.description}" if rc.description else ""
            names = ", ".join(sorted(allowed))
            raise BadInput(
                f"{rc.slug!r} {column} = {names}: {end} {label(number, kind)} is kind {kind!r}{why}",
                next=f'link a {names} ref as the {end} of {rc.slug!r}, or pick another rel= (get {{"path": "skill/get", "id": "precis-relations"}} lists each relation\'s kinds)',
            )
    if src == dst:
        return
    if rc.functional:
        held = records.functional_conflict(rc.slug, dst, exclude_src_ref_id=src)
        if held is not None:
            holder = records.fetch_refs_by_ids({held}).get(held)
            raise BadInput(
                f"{rc.slug!r} is functional: {label(dst, kinds[dst])} already has {label(held, holder.kind if holder else '?')}",
                next=f"unlink the existing one first ({render_verb('link', '<kind>', id='<id>', target='<target>', rel=rc.slug, mode='remove')}), or work on the existing one",
            )
    if rc.acyclic and dst in records.ancestors(rc.slug, src):
        raise BadInput(
            f"{rc.slug!r} would form a cycle: {label(dst, kinds[dst])} already reaches {label(src, kinds[src])} along {rc.slug!r}",
            next=f"{rc.slug!r} is acyclic - pick a target that is not above the source",
        )


def record_link(records, source, raw, rel, mode, hub, *, edit=None):
    if edit is not None:
        edit._records("get_ref")
    relation = links.validate_relation(rel, store=records)
    remove = mode == "remove"
    raw = targets.canonical_python_target(raw, hub=hub, store=records, remove=remove)
    if remove:
        targets.check_python_alias(raw, hub=hub)
    if edit is None:
        if not remove:
            targets.mint_lazy_link_target(raw, store=records, hub=hub)
        target = targets.parse_link_target(raw, store=records, include_retired=remove)
    else:
        target = _record_target(edit, raw, hub, remove)
    if not remove:
        _guard(records, source, target, relation)
    ends = dict(src_ref_id=source.id, dst_ref_id=target.ref_id, dst_pos=target.pos)
    added = removed = 0
    proposals = []
    with records.tx() if edit is not None else nullcontext() as tx:
        if remove:
            removed = records.remove_link(
                **ends, relation=relation if rel is not None else None, conn=tx
            )
        else:
            result = records.add_link_or_propose(**ends, relation=relation, conn=tx)
            if isinstance(result, links.EdgeProposal):
                proposals.append(result)
            else:
                added = 1
        if edit is not None:
            edit.documents = edit.host.documents(tx=tx)
            edit.commit(edit.before, "link")
    if (
        (added or removed)
        and target.kind == "memory"
        and links.canonical_relation(relation)
    ):
        links.reaudit_route_edge(records, hub, source.id, target, relation)
    if added and target.kind == "part":
        if edit is None:
            from precis.vendor import datasheets

            datasheets.queue_pull_facts_for_part_ref(
                records, hub.sibling("job"), target.ref_id
            )
        else:
            part = records.get_ref(kind="part", id=target.ref_id)
            if part and part.slug:
                edit.queue_datasheets(
                    force=False, numbers=[part.slug], parent_id=part.id
                )
    return added, removed, proposals
