"""Destination checks for OpenAI-compatible discovery and inference."""

import asyncio
import ipaddress
import re
import socket
from functools import cache
from urllib.parse import urlsplit

import httpx

from app.services.provider_runtime import http_client


class EndpointError(ValueError):
    """Invalid endpoint definition or unavailable saved endpoint."""


_LAN = tuple(map(ipaddress.ip_network, (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
)))
_DENIED = tuple(map(ipaddress.ip_network, (
    "0.0.0.0/8", "240.0.0.0/4", "fd00:ec2::254/128",
    "::/96", "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16",
)))
_LAN_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa")
_BLOCKED = "This address cannot be used for a model endpoint."
_LOCAL_ONLY = "Privacy First only allows model connections to this machine or its local network."


def _address(host):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Keep integer, hexadecimal and abbreviated IPv4 names consistent
        # with the platform resolver. Check DNS answers independently below.
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return None
    return (ip.ipv4_mapped or ip) if ip.version == 6 else ip


def _local_address(ip) -> bool:
    if ip.is_loopback:
        return True
    if ip.is_link_local or ip.is_multicast or any(ip in net for net in _DENIED):
        raise EndpointError(_BLOCKED)
    return any(ip in net for net in _LAN)


def normalize_base_url(raw: str) -> str:
    return (raw or "").strip().rstrip("/")


def _destination(url: str) -> bool:
    """Classify the configured host without DNS. LAN names still require verification."""
    if not url.startswith(("http://", "https://")):
        raise EndpointError("Base URL must start with http:// or https://")
    if re.search(r"[\s\\?#\x00-\x1f\x7f]", url):
        raise EndpointError("Use a base URL without whitespace, query or fragment.")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port
        wire = httpx.URL(url)
    except (ValueError, httpx.InvalidURL) as exc:
        raise EndpointError("Base URL needs a valid host and port.") from exc
    if (not host or not host.isascii() or "@" in parsed.netloc or "%" in host
            or wire.host.lower() != host or port == 0 or parsed.netloc.endswith(":")):
        raise EndpointError("Use a valid endpoint host without credentials or a zone ID.")
    host = host.removesuffix(".")
    if host in {"metadata", "metadata.google.internal"} or host.endswith(".metadata.google.internal"):
        raise EndpointError(_BLOCKED)
    ip = _address(host)
    if ip is not None:
        return _local_address(ip)
    if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*", host):
        raise EndpointError("Invalid endpoint hostname.")
    return "." not in host or host.endswith(_LAN_SUFFIXES)


def validate_base_url(raw: str, *, local_only: bool = False) -> str:
    url = normalize_base_url(raw)
    if not url:
        raise EndpointError("Base URL is required")
    if not _destination(url) and local_only:
        raise EndpointError(_LOCAL_ONLY)
    return url


def is_on_prem(base_url: str) -> bool:
    try:
        return _destination(normalize_base_url(base_url))
    except EndpointError:
        return False


async def _addresses(host: str, port: int, local: bool) -> list[str]:
    literal = _address(host)
    if literal is not None:
        addresses = [str(literal)]
    else:
        answers = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), 10
        )
        addresses = list(dict.fromkeys(answer[4][0] for answer in answers))
    if not addresses:
        raise EndpointError("Could not resolve the model server.")
    for address in addresses:
        ip = _address(address)
        if ip is None or "%" in address:
            raise EndpointError(_BLOCKED)
        if not _local_address(ip) and local:
            raise EndpointError(_LOCAL_ONLY)
    return addresses


class _EndpointTransport(httpx.AsyncHTTPTransport):
    """Dial only checked IPs while keeping the original HTTP Host and TLS name."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        local = _destination(str(url))
        addresses = await _addresses(url.host, url.port or (443 if url.scheme == "https" else 80), local)
        for address in addresses:
            pinned = httpx.Request(
                request.method, url.copy_with(host=address), headers=request.headers,
                stream=request.stream, extensions={**request.extensions, "sni_hostname": url.host},
            )
            try:
                return await super().handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # A server may only listen on one family of a dual-stack name.
                # Never replay a request once sending may have started.
                if address == addresses[-1]:
                    raise
        raise EndpointError(_BLOCKED)


@cache
def _tls_context():
    # Reuse the immutable trust configuration across short-lived clients.
    return httpx.create_ssl_context(trust_env=False)


def endpoint_client(base_url: str, *, timeout: float):
    url = validate_base_url(base_url)
    return http_client(url, timeout, lambda: httpx.AsyncClient(
        transport=_EndpointTransport(verify=_tls_context(), trust_env=False),
        timeout=timeout, trust_env=False, follow_redirects=False,
    ))
