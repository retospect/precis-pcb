"""Catalogue footprints, component stamping and refresh CLI messages."""

from __future__ import annotations

from precis_pcb import catalog, footprint


# ── footprint cache (Flow B, fake fetcher) ───────────────────────────
def test_footprint_cache_fetches_once(host):
    calls = []

    def fake(lcsc):
        calls.append(lcsc)
        return {
            "pads": [{"n": "1"}],
            "pin_map": {"1": "A"},
            "courtyard": {"w": 1.0, "h": 0.5},
            "source": "fake",
        }

    data = footprint.fetch_footprint(" c9001 ", fetcher=fake)
    assert data is not None and calls == ["C9001"]  # normalized C-number
    catalog.put_footprint(host.documents(), "C9001", data)
    cached = catalog.footprint(host.documents(), "C9001")
    assert cached is not None and cached["source"] == "fake"


# ── auto-stamp a catalog part onto a component ───────────────────────
def test_component_auto_stamps_footprint_from_catalog(handler, design, seed_parts):
    seed_parts(
        [
            catalog.normalize_jlcparts_row(
                {
                    "lcsc": 3003,
                    "description": "100nF 0402",
                    "basic": 1,
                    "stock": 9000,
                    "package": "0402",
                }
            )
        ]
    )
    # the LLM picks the part by C-number only — footprint/height get stamped
    handler.put(
        id="b",
        args={
            "components": [
                {
                    "refdes": "C1",
                    "label": "100nF",
                    "part": "C3003",
                    "pins": [{"name": "1"}, {"name": "2"}],
                }
            ]
        },
    )
    c1 = next(i for i in design("b").board["components"] if i["refdes"] == "C1")
    assert c1["part"] == "C3003"
    assert c1["footprint"] == "0402"  # stamped from the catalog


# ── the `precis pcb refresh-parts` CLI verb (gr264357 §1) ──────────────
