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

"""Fixes from the PR #31 security review: the login decides who acts,
demo users stay out of production, federation needs an admin, and the
dashboard escapes what it shows."""

import os

import json
import ipaddress
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import auth
from auth import generate_token, ROLE_ENGINEER, ROLE_ADMIN
import config as config_module
from config import Config
from models import Device
from rate_limiter import client_ip, user_email_identifier
from routes.federation_routes import url_problem
from state_machine import DeviceState

DEMO_PASSWORD = os.environ["XTS_DEMO_PASSWORD"]  # set per run by conftest
WRONG_PASSWORD = DEMO_PASSWORD + "-wrong"

ROOT = Path(__file__).resolve().parent.parent


def _headers(email, role=ROLE_ENGINEER):
    return {"Authorization": f"Bearer {generate_token(email, role)}"}


@pytest.fixture
def owned_device(db_session, sample_devices):
    """A device allocated to owner@example.com."""
    device = db_session.query(Device).filter(Device.id == sample_devices[0].id).first()
    device.state = DeviceState.ALLOCATED.value
    device.owner_email = "owner@example.com"
    db_session.commit()
    return device.id


class TestLoginDecidesWhoActs:
    def test_engineer_cannot_release_another_users_slot(self, test_client, owned_device, auth_headers_engineer):
        _, response = test_client.post("/deallocate_slot", json={
            "user": {"email": "owner@example.com", "username": "owner"},
            "slot": {"id": owned_device},
        }, headers=auth_headers_engineer)
        assert response.status == 403

    def test_owner_can_release_their_slot(self, test_client, owned_device):
        _, response = test_client.post("/deallocate_slot", json={
            "user": {"email": "owner@example.com", "username": "owner"},
            "slot": {"id": owned_device},
        }, headers=_headers("owner@example.com"))
        assert response.status == 200

    def test_admin_can_release_for_the_owner(self, test_client, owned_device, auth_headers_admin):
        _, response = test_client.post("/deallocate_slot", json={
            "user": {"email": "owner@example.com", "username": "owner"},
            "slot": {"id": owned_device},
        }, headers=auth_headers_admin)
        assert response.status == 200

    def test_start_test_without_user_email_checks_the_login(self, test_client, owned_device, auth_headers_engineer):
        _, response = test_client.post("/start_test", json={
            "device_id": owned_device, "test_name": "smoke",
        }, headers=auth_headers_engineer)
        assert response.status == 403

    def test_end_test_only_by_the_owner(self, test_client, owned_device, auth_headers_engineer):
        owner = _headers("owner@example.com")
        _, response = test_client.post("/start_test", json={
            "device_id": owned_device, "test_name": "smoke",
        }, headers=owner)
        assert response.status == 200
        _, response = test_client.post("/end_test", json={"device_id": owned_device},
                                       headers=auth_headers_engineer)
        assert response.status == 403
        _, response = test_client.post("/end_test", json={"device_id": owned_device}, headers=owner)
        assert response.status == 200

    def test_allocate_permanent_needs_a_login(self, test_client, sample_devices):
        _, response = test_client.post("/allocate_permanent", json={
            "user": {"email": "owner@example.com"}, "slot": {"id": sample_devices[0].id},
        })
        assert response.status == 401


class TestRateLimitIdentity:
    def _request(self, ctx_user=None, headers=None, ip="203.0.113.9"):
        return SimpleNamespace(ctx=SimpleNamespace(user=ctx_user) if ctx_user else SimpleNamespace(),
                               headers=headers or {}, ip=ip, json={"user": {"email": "someone@else"}})

    def test_keyed_on_the_login_not_the_body(self):
        assert user_email_identifier(self._request({"email": "me@example.com"})) == "user:me@example.com"

    def test_forwarded_for_ignored_unless_trusted(self, monkeypatch):
        request = self._request(headers={"X-Forwarded-For": "198.51.100.1"})
        monkeypatch.delenv("XTS_TRUST_PROXY", raising=False)
        assert client_ip(request) == "203.0.113.9"
        monkeypatch.setenv("XTS_TRUST_PROXY", "true")
        assert client_ip(request) == "198.51.100.1"


class TestUsers:
    def test_demo_users_refused_in_production(self, monkeypatch):
        monkeypatch.setattr(Config, "MODE", "production")
        monkeypatch.delenv("XTS_USERS_FILE", raising=False)
        assert auth.authenticate_user("admin@example.com", DEMO_PASSWORD) is None

    def test_users_file_with_hashed_passwords(self, monkeypatch, tmp_path):
        users = tmp_path / "users.json"
        users.write_text(json.dumps({"lead@example.com": {
            "password_hash": auth.hash_password(DEMO_PASSWORD, iterations=1000),
            "role": ROLE_ADMIN, "name": "Lead"}}))
        monkeypatch.setattr(Config, "MODE", "production")
        monkeypatch.setenv("XTS_USERS_FILE", str(users))
        assert auth.authenticate_user("lead@example.com", DEMO_PASSWORD)["role"] == ROLE_ADMIN
        assert auth.authenticate_user("lead@example.com", WRONG_PASSWORD) is None

    def test_production_refuses_unset_secret_and_no_users(self, monkeypatch):
        monkeypatch.setattr(Config, "MODE", "production")
        monkeypatch.setattr(config_module, "JWT_SECRET_FROM_ENV", False)
        monkeypatch.delenv("XTS_USERS_FILE", raising=False)
        problems = auth.check_startup_security()
        assert any("JWT_SECRET_KEY" in p for p in problems)
        assert any("XTS_USERS_FILE" in p for p in problems)

    def test_development_starts_as_before(self, monkeypatch):
        monkeypatch.setattr(Config, "MODE", "development")
        assert auth.check_startup_security() == []


class TestFederation:
    def test_register_needs_a_login(self, test_client):
        _, response = test_client.post("/register", json={"name": "s", "url": "http://192.0.2.5:5000"})
        assert response.status == 401

    def test_register_needs_an_admin(self, test_client, auth_headers_engineer):
        _, response = test_client.post("/register", json={"name": "s", "url": "http://192.0.2.5:5000"},
                                       headers=auth_headers_engineer)
        assert response.status == 403

    @pytest.mark.parametrize("url", [
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data",
        "http://user:pw@192.0.2.5",
        "http://metadata.google.internal",
        "http://192.0.2.5/?x=1",
    ])
    def test_unsafe_urls_refused(self, url):
        assert url_problem(url)

    def test_loopback_refused_in_production(self, monkeypatch):
        monkeypatch.setattr(Config, "MODE", "production")
        assert url_problem("http://127.0.0.1:5000")
        assert url_problem("http://localhost:5000")

    @pytest.mark.parametrize("address", [
        "::ffff:169.254.169.254", "::ffff:127.0.0.1",
        "::ffff:0.0.0.0", "::ffff:224.0.0.1",
    ])
    def test_mapped_address_rejected_on_register(
            self, test_client, auth_headers_admin, monkeypatch, address):
        monkeypatch.setattr(Config, "MODE", "production")
        monkeypatch.setattr(auth, "check_startup_security", lambda: [])
        for flag in ("is_link_local", "is_loopback", "is_unspecified", "is_multicast"):
            monkeypatch.setattr(ipaddress.IPv6Address, flag, property(lambda self: False))
        _, response = test_client.post("/register",
            json={"name": "mapped", "url": f"http://[{address}]:5000"},
            headers=auth_headers_admin)
        assert response.status == 400

    def test_mapped_loopback_allowed_in_test_mode(self, monkeypatch):
        monkeypatch.setattr(Config, "MODE", "test")
        assert url_problem("http://[::ffff:127.0.0.1]:5000") is None
        assert url_problem("http://[::ffff:169.254.169.254]:5000")

    def test_mapped_lab_address_allowed_in_production(self, monkeypatch):
        monkeypatch.setattr(Config, "MODE", "production")
        assert url_problem("http://[::ffff:192.0.2.5]:5000") is None

    def test_lab_address_accepted(self):
        assert url_problem("http://192.0.2.5:5000") is None


def test_dashboard_escapes_device_values():
    """Every device value written into the card HTML goes through esc()."""
    page = (ROOT / "templates" / "dashboard.html").read_text()
    card = page[page.index("devices.map(device =>"):page.index(".join('')", page.index("devices.map(device =>"))]
    raw = [m for m in re.findall(r"\$\{([^}]*device\.[a-z_A-Z]+[^}]*)\}", card)
           if not re.match(r"\s*(esc|stateClass|Number)\(", m) and "?" not in m
           and "toLocaleString" not in m]
    assert raw == []
