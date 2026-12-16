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


"""Fixes from the eighth Copilot review of PR #31: a fetch never falls
back to its own lookup, and a box left in testing with no test running
still has its allocation expire."""

import socket
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import expire_once
from models import AllocationHistory, Device, TestExecution
from routes import federation_routes
from state_machine import DeviceState


@pytest.mark.asyncio
async def test_a_name_that_does_not_resolve_is_a_problem(monkeypatch):
    def fail(*args, **kwargs):
        raise socket.gaierror("no such name")
    monkeypatch.setattr(socket, "getaddrinfo", fail)
    problem, address = await federation_routes.resolve_for_fetch("http://slave.example:5000")
    assert problem and "does not resolve" in problem and address is None


@pytest.mark.asyncio
async def test_a_name_with_no_addresses_is_a_problem(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    problem, address = await federation_routes.resolve_for_fetch("http://slave.example:5000")
    assert problem and address is None


@pytest.mark.asyncio
async def test_a_fetch_without_a_checked_address_never_looks_the_name_up():
    sent = []
    transport = httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ValueError):
            await federation_routes.pinned_get(client, "http://slave.example:5000", "/list_slots", None)
    assert sent == []


def _expired_testing_box(db_session, device_id):
    device = db_session.get(Device, device_id)
    device.state, device.owner_email = DeviceState.TESTING.value, "owner@example.com"
    device.allocation_type = "temporary"
    device.allocation_expiry = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.add(AllocationHistory(device_id=device.id, email="owner@example.com",
                                     start_time=datetime.now(timezone.utc) - timedelta(hours=2)))
    db_session.commit()
    return device


def test_an_expired_testing_box_with_no_test_is_reclaimed(db_session, sample_devices):
    device = _expired_testing_box(db_session, sample_devices[0].id)
    expired, _, _ = expire_once(db_session)
    db_session.commit()
    assert expired == 1
    assert db_session.get(Device, device.id).state == DeviceState.RESETTING.value


def test_an_expired_testing_box_with_a_test_running_is_left_to_the_test_check(db_session, sample_devices):
    device = _expired_testing_box(db_session, sample_devices[0].id)
    db_session.add(TestExecution(device_id=device.id, test_name="t",
                                 start_time=datetime.now(timezone.utc),
                                 last_heartbeat=datetime.now(timezone.utc)))
    db_session.commit()
    expired, _, timed_out = expire_once(db_session)
    db_session.commit()
    assert (expired, timed_out) == (0, 0)
    assert db_session.get(Device, device.id).state == DeviceState.TESTING.value


@pytest.mark.parametrize("stuck_state", [DeviceState.TESTING.value, DeviceState.BUSY.value])
def test_a_borrow_ending_with_no_test_returns_the_box_allocated(test_client, sample_devices, as_user,
                                                                  stuck_state):
    from auth import ROLE_ENGINEER, generate_token
    from models import SessionLocal
    device_id = sample_devices[0].id
    _, r = test_client.post("/allocate_permanent", json={"user": {"email": "owner@example.com"},
                                                         "slot": {"id": device_id}},
                            headers=as_user("owner@example.com"))
    assert r.status == 200
    borrower = {"Authorization": f"Bearer {generate_token('borrower@example.com', ROLE_ENGINEER)}"}
    _, r = test_client.post("/borrow_slot", json={"user": {"email": "borrower@example.com"},
                                                  "slot": {"id": device_id}, "duration": "1m"},
                            headers=borrower)
    assert r.status == 200, r.text
    session = SessionLocal()
    try:
        session.get(Device, device_id).state = stuck_state  # moved by hand, no test started
        session.commit()
        _, returned, _ = expire_once(session, datetime.now(timezone.utc) + timedelta(minutes=5))
        session.commit()
        device = session.get(Device, device_id)
        assert returned == 1
        assert (device.owner_email, device.allocation_type, device.state) == \
            ("owner@example.com", "permanent", DeviceState.ALLOCATED.value)
    finally:
        session.close()
