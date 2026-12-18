#** *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#* ******************************************************************************


"""Fixes from the seventh Copilot review of PR #31: the master fetches
from the address it checked, never from a second lookup of the name."""

import json
import ipaddress
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from routes import federation_routes


class _Slave(BaseHTTPRequestHandler):
    seen_hosts = []

    def do_GET(self):
        _Slave.seen_hosts.append(self.headers.get("Host"))
        body = json.dumps({"slots": [{"id": 1}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def slave():
    server = HTTPServer(("127.0.0.1", 0), _Slave)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Slave.seen_hosts = []
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _rebinding(monkeypatch):
    """The name answers 127.0.0.1 (allowed in test mode) on the first
    lookup and the metadata address on every lookup after it."""
    lookups = []
    real = socket.getaddrinfo

    def lookup(host, *args, **kwargs):
        if host != "slave.example":
            return real(host, *args, **kwargs)
        lookups.append(host)
        address = "127.0.0.1" if len(lookups) == 1 else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return lookups


@pytest.mark.asyncio
async def test_the_fetch_uses_the_checked_address_not_a_second_lookup(monkeypatch, slave):
    lookups = _rebinding(monkeypatch)
    url = f"http://slave.example:{slave}"
    problem, address = await federation_routes.resolve_for_fetch(url)
    assert problem is None and address == "127.0.0.1"
    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await federation_routes.pinned_get(client, url, "/list_slots", address)
    assert response.status_code == 200 and response.json()["slots"] == [{"id": 1}]
    assert lookups == ["slave.example"]
    assert _Slave.seen_hosts == [f"slave.example:{slave}"]


@pytest.mark.asyncio
async def test_a_literal_address_is_not_looked_up(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("looked up"))
    assert await federation_routes.resolve_for_fetch("http://192.0.2.7:5000") == (None, "192.0.2.7")


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["::ffff:169.254.169.254", "::ffff:127.0.0.1"])
async def test_mapped_dns_answer_is_refused(monkeypatch, address):
    monkeypatch.setattr(federation_routes.Config, "MODE", "production")
    for flag in ("is_link_local", "is_loopback", "is_unspecified", "is_multicast"):
        monkeypatch.setattr(ipaddress.IPv6Address, flag, property(lambda self: False))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, 80, 0, 0))])
    problem, resolved = await federation_routes.resolve_for_fetch("http://slave.example:5000")
    assert problem and resolved is None


@pytest.mark.asyncio
async def test_https_keeps_the_host_name_for_tls(monkeypatch):
    seen = {}

    async def get(url, **kwargs):
        seen.update(url=url, **kwargs)

    client = type("C", (), {"get": staticmethod(get)})()
    await federation_routes.pinned_get(client, "https://slave.example", "/list_slots", "2001:db8::1")
    assert seen["url"] == "https://[2001:db8::1]/list_slots"
    assert seen["headers"] == {"Host": "slave.example"}
    assert seen["extensions"] == {"sni_hostname": "slave.example"}
    assert seen["follow_redirects"] is False
