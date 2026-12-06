"""Record database answers and exports for create-or-extend batch authoring."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import pytest
from psycopg.rows import dict_row

from precis.dispatch import Hub
from precis.store import Store
from precis_geom import trace
from precis_geom.pcb import write_manifest
from precis_pcb.docstore import DirectoryStore
from precis_pcb.export_files import _plain, export_design
from precis_pcb.handler import PcbHandler
from precis_pcb.workspace import read_run, run_batch
from tests.port_writes import write_answer
from tests.test_pcb_batch_door import _BATCH, _bytes, _sha, _stage
from tests.test_pcb_datasheet_pull import _catalog_row, _design
from tests.test_pcb_declared_pins import _mini_design
from tests.test_pcb_ewod_capability_map import _array_args
from tests.test_pcb_explicit_pad_retention import _args as conflicting_pads
from tests.test_pcb_explicit_pad_retention import _forbid_post_commit
from tests.test_pcb_export_files import _track
from tests.test_pcb_footprint_cache import _ROW, _batch
from tests.test_pcb_frames_view import _E2E_SCRIPT
from tests.test_pcb_handler import _CROSSED, _client_state_design, _sns_board_args
from tests.test_pcb_second_reference_design import FIXTURE as MOTOR_BOARD
from tests.workspaces._script import load_script


@dataclass(frozen=True)
class PutCase:
    name: str
    covers: tuple[str, ...]
    calls: tuple[dict[str, Any], ...]
    refused: bool = False


def _put(batch, **kwargs):
    return {"args": batch, **kwargs}


def _refusal(name, word, args):
    return PutCase(name, ("refused", word), (_put(args),), refused=True)


def _script_files(source):
    # The frames-view board, packaged as in test_pcb_workspace_import.
    with TemporaryDirectory() as work:
        root = Path(work)
        module = load_script(root, source)
        with trace.run(work_root=root):
            write_manifest(module.build(), root)
        files = read_run(root)
    # These are fixture inputs. Keep their clocks stable across collections
    # so a replay can compare the calls themselves byte for byte.
    doc = json.loads(files["trace.json"])
    for frame in doc["frames"]:
        frame["dur_ms"] = 0.0
    for key in ("started_utc", "finished_utc"):
        doc["run"][key] = "2000-01-01T00:00:00Z"
    files["trace.json"] = json.dumps(doc, sort_keys=True)
    return files


_RUN = _script_files(_E2E_SCRIPT)
_CHANGED = _script_files(_E2E_SCRIPT.replace('name="VCC"', 'name="VDD"'))
_GOOD_FILE = _bytes(_BATCH)
_BAD_FILE = _bytes({**_BATCH, "tags": ["x"]})
_STAGED = {_sha(data): data for data in (_GOOD_FILE, _BAD_FILE)}

# Variants of test_pcb_handler's placed four-part crossing. Omission is
# the author's requested removal. In the rename the new E site is vacant.
_REMOVED = {
    **_CROSSED,
    "components": _CROSSED["components"][:-1],
    "connections": _CROSSED["connections"][:-1],
}
_RENAMED = {
    **_REMOVED,
    "components": [
        *_REMOVED["components"],
        {**_CROSSED["components"][-1], "refdes": "E", "x": 6.0},
    ],
    "connections": [
        *_REMOVED["connections"],
        {**_CROSSED["connections"][-1], "refdes": "E"},
    ],
}
_NO_N2 = {
    **_CROSSED,
    "nets": _CROSSED["nets"][:1],
    "connections": [k for k in _CROSSED["connections"] if k["net"] != "N2"],
}
# The capability-map generator places ARR1 and authors real tracks and vias.
_ARRAY = _array_args(grid=[3, 3])
_RESERVED = _array_args(grid=[3, 3], reserve=["P1_1:N"])
_RESISTORS = _design("C25900", "C1525", "C25900")
_MINI = _mini_design()
# test_pcb_batch_door's near measure and outline exercise append vs retire
# on repeat. test_pcb_stackup_op's 2l preset fills both faces from GND.
_SECTIONS = {
    **_MINI,
    "nets": [{"name": "SIG", "class": "sig"}, *_MINI["nets"][1:]],
    "net_classes": {"sig": {"clearance_mm": 0.3}},
    "profile": "prototype",
    "planes": [{"net": "GND", "layer": "In1.Cu", "priority": 7}],
}
# An uncatalogued number is legal (test_pcb_footprint_cache's miss).
_CACHE = _batch()
_CACHE["components"][1]["part"] = "C999999"
# Missing supply pin from test_roles_and_supplies_validation.
_BAD_SUPPLIER = {
    "refdes": "U1",
    "pins": [{"name": "A"}],
    "supplies": {"role": "r", "blocks": [["Z"]]},
}
# Contradictory declarations split across two mentions of one refdes,
# as in test_pcb_explicit_pad_retention.
_CONFLICT = conflicting_pads()
_PIN_PAIR = _CONFLICT["components"][0]
_CLIENTS = _client_state_design(with_unmatched=True)


PUTS = [
    PutCase(
        "001-mini-planes",
        (
            "new",
            "small",
            "components",
            "nets",
            "connections",
            "pins",
            "footprints",
            "features",
            "outline",
            "planes",
            "net_classes",
            "profile",
        ),
        (_put(_SECTIONS),),
    ),
    # The 21-part motor/power reference board from its end-to-end place test.
    PutCase(
        "002-motor-power",
        ("new", "realistic"),
        (_put(json.loads(MOTOR_BOARD.read_bytes())),),
    ),
    PutCase(
        "003-repeat-measure-and-outline",
        ("again", "measures", "outline"),
        (_put(_BATCH), _put(_BATCH)),
    ),
    PutCase(
        "004-stackup-and-roles",
        ("meta", "stackup", "roles", "one-end"),
        (
            _put(
                {
                    **_CLIENTS,
                    "nets": [*_CLIENTS["nets"], {"name": "GND"}],
                    "meta": {"stackup_preset": "2l"},
                }
            ),
        ),
    ),
    PutCase(
        "005-catalog-cache-and-miss",
        ("catalog", "unknown-part", "jobs"),
        (_put(_CACHE),),
    ),
    # Seven independent second batches. The edits mirror the incremental
    # part, pin rewire and ignored-field tests in test_pcb_handler.
    PutCase(
        "006-second-adds-part",
        ("second", "add-part", "copper", "generators"),
        (
            _put(_ARRAY),
            _put(
                {
                    "components": [
                        {"refdes": "R2", "label": "10k 0402", "pins": [{"name": "1"}]}
                    ]
                }
            ),
        ),
    ),
    PutCase(
        "007-second-removes-a-part",
        ("second", "remove-part"),
        (_put(_CROSSED), _put(_REMOVED)),
    ),
    PutCase(
        "008-second-renames-part",
        ("second", "rename-part"),
        (_put(_CROSSED), _put(_RENAMED)),
    ),
    PutCase(
        "009-second-changes-part-number",
        ("second", "part-number", "jobs"),
        (_put(_design("C5446", None)), _put(_design("C1234", None))),
    ),
    PutCase(
        "010-second-changes-net",
        ("second", "change-net", "copper", "routed"),
        (
            _put(_CROSSED),
            _put(
                {
                    "nets": [{"name": "N1", "class": "wide", "width_mm": 0.3}],
                    "net_classes": {"wide": {"clearance_mm": 0.8}},
                    "connections": [{"net": "N2", "refdes": "A", "pin": "1"}],
                }
            ),
        ),
    ),
    PutCase(
        "011-second-removes-net",
        ("second", "remove-net", "copper", "routed"),
        (_put(_CROSSED), _put(_NO_N2)),
    ),
    PutCase(
        "012-second-changes-title",
        ("second", "title", "copper"),
        (_put(_ARRAY, title="Array"), {"title": "Electrode array"}),
    ),
    # test_pcb_generator_reput and test_pcb_ewod_capability_map.
    PutCase(
        "013-generator-reapply",
        ("generators", "regenerate"),
        (
            _put(_ARRAY),
            _put(_ARRAY),
            _put(_RESERVED),
            _put({"generators": [{**_RESERVED["generators"][0], "regenerate": True}]}),
        ),
    ),
    # test_pcb_workspace_import: identical run then changed construction.
    PutCase(
        "014-changed-script",
        ("script", "run", "again", "refused"),
        (_put({"run": _RUN}), _put({"run": _RUN}), _put({"run": _CHANGED})),
        refused=True,
    ),
    # As in test_pcb_frames_view and test_pcb_workspace_import. The recorder
    # substitutes the actual number of this case's producing job.
    PutCase(
        "015-job-bound-trace",
        ("script", "trace", "run_job"),
        (_put({**run_batch(_RUN), "run_job": 7}),),
    ),
    # test_pcb_batch_door stages the bytes under the newly made board's id.
    PutCase(
        "016-staged-batch",
        ("batch_ref",),
        ({"title": "Staged"}, _put({"batch_ref": _sha(_GOOD_FILE)})),
    ),
    # test_pcb_datasheet_pull and test_pcb_handler's deprecated place alias.
    PutCase(
        "017-repeat-datasheet-jobs",
        ("again", "jobs", "datasheets"),
        (_put(_RESISTORS), _put(_RESISTORS)),
    ),
    PutCase(
        "018-autoplace-job",
        ("autoplace", "jobs"),
        (_put(_CROSSED), _put({"autoplace": {"iters": 2000, "seed": 1}})),
    ),
    # Standing phase/check from port_writes, followed by a batch edit.
    PutCase(
        "019-change-checked-board",
        ("phase", "check", "tags", "untags"),
        (
            _put(_MINI, tags=["prototype"]),
            _put({"op": "phase", "phase": "placed"}),
            _put({"op": "check"}),
            _put({"nets": [{"name": "SIG", "width_mm": 0.4}]}, untags=["prototype"]),
        ),
    ),
    # test_reput_applies_a_changed_polarized_flag and the ignored pose,
    # duplicate mention and ad-hoc connected pin cases in test_pcb_handler.
    PutCase(
        "020-reused-part-and-new-pin",
        ("again-refdes", "mint-pin", "polarized", "pose"),
        (
            _put(_CROSSED),
            _put(
                {
                    "components": [
                        {"refdes": "A", "x": 5, "polarized": False},
                        {"refdes": "A"},
                    ],
                    "connections": [{"net": "N1", "refdes": "A", "pin": "RST"}],
                }
            ),
        ),
    ),
    # Unlike a direct dict call, the staged batch checks its key allowlist.
    PutCase(
        "021-unknown-batch-key",
        ("refused", "unknown-key"),
        ({"title": "Staged"}, _put({"batch_ref": _sha(_BAD_FILE)})),
        refused=True,
    ),
    # test_pcb_handler.test_put_requires_id, test_roles_and_supplies_validation
    # and test_pcb_explicit_pad_retention's cross-declaration pad conflict.
    _refusal("022-blank-slug", "blank-slug", _CROSSED),
    _refusal(
        "023-undeclared-supply-pin", "missing-pin", {"components": [_BAD_SUPPLIER]}
    ),
    _refusal(
        "024-duplicate-refdes-pad-conflict",
        "duplicate-refdes",
        {
            **_CONFLICT,
            "components": [{**_PIN_PAIR, "pins": [p]} for p in _PIN_PAIR["pins"]],
        },
    ),
    # The corresponding handler, local-footprint, measure, profile, stackup,
    # plane and batch validation tests. Some errors occur late in the write.
    _refusal(
        "025-net-domain",
        "domain",
        {"nets": [{"name": "COOLANT_IN", "domain": "fluidic"}]},
    ),
    _refusal(
        "026-unknown-endpoint",
        "endpoint",
        {"connections": [{"net": "N1", "refdes": "MISSING", "pin": "1"}]},
    ),
    _refusal(
        "027-missing-local-footprint",
        "missing-footprint",
        {"components": [{"refdes": "E1", "footprint": "taz_comb_s1_c"}]},
    ),
    _refusal(
        "028-bad-measure-bound",
        "measure-bound",
        {"measures": [{**_BATCH["measures"][0], "goal": 3.0}]},
    ),
    _refusal("029-bad-role-fanout", "fanout", {"roles": [{"name": "r", "fanout": 0}]}),
    _refusal(
        "030-bad-plane",
        "plane-net",
        {**_MINI, "planes": [{"net": "NOPE", "layer": "In1.Cu"}]},
    ),
    _refusal("031-bad-stackup", "stackup-preset", {"meta": {"stackup_preset": "6l"}}),
    _refusal(
        "032-bad-net-class",
        "class-name",
        {**_CROSSED, "net_classes": {" ": {"clearance_mm": 0.2}}},
    ),
    _refusal("033-bad-profile", "profile-name", {"profile": "unknown"}),
    _refusal("034-body-on-hole", "judged", _sns_board_args(12.0)),
    # A run can create a board or revisit its own digest. An existing
    # inline design has no such digest (test_pcb_workspace_import).
    PutCase(
        "035-run-on-inline-board",
        ("refused", "existing"),
        (_put(_CROSSED), _put({"run": _RUN})),
        refused=True,
    ),
    # test_pcb_put_planes: the net and title written earlier in the
    # transaction roll back when the plane cannot resolve its net.
    PutCase(
        "036-second-put-rolls-back",
        ("refused", "rollback"),
        (
            _put(_MINI, title="Original"),
            _put(
                {
                    "nets": [{"name": "NEW"}],
                    "planes": [{"net": "NOPE", "layer": "In1.Cu"}],
                },
                title="Changed",
            ),
        ),
        refused=True,
    ),
]


def put_answer(handler: PcbHandler, slug: str, call: dict[str, Any]) -> str:
    # pcb_apply canonicalises input component dictionaries in place.
    return write_answer(handler, slug, deepcopy(call))


def _catalog(store, case=None, *, parts=None):
    # The three catalogue cases use disjoint numbers: a datasheet job is
    # idempotent on its number across boards, not just within a design.
    if parts is None:
        parts = sorted(
            {
                number
                for call in case.calls
                for component in call.get("args", {}).get("components", [])
                if (number := component.get("part_lcsc") or component.get("part"))
            }
        )
        if "unknown-part" in case.covers:
            store.parts_import([{"lcsc": "CREAL1", "stock": 5}])
            store.part_footprint_put("CREAL1", _ROW)
        elif parts:
            store.parts_import([_catalog_row(int(part[1:]), None) for part in parts])
    if not parts:
        return {"footprints": {}, "availability": []}

    # Same columns as pcb_bom_availability, driven by every input number
    # before a BOM exists. The board-specific columns have no bindings yet.
    with store.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        availability = cur.execute(
            """SELECT wanted.part_lcsc, p.mfr_part, p.basic, p.stock, p.price,
                      p.description, p.package, p.height_mm,
                      p.params, p.refreshed_at, coalesce(a.discontinued, false) AS discontinued,
                      a.ewma_stock, a.restock_count
               FROM unnest(%s::text[]) AS wanted(part_lcsc)
               LEFT JOIN parts p ON p.lcsc = wanted.part_lcsc
               LEFT JOIN part_availability a ON a.lcsc = wanted.part_lcsc
               ORDER BY wanted.part_lcsc""",
            (parts,),
        ).fetchall()
    return {
        "footprints": {n: store.part_footprint_get(n) for n in parts},
        "availability": [
            dict(row, component_id=None, label=None, refdes=[], qty=0, supply=None)
            for row in availability
        ],
    }


def _jobs(store, ref_id):
    # The fields the datasheet and autoplace enqueue tests inspect, scoped
    # to this design. A second call exposes both reuse and new enqueues.
    with store.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """SELECT ref_id, parent_id, meta->>'job_type' AS job_type,
                      meta->>'idem_key' AS idem_key, meta->'params' AS params
               FROM refs WHERE kind = 'job' AND parent_id = %s ORDER BY ref_id""",
            (ref_id,),
        ).fetchall()


def _seed_routes(store, ref_id):
    # test_pcb_export_files' stored router output, one track per net.
    # The 0.4 mm edge-to-edge gap is legal until case 010 raises N1's
    # clearance to 0.8 mm, as in test_pcb_handler's judged rip fixture.
    board_id = store.pcb_ensure_board(ref_id)
    nets = store.pcb_net_ids(ref_id)
    store.pcb_routes_write(
        ref_id, board_id, {net: {"status": "realized"} for net in ("N1", "N2")}
    )
    store.pcb_copper_replace(
        board_id, [_track(nets["N1"], 9.0), _track(nets["N2"], 8.4)]
    )
    store.pcb_set_board_phase(ref_id, "routed")


def _staged_answer(handler, slug, call, ref_id, data):
    # The batch-door staging fixture. No link, upload, or worker.
    with TemporaryDirectory() as work:
        staging, inbox = Path(work) / "staging", Path(work) / "inbox"
        staging.mkdir()
        inbox.mkdir()
        with patch.dict(
            "os.environ",
            {"PRECIS_WATCH_INBOX": str(inbox), "PRECIS_UPLOAD_STAGING": str(staging)},
        ):
            sha = _stage(staging, ref_id, data)
            assert sha == call["args"]["batch_ref"]
            return put_answer(handler, slug, call)


def dump_puts(store: Store, out: Path) -> None:
    for case in PUTS:
        handler = PcbHandler(hub=Hub(store=store))
        slug = "" if "blank-slug" in case.covers else f"put-{case.name}"
        root = out / case.name
        answers = root / "answers"
        answers.mkdir(parents=True, exist_ok=True)
        calls = deepcopy(case.calls)
        if "run_job" in case.covers:
            job = store.insert_ref(kind="job", slug=None, title="run", meta={})
            calls[0]["args"]["run_job"] = job.id
        meta = {
            "slug": slug,
            "ref_id": None,
            "calls": calls,
            "catalog": _catalog(store, case),
        }
        ref = None
        for i, call in enumerate(calls, 1):
            if i == 2 and "routed" in case.covers:
                # after/1 is solely what the first put wrote. Preserve the
                # independently replayable input to the second call as well.
                assert ref is not None
                _seed_routes(store, ref.id)
                meta["before"] = {"2": "before/2"}
                export_design(
                    store, DirectoryStore(root / "before" / "2", create=True), slug
                )
            sha = call.get("args", {}).get("batch_ref")
            if sha is not None:
                assert ref is not None
                data = _STAGED[sha]
                meta.setdefault("staged", {})[sha] = data.decode("utf-8")
                body = _staged_answer(handler, slug, call, ref.id, data)
            elif "duplicate-refdes" in case.covers:
                with pytest.MonkeyPatch.context() as monkeypatch:
                    _forbid_post_commit(handler, monkeypatch)
                    body = put_answer(handler, slug, call)
            else:
                body = put_answer(handler, slug, call)
            (answers / f"{i}.txt").write_bytes(body.encode("utf-8"))
            assert body.startswith("REFUSED ") == (case.refused and i == len(calls)), (
                case.name,
                i,
                body,
            )
            ref = store.get_ref(kind="pcb", id=slug) if slug else None
            if ref is not None:
                meta["ref_id"] = ref.id
                export_design(
                    store, DirectoryStore(root / "after" / str(i), create=True), slug
                )
                if "jobs" in case.covers:
                    meta.setdefault("jobs_after", []).append(_jobs(store, ref.id))
        (root / "meta.json").write_text(
            json.dumps(_plain(meta), sort_keys=True, indent=1) + "\n", encoding="utf-8"
        )


_PART_RECORDS = "The board's contains links and datasheet decisions read part records."
PUT_LIVE_ONLY = {
    **dict.fromkeys(
        [
            ("005-catalog-cache-and-miss", 1),
            ("009-second-changes-part-number", 1),
            ("009-second-changes-part-number", 2),
            ("017-repeat-datasheet-jobs", 1),
            ("017-repeat-datasheet-jobs", 2),
        ],
        _PART_RECORDS,
    ),
    (
        "018-autoplace-job",
        2,
    ): "recent_refs and recent_heartbeats resolve prior placements and worker availability.",
    ("015-job-bound-trace", 1): "get_ref checks the producing job.",
    ("019-change-checked-board", 1): "add_tag writes the design's tag.",
    ("019-change-checked-board", 3): "recent_refs reads pin assignments for the check.",
    ("019-change-checked-board", 4): "remove_tag removes the design's tag.",
}
_ELECTRODE_CALLS = [
    ("006-second-adds-part", 1),
    ("006-second-adds-part", 2),
    ("012-second-changes-title", 1),
    ("012-second-changes-title", 2),
    ("013-generator-reapply", 1),
    ("013-generator-reapply", 2),
    ("013-generator-reapply", 3),
    ("013-generator-reapply", 4),
]
PUT_OPEN = dict.fromkeys(
    _ELECTRODE_CALLS,
    "Equal in the live comparison, where both paths run on one platform. Against a "
    "recording made on another platform the EWOD expansion's offset curves have "
    "intermediate vertices the recording lacks; every recorded vertex is there, in order.",
)
# Fixed copper numbers come from a database-wide sequence. The document
# comparison requires one consistent translation for the lifetime of the board.
PUT_DIFFERS = {
    **{key: {"fixed_ids"} for key in _ELECTRODE_CALLS},
    ("019-change-checked-board", 3): {"new_run"},
    ("019-change-checked-board", 4): {"saved_run"},
    ("018-autoplace-job", 2): {"job_id"},
}
