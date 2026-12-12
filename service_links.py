"""Connection links for services provisioned through 3x-ui."""

from config import DOMAIN, HOST, IPDOMAIN, PORT, SUB_PATH, SUB_PORT, VLESS_TEXT
from database import get_server


def generate_vless_link(client_id, email, server_id=None):
    """Generate a VLESS link for the client using the correct server's settings."""
    srv = get_server(server_id) if server_id else None
    if srv:
        host = srv.get('host') or HOST or IPDOMAIN or DOMAIN
        port = srv.get('port') or PORT
        vless_text = srv.get('vless_text') or VLESS_TEXT
    else:
        host, port, vless_text = HOST or IPDOMAIN or DOMAIN, PORT, VLESS_TEXT

    return (
        f"vless://{client_id}@{host}:{port}"
        f"?{vless_text}"
        f"#{email}"
    )


def generate_sub_link(sub_id, server_id=None):
    """Generate a subscription link using the correct server's settings."""
    srv = get_server(server_id) if server_id else None
    if srv:
        host = srv.get('host') or HOST or IPDOMAIN or DOMAIN
        sub_port = srv.get('sub_port') or SUB_PORT
        sub_path = srv.get('sub_path') or SUB_PATH
    else:
        host, sub_port, sub_path = HOST or IPDOMAIN or DOMAIN, SUB_PORT, SUB_PATH

    return f"https://{host}:{sub_port}/{sub_path}/{sub_id}"
