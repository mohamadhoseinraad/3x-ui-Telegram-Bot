"""Production entry point for the Flask panel."""
import os
import ssl
import sys


def tls_files():
    cert = os.getenv("WEB_TLS_CERT")
    key = os.getenv("WEB_TLS_KEY")
    if not cert and not key:
        return None
    if not cert or not key:
        raise ValueError("Set both WEB_TLS_CERT and WEB_TLS_KEY for HTTPS")
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
    return cert, key


if __name__ == "__main__":
    from database import init_db

    files = tls_files()
    init_db()
    port = int(os.getenv("WEB_LISTEN_PORT", "5500"))
    args = [sys.executable, "-m", "gunicorn", "--bind", f"0.0.0.0:{port}",
            "--workers", "1", "--threads", "8", "--timeout", "120"]
    if files:
        args += ["--certfile", files[0], "--keyfile", files[1]]
    os.execv(sys.executable, [*args, "app:app"])
