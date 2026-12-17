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

from sanic import Blueprint
from sanic.response import json
from models import SessionLocal, Server
from datetime import datetime, timedelta, timezone
from logging_config import get_logger
from routes.utils import ensure_utc
import httpx
import asyncio
import ipaddress
import socket
from urllib.parse import urlparse
from auth import require_auth, ROLE_ADMIN
from config import Config

federation_routes = Blueprint("federation_routes")
logger = get_logger()


def url_problem(url):
    """Why a server URL can't be registered, or None. The master fetches
    from it, so only plain http(s) hosts are allowed: no credentials, no
    link-local or cloud-metadata addresses, and no loopback in production."""
    if not isinstance(url, str) or len(url) > 2048:
        return "url must be a string of at most 2048 characters"
    try:
        parsed = urlparse(url)
        port = parsed.port  # raises ValueError for a port that isn't 0-65535
    except ValueError:
        return "url is malformed (host or port)"
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "url must be http:// or https:// with a host"
    if port == 0:
        return "url port must be 1-65535"
    if parsed.username or parsed.password:
        return "url must not carry credentials"
    if parsed.query or parsed.fragment:
        return "url must not have a query or fragment"
    host = parsed.hostname.lower()
    # Two allocators on one machine is a development setup only.
    local_ok = Config.MODE in ("development", "test")
    if host == "metadata.google.internal" or (
            not local_ok and (host == "localhost" or host.endswith(".localhost"))):
        return f"url host {host} is not allowed"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    return _address_problem(ip, host, local_ok)


def _address_problem(ip, shown, local_ok):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or (ip.is_loopback and not local_ok):
        return f"url address {shown} is not allowed"
    return None


async def resolve_for_fetch(url):
    """Resolve a registered server's host once, just before the master
    fetches from it, and return (problem, address). A name can point at a
    forbidden address even when the URL itself passed url_problem(), so
    every address it resolves to is checked. The fetch then connects to
    the address checked here (pinned_get), never to a second lookup that
    could answer differently. A name that doesn't resolve, or resolves
    to nothing, is a problem too: the fetch never looks the name up
    itself, so there is always a checked address to connect to."""
    problem = url_problem(url)
    if problem:
        return problem, None
    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    local_ok = Config.MODE in ("development", "test")
    try:
        ipaddress.ip_address(host)
        return None, host  # a literal address: nothing to look up
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().run_in_executor(
            None, lambda: socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP))
    except socket.gaierror:
        return f"{host} does not resolve", None
    addresses = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        problem = _address_problem(ip, f"{host} ({ip})", local_ok)
        if problem:
            return problem, None
        addresses.append(str(ip))
    if not addresses:
        return f"{host} does not resolve", None
    return None, addresses[0]


async def fetch_problem(url):
    """Why a registered server can't be fetched from now, or None."""
    problem, _ = await resolve_for_fetch(url)
    return problem


async def pinned_get(client, url, path, address):
    """GET url+path from the address resolve_for_fetch() checked. The Host
    header and, for https, the TLS server name and certificate check stay
    on the registered host name. Redirects are not followed."""
    if not address:
        # Never fall back to the client's own lookup of the host name.
        raise ValueError(f"no checked address for {url}")
    parsed = urlparse(url)
    shown = f"[{address}]" if ":" in address else address
    netloc = shown if parsed.port is None else f"{shown}:{parsed.port}"
    host_header = parsed.hostname if parsed.port is None else f"{parsed.hostname}:{parsed.port}"
    return await client.get(
        parsed._replace(netloc=netloc).geturl() + path,
        headers={"Host": host_header},
        extensions={"sni_hostname": parsed.hostname},
        follow_redirects=False)


@federation_routes.post("/register")
@require_auth(ROLE_ADMIN)
async def register_server(request):
    """
    Register a slave server with the master.
    Slaves send: name, url, location, metadata
    """
    session = SessionLocal()
    try:
        data = request.json
        
        name = data.get("name")
        url = data.get("url")
        location = data.get("location")
        server_metadata = data.get("metadata", {})
        
        if not name or not url:
            return json({"error": "name and url are required"}, status=400)
        problem = url_problem(url)
        if problem:
            return json({"error": problem}, status=400)
        url = url.rstrip("/")
        
        # Check if server already exists
        server = session.query(Server).filter(Server.name == name).first()
        
        if server:
            # Update existing server
            server.url = url
            server.location = location
            server.server_metadata = server_metadata
            server.status = "online"
            server.last_heartbeat = datetime.now(timezone.utc)
            logger.info(f"Server updated: {name} at {url}")
        else:
            # Create new server
            server = Server(
                name=name,
                url=url,
                location=location,
                role="slave",
                status="online",
                last_heartbeat=datetime.now(timezone.utc),
                server_metadata=server_metadata
            )
            session.add(server)
            logger.info(f"New server registered: {name} at {url}")
        
        session.commit()
        
        return json({
            "message": "Server registered successfully",
            "server_id": server.id,
            "name": server.name,
            "status": server.status
        }, status=200)
    
    except Exception as e:
        session.rollback()
        logger.error(f"Server registration error: {str(e)}", exc_info=True)
        return json({"error": str(e)}, status=500)
    finally:
        session.close()


@federation_routes.post("/heartbeat")
@require_auth(ROLE_ADMIN)
async def heartbeat(request):
    """
    Receive heartbeat from slave server.
    Slaves send: name, device_count, status
    """
    session = SessionLocal()
    try:
        data = request.json

        name = data.get("name")
        raw_count = data.get("device_count", 0)
        status = data.get("status", "online")

        if not name:
            return json({"error": "name is required"}, status=400)
        try:
            device_count = int(raw_count) if raw_count is not None else 0
        except (TypeError, ValueError):
            return json({"error": "device_count must be an integer"}, status=400)
        
        server = session.query(Server).filter(Server.name == name).first()
        
        if not server:
            return json({"error": f"Server {name} not registered"}, status=404)
        
        # Update heartbeat
        server.last_heartbeat = datetime.now(timezone.utc)
        server.device_count = device_count
        server.status = status
        
        session.commit()
        
        return json({
            "message": "Heartbeat received",
            "server_id": server.id,
            "status": server.status
        }, status=200)
    
    except Exception as e:
        session.rollback()
        logger.error(f"Heartbeat error: {str(e)}", exc_info=True)
        return json({"error": str(e)}, status=500)
    finally:
        session.close()


@federation_routes.get("/servers")
async def list_servers(request):
    """
    List all registered servers.
    Query parameters:
    - status: filter by status (online, offline, unreachable)
    """
    session = SessionLocal()
    try:
        query = session.query(Server)

        # Filter by status if provided — cap length so unbounded input
        # cannot flow into SQLAlchemy bind params and 500.
        status_filter = request.args.get("status")
        if status_filter:
            if len(status_filter) > 64:
                return json({"error": "status filter too long (max 64)"}, status=400)
            query = query.filter(Server.status == status_filter)
        
        servers = query.all()
        
        # Mark servers as offline if no heartbeat in last 5 minutes
        offline_threshold = datetime.now(timezone.utc) - timedelta(minutes=5)
        
        server_list = []
        for server in servers:
            # Check if server should be marked offline
            if server.last_heartbeat and ensure_utc(server.last_heartbeat) < offline_threshold:
                if server.status != "offline":
                    server.status = "offline"
                    session.commit()
            
            server_list.append({
                "id": server.id,
                "name": server.name,
                "url": server.url,
                "location": server.location,
                "role": server.role,
                "status": server.status,
                "device_count": server.device_count,
                "last_heartbeat": server.last_heartbeat.isoformat() + "Z" if server.last_heartbeat else None,
                "metadata": server.server_metadata
            })
        
        return json({
            "servers": server_list,
            "total": len(server_list)
        }, status=200)
    
    except Exception as e:
        logger.error(f"Error listing servers: {str(e)}", exc_info=True)
        return json({"error": str(e)}, status=500)
    finally:
        session.close()


@federation_routes.get("/servers/<server_id:int>")
async def get_server_details(request, server_id):
    """
    Get details for a specific server.
    """
    session = SessionLocal()
    try:
        server = session.query(Server).filter(Server.id == server_id).first()
        
        if not server:
            return json({"error": f"Server {server_id} not found"}, status=404)
        
        server_details = {
            "id": server.id,
            "name": server.name,
            "url": server.url,
            "location": server.location,
            "role": server.role,
            "status": server.status,
            "device_count": server.device_count,
            "last_heartbeat": server.last_heartbeat.isoformat() + "Z" if server.last_heartbeat else None,
            "metadata": server.server_metadata,
            "created_at": server.created_at.isoformat() + "Z",
            "updated_at": getattr(server, "updated_at").isoformat() + "Z" if hasattr(server, "updated_at") else server.created_at.isoformat() + "Z"
        }
        
        return json(server_details, status=200)
    
    except Exception as e:
        logger.error(f"Error getting server details: {str(e)}", exc_info=True)
        return json({"error": str(e)}, status=500)
    finally:
        session.close()


@federation_routes.get("/servers/<server_id:int>/devices")
async def get_server_devices(request, server_id):
    """
    Proxy request to slave server to get its devices.
    Master aggregates device listings from all slaves.
    """
    session = SessionLocal()
    try:
        server = session.query(Server).filter(Server.id == server_id).first()
        
        if not server:
            return json({"error": f"Server {server_id} not found"}, status=404)
        
        if server.status != "online":
            return json({"error": f"Server {server.name} is {server.status}"}, status=503)
        
        problem, address = await resolve_for_fetch(server.url)
        if problem:
            return json({"error": f"Server {server.name} cannot be fetched: {problem}"}, status=400)

        # Proxy request to slave server
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await pinned_get(client, server.url, "/list_slots", address)
                
                if response.status_code == 200:
                    data = response.json()
                    
                    # Add server context to response
                    return json({
                        "server_id": server.id,
                        "server_name": server.name,
                        "server_url": server.url,
                        "devices": data.get("slots", [])
                    }, status=200)
                else:
                    return json({
                        "error": f"Slave server returned status {response.status_code}"
                    }, status=response.status_code)
        
        except httpx.RequestError as e:
            logger.error(f"Error connecting to server {server.name}: {str(e)}")
            # Mark server as unreachable
            server.status = "unreachable"
            session.commit()
            return json({"error": f"Unable to reach server {server.name}"}, status=503)
    
    except Exception as e:
        logger.error(f"Error proxying to server: {str(e)}", exc_info=True)
        return json({"error": str(e)}, status=500)
    finally:
        session.close()


@federation_routes.get("/devices/federated")
async def list_all_federated_devices(request):
    """
    Aggregate device listings from all online slave servers.
    Returns combined view of all devices across the federation.
    """
    session = SessionLocal()
    try:
        # Get all online servers
        servers = session.query(Server).filter(Server.status == "online").all()
        
        all_devices = []
        server_errors = []
        
        # Query each server for devices
        async with httpx.AsyncClient(timeout=10.0) as client:
            for server in servers:
                problem, address = await resolve_for_fetch(server.url)
                if problem:
                    server_errors.append({"server": server.name, "error": problem})
                    continue
                try:
                    response = await pinned_get(client, server.url, "/list_slots", address)
                    
                    if response.status_code == 200:
                        data = response.json()
                        devices = data.get("slots", [])
                        
                        # Add server context to each device
                        for device in devices:
                            device["server_id"] = server.id
                            device["server_name"] = server.name
                            device["server_location"] = server.location
                        
                        all_devices.extend(devices)
                    else:
                        server_errors.append({
                            "server": server.name,
                            "error": f"HTTP {response.status_code}"
                        })
                
                except httpx.RequestError as e:
                    logger.error(f"Error connecting to server {server.name}: {str(e)}")
                    server_errors.append({
                        "server": server.name,
                        "error": "unreachable"
                    })
                    # Mark server as unreachable
                    server.status = "unreachable"
                    session.commit()
        
        return json({
            "devices": all_devices,
            "total_devices": len(all_devices),
            "servers_queried": len(servers),
            "errors": server_errors if server_errors else None
        }, status=200)
    
    except Exception as e:
        logger.error(f"Error fetching federated devices: {str(e)}", exc_info=True)
        return json({"error": str(e)}, status=500)
    finally:
        session.close()
