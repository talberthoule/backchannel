"""Process-local provider resources, owned by the running FastAPI event loop."""

import asyncio
import hmac
import inspect
import logging
import os
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http.cookiejar import DefaultCookiePolicy

logger = logging.getLogger(__name__)

_loops = {}
_digest_key = os.urandom(32)


@dataclass(eq=False, repr=False)
class _Lease:
    manager: object
    client: object
    users: int = 0
    retired: bool = False


@dataclass(repr=False)
class _Runtime:
    clients: OrderedDict = field(default_factory=OrderedDict)
    settings: dict = field(default_factory=dict)
    loading: asyncio.Lock = field(default_factory=asyncio.Lock)
    generation: int = 0


def start():
    loop = asyncio.get_running_loop()
    if loop in _loops:
        raise RuntimeError("Provider resources already running")
    _loops[loop] = _Runtime()


async def _close(lease):
    try:
        await lease.manager.__aexit__(None, None, None)
    except Exception as exc:
        logger.warning("Provider client cleanup failed (%s)", type(exc).__name__)


async def invalidate(*, shutdown=False):
    """Synchronous invalidation before the first await. Active calls drain."""
    loop = asyncio.get_running_loop()
    state = _loops.pop(loop, None) if shutdown else _loops.get(loop)
    if state is None:
        return
    state.generation += 1
    state.settings.clear()
    leases = list(state.clients.values())
    state.clients.clear()
    for lease in leases:
        lease.retired = True
    await asyncio.gather(*(_close(lease) for lease in leases if not lease.users))


def revision():
    state = _loops.get(asyncio.get_running_loop())
    return state.generation if state is not None else None


def check_revision(expected):
    if expected != revision():
        raise ValueError("Provider or privacy settings changed. Retry with the current settings.")


def _expire(state, key, deadline):
    if state.settings.get(key, (None,))[0] == deadline:
        del state.settings[key]


async def cached(key, read, *, restrictive_only=False):
    """Cache short-lived standalone reads. Retry a read racing a committed edit."""
    loop = asyncio.get_running_loop()
    state = _loops.get(loop)
    if state is None:
        return await read()
    async with state.loading:
        while True:
            now = loop.time()
            if key in state.settings and state.settings[key][0] > now:
                return state.settings[key][1]
            generation = state.generation
            value = await read()
            if generation != state.generation:
                continue
            # Never reuse a previous permission to send data off-device.
            if (not restrictive_only or value is True) and len(state.settings) < 32:
                deadline = now + 2.0
                state.settings[key] = (deadline, value)
                loop.call_at(deadline, _expire, state, key, deadline)
            return value


@asynccontextmanager
async def _borrow(key, create):
    state = _loops.get(asyncio.get_running_loop())
    if state is None:
        # CLI users and individual scripts have no application shutdown hook.
        async with create() as client:
            yield client
        return
    lease = state.clients.get(key)
    retired = None
    if lease is None:
        # Only synchronous constructors and local context entry, never I/O.
        manager = create()
        lease = _Lease(manager, await manager.__aenter__())
        state.clients[key] = lease
        if len(state.clients) > 16:
            _, retired = state.clients.popitem(last=False)
            retired.retired = True
    state.clients.move_to_end(key)
    lease.users += 1
    try:
        if retired is not None and not retired.users:
            await _close(retired)
        if lease.retired:
            raise ValueError("Provider settings changed before dispatch. Retry the operation.")
        yield lease.client
    finally:
        lease.users -= 1
        if lease.retired and not lease.users:
            await _close(lease)


class _NoCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False


def http_client(base_url, timeout, factory):
    # Never pool different hostnames together, even when the checked IPs
    # match. Authentication belongs only to the individual request.
    def create():
        client = factory()
        if asyncio.get_running_loop() in _loops:
            client.cookies.jar.set_policy(_NoCookies())
        return client

    return _borrow(("http", base_url, timeout), create)


@asynccontextmanager
async def _google_context(factory, key):
    client = factory(api_key=key)
    try:
        yield client
    finally:
        try:
            close = getattr(client.aio, "aclose", None)
            if close:
                result = close()
                if inspect.isawaitable(result):
                    await result
        finally:
            if close_sync := getattr(client, "close", None):
                close_sync()


def google_client(factory, key):
    digest = hmac.digest(_digest_key, key.encode(), "sha256")
    return _borrow(("google", digest), lambda: _google_context(factory, key))
