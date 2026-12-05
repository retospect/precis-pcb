"""What precis-pcb registers with precis, and that precis finds it.

The package adds the pcb kind through entry points only; nothing in precis
names it. These tests read the installed metadata of the distribution and
then ask precis's own discovery functions for the same things, so a renamed
module or a dropped table row fails here and not at the first user call.
"""

from __future__ import annotations

import argparse
import importlib
import json
import subprocess
import sys
from importlib.metadata import distribution

import pytest

import precis_pcb
from precis_pcb.cli import COMMANDS
from precis_pcb.handler import PcbHandler

DIST = "precis-pcb"

#: group -> the entry-point names this distribution declares in it.
EXPECTED: dict[str, set[str]] = {
    "precis.handlers": {"pcb"},
    "precis.mcpd_kinds": {"pcb"},
    "precis.job_types": {"pcb_argue", "pcb_place", "pcb_review"},
    "precis.migrations": {"precis_pcb"},
    "precis.skills": {"precis_pcb"},
    "precis.cli": {"pcb"},
    "precis.web": {"pcb"},
}

#: The hooks of ``precis.protocol.KindHooks`` the core calls on the pcb kind.
HOOKS = (
    "checklist_bridge",
    "checklist_default_applies",
    "drc_clean_verdict",
    "quest_board_panel",
    "quest_board_declares_objectives",
    "import_sandbox_run",
    "auto_check_evaluators",
)


def _own(group: str) -> dict[str, object]:
    return {ep.name: ep for ep in distribution(DIST).entry_points if ep.group == group}


def test_no_other_group_is_declared() -> None:
    groups = {ep.group for ep in distribution(DIST).entry_points}
    assert groups == set(EXPECTED)


@pytest.mark.parametrize("group", sorted(EXPECTED))
def test_entry_points_are_declared_and_load(group: str) -> None:
    eps = _own(group)
    assert set(eps) == EXPECTED[group]
    for ep in eps.values():
        assert ep.load() is not None  # type: ignore[attr-defined]


def test_precis_resolves_the_handler() -> None:
    from precis.dispatch import plugin_handler_class

    assert plugin_handler_class("pcb") is PcbHandler
    assert PcbHandler.spec.kind == "pcb"


@pytest.mark.parametrize("name", HOOKS)
def test_precis_finds_each_kind_hook_on_the_class(name: str) -> None:
    """Without a hub precis calls the hook on the class: it must be there
    and callable with no instance."""
    from precis.dispatch import kind_hook

    assert callable(kind_hook("pcb", name))


def test_store_operations_are_attached() -> None:
    from precis.store import Store
    from precis_pcb.plugin import ATTACHED

    # ``attach_ops`` attaches everything the mixin defines: the operations,
    # their private helpers and the class constants they read.
    public = [name for name in ATTACHED if not name.startswith("_")]
    assert len(public) > 70
    assert all(name.startswith("pcb_") for name in public)
    assert all(callable(getattr(Store, name)) for name in public)
    assert all(hasattr(Store, name) for name in ATTACHED)
    # The parts catalogue is precis's own: none of its operations is ours.
    assert not [n for n in ATTACHED if n.startswith(("pcb_parts_", "pcb_part_row"))]


def test_job_types_are_known_to_the_worker() -> None:
    from precis.workers.job_types import get_job_type, known_job_types

    known = set(known_job_types())
    assert EXPECTED["precis.job_types"] <= known
    for name in EXPECTED["precis.job_types"]:
        assert get_job_type(name).name == name


#: job type -> (uses a model, cost sources, the guide its row points at).
SERVICE_ROWS = {
    "pcb_place": (False, (), "precis-pcb-help"),
    "pcb_argue": (True, ("pcb-argue",), "precis-pcb-help"),
    "pcb_review": (True, ("pcb-review",), "precis-pcb-review-help"),
}

_ROWS_PROBE = """
import importlib, json, sys
if sys.argv[1] == "job-types-first":
    from precis.workers.job_types import get_job_type
    assert get_job_type("pcb_place") is not None
elif sys.argv[1] != "registry-first":
    importlib.import_module(sys.argv[1])
from precis.workers.job_types import known_job_types
from precis.workers.registry import SERVICES_BY_NAME, all_services
rows = {n: SERVICES_BY_NAME[n] for n in sys.argv[2:] if n in SERVICES_BY_NAME}
listed = {s.name for s in all_services()} & set(known_job_types())
print(json.dumps({
    n: [r.kind.name, r.uses_model, list(r.cost_sources), r.doc_skill, n in listed]
    for n, r in rows.items()
}))
"""


@pytest.mark.parametrize(
    "first",
    [
        "registry-first",
        "job-types-first",
        "precis_pcb.job_types.pcb_place",
        "precis_pcb.job_types.pcb_argue",
        "precis_pcb.job_types.pcb_review",
    ],
)
def test_each_job_type_has_its_service_row(first: str) -> None:
    """precis discovers the job types the first time its job types or its
    service rows are read, and merges their rows once. It must know all
    three, hold their rows and list them among all services whichever a
    process touches first: precis's table, its job types, or one of the three
    modules here (which then is loaded while it is still importing). Each
    order runs in a fresh interpreter."""
    done = subprocess.run(
        [sys.executable, "-c", _ROWS_PROBE, first, *SERVICE_ROWS],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    rows = json.loads(done.stdout.strip().splitlines()[-1])
    assert rows == {
        name: ["JOB", uses_model, list(sources), guide, True]
        for name, (uses_model, sources, guide) in SERVICE_ROWS.items()
    }


def test_mcpd_kind_is_discovered() -> None:
    from precis.mcpd.kinds import plugin_kinds
    from precis_pcb.mcpd import Pcb

    assert plugin_kinds().get("pcb") is Pcb


def test_skills_directory_is_a_plugin_skill_root() -> None:
    from precis.utils.skill_common import plugin_skill_roots

    names = set()
    for root in plugin_skill_roots():
        names |= {p.name for p in root.iterdir() if p.name.endswith(".md")}
    assert "precis-pcb-help.md" in names
    assert len([n for n in names if n.startswith("precis-pcb-")]) == 10


def test_the_overview_row_of_the_kind_ships_and_is_no_guide() -> None:
    """``overview-rows.txt`` in the skill root holds the row of ``pcb`` for
    the kinds table of the guide ``precis-overview``, one table row per
    line. precis-mcp is to append the rows to its table; whether it does
    or not, it must not take the file for a guide."""
    from importlib.resources import files

    from precis.utils import skill_common

    root = files("precis_pcb.skills")
    rows = (root / "overview-rows.txt").read_text(encoding="utf-8").splitlines()
    cells = [[cell.strip() for cell in row.split("|")] for row in rows]
    # kind, example id, what, needs: four cells between five bars
    assert [(len(c), c[0], c[1], c[2], c[4], c[5]) for c in cells] == [
        (6, "", "`pcb`", "`pb7`", "store", "")
    ]
    assert "precis-pcb-help" in cells[0][3]

    served: dict[str, str] = {}
    skill_common.walk_skill_root(root, served)
    assert "precis-pcb-help" in served
    assert "overview-rows" not in served


def test_commands_are_listed_and_their_help_matches_the_module() -> None:
    from precis.cli import registry

    listed = {c.name: c for c in registry.commands()}
    for cmd in COMMANDS:
        assert listed[cmd.name] is cmd
        parser = argparse.ArgumentParser(prog="precis")
        sub = parser.add_subparsers(dest="cmd")
        module = importlib.import_module(cmd.module)
        getattr(module, cmd.register)(sub)
        helps = {a.dest: a.help for a in sub._get_subactions()}
        assert helps[cmd.name] == cmd.help
        assert callable(getattr(module, cmd.run))


def test_migration_namespace_holds_no_file_yet() -> None:
    """The pcb tables were created by migrations that stay in precis-mcp;
    the first file here is 0001."""
    from importlib import resources

    files = [
        p.name
        for p in resources.files("precis_pcb.migrations").iterdir()
        if p.name.endswith(".sql")
    ]
    assert files == []


def test_packaged_data_loads() -> None:
    from precis.jobs.checklist_sync import load_checklist_file
    from precis_pcb import capabilities, profiles
    from precis_pcb.checklists import checklists_dir

    assert sorted(p.name for p in checklists_dir().glob("*.yaml")) == [
        "pcb-mech-env.yaml",
        "pcb-tapeout.yaml",
    ]
    for path in checklists_dir().glob("*.yaml"):
        assert load_checklist_file(path) is not None
    assert capabilities.load_capabilities()
    assert profiles.profile_names()


def test_shared_vocabularies_equal_the_core_copies() -> None:
    """``PIN_ETYPES`` and ``CAP_DIELECTRIC_RANK`` exist twice: here for the
    board kernel (which imports without precis) and in ``precis.vendor`` for
    the parts catalogue. They must not drift."""
    import precis.vendor as vendor

    assert precis_pcb.PIN_ETYPES == vendor.PIN_ETYPES
    assert precis_pcb.CAP_DIELECTRIC_RANK == vendor.CAP_DIELECTRIC_RANK


def test_web_register_adds_routes_templates_filter_and_scripts() -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI

    from precis_pcb import web
    from precis_web.deps import templates

    app = FastAPI()
    web.register(app)

    # FastAPI keeps an included router as one wrapper entry (no ``path`` of
    # its own, the real routes under ``original_router``); older versions
    # copied the routes into ``app.routes``. Read both shapes.
    paths: set[str] = set()
    pending = list(app.routes)
    while pending:
        route = pending.pop()
        if getattr(route, "path", None) is not None:
            paths.add(route.path)
        inner = getattr(route, "original_router", None)
        if inner is not None:
            pending.extend(inner.routes)
    assert "/pcb/{slug}" in paths
    assert any(p.startswith(web.STATIC_URL) for p in paths)
    assert "pcb_handle" in templates.env.filters
    for name in ("pcb/detail.html.j2", "refs/_quest_board.html.j2"):
        assert templates.env.get_template(name) is not None
    assert sorted(p.name for p in web.STATIC_DIR.glob("*.js")) == [
        "pcb-argue.js",
        "pcb-crossprobe.js",
        "pcb-facts.js",
        "pcb-focus.js",
        "pcb-hover.js",
        "pcb-selection.js",
        "pcb-sheets.js",
        "pcb-workbench.js",
    ]
