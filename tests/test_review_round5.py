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


"""Fixes from the fifth Copilot review of PR #31."""

import os
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import Config
from input_validation import ValidationError, validate_integer
from routes import federation_routes
from routes.export_routes import _build_rack_config

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("value", [True, False])
def test_booleans_are_not_integers(value):
    with pytest.raises(ValidationError):
        validate_integer(value, "device_id", min_value=0)


def test_true_is_not_device_1(test_client, sample_devices, auth_headers_engineer):
    _, r = test_client.post("/start_test", json={"device_id": True, "test_name": "smoke"},
                            headers=auth_headers_engineer)
    assert r.status == 400


def _device(id, slot):
    rack = SimpleNamespace(name="Rack1", description=None)
    return SimpleNamespace(id=id, slot_name=slot, rack=rack, rack_id=1, host_ipv4="192.0.2.1",
                           description=None, platform="p")


class _Req:
    args = {}
    host = "localhost:5000"


def test_colliding_slot_names_are_both_exported():
    rack = _build_rack_config([_device(1, "Slot 1"), _device(2, "slot_1"), _device(3, "name")], _Req())
    slots = rack["rackConfig"]["Rack1"]
    assert slots["slot_1"]["name"] == "Slot 1"
    assert slots["slot_1_2"]["name"] == "slot_1"
    assert slots["name"] == "Rack1" and slots["name_3"]["name"] == "name"


def _resolves_to(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))])


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["169.254.169.254", "0.0.0.0", "224.0.0.1"])
async def test_a_name_pointing_at_a_forbidden_address_is_refused(monkeypatch, address):
    _resolves_to(monkeypatch, address)
    assert await federation_routes.fetch_problem("http://slave.example:5000")


@pytest.mark.asyncio
async def test_a_name_pointing_at_loopback_is_refused_in_production(monkeypatch):
    _resolves_to(monkeypatch, "127.0.0.1")
    monkeypatch.setattr(Config, "MODE", "production")
    assert await federation_routes.fetch_problem("http://slave.example:5000")


@pytest.mark.asyncio
async def test_a_lab_name_is_fetched(monkeypatch):
    _resolves_to(monkeypatch, "192.0.2.7")
    assert await federation_routes.fetch_problem("http://slave.example:5000") is None


def test_proxy_refuses_a_name_that_now_points_at_metadata(test_client, auth_headers_admin, monkeypatch):
    _, reg = test_client.post("/register", json={"name": "s1", "url": "http://slave.example:5000"},
                              headers=auth_headers_admin)
    assert reg.status in (200, 201), reg.text
    _resolves_to(monkeypatch, "169.254.169.254")
    _, r = test_client.get(f"/servers/{reg.json['server_id']}/devices")
    assert r.status == 400


def test_tests_use_the_run_database():
    from models import engine
    assert engine.url.database == os.environ["SQLITE_DB_PATH"]
    assert os.path.basename(engine.url.database) != "xts_allocator.db"


def test_run_sh_never_prompts_without_a_terminal_or_for_postgresql():
    script = (ROOT / "run.sh").read_text()
    body = script[script.index("setup_database() {"):script.index("\n}\n", script.index("setup_database() {"))]
    assert '[ "${DB_TYPE}" = "sqlite" ] && [ ! -f "${DB_FILE}" ]' in body
    assert "[ -t 0 ]" in body
    start = script.index("# The database config.py will use")
    block = script[start:script.index("\nfi\n", start) + 4]
    def resolved(**env):
        env.update(PATH=os.environ["PATH"], SCRIPT_DIR=str(ROOT))
        return subprocess.run(["bash", "-c", block + 'echo "$DB_TYPE|$DB_FILE"'], capture_output=True,
                              text=True, env=env).stdout.strip()
    assert resolved(XTS_MODE="development", SQLITE_DB_PATH="/srv/x.db") == "sqlite|/srv/x.db"
    assert resolved(XTS_MODE="production") == "postgresql|"
