"""Keep the port inventory and the hand-classified plan aligned with the source."""

import inspect
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from precis_pcb.host import Catalog, Designs, Host, Jobs, Models
from tests.port_inventory import inventory
from tests.port_plan import SEAM, STORE_METHODS

ROOT = Path(__file__).resolve().parents[1]
KINDS = {"reader", "read", "write", "thing", "catalog", "jobs", "tx", "other"}


@pytest.fixture(scope="module")
def current():
    return inventory(ROOT)


def test_snapshot(current):
    snapshot = Path(__file__).with_name("port_inventory.json")
    assert current == json.loads(snapshot.read_text(encoding="utf-8")), (
        "Run python tests/port_inventory.py --write and look at what changed."
    )


def test_plan_covers_current_calls(current):
    assert STORE_METHODS.keys() == current["store_methods"].keys()
    for method, (kind, note) in STORE_METHODS.items():
        assert kind in KINDS, (method, kind)
        if kind == "other":
            assert note.strip(), method


def test_reader_methods(current):
    reader = set(current["reader_methods"])
    planned = {name for name, (kind, _) in STORE_METHODS.items() if kind == "reader"}
    assert planned <= reader
    assert {
        name
        for name in reader & current["store_methods"].keys()
        if name.startswith("pcb_")
    } <= planned


def test_dispatch_names(current):
    for names in (current["ops"], current["views"]):
        assert all(isinstance(name, str) and name.strip() for name in names)
        assert len(names) == len(set(names))


def test_summary(current):
    summary = subprocess.check_output(
        [sys.executable, "tests/port_inventory.py"], cwd=ROOT, encoding="utf-8"
    )
    # Local xdist workers forward stderr when pytest capture is disabled with -s.
    print(summary, end="", file=sys.stderr)
    kinds = Counter(kind for kind, _ in STORE_METHODS.values())
    assert sum(kinds[kind] for kind in KINDS) == len(current["store_methods"])


def test_seam_covers_host_calls():
    kinds = {"thing", "catalog", "jobs", "tx", "other"}
    assert SEAM.keys() == {"get_ref", "recent_refs"} | {
        name for name, (kind, _) in STORE_METHODS.items() if kind in kinds
    }
    services = {
        "documents": Designs,
        "catalog": Catalog,
        "jobs": Jobs,
        "models": Models,
        "host": Host,
    }
    for name, value in SEAM.items():
        assert isinstance(value, str), name
        kind, colon, reason = value.partition(": ")
        if colon:
            assert kind != "gap", name
            assert kind in {"documents", "host", "gone", "store"} and reason.strip(), (
                name
            )
        else:
            service, dot, method = value.partition(".")
            assert dot and service in services and not method.startswith("_"), name
            assert inspect.isfunction(getattr(services[service], method, None)), name
