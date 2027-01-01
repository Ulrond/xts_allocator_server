#****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file
# * the following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# * http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#****************************************************************************

"""Pytest configuration and fixtures for test suite."""

import os

# Test mode and the test database must be set before config, models or
# app are imported: they read them once, and the cleanup below deletes
# every row of whatever database they chose.
os.environ['XTS_MODE'] = 'test'
os.environ['DB_TYPE'] = 'sqlite'
# The test database comes from TEST_DB_PATH (test.xts gives each run its
# own); SQLITE_DB_PATH from the shell is ignored, since run.sh exports the
# development database there.
TEST_DB = os.environ.get('TEST_DB_PATH') or 'xts_allocator_test.db'
if os.path.basename(TEST_DB) == 'xts_allocator.db':
    raise RuntimeError('TEST_DB_PATH names the development database')
os.environ['SQLITE_DB_PATH'] = TEST_DB
# A fresh demo password each run: none is kept in the code or the tests.
os.environ['XTS_DEMO_PASSWORD'] = __import__('secrets').token_urlsafe(16)

import pytest  # noqa: E402
from models import Base, engine, SessionLocal, BoxConfig, StreamServer, Device, Rack, Server, TestExecution, AllocationHistory, AuditLog  # noqa: E402
from app import app as sanic_app  # noqa: E402
from auth import generate_token, ROLE_ENGINEER, ROLE_ADMIN, ROLE_READONLY  # noqa: E402
from rate_limiter import get_rate_limiter  # noqa: E402

if engine.url.get_backend_name() != "sqlite" or engine.url.database != TEST_DB:
    raise RuntimeError(f"Tests refuse to run against {engine.url}: not the test database")

# Create all tables once at the start of the test session
@pytest.fixture(scope="session", autouse=True)
def setup_database():
    """Set up database tables for all tests."""
    Base.metadata.create_all(bind=engine)
    yield
    # Optionally clean up after all tests
    # Base.metadata.drop_all(bind=engine)


@pytest.fixture(scope="function", autouse=True)
def clean_database():
    """Clean database before AND after each test to ensure isolation."""
    # Reset rate limiter between tests
    get_rate_limiter().reset()

    # Clean before test
    session = SessionLocal()
    try:
        session.query(AllocationHistory).delete()
        session.query(TestExecution).delete()
        session.query(Device).delete()
        session.query(Rack).delete()
        session.query(Server).delete()
        session.query(StreamServer).delete()
        session.query(BoxConfig).delete()
        session.query(AuditLog).delete()
        session.commit()
    except Exception:
        session.rollback()
    finally:
        session.close()

    yield  # Run test
    
    # Clean after test
    session = SessionLocal()
    try:
        session.query(AllocationHistory).delete()
        session.query(TestExecution).delete()
        session.query(Device).delete()
        session.query(Rack).delete()
        session.query(Server).delete()
        session.query(StreamServer).delete()
        session.query(BoxConfig).delete()
        session.query(AuditLog).delete()
        session.commit()
    except Exception:
        session.rollback()
    finally:
        session.close()


@pytest.fixture
def app():
    """Sanic application fixture."""
    return sanic_app


@pytest.fixture
def test_client(app):
    """Test client for making requests."""
    return app.test_client


@pytest.fixture
def auth_headers_engineer():
    """Generate Authorization header for engineer role."""
    token = generate_token("engineer@example.com", ROLE_ENGINEER)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def as_user():
    """Headers logging in as the given engineer: the server only lets a
    caller act as themselves (admins excepted)."""
    def headers(email, role=ROLE_ENGINEER):
        return {"Authorization": f"Bearer {generate_token(email, role)}"}
    return headers


@pytest.fixture
def auth_headers_admin():
    """Generate Authorization header for admin role."""
    token = generate_token("admin@example.com", ROLE_ADMIN)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def auth_headers_readonly():
    """Generate Authorization header for readonly role."""
    token = generate_token("viewer@example.com", ROLE_READONLY)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="function")
def db_session():
    """Create a fresh database session for each test."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@pytest.fixture
def sample_racks(db_session):
    """Create sample racks for testing."""
    racks = [
        Rack(name="TestRack1", location="Lab A", building="Building 1"),
        Rack(name="TestRack2", location="Lab B", building="Building 2"),
        Rack(name="TestRack3", location="Lab C", building="Building 1")
    ]
    for rack in racks:
        db_session.add(rack)
    db_session.commit()
    return racks


@pytest.fixture
def sample_devices(db_session, sample_racks):
    """Create sample devices for testing."""
    devices = [
        Device(
            rack_id=sample_racks[0].id,
            slot_name="Slot1",
            platform="Cisco",
            tags="network,router",
            state="free",
            make="Cisco",
            model="XR9000"
        ),
        Device(
            rack_id=sample_racks[1].id,
            slot_name="Slot2",
            platform="Dell",
            tags="storage,backup",
            state="free",
            make="Dell",
            model="PowerEdge"
        ),
        Device(
            rack_id=sample_racks[2].id,
            slot_name="Slot3",
            platform="HP",
            tags="test,lab",
            state="free",
            make="HP",
            model="ProLiant"
        ),
        Device(
            rack_id=sample_racks[0].id,
            slot_name="Slot4",
            platform="Cisco",
            tags="network",
            state="maintenance",
            make="Cisco",
            model="XR8000"
        )
    ]
    for device in devices:
        db_session.add(device)
    db_session.commit()
    return devices
