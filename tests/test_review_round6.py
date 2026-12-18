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


"""Fixes from the sixth Copilot review of PR #31: adopting only a schema
whose unique indexes match, refresh re-reading the account, leaving
testing ending the test, and malformed federation URLs."""

import importlib.util
import json
import os
import secrets
from pathlib import Path

import pytest
from sqlalchemy import MetaData, create_engine

import auth
from auth import ROLE_ADMIN, ROLE_ENGINEER, ROLE_READONLY, generate_token, verify_token
from models import Base, Device, TestExecution
from routes.federation_routes import url_problem

ROOT = Path(__file__).resolve().parent.parent


def _adopt_module():
    spec = importlib.util.spec_from_file_location("adopt", ROOT / "migrations" / "adopt.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy_metadata():
    copy = MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(copy)
    return copy


def test_adopt_refuses_a_missing_unique_index(tmp_path):
    """racks.name uniqueness is a unique index: without it, no stamp."""
    adopt = _adopt_module()
    copy = _copy_metadata()
    racks = copy.tables["racks"]
    racks.indexes = {i for i in racks.indexes if not i.unique}
    eng = create_engine(f"sqlite:///{tmp_path / 'u.db'}")
    copy.create_all(eng)
    with pytest.raises(SystemExit):
        adopt.adopt(eng, str(ROOT / "alembic.ini"))
    eng.dispose()


def test_adopt_ignores_an_index_that_only_has_another_name(tmp_path):
    adopt = _adopt_module()
    copy = _copy_metadata()
    for index in list(copy.tables["devices"].indexes):
        if not index.unique and len(index.columns) == 1:
            index.name = f"renamed_{index.name}"
            break
    eng = create_engine(f"sqlite:///{tmp_path / 'r.db'}")
    copy.create_all(eng)
    assert adopt.adopt(eng, str(ROOT / "alembic.ini")) == "stamped"
    eng.dispose()


class TestRefreshReadsTheAccount:
    def _refresh(self, test_client, email, role):
        token = generate_token(email, role, token_type="refresh")
        return test_client.post("/refresh", json={"refresh_token": token})[1]

    def test_demoted_user_gets_the_current_role(self, test_client, monkeypatch, tmp_path):
        users = tmp_path / "users.json"
        users.write_text(json.dumps({"lead@example.com": {
            "password_hash": auth.hash_password(secrets.token_urlsafe(12), iterations=1000),
            "role": ROLE_READONLY, "name": "Lead"}}))
        monkeypatch.setenv("XTS_USERS_FILE", str(users))
        r = self._refresh(test_client, "lead@example.com", ROLE_ADMIN)
        assert r.status == 200
        assert verify_token(r.json["access_token"])["role"] == ROLE_READONLY

    def test_removed_user_gets_401(self, test_client, monkeypatch):
        monkeypatch.delenv("XTS_USERS_FILE", raising=False)
        r = self._refresh(test_client, "gone@example.com", ROLE_ADMIN)
        assert r.status == 401

    def test_demo_user_still_refreshes(self, test_client, monkeypatch):
        monkeypatch.delenv("XTS_USERS_FILE", raising=False)
        r = self._refresh(test_client, "engineer@example.com", ROLE_ENGINEER)
        assert r.status == 200
        assert verify_token(r.json["access_token"])["role"] == ROLE_ENGINEER


@pytest.mark.parametrize("target", ["allocated", "offline"])
def test_leaving_testing_ends_the_test(test_client, db_session, sample_devices, as_user,
                                       auth_headers_admin, target):
    device_id = sample_devices[0].id
    owner = as_user("owner@example.com")
    assert test_client.post("/allocate_slot", json={
        "user": {"email": "owner@example.com"}, "slot": {"id": device_id}}, headers=owner)[1].status == 200
    assert test_client.post("/start_test", json={
        "device_id": device_id, "test_name": "smoke"}, headers=owner)[1].status == 200
    r = test_client.post("/change_device_state", json={"device_id": device_id, "state": target},
                         headers=auth_headers_admin)[1]
    assert r.status == 200, r.text
    db_session.expire_all()
    open_tests = db_session.query(TestExecution).filter(
        TestExecution.device_id == device_id, TestExecution.end_time.is_(None)).count()
    assert open_tests == 0
    aborted = db_session.query(TestExecution).filter(TestExecution.device_id == device_id).one()
    assert aborted.status == "aborted"


def test_end_test_still_records_its_own_result(test_client, db_session, sample_devices, as_user):
    """/end_test ends its execution itself; leaving testing must not mark it aborted."""
    device_id = sample_devices[0].id
    owner = as_user("owner@example.com")
    test_client.post("/allocate_slot", json={
        "user": {"email": "owner@example.com"}, "slot": {"id": device_id}}, headers=owner)
    test_client.post("/start_test", json={"device_id": device_id, "test_name": "smoke"}, headers=owner)
    r = test_client.post("/end_test", json={"device_id": device_id, "status": "success"}, headers=owner)[1]
    assert r.status == 200, r.text
    db_session.expire_all()
    execution = db_session.query(TestExecution).filter(TestExecution.device_id == device_id).one()
    assert execution.status == "success"
    assert db_session.get(Device, device_id).state == "allocated"


@pytest.mark.parametrize("url", ["http://[::1", "http://slave.example:bad", "http://slave.example:99999",
                                 "http://slave.example:0"])
def test_malformed_federation_urls_are_refused(url):
    assert url_problem(url)


def test_register_malformed_url_is_400(test_client, auth_headers_admin):
    for url in ("http://[::1", "http://slave.example:bad"):
        r = test_client.post("/register", json={"name": "s", "url": url}, headers=auth_headers_admin)[1]
        assert r.status == 400, (url, r.text)



def test_run_sh_clean_targets_the_active_database():
    """run.sh asks config.py which database is in use: test mode is the
    test database, never the development one."""
    import subprocess
    script = (ROOT / "run.sh").read_text()
    start = script.index("# The database config.py will use")
    block = script[start:script.index("\nfi\n", start) + 4]

    def resolved(**env):
        env.update(PATH=os.environ["PATH"], SCRIPT_DIR=str(ROOT))
        return subprocess.run(["bash", "-c", block + 'echo "$DB_TYPE|$DB_FILE"'], capture_output=True,
                              text=True, env=env).stdout.strip()

    assert resolved(XTS_MODE="test") == f"sqlite|{ROOT / 'xts_allocator_test.db'}"
    assert resolved(XTS_ENV="test") == f"sqlite|{ROOT / 'xts_allocator_test.db'}"
    assert resolved(XTS_MODE="test", TEST_DB_PATH="/srv/t.db") == "sqlite|/srv/t.db"
    assert resolved(XTS_MODE="development") == f"sqlite|{ROOT / 'xts_allocator.db'}"
