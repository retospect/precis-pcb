"""Compare web pages on the document host with their frozen answers."""

import html
import json
import re
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from tests.host_fixtures import ConversationRecordingRecords as _ConversationRecords
from tests.host_fixtures import WebRecordingRecords as _Records
from tests.host_fixtures import append_conversation_turn
from tests.host_fixtures import host_client as _client

pytest.importorskip("fastapi")

from precis.utils.llm.router import LlmRequest
from precis_pcb.design_web import PageEdit
from precis_pcb.web import pcb_design, pcb_parts, quest_board, routes
from tests.host_fixtures import recording_host as _host
from tests.port_data import recording
from tests.port_reads import DESIGNS
from tests.port_web import (
    LEFT_OUT,
    WEB,
    WEB_DIFFERS,
    WEB_LIVE_ONLY,
    WEB_OPEN,
    web_answer,
)
from tests.test_pcb_port_jobs import _clock
from tests.test_pcb_port_ops import _restore
from tests.test_pcb_port_writes import _contents, _documents


def test_web_case_names_and_inputs():
    assert len({c.name for c in WEB}) == len(WEB)
    for case in WEB:
        assert re.fullmatch(r"[0-9]{3}-[a-z0-9]+(?:-[a-z0-9]+)*", case.name)
        assert case.design is None or case.design in DESIGNS
        assert case.requests
        assert all(
            isinstance(verb, str) and isinstance(kw, dict) for verb, kw in case.setup
        )
    names = {case.name for case in WEB}
    assert len(names) == 39 and sum(len(case.requests) for case in WEB) == 53
    assert all(
        set(table) <= names and all(table.values())
        for table in (WEB_OPEN, WEB_DIFFERS, WEB_LIVE_ONLY)
    )
    assert all(reason.strip() for reason in LEFT_OUT.values())


def _hits(route, method, request):
    verb, path, _ = request
    return verb == method and route.path_regex.fullmatch(path)


def test_cases_cover_router_and_refusals():
    # Match the requests themselves too: a label on a sequence whose POST
    # never hits that endpoint would otherwise count as a successful write.
    for route in routes.make_router().routes:
        if route.path in LEFT_OUT:
            continue
        cases = [c for c in WEB if c.route == route.path]
        for method in route.methods:
            assert any(
                not c.refused and any(_hits(route, method, r) for r in c.requests)
                for c in cases
            ), (
                method,
                route.path,
                "success",
            )
            if route.path not in {"/pcb", "/pcb/new"}:
                assert any(
                    c.refused and _hits(route, method, c.requests[-1]) for c in cases
                ), (
                    method,
                    route.path,
                    "refusal",
                )

    assert {
        path.rsplit("/", 1)[1]
        for c in WEB
        if c.route == "/pcb/{slug}/view/{name}" and not c.refused
        for method, path, _ in c.requests
        if method == "GET"
    } == set(quest_board.LINKED_VIEWS)
    assert {c.route for c in WEB if not c.route.startswith("/")} == {
        "quest_board.board_panel",
        "quest_board.declares_objectives",
    }


def test_router_factory():
    first, second = routes.make_router(), routes.make_router()
    assert first is not second
    assert [(r.path, r.methods, r.name) for r in first.routes] == [
        (r.path, r.methods, r.name) for r in second.routes
    ]
    assert all(a is not b for a, b in zip(first.routes, second.routes, strict=True))
    route = first.routes.pop()
    assert second.routes[-1].name == route.name


_RECORDING = recording("web")


def _clock_inputs(patch, case, folder, meta):
    slug = meta["slug"]
    differs = WEB_DIFFERS.get(case.name, ())
    _clock(patch, "precis_pcb.design_reader", "2000-01-01T00:00:00+00:00")
    notes = folder / "before" / slug / "notes.jsonl"
    if "note_age" in differs:
        _clock(
            patch,
            "precis_web.timefmt",
            json.loads(notes.read_bytes().splitlines()[-1])["at"],
        )
    if "note_time" in differs:
        after = folder / "after" / "1" / slug / "notes.jsonl"
        times = [json.loads(row)["at"] for row in after.read_bytes().splitlines()[-2:]]
        _clock(patch, "precis_web.timefmt", times[-1])
        sequence = iter(times)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(next(sequence)).astimezone(tz)

        patch.setattr("precis_pcb.design_web.datetime", Clock)
    if "import_time" in differs:
        board = json.loads((folder / "after" / "1" / slug / "board.json").read_bytes())
        _clock(
            patch,
            "precis_pcb.ingest.pcb_epro",
            board["batch"]["meta"]["epro"]["imported_at"],
        )
    if "check_age" in differs:
        check = json.loads(
            next((folder / "before" / slug / "checks").glob("*.json")).read_bytes()
        )
        _clock(patch, "precis_pcb.handler", check["at"])


def _page_view(host, records, slug):
    page = PageEdit.open(host, records, slug)
    ref = page.get_ref(kind="pcb", id=slug)
    return pcb_design.capture_view(page, ref, conn=None)


def _browser_inputs(host, records, slug, sent, expected, models):
    """Translate only sequence-issued instance numbers and the shown-token value.
    Read identities by refdes from both views. The original HTML, poses, prompt,
    context fields and all repeated uses of each identity still compare."""
    fields = sent[2].get("data", {})
    query = sent[2].get("params", {})
    body = expected["body"]
    manifest = (
        re.search(r'id="pcb-selection-manifest">(.*?)</script>', body)
        if isinstance(body, str)
        else None
    )
    context = json.loads(fields["context"]) if fields.get("context") else None
    old_token = fields.get("shown") or query.get("shown")
    old_instances = []
    if manifest:
        description = json.loads(manifest[1])
        old_token = description["context"]["shown"]["snapshot"]
        old_instances = description["instances"]
    if context:
        old_token = context["shown"]["snapshot"]
        digest = (
            models[0]["prompt"].split("# Current design (pcb)\n")[1].split("\n", 1)[0]
        )
        old_instances = json.loads(digest)["instances"]
    if not old_token or old_token == "stale":
        return
    view = _page_view(host, records, slug)
    ids = {i["refdes"]: i["instance_id"] for i in view.instances}
    objects = (
        re.search(r'<metadata id="pcb-objects">(.*?)</metadata>', body)
        if isinstance(body, str)
        else None
    )
    net_ids = {}
    pin_ids = {}
    if objects:
        captured = json.loads(html.unescape(objects[1]))
        old_instances = [i for i in captured if i["kind"] == "instance"]
        tables = view.raw["tables"]
        nets = {n["name"]: n["net_id"] for n in tables["pcb_nets"]}
        pins = {(p["refdes"], p["name"]): p["pin_id"] for p in tables["pcb_pins"]}
        for obj in captured:
            if obj.get("net_id") is not None:
                net_ids[str(obj["net_id"])] = str(
                    nets[obj["name"] if obj["kind"] == "net" else obj["net"]]
                )
            if obj.get("pin_id") is not None:
                pin_ids[str(obj["pin_id"])] = str(pins[obj["refdes"], obj["pin_name"]])
    numbers = {str(i["instance_id"]): str(ids[i["refdes"]]) for i in old_instances}

    def translated(text):
        text = text.replace(
            quote(old_token, safe=""), quote(view.token, safe="")
        ).replace(old_token, view.token)
        for pattern, mapping in (
            (r'(instance:|pad:|data-pcb-instance="|"instance_id": )(\d+)', numbers),
            (r'(")(\d+)(?=": \{"fixed")', numbers),
            (r'(net:|"net_id": )(\d+)', net_ids),
            (r'("pin_id": )(\d+)', pin_ids),
        ):
            text = re.sub(
                pattern, lambda m, mapping=mapping: m[1] + mapping[m[2]], text
            )
        return text

    for target in (fields, query):
        for key in ("context", "shown"):
            if key in target:
                target[key] = translated(target[key])
    if isinstance(body, str):
        expected["body"] = translated(body)
    for model in models:
        model["prompt"] = translated(model["prompt"])


@pytest.mark.skipif(
    not _RECORDING or not Path(_RECORDING).is_dir(),
    reason="set PRECIS_PCB_WEB_DIR to the recording",
)
@pytest.mark.parametrize("case", WEB, ids=lambda c: c.name)
def test_documents_page_as_the_recording(case, tmp_path, monkeypatch):
    folder = Path(_RECORDING) / case.name
    meta = json.loads((folder / "meta.json").read_bytes())
    host = _host(meta, None)
    _restore(host.documents(), folder / "before")
    records = _Records()
    if case.name in WEB_LIVE_ONLY or case.name == "035-op-review":
        if case.name == "032-view-tapeout":
            # The dispatcher owns the checklist body. Exercise the real
            # wrapper and verify both sides of that insertion against HTML.
            client = _client(host, records, tmp_path)

            def checklist(verb, call, **kw):
                assert verb == "get" and call == routes._view_call(
                    meta["slug"], "tapeout"
                )
                return "CHECKLIST_BODY", False

            client.app.state.runtime.dispatch_with_status = checklist
            answer = web_answer(client, meta["slug"], meta["requests"][0])
            expected = json.loads((folder / "answers/1.json").read_bytes())
            assert (
                answer["status"] == expected["status"]
                and answer["headers"] == expected["headers"]
            )
            # linkify_toon wraps a plain line in a div and a table in
            # table markup. Both belong to the host filter.
            first, last = answer["body"].split(
                '<div class="whitespace-pre-wrap">CHECKLIST_BODY</div>'
            )
            assert expected["body"].startswith(first) and expected["body"].endswith(
                last
            )
            assert not records.forbidden
            pytest.skip(WEB_LIVE_ONLY[case.name])
        from tests.host_fixtures import job_recording_records as checklist_records

        checklists = checklist_records({"outside_before": {}})
        for name in (
            "checklist_get",
            "checklist_assignment_live",
            "checklist_items_current",
            "checklist_verdicts_latest_for_target",
        ):
            setattr(records, name, getattr(checklists, name))
        if case.route.startswith("quest_board."):
            from precis_pcb.hooks import PcbKindHooks
            from precis_pcb.web import TEMPLATES_DIR
            from precis_web.deps import templates
            from precis_web.plugins import add_template_dir

            add_template_dir(TEMPLATES_DIR)
            records.list_refs = lambda **kw: []
            panel = PcbKindHooks.quest_board_panel(
                records, [SimpleNamespace(kind="pcb", slug=meta["slug"])], host=host
            )
            assert not panel["boards"][0]["errors"]
            quest = int(meta["requests"][0][1].rsplit("/", 1)[1])
            fragment = templates.get_template("refs/_quest_board.html.j2").render(
                board_panel=panel, ref=SimpleNamespace(id=quest)
            )
            full = json.loads((folder / "answers/1.json").read_bytes())["body"]
            expected_panel = re.search(r'<section id="board".*?</section>', full, re.S)[
                0
            ]
            review = panel["boards"][0]["review"]
            expected_panel, addresses = re.subn(
                r"(?<=built-in method items of dict object at )0x[0-9a-f]+",
                hex(id(review)),
                expected_panel,
            )
            assert addresses == 1
            assert fragment.strip() == expected_panel
            assert PcbKindHooks.quest_board_declares_objectives(
                {"rubric_objectives": ["cost:min"]}
                if case.name.startswith("038")
                else {},
                host=host,
            ) == ('id="frontier"' in full)
            assert not records.forbidden
            pytest.skip(WEB_LIVE_ONLY[case.name])
    if chat := next(
        (row["transcript"] for row in meta["outside"] if "transcript" in row), None
    ):
        records = _ConversationRecords(chat["ref"], chat["chunks"][0])
        monkeypatch.setattr(
            "precis.handlers.conversation.ConversationHandler.append_turn",
            lambda self, **kw: append_conversation_turn(records.rows, **kw),
        )
        _clock(monkeypatch, "precis_web.timefmt", chat["chunks"][0]["created_at"])
    _clock_inputs(monkeypatch, case, folder, meta)
    monkeypatch.setattr(
        pcb_parts, "_fetch_thumbnail", lambda _: (b"\x89PNG-thumb", "image/png")
    )
    client = _client(host, records, tmp_path)
    _compare(case, folder, meta, host, records, client)


def _paint_order_free(svg):
    """The export sorts copper by content and numbers nets by name; the
    database paints its rows in the order a query without ORDER BY gives
    them. The lines of the picture as a sorted list, with the nets of the
    selectable objects in the order of their numbers."""

    def net_order(match):
        objects = json.loads(match[1])
        ordered = iter(
            sorted(
                (o for o in objects if o["kind"] == "net"), key=lambda o: o["net_id"]
            )
        )
        return (
            '<metadata id="pcb-objects">'
            + json.dumps(
                [next(ordered) if o["kind"] == "net" else o for o in objects],
                sort_keys=True,
            )
            + "</metadata>"
        )

    svg = re.sub(r'<metadata id="pcb-objects">(.*?)</metadata>', net_order, svg)
    return sorted(svg.splitlines())


def _check_pour_rounding(actual, expected):
    candidate = deepcopy(actual)
    for row, other in zip(candidate["copper"], expected["copper"], strict=True):
        if row.get("ctype") == "pour":
            for ring, target in zip(row["holes"], other["holes"], strict=True):
                for point, coords in zip(ring, target, strict=True):
                    assert point == pytest.approx(coords, abs=2e-14, rel=0)
            for point, coords in zip(row["polygon"], other["polygon"], strict=True):
                assert point == pytest.approx(coords, abs=2e-14, rel=0)
            row.update(holes=other["holes"], polygon=other["polygon"])
    assert candidate == expected


def _export_head(contents):
    from hashlib import sha256

    from precis_pcb.design_files import content_hash, design_revision

    return dict(
        form=1,
        n=1,
        state=1,
        op="put",
        previous=None,
        checks=sum(k.startswith("checks/") for k in contents),
        snapshots=sum(k.startswith("snapshots/") for k in contents),
        revision=design_revision(
            contents["board.json"],
            contents["placement.json"],
            contents.get("trace.json"),
        ),
        documents={
            k: sha256(v).hexdigest() if isinstance(v, bytes) else content_hash(v)
            for k, v in contents.items()
            if "/" not in k
        },
    )


def _compare_history(
    docs, slug, root, contents, after, prior_checks, units, turn, expected_log
):
    from precis_pcb.design_files import design_documents

    head_name = slug + "/head.json"
    if not contents:
        assert docs.revision(head_name) is None and not (root / "head.json").exists()
        return
    # SQL exports start at a fresh "put". Check all its fields and the
    # document writer's actual parent, op, sequence and undo state.
    exported = json.loads((root / "head.json").read_bytes())
    assert exported == _export_head(after)
    head = docs.read(head_name).json
    parent = docs.read(head_name, head["previous"]).json if head["previous"] else None
    n = parent["n"] + 1 if parent else 1
    state = n
    if parent and design_documents(parent["documents"]) == design_documents(
        head["documents"]
    ):
        state = parent["state"]
    assert head == dict(
        _export_head(contents),
        previous=head["previous"],
        n=n,
        state=state,
        op=units[-1] if units else head["op"],
        **({"turn": turn} if turn is not None else {}),
    )

    log_file = root / "log.jsonl"
    exported_log = log_file.read_bytes() if log_file.exists() else b""
    log_name = slug + "/log.jsonl"
    log = docs.read(log_name).data if docs.revision(log_name) else b""
    assert log.startswith(exported_log)
    extra = [json.loads(row) for row in log[len(exported_log) :].splitlines()]
    lost = {
        check["run"]: [check["for"], check["routes"]]
        for key, check in prior_checks.items()
        if check["for"] is not None and after[key]["for"] is None
    }
    if lost:
        expected_log.append(
            dict(
                at="2000-01-01T00:00:00+00:00",
                op=units[-1],
                before=parent["revision"],
                after=head["revision"],
                check_stamps=lost,
            )
        )
    assert extra == expected_log


def _compare(case, folder, meta, host, records, client):
    slug = meta["slug"]
    docs = host.documents()
    if docs.revision(slug + "/board.json") is not None:
        assert docs.thing(slug) == meta["ref_id"]
    assert len(meta["requests"]) == len(case.requests)
    open_differences = []
    turn = None
    expected_log = []
    host.jobs.assigned_numbers = [
        job["ref_id"] for group in meta["jobs"] for job in group
    ]
    for index, (sent, models, jobs) in enumerate(
        zip(meta["requests"], meta["model_requests"], meta["jobs"], strict=True), 1
    ):
        expected = json.loads((folder / "answers" / f"{index}.json").read_bytes())
        _browser_inputs(host, records, slug, sent, expected, models)
        first_job = len(host.jobs.queued)
        first_model = len(host.models.requests)
        host.models.answers.extend(
            SimpleNamespace(text=case.model, error=None) for _ in models
        )
        previous = docs.revision(slug + "/head.json")
        prior_checks = {
            p.removeprefix(slug + "/"): docs.read(p).json
            for p in docs.names(slug + "/checks/")
        }
        got = web_answer(client, slug, sent)
        if case.route.startswith("quest_board."):
            address = r"(?<=built-in method items of dict object at )0x[0-9a-f]+"
            (old,) = re.findall(address, expected["body"])
            (new,) = re.findall(address, got["body"])
            expected["body"] = expected["body"].replace(old, new)
        if "record_age" in WEB_DIFFERS.get(case.name, ()):
            # The host's text of the quest gives the age of the quest and of
            # the board serving it, each from the clock of its own request.
            # Its chip `[created … · edited … · read …]` shows `edited` only
            # when that age differs from the creation's, which depends on
            # the second an update lands in; the chip is the host's own.
            age = r"-?\d+(?:mo|[smhdwy])"
            for pattern in (
                r"\[created [^\]\n]*\]",
                rf"(?<={re.escape(slug)} \u00b7 ){age}",
            ):
                ages = iter(re.findall(pattern, got["body"]))
                expected["body"] = re.sub(
                    pattern, lambda _, ages=ages: next(ages), expected["body"]
                )
                assert next(ages, None) is None
        if (
            case.name in {"011-board-hover", "012-board-svg-routed", "016-fab-download"}
            and got["body"] != expected["body"]
        ):
            assert got["status"] == expected["status"]
            assert got["headers"] == expected["headers"]
            if case.name == "016-fab-download":
                member = slug + "-fab.zip"
                films = dict(expected["body"]["members"])
                assert re.fullmatch("[0-9a-f]{64}", got["body"]["members"][member])
                films[member] = got["body"]["members"][member]
                assert got["body"] == {"members": films}
            else:
                assert _paint_order_free(got["body"]) == _paint_order_free(
                    expected["body"]
                )
            open_differences.append(f"answer {index}")
        else:
            assert got == expected
        assert [
            json.loads(json.dumps(asdict(LlmRequest(**req))))
            for req in host.models.requests[first_model:]
        ] == models
        for queued, job in zip(host.jobs.queued[first_job:], jobs, strict=True):
            assert host.jobs._answers[queued["idem_key"]].ref_id == job["ref_id"]
            assert queued == dict(
                job_type=job["job_type"],
                params=job["params"],
                parent_id=job["parent_id"],
                idem_key=job["idem_key"],
                executor="job_inproc",
            )
        if sent[0] != "GET":
            after = _contents(folder / "after" / str(index) / slug)
            contents = _documents(docs, slug)
            if case.name == "005-import-open" and contents.get(
                "routes.json"
            ) != after.get("routes.json"):
                assert contents.keys() == after.keys()
                assert {k: v for k, v in contents.items() if k != "routes.json"} == {
                    k: v for k, v in after.items() if k != "routes.json"
                }
                _check_pour_rounding(contents["routes.json"], after["routes.json"])
                open_differences.append("routes.json")
            else:
                assert contents == after
        units = []
        current = docs.revision(slug + "/head.json")
        while current != previous:
            assert current is not None
            head = docs.read(slug + "/head.json", current).json
            units.insert(0, head["op"])
            current = head["previous"]
        expected_units = {
            ("003-create-open", 1): ["put"],
            ("005-import-open", 1): ["put", "put"],
            ("009-note-open", 1): ["note", "note"],
            ("022-pin-schematic", 1): ["pin"],
            ("026-apply-move-picture", 3): ["move"],
            ("039-apply-twice", 2): ["move"],
        }
        assert units == expected_units.get((case.name, index), [])
        if units:
            turn = sent[2]["data"]["turn"] if units[-1] == "move" else None
        if sent[0] != "GET":
            _compare_history(
                docs,
                slug,
                folder / "after" / str(index) / slug,
                contents,
                after,
                prior_checks,
                units,
                turn,
                expected_log,
            )
    if isinstance(records, _Records):
        assert not records.forbidden
    if open_differences:
        pytest.xfail(WEB_OPEN[case.name] + " " + ", ".join(open_differences))


def test_route_requires_a_host(tmp_path):
    client = _client(None, SimpleNamespace(), tmp_path)
    response = client.get("/pcb/missing/board.svg")
    for refused in (response, client.get("/pcb/missing?rev=invalid")):
        assert refused.status_code == 400
        assert "pcb: this server gives the pcb kind no document store" in refused.text


def _standalone(tmp_path):
    from precis.dispatch import Hub
    from precis_pcb.handler import PcbHandler
    from tests.host_fixtures import MemoryHost
    from tests.port_jobs import _GROUPED

    host = MemoryHost()
    records = _Records()
    handler = PcbHandler(hub=Hub(store=records), host=host)
    handler.put(id="board", args=deepcopy(_GROUPED))
    return host, records, _client(host, records, tmp_path)


def test_read_write_and_download_without_design_tables(tmp_path):
    host, records, client = _standalone(tmp_path)
    assert client.get("/pcb/board/schematic.svg").status_code == 200
    assert client.post("/pcb/board/pin", data={"refdes": "C1", "pinned": "1"}).json()[
        "pinned"
    ]
    assert client.get("/pcb/board/fab.zip").content.startswith(b"PK")
    assert host.documents().read("board/head.json").json["op"] == "pin"
    assert not records.forbidden


def test_note_loses_race_before_publication(tmp_path, monkeypatch):
    from precis_pcb.handler import STALE_EDIT
    from tests.test_pcb_port_puts import _revisions

    host, records, client = _standalone(tmp_path)
    docs = host.documents()
    original = docs.apply
    winner = {}

    def race(changes):
        monkeypatch.setattr(docs, "apply", original)
        result = client.post("/pcb/board/pin", data={"refdes": "C1", "pinned": "1"})
        assert result.status_code == 200
        winner.update(_revisions(docs))
        return original(changes)

    monkeypatch.setattr(docs, "apply", race)
    response = client.post(
        "/pcb/board/note", json={"text": "Where is C1?", "handles": ["C1"]}
    )
    assert response.status_code == 400
    assert response.json() == {"error": STALE_EDIT}
    assert winner == _revisions(docs)
    assert docs.read("board/head.json").json["op"] == "pin"
    assert not host.models.requests
    assert not records.forbidden


@pytest.mark.parametrize("history", [True, False], ids=["head-versions", "log"])
def test_chat_apply_from_the_same_loaded_head(history, monkeypatch):
    from precis.dispatch import Hub
    from precis_pcb import design_ops
    from precis_pcb.design_files import design_from_batch, write_design
    from precis_pcb.web import design_turn
    from tests.host_fixtures import MemoryHost

    host = MemoryHost()
    docs = host.documents()
    if not history:
        monkeypatch.setattr(docs, "history", False)
        monkeypatch.setattr(docs, "versions", lambda name: pytest.fail(name))
    records = _ConversationRecords({"id": 2}, {"created_at": "2000-01-01T00:00:00Z"})
    monkeypatch.setattr(
        "precis.handlers.conversation.ConversationHandler.append_turn",
        lambda self, **kw: append_conversation_turn(records.rows, **kw),
    )
    design = design_from_batch(
        "board",
        "Board",
        {
            "components": [{"refdes": "R1", "fixed": "rot"}],
            "nets": [],
            "connections": [],
        },
    )
    before = write_design(docs, design, expect=None)
    page = PageEdit.open(host, records, "board")
    assert "turn" not in page.design.head
    view = _page_view(host, records, "board")
    ops = [{"op": "move", "refdes": "R1", "fixed": "xy"}]
    proposal = design_turn.run_turn(
        Hub(store=page),
        slug="board",
        context={**view.context, "selected": [view.instances[0]]},
        message="Lock R1",
        model_call=lambda _: json.dumps({"ops": ops, "rationale": "Hold position"}),
    )
    assert proposal.valid, proposal.error
    turn = design_turn.pending_proposal(page, slug="board").handle
    assert turn == proposal.turn

    def apply(loaded, token):
        return design_turn.apply_proposal(
            Hub(store=loaded), slug="board", turn=turn, shown=token
        )

    other = PageEdit.open(host, records, "board")
    winner = apply(page, view.token)
    assert winner.applied, winner.error
    saved = docs.read("board/head.json")
    assert saved.json["turn"] == turn and saved.json["op"] == "move"
    if history:
        assert docs.revision("board/log.jsonl") is None
    else:
        (line,) = docs.read_bytes("board/log.jsonl").splitlines()
        change = json.loads(line)
        assert datetime.fromisoformat(change.pop("at")).tzinfo is not None
        assert change == dict(
            op="move", before=before, after=saved.json["revision"], turn=turn
        )
    loser = apply(other, view.token)
    assert (
        not loser.applied
        and loser.error == "shown PCB snapshot changed; reload and select again"
    )
    assert docs.revision("board/head.json") == saved.revision

    def check_refused():
        fresh = PageEdit.open(host, records, "board")
        assert design_turn.pending_proposal(fresh, slug="board") is None
        again = apply(fresh, _page_view(host, records, "board").token)
        assert not again.applied and again.error == "proposal already applied"
        assert docs.revision("board/head.json") == fresh.design.stored["head.json"]

    check_refused()
    if history:
        assert design_ops.undo(docs, "board").after == before
    else:
        # Undo requires earlier versions. Restore the pose with an inverse move.
        restored = design_ops.run(
            docs, "board", {"op": "move", "refdes": "R1", "fixed": "rot"}
        )
        assert restored.after == before
    assert "turn" not in docs.read("board/head.json").json
    check_refused()
    assert not records.forbidden


def test_quest_job_uses_design_parameter_and_descending_record_numbers(tmp_path):
    host, records, _ = _standalone(tmp_path)
    page = PageEdit.open(host, records, "board")
    calls = []

    def jobs(*, kind, order_by, limit, id_max):
        assert (kind, order_by, limit) == ("job", "id_desc", 128)
        calls.append(id_max)
        numbers = range(256, 128, -1) if id_max is None else range(128, 0, -1)
        return [
            SimpleNamespace(
                id=n,
                parent_id=page.ref_id,
                created_at=None,
                meta={
                    "job_type": "pcb_route",
                    "params": {"pcb_ref_id": str(page.ref_id) if n < 128 else -1},
                    "failure_class": "infra",
                    "error": "worker stopped\nmore details",
                },
            )
            for n in numbers
        ]

    records.list_refs = jobs
    records.tags_for = lambda number: ["STATUS:failed"]
    result = quest_board.last_job(page, page.ref_id, "pcb_route")
    assert result == dict(
        id=127,
        status="failed",
        failure_class="infra",
        error="worker stopped",
        created="",
    )
    assert calls == [None, 128]
    assert not records.forbidden
