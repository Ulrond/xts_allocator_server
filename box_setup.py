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

"""What a box is given when it is allocated: its named configuration, its
stream servers, and its own device configuration laid over them."""

from copy import deepcopy
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit

from input_validation import ValidationError, validate_string
from models import BoxConfig, StreamServer

# Names that mean the computer of whoever has the box.
HOLDER_HOSTS = ("localhost", "127.0.0.1", "::1")
MAX_STREAMS = 200


def laid_over(base: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of base with the values of config in place of its own."""
    merged = deepcopy(base)
    for key, value in config.items():
        both = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = laid_over(merged[key], value) if both else deepcopy(value)
    return merged


def check_name(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text")
    name = validate_string(value, field, max_length=100)
    if not name.isprintable():
        raise ValidationError(f"{field} has a character that can't be shown")
    return name


def check_names(value: Any, field: str) -> List[str]:
    """A list of names, each once, in the order given."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValidationError(f"{field} must be a list of names")
    return list(dict.fromkeys(check_name(name, f"A name in {field}") for name in value))


def check_address(value: Any) -> str:
    """The http(s) address of a stream server, ending in a slash."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("address is required")
    value = value.strip()
    try:
        address = urlsplit(value)
        usable = address.scheme.lower() in ("http", "https") and address.hostname
        address.port  # Raises when it is no port.
    except ValueError:
        usable = False
    if not usable or len(value) > 1000 or not value.isprintable() or any(c.isspace() for c in value):
        raise ValidationError("address must be an http or https address")
    if "@" in address.netloc:
        raise ValidationError("address may not have a login in it")
    if address.query or address.fragment:
        raise ValidationError("address may not have a ? or # in it: put those in a stream's path")
    return value if value.endswith("/") else value + "/"


def check_streams(value: Any) -> List[Dict[str, str]]:
    """A server's streams: a name, and a path below the server's address."""
    if not isinstance(value, list) or not value:
        raise ValidationError("streams must list at least one stream")
    if len(value) > MAX_STREAMS:
        raise ValidationError(f"streams may list at most {MAX_STREAMS}")
    streams = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"name", "path"}:
            raise ValidationError("each stream must have a name and a path, and nothing else")
        name = check_name(entry["name"], "A stream's name")
        path = entry["path"].strip() if isinstance(entry["path"], str) else ""
        if not path or len(path) > 1000 or not path.isprintable():
            raise ValidationError(f"stream {name} needs a path")
        if path.startswith("/") or "://" in path.split("?")[0] or ".." in path.split("?")[0].split("/"):
            raise ValidationError(f"the path of stream {name} must be below the server's address")
        if any(stream["name"] == name for stream in streams):
            raise ValidationError(f"stream {name} is listed twice")
        streams.append({"name": name, "path": path})
    return streams


def at_holder(address: str) -> bool:
    """Whether a server is on the computer of whoever has the box."""
    return (urlsplit(address).hostname or "").lower() in HOLDER_HOSTS


def stream_address(server_address: str, path: str) -> str:
    return server_address + quote(path, safe="/%?&=:@+,;~!$'()*")


def no_room_for_streams(config: Any) -> Optional[str]:
    """Why streams can't be added to a device configuration, or None."""
    if isinstance(config, str):
        return "its device_config is an address, which the server does not read"
    test = (config or {}).get("test")
    if test is not None and not isinstance(test, dict):
        return "its device_config has a test that is no mapping"
    if test and not isinstance(test.get("streams", []), list):
        return "its device_config has test.streams that is no list"
    return None


def config_in_use(device) -> Optional[str]:
    """The name of the configuration a box has now, or would be given."""
    configs = device.configs or []
    for name in (device.config_in_use, device.default_config):
        if name in configs:
            return name
    return configs[0] if configs else None


def given_config(session, device) -> Any:
    """The device configuration given to whoever holds the box."""
    name = config_in_use(device)
    named = session.query(BoxConfig).filter(BoxConfig.name == name).first() if name else None
    wanted = list(dict.fromkeys((named.streamers or [] if named else []) + (device.streamers or [])))
    if not named and not wanted:
        return device.device_config
    given = laid_over(named.device_config or {} if named else {}, device.device_config or {})
    if not wanted:
        return given
    servers = {s.name: s for s in session.query(StreamServer).filter(StreamServer.name.in_(wanted))}
    test = given.setdefault("test", {})
    streams = test["streams"] = list(test.get("streams") or [])
    taken = {stream.get("name") for stream in streams if isinstance(stream, dict)}
    for server in (servers[name] for name in wanted if name in servers):
        for stream in server.streams:
            title = stream["name"]
            while title in taken:  # Two servers may each have a stream of this name.
                title = f"{title} ({server.name})"
            taken.add(title)
            streams.append({"name": title, "address": stream_address(server.address, stream["path"])})
    return given


def refuse_unknown(session, model, names: List[str], what: str) -> None:
    known = {name for (name,) in session.query(model.name)}
    for name in names:
        if name not in known:
            raise ValidationError(f"there is no {what} called {name}")
