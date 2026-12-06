"""Cases and expected differences for the recorded web pages."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from precis_pcb.epro_write import zip_epro
from precis_pcb.web import design_turn, pcb_design
from tests.port_jobs import _GROUPED, _batch
from tests.port_ops import Call, _op
from tests.test_pcb_datasheet_pull import _design as resistor_design

Request = tuple[str, str, dict[str, Any]]


@dataclass(frozen=True)
class WebCase:
    name: str
    route: str
    design: str | None
    setup: tuple[Call, ...]
    requests: tuple[Request, ...]
    model: str | None = None
    refused: bool = False


def _get(path, **query) -> Request:
    return "GET", path, {"params": query} if query else {}


def _post(path, **kwargs) -> Request:
    return "POST", path, kwargs


def _case(name, design, first, *rest, route=None, setup=(), model=None, refused=False):
    return WebCase(
        name, route or first[1], design, setup, (first, *rest), model, refused
    )


_BOARD = "/pcb/{slug}"
_SVG = _BOARD + "/board.svg"
_SCHEMATIC = _BOARD + "/schematic.svg"
_THUMB = _BOARD + "/part/{refdes}/thumb"
_VIEW = _BOARD + "/view/{name}"
_NOTE = _BOARD + "/note"
_PIN = _BOARD + "/pin"
_OP = _BOARD + "/op"
_CHAT = _BOARD + "/chat"
_APPLY = _CHAT + "/apply"
_QUEST = "/refs/quest/{quest}"
_PANEL = "quest_board.board_panel"
_OBJECTIVES = "quest_board.declares_objectives"
_FIXTURE = "tests/fixtures/pcb_epro_tiny/board.epru"
_PART = "C246810"

_CHAT_POST = _post(
    _CHAT, data={"message": "Move U1 up two millimetres.", "context": "{selection}"}
)
_APPLY_POST = _post(_APPLY, data={"turn": "{turn}", "shown": "{shown}"})
_MOVE = json.dumps(
    {
        "ops": [{"op": "move", "refdes": "U1", "y": 2.0}],
        "rationale": "Move the selected part.",
    }
)
_PLACE = _post(_OP, data={"op": "place", "groups": "1"})
# A place is refused while a net has no current or the outline lies below
# zero, so the place cases take the board the job recorder places.
_PLACEABLE = _batch(_GROUPED)

WEB = [
    _case("001-index", None, _get("/pcb")),
    _case("002-new", None, _get("/pcb/new")),
    _case(
        "003-create-open",
        None,
        _post("/pcb/create", data={"slug": "{slug}", "title": "New board"}),
        _get(_BOARD),
    ),
    _case(
        "004-create-taken",
        "placed",
        _post("/pcb/create", data={"slug": "{slug}"}),
        refused=True,
    ),
    _case(
        "005-import-open",
        None,
        _post(
            "/pcb/import",
            data={"slug": "{slug}"},
            file=(_FIXTURE, "tiny.epro2", "application/zip"),
        ),
        _get(_BOARD),
    ),
    _case(
        "006-import-bad-file",
        None,
        _post(
            "/pcb/import",
            data={"slug": "{slug}"},
            file=(_FIXTURE, "board.epru", "application/octet-stream"),
        ),
        refused=True,
    ),
    _case("007-detail-notes-check", "placed", _get(_BOARD)),
    _case("008-detail-unknown", None, _get(_BOARD), refused=True),
    _case(
        "009-note-open",
        "placed",
        _post(
            _NOTE, json={"text": "Why is U1 on this net?", "handles": ["U1", "net:SIG"]}
        ),
        _get(_BOARD),
        model="U1.SIG connects to net:SIG.",
    ),
    _case(
        "010-note-bad-handles",
        "placed",
        _post(_NOTE, json={"text": "Which pin?", "handles": "U1"}),
        refused=True,
    ),
    _case(
        "011-board-hover",
        "routed",
        _get(_SVG, shown="{shown}"),
        _get(_SVG, shown="{shown}", flip="1"),
    ),
    _case("012-board-svg-routed", "routed", _get(_SVG)),
    _case("013-board-stale", "routed", _get(_SVG, shown="stale"), refused=True),
    _case("014-epro-download", "routed", _get(_BOARD + "/export.epro2")),
    _case(
        "015-epro-bad-sha",
        "routed",
        _get(_BOARD + "/export.epro2", sha="bad"),
        refused=True,
    ),
    _case("016-fab-download", "routed", _get(_BOARD + "/fab.zip")),
    _case("017-fab-unknown", None, _get(_BOARD + "/fab.zip"), refused=True),
    _case(
        "018-thumb-cache",
        None,
        _get(_BOARD + "/part/R1/thumb"),
        _get(_BOARD + "/part/R1/thumb"),
        route=_THUMB,
        setup=(_batch(resistor_design(_PART)),),
    ),
    _case(
        "019-thumb-missing",
        "placed",
        _get(_BOARD + "/part/U1/thumb"),
        route=_THUMB,
        refused=True,
    ),
    _case("020-schematic-focus", "placed", _get(_SCHEMATIC, focus="U1", only="1")),
    _case("021-schematic-unknown", None, _get(_SCHEMATIC), refused=True),
    _case(
        "022-pin-schematic",
        "placed",
        _post(_PIN, data={"refdes": "U1", "pinned": "1"}),
        _get(_SCHEMATIC),
    ),
    _case(
        "023-pin-absent",
        "placed",
        _post(_PIN, data={"refdes": "absent", "pinned": "1"}),
        refused=True,
    ),
    _case("024-chat-proposal", "placed", _CHAT_POST, _get(_BOARD), model=_MOVE),
    _case("025-chat-empty", "placed", _post(_CHAT, data={"message": ""}), refused=True),
    _case(
        "026-apply-move-picture",
        "placed",
        _get(_SVG),
        _CHAT_POST,
        _APPLY_POST,
        _get(_SVG),
        route=_APPLY,
        model=_MOVE,
    ),
    # The chat panel after an Apply offers nothing, and a second Apply of the
    # same proposal with a fresh shown token is refused as already applied.
    _case(
        "039-apply-twice",
        "placed",
        _CHAT_POST,
        _APPLY_POST,
        _get(_BOARD),
        _post(_APPLY, data={"turn": "{applied_turn}", "shown": "{shown}"}),
        route=_APPLY,
        model=_MOVE,
        refused=True,
    ),
    _case(
        "027-apply-client-ops",
        "placed",
        _post(_APPLY, data={"ops": "[]"}),
        refused=True,
    ),
    *[
        _case(name, "routed", _get(_BOARD + "/view/" + view), route=_VIEW)
        for name, view in (
            ("028-view-route-status", "route-status"),
            ("029-view-congestion", "congestion"),
            ("030-view-stackup", "stackup"),
            ("031-view-drc", "drc"),
            ("032-view-tapeout", "tapeout"),
        )
    ],
    _case(
        "033-view-unknown",
        "routed",
        _get(_BOARD + "/view/unknown"),
        route=_VIEW,
        refused=True,
    ),
    _case("034-op-place-picture", None, _PLACE, _get(_SVG), setup=(_PLACEABLE,)),
    _case("035-op-review", "routed", _post(_OP, data={"op": "review"})),
    _case(
        "036-op-move-refused",
        "placed",
        _post(_OP, data={"op": "move", "refdes": "U1", "y": "2"}),
        refused=True,
    ),
    _case(
        "037-quest-board",
        "placed",
        _get(_QUEST),
        route=_PANEL,
        # `placed` serves a quest and has a check. Its outline refuses a
        # place, so the job the panel shows is a queued review.
        setup=(_op("review"),),
    ),
    _case("038-quest-objectives", "placed", _get(_QUEST), route=_OBJECTIVES),
]

LEFT_OUT = {
    "/pcb/{slug}/op move": "The panel accepts place and review, both enqueues. The chat Apply case moves U1 and reads the picture.",
    "/pcb/{slug}/part/{refdes}/thumb supplier": "The web test's injected PNG replaces the two supplier HTTP calls. Cache fill and cache hit go through the route.",
}


def _quest_id(store, slug):
    ref = store.get_ref(kind="pcb", id=slug)
    (edge,) = store.links_for(ref.id, direction="out", relation="serves")
    return edge.dst_ref_id


def _sent(client, slug, request: Request) -> Request:
    """Bind the same database-issued browser inputs as the existing client tests."""
    method, path, options = request
    path = path.replace("{slug}", slug)
    if "{quest}" in path:
        path = path.replace(
            "{quest}", str(_quest_id(client.app.state.runtime.store, slug))
        )
    options = dict(options)
    for key in ("params", "data"):
        if key not in options:
            continue
        fields = options[key].copy()
        options[key] = fields
        if fields.get("slug") == "{slug}":
            fields["slug"] = slug
        if fields.get("shown") == "{shown}" or fields.get("context") == "{selection}":
            store = client.app.state.runtime.store
            with store.pcb_view_tx() as conn:
                ref = store.get_ref(kind="pcb", id=slug, conn=conn)
                view = pcb_design.capture_view(store, ref, conn=conn)
            if fields.get("shown") == "{shown}":
                fields["shown"] = view.token
            if fields.get("context") == "{selection}":
                selected = next(i for i in view.instances if i["refdes"] == "U1")
                fields["context"] = json.dumps({**view.context, "selected": [selected]})
        if fields.get("turn") == "{applied_turn}":
            # The proposal the case applied, as a page shown before still
            # names it.
            turns = design_turn.transcript(client.app.state.runtime.store, slug)
            last = next(t for t in reversed(turns) if not (t.rejected or t.noop))
            assert last.proposal, (slug, last)
            fields["turn"] = last.handle
        if fields.get("turn") == "{turn}":
            turn = design_turn.pending_proposal(
                client.app.state.runtime.store, slug=slug
            )
            assert turn is not None and turn.valid, (slug, turn)
            fields["turn"] = turn.handle
    return method, path, options


def _upload(file):
    source, filename, mime = file
    path = Path(__file__).resolve().parents[1] / source
    if source == _FIXTURE and mime == "application/zip":
        # The two members of test_pcb._epro2_bytes. The importer saves the
        # SHA of the upload, so use the package's reproducible zip writer.
        data = zip_epro(
            {
                p.name: p.read_bytes().decode("utf-8")
                for p in (path, path.with_name("project2.json"))
            }
        )
    else:
        data = path.read_bytes()
    return filename, data, mime


def web_answer(client, slug, request: Request) -> dict:
    method, path, options = _sent(client, slug, request)
    if source := options.pop("file", None):
        options["files"] = {"file": _upload(source)}
    response = client.request(method, path, follow_redirects=False, **options)
    keys = ["content-type", "location", "cache-control", "content-disposition"]
    if path.endswith("/thumb") and response.is_success:
        keys.append("x-content-type-options")
    headers = {k: response.headers[k] for k in keys if k in response.headers}
    mime = headers.get("content-type", "").split(";")[0]
    if mime == "application/zip":
        with ZipFile(io.BytesIO(response.content)) as archive:
            body = {
                "members": {
                    i.filename: hashlib.sha256(archive.read(i)).hexdigest()
                    for i in archive.infolist()
                }
            }
    elif mime.startswith("text/") or mime in {"image/svg+xml", "application/json"}:
        body = response.text
    else:
        body = {
            "length": len(response.content),
            "sha256": hashlib.sha256(response.content).hexdigest(),
        }
    return {"status": response.status_code, "headers": headers, "body": body}


WEB_LIVE_ONLY = {
    "032-view-tapeout": "The dispatched checklist page reads host checklist definitions, assignments and verdicts.",
    "037-quest-board": "The host renders the linked quest, jobs, checklist verdicts and board panel together.",
    "038-quest-objectives": "The host renders the quest's rubric and frontier alongside the board panel.",
}

WEB_OPEN = {
    "005-import-open": "authored_plane_fills regenerates the pour polygons and holes. Locally their coordinates in routes.json differ from the recording by at most 2e-14 mm.",
    "011-board-hover": "The SVG paints B.Cu tracks in database copper_id order. Export orders copper by content and numbers nets by name. SVG metadata follows those net numbers.",
    "012-board-svg-routed": "The B.Cu tracks at y=9 and y=8 exchange paint order. The export does not retain copper_id.",
    "016-fab-download": "The nested Gerber ZIP hashes its wall-clock member timestamps and the B.Cu film in copper_id order. The recording retains only the member hash.",
    "018-thumb-cache": "update_ref stamps the part record updated_at when filling meta.thumb. The database UPDATE sets only meta.",
    "024-chat-proposal": "links_for reads the conversation ownership edges without the database query's FOR UPDATE lock.",
    "026-apply-move-picture": "The document head has no relational checkpoint. links_for and chunk reads cannot lock the latest proposal against concurrent append.",
}

WEB_DIFFERS = {
    "003-create-open": ("shown_token",),
    "005-import-open": ("import_time", "shown_token", "instance_number"),
    "007-detail-notes-check": ("note_age", "shown_token", "instance_number"),
    "009-note-open": ("note_time", "note_age", "shown_token", "instance_number"),
    "011-board-hover": ("shown_token", "instance_number", "pin_number", "net_number"),
    "016-fab-download": ("zip_time",),
    "024-chat-proposal": ("shown_token", "instance_number", "note_age", "turn_age"),
    "026-apply-move-picture": ("shown_token", "instance_number"),
    "039-apply-twice": ("shown_token", "instance_number", "turn_age"),
    "031-view-drc": ("check_age",),
    "034-op-place-picture": ("job_number",),
    "035-op-review": ("job_number",),
    "037-quest-board": ("review_dict_address", "record_age"),
    "038-quest-objectives": ("review_dict_address", "record_age"),
}
