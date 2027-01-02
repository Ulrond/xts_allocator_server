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

"""The setup file: stream servers, configurations, platforms, and which boxes use them.

It is the whole setup. Loading one replaces the one before it, so a server
can be switched from one setup to another. Boxes are never deleted."""

import json
from typing import Any, Dict, List

import yaml
from sqlalchemy import func

from box_setup import check_address, check_name, check_names, check_streams, no_room_for_streams
from input_validation import ValidationError, parse_yaml, validate_device_config
from models import BoxConfig, Device, PlatformConfig, Rack, StreamServer
from routes.device_routes import _coerce_str, normalize_external_equipment
from routes.utils import normalize_tags

MAX_SETUP = 1024 * 1024
TEXTS = ("platform", "description", "make", "model", "host_ipv4")
BOX_FIELDS = (*TEXTS, "tags", "control_uris", "external_equipment", "device_config")
BOX_KEYS = {*BOX_FIELDS, "streamers", "configs", "default"}
SECTIONS = ("streamers", "configs", "platforms", "boxes")


class SetupError(ValidationError):
    """Every fault found in a setup file."""

    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def read_setup(given: Any) -> Dict[str, Dict[str, Any]]:
    """The sections of a setup, from YAML text or a mapping."""
    if isinstance(given, str):
        if len(given) > MAX_SETUP:
            raise SetupError([f"the setup is longer than {MAX_SETUP} characters"])
        try:
            given = parse_yaml(given, "the setup")
        except ValidationError as e:
            raise SetupError([str(e)]) from e
    if not isinstance(given, dict) or not given:
        raise SetupError(["the setup must have streamers, configs, platforms or boxes"])
    problems = [f"{key}: not a part of a setup" for key in given if key not in SECTIONS]
    found = {}
    for section in SECTIONS:
        entries = given.get(section) or {}
        if not isinstance(entries, dict):
            problems.append(f"{section}: must be a mapping of names")
            entries = {}
        found[section] = {}
        for name, entry in entries.items():
            if entry is None:
                entry = {}
            if not isinstance(name, str) or not isinstance(entry, dict):
                problems.append(f"{section}.{name}: must be a name with a mapping")
            else:
                found[section][name] = entry
    if problems:
        raise SetupError(problems)
    return found


def _unknown(entry: Dict[str, Any], known) -> None:
    for key in entry:
        if key not in known:
            raise ValidationError(f"{key} is not known here")


def _streamer(name, entry, names):
    _unknown(entry, ("address", "streams"))
    return {"address": check_address(entry.get("address")), "streams": check_streams(entry.get("streams"))}


def _among(names: List[str], known, what: str) -> List[str]:
    for name in names:
        if name not in known:
            raise ValidationError(f"there is no {what} called {name}")
    return names


def _config(name, entry, names):
    _unknown(entry, ("streamers", "device_config"))
    config = validate_device_config(entry.get("device_config"))
    if isinstance(config, str):
        raise ValidationError("device_config must be a mapping here, not an address")
    streamers = _among(check_names(entry.get("streamers"), "streamers"), names["streamers"], "stream server")
    why = streamers and no_room_for_streams(config)
    if why:
        raise ValidationError(f"no streams can be added: {why}")
    return {"streamers": streamers, "device_config": config}


def _platform(name, entry, names):
    _unknown(entry, ("device_config",))
    config = validate_device_config(entry.get("device_config"))
    if not isinstance(config, dict):
        raise ValidationError("device_config must be a mapping here")
    if not isinstance(config.get("test", {}), dict):
        raise ValidationError("device_config.test must be a mapping")
    return {"device_config": config}


def _box(name, entry, names):
    _unknown(entry, BOX_KEYS)
    place = [part.strip() for part in name.split("/", 1)]
    if len(place) != 2 or not all(place):
        raise ValidationError("a box is named <rack>/<slot>")
    found = {key: _coerce_str(entry[key], key, 1024) for key in TEXTS if key in entry}
    if "tags" in entry:
        found["tags"] = normalize_tags(entry["tags"])
    if "control_uris" in entry:
        if not isinstance(entry["control_uris"], (dict, type(None))):
            raise ValidationError("control_uris must be a mapping")
        found["control_uris"] = json.loads(json.dumps(entry["control_uris"], default=str))
    if "external_equipment" in entry:
        found["external_equipment"] = normalize_external_equipment(entry["external_equipment"])
    if "device_config" in entry:
        found["device_config"] = validate_device_config(entry["device_config"])
    found["streamers"] = _among(check_names(entry.get("streamers"), "streamers"), names["streamers"], "stream server")
    found["configs"] = _among(check_names(entry.get("configs"), "configs"), names["configs"], "configuration")
    default = entry.get("default")
    if default is not None and default not in found["configs"]:
        raise ValidationError(f"its default, {default}, is not one of its configs")
    found["default_config"] = default
    return found


def _differences(row, wanted: Dict[str, Any]) -> List[str]:
    """Put the wanted values on a row; the fields that were different."""
    changed = []
    for field, value in wanted.items():
        if (getattr(row, field) or None) != (value or None):
            setattr(row, field, value)
            changed.append("default" if field == "default_config" else field)
    return changed


def load_setup(session, given: Any) -> List[Dict[str, Any]]:
    """Make the database hold this setup, and say what that changed. The
    caller commits it, or rolls it back to have only looked."""
    sections = read_setup(given)
    problems, wanted = [], {section: {} for section in SECTIONS}
    for section, check in (
            ("streamers", _streamer), ("configs", _config), ("platforms", _platform), ("boxes", _box)):
        for name, entry in sections[section].items():
            try:
                if section != "boxes":
                    check_name(name, "a name")
                    if name != name.strip():
                        raise ValidationError("a name may not start or end with a space")
                # A name whose own entry is at fault is still a name.
                wanted[section][name] = check(name, entry, sections)
            except ValidationError as e:
                problems.append(f"{section}.{name}: {e}")

    changes = []

    def say(do, what, name, fields=None):
        changes.append({"do": do, "what": what, "name": name, **({"fields": fields} if fields else {})})

    for section, model, what in (
            ("streamers", StreamServer, "stream server"),
            ("configs", BoxConfig, "configuration"),
            ("platforms", PlatformConfig, "platform")):
        rows = {row.name: row for row in session.query(model)}
        for name, values in wanted[section].items():
            if name not in rows:
                session.add(model(name=name, **values))
                say("add", what, name)
            elif fields := _differences(rows[name], values):
                say("change", what, name, fields)
        for name in rows.keys() - sections[section].keys():
            session.delete(rows[name])
            say("remove", what, name)

    seen = set()
    for name, values in wanted["boxes"].items():
        rack_name, slot_name = (part.strip() for part in name.split("/", 1))
        device = session.query(Device).join(Rack).filter(
            func.lower(Rack.name) == rack_name.lower(), func.lower(Device.slot_name) == slot_name.lower()).first()
        if device is None:
            if not values.get("platform"):
                problems.append(f"boxes.{name}: there is no such box; give it a platform to add it")
                continue
            rack = session.query(Rack).filter(Rack.name == rack_name).first()
            if rack is None:
                rack = Rack(name=rack_name)
                session.add(rack)
                session.flush()
            device = Device(rack_id=rack.id, slot_name=slot_name, state="free")
            _differences(device, values)
            session.add(device)
            session.flush()
            say("add", "box", name)
        elif device.id in seen:
            problems.append(f"boxes.{name}: the file has this box twice")
            continue
        elif fields := _differences(device, values):
            say("change", "box", name, fields)
        seen.add(device.id)
        uses_streams = device.streamers or any(
            wanted["configs"].get(config, {}).get("streamers") for config in device.configs or [])
        why = (uses_streams or device.configs) and no_room_for_streams(device.device_config)
        if why:
            problems.append(f"boxes.{name}: no configuration or streams can be added: {why}")
    for device in session.query(Device).join(Rack):
        if device.id not in seen:
            fields = _differences(device, {"streamers": None, "configs": None, "default_config": None})
            if fields:
                say("change", "box", f"{device.rack.name}/{device.slot_name}", fields)
    if problems:
        session.rollback()
        raise SetupError(problems)
    return changes


def told(change: Dict[str, Any]) -> str:
    """One change, in words."""
    fields = f" ({', '.join(change['fields'])})" if change.get("fields") else ""
    return f"{change['do']} {change['what']} {change['name']}{fields}"


def current_setup(session) -> str:
    """The setup the database holds, as a file that loads it again."""
    boxes = {}
    for device in session.query(Device).join(Rack).order_by(Rack.name, Device.slot_name):
        entry = {field: getattr(device, field) for field in BOX_FIELDS if getattr(device, field)}
        if "tags" in entry:
            entry["tags"] = entry["tags"].split(",")
        entry.update({key: getattr(device, key) for key in ("streamers", "configs") if getattr(device, key)})
        if device.default_config in (device.configs or []):
            entry["default"] = device.default_config
        boxes[f"{device.rack.name}/{device.slot_name}"] = entry
    platforms = {p.name: {"device_config": p.device_config}
                 for p in session.query(PlatformConfig).order_by(PlatformConfig.name)}
    setup = {
        "streamers": {s.name: {"address": s.address, "streams": s.streams}
                      for s in session.query(StreamServer).order_by(StreamServer.name)},
        "configs": {c.name: {"streamers": c.streamers or [],
                             **({"device_config": c.device_config} if c.device_config else {})}
                    for c in session.query(BoxConfig).order_by(BoxConfig.name)},
        **({"platforms": platforms} if platforms else {}),
        "boxes": boxes,
    }

    class Plain(yaml.SafeDumper):
        def ignore_aliases(self, data):
            return True

    return yaml.dump(setup, Dumper=Plain, sort_keys=False, allow_unicode=True)
