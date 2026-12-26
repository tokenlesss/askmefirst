"""Tests often talk to a web service that isn't there. Nothing happens, so nothing is asked."""

from __future__ import annotations

import asyncio
import http.server
import threading
import urllib.request

import httpx
import pytest
import requests

import askmefirst

URL = "https://api.example.com/things/1"


@pytest.fixture(autouse=True)
def still_asks_for_real_ones(owner):
    yield
    assert not owner.asked
    owner.says = False
    for call in (requests.delete, httpx.delete):
        askmefirst.on(answer=owner)
        with pytest.raises(askmefirst.NotApproved):
            call(URL)
    assert owner.questions == ["Delete /things/1 at api.example.com"] * 2


def test_responses():
    responses = pytest.importorskip("responses")
    with responses.RequestsMock() as pretend:
        pretend.delete(URL)
        assert requests.delete(URL).status_code == 200


def test_requests_mock():
    with pytest.importorskip("requests_mock").Mocker() as pretend:
        pretend.delete(URL)
        assert requests.delete(URL).status_code == 200


def test_respx():
    respx = pytest.importorskip("respx")
    with respx.mock:
        respx.delete(URL).respond(204)
        assert httpx.delete(URL).status_code == 204


def test_httpx_transports():
    pretend = httpx.MockTransport(lambda request: httpx.Response(204))
    assert httpx.Client(transport=pretend).delete(URL).status_code == 204

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def visit() -> int:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
            return (await client.delete(URL)).status_code

    assert asyncio.run(visit()) == 204


def test_starlette_test_client():
    testclient = pytest.importorskip("starlette.testclient")

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    assert testclient.TestClient(app).delete("/things/1").status_code == 204


def test_a_web_server_of_this_run(owner):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_DELETE(self) -> None:
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    request = urllib.request.Request(f"http://localhost:{server.server_port}/things/1", method="DELETE")
    assert urllib.request.urlopen(request).status == 204
    assert not owner.asked
    server.shutdown()
    server.server_close()
    owner.says = False
    with pytest.raises(askmefirst.NotApproved):  # whoever listens there now, it isn't this run
        urllib.request.urlopen(request)
    assert owner.questions == ["Delete /things/1 at localhost"]
    owner.asked.clear()
