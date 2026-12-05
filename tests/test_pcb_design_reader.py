"""Every check reader over fixture documents alone; no database."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from precis_pcb import check_run, design_ops, generators
from precis_pcb.design_files import (
    content_hash,
    design_from_batch,
    load_design,
    round_trip,
    write_design,
)
from precis_pcb.design_reader import DesignReader
from precis_pcb.docstore import MemoryStore, canonical_json

from .test_pcb_declared_pins import _mini_design

AT = "2026-12-05T12:00:00+00:00"


@pytest.fixture
def reader() -> DesignReader:
    batch = copy.deepcopy(_mini_design())
    batch["components"][0]["part_lcsc"] = "C123"
    batch["components"][0]["polarized"] = False
    batch["measures"] = [
        {
            "metric": "separation",
            "goal": 20,
            "strength": "hard",
            "operands": [{"instance": "U1"}, {"instance": "U2"}],
        }
    ]
    batch["planes"] = [{"layer": "F.Cu", "net": "GND"}]
    design = design_from_batch("mini", "Mini board", batch)
    design.parts = {
        "parts": {
            "C123": {
                "description": "a part",
                "params": {"rating": "5V"},
                "basic": False,
            }
        },
        "missing": [],
    }
    design.fixed_copper = [
        {
            "ctype": "track",
            "layer": "F.Cu",
            "net": "SIG",
            "fixed": True,
            "segments": [{"shape": "line", "start": [0, 0], "end": [1, 0]}],
            "width_mm": 0.2,
        }
    ]
    design.phase = "routed"
    design.fold_lines = []
    design.board_meta = {"placement_sides": ["top"]}
    design.footprints = {
        "footprints": {
            "C123": {
                "pads": [
                    {"number": "1", "shape": "rect", "x": 0, "y": 0, "w": 1, "h": 1}
                ],
                "pin_map": {},
                "courtyard": None,
                "centroid": None,
                "holes": [],
                "graphics": [],
            }
        }
    }
    design.routes = {
        "for": design.revision(),
        "routes": {"SIG": {"status": "realized", "note": "done"}},
        "copper": [
            {
                "ctype": "via",
                "net": "SIG",
                "x": 0,
                "y": 0,
                "drill_mm": 0.3,
                "diameter_mm": 0.6,
            }
        ],
        "planes": [{"layer": "B.Cu", "net": "VDD"}],
    }
    design.snapshots = [
        {"content_hash": "old", "pins": []},
        {
            "content_hash": "new",
            "pins": [],
            "prior": [],
            "meta": {"why": "test"},
            "at": AT,
        },
    ]
    return DesignReader(round_trip(design), at=AT)


def test_graph_and_reference(reader: DesignReader) -> None:
    graph = reader.pcb_graph(1)
    assert graph["board"]["board_id"] == 1 and graph["board"]["name"] == "main"
    assert graph["board"]["fold_lines"] == []
    assert graph["board"]["meta"]["phase"] == "routed"
    assert graph["board"]["meta"]["placement_sides"] == ["top"]
    assert graph["route_status"] == {"realized": 1, "unrouted": 2}
    first, second = graph["instances"]
    assert first["part_description"] == "a part"
    assert first["part_params"] == {"rating": "5V"} and first["extended_part"] is True
    assert second["part_description"] is None and second["extended_part"] is False
    assert "part_params" not in second
    ref = reader.get_ref(kind="pcb", id=1)
    assert (ref.id, ref.slug, ref.title, ref.meta) == (1, "mini", "Mini board", {})
    assert reader.get_ref(kind="pcb", id="mini").id == 1
    assert reader.get_ref(kind="pcb", id="other") is None
    assert reader.recent_refs(["job"], parent_id=1, limit=50) == []
    assert reader.pcb_board_ref_id(1) == 1
    # An authored design without parts.json has explicit unknown defaults.
    reader.design.parts = None
    first = reader.pcb_graph(1)["instances"][0]
    assert first["part_description"] is None and first["extended_part"] is False
    assert "part_params" not in first


def test_features_measures_and_footprints(reader: DesignReader) -> None:
    features = reader.pcb_features_list(1)
    assert features[0] == {
        "feature_id": 1,
        "ftype": "outline",
        "x": None,
        "y": None,
        "rot": 0.0,
        "layer": None,
        "fixed": None,
        "geom": reader.design.board["features"][0]["geom"],
        "note": None,
    }
    assert reader.pcb_measures_list(1) == [
        {
            "measure_id": 1,
            "metric": "separation",
            "goal": 20,
            "direction": None,
            "strength": "hard",
            "weight": None,
            "operands": [{"instance": "U1"}, {"instance": "U2"}],
            "reason": None,
            "meta": {},
        }
    ]
    local = reader.pcb_local_footprints_for(1)
    assert set(local["MINI8"]) == {
        "pads",
        "pin_map",
        "courtyard",
        "centroid",
        "holes",
        "graphics",
    }
    assert len(local["MINI8"]["pads"]) == 8
    assert local["MINI8"]["pin_map"]["1"]["name"] == "SIG"
    assert reader.pcb_footprints_for(1) == reader.design.footprints["footprints"]
    assert reader.pcb_generators_for(1) == {}
    assert reader.pcb_netlist_snapshot_latest(1) == {
        "snapshot_id": 2,
        "content_hash": "new",
        "pins": [],
        "prior": [],
        "meta": {"why": "test"},
        "created_at": AT,
    }
    reader.design.snapshots = []
    reader.design.footprints = None
    assert reader.pcb_netlist_snapshot_latest(1) is None
    assert reader.pcb_footprints_for(1) == {}


def test_current_and_stale_routing(reader: DesignReader) -> None:
    assert reader.pcb_fixed_copper_list(1) == reader.design.fixed_copper
    assert (
        reader.pcb_copper_list(1)
        == reader.design.routes["copper"] + reader.design.fixed_copper
    )
    assert reader.pcb_route_status(1) == [
        {
            "name": "GND",
            "net_class": None,
            "domain": "electrical",
            "status": "unrouted",
            "note": None,
        },
        {
            "name": "SIG",
            "net_class": None,
            "domain": "electrical",
            "status": "realized",
            "note": "done",
        },
        {
            "name": "VDD",
            "net_class": None,
            "domain": "electrical",
            "status": "unrouted",
            "note": None,
        },
    ]
    assert reader.pcb_planes_list(1) == [
        {
            "layer": "B.Cu",
            "net": "VDD",
            "source": "derived",
            "region": None,
            "region_hint": None,
            "priority": 0,
        },
        {
            "layer": "F.Cu",
            "net": "GND",
            "source": "authored",
            "region": None,
            "region_hint": None,
            "priority": 0,
        },
    ]
    reader.design.poses["U1"]["x"] += 1
    assert reader.pcb_copper_list(1) == reader.design.fixed_copper
    assert {r["status"] for r in reader.pcb_route_status(1)} == {"unrouted"}
    assert [r["source"] for r in reader.pcb_planes_list(1)] == ["authored"]
    reader.design.routes = None
    assert reader.pcb_copper_list(1) == reader.design.fixed_copper


@pytest.mark.parametrize("scope", ["netlist", "placed", "full"])
def test_recording_and_freshness(reader: DesignReader, scope: str) -> None:
    assert reader.pcb_drc_previous_run(1) == (None, [])
    assert reader.pcb_drc_run_freshness(1, None) is None
    assert reader.pcb_drc_run_freshness(1, "missing")["stale"] is True
    findings = [{"rule": "test", "severity": "warn", "detail": "example"}]
    revision = reader.design.revision()
    reader.pcb_write_drc_findings(
        1, "first", findings, phase="netlist", pads_only=True, scope=scope
    )
    findings.clear()
    assert reader.design.revision() == revision
    assert reader.pcb_drc_previous_run(1, phase="netlist")[0] == "first"
    assert reader.pcb_drc_previous_run(1, phase="placed") == (None, [])
    assert reader.pcb_drc_run_freshness(1, "first") == {
        "stale": False,
        "recorded_revision": revision,
        "current_revision": revision,
        "recorded_at": AT,
        "pads_only": True,
        "scope": scope,
    }
    assert reader.design.stale() == []
    reader.design.routes["copper"] = []
    assert reader.pcb_drc_run_freshness(1, "first")["stale"] is True
    assert reader.design.stale() == ["checks/first"]
    reader.design.routes = None
    reader.pcb_write_drc_findings(1, "second", [], phase="placed", scope="placed")
    assert reader.design.checks[-1]["routes"] is None
    assert reader.pcb_drc_previous_run(1) == ("second", [])
    assert reader.pcb_drc_previous_run(1, phase="netlist")[0] == "first"
    reader.design.routes = {"for": revision, "routes": {}, "copper": [], "planes": []}
    assert reader.pcb_drc_run_freshness(1, "second")["stale"] is True
    # Stored checks, including a clean run, survive the document round trip.
    assert len(round_trip(reader.design).checks) == 2


def test_legacy_baseline(reader: DesignReader) -> None:
    reader.pcb_write_drc_findings(1, "legacy", [])
    assert reader.pcb_drc_previous_run(1, phase="placed") == ("legacy", [])
    reader.pcb_write_drc_findings(1, "keyed", [], phase="routed")
    assert reader.pcb_drc_previous_run(1, phase="placed") == (None, [])


def test_stored_generator_output_is_used_even_behind_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recipe = {"name": "ARR1", "generator": "ewod_pad_array", "params": {"grid": [3, 3]}}
    expansion = generators.expand(recipe["generator"], recipe["name"], recipe["params"])
    batch = {
        key: copy.deepcopy(getattr(expansion, key))
        for key in ("components", "nets", "connections", "footprints")
    }
    batch["generators"] = [recipe]
    design = design_from_batch("gen", "Generator", batch)
    design.generated = {
        "ARR1": {
            "version": expansion.version - 1,
            "refdes": expansion.refdes,
            "ledger": expansion.ledger,
            "features": [
                {"ftype": "room", "note": "generator:ARR1", "geom": {"stored": True}}
            ],
            "measures": [],
        }
    }
    reader = DesignReader(round_trip(design))

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("a stored generator must not be expanded")

    monkeypatch.setattr(generators, "expand", forbidden)
    assert reader.pcb_generators_for(1)["ARR1"]["version"] == expansion.version - 1
    assert reader.pcb_features_list(1)[0]["geom"] == {"stored": True}
    assert reader.pcb_measures_list(1) == []
    assert reader.pcb_graph(1)["instances"]
    assert reader.pcb_local_footprints_for(1)
    assert reader.pcb_route_status(1)


def test_unstored_generator_is_expanded() -> None:
    design = design_from_batch(
        "gen",
        "Generator",
        {
            "components": [],
            "nets": [],
            "connections": [],
            "generators": [
                {
                    "name": "ARR1",
                    "generator": "ewod_pad_array",
                    "params": {"grid": [3, 3]},
                }
            ],
        },
    )
    reader = DesignReader(design)
    assert (
        reader.pcb_generators_for(1)["ARR1"]["version"]
        == generators.VERSIONS["ewod_pad_array"]
    )
    assert reader.pcb_features_list(1) and reader.pcb_measures_list(1)
    assert reader.pcb_local_footprints_for(1)


@pytest.mark.parametrize(
    "method",
    [
        "pcb_graph",
        "pcb_features_list",
        "pcb_measures_list",
        "pcb_generators_for",
        "pcb_local_footprints_for",
        "pcb_footprints_for",
        "pcb_netlist_snapshot_latest",
        "pcb_planes_list",
        "pcb_copper_list",
        "pcb_route_status",
        "pcb_fixed_copper_list",
        "pcb_drc_previous_run",
        "pcb_board_ref_id",
    ],
)
def test_other_ids_are_rejected(reader: DesignReader, method: str) -> None:
    with pytest.raises(KeyError):
        getattr(reader, method)(2)


def test_other_ids_on_the_remaining_methods(reader: DesignReader) -> None:
    for call in (
        lambda: reader.pcb_drc_run_freshness(2, None),
        lambda: reader.pcb_write_drc_findings(2, "x", []),
        lambda: reader.get_ref(kind="pcb", id=2),
        lambda: reader.recent_refs(["job"], parent_id=2),
    ):
        with pytest.raises(KeyError):
            call()


@pytest.mark.parametrize("phase", ["netlist", "placed", "routed"])
def test_check_run_and_production_caller(phase: str) -> None:
    design = design_from_batch("mini", "Mini", _mini_design())
    reader = DesignReader(design, at=AT)
    expected = check_run.run(reader, 1, reader.pcb_graph(1), eval_phase=phase, erc=True)
    assert expected is not None and expected.findings
    assert design.checks == [], "read-only checks do not record"
    documents = MemoryStore()
    write_design(documents, design, expect=None)
    design_ops.run(documents, "mini", {"op": "check", "phase": phase}, at=AT)
    back = load_design(documents, "mini")
    assert canonical_json(back.checks[0]["findings"]) == canonical_json(
        [
            {**f.to_row(), "waived_by": None, "first_seen_at": AT}
            for f in expected.findings
        ]
    )
    assert back.checks[0]["scope"] == (
        phase if phase in ("netlist", "placed") else "full"
    )
    assert back.checks[0]["routes"] is None
    assert back.stale() == []
    assert back.checks[0]["at"] == AT
    assert reader.design.revision() == back.revision()
    assert content_hash(back.board_document()) == content_hash(design.board_document())


def test_a_feature_number_written_by_hand_names_no_feature() -> None:
    """``feature_id`` is the number a database gave a feature. The export
    writes the point instead; one written by hand must not be taken for the
    number this reader gives its features, so it resolves to nothing, as an
    unknown number does in the database."""
    batch = copy.deepcopy(_mini_design())
    batch["features"].insert(0, {"ftype": "fiducial", "x": 30.0, "y": 30.0})
    batch["measures"] = [
        {
            "metric": "align",
            "goal": 0.05,
            "strength": "hard",
            "operands": [{"instance": "U1"}, {"feature_id": 1}],
        }
    ]
    reader = DesignReader(round_trip(design_from_batch("bound", "Bound", batch)))
    assert reader.pcb_features_list(1)[0]["feature_id"] == 1
    assert reader.pcb_measures_list(1)[0]["operands"] == [
        {"instance": "U1"},
        {"feature_id": None},
    ]
    ran = check_run.run(reader, 1, reader.pcb_graph(1), eval_phase="placed", erc=True)
    assert ran is not None
    assert [f for f in ran.findings if f.rule == "measure"] == []
    # The same measure with the point is judged, and fails: U1 is not there.
    reader.design.board["measures"][0]["operands"][1] = {"point": [30.0, 30.0]}
    ran = check_run.run(reader, 1, reader.pcb_graph(1), eval_phase="placed", erc=True)
    assert ran is not None
    assert [f.severity for f in ran.findings if f.rule == "measure"] == ["error"]


def test_a_measure_in_the_old_spelling_reads_in_todays() -> None:
    """A row from before a put converted the builder's measures: the reader
    gives it as the kernel on files reads it, and a gauge stays a gauge."""
    batch = copy.deepcopy(_mini_design())
    batch["measures"] = [
        {"metric": "near", "strength": "gauge", "operands": ["U1", "U2"], "meta": {}}
    ]
    reader = DesignReader(round_trip(design_from_batch("old", "Old", batch)))
    (measure,) = reader.pcb_measures_list(1)
    assert (measure["metric"], measure["strength"]) == ("proximity", "gauge")
    assert measure["operands"] == [{"instance": "U1"}, {"instance": "U2"}]


@pytest.mark.parametrize(
    "basic,params,extended", [(True, {}, False), (False, None, True), (None, {}, False)]
)
def test_catalogue_defaults(
    reader: DesignReader,
    basic: bool | None,
    params: dict[str, Any] | None,
    extended: bool,
) -> None:
    reader.design.parts["parts"]["C123"].update(
        basic=basic, params=params, description=None
    )
    instance = reader.pcb_graph(1)["instances"][0]
    assert instance["part_description"] is None
    assert instance["extended_part"] is extended
    assert "part_params" not in instance


def test_recorded_findings_keep_the_earliest_seen_time(reader: DesignReader) -> None:
    finding = {
        "rule": "test",
        "severity": "warn",
        "finding_key": "key",
        "detail": "same",
    }
    reader.pcb_write_drc_findings(1, "first", [finding])
    reader.at = "2026-12-06T12:00:00+00:00"
    reader.pcb_write_drc_findings(1, "second", [finding])
    _, rows = reader.pcb_drc_previous_run(1)
    assert rows == [
        {
            **finding,
            "objects": [],
            "waived_by": None,
            "margin_mm": None,
            "location": None,
            "first_seen_at": AT,
        }
    ]


def test_footprint_document_defaults_and_empty_fold_lines() -> None:
    design = design_from_batch("mini", "Mini", _mini_design())
    design.footprints = {"footprints": {"C123": {"pads": []}}}
    reader = DesignReader(design)
    assert reader.pcb_graph(1)["board"]["fold_lines"] == []
    assert reader.pcb_footprints_for(1) == {
        "C123": {
            "pads": [],
            "pin_map": None,
            "courtyard": None,
            "centroid": None,
            "holes": [],
            "graphics": [],
        }
    }
