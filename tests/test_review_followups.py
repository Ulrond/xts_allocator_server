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

"""Fixes for the remaining PR #31 review threads: atomic state changes,
expiry and borrow lifecycle, validation, portable metrics, per-endpoint
rate limits, audit wiring and the seed script."""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.dialects import postgresql, sqlite

from app import expire_once
from auth import generate_token, ROLE_ENGINEER
from models import AllocationHistory, AuditLog, Device, Rack, SessionLocal
from models import TestExecution as Execution
from rate_limiter import RateLimiter
from routes.health_routes import minutes_between
from state_machine import DeviceState, transition_device

ROOT = Path(__file__).resolve().parent.parent


def _headers(email, role=ROLE_ENGINEER):
    return {"Authorization": f"Bearer {generate_token(email, role)}"}


def _allocate(client, device_id, email, duration="1h"):
    _, r = client.post("/allocate_slot", json={"user": {"email": email}, "slot": {"id": device_id},
                                               "duration": duration}, headers=_headers(email))
    assert r.status == 200, r.text
    return r.json


def _borrow(client, device_id, email, duration="1h"):
    _, r = client.post("/borrow_slot", json={"user": {"email": email}, "slot": {"id": device_id},
                                             "duration": duration}, headers=_headers(email))
    assert r.status == 200, r.text
    return r.json


class TestStateChangesAreAtomic:
    def test_transition_does_not_commit(self, sample_devices):
        session = SessionLocal()
        try:
            device = session.get(Device, sample_devices[0].id)
            ok, _ = transition_device(device, DeviceState.MAINTENANCE.value, session)
            assert ok
            session.rollback()
            assert session.get(Device, device.id).state == DeviceState.FREE.value
        finally:
            session.close()

    def test_change_device_state_is_saved(self, test_client, sample_devices, auth_headers_admin):
        _, r = test_client.post("/change_device_state", json={"device_id": sample_devices[0].id,
                                                              "state": "maintenance"},
                                headers=auth_headers_admin)
        assert r.status == 200
        session = SessionLocal()
        try:
            assert session.get(Device, sample_devices[0].id).state == "maintenance"
        finally:
            session.close()


class TestExpiryWorker:
    def _run(self, now=None):
        session = SessionLocal()
        try:
            result = expire_once(session, now)
            session.commit()
            return result
        finally:
            session.close()

    def test_expiry_closes_the_allocation_history(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com", "1m")
        assert self._run(datetime.now(timezone.utc) + timedelta(minutes=5))[0] == 1
        session = SessionLocal()
        try:
            record = session.query(AllocationHistory).filter_by(device_id=device_id).one()
            assert record.end_time is not None and record.state_after == "expired"
            assert session.get(Device, device_id).state == DeviceState.RESETTING.value
        finally:
            session.close()

    def test_expired_borrow_goes_back_to_the_permanent_owner(self, test_client, sample_devices, as_user):
        device_id = sample_devices[0].id
        _, r = test_client.post("/allocate_permanent", json={"user": {"email": "owner@example.com"},
                                                             "slot": {"id": device_id}},
                                headers=as_user("owner@example.com"))
        assert r.status == 200
        _borrow(test_client, device_id, "borrower@example.com", "1m")
        assert self._run(datetime.now(timezone.utc) + timedelta(minutes=5))[1] == 1
        session = SessionLocal()
        try:
            device = session.get(Device, device_id)
            assert (device.owner_email, device.allocation_type, device.state) == \
                ("owner@example.com", "permanent", DeviceState.ALLOCATED.value)
            assert not (device.system_metrics or {}).get("borrow")
        finally:
            session.close()

    def test_naive_test_timestamps_do_not_stop_the_worker(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        _, r = test_client.post("/start_test", json={"device_id": device_id, "test_name": "t",
                                                     "heartbeat_timeout": 1},
                                headers=_headers("owner@example.com"))
        assert r.status == 200
        # SQLite hands timestamps back naive; the worker must still compare them.
        assert self._run(datetime.now(timezone.utc) + timedelta(minutes=5))[2] == 1
        session = SessionLocal()
        try:
            assert session.query(Execution).one().status == "hung"
        finally:
            session.close()


class TestBorrowing:
    def test_releasing_a_borrowed_box_returns_it(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        _borrow(test_client, device_id, "borrower@example.com")
        _, r = test_client.post("/deallocate_slot", json={"user": {"email": "borrower@example.com"},
                                                          "slot": {"id": device_id}},
                                headers=_headers("borrower@example.com"))
        assert r.status == 200
        assert r.json["owner_email"] == "owner@example.com"
        # The owner can lend it again: the old borrow is cleared.
        _borrow(test_client, device_id, "second@example.com")

    def test_status_report_keeps_the_borrow_record(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        _borrow(test_client, device_id, "borrower@example.com")
        _, r = test_client.post("/report_status", json={"device_id": device_id,
                                                        "system_metrics": {"cpu": 5}})
        assert r.status == 200
        _, r = test_client.post("/return_borrowed_slot", json={"user": {"email": "borrower@example.com"},
                                                               "slot": {"id": device_id}},
                                headers=_headers("borrower@example.com"))
        assert r.status == 200 and r.json["owner_email"] == "owner@example.com"


class TestValidation:
    def _add(self, client, headers, state):
        return client.post("/add_slot", json={"rackName": "R", "slotName": "S", "platform": "p",
                                              "state": state}, headers=headers)[1]

    def test_new_device_with_unknown_state_refused(self, test_client, auth_headers_admin):
        assert self._add(test_client, auth_headers_admin, "on_fire").status == 400

    def test_only_admin_creates_out_of_service_device(self, test_client, auth_headers_engineer,
                                                      auth_headers_admin):
        assert self._add(test_client, auth_headers_engineer, "maintenance").status == 403
        assert self._add(test_client, auth_headers_admin, "maintenance").status == 201

    def test_unknown_rack_name_matches_nothing(self, test_client, sample_devices):
        _, r = test_client.post("/devices/search", json={"rack_name": "NoSuchRack"})
        assert r.status == 200
        assert r.json.get("devices", r.json.get("results")) == []

    def test_start_test_rejects_bad_durations(self, test_client, sample_devices):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        for field, value in (("max_duration", "abc"), ("heartbeat_timeout", 0)):
            _, r = test_client.post("/start_test", json={"device_id": device_id, "test_name": "t",
                                                         field: value},
                                    headers=_headers("owner@example.com"))
            assert r.status == 400, (field, r.text)


def test_durations_compile_for_both_databases():
    class FakeSession:
        def __init__(self, dialect):
            self.dialect = dialect

        def get_bind(self):
            return self

    expr = minutes_between(FakeSession(postgresql.dialect()), Execution.end_time, Execution.start_time)
    assert "julianday" not in str(expr.compile(dialect=postgresql.dialect())).lower()
    expr = minutes_between(FakeSession(sqlite.dialect()), Execution.end_time, Execution.start_time)
    assert "julianday" in str(expr.compile(dialect=sqlite.dialect())).lower()


class TestRateLimiter:
    def test_endpoints_have_their_own_buckets(self, test_client):
        # list_slots allows 60/min; box_status polls must not use that up.
        for _ in range(3):
            _, r = test_client.post("/list_slots", json={})
        assert int(r.headers["X-RateLimit-Remaining"]) == 57

    def test_idle_identifiers_are_evicted(self):
        limiter = RateLimiter()
        limiter.is_allowed("one-off", 10, 60)
        limiter._cleanup_empty_identifiers(now=datetime.now(timezone.utc) + timedelta(minutes=5))
        assert "one-off" not in limiter.requests


class TestAudit:
    def _events(self):
        session = SessionLocal()
        try:
            return [e.event_type for e in session.query(AuditLog).all()]
        finally:
            session.close()

    def test_lifecycle_events_are_recorded(self, test_client, sample_devices, auth_headers_admin):
        device_id = sample_devices[0].id
        _allocate(test_client, device_id, "owner@example.com")
        test_client.post("/start_test", json={"device_id": device_id, "test_name": "t"},
                         headers=_headers("owner@example.com"))
        test_client.post("/end_test", json={"device_id": device_id}, headers=_headers("owner@example.com"))
        test_client.post("/deallocate_slot", json={"user": {"email": "owner@example.com"},
                                                   "slot": {"id": device_id}},
                         headers=_headers("owner@example.com"))
        test_client.post("/add_slot", json={"rackName": "R", "slotName": "S2", "platform": "p"},
                         headers=auth_headers_admin)
        test_client.post("/change_device_state", json={"device_id": device_id, "state": "maintenance"},
                         headers=auth_headers_admin)
        events = self._events()
        assert len(events) >= 6, events

    def test_failed_request_records_nothing(self, test_client, sample_devices):
        test_client.post("/deallocate_slot", json={"user": {"email": "x@example.com"}, "slot": {"id": 99999}},
                         headers=_headers("x@example.com"))
        assert self._events() == []


def test_seed_script_uses_the_new_rack_ids(db_session):
    # Existing racks push the sequence past 1-3.
    for name in ("Old1", "Old2", "Old3", "Old4"):
        db_session.add(Rack(name=name))
    db_session.commit()
    spec = importlib.util.spec_from_file_location("populate_database", ROOT / "test" / "populate_database.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.populate_database()
    session = SessionLocal()
    try:
        devices = session.query(Device).all()
        assert len(devices) == 3
        assert {d.rack.name for d in devices} == {"Rack1", "Rack2", "Rack3"}
    finally:
        session.close()
