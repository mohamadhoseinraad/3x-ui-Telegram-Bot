"""
XUI Panel API interactions - Multi-server support
"""
import requests
import json
import logging
import time
from datetime import datetime
import uuid
from urllib.parse import quote
import config
from database import get_server, get_active_servers

logger = logging.getLogger(__name__)

# Session timeout in seconds (30 minutes)
SESSION_TIMEOUT = 1800

# Per-server session state
# Structure: { server_id: { 'session': requests.Session, 'authenticated': bool, 'last_login': float, 'config': dict } }
_server_sessions = {}


class ClientCreationUncertain(RuntimeError):
    """The panel may have applied a create request without confirming it."""


def uses_proxy(srv, server_id):
    if srv.get("use_proxy") is not None:
        return bool(srv["use_proxy"])
    selected = config.XUI_PROXY_SERVER_IDS
    return config.XUI_USE_PROXY and (not selected or str(server_id) in selected)


def uses_local_dns(srv, server_id):
    if srv.get("local_dns") is not None:
        return bool(srv["local_dns"])
    return str(server_id) in config.XUI_LOCAL_DNS_SERVER_IDS


def _get_server_config(server_id):
    """Fetch server config from DB."""
    srv = get_server(server_id)
    if not srv:
        logger.error(f"Server not found: {server_id}")
        return None
    if srv.get("type") == "manual":
        return None
    if uses_proxy(srv, server_id) and not config.TELEGRAM_PROXY_URL:
        logger.warning("No proxy configured for proxied panel")
        return None
    srv["url"] = srv["url"].rstrip("/")
    return srv


def _get_session(server_id, force_refresh=False):
    """
    Get or create a requests.Session for the given server.
    Returns (session, server_config) or (None, None) on failure.
    """
    global _server_sessions

    srv = _get_server_config(server_id)
    if not srv:
        return None, None

    state = _server_sessions.get(server_id)
    if state is None or force_refresh or state['config'] != srv:
        state = {
            'session': requests.Session(),
            'authenticated': False,
            'last_login': 0,
            'config': srv,
        }
        state['session'].trust_env = False
        if uses_proxy(srv, server_id):
            # Requests uses socks5h for DNS resolution through the proxy.
            proxy = config.TELEGRAM_PROXY_URL
            if proxy.lower().startswith("socks5://") and not uses_local_dns(srv, server_id):
                proxy = "socks5h://" + proxy[len("socks5://"):]
            state['session'].proxies.update({"http": proxy, "https": proxy})
        state['session'].headers.update({'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'})
        _server_sessions[server_id] = state
    else:
        # Refresh config in case it changed
        state['config'] = srv

    return state['session'], state['config']


def login_to_xui(server_id, force=False):
    """Login to a specific XUI server."""
    session, srv = _get_session(server_id)
    if not session or not srv:
        return False

    state = _server_sessions[server_id]
    current_time = time.time()

    # Already logged in and session fresh
    if state['authenticated'] and (current_time - state['last_login']) < SESSION_TIMEOUT and not force:
        return True

    url = f"{srv['url']}/login"
    data = {"username": srv['username'], "password": srv['password']}

    state["authenticated"] = False
    try:
        session.headers.pop("X-CSRF-Token", None)
        token_url = f"{srv['url']}/csrf-token"
        token = _csrf_token(session, token_url)
        if token:
            session.headers["X-CSRF-Token"] = token
        response = session.post(url, json=data, timeout=20, allow_redirects=False)
        if response.status_code != 200 or response.json().get("success") is not True:
            return False
        if token:
            # Login can rotate the session cookie and its token.
            session.headers["X-CSRF-Token"] = _csrf_token(session, token_url) or token

        # Probe a read-only route. Never discover the version by replaying a write.
        probe = session.get(f"{srv['url']}/panel/api/clients/list", timeout=20, allow_redirects=False)
        if (probe.status_code == 404 or probe.is_redirect
                or (probe.ok and "text/html" in probe.headers.get("Content-Type", ""))):
            state["clients_api"] = False
        else:
            probe.raise_for_status()
            state["clients_api"] = probe.json().get("success") is True
            if not state["clients_api"]:
                return False
        state.update(authenticated=True, last_login=current_time)
        return True
    except (requests.RequestException, ValueError, AttributeError):
        logger.warning("Panel authentication failed for %s", server_id)
        return False


def _csrf_token(session, url):
    response = session.get(url, timeout=10, allow_redirects=False)
    if response.status_code == 404 or response.is_redirect:
        return None
    response.raise_for_status()
    try:
        token = response.json().get("obj")
    except ValueError:
        return None  # Some legacy panels serve HTML for unknown paths.
    return token if isinstance(token, str) else None


def ensure_authenticated(server_id):
    return login_to_xui(server_id)


def _request(server_id, method, path, **kwargs):
    state = _server_sessions[server_id]
    url = f"{state['config']['url']}/panel/api/{path}"
    send = getattr(state["session"], method)
    response = send(url, timeout=20, allow_redirects=False, **kwargs)
    if response.status_code in (401, 403):
        if login_to_xui(server_id, force=True) and _server_sessions[server_id] is state:
            response = send(url, timeout=20, allow_redirects=False, **kwargs)
    response.raise_for_status()
    return response.json()


def _v3_clients(server_id, srv):
    result = _request(server_id, "get", "clients/list")
    if not result.get("success"):
        raise ValueError("Could not list clients")
    for row in result["obj"]:
        if int(srv["inbound_id"]) in row["inboundIds"] and row.get("uuid"):
            yield dict(row, id=row["uuid"])


def get_client_status(server_id, email):
    """Get status of a client on a specific server."""
    if not ensure_authenticated(server_id):
        return None

    try:
        route = "clients/traffic" if _server_sessions[server_id]["clients_api"] else "inbounds/getClientTraffics"
        result = _request(server_id, "get", f"{route}/{quote(email, safe='')}")
        if not result.get("success") or not result.get("obj"):
            return None
        return _status(server_id, email, result["obj"])
    except (requests.RequestException, ValueError, KeyError):
        return None


def _status(server_id, email, data):
    try:
        total_bytes = data.get('total', 0)
        used_bytes = data.get('up', 0) + data.get('down', 0)
        remaining_bytes = max(0, total_bytes - used_bytes)
        remaining_gb = round(remaining_bytes / (1024 ** 3), 2)

        expiry_time = data.get('expiryTime', 0) / 1000
        remaining_seconds = max(0, expiry_time - time.time())

        remaining_days = int(remaining_seconds // 86400)
        remaining_hours = int((remaining_seconds % 86400) // 3600)

        if remaining_days > 0:
            remaining_time_display = f"{remaining_days} روز"
            if remaining_hours > 0:
                remaining_time_display += f" و {remaining_hours} ساعت"
        else:
            remaining_time_display = f"{remaining_hours} ساعت"

        return {
            'email': email,
            'server_id': server_id,
            'remaining_gb': remaining_gb,
            'remaining_days': remaining_days,
            'remaining_hours': remaining_hours,
            'remaining_time_display': remaining_time_display,
            'total_gb': round(total_bytes / (1024 ** 3), 2),
            'expiry_time_ms': int(data.get('expiryTime', 0)),
            'expiry_date': datetime.fromtimestamp(expiry_time).strftime('%Y-%m-%d'),
            'is_active': data.get('enable', False),
            'subId': data.get('subId', None)
        }
    except Exception as e:
        logger.error(f"Error parsing client status on '{server_id}': {e}")
        return None


def create_client(server_id, email, total_gb, expiry_time_ms, *, require_confirmed_result=False):
    """Create a new client on a specific server."""
    if not ensure_authenticated(server_id):
        return None, f"Failed to login to server '{server_id}'"

    srv = _server_sessions[server_id]["config"]

    client_id = str(uuid.uuid4())
    total_gb = int(total_gb)

    settings = {
        "clients": [{
            "id": client_id,
            "flow": "",
            "email": email,
            "limitIp": 0,
            "totalGB": total_gb,
            "expiryTime": expiry_time_ms,
            "enable": True,
            "subId": str(uuid.uuid4())[:16],
            "reset": 0
        }]
    }

    payload = {
        "id": srv['inbound_id'],
        "settings": json.dumps(settings, ensure_ascii=False)
    }

    try:
        path = "inbounds/addClient"
        if _server_sessions[server_id]["clients_api"]:
            path = "clients/add"
            client = dict(settings["clients"][0], tgId=0)
            payload = {"client": client, "inboundIds": [int(srv["inbound_id"])]}
        data = _request(server_id, "post", path, json=payload)
        if require_confirmed_result and not isinstance(data.get("success"), bool):
            raise ClientCreationUncertain("Missing creation result")
        if not data.get("success"):
            return None, data.get("msg", "Error adding client")

        return client_id, None
    except Exception as e:
        logger.error(f"Error creating client on '{server_id}': {e}")
        if require_confirmed_result and (
            not isinstance(e, requests.HTTPError) or e.response is None or e.response.status_code >= 500
        ):
            raise ClientCreationUncertain("The panel did not confirm client creation") from e
        return None, str(e)


def extend_client(server_id, email, client_id, additional_gb, new_expiry_time_ms=None):
    """Extend an existing client on a specific server."""
    if not ensure_authenticated(server_id):
        return False, f"Failed to login to server '{server_id}'"

    srv = _server_sessions[server_id]["config"]

    client_status = get_client_status(server_id, email)
    if not client_status:
        return False, "Could not find client information"

    current_total_gb = client_status['total_gb']
    new_total_gb = current_total_gb + additional_gb
    total_bytes = int(new_total_gb * (1024 ** 3))

    expiry_time_ms = int(new_expiry_time_ms if new_expiry_time_ms is not None else client_status["expiry_time_ms"])

    settings = {
        "clients": [{
            "id": client_id,
            "flow": "",
            "email": email,
            "limitIp": 0,
            "totalGB": total_bytes,
            "expiryTime": expiry_time_ms,
            "enable": True,
            "subId": client_status.get("subId") or client_id[:16],
            "reset": 0
        }]
    }

    payload = {
        "id": srv['inbound_id'],
        "settings": json.dumps(settings, ensure_ascii=False)
    }

    try:
        path = f"inbounds/updateClient/{quote(client_id, safe='')}"
        if _server_sessions[server_id]["clients_api"]:
            key = quote(email, safe="")
            result = _request(server_id, "get", f"clients/get/{key}")
            record = result.get("obj") or {}
            client = record.get("client") or {}
            if (not result.get("success") or client.get("uuid") != client_id
                    or int(srv["inbound_id"]) not in record.get("inboundIds", [])):
                return False, "Client does not match the configured inbound"
            path = f"clients/update/{key}"
            payload = dict(client, id=client_id, enable=True, expiryTime=expiry_time_ms,
                           totalGB=int(client["totalGB"] + additional_gb * 1024 ** 3))
            payload.pop("uuid")
            # The database record stores WireGuard allowedIPs as a string.
            payload.pop("allowedIPs", None)
        data = _request(server_id, "post", path, json=payload)
        if not data.get("success"):
            return False, f"Error updating client: {data.get('msg', 'Unknown error')}"

        return True, None
    except Exception as e:
        logger.error(f"Error extending client on '{server_id}': {e}")
        return False, str(e)


def get_all_clients(server_id):
    """Get all clients from a specific server."""
    if not ensure_authenticated(server_id):
        return None

    srv = _server_sessions[server_id]["config"]

    try:
        if _server_sessions[server_id]["clients_api"]:
            clients = list(_v3_clients(server_id, srv))
            for client in clients:
                client.update(inboundId=srv["inbound_id"], server_id=server_id,
                              server_name=srv.get("name", server_id))
                traffic = client.pop("traffic", None)
                status = (_status(server_id, client["email"], traffic) if traffic
                          else get_client_status(server_id, client["email"]))
                if status:
                    status.pop("subId", None)
                    client.update(status)
            return clients

        data = _request(server_id, "get", "inbounds/list")
        if not data.get("success"):
            logger.error(f"API error on '{server_id}': {data.get('msg', 'Unknown error')}")
            return None

        all_clients = []
        inbounds = data.get("obj", [])

        for inbound in inbounds:
            if str(inbound.get("id")) == str(srv['inbound_id']):
                settings = json.loads(inbound.get("settings", "{}"))
                clients = settings.get("clients", [])

                for client in clients:
                    client["inboundId"] = inbound.get("id")
                    client["server_id"] = server_id
                    client["server_name"] = srv.get('name', server_id)

                    if client.get("email"):
                        traffic_info = get_client_status(server_id, client.get("email"))
                        if traffic_info:
                            client.update({
                                "remaining_gb": traffic_info.get("remaining_gb"),
                                "total_gb": traffic_info.get("total_gb"),
                                "expiry_date": traffic_info.get("expiry_date"),
                                "remaining_time_display": traffic_info.get("remaining_time_display"),
                                "is_active": traffic_info.get("is_active")
                            })

                all_clients.extend(clients)

        return all_clients
    except Exception as e:
        logger.error(f"Error getting all clients from '{server_id}': {e}")
        return None


def get_all_clients_multi_server():
    """Get clients from ALL active servers."""
    results = []
    for server_id, name in get_active_servers():
        clients = get_all_clients(server_id)
        if clients:
            for c in clients:
                c['server_id'] = server_id
                c['server_name'] = name
            results.extend(clients)
    return results


def delete_client(server_id, client_id):
    """Delete a client from a specific server."""
    if not ensure_authenticated(server_id):
        return False, f"Failed to login to server '{server_id}'"

    srv = _server_sessions[server_id]["config"]

    try:
        if _server_sessions[server_id]["clients_api"]:
            matches = [c for c in _v3_clients(server_id, srv) if c["id"] == client_id]
            if len(matches) != 1:
                return False, "No unique client on configured inbound"
            client = matches[0]
            key = quote(client["email"], safe="")
            if len(client["inboundIds"]) > 1:
                data = _request(server_id, "post", f"clients/{key}/detach",
                                json={"inboundIds": [int(srv["inbound_id"])]})
            else:
                data = _request(server_id, "post", f"clients/del/{key}")
        else:
            data = _request(server_id, "post",
                            f"inbounds/{srv['inbound_id']}/delClient/{quote(client_id, safe='')}")
        if not data.get("success"):
            return False, f"API error: {data.get('msg', 'Unknown error')}"

        return True, None
    except Exception as e:
        logger.error(f"Error deleting client from '{server_id}': {e}")
        return False, str(e)


# ============================================================
# BACKWARD COMPATIBILITY WRAPPERS (single default server)
# ============================================================
def default_server_id():
    """Use the first active automated panel for web orders and legacy rows."""
    for server_id, _ in get_active_servers():
        if _get_server_config(server_id):
            return server_id
    return None


def _legacy_get_client_status(email):
    sid = default_server_id()
    return get_client_status(sid, email) if sid else None

def _legacy_create_client(email, total_gb, expiry_time_ms):
    sid = default_server_id()
    return create_client(sid, email, total_gb, expiry_time_ms) if sid else (None, "No server configured")

def _legacy_extend_client(email, client_id, additional_gb, new_expiry_time_ms=None):
    sid = default_server_id()
    return extend_client(sid, email, client_id, additional_gb, new_expiry_time_ms) if sid else (False, "No server configured")

def _legacy_get_all_clients():
    return get_all_clients_multi_server()

def _legacy_delete_client(client_id):
    """Delete a client - must search all servers to find it."""
    # Try to find the server_id from DB by client_id
    from database import DB_FILE
    import sqlite3
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('SELECT server_id FROM configs WHERE client_id = ?', (client_id,))
    row = cursor.fetchone()
    conn.close()
    if row and row[0]:
        return delete_client(row[0], client_id)
    # Fallback: try all active servers
    for sid, _ in get_active_servers():
        ok, err = delete_client(sid, client_id)
        if ok:
            return True, None
    return False, "Client not found on any server"


# Export legacy names for callers that haven't been migrated
ensure_authenticated_legacy = lambda: True  # no-op; not used by multi-server code
