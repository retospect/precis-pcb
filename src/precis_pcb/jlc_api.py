"""Signed JLCPCB detail requests and shared transport for PCB orders."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from precis.utils.coerce import to_int
from precis.utils.rate_limit import acquire
from precis_pcb import needs
from precis_pcb._http import (
    DEFAULT_POLICY,
    TRACE_ID_HEADER,
    Policy,
    VendorError,
    check_envelope,
    with_backoff,
)

if TYPE_CHECKING:
    import httpx

    #: One raw wire send: method + path + headers (Authorization already
    #: set) + pre-serialized body → the response. Swappable in tests so the
    #: client can be exercised with zero network and no real ``httpx.Client``.
    SendFn = Callable[[str, str, dict[str, str], str], httpx.Response]

#: The Open API host. Fixed, never agent-supplied — see module docstring.
HOST = "https://open.jlcpcb.com"

#: Bound the number of live requests made by a single availability view.
_LIVE_BATCH_MAX = 12
#: Lookup by LCSC code. ``getComponentInfos`` is the paged bulk walk and
#: ignores a ``componentCodes`` filter (the first row came back C1002 for a
#: C2128 probe); this endpoint takes ``{"componentCodes": ["C2040"]}``.
COMPONENT_DETAIL_PATH = "/overseas/openapi/component/getComponentDetailByCode"

# Environment variables for signed requests.
APP_ID_SECRET = needs.jlcpcb_app_id.variable
ACCESS_KEY_SECRET = needs.jlcpcb_access_key.variable
SECRET_KEY_SECRET = needs.jlcpcb_secret_key.variable

_REQUEST_TIMEOUT_S = 30.0

#: ``external_rate_limits`` row pacing the Open API (jlc_api + jlc_order).
_RATE_PROVIDER = "jlcpcb"


def signing_timestamp() -> str:
    """Now as the ``timestamp`` signing field, in **seconds**.

    JLC's signature docs (api.jlcpcb.com/docs/api-request-signature) say
    seconds. The client sent milliseconds until 2026-10-16, which JLC
    answers with HTTP 500 "unknown error" -- the "outage since 10-07"
    (gr464537, gr481902, gr493051). Verified live 2026-10-16 19:21Z: ms ->
    500, seconds -> 200 with componentInfos. No opt-out.
    """
    return str(int(time.time()))


class JlcPermissionError(VendorError):
    """403 from JLCPCB: signature verified, console scope not granted.

    The single highest-value error message in this file — it exists so a
    403 reads as "go grant the Components scope in the console" instead of
    tempting someone to re-litigate the HMAC signing.
    """


@dataclass(frozen=True, repr=False)
class Credentials:
    app_id: str
    access_key: str
    secret_key: str


def credentials() -> Credentials | None:
    """The credentials for one client, resolved together at construction."""
    app_id = needs.jlcpcb_app_id.value()
    access = needs.jlcpcb_access_key.value()
    secret = needs.jlcpcb_secret_key.value()
    if app_id and access and secret:
        return Credentials(app_id, access, secret)
    return None


def sign_request(
    secret_key: str, *, method: str, path: str, timestamp: str, nonce: str, body: str
) -> str:
    """The exact JLCPCB signature — spike-verified, do not re-derive:
    ``base64(HMAC-SHA256(secret_key, "{METHOD}\\n{path}\\n{timestamp}\\n{nonce}\\n{body}\\n"))``.
    """
    string_to_sign = f"{method}\n{path}\n{timestamp}\n{nonce}\n{body}\n"
    digest = hmac.new(
        secret_key.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def _authorization_header(
    creds: Credentials, *, method: str, path: str, body: str, timestamp: str, nonce: str
) -> str:
    signature = sign_request(
        creds.secret_key,
        method=method,
        path=path,
        timestamp=timestamp,
        nonce=nonce,
        body=body,
    )
    return (
        f'JOP appid="{creds.app_id}",accesskey="{creds.access_key}",'
        f'timestamp="{timestamp}",nonce="{nonce}",signature="{signature}"'
    )


def _default_send(
    method: str, path: str, headers: dict[str, str], body: str
) -> httpx.Response:
    """Real transport: a fixed-host client via :func:`http_client`, sent
    through :func:`safe_stream`. The body is pre-serialized by the caller
    (not httpx's ``json=``) so the bytes we sign are exactly the bytes on
    the wire — no risk of a signature/body mismatch from a differing JSON
    serialization. ``resp.read()`` buffers the body before the client
    context closes, so the returned response stays usable."""
    from precis.utils.http import http_client
    from precis.utils.safe_fetch import safe_stream

    with http_client(timeout=_REQUEST_TIMEOUT_S) as client:
        with safe_stream(
            client, method, f"{HOST}{path}", headers=headers, content=body
        ) as resp:
            resp.read()
            return resp


def _extract_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Pull the component list out of a response envelope, tolerant of the
    wrapper-key variations common to this API family (``data``/``result``
    nesting one level around the actual list)."""
    for key in (
        "componentInfos",
        "componentDetailResponseVOList",
        "list",
        "rows",
        "data",
        "result",
    ):
        val = data.get(key)
        if isinstance(val, list):
            return val
        if isinstance(val, dict):
            nested = _extract_rows(val)
            if nested:
                return nested
    return []


def _lcsc_number(raw: Any) -> str | None:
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


def normalize_api_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """Map one JLCPCB Open API component row to the same ``parts`` columns
    :func:`precis_pcb.catalog.normalize_jlcparts_row` produces, so
    :meth:`precis.store._pcb_ops.PcbMixin.parts_import` accepts either
    source's rows unchanged. ``None`` when the row carries no C-number.
    """
    lcsc = _lcsc_number(
        # ``lcscPart`` is the bulk-walk (getComponentInfos) spelling, seen in
        # the live probe 2026-10-18 (gr494906); the rest are the detail /
        # listing spellings.
        row.get("lcscPart")
        or row.get("componentCode")
        or row.get("lcscCode")
        or row.get("lcsc")
        or row.get("C")
    )
    if lcsc is None:
        return None
    return {
        "lcsc": lcsc,
        "mfr": row.get("manufacturer") or row.get("manufacturerName"),
        "mfr_part": row.get("mfrPart")
        or row.get("mfrPartNumber")
        or row.get("componentModel")
        or row.get("mfr_part"),
        "description": row.get("description") or row.get("componentName") or "",
        "jlcpcb_assemblable": True,  # every row this endpoint returns is
        "basic": _to_bool(row.get("basic"))
        or _to_bool(row.get("preferred"))
        # ``componentLibraryType`` is the bulk-walk/listing spelling;
        # ``getComponentDetailByCode`` rows call the same field
        # ``libraryType`` (probed live 2026-10-17: {"libraryType":
        # "base"}, no basic/preferred keys — without this mapping every
        # detail refresh wrote basic=false over a true flag, gr495286).
        or str(row.get("componentLibraryType") or row.get("libraryType") or "")
        .strip()
        .lower()
        == "base",
        "stock": to_int(row.get("stockCount") or row.get("stock")) or 0,
        "price": row.get("componentPrices") or row.get("price"),
        "package": row.get("componentSpecificationEn")
        or row.get("componentSpecification")
        or row.get("package"),
        "height_mm": None,  # not carried by this endpoint; the footprint
        # cache / dump remain the source for physical dimensions.
        "params": None,
        "datasheet_url": row.get("datasheet")
        or row.get("dataManualUrl")
        or row.get("datasheet_url"),
    }


class JlcApiClient:
    """Signed component detail requests. Tests inject a wire transport."""

    def __init__(
        self,
        *,
        send: SendFn | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.monotonic,
        pace: Callable[[str], object] = acquire,
    ) -> None:
        self._creds = credentials()
        self._send = send or _default_send
        self._sleep = sleep
        self._now = now
        #: Fleet-wide pacing (``external_rate_limits`` row ``jlcpcb``), taken
        #: before every wire attempt, retries included. Injected in tests.
        self._pace = pace

    @property
    def available(self) -> bool:
        """True iff all three credentials resolved at construction time."""
        return self._creds is not None

    def _roundtrip(
        self,
        thunk: Callable[[], httpx.Response],
        *,
        policy: Policy,
        idempotent: bool = True,
    ) -> httpx.Response:
        """Run one prepared send through :func:`with_backoff`; translate a
        403 into :class:`JlcPermissionError` (see module docstring). Split
        from :meth:`_call` so :mod:`precis.pcb.jlc_order`'s upload path —
        which signs a ``meta`` form field instead of the JSON body — gets
        the identical retry/permission behaviour instead of a copy."""

        def _paced() -> httpx.Response:
            self._pace(_RATE_PROVIDER)
            return thunk()

        try:
            return with_backoff(
                _paced,
                service="jlcpcb",
                policy=policy,
                sleep=self._sleep,
                now=self._now,
                idempotent=idempotent,
            )
        except VendorError as exc:
            if exc.status == 403:
                raise JlcPermissionError(
                    "jlcpcb",
                    "API insufficient permissions (HTTP 403) — the request "
                    "signature is valid, but this app has not been granted "
                    "the scope this endpoint needs (Components for "
                    "/component/*, PCB for /pcb/*). This is a human action "
                    "in the JLCPCB Open API console (grant the scope for "
                    "this app), not an engineering problem — do not "
                    "re-debug the signing code. Retry once the scope is "
                    "granted.",
                    status=403,
                ) from exc
            raise

    @staticmethod
    def _finish(resp: httpx.Response, path: str) -> dict[str, Any]:
        """The post-wire half of :meth:`_call`: status gate + JSON decode."""
        if resp.status_code != 200:
            raise VendorError(
                "jlcpcb",
                f"HTTP {resp.status_code} from {path}",
                status=resp.status_code,
                trace_id=resp.headers.get(TRACE_ID_HEADER),
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise VendorError("jlcpcb", f"non-JSON response from {path}") from exc
        if not isinstance(data, dict):
            return {}
        return check_envelope("jlcpcb", data, resp, path)

    def _call(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        policy: Policy,
        idempotent: bool = True,
    ) -> dict[str, Any]:
        """Sign + send one JSON POST through :func:`with_backoff`; return
        the decoded body. Raises :class:`JlcPermissionError` on 403 (see
        module docstring) and lets any other :class:`VendorError`/
        :class:`VendorUnavailable` propagate as-is."""
        creds = self._creds
        if creds is None:  # not an assert — asserts vanish under -O
            raise VendorError("jlcpcb", "no credentials; check .available first")
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True)

        def _thunk() -> httpx.Response:
            timestamp = signing_timestamp()
            nonce = uuid.uuid4().hex
            headers = {
                "Content-Type": "application/json",
                "Authorization": _authorization_header(
                    creds,
                    method="POST",
                    path=path,
                    body=body,
                    timestamp=timestamp,
                    nonce=nonce,
                ),
            }
            return self._send("POST", path, headers, body)

        resp = self._roundtrip(_thunk, policy=policy, idempotent=idempotent)
        return self._finish(resp, path)

    def component_info(self, lcsc: str) -> dict[str, Any] | None:
        """One C-number's live existence/stock/price/basic-vs-extended —
        the "in stock now" check at part-selection time, as opposed to
        dump-age stock. ``None`` when credentials are absent (caller falls
        back to the community dump) or the part isn't found."""
        if self._creds is None:
            return None
        data = self._call(
            COMPONENT_DETAIL_PATH, {"componentCodes": [lcsc]}, policy=DEFAULT_POLICY
        )
        want = _lcsc_number(lcsc)
        for raw in _extract_rows(data):
            norm = normalize_api_row(raw)
            if norm is not None and norm["lcsc"] == want:
                return norm
        return None
