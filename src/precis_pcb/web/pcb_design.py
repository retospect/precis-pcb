"""The shown board, its snapshot token and selectable objects."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from precis.dispatch import Hub
from precis_pcb.design_web import PageEdit
from precis_pcb.handler import PcbHandler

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
    rev = None
    raw = {
        "design": {"ref_id": ref.id, "slug": ref.slug},
        "tables": page.view_rows(),
    }
    tables = raw["tables"]
    clean = _stable(raw)
    clean["head"] = (store.design.stored or {}).get("log.jsonl")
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
