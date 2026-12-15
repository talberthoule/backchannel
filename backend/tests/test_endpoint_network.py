"""Destination policy checks using synthetic DNS and a local HTTP fixture."""

import asyncio
import socket
import unittest
from unittest import mock

import httpx

from app.services import custom_endpoints, llm, privacy, provider_health
from app.services.endpoint_network import EndpointError, endpoint_client, is_on_prem, validate_base_url


def _answers(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


class EndpointPolicyTests(unittest.IsolatedAsyncioTestCase):
    def test_unusable_destinations_are_never_local(self):
        for host in (
            "0.0.0.0", "0.0.0.1", "169.254.169.254", "metadata.google.internal.",
            "[::]", "[fe80::1]", "[fd00:ec2::254]", "[2001::1]", "[2002::1]",
            "[::ffff:169.254.2.3]", "[ff02::1]", "user@localhost", "localhost:0",
            "localhost?x=y", "localhost#test", "[::1", "localhost:invalid",
        ):
            with self.subTest(host=host):
                url = "https://" + host
                self.assertFalse(is_on_prem(url))
                with self.assertRaises(EndpointError):
                    validate_base_url(url)

    async def test_local_names_require_every_answer_to_be_private(self):
        for answers in (_answers("10.0.0.4", "192.0.2.1"), _answers("169.254.10.1"), []):
            with mock.patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=answers), \
                 mock.patch.object(httpx.AsyncHTTPTransport, "handle_async_request") as send:
                ok, _, _ = await custom_endpoints.probe("http://models.lan/v1")
                self.assertFalse(ok)
                send.assert_not_awaited()

    async def test_connection_pinned_without_losing_tls_or_host(self):
        url = "https://gpu.internal:8443/v1"
        with mock.patch.object(asyncio.get_running_loop(), "getaddrinfo",
                               return_value=_answers("10.0.0.4", "10.0.0.5")) as dns, \
             mock.patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                               side_effect=[httpx.ConnectError("offline"), httpx.Response(200)]) as send:
            async with endpoint_client(url, timeout=2) as client:
                response = await client.get(url + "/models")
        dns.assert_awaited_once()
        self.assertEqual(response.request.url.host, "gpu.internal")
        self.assertEqual([c.args[0].url.host for c in send.await_args_list], ["10.0.0.4", "10.0.0.5"])
        for call in send.await_args_list:
            request = call.args[0]
            self.assertEqual(request.headers["host"], "gpu.internal:8443")
            self.assertEqual(request.extensions["sni_hostname"], "gpu.internal")

    async def test_hosted_name_cannot_reach_link_local(self):
        with mock.patch.object(asyncio.get_running_loop(), "getaddrinfo",
                               return_value=_answers("169.254.10.1")), \
             mock.patch.object(httpx.AsyncHTTPTransport, "handle_async_request") as send:
            ok, _ = await provider_health.run_connection_test("openai", "", "https://models.example")
            self.assertFalse(ok)
            send.assert_not_awaited()

    async def test_local_discovery_and_redirect_refusal(self):
        calls = []

        async def serve(reader, writer):
            data = await reader.readuntil(b"\r\n\r\n")
            calls.append(data.splitlines()[0])
            if len(calls) == 1:
                writer.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{"data":[{"id":"fixture"}]}')
            else:
                writer.write(b"HTTP/1.1 302 Found\r\nLocation: /other\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            url = f"http://localhost:{server.sockets[0].getsockname()[1]}/v1"
            with mock.patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
                ok, message, served = await custom_endpoints.probe(url, timeout=2)
                self.assertTrue(ok, message)
                self.assertEqual(served, ["fixture"])
                ok, message = await provider_health.run_connection_test("openai-compatible", "", url)
                self.assertFalse(ok)
                self.assertIn("302", message)
        self.assertEqual(calls, [b"GET /v1/models HTTP/1.1"] * 2)

    async def test_unknown_models_never_resolve_keys(self):
        with mock.patch.object(llm, "_resolve_key") as key:
            for model in ("local-unknown", "unknown", "endpoint:incomplete"):
                self.assertFalse(privacy.is_local_model(model))
                with self.assertRaises(ValueError):
                    await llm.generate_text(model, "fictional")
            key.assert_not_awaited()
