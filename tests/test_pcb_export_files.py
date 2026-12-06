"""Copying design documents and putting a saved batch back on its design."""

from __future__ import annotations

import pytest

from precis.errors import BadInput

from .test_pcb_declared_pins import _mini_design


def _every_fact_batch():
    batch = _mini_design()
    batch["footprints"][0] = {**batch["footprints"][0], "note": "from the drawing"}
    first, second = batch["components"]
    first.update(polarized=True, max_travel_mm=2.0, note="the driver", frame="f1")
    second.update(
        polarized=False,
        supply={"mode": "consign", "mpn": "MINI-8Q"},
        courtyard=[[-4.0, -1.0], [5.0, -1.0], [5.0, 1.0], [-4.0, 1.0]],
        centroid=[0.5, 0.0],
    )
    batch["roles"] = [
        {"name": "drv", "voltage_v": 300, "fanout": 4},
        {"name": "bus", "voltage_v": None, "fanout": None},
        {"name": "one", "voltage_v": 5},
    ]
    batch["net_classes"] = {"power": {"clearance_mm": 0.5}}
    batch["nets"][1] = {
        "name": "VDD",
        "class": "power",
        "current": 0.5,
        "note": "the rail",
    }
    batch["features"].append({"ftype": "room", "x": 0.0, "y": 0.0, "geom": {}})
    batch["measures"] = [
        {
            "metric": "separation",
            "goal": 10.0,
            "strength": "soft",
            "operands": [{"refdes": "U1"}, {"refdes": "U2"}],
            "reason": "keep the two apart",
        }
    ]
    return batch


def test_the_exported_batch_put_again_names_nothing_of_a_part_as_ignored(
    handler, design
) -> None:
    """A put on a part that is there keeps what the part has. The batch of
    the documents gives what the design has, so the reply names nothing as
    ignored and no row changes; a fact of a part that differs is named with
    the operation that writes it."""
    slug = "exp-again"
    handler.put(id=slug, args=_every_fact_batch())
    handler.put(
        id=slug, args={"op": "pad", "refdes": "U1", "pad": "2", "dx": 0.1, "w": 0.5}
    )
    handler.put(
        id=slug,
        args={
            "op": "pad",
            "refdes": "U1",
            "hole": "add",
            "x": 0.5,
            "y": 2.0,
            "drill": 1.0,
        },
    )
    handler.put(
        id=slug,
        args={
            "op": "move",
            "refdes": "U1",
            "label_spot": "top-right",
            "fixed_side": True,
            "group_fixed": True,
        },
    )
    handler.put(id=slug, args={"op": "plane_net", "layer": "F.Cu", "net": "GND"})
    batch = design(slug).batch()
    # A feature and a measure have no key, and a put inserts each one it is
    # given: a batch that is put again goes without them.
    del batch["features"], batch["measures"]
    before = design(slug).batch()

    reply = handler.put(id=slug, args=batch)

    assert "ignored on re-put" not in reply.body
    assert design(slug).batch() == before

    first = next(c for c in batch["components"] if c["refdes"] == "U1")
    first.update(pad_overrides={"2": {"dx": 0.3}}, label_spot="left", fixed_side=False)
    reply = handler.put(id=slug, args=batch)

    block = reply.body.split("## ignored on re-put", 1)[1]
    line = next(l for l in block.splitlines() if l.startswith("- U1:"))
    assert "pad_overrides" in line and "op='pad'" in line
    assert "label_spot" in line and "fixed_side" in line and "op='move'" in line
    assert "group_fixed" not in line
    assert design(slug).batch() == before


def test_a_put_judges_what_the_operations_would_have_judged(handler, host) -> None:
    """A batch may carry for a new part what ``op='move'`` and ``op='pad'``
    write. A put judges each by its shape and stores nothing of a batch it
    refuses."""
    for key, value, message in (
        ("fixed_side", "yes", "'fixed_side' is a boolean flag"),
        ("group_fixed", 1, "'group_fixed' is a boolean flag"),
        ("label_spot", "middle", "label_spot must be one of"),
        ("pad_overrides", [], "pad_overrides must be an object"),
        ("pad_overrides", {"2": {"dz": 1.0}}, "pad '2' has unknown keys"),
        ("pad_overrides", {"2": {"w": 0}}, "w must be a number of mm above zero"),
        ("pad_overrides", {"#silk": {"add": []}}, "entry '#silk'"),
    ):
        batch = _mini_design()
        batch["components"][0][key] = value
        with pytest.raises(BadInput, match=message):
            handler.put(id="exp-refused", args=batch)
        assert host.documents().thing("exp-refused") is None

    batch = _mini_design()
    batch["roles"] = {"drv": {"name": "other", "voltage": 300}}
    with pytest.raises(BadInput, match="its name is given as 'other' too"):
        handler.put(id="exp-refused", args=batch)
    batch["roles"] = {"drv": {"voltage": 300, "voltage_v": 5}}
    with pytest.raises(BadInput, match="two voltages"):
        handler.put(id="exp-refused", args=batch)


def test_copy_current_documents(tmp_path):
    import argparse

    from mcp_dispatch_store import DirectoryStore

    from precis_pcb.cli import pcb

    parser = argparse.ArgumentParser()
    pcb.add_parser(parser.add_subparsers())
    source = DirectoryStore(tmp_path / "source", create=True)
    target = DirectoryStore(tmp_path / "target", create=True)

    def export(*args):
        opts = parser.parse_args(
            ["pcb", "export-files", str(target.root), "--from", str(source.root), *args]
        )
        opts.func(opts)

    source.write_json("one/design.json", {"current": 1}, expect=None)
    source.write_json("one/profile.json", {"for": "1" * 64}, expect=None)
    source.write_bytes("one/runs/r/artifact.bin", b"\x00\xff", expect=None)
    source.write_json("retired/archive/ref.json", None, expect=None)
    export("one")
    assert target.names() == source.names("one/")
    for name in target.names():
        assert target.read(name) == source.read(name)
    source.write_json(
        "one/design.json", {"current": 2}, expect=source.revision("one/design.json")
    )
    with pytest.raises(SystemExit) as refused:
        export("one")
    assert refused.value.code == 3
    assert target.read("one/design.json").json == {"current": 1}
    source.delete("one/profile.json", expect=source.revision("one/profile.json"))
    target.write_bytes("one/working.txt", b"keep", expect=None)
    target.write_json("one/checks/0001.json", {}, expect=None)
    export("--force")
    assert target.read_bytes("one/working.txt") == b"keep"
    assert target.names() == sorted(source.names() + ["one/working.txt"])
    assert [target.read(n) for n in source.names()] == [
        source.read(n) for n in source.names()
    ]
