import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from app.services import llm, provider_runtime as runtime
from app.services.llm_endpoint import OpenAIEndpoint
from app.services.privacy import LocalOnlyModeError


class ProviderRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        runtime.start()
        self.addAsyncCleanup(runtime.invalidate, shutdown=True)

    async def test_google_pool_separates_keys_and_waits_until_last_user_to_close(self):
        def make(**_kwargs):
            return SimpleNamespace(aio=SimpleNamespace(aclose=AsyncMock()), close=Mock())

        factory = Mock(side_effect=make)
        async with runtime.google_client(factory, "test-a") as a:
            async with runtime.google_client(factory, "test-a") as again:
                self.assertIs(a, again)
            async with runtime.google_client(factory, "test-b") as b:
                self.assertIsNot(a, b)
            self.assertNotIn("test-a", repr(runtime._loops[asyncio.get_running_loop()].clients))
            await runtime.invalidate()
            b.aio.aclose.assert_awaited_once()
            b.close.assert_called_once()
            a.close.assert_not_called()
        a.close.assert_called_once()
        a.aio.aclose.assert_awaited_once()
        async with runtime.google_client(factory, "test-a") as renewed:
            self.assertIsNot(a, renewed)
        await runtime.invalidate(shutdown=True)
        renewed.close.assert_called_once()

    async def test_http_pool_has_no_shared_cookies_auth_or_cross_host_connections(self):
        headers = []

        def reply(request):
            headers.append(dict(request.headers))
            return httpx.Response(200, headers={"Set-Cookie": "private=value; Path=/"})

        def create():
            return httpx.AsyncClient(transport=httpx.MockTransport(reply))

        url = "https://model.example"
        async with runtime.http_client(url, 120, create) as client:
            await client.get(url, headers={"Authorization": "Bearer fake"})
        async with runtime.http_client(url, 120, create) as again:
            self.assertIs(client, again)
            await again.get(url)
        async with runtime.http_client("https://other.example", 120, create) as other:
            self.assertIsNot(client, other)
        self.assertNotIn("cookie", headers[-1])
        self.assertNotIn("authorization", headers[-1])
        await runtime.invalidate()
        self.assertTrue(client.is_closed and other.is_closed)

    async def test_overlapping_reads_share_work_but_never_reuse_cloud_permission(self):
        read = AsyncMock(return_value="fixture")
        values = await asyncio.gather(*(runtime.cached("k", read) for _ in range(5)))
        self.assertEqual(values, ["fixture"] * 5)
        read.assert_awaited_once()
        flag = AsyncMock(side_effect=[False, True])
        self.assertFalse(await runtime.cached("p", flag, restrictive_only=True))
        self.assertTrue(await runtime.cached("p", flag, restrictive_only=True))
        self.assertTrue(await runtime.cached("p", flag, restrictive_only=True))
        self.assertEqual(flag.await_count, 2)
        await runtime.invalidate()
        read.return_value = "replacement"
        self.assertEqual(await runtime.cached("k", read), "replacement")

    async def test_committed_edit_during_resolution_discards_old_result(self):
        entered = asyncio.Event()
        resume = asyncio.Event()
        async def load():
            if entered.is_set():
                return "new"
            entered.set()
            await resume.wait()
            return "old"

        pending = asyncio.create_task(runtime.cached("value", load))
        await entered.wait()
        await runtime.invalidate()
        resume.set()
        self.assertEqual(await pending, "new")

    async def test_edit_during_prompt_protection_stops_dispatch(self):
        async def edit(*args, **kwargs):
            await runtime.invalidate()
            return "protected", None

        target = SimpleNamespace(endpoint=None, key="example")
        with (
            patch.object(llm, "_prepare_call", return_value=target),
            patch.object(llm.pii_egress, "protect_and_guard", side_effect=edit),
            patch.object(llm, "_call_google") as send,
        ):
            with self.assertRaisesRegex(ValueError, "settings changed"):
                await llm.generate_text("gemini-3.5-flash", "fictional input")
            send.assert_not_awaited()

    async def test_privacy_checks_the_same_endpoint_used_for_inference(self):
        model = "endpoint:studio:example"
        local = OpenAIEndpoint("http://localhost:1234/v1", "example", "fake-test-key")
        remote = OpenAIEndpoint("https://public.example/v1", "example", "fake-test-key")
        with (
            patch.object(llm, "is_local_only", return_value=True),
            patch.object(llm, "allows_local_only", side_effect=AssertionError("duplicate lookup")),
            patch.object(llm, "resolve_endpoint", side_effect=[local, remote]) as resolve,
        ):
            target = await llm._prepare_call(model, "test")
            self.assertIs(target.endpoint, local)
            self.assertNotIn("fake-test-key", repr(target))
            with self.assertRaises(LocalOnlyModeError):
                await llm._prepare_call(model, "test")
            self.assertEqual(resolve.await_count, 2)
