"""Case inventory and opt-in database recorder for the web pages."""

import os
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from precis_pcb.web import quest_board, routes
from tests.port_reads import DESIGNS
from tests.port_web import LEFT_OUT, WEB, dump_web
from tests.precis_web.test_pcb import pcb_client  # noqa: F401 (fixture)


def test_web_case_names_and_inputs():
    assert len({c.name for c in WEB}) == len(WEB)
    for case in WEB:
        assert re.fullmatch(r"[0-9]{3}-[a-z0-9]+(?:-[a-z0-9]+)*", case.name)
        assert case.design is None or case.design in DESIGNS
        assert case.requests
        assert all(
            isinstance(verb, str) and isinstance(kw, dict) for verb, kw in case.setup
        )
    assert all(reason.strip() for reason in LEFT_OUT.values())


def _hits(route, method, request):
    verb, path, _ = request
    return verb == method and route.path_regex.fullmatch(path)


def test_cases_cover_router_and_refusals():
    # Match the requests themselves too: a label on a sequence whose POST
    # never hits that endpoint would otherwise count as a successful write.
    for route in routes.router.routes:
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


_OUT = os.environ.get("PRECIS_PCB_WEB_OUT")


@pytest.mark.skipif(
    not _OUT or not Path(_OUT).is_dir(),
    reason="set PRECIS_PCB_WEB_OUT to an output directory",
)
def test_the_pages_are_recorded(store, pcb_client):  # noqa: F811 (fixture)
    dump_web(store, pcb_client, Path(os.environ["PRECIS_PCB_WEB_OUT"]))
