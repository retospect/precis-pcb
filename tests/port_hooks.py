"""Cases and expected differences for the recorded kind hooks."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any

from precis.dispatch import kind_hook
from precis.errors import PrecisError
from tests.port_data import plain
from tests.port_jobs import _batch, _json
from tests.port_ops import Call, _op, op_answer
from tests.port_puts import _RUN as _RUN_FILES
from tests.port_writes import refusal_answer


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
HOOK_DIFFERS = {
    "005-default-deleted": {"deleted_rows"},
    "007-drc-verdict-stale": {"run_id"},
    "008-drc-verdict-errors": {"run_id"},
    "009-drc-verdict-waived": {"run_id"},
    "010-drc-verdict-warnings": {"run_id"},
    "011-drc-verdict-deleted": {"deleted_rows"},
    "012-fingerprint-edits": {"document_fingerprint"},
    "013-fingerprint-deleted": {"deleted_rows"},
    "015-tool-errors": {"run_id"},
    "016-tool-stale": {"run_id"},
    "017-tool-warnings": {"run_id"},
    "018-tool-waived": {"run_id"},
    "021-tool-deleted": {"deleted_rows"},
    "024-input-revisions": {"document_mech_env"},
    "025-input-deleted": {"deleted_rows"},
    "048-netlist-deleted-id": {"deleted_rows"},
    "055-drc-verdict-clean": {"run_id"},
    "056-tool-clean": {"run_id"},
}


LEFT_OUT = {
    "quest_board_panel": "Recorded by tests/port_web.py on the quest page.",
    "quest_board_declares_objectives": "Recorded by tests/port_web.py on the quest page.",
}


def hook_answer(store, slug, number, case, call, *, host):
    """Call the registered class hook. The harvester consumes Response.body."""
    name, _, member = case.hook.partition(".")
    hook = kind_hook("pcb", name)
    assert hook is not None, case.hook
    args = _bind(call, slug, number)
    try:
        if name == "checklist_bridge":
            result = getattr(hook(host=host), member)(store, **args)
        elif name == "auto_check_evaluators":
            result = hook(host=host)[member](store, args["spec"], ref_id=args["ref_id"])
        elif name == _IMPORT:
            result = hook(
                store, Path(args["out_dir"]), run_job=args["run_job"], host=host
            ).body
        else:
            result = hook(store, **args, host=host)
    except PrecisError as exc:
        return refusal_answer(exc)
    return plain(asdict(result) if is_dataclass(result) else result)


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


def _edit(handler, slug, call):
    answer = op_answer(handler, slug, call)
    assert not answer.startswith("REFUSED "), (slug, call, answer)
