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


"""Fixes for the third round of PR #31 review comments: mode selection,
login throttling and exact passwords, email types, CORS from config,
allocations ending cleanly, returns under a running test, and the
allocation audit."""

import os

import pytest

import config as config_module
from auth import generate_token, ROLE_ENGINEER
from input_validation import ValidationError, validate_email
from models import AllocationHistory, AuditLog, Device, SessionLocal
from models import TestExecution as Execution

DEMO_PASSWORD = os.environ["XTS_DEMO_PASSWORD"]  # set per run by conftest
WRONG_PASSWORD = DEMO_PASSWORD + "-wrong"
SPACED = f"  {DEMO_PASSWORD}  "


def _headers(email, role=ROLE_ENGINEER):
    return {"Authorization": f"Bearer {generate_token(email, role)}"}


def _allocate(client, device_id, email):
    _, r = client.post("/allocate_slot", json={"user": {"email": email}, "slot": {"id": device_id},
                                               "duration": "1h"}, headers=_headers(email))
    assert r.status == 200, r.text


def _borrow(client, device_id, email):
    _, r = client.post("/borrow_slot", json={"user": {"email": email}, "slot": {"id": device_id},
                                             "duration": "1h"}, headers=_headers(email))
    assert r.status == 200, r.text


def _start_test(client, device_id, email):
    _, r = client.post("/start_test", json={"device_id": device_id, "test_name": "t"},
                       headers=_headers(email))
    assert r.status == 200, r.text


class TestModeSelection:
    @pytest.mark.parametrize("env,mode", [
        ({"XTS_ENV": "production"}, "production"),
        ({"XTS_MODE": "Testing"}, "test"),
        ({"XTS_MODE": "production", "XTS_ENV": "development"}, "production"),
        ({}, "development"),
    ])
    def test_mode_follows_the_same_selection_as_the_config_class(self, monkeypatch, env, mode):
        monkeypatch.delenv("XTS_MODE", raising=False)
        monkeypatch.delenv("XTS_ENV", raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert config_module._selected_mode() == mode
        expected = {"production": config_module.ProductionConfig, "test": config_module.TestingConfig,
                    "development": config_module.DevelopmentConfig}[mode]
        assert config_module.get_config() is expected


class TestLogin:
    def test_login_is_throttled_per_address(self, test_client):
        statuses = [test_client.post("/login", json={"email": "admin@example.com", "password": WRONG_PASSWORD})[1].status
                    for _ in range(11)]
        assert statuses[:10] == [401] * 10
        assert statuses[10] == 429

    def test_password_is_not_trimmed(self, monkeypatch):
        seen = {}
        monkeypatch.setattr("routes.auth_routes.authenticate_user",
                            lambda email, password: seen.setdefault("password", password) and None)
        from app import app
        _, r = app.test_client.post("/login", json={"email": "admin@example.com", "password": SPACED})
        assert r.status == 401
        assert seen["password"] == SPACED

    @pytest.mark.parametrize("value", [123, ["user@example.com"], {"a": 1}])
    def test_non_string_email_is_a_validation_error(self, value):
        with pytest.raises(ValidationError):
            validate_email(value)

    def test_login_with_non_string_email_is_400(self, test_client):
        _, r = test_client.post("/login", json={"email": 123, "password": WRONG_PASSWORD})
        assert r.status == 400


def test_cors_follows_the_active_config():
    import app as app_module
    assert app_module.active_config is config_module.config
    assert app_module.CORS_ORIGINS == [o.strip() for o in config_module.config.CORS_ORIGINS if o.strip()]
    # Production's default is a named origin, which the middleware now honours.
    assert "*" not in config_module.ProductionConfig.CORS_ORIGINS


class TestAllocationsEndCleanly:
    def test_admin_reset_closes_history_and_ends_the_test(self, test_client, sample_devices, auth_headers_admin):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        _start_test(test_client, device_id, "owner@example.com")
        _, r = test_client.post("/change_device_state", json={"device_id": device_id, "state": "resetting"},
                                headers=auth_headers_admin)
        assert r.status == 200, r.text
        session = SessionLocal()
        try:
            assert session.query(AllocationHistory).filter(AllocationHistory.end_time.is_(None)).count() == 0
            execution = session.query(Execution).one()
            assert execution.end_time is not None and execution.status == "aborted"
        finally:
            session.close()

    def test_admin_reset_of_a_borrowed_box_drops_the_borrow(self, test_client, sample_devices, auth_headers_admin):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        _borrow(test_client, device_id, "borrower@example.com")
        _, r = test_client.post("/change_device_state", json={"device_id": device_id, "state": "free"},
                                headers=auth_headers_admin)
        assert r.status == 200, r.text
        session = SessionLocal()
        try:
            device = session.get(Device, device_id)
            assert device.owner_email is None
            assert not (device.system_metrics or {}).get("borrow")
        finally:
            session.close()


class TestNoReturnUnderARunningTest:
    def _borrowed_and_testing(self, client, device_id):
        _allocate(client, device_id, "owner@example.com")
        _borrow(client, device_id, "borrower@example.com")
        _start_test(client, device_id, "borrower@example.com")

    def test_return_is_refused(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        self._borrowed_and_testing(test_client, device_id)
        _, r = test_client.post("/return_borrowed_slot", json={"user": {"email": "borrower@example.com"},
                                                               "slot": {"id": device_id}},
                                headers=_headers("borrower@example.com"))
        assert r.status == 409

    def test_release_is_refused(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        self._borrowed_and_testing(test_client, device_id)
        _, r = test_client.post("/deallocate_slot", json={"user": {"email": "borrower@example.com"},
                                                          "slot": {"id": device_id}},
                                headers=_headers("borrower@example.com"))
        assert r.status == 409


def test_no_match_allocation_is_not_audited(test_client, sample_devices):
    _, r = test_client.post("/allocate_slot", json={"user": {"email": "owner@example.com"},
                                                    "slot": {"platform": "no-such-platform"}},
                            headers=_headers("owner@example.com"))
    assert r.status == 200 and r.json.get("slots") == []
    session = SessionLocal()
    try:
        assert session.query(AuditLog).count() == 0
    finally:
        session.close()


def test_populate_database_runs_without_pythonpath(tmp_path):
    """test/populate_database.py works when run directly, from any folder."""
    import subprocess
    import sys as _sys
    from pathlib import Path as _Path
    from alembic import command
    from alembic.config import Config as _AlembicConfig
    root = _Path(__file__).resolve().parent.parent
    db = tmp_path / "seed.db"
    cfg = _AlembicConfig(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    from sqlalchemy import create_engine
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")
    eng.dispose()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(XTS_MODE="development", DB_TYPE="sqlite", SQLITE_DB_PATH=str(db), SQL_ECHO="false")
    result = subprocess.run([_sys.executable, str(root / "test" / "populate_database.py")],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-500:]
