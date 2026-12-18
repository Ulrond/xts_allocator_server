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

"""Allocation lifecycle steps shared by the routes and the expiry worker,
so a release, a return and an expiry all end allocations the same way.
None of these commit: the caller commits the whole change at once."""

from datetime import datetime, timezone

from models import AllocationHistory, TestExecution

BORROW_KEY = "borrow"


def close_active_history(session, device_id, email, state_after, when=None):
    """End the newest open history record for this device and user."""
    query = session.query(AllocationHistory).filter(
        AllocationHistory.device_id == device_id,
        AllocationHistory.end_time.is_(None),
    )
    if email is not None:
        query = query.filter(AllocationHistory.email == email)
    record = query.order_by(AllocationHistory.start_time.desc()).first()
    if record:
        record.end_time = when or datetime.now(timezone.utc)
        record.state_after = state_after
    return record


def test_running(session, device):
    """True while a test is open on the device: a return or release then
    would hand the box over under a running test."""
    if device.state in ("testing", "busy"):
        return True
    return session.query(TestExecution).filter(
        TestExecution.device_id == device.id,
        TestExecution.end_time.is_(None),
    ).first() is not None


def end_allocation(session, device, ended_as, when=None):
    """The device's allocation is over (released, reset, expired or freed
    by an admin): close its history, end any test still open on it, and
    drop a borrow record, so nothing carries over to the next owner."""
    now = when or datetime.now(timezone.utc)
    close_active_history(session, device.id, None, ended_as, now)
    abort_open_tests(session, device, f"Allocation ended: {ended_as}", now)
    if isinstance(device.system_metrics, dict) and BORROW_KEY in device.system_metrics:
        metrics = dict(device.system_metrics)
        metrics.pop(BORROW_KEY, None)
        device.system_metrics = metrics or None


def abort_open_tests(session, device, reason, when=None):
    """End every test still open on the device as aborted."""
    now = when or datetime.now(timezone.utc)
    for execution in session.query(TestExecution).filter(
            TestExecution.device_id == device.id, TestExecution.end_time.is_(None)).all():
        if execution.end_time is not None:  # already ended in this session, e.g. as hung
            continue
        execution.end_time = now
        execution.status = "aborted"
        execution.error_message = reason


def active_borrow(device):
    """The device's borrow record, if it is currently borrowed."""
    metrics = device.system_metrics if isinstance(device.system_metrics, dict) else {}
    meta = metrics.get(BORROW_KEY)
    return meta if isinstance(meta, dict) and meta.get("active") else None


def restore_borrowed(session, device, state_after="returned", when=None):
    """Give a borrowed device back to its original owner, with the type and
    expiry it had before. Returns the new history record, or None when the
    device is not borrowed or its record names no owner."""
    meta = active_borrow(device)
    if not meta or not meta.get("original_owner_email"):
        return None
    now = when or datetime.now(timezone.utc)
    close_active_history(session, device.id, device.owner_email, state_after, now)

    owner = meta["original_owner_email"]
    kind = meta.get("original_allocation_type")
    kind = kind if kind in ("temporary", "permanent") else "temporary"
    device.owner_email = owner
    device.allocation_type = kind
    device.allocation_expiry = None
    if kind == "temporary" and meta.get("original_allocation_expiry"):
        try:
            device.allocation_expiry = datetime.fromisoformat(meta["original_allocation_expiry"])
        except ValueError:
            device.allocation_expiry = None

    metrics = dict(device.system_metrics)
    metrics.pop(BORROW_KEY, None)
    device.system_metrics = metrics or None

    record = AllocationHistory(
        device_id=device.id,
        user=owner.split("@")[0],
        email=owner,
        start_time=now,
        allocation_type=kind,
        state_before=device.state,
        software_version=device.software_version,
    )
    session.add(record)
    return record


def merge_reported_metrics(current, reported):
    """Telemetry from /report_status replaces the metrics, but never the
    borrow record, which is allocation state kept beside them."""
    merged = dict(reported) if isinstance(reported, dict) else {}
    merged.pop(BORROW_KEY, None)
    if isinstance(current, dict) and BORROW_KEY in current:
        merged[BORROW_KEY] = current[BORROW_KEY]
    return merged or None
