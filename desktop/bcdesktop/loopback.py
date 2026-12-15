"""Direct loopback requests for the launcher and standalone updater."""

import hmac
import http.client
import json
from contextlib import closing

INSTANCE_HEADER = "X-Backchannel-Instance"


def valid_instance(port: int, token: str) -> bool:
    return (
        type(port) is int and 1 <= port <= 65535 and isinstance(token, str)
        and 0 < len(token) <= 256 and token.isascii() and token.isprintable() and not token.isspace()
    )


def _health(connection, token: str) -> bool:
    connection.request("GET", "/api/health")
    with connection.getresponse() as response:
        body = response.read(1025)
        return (
            response.status == 200 and len(body) <= 1024
            and hmac.compare_digest(response.headers.get(INSTANCE_HEADER, ""), token)
            and json.loads(body) == {"status": "ok"}
        )


def instance_is_healthy(port: int, token: str) -> bool:
    if not valid_instance(port, token):
        return False
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
            return _health(connection, token)
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        return False


def update_status(port: int) -> dict:
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        connection.request("GET", "/api/updates")
        with connection.getresponse() as response:
            body = response.read(65_537)
            if response.status != 200 or len(body) > 65_536:
                return {}
            value = json.loads(body)
            return value if isinstance(value, dict) else {}


def check_for_updates(port: int, token: str) -> None:
    if not valid_instance(port, token):
        return
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        if not _health(connection, token) or connection.sock is None:
            return
        # Never reconnect after authenticating the peer on this socket.
        connection.auto_open = 0
        connection.request("POST", "/api/updates/check", body=b"", headers={INSTANCE_HEADER: token})
        connection.getresponse().close()
