"""Record the kind hooks as called by the host, including sandbox import writes."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any

from precis.dispatch import Hub, kind_hook
from precis.errors import PrecisError
from precis.vendor.datasheet_facts import FACTS_META_KEY
from precis_pcb.export_files import _plain
from precis_pcb.handler import PcbHandler
from tests.port_jobs import _batch, _board_id, _json
from tests.port_ops import Call, _op, _part_numbers, _snapshot, op_answer
from tests.port_puts import _RUN as _RUN_FILES
from tests.port_puts import _catalog, _seed_routes
from tests.port_reads import DESIGNS
from tests.port_web import _related
from tests.port_writes import refusal_answer
from tests.test_pcb_part_bind_op import _seed_part


@dataclass(frozen=True)
class HookCase:
    name: str
    hook: str
    design: str | None
    setup: tuple[Call, ...]
    calls: tuple[dict[str, Any], ...]
    refused: bool = False


def _case(name, hook, design, *calls, setup=(), refused=False):
    return HookCase(name, hook, design, setup, calls, refused)


_DEFAULT = "checklist_default_applies"
_DRC = "drc_clean_verdict"
_IMPORT = "import_sandbox_run"
_FINGERPRINT = "checklist_bridge.fingerprint"
_TOOL = "checklist_bridge.tool_check"
_ANCHOR = "checklist_bridge.anchor_exists"
_INPUT = "checklist_bridge.input_revision"
_DELETE = ("delete", {})
_EMPTY = ("put", {})
_MOVE = _op("move", refdes="U1", y=2.0)
_GATE = {"ref_id": "{id}", "board": "pb{id}"}
_MECH = {"checklist": {"name": "pcb-mech-env"}, "ref_id": "{id}"}


def _bridge(**kwargs):
    return {"ref_id": "{id}", **kwargs}


def _tools(*items):
    return tuple(_bridge(item_name=item) for item in items)


def _eval(name, evaluator, design, *, pcb="{slug}", setup=(), refused=False):
    spec = {"type": evaluator}
    if pcb is not None:
        spec["pcb"] = pcb
    # The worker passes the calling todo's number separately from the PCB.
    return _case(
        name,
        "auto_check_evaluators." + evaluator,
        design,
        {"spec": spec, "ref_id": "{todo}"},
        setup=setup,
        refused=refused,
    )


_SCOPES = tuple(
    _bridge(anchors=anchors)
    for anchors in (
        [],
        ["B"],
        ["N1"],
        ["A"],
        ["E"],
        ["N2"],
        ["B", "N1", "E"],
    )
)
# A is both a refdes and a net. E starts missing, then joins B on N1.
# Repeat the identical probes on the same board after each handler edit.
_FP_CASE = "012-fingerprint-edits"
_EDITS = {
    _FP_CASE: {
        len(_SCOPES) + 1: _batch(
            {
                "components": [{"refdes": "E", "pins": [{"name": "1"}]}],
                "connections": [{"net": "N1", "refdes": "E", "pin": "1"}],
            }
        ),
        2 * len(_SCOPES) + 1: ("put", {"title": "Revised title"}),
    }
}
_ITEMS = ("drc-clean", "all-nets-routed", "netlist-exceptions-clean", "unknown")
_FACT_PART = "C970123"
_NO_PART = "C970124"
_INPUTS = tuple(
    _bridge(name=name)
    for name in (
        "margin:fixed-derating",
        "pcb:mech-env",
        "part:" + _FACT_PART,
        "part:" + _NO_PART,
        "unknown",
    )
)
_RUN = {"out_dir": "run", "run_job": "{job}"}

HOOKS = [
    _case("001-default-rigid", _DEFAULT, "crossed", _MECH),
    _case(
        "002-default-coating",
        _DEFAULT,
        None,
        _MECH,
        setup=(_batch({"meta": {"coating": "parylene"}}),),
    ),
    _case(
        "003-default-feature",
        _DEFAULT,
        None,
        _MECH,
        setup=(
            _batch(
                {
                    "features": [
                        {
                            "ftype": "tape_mask",
                            "geom": {
                                "kind": "parylene",
                                "polygon": [[4, 8], [6, 8], [6, 10], [4, 10]],
                            },
                        }
                    ],
                }
            ),
        ),
    ),
    _case(
        "004-default-other",
        _DEFAULT,
        "crossed",
        {"checklist": {"name": "pcb-tapeout"}, "ref_id": "{id}"},
    ),
    _case("005-default-deleted", _DEFAULT, "placed", _MECH, setup=(_DELETE,)),
    _case("006-drc-verdict-no-run", _DRC, "crossed", _GATE),
    _case("007-drc-verdict-stale", _DRC, "placed", _GATE, setup=(_MOVE,)),
    _case("008-drc-verdict-errors", _DRC, "placed", _GATE),
    _case("009-drc-verdict-waived", _DRC, "crossed", _GATE),
    _case("010-drc-verdict-warnings", _DRC, "crossed", _GATE),
    _case("011-drc-verdict-deleted", _DRC, "placed", _GATE, setup=(_DELETE,)),
    _case(
        _FP_CASE,
        _FINGERPRINT,
        "crossed",
        *(_SCOPES * 3),
        setup=(_batch({"nets": [{"name": "A"}]}),),
    ),
    _case(
        "013-fingerprint-deleted",
        _FINGERPRINT,
        "placed",
        _bridge(anchors=[]),
        _bridge(anchors=["U1", "SIG"]),
        setup=(_DELETE,),
    ),
    _case("014-tool-empty", _TOOL, None, *_tools(*_ITEMS), setup=(_EMPTY,)),
    _case("015-tool-errors", _TOOL, "placed", *_tools(*_ITEMS[:3])),
    _case("016-tool-stale", _TOOL, "placed", *_tools("drc-clean"), setup=(_MOVE,)),
    _case("017-tool-warnings", _TOOL, "crossed", *_tools("drc-clean")),
    _case("018-tool-waived", _TOOL, "crossed", *_tools("drc-clean")),
    _case("019-tool-realized", _TOOL, "crossed", *_tools(*_ITEMS[1:3])),
    _case("020-tool-partial", _TOOL, "routed", *_tools("all-nets-routed")),
    _case("021-tool-deleted", _TOOL, "placed", *_tools(*_ITEMS), setup=(_DELETE,)),
    _case(
        "022-anchor-exists",
        _ANCHOR,
        "placed",
        *(_bridge(anchor=a) for a in ("U1", "SIG", "missing")),
    ),
    _case(
        "023-anchor-deleted", _ANCHOR, "placed", _bridge(anchor="U1"), setup=(_DELETE,)
    ),
    _case("024-input-revisions", _INPUT, "routed", *_INPUTS),
    _case(
        "025-input-deleted",
        _INPUT,
        "placed",
        _bridge(name="pcb:mech-env"),
        setup=(_DELETE,),
    ),
    _eval("026-placement-legal", "placement_legal", "crossed"),
    _eval("027-placement-unplaced", "placement_legal", "unplaced"),
    _eval("028-placement-empty", "placement_legal", None, setup=(_EMPTY,), pcb="{id}"),
    _eval("029-route-realized", "route_complete", "crossed"),
    _eval("030-route-partial", "route_complete", "routed"),
    _eval("031-route-unstarted", "route_complete", "crossed"),
    _eval("032-route-no-nets", "route_complete", None, setup=(_EMPTY,), pcb="{id}"),
    _eval("033-netlist-errors", "netlist_drc_clean", "placed"),
    _eval("034-netlist-warnings", "netlist_drc_clean", "crossed"),
    _eval("035-netlist-waived", "netlist_drc_clean", "crossed"),
    _eval("036-netlist-no-run", "netlist_drc_clean", "crossed", pcb="{id}"),
    _eval("037-netlist-stale", "netlist_drc_clean", "placed", setup=(_MOVE,)),
    *[
        case
        for prefix, evaluator in (
            (38, "placement_legal"),
            (42, "route_complete"),
            (46, "netlist_drc_clean"),
        )
        for case in (
            _eval(
                f"{prefix:03}-{evaluator.split('_')[0]}-no-design",
                evaluator,
                None,
                pcb=None,
                refused=True,
            ),
            _eval(
                f"{prefix + 1:03}-{evaluator.split('_')[0]}-bool",
                evaluator,
                None,
                pcb=True,
                refused=True,
            ),
            _eval(
                f"{prefix + 2:03}-{evaluator.split('_')[0]}-deleted-id",
                evaluator,
                "placed",
                pcb="{id}",
                setup=(_DELETE,),
            ),
            _eval(
                f"{prefix + 3:03}-{evaluator.split('_')[0]}-deleted-slug",
                evaluator,
                "placed",
                setup=(_DELETE,),
                refused=True,
            ),
        )
    ],
    _case("050-import-new-replay", _IMPORT, None, _RUN, _RUN),
    _case("051-import-existing", _IMPORT, "placed", _RUN, refused=True),
    _case("052-import-deleted", _IMPORT, "placed", _RUN, setup=(_DELETE,)),
    _case(
        "053-import-no-run", _IMPORT, None, {**_RUN, "out_dir": "empty"}, refused=True
    ),
    _case(
        "054-import-other-kind",
        _IMPORT,
        None,
        {**_RUN, "out_dir": "other-kind"},
        refused=True,
    ),
    _case("055-drc-verdict-clean", _DRC, "crossed", _GATE),
    _case("056-tool-clean", _TOOL, "crossed", *_tools("drc-clean")),
    _eval("057-netlist-clean", "netlist_drc_clean", "crossed"),
]


def _bind(value, slug, number, **refs):
    if isinstance(value, dict):
        return {k: _bind(v, slug, number, **refs) for k, v in value.items()}
    if isinstance(value, str):
        if value == "{id}":
            return number
        if value in refs:
            return refs[value]
        value = value.replace("{slug}", slug).replace("{id}", str(number))
        if "{never}" in refs:
            value = value.replace("{never}", str(refs["{never}"]))
        return value
    return value


# Mirror the deleted probes, including every call of a multi-call method.
# The import takes a producing job number rather than a design number.
NEVER = 2_000_000_000
NEVER_FOR = {}
for _index, _deleted in enumerate(
    (
        "005-default-deleted",
        "011-drc-verdict-deleted",
        "013-fingerprint-deleted",
        "021-tool-deleted",
        "023-anchor-deleted",
        "025-input-deleted",
        "040-placement-deleted-id",
        "044-route-deleted-id",
        "048-netlist-deleted-id",
    ),
    58,
):
    _source = next(c for c in HOOKS if c.name == _deleted)
    _name = f"{_index:03}-" + _deleted[4:].split("-deleted")[0] + "-never"
    NEVER_FOR[_deleted] = _name
    HOOKS.append(
        _case(
            _name,
            _source.hook,
            None,
            *(_bind(call, "{slug}", "{never}") for call in _source.calls),
        )
    )
HOOKS.append(
    _case(
        "067-import-never", _IMPORT, None, {**_RUN, "run_job": "{never}"}, refused=True
    )
)

HOOK_LIVE_ONLY = {
    "024-input-revisions": "The host owns the part record and its datasheet facts revision.",
    "050-import-new-replay": "The host owns the producing job.",
    "052-import-deleted": "The host owns the producing job.",
    "067-import-never": "The producing job must be absent in the host's records.",
}
HOOK_OPEN = {
    "024-input-revisions": (
        "The pcb:mech-env digest includes the order of the derived copper rows. "
        "The database read the two tracks at y=9 then y=8. routes.json sorts "
        "them at export and retains no database row order."
    ),
}
HOOK_DIFFERS = {
    "005-default-deleted": {"deleted_rows"},
    "007-drc-verdict-stale": {"run_id"},
    "008-drc-verdict-errors": {"run_id"},
    "009-drc-verdict-waived": {"run_id"},
    "010-drc-verdict-warnings": {"run_id"},
    "011-drc-verdict-deleted": {"deleted_rows"},
    "012-fingerprint-edits": {"board_number"},
    "013-fingerprint-deleted": {"deleted_rows"},
    "015-tool-errors": {"run_id"},
    "016-tool-stale": {"run_id"},
    "017-tool-warnings": {"run_id"},
    "018-tool-waived": {"run_id"},
    "021-tool-deleted": {"deleted_rows"},
    "024-input-revisions": {"board_number", "feature_numbers"},
    "025-input-deleted": {"deleted_rows"},
    "048-netlist-deleted-id": {"deleted_rows"},
    "055-drc-verdict-clean": {"run_id"},
    "056-tool-clean": {"run_id"},
}


LEFT_OUT = {
    "quest_board_panel": "Recorded by tests/port_web.py on the quest page.",
    "quest_board_declares_objectives": "Recorded by tests/port_web.py on the quest page.",
}


def hook_answer(store, slug, number, case, call, *, host=None):
    """Call the registered class hook. The harvester consumes Response.body."""
    name, _, member = case.hook.partition(".")
    hook = kind_hook("pcb", name)
    assert hook is not None, case.hook
    binding = {} if host is None else {"host": host}
    args = _bind(call, slug, number)
    try:
        if name == "checklist_bridge":
            result = getattr(hook(**binding), member)(store, **args)
        elif name == "auto_check_evaluators":
            result = hook(**binding)[member](store, args["spec"], ref_id=args["ref_id"])
        elif name == _IMPORT:
            result = hook(
                store, Path(args["out_dir"]), run_job=args["run_job"], **binding
            ).body
        else:
            result = hook(store, **args, **binding)
    except PrecisError as exc:
        return refusal_answer(exc)
    return _plain(asdict(result) if is_dataclass(result) else result)


def _prepare_run(folder, slug):
    folder.mkdir(exist_ok=True)
    if folder.name == "empty":
        return
    # port_puts' real write_manifest output, including the sibling trace.
    # The harvest selects its destination from the manifest's top-level slug.
    for name, body in _RUN_FILES.items():
        doc = json.loads(body)
        if name == "manifest.json":
            doc["slug"] = slug
            if folder.name == "other-kind":
                doc["kind"] = "cad"
        _json(folder / name, doc)


def _prepare_stored(store, case, ref_id):
    # These are worker outputs. There is no handler op to realize a route
    # synchronously or to waive a particular persisted DRC finding.
    if case.name in {"019-tool-realized", "029-route-realized"}:
        _seed_routes(store, ref_id)
    if case.name.endswith(("-waived", "-warnings", "-clean")):
        waived = case.name.endswith("-waived")
        board = store.pcb_ensure_board(ref_id)
        store.pcb_write_drc_findings(
            board,
            case.name,
            []
            if case.name.endswith("-clean")
            else [
                {
                    "rule": "clearance" if waived else "silk",
                    "severity": "error" if waived else "warn",
                    "objects": [],
                    "detail": "",
                },
            ],
        )
        if waived:
            with store.pool.connection() as conn:
                conn.execute(
                    "UPDATE pcb_drc_findings SET waived_by = 'reviewer' "
                    "WHERE board_id = %s AND run_id = %s",
                    (board, case.name),
                )
    if case.name == "024-input-revisions":
        _seed_part(store, _FACT_PART)
        part = store.ensure_part_ref(_FACT_PART)
        store.update_ref(part, meta_patch={FACTS_META_KEY: {"rev": 3}})


def _outside(store, ids, job):
    # list_chunks_for_ref in port_web excludes the negative-ord search card.
    state = {f"job/{job}/chunks": _related(store, job)["chunks"]}
    for number in ids:
        with store.pool.connection() as conn:
            creation = conn.execute(
                "SELECT to_jsonb(c) FROM web_ref_creations c WHERE ref_id = %s",
                (number,),
            ).fetchone()
        if creation is not None:
            state[f"pcb/{number}/creation"] = creation[0]
        state[f"pcb/{number}/identifiers"] = store.list_ref_identifiers(number)
        state[f"pcb/{number}/card_combined"] = [
            asdict(row)
            for row in store.chunks.list_chunks_for_ref_by_kind(number, "card_combined")
        ]
    return state


def _edit(handler, slug, call):
    answer = op_answer(handler, slug, call)
    assert not answer.startswith("REFUSED "), (slug, call, answer)


def prepare_hook(store, case, slug):
    handler = PcbHandler(hub=Hub(store=store))
    if case.design is not None:
        DESIGNS[case.design](handler, slug=slug)
    for call in case.setup:
        _edit(handler, slug, call)
    ref = store.get_ref(kind="pcb", id=slug, include_deleted=True)
    number = ref.id if ref is not None else None
    _prepare_stored(store, case, number)
    return number


def _record(store, root, case):
    slug = "hook-" + case.name
    number = prepare_hook(store, case, slug)
    handler = PcbHandler(hub=Hub(store=store))
    ids = {}
    _snapshot(store, root / "before", [slug], ids)
    parts = _part_numbers(store, ids, case.setup)
    refs = {"{never}": NEVER}
    if case.name.endswith("-never"):
        assert not store.fetch_refs_by_ids([refs["{never}"]])
    if case.hook.startswith("auto_check_evaluators."):
        refs["{todo}"] = store.insert_ref(kind="todo", slug=None, title=slug).id
    if case.hook == _IMPORT:
        refs["{job}"] = store.insert_ref(
            kind="job", slug=None, title="sandbox", meta={}
        ).id
        _prepare_run(root / case.calls[0]["out_dir"], slug)
    if case.name == "024-input-revisions":
        parts += [_FACT_PART, _NO_PART]

    edits = _EDITS.get(case.name, {})
    meta = {
        "slug": slug,
        "ref_id": number,
        "board_id": _board_id(store, number) if number is not None else None,
        "catalog": _catalog(store, parts=parts),
        "calls": [],
        "outside": [],
    }
    if case.name == "024-input-revisions":
        meta["feature_ids"] = [f["feature_id"] for f in store.pcb_features_list(number)]
        meta["part_facts"] = {}
        for part in (_FACT_PART, _NO_PART):
            part_id = store.part_ref_id(part)
            meta["part_facts"][part] = (
                None
                if part_id is None
                else {
                    "ref_id": part_id,
                    FACTS_META_KEY: store.get_ref(kind="part", id=part_id).meta.get(
                        FACTS_META_KEY
                    ),
                }
            )
    if edits:
        meta["edits_before_call"] = edits
    answers = root / "answers"
    answers.mkdir(exist_ok=True)
    for index, template in enumerate(case.calls, 1):
        if index in edits:
            _edit(handler, slug, edits[index])
        sent = _bind(template, slug, number, **refs)
        meta["calls"].append(sent)
        args = sent
        if case.hook == _IMPORT:
            job = sent["run_job"]
            previous = _outside(store, ids, job)
            args = {**sent, "out_dir": root / sent["out_dir"]}
        answer = hook_answer(store, slug, number, case, args)
        _json(answers / f"{index}.json", answer)
        assert (isinstance(answer, str) and answer.startswith("REFUSED ")) == (
            case.refused and index == len(case.calls)
        ), (case.name, index, answer)
        changes = {}
        if case.hook == _IMPORT:
            _snapshot(store, root / "after" / str(index), [slug], ids)
            live = store.get_ref(kind="pcb", id=slug)
            meta["after_ref_id"] = live.id if live is not None else None
            if number is None and live is not None:
                number = meta["ref_id"] = live.id
            changes = {
                k: v
                for k, v in _outside(store, ids, job).items()
                if v != previous.get(k)
            }
        meta["outside"].append(changes)
    _json(root / "meta.json", meta)


def dump_hooks(store, out: Path) -> None:
    for case in HOOKS:
        _record(store, out / case.name, case)
