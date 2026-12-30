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

"""Tests for the device configuration kept with each slot."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from input_validation import MAX_DEVICE_CONFIG, ValidationError, validate_device_config
from models import Device

CONFIG = {
    "soc_vendor": "example",
    "test": {"streams": [{"name": "News", "address": "https://streams.example.com/news/main.m3u8"}]},
}
OWNER = "test@example.com"


@pytest.fixture
def update(test_client, auth_headers_engineer):
    def send(slot_id, config):
        return test_client.post("/update_slot", json={"slot_id": slot_id, "device_config": config},
                                headers=auth_headers_engineer)[1]
    return send


@pytest.fixture
def allocate(test_client, as_user):
    def send(slot_id, path="/allocate_slot", email=OWNER):
        return test_client.post(path, json={"user": {"email": email}, "slot": {"id": slot_id}},
                                headers=as_user(email))[1]
    return send


def export(test_client, name, query):
    response = test_client.get(f"/export/{name}?{query}")[1]
    assert response.status == 200, response.text
    assert "&id0" not in response.text  # No YAML anchors: some readers refuse them.
    return yaml.safe_load(response.text)


def stored(db_session, slot_id):
    db_session.expire_all()
    return db_session.get(Device, slot_id).device_config


@pytest.mark.parametrize("given", [CONFIG, yaml.safe_dump(CONFIG)], ids=["json", "yaml"])
def test_a_config_is_kept_with_a_new_slot(test_client, auth_headers_engineer, db_session, given):
    response = test_client.post("/add_slot", headers=auth_headers_engineer,
                                json={"rackName": "r", "slotName": "s", "device_config": given})[1]
    assert response.status == 201
    assert stored(db_session, response.json["slot_id"]) == CONFIG


def test_a_config_is_set_replaced_and_cleared(sample_devices, db_session, update):
    slot_id = sample_devices[0].id
    for given, kept in ((CONFIG, CONFIG), ("a: 1", {"a": 1}), ("https://e.example/box.yml",) * 2,
                        (None, None), (CONFIG, CONFIG), ("", None)):
        response = update(slot_id, given)
        assert (response.status, response.json["device_config"]) == (200, kept)
        assert stored(db_session, slot_id) == kept


def test_another_change_leaves_the_config(test_client, auth_headers_engineer, sample_devices, db_session, update):
    slot_id = sample_devices[0].id
    update(slot_id, CONFIG)
    response = test_client.post("/update_slot", json={"slot_id": slot_id, "description": "new"},
                                headers=auth_headers_engineer)[1]
    assert "device_config" not in response.json
    assert stored(db_session, slot_id) == CONFIG


@pytest.mark.parametrize("bad", [
    "just words", "- a\n- b", ["a"], 7, True, "a: [", "when: 2026-12-30", "a: .nan", "a: 1\n---\nb: 2",
    "a: !!python/object/apply:os.system [id]", "a: &x [1]\nb: *x", "[" * 5000,
    "http://", "ftp://e.example/box.yml", "https://user:secret@e.example/box.yml", "https://[bad/box.yml",
    "a: " + "x" * MAX_DEVICE_CONFIG, {"a": "x" * MAX_DEVICE_CONFIG},
])
def test_what_is_no_config_is_refused_and_changes_nothing(
    test_client, auth_headers_engineer, sample_devices, db_session, update, bad
):
    slot_id = sample_devices[0].id
    update(slot_id, CONFIG)
    response = update(slot_id, bad)
    assert response.status == 400, response.text
    assert "device_config" in response.json["error"]
    assert "secret" not in response.text
    assert stored(db_session, slot_id) == CONFIG
    response = test_client.post("/add_slot", headers=auth_headers_engineer,
                                json={"rackName": "r", "slotName": "s", "device_config": bad})[1]
    assert response.status == 400


def test_a_fault_in_yaml_names_its_line():
    with pytest.raises(ValidationError, match="line 2"):
        validate_device_config("a: 1\nb: [")


@pytest.mark.parametrize("path", ["/allocate_slot", "/allocate_permanent"])
def test_whoever_allocates_a_slot_is_given_its_config(
    test_client, auth_headers_admin, sample_devices, update, allocate, path
):
    slot_id = sample_devices[0].id
    update(slot_id, CONFIG)
    if path == "/allocate_permanent":
        response = test_client.post(path, headers=auth_headers_admin,
                                    json={"user": {"email": OWNER}, "slot": {"id": slot_id}})[1]
    else:
        response = allocate(slot_id)
    assert response.status == 200, response.text
    assert response.json["device_config"] == CONFIG


def test_whoever_borrows_a_slot_is_given_its_config(test_client, auth_headers_admin, sample_devices, update, allocate):
    slot_id = sample_devices[0].id
    update(slot_id, CONFIG)
    allocate(slot_id)
    response = test_client.post("/borrow_slot", headers=auth_headers_admin, json={
        "user": {"email": "admin@example.com"}, "slot": {"id": slot_id}, "duration": "1h", "reason": "check"})[1]
    assert response.status == 200, response.text
    assert response.json["device_config"] == CONFIG


def test_a_slot_with_no_config_says_so(sample_devices, allocate):
    assert allocate(sample_devices[0].id).json["device_config"] is None


def test_the_exports_carry_the_config_of_a_held_slot(test_client, sample_devices, update, allocate):
    slot_id = sample_devices[0].id
    update(slot_id, CONFIG)
    allocate(slot_id)
    query = f"allocation_id={slot_id}"

    assert export(test_client, "raft_config", query)["allocations"][0]["device"]["device_config"] == CONFIG
    config = export(test_client, "python_raft_config", query)
    assert config["device_config"]["devices"][0]["device_config"] == CONFIG
    profile = export(test_client, "python_raft_device_profile", query)
    assert profile["deviceConfig"]["devices"]["cpe1"]["device_config"] == CONFIG


def test_the_config_is_laid_over_the_profile_of_its_own_slot(test_client, sample_devices, update, allocate):
    first, second = sample_devices[0], sample_devices[1]
    update(first.id, CONFIG)
    update(second.id, "https://e.example/box.yml")
    allocate(first.id)
    allocate(second.id)
    profile = export(test_client, "python_raft_device_profile", f"owner_email={OWNER}")
    boxes = profile["legacyDeviceConfig"]
    assert boxes["cpe1"]["soc_vendor"] == "example"
    # The rest of a section stays as it was.
    assert boxes["cpe1"]["test"] == {"profile": "", "streams_download_url": "", **CONFIG["test"]}
    assert boxes["cpe2"]["soc_vendor"] == "unknown"
    assert "streams" not in boxes["cpe2"]["test"]
    # What slots of one platform share holds nothing of one slot.
    assert "streams.example.com" not in str(profile["deviceConfig"]["platformProfiles"])
    assert profile["deviceConfig"]["devices"]["cpe2"]["device_config"] == "https://e.example/box.yml"


def test_the_config_of_a_free_slot_is_not_given_out(test_client, sample_devices, update):
    slot_id = sample_devices[0].id
    update(slot_id, CONFIG)
    for name in ("raft_config", "python_raft_config", "python_raft_device_profile", "python_raft_rack_config"):
        assert "streams.example.com" not in str(export(test_client, name, f"allocation_id={slot_id}"))
    assert "streams.example.com" not in test_client.get("/list_slots")[1].text


@pytest.fixture
def command(tmp_path):
    """Runs `set_device_config` as xts does, with a curl that keeps what it was sent."""
    text = yaml.safe_load(Path("allocator.xts").read_text())["set_device_config"]["command"]
    curl = tmp_path / "bin" / "curl"
    curl.parent.mkdir()
    curl.write_text(f"#!/bin/sh\ncat > '{tmp_path}/sent'\n")
    curl.chmod(0o755)

    def run(*words):
        env = {**os.environ, "PATH": f"{curl.parent}:{os.environ['PATH']}", "XTS_ALLOCATOR_TOKEN": "t"}
        (tmp_path / "sent").unlink(missing_ok=True)
        done = subprocess.run(["bash", "-c", text, "xts", *words], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=30)
        sent = tmp_path / "sent"
        return done, json.loads(sent.read_text()) if sent.exists() else None
    return run


def test_the_command_sends_a_file_an_address_or_nothing(command, tmp_path):
    (tmp_path / "my box.yml").write_text("name: 'caf\u00e9'\n", encoding="utf-8")
    for given, kept in (("my box.yml", "name: 'caf\u00e9'\n"), ("https://e.example/b.yml",) * 2, ("--clear", None)):
        done, sent = command("5", given)
        assert done.returncode == 0, done.stderr
        assert sent == {"slot_id": 5, "device_config": kept}


@pytest.mark.parametrize("words, said", [
    (("5",), "Usage"), (("five", "--clear"), "Usage"), (("5", "missing.yml"), "missing.yml"), (("5", "empty.yml"), "--clear"),
])
def test_the_command_sends_nothing_when_it_cannot(command, tmp_path, words, said):
    (tmp_path / "empty.yml").write_text("\n")
    done, sent = command(*words)
    assert (done.returncode, sent) == (1, None)
    assert said in done.stderr
