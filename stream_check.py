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

"""Tests whether streams can be fetched: the playlist or manifest, and a part of it."""

import asyncio
import re
import time
import xml.etree.ElementTree as ElementTree
from typing import Any, Dict, List
from urllib.parse import urljoin, urlsplit

import httpx

from box_setup import stream_address

ANSWER_S = 5
STREAM_S = 15
AT_ONCE = 8
MOST = 2 * 1024 * 1024  # of a playlist or manifest
PART = 64 * 1024


class Fault(Exception):
    """Why a stream can't be fetched, in words."""


class Unreachable(Fault):
    """The server itself does not answer, so none of its streams would."""


async def _fetch(client, address: str, what: str, most: int, headers=None):
    """The start of what is at an address, and where a redirect led."""
    try:
        async with client.stream("GET", address, headers=headers) as response:
            if response.status_code not in (200, 206):
                why = "is not there" if response.status_code in (404, 410) else "is refused"
                raise Fault(f"{what} {why} ({response.status_code})")
            found = b""
            async for chunk in response.aiter_bytes():
                found += chunk
                if len(found) >= most:
                    break
            if not found:
                raise Fault(f"{what} is empty")
            return found[:most], str(response.url)
    except httpx.ConnectTimeout as e:
        raise Unreachable(f"the server does not answer within {ANSWER_S} s") from e
    except httpx.ConnectError as e:
        why = re.sub(r"^\[Errno -?\d+\] ", "", str(e)) or "no connection"
        raise Unreachable(f"the server can't be reached: {why}") from e
    except httpx.TimeoutException as e:
        raise Fault(f"{what} does not arrive within {ANSWER_S} s") from e
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
        raise Fault(f"{what} can't be fetched: {e}") from e


async def _part(client, address: str) -> None:
    await _fetch(client, address, "a part of it", PART, {"Range": f"bytes=0-{PART - 1}"})


def _lines(playlist: bytes) -> List[str]:
    lines = [line.strip() for line in playlist.decode("utf-8-sig", "replace").splitlines()]
    if not lines or lines[0] != "#EXTM3U":
        raise Fault("what is there is no HLS playlist")
    return lines


async def _hls(client, playlist: bytes, address: str) -> None:
    lines = _lines(playlist)
    if any(line.startswith("#EXT-X-STREAM-INF") for line in lines):
        at = next(n for n, line in enumerate(lines) if line.startswith("#EXT-X-STREAM-INF"))
        inner = next((line for line in lines[at:] if line and not line.startswith("#")), None)
        if not inner:
            raise Fault("its playlist names no other playlist")
        playlist, address = await _fetch(client, urljoin(address, inner), "the playlist it names", MOST)
        lines = _lines(playlist)
    parts = [line for line in lines if line and not line.startswith("#")]
    if not parts:
        raise Fault("its playlist names no parts")
    await _part(client, urljoin(address, parts[-1]))  # The oldest of a live stream may be gone by now.


def _first_part(manifest: bytes, address: str) -> str:
    """The address of the first thing a DASH player fetches."""
    if b"<!DOCTYPE" in manifest or b"<!ENTITY" in manifest:
        raise Fault("what is there is no DASH manifest")
    try:
        root = ElementTree.fromstring(manifest)
    except ElementTree.ParseError as e:
        raise Fault("what is there is no DASH manifest") from e
    if root.tag.rsplit("}", 1)[-1] != "MPD":
        raise Fault("what is there is no DASH manifest")

    def first(element, tag):
        return next((child for child in element if child.tag.rsplit("}", 1)[-1] == tag), None)

    chain = [root]
    for tag in ("Period", "AdaptationSet", "Representation"):
        element = first(chain[-1], tag)
        if element is None:
            raise Fault("its manifest names no video or sound")
        chain.append(element)
    based = False
    for element in chain:
        base = first(element, "BaseURL")
        if base is not None and (base.text or "").strip():
            address, based = urljoin(address, base.text.strip()), True
    shown = chain[-1]
    for element in reversed(chain):
        template, listed = first(element, "SegmentTemplate"), first(element, "SegmentList")
        if template is not None:
            name = template.get("initialization") or template.get("media") or ""
            number = template.get("startNumber", "1")
            for key, value in (("RepresentationID", shown.get("id", "")), ("Bandwidth", shown.get("bandwidth", "")),
                               ("Number", number)):
                name = name.replace(f"${key}$", value)
            if not name or "$" in name:
                break
            return urljoin(address, name)
        if listed is not None:
            start, segment = first(listed, "Initialization"), first(listed, "SegmentURL")
            name = (start.get("sourceURL") if start is not None else None) or (
                segment.get("media") if segment is not None else None)
            if not name:
                break
            return urljoin(address, name)
    if based:
        return address
    raise Fault("its manifest is there, but this test can't tell where its parts are")


async def _check(client, address: str) -> Dict[str, Any]:
    started = time.monotonic()
    kind = urlsplit(address).path.lower().rsplit(".", 1)[-1]
    if kind in ("m3u8", "mpd"):
        what = "its playlist" if kind == "m3u8" else "its manifest"
        found, at = await _fetch(client, address, what, MOST)
        if kind == "m3u8":
            await _hls(client, found, at)
        else:
            await _part(client, _first_part(found, at))
        said = f"{what[4:].capitalize()} and a part of it"
    else:
        await _fetch(client, address, "the file", PART, {"Range": f"bytes=0-{PART - 1}"})
        said = "The file"
    return {"ok": True, "said": f"{said} fetched in {time.monotonic() - started:.1f} s"}


async def check_streams_of(address: str, streams: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """Whether each stream of a server can be fetched from here, and if not, why."""
    gate = asyncio.Semaphore(AT_ONCE)
    down: List[str] = []

    async def one(client, stream):
        async with gate:
            try:
                if down:
                    raise Fault(down[0])
                result = await asyncio.wait_for(_check(client, stream_address(address, stream["path"])), STREAM_S)
            except asyncio.TimeoutError:
                result = {"ok": False, "said": f"It took more than {STREAM_S} s"}
            except Fault as e:
                if isinstance(e, Unreachable):
                    down.append(str(e))
                result = {"ok": False, "said": str(e)[0].upper() + str(e)[1:]}
            return {"name": stream["name"], **result}

    async with httpx.AsyncClient(timeout=ANSWER_S, follow_redirects=True, max_redirects=5) as client:
        return await asyncio.gather(*(one(client, stream) for stream in streams))
