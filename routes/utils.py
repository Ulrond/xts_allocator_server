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

"""Shared utility functions for route handlers."""

from datetime import timezone


def ensure_utc(dt):
    """Make a datetime timezone-aware (UTC) if it is naive.

    SQLite strips timezone info from stored datetimes, so values read back
    are naive.  This helper re-attaches UTC so they can be compared with
    timezone-aware ``datetime.now(timezone.utc)`` values.
    """
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def build_target_id(device):
    """Build a stable allocation target identifier for a device."""
    rack_name = device.rack.name if device.rack else f"rack-{device.rack_id}"
    platform = device.platform or "unknown"
    return f"{platform}@{rack_name}/{device.slot_name}"


def normalize_tags(raw_tags):
    """Normalize tags/labels input to comma-separated lowercase string."""
    if raw_tags is None:
        return ""
    if isinstance(raw_tags, list):
        items = [str(tag).strip().lower() for tag in raw_tags if str(tag).strip()]
    else:
        items = [item.strip().lower() for item in str(raw_tags).split(",") if item.strip()]
    # Preserve order while removing duplicates.
    return ",".join(dict.fromkeys(items))
