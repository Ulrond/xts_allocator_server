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


"""Fixes from the fourth Copilot review of PR #31: blank secrets, borrowing
only held boxes, deleting released boxes, bad durations, adopting only a
matching schema, and expiring busy allocations."""

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import MetaData, create_engine

from app import expire_once
from auth import generate_token, ROLE_ENGINEER
from models import Base, Device, AllocationHistory
from routes.allocation_routes import parse_duration
from state_machine import DeviceState

ROOT = Path(__file__).resolve().parent.parent


def _headers(email, role=ROLE_ENGINEER):
    return {"Authorization": f"Bearer {generate_token(email, role)}"}


def _allocate(client, device_id, email):
    _, r = client.post("/allocate_slot", json={"user": {"email": email}, "slot": {"id": device_id},
                                               "duration": "1h"}, headers=_headers(email))
    assert r.status == 200, r.text


@pytest.mark.parametrize("value", ["", "   ", "\t"])
def test_production_refuses_a_blank_secret(value):
    env = {k: v for k, v in os.environ.items() if k not in ("XTS_ENV", "XTS_USERS_FILE")}
    env.update(XTS_MODE="production", JWT_SECRET_KEY=value, SQL_ECHO="false")
    code = "import auth; print(auth.check_startup_security())"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=60)
    assert "JWT_SECRET_KEY is not set" in out.stdout, out.stderr[-400:]


class TestBorrowOnlyHeldBoxes:
    @pytest.mark.parametrize("state", [DeviceState.BUSY.value, DeviceState.MAINTENANCE.value,
                                       DeviceState.OFFLINE.value])
    def test_unavailable_box_cannot_be_borrowed(self, test_client, db_session, sample_devices, state):
        device = db_session.get(Device, sample_devices[0].id)
        device.state, device.owner_email = state, "owner@example.com"
        db_session.commit()
        _, r = test_client.post("/borrow_slot", json={"user": {"email": "b@example.com"},
                                                     "slot": {"id": device.id}, "duration": "1h"},
                                headers=_headers("b@example.com"))
        assert r.status == 409


class TestDeleteSlot:
    def test_released_box_with_history_is_deleted(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        _, r = test_client.post("/deallocate_slot", json={"user": {"email": "owner@example.com"},
                                                         "slot": {"id": device_id}},
                                headers=_headers("owner@example.com"))
        assert r.status == 200, r.text
        _, r = test_client.post("/delete_slot", json={"slot_id": device_id},
                                headers=_headers("owner@example.com"))
        assert r.status == 200, r.text

    def test_held_box_is_not_deleted(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        _, r = test_client.post("/delete_slot", json={"slot_id": device_id},
                                headers=_headers("owner@example.com"))
        assert r.status == 409


@pytest.mark.parametrize("text_value", ["1e309h", "infh", "nanh", "-infh"])
def test_overflowing_durations_are_invalid(text_value):
    assert parse_duration(text_value) is None


def test_overflowing_duration_is_400(test_client, sample_devices):
    _, r = test_client.post("/allocate_slot", json={"user": {"email": "o@example.com"},
                                                   "slot": {"id": sample_devices[0].id},
                                                   "duration": "1e309h"},
                            headers=_headers("o@example.com"))
    assert r.status == 400


def test_login_works_without_asyncio_to_thread(test_client, monkeypatch):
    """Python 3.8 has no asyncio.to_thread; login must not need it."""
    import asyncio
    monkeypatch.delattr(asyncio, "to_thread", raising=False)
    _, r = test_client.post("/login", json={"email": "engineer@example.com",
                                            "password": os.environ["XTS_DEMO_PASSWORD"]})
    assert r.status == 200, r.text


def test_quick_start_uses_the_served_path():
    text_value = (ROOT / "allocator.xts").read_text()
    assert "/xts_allocator.xts" not in text_value
    assert "/allocator.xts" in text_value


def test_adopt_refuses_a_missing_unique_constraint(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("adopt", ROOT / "migrations" / "adopt.py")
    adopt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adopt)
    eng = create_engine(f"sqlite:///{tmp_path / 'u.db'}")
    # Today's schema, less the devices rack/slot uniqueness.
    copy = MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(copy)
    devices = copy.tables["devices"]
    devices.constraints = {c for c in devices.constraints if getattr(c, "name", None) != "uix_rack_slot"}
    copy.create_all(eng)
    with pytest.raises(SystemExit):
        adopt.adopt(eng, str(ROOT / "alembic.ini"))
    eng.dispose()


def test_expired_busy_allocation_is_reclaimed(db_session, sample_devices):
    device = db_session.get(Device, sample_devices[0].id)
    device.state, device.owner_email = DeviceState.BUSY.value, "owner@example.com"
    device.allocation_type = "temporary"
    device.allocation_expiry = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.add(AllocationHistory(device_id=device.id, email="owner@example.com",
                                     start_time=datetime.now(timezone.utc) - timedelta(hours=2)))
    db_session.commit()
    expired, _, _ = expire_once(db_session)
    db_session.commit()
    assert expired == 1
    assert db_session.get(Device, device.id).state == DeviceState.RESETTING.value
