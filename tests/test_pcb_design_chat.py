"""Identity-preserving views and real PostgreSQL transaction races (dev only)."""

from __future__ import annotations

import copy
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from psycopg import errors

from precis.design import history
from precis.dispatch import Hub
from precis.errors import BadInput
from precis.handlers.conversation import ConversationHandler
from precis.store import ChunkInsert
from precis_pcb.handler import PcbHandler
from precis_pcb.web import design_turn, pcb_design
from precis_web import design_turn as core_design_turn
from tests._timing import budget
from tests.host_fixtures import capture_page, edit_design, set_routes


def _batch():
    return {
        "components": [
            {
                "refdes": r,
                "label": "resistor",
                "footprint": "local-R",
                "pins": [{"name": "1", "pad": "1"}],
            }
            for r in ("R1", "R2")
        ],
        "nets": [{"name": "SIG"}],
        "connections": [{"net": "SIG", "refdes": "R1", "pin": "1"}],
        "footprints": [
            {
                "name": "local-R",
                "pads": [
                    {
                        "number": "1",
                        "x": 0,
                        "y": 0,
                        "w": 0.6,
                        "h": 0.6,
                        "shape": "rect",
                    }
                ],
            }
        ],
    }


def _seed_page(
    handler, page_edit, slug="selection_fixture", *, placed=False, part=None
):
    batch = _batch()
    for component in batch["components"]:
        if placed:
            component.update(x=10 if component["refdes"] == "R1" else 20, y=10, rot=0)
        if part is not None:
            component["part"] = part
    handler.put(id=slug, args=batch)
    page = page_edit(slug)
    view = capture_page(page)
    selected = next(i for i in view.instances if i["refdes"] == "R1")
    return Hub(store=page), view.ref, {**view.context, "selected": [selected]}


def seed(store, slug="selection_fixture"):
    hub = Hub(store=store)
    PcbHandler(hub=hub).put(id=slug, args=_batch())
    ref = store.get_ref(kind="pcb", id=slug)
    with store.pcb_view_tx() as conn:
        view = pcb_design.capture_view(store, ref, conn=conn)
    context = {**view.context, "selected": [view.instances[0]]}
    return hub, ref, context


def proposal(hub, ref, context, fixed="xy"):
    return design_turn.run_turn(
        hub,
        kind="pcb",
        slug=ref.slug,
        message="lock resistor",
        context=context,
        model_call=lambda _: json.dumps(
            {
                "ops": [{"op": "move", "refdes": "R1", "fixed": fixed}],
                "rationale": "hold position",
            }
        ),
    )


def test_view_distinguishes_instances_sharing_a_footprint_and_get_writes_nothing(
    handler, page_edit, design
):
    hub, ref, context = _seed_page(handler, page_edit)
    initial_head = design(ref.slug).stored["head.json"]
    view = capture_page(hub.store)
    assert len({i["instance_id"] for i in view.instances}) == 2
    assert view.instances[0]["footprint"] == view.instances[1]["footprint"]
    assert view.instances[0]["footprint"]["id"] == {"ref_id": ref.id, "name": "local-R"}
    assert pcb_design.resolve_selection(view, context) == context
    assert design(ref.slug).stored["head.json"] == initial_head
    assert page_edit(ref.slug).applied_turns() == {}
    forged = copy.deepcopy(context)
    forged["selected"][0]["footprint"]["id"]["ref_id"] += 1
    with pytest.raises(ValueError, match="forged"):
        pcb_design.resolve_selection(view, forged)


def test_proposal_requires_explicit_canonical_apply_and_atomic_history(
    handler, page_edit, design, document
):
    hub, ref, context = _seed_page(handler, page_edit)
    before = design(ref.slug)
    initial_head = before.stored["head.json"]
    turn = proposal(hub, ref, context)
    assert not turn.applied and turn.valid and turn.proposal
    assert design(ref.slug) == before
    assert design(ref.slug).stored["head.json"] == initial_head
    assert turn.turn == "pcb-design-chat-selection_fixture~0"
    denied = design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug=ref.slug,
        turn=turn.turn,
        shown=context["shown"]["snapshot"],
        ops=[{"op": "move", "refdes": "R2", "fixed": "both"}],
    )
    assert not denied.applied
    applied = design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug=ref.slug,
        turn=turn.turn,
        shown=context["shown"]["snapshot"],
    )
    assert applied.applied, applied.error
    assert applied.revision == 1
    assert page_edit(ref.slug).applied_turns() == {turn.turn: 1}
    applied_head = document(ref.slug, "head.json")
    assert applied_head["previous"] == initial_head
    assert applied_head["turn"] == turn.turn
    assert design(ref.slug).poses["R1"]["fixed"] == "xy"
    again = design_turn.apply_proposal(
        Hub(store=page_edit(ref.slug)),
        kind="pcb",
        slug=ref.slug,
        turn=turn.turn,
        shown=context["shown"]["snapshot"],
    )
    assert not again.applied and again.error == "proposal already applied"
    assert page_edit(ref.slug).applied_turns() == {turn.turn: 1}
    assert document(ref.slug, "head.json") == applied_head


@pytest.mark.parametrize("history", [True, False])
def test_applied_turn_alone_is_a_change(
    handler, host, page_edit, design, history, monkeypatch
):
    monkeypatch.setattr(host.documents(), "history", history)
    hub, ref, context = _seed_page(handler, page_edit)
    turn = proposal(hub, ref, context)
    assert turn.valid
    page = hub.store
    before = page.design.revision()
    page.commit(before, "move", turn=turn.turn)
    saved = design(ref.slug)
    assert saved.revision() == before
    assert saved.head["turn"] == turn.turn
    if not history:
        assert saved.log[-1]["turn"] == turn.turn
    again = design_turn.apply_proposal(
        Hub(store=page_edit(ref.slug)),
        kind="pcb",
        slug=ref.slug,
        turn=turn.turn,
        shown=context["shown"]["snapshot"],
    )
    assert not again.applied and again.error == "proposal already applied"
    assert design(ref.slug).stored == saved.stored


@pytest.mark.parametrize(
    "op",
    [
        {"op": "route"},
        {"op": "move", "refdes": "R2", "fixed": "xy"},
        {"op": "move", "refdes": "R1", "layer": "bottom"},
        {"op": "move", "refdes": "R1", "x": True},
        {"op": "move", "refdes": "R1", "x": float("nan")},
        {"op": "move", "refdes": "R1", "fixed": "all"},
        {"op": "move", "refdes": "R1"},
    ],
)
def test_strict_initial_move_roster(handler, page_edit, op):
    _, _, context = _seed_page(handler, page_edit)
    assert pcb_design.vet_move([op], context)


def test_model_mutation_after_display_is_refused_without_history(
    handler, page_edit, design, records
):
    hub, ref, context = _seed_page(handler, page_edit)

    edited_head = None

    def model(_):
        nonlocal edited_head
        handler.put(id=ref.slug, args={"op": "move", "refdes": "R1", "fixed": "rot"})
        edited_head = design(ref.slug).stored["head.json"]
        return json.dumps(
            {
                "ops": [{"op": "move", "refdes": "R1", "fixed": "xy"}],
                "rationale": "lock",
            }
        )

    with pytest.raises(ValueError, match="changed"):
        design_turn.run_turn(
            hub,
            kind="pcb",
            slug=ref.slug,
            message="lock",
            context=context,
            model_call=model,
        )
    assert page_edit(ref.slug).applied_turns() == {}
    assert design(ref.slug).stored["head.json"] == edited_head
    assert (
        records.get_ref(kind="conv", id=design_turn.conv_slug(ref.slug, kind="pcb"))
        is None
    )


def test_cross_owner_instance_is_refused_including_reverse_dependency(store):
    _, ref, _ = seed(store)
    _, foreign, _ = seed(store, "other_fixture")
    with store.tx() as conn:
        conn.execute(
            "UPDATE pcb_instances SET component_id=(SELECT component_id FROM pcb_components WHERE ref_id=%s LIMIT 1) WHERE ref_id=%s AND refdes='R2'",
            (foreign.id, ref.id),
        )
    with store.pcb_view_tx() as conn, pytest.raises(ValueError, match="cross-owner"):
        pcb_design.capture_view(store, ref, conn=conn)


def test_simultaneous_duplicate_apply_commits_one_revision(
    handler, page_edit, design, document
):
    hub, ref, context = _seed_page(handler, page_edit)
    initial_head = design(ref.slug).stored["head.json"]
    turn = proposal(hub, ref, context)
    barrier = threading.Barrier(2)

    def apply(_):
        request = Hub(store=page_edit(ref.slug))
        barrier.wait(timeout=5)
        return design_turn.apply_proposal(
            request,
            kind="pcb",
            slug=ref.slug,
            turn=turn.turn,
            shown=context["shown"]["snapshot"],
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(apply, (0, 1)))
    assert sum(r.applied for r in rows) == 1, rows
    assert page_edit(ref.slug).applied_turns() == {turn.turn: 1}
    assert document(ref.slug, "head.json")["previous"] == initial_head


def _wait_blocked(store, pid):
    deadline = time.monotonic() + 1.0
    with store.pool.connection() as observer:
        while time.monotonic() < deadline:
            if observer.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid)))",
                (pid,),
            ).fetchone()[0]:
                return
            time.sleep(0.005)
    raise AssertionError("guard did not wait on the expected writer")


def test_child_committing_while_guard_waits_is_in_captured_state(store):
    hub, ref, context = seed(store)
    ready = threading.Event()

    def guarded():
        ready.set()
        with store.pcb_guarded_tx(ref.id, ref.slug) as conn:
            return pcb_design.capture_view(store, ref, conn=conn)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.tx() as writer:
            pid = writer.info.backend_pid
            writer.execute(
                "SELECT ref_id FROM refs WHERE ref_id=%s FOR UPDATE", (ref.id,)
            )
            future = pool.submit(guarded)
            assert ready.wait(1)
            _wait_blocked(store, pid)
            writer.execute(
                "INSERT INTO pcb_nets(ref_id,name) VALUES (%s,'arriving-child')",
                (ref.id,),
            )
        view = future.result(timeout=3)
    assert "arriving-child" in {n["name"] for n in view.raw["tables"]["pcb_nets"]}
    with pytest.raises(ValueError, match="changed"):
        pcb_design.resolve_selection(view, context)
    assert history.list_revisions(store, ref.id) == []


def test_cache_guard_protects_absent_keys_allows_reads_and_bounds_contention(store):
    _, ref, _ = seed(store)
    elapsed: dict[str, float] = {}

    def cache_write():
        start = time.monotonic()
        with store.tx() as writer:
            writer.execute("SET LOCAL lock_timeout='100ms'")
            with pytest.raises(errors.LockNotAvailable):
                writer.execute("INSERT INTO part_footprints(lcsc) VALUES ('C999999')")
        elapsed["write"] = time.monotonic() - start

    start = time.monotonic()
    with store.pcb_guarded_tx(ref.id, ref.slug):
        with store.pool.connection() as reader:
            assert reader.execute("SELECT count(*) FROM parts").fetchone()[0] == 0
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(cache_write).result(timeout=1)
    elapsed["guard"] = time.monotonic() - start
    assert 0.08 <= elapsed["write"] < budget(1.0)
    assert elapsed["guard"] < budget(2.0)
    from pathlib import Path

    evidence = Path(".scratch/selection.local/measured-cache-contention.json")
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        json.dumps(
            {
                "upper_bound_seconds": elapsed,
                "lock_timeout_ms": 100,
                "guard_deadline_seconds": 2.0,
                "unrelated_reads_pass": True,
                "absent_insert_refused": True,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    print("PCB cache contention measured seconds:", elapsed)
    with store.pool.connection() as conn:
        assert (
            conn.execute(
                "SELECT 1 FROM part_footprints WHERE lcsc='C999999'"
            ).fetchone()
            is None
        )


def test_existing_child_update_committing_during_leaf_wait_changes_token(store):
    _, ref, context = seed(store)
    with store.pool.connection() as reader:
        pin = reader.execute(
            "SELECT pin_id FROM pcb_pins p JOIN pcb_components c USING(component_id) WHERE c.ref_id=%s ORDER BY pin_id LIMIT 1",
            (ref.id,),
        ).fetchone()[0]

    def guarded():
        with store.pcb_guarded_tx(ref.id, ref.slug) as conn:
            return pcb_design.capture_view(store, ref, conn=conn)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.tx() as writer:
            writer.execute(
                "SELECT pin_id FROM pcb_pins WHERE pin_id=%s FOR UPDATE", (pin,)
            )
            future = pool.submit(guarded)
            _wait_blocked(store, writer.info.backend_pid)
            writer.execute(
                "UPDATE pcb_pins SET note='late-committed' WHERE pin_id=%s", (pin,)
            )
        view = future.result(timeout=3)
    assert view.token != context["shown"]["snapshot"]


def test_slug_delete_rebind_while_guard_waits_refuses_old_numeric_board(store):
    _, ref, _ = seed(store)
    _, foreign, _ = seed(store, "foreign-selection")

    def guarded():
        with store.pcb_guarded_tx(ref.id, ref.slug):
            raise AssertionError("rebound slug must refuse before yield")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.tx() as writer:
            writer.execute(
                "SELECT ref_id FROM refs WHERE ref_id=%s FOR UPDATE", (ref.id,)
            )
            future = pool.submit(guarded)
            _wait_blocked(store, writer.info.backend_pid)
            writer.execute(
                "DELETE FROM ref_identifiers WHERE id_kind='cite_key' AND id_value=%s",
                (ref.slug,),
            )
            writer.execute(
                "INSERT INTO ref_identifiers(id_kind,id_value,ref_id) VALUES ('cite_key',%s,%s)",
                (ref.slug, foreign.id),
            )
        with pytest.raises(ValueError, match="binding changed"):
            future.result(timeout=3)
    assert history.list_checkpoints(store, ref.id) == []


def test_catalogue_replacement_is_blocked_but_unrelated_cache_reads_continue(store):
    _, ref, _ = seed(store)

    def replacing():
        with store.tx() as writer:
            writer.execute("SET LOCAL lock_timeout='100ms'")
            with pytest.raises(errors.LockNotAvailable):
                writer.execute("ALTER TABLE parts RENAME TO parts_fixture_replacement")

    with store.pcb_guarded_tx(ref.id, ref.slug):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(replacing).result(timeout=1)
        with store.pool.connection() as reader:
            assert (
                reader.execute("SELECT count(*) FROM part_footprints").fetchone()[0]
                == 0
            )


def test_retired_rows_are_locked_against_revival(store):
    _, ref, _ = seed(store)
    with store.tx() as conn:
        conn.execute(
            "UPDATE pcb_instances SET retired_at=now() WHERE ref_id=%s AND refdes='R2'",
            (ref.id,),
        )

    def revive():
        with store.tx() as writer:
            writer.execute("SET LOCAL lock_timeout='100ms'")
            with pytest.raises(errors.LockNotAvailable):
                writer.execute(
                    "UPDATE pcb_instances SET retired_at=NULL WHERE ref_id=%s AND refdes='R2'",
                    (ref.id,),
                )

    with store.pcb_guarded_tx(ref.id, ref.slug):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(revive).result(timeout=1)


def test_proposal_arrival_during_apply_serializes_without_corrupting_history(
    handler, page_edit, document, records, monkeypatch
):
    hub, ref, context = _seed_page(handler, page_edit)
    turn = proposal(hub, ref, context)
    entered = threading.Event()
    release = threading.Event()
    attempting = threading.Event()
    original_move = pcb_design._move

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=1)
        return original_move(*args, **kwargs)

    monkeypatch.setattr(pcb_design, "_move", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        apply = pool.submit(
            design_turn.apply_proposal,
            hub,
            kind="pcb",
            slug=ref.slug,
            turn=turn.turn,
            shown=context["shown"]["snapshot"],
        )
        assert entered.wait(timeout=1)
        cslug = design_turn.conv_slug(ref.slug, kind="pcb")

        # Apply is inside records.atomic(). Observe the other writer reaching
        # that same boundary, then check which head it sees once admitted.
        atomic = records.atomic

        def entering_atomic():
            attempting.set()
            return atomic()

        monkeypatch.setattr(records, "atomic", entering_atomic)
        seen = []
        append = pool.submit(
            ConversationHandler(hub=handler.hub).append_turn,
            slug=cslug,
            body="another proposal",
            author="fixture",
            related_ref_id=ref.id,
            before_append=lambda _: seen.append(
                document(ref.slug, "head.json")["turn"]
            ),
            meta={
                "design_kind": "pcb",
                "design": ref.slug,
                "outcome": "proposal (1 op(s), valid)",
                "ops": [{"op": "move", "refdes": "R1", "fixed": "both"}],
                "context": context,
            },
        )
        assert attempting.wait(timeout=1)
        assert not append.done()
        release.set()
        applied = apply.result(timeout=3)
        appended = append.result(timeout=3)
    assert applied.applied, applied.error
    assert seen == [turn.turn]
    assert appended.chunk.ord == 1
    assert page_edit(ref.slug).applied_turns() == {turn.turn: 1}
    assert len(design_turn.transcript(page_edit(ref.slug), ref.slug, kind="pcb")) == 2


def test_remove_recreate_refdes_refuses_old_instance_selection(
    handler, page_edit, design
):
    hub, ref, context = _seed_page(handler, page_edit)
    turn = proposal(hub, ref, context)
    with edit_design(handler.host, ref.slug) as saved:
        removed = next(c for c in saved.board["components"] if c["refdes"] == "R1")
        saved.board["components"].remove(removed)
        wires = saved.board["connections"]
        saved.board["connections"] = [c for c in wires if c["refdes"] != "R1"]
    with edit_design(handler.host, ref.slug) as saved:
        saved.board["components"].insert(0, removed)
        saved.board["connections"] = wires
    hub = Hub(store=page_edit(ref.slug))
    initial_head = design(ref.slug).stored["head.json"]
    result = design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug=ref.slug,
        turn=turn.turn,
        shown=context["shown"]["snapshot"],
    )
    assert not result.applied
    assert page_edit(ref.slug).applied_turns() == {}
    assert design(ref.slug).stored["head.json"] == initial_head


def test_foreign_conversation_namespace_is_not_appended(handler, page_edit, records):
    hub, ref, context = _seed_page(handler, page_edit)
    cslug = design_turn.conv_slug(ref.slug, kind="pcb")
    records.insert_ref(
        kind="conv",
        slug=cslug,
        title="foreign",
        meta={"design_kind": "se", "design": ref.slug},
    )
    with pytest.raises(BadInput, match="ownership"):
        proposal(hub, ref, context)
    conv = records.get_ref(kind="conv", id=cslug)
    assert records.chunks.list_chunks_for_ref(conv.id) == []


def test_default_renderer_bytes_unchanged_and_manifest_targets_escape_identity(
    handler, page_edit
):
    hub, ref, _ = _seed_page(handler, page_edit, placed=True)
    view = capture_page(hub.store)
    renderer = pcb_design.bound_handler(hub.store)
    plain = renderer._render_fab_svg(ref.id, ref.slug).body
    marked = renderer._render_fab_svg(
        ref.id,
        ref.slug,
        selection_manifest={
            "board_ref_id": ref.id,
            "snapshot": view.token,
            "instances": view.instances,
        },
    ).body
    assert renderer._render_fab_svg(ref.id, ref.slug).body == plain
    assert "data-pcb-instance" not in plain
    assert f'data-pcb-board="{ref.id}"' in marked
    for i in view.instances:
        assert f'data-pcb-instance="{i["instance_id"]}"' in marked
    import xml.etree.ElementTree as ET

    ET.fromstring(marked)


def test_geometry_move_and_no_collateral_rollback(handler, page_edit, design):
    hub, ref, context = _seed_page(handler, page_edit, placed=True)
    initial_head = design(ref.slug).stored["head.json"]
    # Exact authored local geometry, not a catalogue placeholder.
    view = capture_page(hub.store)
    context = {**view.context, "selected": [view.instances[0]]}
    before = design(ref.slug)
    error = pcb_design.dry_run(
        hub, ref, context, [{"op": "move", "refdes": "R1", "x": 11.0}]
    )
    assert error is None, error
    assert design(ref.slug) == before
    assert design(ref.slug).stored["head.json"] == initial_head


@pytest.mark.db_only(reason="core legacy chat reads conversation ownership with SQL")
@pytest.mark.parametrize("legacy_kind", ["structure"])
@pytest.mark.parametrize("pcb_first", [False, True])
def test_pcb_and_legacy_namespaces_stay_separate_in_both_creation_orders(
    store, legacy_kind, pcb_first
):
    hub, ref, context = seed(store, "foo")
    legacy = store.insert_ref(kind=legacy_kind, slug="pcb-foo", title="legacy")

    def append_legacy(message):
        return core_design_turn._write_transcript(
            hub,
            kind=legacy_kind,
            design_ref=legacy,
            turn=f"design-chat-pcb-foo~{message}",
            message=str(message),
            handles=[],
            rationale="legacy",
            ops=[{"op": "legacy-fixture"}],
            outcome="proposal (1 op(s), valid)",
        )

    if pcb_first:
        pending = proposal(hub, ref, context)
        append_legacy(0)
    else:
        append_legacy(0)
        pending = proposal(hub, ref, context)
    append_legacy(1)
    assert (
        core_design_turn.conv_slug("pcb-foo", kind=legacy_kind) == "design-chat-pcb-foo"
    )
    assert pending.turn == "pcb-design-chat-foo~0"
    assert [
        t.message
        for t in core_design_turn.transcript(store, "pcb-foo", kind=legacy_kind)
    ] == ["0", "1"]
    assert [t.message for t in design_turn.transcript(store, "foo", kind="pcb")] == [
        "lock resistor"
    ]
    legacy_pending = core_design_turn.pending_proposal(
        store, kind=legacy_kind, slug="pcb-foo"
    )
    pcb_pending = design_turn.pending_proposal(store, kind="pcb", slug="foo")
    assert legacy_pending is not None and pcb_pending is not None
    assert legacy_pending.handle == "design-chat-pcb-foo~1"
    assert pcb_pending.handle == pending.turn
    with store.tx() as conn:
        links = conn.execute(
            "SELECT src_ref_id,dst_ref_id FROM links WHERE dst_ref_id=ANY(%s) AND relation='related-to' ORDER BY dst_ref_id",
            ([ref.id, legacy.id],),
        ).fetchall()
        assert len(links) == 2 and len({a for a, _ in links}) == 2
    assert design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug="foo",
        turn=pending.turn,
        shown=context["shown"]["snapshot"],
    ).applied
    assert len(history.list_revisions(store, ref.id)) == 1
    assert len(core_design_turn.transcript(store, "pcb-foo", kind=legacy_kind)) == 2


@pytest.mark.db_only(reason="core legacy chat reads conversation ownership with SQL")
@pytest.mark.parametrize("legacy_kind", ["structure"])
def test_legacy_read_append_and_apply_refuse_previous_pcb_collision(
    store, legacy_kind, monkeypatch
):
    hub, pcb_ref, _ = seed(store, "foo")
    parent = store.insert_ref(kind=legacy_kind, slug="pcb-foo", title="legacy")
    conv = store.insert_ref(
        kind="conv",
        slug="design-chat-pcb-foo",
        title="foreign old PCB",
        meta={"design_kind": "pcb", "design": "foo"},
    )
    store.add_link(src_ref_id=conv.id, dst_ref_id=pcb_ref.id, relation="related-to")
    store.chunks.insert_chunks(
        conv.id,
        [
            ChunkInsert(
                ord=0,
                text="foreign PCB proposal",
                meta={
                    "design_kind": "pcb",
                    "design": "foo",
                    "ops": [{"op": "move", "refdes": "R1", "fixed": "xy"}],
                    "outcome": "proposal (1 op(s), valid)",
                },
            )
        ],
    )
    before = store.chunks.list_chunks_for_ref(conv.id)
    assert core_design_turn.transcript(store, "pcb-foo", kind=legacy_kind) == []
    assert (
        core_design_turn.pending_proposal(store, kind=legacy_kind, slug="pcb-foo")
        is None
    )
    with pytest.raises(BadInput, match="ownership"):
        core_design_turn._write_transcript(
            hub,
            kind=legacy_kind,
            design_ref=parent,
            turn="design-chat-pcb-foo~1",
            message="refuse",
            handles=[],
            rationale="legacy",
            ops=[],
            outcome="no op",
        )
    monkeypatch.setattr(
        core_design_turn,
        "build_digest",
        lambda *a, **kw: pytest.fail(
            "foreign conversation must refuse before model/digest"
        ),
    )
    with pytest.raises(BadInput, match="ownership"):
        core_design_turn.run_turn(
            hub, kind=legacy_kind, slug="pcb-foo", message="refuse"
        )
    result = core_design_turn.apply_proposal(
        hub,
        kind=legacy_kind,
        slug="pcb-foo",
        turn="design-chat-pcb-foo~0",
        ops=[{"op": "set_desc", "block": "anything", "desc": "foreign"}],
    )
    assert not result.applied and "ownership" in (result.error or "")
    assert store.chunks.list_chunks_for_ref(conv.id) == before
    with store.tx() as conn:
        assert conn.execute(
            "SELECT dst_ref_id FROM links WHERE src_ref_id=%s AND relation='related-to'",
            (conv.id,),
        ).fetchall() == [(pcb_ref.id,)]
    assert history.list_revisions(store, parent.id) == []


@pytest.mark.db_only(reason="core legacy chat reads conversation ownership with SQL")
@pytest.mark.parametrize("legacy_kind", ["structure"])
def test_linked_metadata_free_legacy_transcript_keeps_identity(store, legacy_kind):
    hub = Hub(store=store)
    parent = store.insert_ref(kind=legacy_kind, slug="pcb-old", title="old legacy")
    cslug = "design-chat-pcb-old"
    conv = store.insert_ref(kind="conv", slug=cslug, title="old transcript")
    store.add_link(src_ref_id=conv.id, dst_ref_id=parent.id, relation="related-to")
    store.chunks.insert_chunks(
        conv.id,
        [
            ChunkInsert(
                ord=0,
                text="old proposal",
                meta={
                    "message": "old",
                    "ops": [{"op": "legacy-fixture"}],
                    "outcome": "proposal (1 op(s), valid)",
                },
            )
        ],
    )
    pending = core_design_turn.pending_proposal(store, kind=legacy_kind, slug="pcb-old")
    assert pending is not None and pending.handle == cslug + "~0"
    core_design_turn._write_transcript(
        hub,
        kind=legacy_kind,
        design_ref=parent,
        turn=cslug + "~1",
        message="new",
        handles=[],
        rationale="legacy",
        ops=[],
        outcome="no op",
    )
    assert [
        t.message
        for t in core_design_turn.transcript(store, "pcb-old", kind=legacy_kind)
    ] == ["old", "new"]
    assert store.get_ref(kind="conv", id=cslug).id == conv.id
    refused = core_design_turn.apply_proposal(
        hub,
        kind=legacy_kind,
        slug="pcb-old",
        turn="pcb-design-chat-other~0",
        ops=[{"op": "legacy-fixture"}],
    )
    assert not refused.applied and "ownership" in (refused.error or "")
    assert history.list_revisions(store, parent.id) == []


def test_unrelated_pcb_conv_is_hidden_and_refused_before_model_and_apply(
    handler, page_edit, records
):
    hub, ref, context = _seed_page(handler, page_edit)
    cslug = design_turn.conv_slug(ref.slug, kind="pcb")
    conv = records.insert_ref(kind="conv", slug=cslug, title="unrelated")
    records.chunks.insert_chunks(
        conv.id,
        [
            ChunkInsert(
                ord=0, text="foreign", meta={"outcome": "proposal (valid)", "ops": []}
            )
        ],
    )
    assert design_turn.transcript(page_edit(ref.slug), ref.slug, kind="pcb") == []
    assert (
        design_turn.pending_proposal(page_edit(ref.slug), kind="pcb", slug=ref.slug)
        is None
    )
    with pytest.raises(BadInput, match="ownership"):
        proposal(hub, ref, context)
    result = design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug=ref.slug,
        turn=f"{cslug}~0",
        shown=context["shown"]["snapshot"],
    )
    assert not result.applied and "ownership" in (result.error or "")
    assert len(records.chunks.list_chunks_for_ref(conv.id)) == 1
    assert page_edit(ref.slug).applied_turns() == {}


def test_unavailable_footprint_does_not_invent_identity_and_refuses_geometry(
    handler, page_edit, design
):
    hub, ref, _ = _seed_page(handler, page_edit, part="C999998")
    initial_head = design(ref.slug).stored["head.json"]
    view = capture_page(hub.store)
    item = view.instances[0]
    assert item["footprint"]["id"] is None and not item["footprint"]["available"]
    context = {**view.context, "selected": [item]}
    error = pcb_design.dry_run(
        hub, ref, context, [{"op": "move", "refdes": "R1", "x": 10}]
    )
    assert "trusted footprint" in (error or "")
    assert design(ref.slug).stored["head.json"] == initial_head


def test_cached_library_uuid_and_volatile_stock_are_separate_from_instance_id(
    handler, page_edit
):

    hub, ref, _ = _seed_page(handler, page_edit, part="C999998")
    uuid = "0123456789abcdef0123456789abcdef"
    catalog = handler.host.catalog
    catalog.put_footprint(
        "C999998",
        {
            "source": "easyeda:packageDetail:" + uuid,
            "pads": [
                {"number": "1", "x": 0, "y": 0, "w": 0.6, "h": 0.6, "shape": "rect"}
            ],
        },
    )
    catalog.parts["C999998"] = {"stock": 100, "price": {}}
    before = capture_page(page_edit(ref.slug))
    assert before.instances[0]["footprint"]["id"] == uuid
    assert before.instances[0]["footprint"]["part_lcsc"] == "C999998"
    catalog.parts["C999998"]["stock"] = 5
    after = capture_page(page_edit(ref.slug))
    assert before.token == after.token


def test_repair_rejected_and_noop_use_shared_transcript_without_applying(
    handler, page_edit
):
    hub, ref, context = _seed_page(handler, page_edit)
    replies = iter(
        [
            "not JSON",
            json.dumps(
                {
                    "ops": [{"op": "move", "refdes": "R1", "fixed": "xy"}],
                    "rationale": "lock",
                }
            ),
        ]
    )
    repaired = design_turn.run_turn(
        hub,
        kind="pcb",
        slug=ref.slug,
        message="lock",
        context=context,
        model_call=lambda _: next(replies),
    )
    assert repaired.valid and repaired.repair and repaired.turn
    assert page_edit(ref.slug).applied_turns() == {}
    noops = design_turn.run_turn(
        hub,
        kind="pcb",
        slug=ref.slug,
        message="question",
        context=context,
        model_call=lambda _: json.dumps(
            {"ops": [], "rationale": "cannot be expressed as ops"}
        ),
    )
    assert not noops.applied and not noops.ops and noops.turn
    rejected = design_turn.run_turn(
        hub,
        kind="pcb",
        slug=ref.slug,
        message="route",
        context=context,
        model_call=lambda _: json.dumps(
            {"ops": [{"op": "route"}], "rationale": "unknown"}
        ),
    )
    assert rejected.error and rejected.turn
    assert [
        r.ord for r in design_turn.transcript(page_edit(ref.slug), ref.slug, kind="pcb")
    ] == [
        0,
        1,
        2,
    ]
    pending = design_turn.pending_proposal(
        page_edit(ref.slug), kind="pcb", slug=ref.slug
    )
    assert pending is not None and pending.handle == repaired.turn
    assert not design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug=ref.slug,
        turn=rejected.turn,
        shown=context["shown"]["snapshot"],
    ).applied


def test_apply_superseded_and_changed_owner_link_refuse_without_partial_history(
    handler, page_edit, design, records
):
    hub, ref, context = _seed_page(handler, page_edit)
    initial_head = design(ref.slug).stored["head.json"]
    first = proposal(hub, ref, context)
    second = proposal(hub, ref, context, fixed="both")
    refused = design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug=ref.slug,
        turn=first.turn,
        shown=context["shown"]["snapshot"],
    )
    assert not refused.applied and "superseded" in (refused.error or "")
    _, foreign, _ = _seed_page(handler, page_edit, "foreign-owner")
    conv = records.get_ref(kind="conv", id=design_turn.conv_slug(ref.slug, kind="pcb"))
    with records.atomic() as conn:
        records.remove_link(
            src_ref_id=conv.id, dst_ref_id=ref.id, relation="related-to", conn=conn
        )
        records.add_link(
            src_ref_id=conv.id, dst_ref_id=foreign.id, relation="related-to", conn=conn
        )
    denied = design_turn.apply_proposal(
        hub,
        kind="pcb",
        slug=ref.slug,
        turn=second.turn,
        shown=context["shown"]["snapshot"],
    )
    assert not denied.applied and "ownership" in (denied.error or "")
    assert page_edit(ref.slug).applied_turns() == {}
    assert design(ref.slug).stored["head.json"] == initial_head


def test_invalid_context_refuses_before_any_model_call(handler, page_edit, records):
    hub, ref, context = _seed_page(handler, page_edit)
    for invalid in (
        None,
        {},
        {**context, "selected": []},
        {**context, "selected": [context["selected"][0]] * 2},
    ):
        with pytest.raises(ValueError):
            design_turn.run_turn(
                hub,
                kind="pcb",
                slug=ref.slug,
                message="lock",
                context=invalid,
                model_call=lambda _: pytest.fail("model must not see invalid context"),
            )
    assert (
        records.get_ref(kind="conv", id=design_turn.conv_slug(ref.slug, kind="pcb"))
        is None
    )


def test_prompt_digest_and_selection_are_the_same_shown_snapshot(
    handler, page_edit, monkeypatch
):
    hub, ref, context = _seed_page(handler, page_edit, part="C999998")
    original = pcb_design.view_context

    def changed_between_reads(*args):
        canonical = original(*args)
        # A page owns its board snapshot, but resolves catalog geometry live.
        handler.host.catalog.put_footprint(
            "C999998", {"source": "new geometry", "pads": []}
        )
        return canonical

    monkeypatch.setattr(pcb_design, "view_context", changed_between_reads)
    with pytest.raises(ValueError, match="changed"):
        design_turn.run_turn(
            hub,
            kind="pcb",
            slug=ref.slug,
            message="lock",
            context=context,
            model_call=lambda _: pytest.fail(
                "model must not receive a mixed shown/digest snapshot"
            ),
        )
    assert page_edit(ref.slug).applied_turns() == {}


@pytest.mark.parametrize("collateral", ["group", "router"])
def test_real_handler_group_and_router_collateral_are_refused_and_rolled_back(
    handler, page_edit, design, collateral
):
    _, ref, _ = _seed_page(handler, page_edit, placed=True)
    with edit_design(handler.host, ref.slug) as saved:
        if collateral == "group":
            next(c for c in saved.board["components"] if c["refdes"] == "R2")[
                "refdes"
            ] = "G_R2"
            saved.poses["G_R2"] = saved.poses.pop("R2")
        saved.board["generators"] = [
            {"name": "G", "generator": "ewod_pad_array", "params": {}}
        ]
        saved.generated = {
            "G": {
                "version": 1,
                "refdes": "R1",
                "ledger": {},
                "features": [],
                "measures": [],
            }
        }
    if collateral == "router":
        set_routes(
            handler.host,
            ref.slug,
            routes={"SIG": {"status": "realized"}},
            copper=[
                {
                    "net": "SIG",
                    "ctype": "track",
                    "layer": "F.Cu",
                    "points": [[10, 10], [15, 10]],
                    "width_mm": 0.2,
                }
            ],
        )
    hub = Hub(store=page_edit(ref.slug))
    before = capture_page(hub.store)
    original = design(ref.slug)
    initial_head = design(ref.slug).stored["head.json"]
    context = {
        **before.context,
        "selected": [next(i for i in before.instances if i["refdes"] == "R1")],
    }
    error = pcb_design.dry_run(
        hub, ref, context, [{"op": "move", "refdes": "R1", "x": 11.0}]
    )
    assert "collateral/group/router" in (error or ""), error
    assert design(ref.slug) == original
    assert page_edit(ref.slug).applied_turns() == {}
    assert design(ref.slug).stored["head.json"] == initial_head
