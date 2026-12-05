"""gr493051: retry and response safety for the JLC POSTs. Mocks only — no
live JLC call, no live order creation."""

from __future__ import annotations

import re

import httpx
import pytest

from precis.vendor import jlc_api
from precis.vendor._http import (
    VendorError,
    reset_circuit,
)
from precis_pcb import jlc_order


@pytest.fixture(autouse=True)
def _reset_breaker():
    reset_circuit()
    yield
    reset_circuit()


@pytest.fixture
def creds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(jlc_api.APP_ID_SECRET, "test-app-id")
    monkeypatch.setenv(jlc_api.ACCESS_KEY_SECRET, "test-access-key")
    monkeypatch.setenv(jlc_api.SECRET_KEY_SECRET, "test-secret-key")


def test_client_200_with_failure_code_raises(creds):
    def send(method, path, headers, body):
        return httpx.Response(
            200,
            json={"code": 50001, "success": False, "message": "boom"},
            headers={"J-Trace-ID": "tr-1"},
        )

    client = jlc_api.JlcApiClient(send=send, sleep=lambda _s: None)
    with pytest.raises(VendorError) as ei:
        client.component_info("C1")
    assert ei.value.code == 50001
    assert ei.value.trace_id == "tr-1"


def test_create_order_not_retried_on_5xx(creds):
    calls: list[int] = []

    def send(method, path, headers, body):
        calls.append(1)
        return httpx.Response(502)

    client = jlc_order.JlcOrderClient(send=send, sleep=lambda _s: None)
    with pytest.raises(VendorError):
        client.create_order({"x": 1}, confirm=jlc_order.CONFIRM_ADD_TO_CART)
    assert len(calls) == 1


def test_upload_not_retried_on_read_timeout_but_retried_on_connect(creds):
    attempts: list[int] = []

    def upload(path, headers, meta_json, filename, blob):
        attempts.append(1)
        raise httpx.ReadTimeout("slow")

    client = jlc_order.JlcOrderClient(upload=upload, sleep=lambda _s: None)
    with pytest.raises(VendorError):
        client.upload_gerber("a.zip", b"zip")
    assert len(attempts) == 1

    attempts.clear()
    outcomes = [
        httpx.ConnectError("refused"),
        httpx.Response(200, json={"code": 200, "data": {"fileKey": "k1"}}),
    ]

    def upload2(path, headers, meta_json, filename, blob):
        attempts.append(1)
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    client = jlc_order.JlcOrderClient(upload=upload2, sleep=lambda _s: None)
    assert client.upload_gerber("a.zip", b"zip") == "k1"
    assert len(attempts) == 2


def test_signing_timestamp_is_seconds(creds):
    assert len(jlc_api.signing_timestamp()) == 10
    seen: list[str] = []

    def send(method, path, headers, body):
        m = re.search(r'timestamp="(\d+)"', headers["Authorization"])
        assert m is not None
        seen.append(m[1])
        return httpx.Response(200, json={"code": 200, "data": {}})

    jlc_api.JlcApiClient(send=send).component_info("C1")
    assert len(seen[0]) == 10
    assert not hasattr(jlc_api, "TIMESTAMP_SECONDS")


def test_order_client_signs_seconds(creds):
    seen: list[str] = []

    def send(method, path, headers, body):
        m = re.search(r'timestamp="(\d+)"', headers["Authorization"])
        assert m is not None
        seen.append(m[1])
        return httpx.Response(200, json={"code": 200, "data": {}})

    jlc_order.JlcOrderClient(send=send).order_detail("B1")
    assert len(seen[0]) == 10
