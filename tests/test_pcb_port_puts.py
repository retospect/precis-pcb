"""Compare authoring operations on the document host with their frozen answers."""

import json
import re
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mcp_dispatch_store import Delete, Write, canonical_json

from precis.batch_door import BATCH_KEYS
from precis_pcb.design_reader import RecordsRequired
from tests.host_fixtures import recording_host as _host
from tests.host_memory import MemoryHost
from tests.port_data import recording
from tests.port_puts import (
    PUT_DIFFERS,
    PUT_LIVE_ONLY,
    PUT_OPEN,
    PUTS,
    _staged_answer,
    put_answer,
)
from tests.port_reads import documents_host
from tests.test_pcb_datasheet_pull import _catalog_row
from tests.test_pcb_port_reads import _handler
from tests.test_pcb_port_writes import _contents, _documents


def test_authoring_coverage():
    words = {word for case in PUTS for word in case.covers}
    assert (
        BATCH_KEYS
        | {
            "new",
            "small",
            "realistic",
            "catalog",
            "pins",
            "outline",
            "planes",
            "stackup",
            "again",
            "second",
            "copper",
            "routed",
            "pose",
            "title",
            "tags",
            "untags",
            "regenerate",
            "script",
            "run",
            "batch_ref",
            "autoplace",
            "jobs",
            "refused",
            "missing-pin",
            "duplicate-refdes",
            "one-end",
            "unknown-part",
            "unknown-key",
            "blank-slug",
            "existing",
            "rollback",
            "fanout",
            "measure-bound",
            "stackup-preset",
            "phase",
            "check",
        }
        <= words
    )
    used = {
        key
        for case in PUTS
        for call in (case.calls[:-1] if case.refused else case.calls)
        for key in call.get("args", {})
    }
    assert used >= BATCH_KEYS | {"planes"}
    edits = {
        "add-part",
        "remove-part",
        "rename-part",
        "part-number",
        "change-net",
        "remove-net",
        "title",
    }
    second = [case for case in PUTS if "second" in case.covers]
    assert all(
        len(case.calls) == 2 and len(edits.intersection(case.covers)) == 1
        for case in second
    )
    assert edits == {
        edit for case in second for edit in edits.intersection(case.covers)
    }
    assert sum("copper" in case.covers for case in second) >= 2
    for case in second:
        batch = case.calls[0]["args"]
        # The EWOD generator emits ARR1 at its placed seed.
        assert batch.get("generators") or any(
            c.get("x") is not None and c.get("y") is not None
            for c in batch["components"]
        ), case.name
    assert sum(case.refused for case in PUTS) >= 12
    assert all(case.refused == ("refused" in case.covers) for case in PUTS)


def test_case_names_are_unique():
    names = [case.name for case in PUTS]
    assert len(names) == len(set(names))


def _revisions(docs):
    return {name: docs.revision(name) for name in docs.names()}


def _compare(directory, case, records=None, *, catalog_seeds=None):
    meta = json.loads((directory / "meta.json").read_bytes())
    slug = meta["slug"]
    calls = deepcopy(case.calls)
    if "run_job" in case.covers:
        calls[0]["args"]["run_job"] = meta["calls"][0]["args"]["run_job"]
    assert list(calls) == meta["calls"]
    host = _host(meta, records, catalog_seeds=catalog_seeds)
    open_calls = []
    stamps = {}
    fixed_offset = None
    back_to = None
    for i, call in enumerate(calls, 1):
        key = (case.name, i)
        folder = meta.get("before", {}).get(str(i), back_to)
        if folder:
            # Restore the recorded input of this call without replacing the
            # catalogue, the thing, or the queue from the preceding calls.
            seed = documents_host(directory, folder=folder).documents()
            prefix = slug + "/"
            docs = host.documents()
            changes = [
                Delete(n, expect=docs.revision(n))
                for n in set(docs.names(prefix)) - set(seed.names(prefix))
            ]
            for name in seed.names(prefix):
                doc = seed.read(name)
                changes.append(
                    Write(
                        name,
                        doc.json if name.endswith(".json") else doc.data,
                        expect=docs.revision(name),
                    )
                )
            docs.apply(changes)
            back_to = None
        docs = host.documents()
        handler = _handler(host, records)
        before = _revisions(docs)
        if records is None and key in PUT_LIVE_ONLY:
            with pytest.raises(
                RecordsRequired, match=r"\w+ requires the host's records store"
            ):
                put_answer(handler, slug, call)
            assert _revisions(docs) == before
            back_to = f"after/{i}"
            continue
        sha = call.get("args", {}).get("batch_ref")
        actual = (
            _staged_answer(
                handler, slug, call, meta["ref_id"], meta["staged"][sha].encode()
            )
            if sha
            else put_answer(handler, slug, call)
        )
        expected = (directory / "answers" / f"{i}.txt").read_bytes().decode()
        got = _documents(docs, slug)
        after = _contents(directory / "after" / str(i) / slug)
        if expected.startswith("REFUSED "):
            assert _revisions(docs) == before
        if after:
            assert docs.thing(slug) == meta["ref_id"]
        fields = PUT_DIFFERS.get(key, set())
        if "fixed_ids" in fields:
            copper = got["design.json"]["placement"]["fixed_copper"]
            recorded = after["design.json"]["placement"]["fixed_copper"]
            assert copper == sorted(copper, key=canonical_json)
            ids = [row["fixed_id"] for row in copper]
            assert len(ids) == len(set(ids)) and min(ids) > 0
            if fixed_offset is None:
                fixed_offset = min(row["fixed_id"] for row in recorded) - min(ids)
            for row in copper:
                row["fixed_id"] += fixed_offset
            copper.sort(key=canonical_json)
        if "new_run" in fields:
            (name,) = [n for n in got if n.startswith("checks/")]
            check = got[name]
            run, at = check["run"], check["at"]
            assert re.fullmatch(r"[a-f0-9]{32}", run)
            assert datetime.fromisoformat(at).tzinfo is not None
            stamps[run] = after[name]["run"]
            stamps[at] = after[name]["at"]
            actual = actual.replace(
                "# check — run " + run[:8], "# check — run " + stamps[run][:8], 1
            )
        if fields & {"new_run", "saved_run"}:
            for name, check in got.items():
                if name.startswith("checks/"):
                    for k in ("at", "run"):
                        check[k] = stamps[check[k]]
                    for f in check["findings"]:
                        f["first_seen_at"] = stamps[f["first_seen_at"]]
        if case.name == "018-autoplace-job" and "enqueued" in expected:
            assert "DEPRECATED" in actual
            assert json.loads(actual.split("```json\n")[1].split("\n```")[0]) == {
                "operation": "pcb_place",
                "design": slug,
                "params": meta["jobs_after"][i - 1][0]["params"],
            }
        else:
            if "Datasheet work:" in actual or re.search(
                r"^\d+ datasheet ", expected, re.M
            ):
                # The batch still needs these parts on every put, including a re-put.
                numbers = sorted(
                    {
                        c["part"]
                        for c in after["design.json"]["board"]["batch"]["components"]
                        if re.fullmatch(r"C[0-9]+", c.get("part") or "")
                    }
                )
                line = f"Datasheet work: {json.dumps(numbers)}\n"
                if numbers:
                    assert line in actual
                    actual = actual.replace(line, "")
                expected = re.sub(
                    r"^\d+ datasheet (?:pull|facts extraction)\(s\) queued\n",
                    "",
                    expected,
                    flags=re.M,
                )
            assert actual == expected
        if key in PUT_OPEN and records is None and got != after:
            # Bound the recorded difference to the generated electrode outlines.
            # Compare the rest of each pad, board, and every other document.
            comparable = deepcopy(got)
            have_pads, want_pads = (
                d["design.json"]["board"]["batch"]["footprints"][0]["pads"]
                for d in (comparable, after)
            )
            mismatches = 0
            for have, want in zip(have_pads, want_pads, strict=True):
                if have["poly"] != want["poly"]:
                    mismatches += 1
                    # The recording lacks intermediate vertices. Every recorded
                    # vertex must still occur in order, at the same coordinates.
                    points = iter(have["poly"])
                    assert all(any(p == v for p in points) for v in want["poly"])
                    have["poly"] = want["poly"]
            assert mismatches and comparable == after
            open_calls.append(f"{case.name} call {i}: {PUT_OPEN[key]}")
        else:
            assert got == after
    if open_calls:
        pytest.xfail("\n".join(open_calls))


_RECORDING = recording("puts")


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_PUTS_DIR to the recording",
)
@pytest.mark.parametrize("case", PUTS, ids=lambda c: c.name)
def test_documents_put_as_the_recording(case):
    _compare(Path(_RECORDING) / case.name, case)


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_PUTS_DIR to the recording",
)
@pytest.mark.parametrize(
    "case",
    [c for c in PUTS if any(name == c.name for name, _ in PUT_LIVE_ONLY)],
    ids=lambda c: c.name,
)
def test_recorded_puts_with_host_records(case):
    # Recreate the recorder's fresh part/job/tag inputs. This also exercises
    # every recorded enqueue and reuse without a database or a worker.
    directory = Path(_RECORDING) / case.name
    meta = json.loads((directory / "meta.json").read_bytes())
    seeds = {}
    part_ids = {}
    for row in meta["catalog"]["availability"]:
        number = row["part_lcsc"]
        if row["basic"] is not None:
            part_ids[number] = 10000 + len(part_ids)
            # Old captures lack description and package. Use the same input
            # as _catalog, independently of the expected board documents.
            seeds[number] = (
                {"description": ""}
                if number == "CREAL1"
                else _catalog_row(int(number[1:]), None)
            )
    records = Mock(
        spec=[
            "tx",
            "recent_refs",
            "recent_heartbeats",
            "part_ref_id",
            "get_ref",
            "links_for",
            "fetch_refs_by_ids",
            "add_link",
            "add_tag",
            "remove_tag",
            "tags_for",
        ]
    )
    records.tx.side_effect = lambda: nullcontext(object())
    records.recent_refs.return_value = []
    records.recent_heartbeats.return_value = []
    records.links_for.return_value = []
    records.tags_for.return_value = []
    records.fetch_refs_by_ids.return_value = {}
    records.part_ref_id.side_effect = part_ids.get
    records.get_ref.side_effect = lambda *, kind, id: SimpleNamespace(
        id=id, kind=kind, meta={}
    )
    _compare(directory, case, records, catalog_seeds=seeds)


def test_undo_second_authoring_put_and_history():
    host = MemoryHost()
    handler = _handler(host)
    handler.put(id="one", title="First", args={"components": [{"refdes": "A"}]})
    first = _documents(host.documents(), "one")
    handler.put(id="one", title="Second", args={"nets": [{"name": "GND"}]})
    assert _documents(host.documents(), "one") != first
    history = handler.get(id="one", view="history").body.splitlines()
    assert [line.split()[:2] for line in history] == [["2", "put"], ["1", "put"]]
    handler.put(id="one", args={"op": "undo"})
    assert _documents(host.documents(), "one") == first


def test_script_reput_keeps_the_design_source():
    case = next(c for c in PUTS if c.name == "014-changed-script")
    host = MemoryHost()
    handler = _handler(host)
    args = case.calls[0]["args"]
    handler.put(id="one", args=args)
    docs = host.documents()
    source = b"def build():\n    pass\n"
    doc = docs.read("one/design.json")
    docs.write_json(
        doc.name, {**doc.json, "script": source.decode()}, expect=doc.revision
    )
    trace = docs.read_json("one/design.json")["trace"]
    handler.put(id="one", args=args)
    assert docs.read_json("one/design.json")["script"].encode() == source
    assert docs.read_json("one/design.json")["trace"] == trace


def test_refused_authoring_put_keeps_every_revision():
    host = MemoryHost()
    handler = _handler(host)
    handler.put(id="one", title="First")
    before = _revisions(host.documents())
    assert put_answer(
        handler,
        "one",
        {
            "title": "Changed",
            "args": {
                "nets": [{"name": "NEW"}],
                "planes": [{"layer": "In1.Cu", "net": "MISSING"}],
            },
        },
    ).startswith("REFUSED BadInput: planes In1.Cu: no net 'MISSING'")
    assert _revisions(host.documents()) == before


@pytest.mark.parametrize("existing", [False, True])
def test_authoring_put_loses_race(monkeypatch, existing):
    host = MemoryHost()
    docs = host.documents()
    winner, loser = _handler(host), _handler(host)
    if existing:
        winner.put(id="one", title="First")
    committed = {}
    apply = docs.apply

    def race(changes):
        monkeypatch.setattr(docs, "apply", apply)
        winner.put(id="one", title="Winner", args={"nets": [{"name": "WIN"}]})
        committed.update(_revisions(docs))
        return apply(changes)

    monkeypatch.setattr(docs, "apply", race)
    assert (
        put_answer(
            loser, "one", {"title": "Lost", "args": {"nets": [{"name": "OTHER"}]}}
        )
        == "REFUSED BadInput: shown snapshot changed; reload"
    )
    assert _revisions(docs) == committed
    assert docs.read("one/design.json").json["board"]["title"] == "Winner"
