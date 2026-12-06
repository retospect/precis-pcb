"""PCB binding for the shared tool-less chat engine, not another turn engine.

The shown token binds the current design and its selection rows. The database
guards and checkpoints one stored move on one connection. A document request
validates a private copy and publishes against the head it loaded. Both paths
check for collateral changes and run model calls outside the write unit.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from typing import Any

from precis.dispatch import Hub
from precis.errors import BadInput, NotFound
from precis_pcb.design_web import PageEdit
from precis_pcb.docstore import RevisionConflict
from precis_pcb.handler import STALE_EDIT, PcbHandler

VOLATILE = {"created_at", "updated_at", "generated_at", "fetched_at", "refreshed_at"}

_UUID = re.compile(
    r"easyeda:packageDetail:([0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$"
)


@dataclass(frozen=True)
class PcbView:
    ref: Any
    raw: dict[str, Any]
    token: str
    revision: int | None
    instances: list[dict[str, Any]]

    @property
    def context(self) -> dict[str, Any]:
        return {
            "board": {"ref_id": self.ref.id, "slug": self.ref.slug},
            "shown": {"snapshot": self.token, "revision": self.revision},
            "selected": [],
        }


def _stable(raw: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(raw)
    for table, rows in result["tables"].items():
        for row in rows:
            if table == "parts":
                for key in ("stock", "price", "basic", "jlcpcb_assemblable"):
                    row.pop(key, None)
            for key in VOLATILE | {"description_tsv"}:
                row.pop(key, None)
    return result


def bound_handler(store):
    handler = PcbHandler(hub=Hub(store=store.records), host=store.host)
    handler.store = handler._view_queries = store
    return handler


def capture_view(store: PageEdit, ref: Any, *, conn: Any) -> PcbView:
    page = store
    current = ref
    rev = len(page.applied_turns()) or None
    raw = {
        "design": {"ref_id": ref.id, "slug": ref.slug},
        "tables": page.view_rows(),
    }
    tables = raw["tables"]
    clean = _stable(raw)
    clean["head"] = (store.design.stored or {}).get("head.json")
    clean["revision"] = store.design.revision()
    token = (
        "pcb-view-v1:"
        + hashlib.sha256(
            json.dumps(
                clean, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
    )
    components = {r["component_id"]: r for r in tables["pcb_components"]}
    cached = {r["lcsc"]: r for r in tables["part_footprints"]}
    local = {r["name"]: r for r in tables["pcb_local_footprints"]}
    instances = []
    for row in tables["pcb_instances"]:
        if row.get("retired_at"):
            continue
        component = components[row["component_id"]]
        if component.get("retired_at"):
            raise ValueError("live instance depends on a retired component")
        part = component.get("part_lcsc")
        label = component.get("footprint")
        footprint: dict[str, Any] = {
            "scheme": None,
            "id": None,
            "part_lcsc": part,
            "label": label,
            "available": False,
        }
        if part:
            match = _UUID.fullmatch(str(cached.get(part, {}).get("source") or ""))
            if match:
                footprint.update(scheme="easyeda", id=match[1], available=True)
        elif label in local:
            footprint.update(
                scheme="pcb-local", id={"ref_id": ref.id, "name": label}, available=True
            )
        instances.append(
            {
                "kind": "instance",
                "key": f"instance:{row['instance_id']}",
                "instance_id": row["instance_id"],
                "refdes": row["refdes"],
                "footprint": footprint,
            }
        )
    return PcbView(current, raw, token, rev, instances)


def instance_poses(view: PcbView) -> dict[int, dict[str, Any]]:
    """``{instance_id: {x, y, rot, fixed, layer}}`` of the shown snapshot's
    instance rows; the model prompt and the Selection box read the same pose."""
    return {
        r["instance_id"]: {k: r[k] for k in ("x", "y", "rot", "fixed", "layer")}
        for r in view.raw["tables"]["pcb_instances"]
    }


def selection_manifest(view: PcbView) -> dict[str, Any]:
    """What the SVG route and :func:`selection_objects` hand the handler: the
    shown token, the instance identities and the live raw rows the
    :mod:`precis_pcb.selectables` builder joins pads to pins and nets with."""
    tables = view.raw["tables"]

    def live(name: str) -> list[dict[str, Any]]:
        return [r for r in tables[name] if not r.get("retired_at")]

    return {
        "board_ref_id": view.ref.id,
        "snapshot": view.token,
        "instances": view.instances,
        "rows": {
            "instances": live("pcb_instances"),
            "components": live("pcb_components"),
            "pins": live("pcb_pins"),
            "nets": live("pcb_nets"),
        },
    }


def selection_objects(store: Any, view: PcbView) -> list[dict[str, Any]]:
    """Identity dicts of every selectable object of the shown board. Runs the
    handler on the caller's connection/transaction (same pattern as
    ``board.svg``); raises ``ValueError`` when the board is not renderable."""
    try:
        objects = bound_handler(store).selection_objects(
            view.ref.id, str(view.ref.slug), selection_manifest(view)
        )
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("PCB board is not renderable") from exc
    return [o.identity for o in objects]


def resolve_selection(view: PcbView, context: Any, store: Any = None) -> dict[str, Any]:
    if not isinstance(context, dict) or set(context) != {"board", "shown", "selected"}:
        raise ValueError("invalid PCB selection context")
    if (
        context["board"] != view.context["board"]
        or context["shown"] != view.context["shown"]
    ):
        raise ValueError("shown PCB snapshot changed; reload and select again")
    selected = context["selected"]
    if not isinstance(selected, list) or len(selected) != 1:
        raise ValueError("select exactly one board object")
    item = selected[0]
    if not isinstance(item, dict):
        raise ValueError("invalid selection identity")
    kind = item.get("kind", "instance")
    if kind == "instance":
        if type(item.get("instance_id")) is not int:
            raise ValueError("invalid instance identity")
        # A gr473212 context stored before kind/key existed still resolves.
        item = {"kind": "instance", "key": f"instance:{item['instance_id']}", **item}
        actual = next(
            (r for r in view.instances if r["instance_id"] == item["instance_id"]),
            None,
        )
        if actual is None or actual != item:
            raise ValueError(
                "selected instance/footprint is absent, ambiguous or forged"
            )
        return {**view.context, "selected": [copy.deepcopy(actual)]}
    if store is None or not isinstance(item.get("key"), str):
        raise ValueError("selected object is absent, ambiguous or forged")
    matches = [o for o in selection_objects(store, view) if o["key"] == item["key"]]
    if len(matches) != 1 or matches[0] != item:
        raise ValueError("selected object is absent, ambiguous or forged")
    return {**view.context, "selected": [copy.deepcopy(matches[0])]}


def view_context(store: Any, slug: str, context: Any) -> dict[str, Any]:
    with store.pcb_view_tx() as conn:
        ref = store.get_ref(kind="pcb", id=slug, conn=conn)
        if ref is None:
            raise NotFound("PCB design not found")
        return resolve_selection(capture_view(store, ref, conn=conn), context, store)


def vet_move(ops: list[dict[str, Any]], context: Any = None) -> str | None:
    if not ops:
        return None
    if (
        context is not None
        and context["selected"][0].get("kind", "instance") != "instance"
    ):
        return "moves need a selected component instance; select the component"
    if len(ops) != 1:
        return "PCB supports exactly one selected instance move"
    op = ops[0]
    if set(op) - {"op", "refdes", "x", "y", "rot", "fixed"} or op.get("op") != "move":
        return "PCB supports only move{refdes,x?,y?,rot?,fixed?}"
    if not isinstance(op.get("refdes"), str) or not op["refdes"]:
        return "move requires exact refdes"
    if not set(op) & {"x", "y", "rot", "fixed"}:
        return "move requires at least one supported change"
    for key in ("x", "y", "rot"):
        if key in op and (
            type(op[key]) not in (int, float) or not math.isfinite(op[key])
        ):
            return f"move.{key} must be a finite number"
    if "fixed" in op and op["fixed"] not in (None, "xy", "rot", "both"):
        return "fixed must be null, xy, rot or both"
    if context is not None and op["refdes"] != context["selected"][0]["refdes"]:
        return "move target differs from the selected instance"
    return None


def _move(
    hub: Hub,
    view: PcbView,
    context: dict[str, Any],
    ops: list[dict[str, Any]],
) -> None:
    if error := vet_move(ops, context):
        raise ValueError(error)
    if not ops:
        raise ValueError("nothing to apply")
    selected = context["selected"][0]
    if {"x", "y", "rot"} & ops[0].keys():
        footprint = selected["footprint"]
        geometry = (
            [
                r
                for r in view.raw["tables"]["part_footprints"]
                if r["lcsc"] == footprint["part_lcsc"]
            ]
            if footprint["part_lcsc"]
            else [
                r
                for r in view.raw["tables"]["pcb_local_footprints"]
                if r["name"] == footprint["label"]
            ]
        )
        if not footprint["available"] or not geometry or not geometry[0].get("pads"):
            raise ValueError(
                "geometry move needs a trusted footprint; identity unavailable"
            )
        if len(view.instances) > 128 or len(view.raw["tables"]["pcb_pins"]) > 2048:
            raise ValueError("geometry move exceeds the bounded validator envelope")
    if all(
        next(
            r
            for r in view.raw["tables"]["pcb_instances"]
            if r["instance_id"] == selected["instance_id"]
        )[k]
        == v
        for k, v in ops[0].items()
        if k in {"x", "y", "rot", "fixed"}
    ):
        raise ValueError("move has no supported state change")
    with hub.live_store.guard_move(ops[0]):
        bound_handler(hub.live_store)._op_move(view.ref, ops[0])


def dry_run(
    hub: Hub, ref: Any, context: dict[str, Any], ops: list[dict[str, Any]]
) -> str | None:
    started = time.monotonic()
    try:
        page = hub.live_store
        trial = page.trial()
        view = capture_view(trial, ref, conn=None)
        canonical = resolve_selection(view, context, trial)
        _move(Hub(store=trial), view, canonical, ops)
        return None
    except (ValueError, BadInput, NotFound) as exc:
        return str(exc)
    finally:
        # Recorded by the existing web logger; tests measure residence separately.
        import logging

        logging.getLogger(__name__).info(
            "pcb dry guard %.6fs", time.monotonic() - started
        )
    return None


def digest(store: Any, slug: str, *, context: dict[str, Any] | None = None) -> str:
    with store.pcb_view_tx() as conn:
        ref = store.get_ref(kind="pcb", id=slug, conn=conn)
        if ref is None:
            raise NotFound("PCB design not found")
        view = capture_view(store, ref, conn=conn)
        selected = None
        if context is not None:
            selected = resolve_selection(view, context, store)["selected"][0]
        poses = instance_poses(view)
        body: dict[str, Any] = {
            "board": view.context["board"],
            "shown": view.context["shown"],
            "instances": [
                {**i, "pose": poses[i["instance_id"]]} for i in view.instances
            ],
        }
        if selected is not None:
            body["selected"] = selected
        return json.dumps(body, sort_keys=True)


def apply_proposal(hub: Hub, slug: str, turn: str | None, shown: str | None) -> Any:
    from precis_pcb.web import design_turn

    result = design_turn.TurnResult
    store = hub.live_store
    started = time.monotonic()
    try:
        ref = store.get_ref(kind="pcb", id=slug)
        cslug = design_turn.conv_slug(slug, kind="pcb")
        conv = store.get_ref(kind="conv", id=cslug)
        if ref is None or conv is None or not turn or not shown:
            raise ValueError("stored proposal and shown snapshot required")
        page = store
        with store.records.atomic() as conn:
            current = store.get_ref(kind="conv", id=conv.id, conn=conn)
            if (
                current is None
                or current.meta.get("design_kind") != "pcb"
                or current.meta.get("design") != slug
            ):
                raise ValueError("conversation ownership mismatch")
            links = page.related_targets(conv.id)
            if links != [(ref.id,)]:
                raise ValueError("proposal ownership link changed")
            blocks = store.chunks.list_chunks_for_ref(conv.id, conn=conn)
            eligible = [
                b
                for b in blocks
                if (b.meta or {}).get("outcome", "").startswith("proposal ")
            ]
            latest = eligible[-1] if eligible else None
            if latest is None or turn != f"{cslug}~{latest.ord}":
                raise ValueError("proposal is absent or superseded")
            meta = latest.meta or {}
            if meta.get("design_kind") != "pcb" or meta.get("design") != slug:
                raise ValueError("proposal belongs to another design")
            applied = turn in page.applied_turns()
            if applied:
                raise ValueError("proposal already applied")
            view = capture_view(store, ref, conn=conn)
            context = resolve_selection(view, meta.get("context"), store)
            if shown != view.token:
                raise ValueError(STALE_EDIT)
            ops = meta.get("ops")
            if not isinstance(ops, list) or not all(isinstance(op, dict) for op in ops):
                raise ValueError("invalid stored proposal")
            _move(hub, view, context, ops)
            rev = (view.revision or 0) + 1
            store.documents = store.host.documents(tx=conn)
            page.commit(page.before, "move", turn=turn)
            return result(
                applied=True,
                ops=ops,
                valid=True,
                revision=rev,
                turn=turn,
            )
    except (ValueError, BadInput, NotFound) as exc:
        return result(applied=False, error=str(exc), turn=turn)
    except RevisionConflict:
        return result(
            applied=False,
            error="shown PCB snapshot changed; reload and select again",
            turn=turn,
        )
    finally:
        import logging

        logging.getLogger(__name__).info(
            "pcb apply guard %.6fs", time.monotonic() - started
        )
