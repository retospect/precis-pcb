"""Read the user's jlcparts catalogue and store PCB footprints as documents."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Mapping
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from mcp_dispatch.errors import UNAVAILABLE, DispatchError
from mcp_dispatch_store import DocumentMissing, DocumentStore

from precis.utils.coerce import to_int
from precis_pcb import needs
from precis_pcb.passive import parse_passive_description as parse_passive_description

#: What a catalogue call raises when its service is not set up: the
#: dispatcher's refusal with the code ``Unavailable`` and a hint naming
#: the setting. Help and calls that need no part still answer.
Unavailable = DispatchError


_LCSC_ID_RE = re.compile(r"[Cc](\d{3,8})")

#: A C-number embedded in a pasted product URL — ``…_C2655145.html``
#: (lcsc.com), ``…/C2655145`` (jlcpcb.com partdetail/urlSuffix),
#: ``?searchTxt=C2655145``. Alphanumeric boundaries (not ``\b`` — ``_``
#: is a word char) so ``RN60C9992FB14`` does not match.
_LCSC_URL_RE = re.compile(r"(?<![A-Za-z0-9])[Cc](\d{3,8})(?![A-Za-z0-9])")


def lcsc_id(raw: Any) -> str | None:
    """Canonical ``C<n>`` for an agent-supplied part id, or ``None``.

    Accepts a bare ``C…`` (any case) and a pasted LCSC/JLCPCB product URL —
    the C-number is extracted from the string; the URL is never fetched.
    Anything else returns ``None`` (callers keep their existing handling
    for non-C-number ids).

    Moved here from ``precis.pcb.rows`` when the pcb kind left the core
    (the part, datasheet and component kinds all canonicalise C-numbers)."""
    if raw is None:
        return None
    s = str(raw).strip()
    m = _LCSC_ID_RE.fullmatch(s)
    if m is not None:
        return f"C{m.group(1)}"
    m = _LCSC_URL_RE.search(s)
    return f"C{m.group(1)}" if m is not None else None


def _lcsc_number(raw: Any) -> str | None:
    """jlcparts stores the C-number as the integer ``lcsc`` (e.g. 25804) or the
    string ``C25804``. Normalise to the canonical ``C…`` form."""
    if raw is None:
        return None
    s = str(raw).strip().upper()
    if not s:
        return None
    return s if s.startswith("C") else f"C{s}"


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in ("1", "true", "yes", "basic", "preferred")


def _height_mm(extra: Any) -> float | None:
    """Best-effort height from the parametrics blob (often absent)."""
    if not isinstance(extra, dict):
        return None
    attrs = (
        extra.get("attributes") if isinstance(extra.get("attributes"), dict) else extra
    )
    for key in ("Height", "height", "Height(mm)", "Max Height"):
        val = attrs.get(key) if isinstance(attrs, dict) else None
        if val is None:
            continue
        num = "".join(c for c in str(val) if c.isdigit() or c in ".-")
        try:
            return float(num)
        except ValueError:
            continue
    return None


def normalize_jlcparts_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """Map one jlcparts row to our ``parts`` columns; ``None`` if no C-number.

    jlcparts column quirks handled: ``lcsc`` may be int or ``C…``; ``mfr`` is
    the *manufacturer part number* while ``manufacturer`` is the maker;
    ``basic``/``preferred`` are the Basic-vs-Extended signal; ``extra`` carries
    parametrics. Every dump row is JLCPCB-assemblable.
    """
    if "library_type" in row:  # source-db-v2 column set
        return normalize_jlcparts_v2_row(row)
    lcsc = _lcsc_number(row.get("lcsc") or row.get("lcsc_id") or row.get("C"))
    if lcsc is None:
        return None
    extra = row.get("extra") or row.get("params") or {}
    return {
        "lcsc": lcsc,
        "mfr": row.get("manufacturer") or row.get("mfr_name"),
        "mfr_part": row.get("mfr")
        or row.get("mfr_part")
        or row.get("manufacturer_part"),
        "description": row.get("description") or "",
        "jlcpcb_assemblable": True,  # the dump IS the JLCPCB assembly catalog
        "basic": _to_bool(row.get("basic")) or _to_bool(row.get("preferred")),
        "stock": to_int(row.get("stock")) or 0,
        "price": row.get("price"),  # JSON list of qty breaks → jsonb
        "package": row.get("package") or row.get("footprint"),
        "height_mm": _height_mm(extra),
        "params": extra if isinstance(extra, dict) else None,
        "datasheet_url": row.get("datasheet") or row.get("datasheet_url"),
    }


# v2 ``assembly_mode`` values that mean "JLCPCB places it by machine".
_V2_MACHINE_MODES = frozenset({"smtweld", "furnaceweld"})


def parse_v2_price(raw: Any) -> list[dict[str, Any]] | None:
    """v2 ``price`` text ``"1-49:0.0204,50-149:0.0168,5000-:0.0108"`` →
    the v1 qty-break list ``[{"qFrom":1,"qTo":49,"price":0.0204}, …]`` (open
    top break has ``qTo`` None). ``None`` for empty/unparseable."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    out: list[dict[str, Any]] = []
    for part in raw.split(","):
        rng, _, val = part.partition(":")
        lo, _, hi = rng.partition("-")
        try:
            out.append(
                {
                    "qFrom": int(lo),
                    "qTo": int(hi) if hi.strip() else None,
                    "price": float(val),
                }
            )
        except ValueError:
            return None
    return out or None


def normalize_jlcparts_v2_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """Map one ``jlc_components`` row (``source-db-v2``) to ``parts`` columns.

    * ``lcsc`` int → ``C<n>``; ``mfr`` → ``mfr_part``; ``manufacturer`` →
      ``mfr``; ``attributes`` (JSON text) → ``params``; ``price`` text →
      qty-break list (:func:`parse_v2_price`); ``stock`` → ``stock``.
    * ``basic`` = ``library_type == 'base'`` OR ``preferred = 1`` (same
      Basic-or-Preferred collapse as v1). Upstream marks Basic as ``base``,
      everything else ``expand``.
    * ``jlcpcb_assemblable`` = ``present = 1`` AND ``assembly_mode`` is a
      machine-placement mode (``smtWeld``/``furnaceWeld``). Deliberately NOT
      the dump's ``assembly`` column: on the 2026-10 dump it is 0 for
      all 753 SMT *preferred* parts (clearly assemblable) and 1 only for
      73k manual-weld THT rows, so it is not an assemblability flag. The
      other ~1.7M rows (manualWeld/THT, no mode) are kept but flagged
      ``False`` so the selector's hard filter skips them.
    * ``package``/``category``/``description``/``datasheet`` straight over;
      category rides in ``params`` under ``_category`` (``parts`` has no
      column for it).
    """
    lcsc = _lcsc_number(row.get("lcsc"))
    if lcsc is None:
        return None
    attrs = row.get("attributes")
    if isinstance(attrs, str):
        try:
            attrs = json.loads(attrs)
        except ValueError:
            attrs = None
    params: dict[str, Any] | None = attrs if isinstance(attrs, dict) else None
    category = " / ".join(c for c in (row.get("category"), row.get("subcategory")) if c)
    if category:
        params = {**(params or {}), "_category": category}
    mode = str(row.get("assembly_mode") or "").strip().lower()
    return {
        "lcsc": lcsc,
        "mfr": row.get("manufacturer") or None,
        "mfr_part": row.get("mfr") or None,
        "description": row.get("description") or "",
        "jlcpcb_assemblable": bool(to_int(row.get("present", 1)))
        and mode in _V2_MACHINE_MODES,
        "basic": str(row.get("library_type") or "").strip().lower() == "base"
        or bool(to_int(row.get("preferred"))),
        "stock": to_int(row.get("stock")) or 0,
        "price": parse_v2_price(row.get("price")),
        "package": row.get("package") or None,
        "height_mm": _height_mm(params),
        "params": params,
        "datasheet_url": row.get("datasheet") or None,
    }


def min_unit_price(price: Any) -> float | None:
    """Cheapest unit price across the qty breaks (jlcparts ``price`` JSON)."""
    if not isinstance(price, list):
        return None
    vals = []
    for brk in price:
        if isinstance(brk, dict) and brk.get("price") is not None:
            try:
                vals.append(float(brk["price"]))
            except (TypeError, ValueError):
                continue
    return min(vals) if vals else None


def has_no_buy(params: Any) -> bool:
    """The listing flags the part as not buyable
    (``params._lifecycle.no_buy`` — e.g. "This product is no longer
    manufactured."). Its price ladder is a listing placeholder, not a
    price (gr519681): C99xxxxxxx rows repeat identical ladders across
    unrelated ICs at stock 0, so callers must render ``—``, not the
    number."""
    if not isinstance(params, dict):
        return False
    lc = params.get("_lifecycle")
    return isinstance(lc, dict) and bool(lc.get("no_buy"))


_V2_COLUMNS = (
    "lcsc",
    "present",
    "category",
    "subcategory",
    "mfr",
    "package",
    "manufacturer",
    "library_type",
    "preferred",
    "description",
    "datasheet",
    "stock",
    "price",
    "attributes",
    "assembly_mode",
)


def jlcparts_format(conn: sqlite3.Connection) -> str:
    """``"v2"`` (``jlc_components`` / ``meta.format = source-db-v2``) or
    ``"v1"`` (legacy ``components``). Raises ``ValueError`` for neither."""
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "jlc_components" in tables:
        return "v2"
    if "components" in tables:
        return "v1"
    raise ValueError(
        "not a jlcparts dump: neither a 'jlc_components' (source-db-v2) nor a "
        f"'components' (v1) table (found: {sorted(tables)})"
    )


_SETUP = (
    "set PRECIS_PCB_JLCPARTS to the directory of your jlcparts download; "
    "see https://yaqwsx.github.io/jlcparts/"
)


def _not_set_up() -> DispatchError:
    return DispatchError(UNAVAILABLE, "pcb's parts catalogue is not set up", _SETUP)


def jlcparts_path() -> Path:
    directory = needs.jlcparts.value()
    if not directory:
        raise _not_set_up()
    return Path(directory).expanduser()


class _Snapshot(NamedTuple):
    path: Path
    inode: int
    modified_ns: int
    changed_ns: int


@contextmanager
def _connect(snapshot):
    try:
        uri = snapshot.path.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            yield conn
    except (sqlite3.Error, ValueError) as exc:
        raise _not_set_up() from exc


@lru_cache(maxsize=8)
def _schema(snapshot):
    with _connect(snapshot) as conn:
        v2 = jlcparts_format(conn) == "v2"
        table = "jlc_components" if v2 else "components"
        columns = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        return v2, table, columns


def _snapshot() -> _Snapshot:
    try:
        path = (jlcparts_path() / "cache.sqlite3").resolve()
        stat = path.stat()
        if not os.access(path, os.R_OK):
            raise _not_set_up()
        snapshot = _Snapshot(path, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns)
        _schema(snapshot)
        return snapshot
    except OSError as exc:
        raise _not_set_up() from exc


@lru_cache(maxsize=8)
def _live_rows(snapshot):
    """Live answers belong only to the download that was refreshed."""
    return {}


def _normalize(raw, v2):
    row = dict(raw)
    if v2:
        row.setdefault("library_type", "")
    else:
        for col in ("price", "extra"):
            if isinstance(row.get(col), str):
                try:
                    row[col] = json.loads(row[col])
                except ValueError:
                    pass
    return normalize_jlcparts_row(row)


def _lookup(snapshot, field, value):
    v2, table, columns = _schema(snapshot)
    # Column names only come from the normalizer's known aliases. Bind values,
    # including both SQLite representations of the supplier's numeric ID.
    if field == "lcsc":
        aliases = ("lcsc", "lcsc_id", "C")
        digits = value.removeprefix("C")
        numeric = int(digits) if re.fullmatch(r"[0-9]{1,18}", digits) else None
        values = (value, value.lower(), digits, numeric)
        predicate = '"{}" IN (?, ?, ?, ?)'
    elif field == "mfr_part":
        aliases = ("mfr", "mfr_part", "manufacturer_part")
        values = (value,)
        predicate = 'casefold("{}") = ?'
    else:
        aliases = ("package", "footprint")
        values = (value,)
        predicate = '"{}" = ?'
    clauses = [predicate.format(col) for col in aliases if col in columns]
    if not clauses:
        return []
    where = "(" + " OR ".join(clauses) + ")"
    if v2 and "present" in columns:
        where += " AND present = 1"
    select = ", ".join(c for c in _V2_COLUMNS if c in columns) if v2 else "*"
    with _connect(snapshot) as conn:
        if field == "mfr_part":
            conn.create_function(
                "casefold", 1, lambda s: s.casefold() if isinstance(s, str) else None
            )
        raw = conn.execute(
            f"SELECT {select} FROM {table} WHERE {where}", values * len(clauses)
        )
        return [row for r in raw if (row := _normalize(r, v2)) is not None]


@lru_cache(maxsize=2048)
def _download_part(snapshot, number):
    return next(
        (r for r in _lookup(snapshot, "lcsc", number) if r["lcsc"] == number), None
    )


def part(number: str) -> dict[str, Any] | None:
    snapshot = _snapshot()
    number = number.strip().upper()
    return deepcopy(
        _live_rows(snapshot).get(number) or _download_part(snapshot, number)
    )


def _matching(field, value):
    snapshot = _snapshot()
    rows = {r["lcsc"]: r for r in _lookup(snapshot, field, value)}
    rows.update(_live_rows(snapshot).copy())
    for number, row in rows.items():
        candidate = row.get(field)
        if field == "mfr_part" and isinstance(candidate, str):
            candidate = candidate.casefold()
        if candidate == value:
            yield number, row


def with_mpn(mpn: str) -> list[tuple[str, str]]:
    return [
        (n, row.get("mfr") or "") for n, row in _matching("mfr_part", mpn.casefold())
    ]


def in_package(package: str) -> list[tuple[str, Mapping[str, Any]]]:
    return [
        (n, deepcopy(row.get("params") or {}))
        for n, row in _matching("package", package)
    ]


def download_time() -> datetime:
    return datetime.fromtimestamp(_snapshot().modified_ns / 1e9, UTC)


def refresh(number: str) -> str:
    from precis_pcb import jlc_api, jlc_library
    from precis_pcb._http import VendorError

    snapshot = _snapshot()
    client = jlc_api.JlcApiClient()
    if not client.available:
        raise DispatchError(
            UNAVAILABLE,
            "live JLCPCB refresh is not set up",
            "set JLCPCB_APP_ID, JLCPCB_ACCESS_KEY and JLCPCB_SECRET_KEY for live "
            "JLCPCB refresh",
        )
    key = number.strip().upper()
    if not re.fullmatch(r"C[0-9]+", key):
        return "miss"
    try:
        row = client.component_info(key) or jlc_library.partdetail_lookup(key)
    except VendorError as exc:
        return f"error: {exc}"
    if row is None:
        return "miss"
    previous = _download_part(snapshot, key) or {}
    _live_rows(snapshot)[key] = {
        **previous,
        **{k: v for k, v in row.items() if v is not None},
        "refreshed_at": datetime.now(UTC).isoformat(),
    }
    return "hit"


def _footprint_name(number: str) -> str:
    if not isinstance(number, str) or not re.fullmatch(r"C[0-9]+", number):
        raise ValueError(f"expected a C-number, got {number!r}")
    return f"pcb-catalog/footprints/{number.lower()}.json"


def footprint(documents: DocumentStore, number: str) -> dict[str, Any] | None:
    _snapshot()
    try:
        name = _footprint_name(number)
    except ValueError:
        return None
    try:
        return documents.read_json(name)
    except DocumentMissing:
        return None


def put_footprint(
    documents: DocumentStore, number: str, data: Mapping[str, Any]
) -> None:
    _snapshot()
    name = _footprint_name(number)
    documents.write_json(name, dict(data), expect=documents.revision(name))
