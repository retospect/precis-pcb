"""The needs module stays light, and the catalogue reads its settings there."""

import subprocess
import sys

from precis_pcb import needs

_HEAVY = ("numpy", "shapely", "scipy", "httpx", "precis", "mcp_dispatch")


def test_declaring_the_needs_loads_nothing_heavy():
    # A fresh interpreter: what importing the module loads, and nothing else.
    probe = (
        "import sys, precis_pcb.needs\n"
        "loaded = sorted(m for m in sys.modules if m.split('.')[0] in "
        f"{_HEAVY!r} or (m.startswith('precis_pcb.') and m != 'precis_pcb.needs'))\n"
        "print(','.join(loaded))"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == ""


def test_the_needs_name_what_the_kind_reads():
    assert needs.documents.namespace == "pcb"
    assert needs.jlcparts.variable == "PRECIS_PCB_JLCPARTS"
    assert {
        s.variable
        for s in (needs.jlcpcb_app_id, needs.jlcpcb_access_key, needs.jlcpcb_secret_key)
    } == {
        "JLCPCB_APP_ID",
        "JLCPCB_ACCESS_KEY",
        "JLCPCB_SECRET_KEY",
    }
    assert all(
        isinstance(s, needs.Secret)
        for s in (needs.jlcpcb_app_id, needs.jlcpcb_access_key, needs.jlcpcb_secret_key)
    )


def test_a_setting_reads_its_variable(monkeypatch):
    monkeypatch.delenv("PRECIS_PCB_JLCPARTS", raising=False)
    assert needs.jlcparts.value() is None
    monkeypatch.setenv("PRECIS_PCB_JLCPARTS", "  ")
    assert needs.jlcparts.value() is None
    monkeypatch.setenv("PRECIS_PCB_JLCPARTS", "/data/jlcparts")
    assert needs.jlcparts.value() == "/data/jlcparts"
