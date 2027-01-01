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

"""Stream servers as the dashboard sets them up, and the test of their streams."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import stream_check
from models import AuditLog, BoxConfig, Device, StreamServer
from stream_check import check_streams_of

LAB = {"name": "Lab A", "address": "https://streams-a.example.com",
       "streams": [{"name": "News in HLS", "path": "news/main.m3u8"}]}


@pytest.fixture
def call(test_client, auth_headers_admin):
    def send(method, path, body=None, headers=auth_headers_admin):
        send_it = getattr(test_client, method)
        return send_it(path, headers=headers, **({"json": body} if body is not None else {}))[1]
    return send


def streamers(db_session, device):
    db_session.expire_all()
    return db_session.get(Device, device.id).streamers


def test_a_server_is_added_to_two_boxes_and_each_is_given_its_streams(call, sample_devices, test_client, as_user):
    two = [device.id for device in sample_devices[:2]]
    added = call("post", "/stream_servers", {**LAB, "boxes": two})
    assert added.status == 201, added.text
    assert added.json["address"] == "https://streams-a.example.com/"
    assert [box["slot_id"] for box in added.json["boxes"]] == two
    for slot_id in two:
        given = test_client.post("/allocate_slot", headers=as_user("a@example.com"),
                                 json={"user": {"email": "a@example.com"}, "slot": {"id": slot_id}})[1].json
        assert given["device_config"]["test"]["streams"] == [
            {"name": "News in HLS", "address": "https://streams-a.example.com/news/main.m3u8"}]


def test_a_new_name_and_new_boxes_reach_everything(call, sample_devices, db_session):
    first, second = sample_devices[:2]
    server = call("post", "/stream_servers", {**LAB, "boxes": [first.id]}).json
    db_session.add(BoxConfig(name="soak", streamers=["Lab A"]))
    db_session.commit()
    changed = call("put", f"/stream_servers/{server['id']}", {"name": "Lab Z", "boxes": [second.id]})
    assert changed.status == 200, changed.text
    assert changed.json["configs"] == ["soak"]
    assert streamers(db_session, first) is None
    assert streamers(db_session, second) == ["Lab Z"]
    assert changed.json["streams"] == LAB["streams"]


def test_a_removed_server_is_gone_from_boxes_and_configurations(call, sample_devices, db_session):
    server = call("post", "/stream_servers", {**LAB, "boxes": [sample_devices[0].id]}).json
    db_session.add(BoxConfig(name="soak", streamers=["Lab A"]))
    db_session.commit()
    assert call("delete", f"/stream_servers/{server['id']}").status == 200
    assert streamers(db_session, sample_devices[0]) is None
    assert db_session.query(BoxConfig).one().streamers is None
    assert call("get", "/stream_servers").json == {"stream_servers": []}
    assert call("delete", f"/stream_servers/{server['id']}").status == 404
    assert [row.event_type for row in db_session.query(AuditLog).order_by(AuditLog.id)] == [
        "stream_server_add", "stream_server_remove"]


def test_the_streams_of_a_box_are_chosen(call, sample_devices, db_session):
    for name in ("Lab A", "Lab B"):
        call("post", "/stream_servers", {**LAB, "name": name})
    chosen = call("post", "/set_streamers", {"slot_id": sample_devices[0].id, "streamers": ["Lab B", "Lab A"]})
    assert chosen.status == 200, chosen.text
    assert streamers(db_session, sample_devices[0]) == ["Lab B", "Lab A"]
    refused = call("post", "/set_streamers", {"slot_id": sample_devices[0].id, "streamers": ["Lab C"]})
    assert (refused.status, refused.json["error"]) == (400, "there is no stream server called Lab C")
    assert streamers(db_session, sample_devices[0]) == ["Lab B", "Lab A"]
    assert call("post", "/set_streamers", {"slot_id": 99999, "streamers": []}).status == 404


@pytest.mark.parametrize("change, status", [
    ({"name": ""}, 400), ({"name": None}, 400), ({"address": "ftp://e.example"}, 400), ({"streams": []}, 400),
    ({"boxes": [99999]}, 400), ({"boxes": ["1"]}, 400), ({"boxes": [True]}, 400), ({"extra": 1}, 400),
])
def test_what_is_wrong_is_refused_and_nothing_is_kept(call, db_session, change, status):
    assert call("post", "/stream_servers", {**LAB, **change}).status == status
    assert db_session.query(StreamServer).count() == 0


def test_a_name_is_used_once(call):
    call("post", "/stream_servers", LAB)
    again = call("post", "/stream_servers", LAB)
    assert (again.status, again.json["error"]) == (409, "There is a stream server of that name already")
    other = call("post", "/stream_servers", {**LAB, "name": "Lab B"}).json
    assert call("put", f"/stream_servers/{other['id']}", {"name": "Lab A"}).status == 409


def test_a_box_whose_config_is_an_address_is_refused_streams(call, sample_devices, db_session):
    sample_devices[0].device_config = "https://e.example/b.yml"
    db_session.commit()
    refused = call("post", "/stream_servers", {**LAB, "boxes": [sample_devices[0].id]})
    assert refused.status == 400 and "TestRack1/Slot1 can't be given streams" in refused.json["error"]
    assert db_session.query(StreamServer).count() == 0


def test_only_an_admin_changes_or_tests(call, auth_headers_engineer, auth_headers_readonly, sample_devices, test_client):
    for method, path in (("post", "/stream_servers"), ("put", "/stream_servers/1"), ("delete", "/stream_servers/1"),
                         ("post", "/set_streamers"), ("post", "/test_stream_server")):
        body = None if method == "delete" else {}
        assert call(method, path, body, auth_headers_engineer).status == 403
        assert call(method, path, body, {}).status == 401
    assert call("get", "/stream_servers", headers=auth_headers_readonly).status == 200
    assert test_client.get("/stream_servers")[1].status == 401


DASH = '<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period><AdaptationSet>%s</AdaptationSet></Period></MPD>'
TEMPLATE = '<SegmentTemplate initialization="%s/$RepresentationID$.mp4" media="$Number$.m4s"/><Representation id="v1"/>'
FILES = {
    "/hls/main.m3u8": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlow/index.m3u8\n",
    "/hls/low/index.m3u8": "\ufeff#EXTM3U\r\n#EXTINF:4,\r\ngone.ts\r\n#EXTINF:4,\r\nlast.ts?k=1\r\n",
    "/hls/low/last.ts": "video",
    "/broken/main.m3u8": "#EXTM3U\n#EXTINF:4,\nmissing.ts\n",
    "/broken/empty.m3u8": "#EXTM3U\n",
    "/broken/page.m3u8": "<html>Sign in</html>",
    "/broken/nothing.ts": "",
    "/broken/bomb.mpd": '<!DOCTYPE x [<!ENTITY a "a">]><MPD/>',
    "/broken/page.mpd": "<html/>",
    "/dash/template.mpd": DASH % (TEMPLATE % "init"),
    "/dash/init/v1.mp4": "video",
    "/dash/missing.mpd": DASH % (TEMPLATE % "none"),
    "/dash/list.mpd": DASH % '<Representation><SegmentList><SegmentURL media="init/v1.mp4"/></SegmentList></Representation>',
    "/dash/base.mpd": DASH % "<Representation><BaseURL>init/v1.mp4</BaseURL></Representation>",
    "/dash/unsure.mpd": DASH % "<Representation/>",
}


@pytest.fixture
def media():
    """A web server of good and bad streams, and what it was asked for."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            asked.append(self.path)
            if path == "/moved.m3u8":
                self.send_response(302)
                self.send_header("Location", "/hls/main.m3u8")
                self.end_headers()
            elif path == "/private.m3u8":
                self.send_error(403)
            elif path not in FILES:
                self.send_error(404)
            else:
                body = FILES[path].encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/", asked
    server.shutdown()
    server.server_close()


def check(address, *paths):
    streams = [{"name": path, "path": path} for path in paths]
    return {result["name"]: result for result in asyncio.run(check_streams_of(address, streams))}


def test_a_stream_works_when_its_playlist_and_a_part_are_fetched(media):
    address, asked = media
    good = ("hls/main.m3u8", "moved.m3u8", "hls/low/last.ts", "dash/template.mpd", "dash/list.mpd", "dash/base.mpd")
    results = check(address, *good)
    assert {name: result["ok"] for name, result in results.items()} == dict.fromkeys(good, True), results
    assert results["hls/main.m3u8"]["said"].startswith("Playlist and a part of it fetched in ")
    # Not the first part: a live stream may have dropped it.
    assert "/hls/low/last.ts?k=1" in asked and "/hls/low/gone.ts" not in asked
    assert "/dash/init/v1.mp4" in asked


@pytest.mark.parametrize("path, said", [
    ("none.m3u8", "Its playlist is not there (404)"),
    ("private.m3u8", "Its playlist is refused (403)"),
    ("broken/main.m3u8", "A part of it is not there (404)"),
    ("broken/empty.m3u8", "Its playlist names no parts"),
    ("broken/page.m3u8", "What is there is no HLS playlist"),
    ("broken/nothing.ts", "The file is empty"),
    ("broken/bomb.mpd", "What is there is no DASH manifest"),
    ("broken/page.mpd", "What is there is no DASH manifest"),
    ("dash/missing.mpd", "A part of it is not there (404)"),
    ("dash/unsure.mpd", "Its manifest is there, but this test can't tell where its parts are"),
])
def test_a_stream_that_does_not_work_says_why(media, path, said):
    assert check(media[0], path)[path] == {"name": path, "ok": False, "said": said}


def test_a_server_that_is_not_there_fails_every_stream(media, monkeypatch):
    monkeypatch.setattr(stream_check, "AT_ONCE", 1)
    results = check("http://127.0.0.1:1/", *(f"{n}.ts" for n in range(20)))
    assert len(results) == 20
    assert all(result["said"].startswith("The server can't be reached: ") and "Errno" not in result["said"]
               for result in results.values())


def test_a_slow_stream_is_given_up_on(media, monkeypatch):
    async def never(client, address):
        await asyncio.sleep(60)
    monkeypatch.setattr(stream_check, "_check", never)
    monkeypatch.setattr(stream_check, "STREAM_S", 0.05)
    assert check(media[0], "a.ts")["a.ts"]["ok"] is False


def test_the_route_tests_what_is_not_saved_yet(call, monkeypatch):
    async def found(address, streams):
        return [{"name": streams[0]["name"], "ok": True, "said": address}]
    monkeypatch.setattr("routes.stream_routes.check_streams_of", found)
    body = {"address": LAB["address"], "streams": LAB["streams"]}
    assert call("post", "/test_stream_server", body).json == {
        "results": [{"name": "News in HLS", "ok": True, "said": "https://streams-a.example.com/"}]}
    for holder in ("http://localhost:8080/", "http://127.0.0.1/", "http://[::1]:80/"):
        refused = call("post", "/test_stream_server", {**body, "address": holder})
        assert refused.status == 400 and "only be tested there" in refused.json["error"]
