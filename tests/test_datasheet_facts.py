"""Enqueue datasheet extraction for the parts used by a design."""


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


def test_put_enqueues_facts_next_to_pull(handler, host, import_edit, seed_parts):
    seed_parts([{"lcsc": "C5446", "package": "SOT-23-5"}])
    _board_with(handler)
    (job,) = [j for j in host.jobs.queued if j["job_type"] == "datasheet_facts"]
    assert (
        job["parent_id"] == host.documents().thing("b1")
        and job["params"]["lcsc"] == "C5446"
    )
    assert import_edit("b1").queue_datasheets(force=False)[1] == 0


def test_enqueue_facts_skips_extracted(handler, host, records, seed_parts, import_edit):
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
    assert import_edit("b1").queue_datasheets(force=False)[1] == 0
    assert not any(j["job_type"] == "datasheet_facts" for j in host.jobs.queued)
