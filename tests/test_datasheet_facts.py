"""Datasheet work reported for parts used by a design."""


def _board_with(handler, lcsc: str = "C5446") -> None:
    handler.put(
        id="b1",
        args={
            "components": [
                {
                    "refdes": "U1",
                    "label": "ldo",
                    "footprint": "SOT-23-5",
                    "part": lcsc,
                    "x": 10.0,
                    "y": 10.0,
                    "pins": [{"name": "1"}, {"name": "3"}],
                }
            ]
        },
    )


def test_put_lists_a_part_needing_a_sheet_and_facts(handler, import_edit, seed_parts):
    seed_parts([{"lcsc": "C5446", "package": "SOT-23-5"}])
    _board_with(handler)
    assert import_edit("b1").missing_datasheets() == ["C5446"]


def test_work_omits_parts_with_a_sheet_and_facts(
    handler, records, seed_parts, import_edit
):
    seed_parts([{"lcsc": "C5446", "package": "SOT-23-5"}])
    pid = records.ensure_part_ref("C5446")
    ds = records.insert_ref(
        kind="datasheet", slug="acme-ldo33", title="ACME-LDO33 datasheet"
    )
    records.add_link(src_ref_id=ds.id, dst_ref_id=pid, relation="datasheet-of")
    records.update_ref(
        pid, meta_patch={"datasheet_facts": {"extracted_at": "2020-01-01T00:00:00Z"}}
    )
    _board_with(handler)
    assert import_edit("b1").missing_datasheets() == []
