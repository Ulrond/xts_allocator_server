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

"""The setup file: stream servers, named configurations and the boxes that use them."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import app as server
from models import BoxConfig, Device, PlatformConfig, StreamServer

SETUP = """
streamers:
  lab-a:
    address: https://streams-a.example.com
    streams:
      - {name: News, path: news/main.m3u8}
  lab-b:
    address: https://streams-b.example.com/b/
    streams:
      - {name: News, path: news/main.m3u8}
      - {name: Sport, path: "sport live/main.mpd?token=1"}
  holder:
    address: http://localhost:8080/
    streams:
      - {name: My build, path: build/main.m3u8}
configs:
  playback:
    streamers: [lab-a, lab-b]
    device_config: {soc_vendor: shared, test: {profile: short}}
  soak:
    streamers: [lab-b]
boxes:
  TestRack1/Slot1: {configs: [playback, soak], default: playback, streamers: [holder]}
  TestRack2/Slot2: {configs: [soak]}
  desk/vm-1: {platform: virtual, streamers: [holder]}
"""
A = "https://streams-a.example.com/"
B = "https://streams-b.example.com/b/"
OWNER = "test@example.com"


@pytest.fixture
def load(test_client, auth_headers_admin):
    def send(setup=SETUP, apply=True, headers=None):
        return test_client.post("/setup", json={"setup": setup, "apply": apply},
                                headers=headers or auth_headers_admin)[1]
    return send


@pytest.fixture
def allocate(test_client, as_user):
    def send(slot, path="/allocate_slot", **more):
        return test_client.post(path, headers=as_user(OWNER), json={"user": {"email": OWNER}, "slot": slot, **more})[1]
    return send


def streams(reply):
    return {s["name"]: s["address"] for s in reply["device_config"]["test"]["streams"]}


def edited(**changes):
    return {**yaml.safe_load(SETUP), **changes}


def box(name, entry):
    return edited(boxes={name: entry})


def test_one_file_sets_up_boxes_configurations_and_servers(load, sample_devices, allocate):
    response = load()
    assert response.status == 200, response.text
    told = {(c["do"], c["what"], c["name"]) for c in response.json["changes"]}
    assert {("add", "stream server", "lab-a"), ("add", "configuration", "soak"), ("add", "box", "desk/vm-1"),
            ("change", "box", "TestRack1/Slot1")} <= told
    assert streams(allocate({"target_id": "desk/vm-1"}).json) == {"My build": "http://localhost:8080/build/main.m3u8"}


def test_looking_changes_nothing_and_a_second_load_finds_nothing_to_do(load, sample_devices, db_session):
    looked = load(apply=False).json
    assert looked["applied"] is False and len(looked["changes"]) == 8
    assert db_session.query(StreamServer).count() == 0
    assert db_session.query(Device).count() == 4
    assert load().json["changes"] == looked["changes"]
    assert load().json["changes"] == []


def test_one_box_is_allocated_with_each_of_its_configurations(
        load, sample_devices, allocate, test_client, auth_headers_admin):
    load()
    slot = {"id": sample_devices[0].id}
    first = allocate(slot).json
    assert first["config"] == "playback"
    assert first["device_config"]["soc_vendor"] == "shared"
    assert first["device_config"]["test"]["profile"] == "short"
    assert streams(first) == {
        "News": A + "news/main.m3u8", "News (lab-b)": B + "news/main.m3u8",
        "Sport": B + "sport%20live/main.mpd?token=1", "My build": "http://localhost:8080/build/main.m3u8"}

    release(test_client, auth_headers_admin, slot["id"])
    second = allocate(slot, config="soak").json
    assert second["config"] == "soak"
    assert list(streams(second)) == ["News", "Sport", "My build"]

    release(test_client, auth_headers_admin, slot["id"])
    assert allocate(slot).json["config"] == "playback"


def release(test_client, headers, slot_id):
    for state in ("resetting", "free"):
        done = test_client.post("/change_device_state", headers=headers,
                                json={"device_id": slot_id, "new_state": state, "state": state})[1]
        assert done.status == 200, done.text


def test_the_exports_give_the_configuration_the_holder_chose(load, sample_devices, allocate, test_client):
    load()
    allocate({"id": sample_devices[0].id}, config="soak")
    query = f"?allocation_id={sample_devices[0].id}"
    profile = yaml.safe_load(test_client.get("/export/python_raft_device_profile" + query)[1].text)
    given = profile["deviceConfig"]["devices"]["cpe1"]
    assert list(streams(given)) == ["News", "Sport", "My build"]


def test_a_configuration_the_box_lacks_is_refused_and_it_stays_free(load, sample_devices, allocate, db_session):
    load()
    for path in ("/allocate_slot", "/allocate_permanent"):
        response = allocate({"id": sample_devices[1].id}, path=path, config="playback")
        assert response.status == 400
        assert "no configuration called playback" in response.json["error"]
        assert response.json["configs"] == ["soak"]
    assert db_session.get(Device, sample_devices[1].id).state == "free"


def test_a_platform_with_a_configuration_finds_a_box_that_has_it(load, sample_devices, allocate):
    setup = edited(boxes={"TestRack1/Slot1": {}, "TestRack1/other": {"platform": "Cisco", "configs": ["soak"]}})
    load(setup)
    response = allocate({"platform": "Cisco"}, config="soak").json
    assert response["slotName"] == "other"
    assert allocate({"target_id": "Cisco"}, config="soak").json["slots"] == []


def test_a_change_to_a_server_reaches_every_box_that_uses_it(load, sample_devices, allocate):
    load()
    setup = edited()
    setup["streamers"]["lab-b"]["address"] = "https://moved.example.com/"
    assert load(setup).json["changes"] == [
        {"do": "change", "what": "stream server", "name": "lab-b", "fields": ["address"]}]
    for device in sample_devices[:2]:
        assert "https://moved.example.com/news/main.m3u8" in streams(allocate({"id": device.id}).json).values()


PROFILES = {"repo": "https://git.example.com/profiles", "path": "a", "version": "1.2.0"}


def profile_export(test_client, query):
    response = test_client.get(f"/export/python_raft_device_profile?{query}")[1]
    assert response.status == 200, response.text
    return yaml.safe_load(response.text)


def test_each_box_of_a_platform_is_given_its_profiles_and_a_boxs_own_go_before(
        load, sample_devices, allocate, test_client):
    first, second = sample_devices[:2]
    names = [f"{each.rack.name}/{each.slot_name}" for each in (first, second)]
    config = {"device_config": {"prompt": "#", "test": {"profile": PROFILES}}}
    platforms = {name: config for name in {first.platform, second.platform}}
    own = {"device_config": {"test": {"profile": "box:/etc"}}}
    loaded = load({"platforms": platforms, "boxes": {names[0]: {}, names[1]: own}})
    assert loaded.status == 200, loaded.text
    for device in (first, second):
        assert allocate({"id": device.id}).status == 200

    given = profile_export(test_client, f"owner_email={OWNER}")
    boxes = {each["device_id"]: given["legacyDeviceConfig"][key]
             for key, each in given["deviceConfig"]["devices"].items()}

    assert given["deviceConfig"]["platformProfiles"][first.platform]["test"]["profile"] == PROFILES
    assert given["deviceConfig"]["platformProfiles"][first.platform]["test"]["streams_download_url"] == ""
    assert boxes[first.id]["test"]["profile"] == PROFILES and boxes[first.id]["prompt"] == "#"
    assert boxes[second.id]["test"]["profile"] == "box:/etc"
    asked = profile_export(test_client, f"owner_email={OWNER}&test_profile=mine.yaml")
    assert asked["deviceConfig"]["platformProfiles"][first.platform]["test"]["profile"] == "mine.yaml"


def test_a_free_boxs_platform_settings_are_not_given_out(load, sample_devices, test_client):
    free = sample_devices[0]
    load({"platforms": {free.platform: {"device_config": {"test": {"profile": PROFILES}}}}})

    given = profile_export(test_client, f"allocation_id={free.id}")

    assert given["deviceConfig"]["platformProfiles"][free.platform]["test"]["profile"] == ""


def test_a_platform_left_out_of_the_next_setup_is_removed(load, sample_devices, db_session):
    load({"platforms": {"a": {"device_config": {"prompt": "#"}}}})
    load(SETUP)

    assert db_session.query(PlatformConfig).count() == 0


def test_another_file_replaces_the_setup_and_deletes_no_box(load, sample_devices, allocate, db_session):
    load()
    other = {"streamers": {"new": {"address": "http://new.example/", "streams": [{"name": "One", "path": "1.ts"}]}},
             "boxes": {"testrack1/slot1": {"streamers": ["new"]}}}
    told = {(c["do"], c["what"], c["name"]) for c in load(other).json["changes"]}
    assert ("remove", "configuration", "playback") in told and ("change", "box", "desk/vm-1") in told
    assert db_session.query(BoxConfig).count() == 0
    assert db_session.query(Device).count() == 5
    assert streams(allocate({"id": sample_devices[0].id}).json) == {"One": "http://new.example/1.ts"}
    assert allocate({"id": sample_devices[1].id}).json["device_config"] is None


def test_a_slots_own_config_is_laid_over_the_named_one(load, sample_devices, allocate):
    own = {"soc_vendor": "own", "test": {"streams": [{"name": "News", "address": "https://own.example/n"}]}}
    load(box("TestRack1/Slot1", {"configs": ["playback"], "device_config": own}))
    given = allocate({"id": sample_devices[0].id}).json
    assert given["device_config"]["soc_vendor"] == "own"
    assert given["device_config"]["test"]["profile"] == "short"
    assert streams(given)["News"] == "https://own.example/n"
    assert streams(given)["News (lab-a)"] == A + "news/main.m3u8"


def bad_streamer(**entry):
    return edited(streamers={"s": {"address": A, "streams": [{"name": "n", "path": "p"}], **entry}}, configs={}, boxes={})


@pytest.mark.parametrize("setup, said", [
    (box("TestRack1/Slot1", {"configs": ["nope"]}), "boxes.TestRack1/Slot1: there is no configuration called nope"),
    (box("TestRack1/Slot1", {"streamers": ["nope"]}), "no stream server called nope"),
    (box("TestRack1/Slot9", {"configs": ["soak"]}), "give it a platform to add it"),
    (box("Slot1", {}), "<rack>/<slot>"),
    (box("TestRack1/Slot1", {"configs": ["soak"], "default": "playback"}), "not one of its configs"),
    (box("TestRack1/Slot1", {"configs": "soak"}), "must be a list of names"),
    (box("TestRack1/Slot1", {"tests": ["x"]}), "tests is not known here"),
    (box("TestRack1/Slot1", {"streamers": ["lab-a"], "device_config": "https://e.example/b.yml"}), "is an address"),
    (edited(boxes={"TestRack1/Slot1": {}, "testrack1/slot1": {}}), "has this box twice"),
    (edited(configs={"c": {"streamers": ["nope"]}}, boxes={}), "configs.c: there is no stream server called nope"),
    (edited(configs={"c": {"device_config": "https://e.example/b.yml"}}, boxes={}), "must be a mapping here"),
    (edited(extra={}), "extra: not a part of a setup"),
    (bad_streamer(address="ftp://e.example/"), "must be an http or https address"),
    (bad_streamer(address="http://e.example:port/"), "must be an http or https address"),
    (bad_streamer(address="https://user:secret@e.example/"), "may not have a login"),
    (bad_streamer(address="https://e.example/?a=b"), "may not have a ? or #"),
    (bad_streamer(streams=[]), "at least one stream"),
    (bad_streamer(streams=[{"name": "n", "path": "/etc"}]), "below the server's address"),
    (bad_streamer(streams=[{"name": "n", "path": "a/../../b"}]), "below the server's address"),
    (bad_streamer(streams=[{"name": "n", "path": "https://other.example/x"}]), "below the server's address"),
    (bad_streamer(streams=[{"name": "n", "path": "a"}, {"name": "n", "path": "b"}]), "listed twice"),
    ("streamers: [", "not valid YAML at line 1"), ("just words", "must have streamers"), ([1], "must have streamers"),
])
def test_a_fault_is_named_and_nothing_is_loaded(load, sample_devices, db_session, setup, said):
    response = load(setup)
    assert response.status == 400, response.text
    assert any(said in problem for problem in response.json["problems"]), response.text
    assert "secret" not in response.text
    assert db_session.query(StreamServer).count() == db_session.query(BoxConfig).count() == 0
    assert db_session.query(Device).count() == 4


def test_every_fault_is_named_at_once(load, sample_devices):
    setup = edited(boxes={"TestRack1/Slot1": {"configs": ["x"]}, "TestRack9/Slot9": {}})
    assert len(load(setup).json["problems"]) == 2


def test_an_address_is_refused_for_a_box_with_streams(load, sample_devices, test_client, auth_headers_engineer):
    load()
    response = test_client.post("/update_slot", headers=auth_headers_engineer, json={
        "slot_id": sample_devices[0].id, "device_config": "https://e.example/b.yml"})[1]
    assert response.status == 400
    assert "stream servers or configurations" in response.json["error"]


def test_the_setup_shown_loads_again_on_this_server_and_an_empty_one(
        load, sample_devices, test_client, auth_headers_admin, db_session):
    load()
    shown = test_client.get("/setup", headers=auth_headers_admin)[1].text
    assert load(shown).json["changes"] == []
    for model in (StreamServer, BoxConfig, Device):
        db_session.query(model).delete()
    db_session.commit()
    assert load(shown).status == 200
    assert test_client.get("/setup", headers=auth_headers_admin)[1].text == shown


def test_only_an_admin_sees_or_loads_a_setup(load, test_client, auth_headers_engineer):
    assert load(headers=auth_headers_engineer).status == 403
    assert test_client.get("/setup", headers=auth_headers_engineer)[1].status == 403
    assert test_client.get("/setup")[1].status == 401


def test_the_lists_name_streams_and_configurations_without_addresses(load, sample_devices, test_client):
    load()
    for response in (test_client.get("/list_slots")[1], test_client.post("/list_slots", json={"platform": "Cisco"})[1]):
        slot = next(s for s in response.json["slots"] if s["slotName"] == "Slot1")
        assert slot["streamers"] == ["lab-a", "lab-b", "holder"]
        assert (slot["own_streamers"], slot["config"], slot["configs"]) == (["holder"], "playback", ["playback", "soak"])
        assert "example.com/" not in response.text and "localhost" not in response.text


def test_the_server_starts_on_a_file(tmp_path, sample_devices, db_session):
    setup = tmp_path / "lab.yml"
    setup.write_text(SETUP)
    server.load_setup_file(str(setup))
    assert db_session.query(StreamServer).count() == 3
    setup.write_text("streamers: {a: {}}\nboxes: {x: {}}")
    with pytest.raises(RuntimeError) as refused:
        server.load_setup_file(str(setup))
    assert "streamers.a" in str(refused.value) and "boxes.x" in str(refused.value)
    with pytest.raises(RuntimeError, match="Cannot read the setup file"):
        server.load_setup_file(str(tmp_path / "missing.yml"))


@pytest.fixture
def command(tmp_path):
    """Runs a command of allocator.xts with a curl that keeps what it was sent and gives a reply."""
    commands = yaml.safe_load(Path("allocator.xts").read_text())
    curl = tmp_path / "bin" / "curl"
    curl.parent.mkdir()
    curl.write_text(f"#!/bin/sh\ncat > '{tmp_path}/sent'\ncat '{tmp_path}/reply'\n")
    curl.chmod(0o755)

    def run(name, *words, reply=None):
        env = {**os.environ, "PATH": f"{curl.parent}:{os.environ['PATH']}", "XTS_ALLOCATOR_TOKEN": "t"}
        (tmp_path / "sent").unlink(missing_ok=True)
        (tmp_path / "reply").write_text(json.dumps(reply))
        done = subprocess.run(["bash", "-c", commands[name]["command"], "xts", *words], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=30)
        sent = tmp_path / "sent"
        return done, json.loads(sent.read_text()) if sent.exists() else None
    return run


def test_the_command_looks_first_and_loads_with_yes(command, tmp_path):
    (tmp_path / "my lab.yml").write_text(SETUP)
    changes = [{"do": "change", "what": "box", "name": "r/s", "fields": ["configs"]}]
    done, sent = command("setup_load", "my lab.yml", reply={"applied": False, "changes": changes})
    assert sent == {"setup": SETUP, "apply": False}
    assert done.stdout == "change box r/s (configs)\nNothing is changed yet. Add --yes to load it.\n", done.stderr
    done, sent = command("setup_load", "my lab.yml", "--yes", reply={"applied": True, "changes": changes})
    assert sent["apply"] is True and done.stdout.endswith("Loaded.\n")


def test_the_command_fails_with_every_fault(command, tmp_path):
    (tmp_path / "lab.yml").write_text(SETUP)
    done, _ = command("setup_load", "lab.yml", reply={"error": "The setup was not loaded", "problems": ["one", "two"]})
    assert done.returncode == 1
    assert done.stderr == "Error: The setup was not loaded\n  one\n  two\n"
    for words in ((), ("lab.yml", "two.yml"), ("missing.yml",)):
        done, sent = command("setup_load", *words)
        assert (done.returncode, sent) == (1, None)


def test_run_sh_names_a_setup_file_that_is_not_there(tmp_path):
    done = subprocess.run(["bash", str(Path("run.sh").resolve()), "start", "missing.yml"], cwd=tmp_path,
                          capture_output=True, text=True, timeout=30,
                          env={**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"})
    assert done.returncode == 1
    assert "There is no setup file missing.yml" in done.stdout + done.stderr
