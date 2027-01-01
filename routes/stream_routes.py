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

"""Routes for stream servers: list, add, change, remove, test, and choose a box's."""

from functools import wraps

from sanic import Blueprint
from sanic.response import json
from sqlalchemy.exc import IntegrityError

from auth import ROLE_ADMIN, require_auth
from box_setup import (
    at_holder, check_address, check_name, check_names, check_streams, no_room_for_streams, refuse_unknown,
)
from input_validation import ValidationError
from logging_config import get_logger
from models import BoxConfig, Device, Rack, SessionLocal, StreamServer
from rate_limiter import rate_limit, user_email_identifier
from routes.setup_routes import note
from stream_check import check_streams_of

stream_routes = Blueprint("stream_routes")
logger = get_logger()


def in_session(handler):
    """Give a route a session, and turn what goes wrong into a reply."""
    @wraps(handler)
    async def wrapper(request, *args, **kwargs):
        session = SessionLocal()
        try:
            return await handler(request, session, *args, **kwargs)
        except ValidationError as e:
            return json({"error": str(e)}, status=400)
        except IntegrityError:
            return json({"error": "There is a stream server of that name already"}, status=409)
        except Exception as e:
            logger.error(f"Stream server error: {e}", exc_info=True)
            return json({"error": "Internal server error"}, status=500)
        finally:
            session.rollback()
            session.close()
    return wrapper


def _body(request, *known):
    data = request.json
    if not isinstance(data, dict):
        raise ValidationError("the request must be a JSON object")
    for key in data:
        if key not in known:
            raise ValidationError(f"{key} is not known here")
    return data


def _box_name(device):
    return f"{device.rack.name}/{device.slot_name}"


def _shown(server, devices, configs):
    return {
        "id": server.id,
        "name": server.name,
        "address": server.address,
        "at_holder": at_holder(server.address),
        "streams": server.streams,
        "boxes": [{"slot_id": d.id, "name": _box_name(d)} for d in devices if server.name in (d.streamers or [])],
        "configs": [c.name for c in configs if server.name in (c.streamers or [])],
    }


def _reply(session, server, status=200):
    devices = session.query(Device).join(Rack).order_by(Rack.name, Device.slot_name).all()
    return json(_shown(server, devices, session.query(BoxConfig).all()), status=status)


def _use_in(session, server, slot_ids):
    """Make these boxes, and no others, have the server among their own."""
    if not isinstance(slot_ids, list) or any(type(slot_id) is not int for slot_id in slot_ids):
        raise ValidationError("boxes must be a list of slot ids")
    left = set(slot_ids)
    for device in session.query(Device):
        names = device.streamers or []
        if device.id in left:
            left.discard(device.id)
            if server.name not in names:
                _set(device, [*names, server.name])
        elif server.name in names:
            _set(device, [name for name in names if name != server.name])
    if left:
        raise ValidationError(f"there is no slot {min(left)}")


def _set(device, names):
    why = names and no_room_for_streams(device.device_config)
    if why:
        raise ValidationError(f"{_box_name(device)} can't be given streams: {why}")
    device.streamers = names or None


@stream_routes.get("/stream_servers")
@require_auth()
@rate_limit(max_requests=60, window_seconds=60, identifier_fn=user_email_identifier)
@in_session
async def list_stream_servers(request, session):
    """Every stream server, its streams, and the boxes and configurations that use it."""
    devices = session.query(Device).join(Rack).order_by(Rack.name, Device.slot_name).all()
    configs = session.query(BoxConfig).order_by(BoxConfig.name).all()
    servers = session.query(StreamServer).order_by(StreamServer.name)
    return json({"stream_servers": [_shown(server, devices, configs) for server in servers]})


@stream_routes.post("/stream_servers")
@require_auth(ROLE_ADMIN)
@rate_limit(max_requests=30, window_seconds=60, identifier_fn=user_email_identifier)
@in_session
async def add_stream_server(request, session):
    """Add a stream server, and give it to boxes."""
    data = _body(request, "name", "address", "streams", "boxes")
    server = StreamServer(name=check_name(data.get("name"), "name"), address=check_address(data.get("address")),
                          streams=check_streams(data.get("streams")))
    session.add(server)
    session.flush()
    _use_in(session, server, data.get("boxes", []))
    session.commit()
    note(request, "stream_server_add", f"Added stream server {server.name}")
    return _reply(session, server, status=201)


def _found(session, server_id):
    return session.query(StreamServer).filter(StreamServer.id == server_id).first()


_NONE = {"error": "There is no such stream server"}


@stream_routes.put("/stream_servers/<server_id:int>")
@require_auth(ROLE_ADMIN)
@rate_limit(max_requests=30, window_seconds=60, identifier_fn=user_email_identifier)
@in_session
async def change_stream_server(request, session, server_id):
    """Change what is given of a stream server; a new name reaches what refers to it."""
    data = _body(request, "name", "address", "streams", "boxes")
    server = _found(session, server_id)
    if server is None:
        return json(_NONE, status=404)
    if "name" in data:
        old, server.name = server.name, check_name(data["name"], "name")
        session.flush()
        for model in (Device, BoxConfig):
            for row in session.query(model):
                if old in (row.streamers or []):
                    row.streamers = [server.name if name == old else name for name in row.streamers]
    if "address" in data:
        server.address = check_address(data["address"])
    if "streams" in data:
        server.streams = check_streams(data["streams"])
    if "boxes" in data:
        _use_in(session, server, data["boxes"])
    session.commit()
    note(request, "stream_server_change", f"Changed stream server {server.name}")
    return _reply(session, server)


@stream_routes.delete("/stream_servers/<server_id:int>")
@require_auth(ROLE_ADMIN)
@rate_limit(max_requests=30, window_seconds=60, identifier_fn=user_email_identifier)
@in_session
async def remove_stream_server(request, session, server_id):
    """Remove a stream server, from every box and configuration too."""
    server = _found(session, server_id)
    if server is None:
        return json(_NONE, status=404)
    name = server.name
    for model in (Device, BoxConfig):
        for row in session.query(model):
            if name in (row.streamers or []):
                row.streamers = [other for other in row.streamers if other != name] or None
    session.delete(server)
    session.commit()
    note(request, "stream_server_remove", f"Removed stream server {name}")
    return json({"message": f"{name} is removed"})


@stream_routes.post("/set_streamers")
@require_auth(ROLE_ADMIN)
@rate_limit(max_requests=60, window_seconds=60, identifier_fn=user_email_identifier)
@in_session
async def set_streamers(request, session):
    """Choose the stream servers of one box, beside those of its configuration."""
    data = _body(request, "slot_id", "streamers")
    slot_id = data.get("slot_id")
    device = session.query(Device).filter(Device.id == slot_id).first() if type(slot_id) is int else None
    if device is None:
        return json({"error": "There is no such slot"}, status=404)
    names = check_names(data.get("streamers"), "streamers")
    refuse_unknown(session, StreamServer, names, "stream server")
    _set(device, names)
    session.commit()
    note(request, "streamers_set", f"Chose the streams of {_box_name(device)}", {"streamers": names})
    return json({"slot_id": device.id, "streamers": names})


@stream_routes.post("/test_stream_server")
@require_auth(ROLE_ADMIN)
@rate_limit(max_requests=20, window_seconds=60, identifier_fn=user_email_identifier)
@in_session
async def test_stream_server(request, session):
    """Fetch the start of each stream from this server, saved or not. Says only
    whether that works, never what was fetched."""
    data = _body(request, "address", "streams")
    address, streams = check_address(data.get("address")), check_streams(data.get("streams"))
    if at_holder(address):
        raise ValidationError("this server is on the computer of whoever has the box, so it can only be tested there")
    return json({"results": await check_streams_of(address, streams)})
