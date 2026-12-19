import json
import tempfile
import unittest
from pathlib import Path

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

import gateway


class ChatGatewayTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_dir.name) / "runtime.json"
        self.state_path.write_text(json.dumps({"target": "chat", "status": "ready"}), encoding="utf-8")
        self.chat_body = None
        upstream_app = web.Application()
        upstream_app.router.add_get("/health", self.upstream_health)
        upstream_app.router.add_get("/system_stats", self.upstream_unavailable)
        upstream_app.router.add_post("/v1/chat/completions", self.upstream_chat)
        self.upstream = TestServer(upstream_app)
        await self.upstream.start_server()
        gateway.TOKEN = "test-token"
        gateway.COMFY = str(self.upstream.make_url("")).rstrip("/")
        gateway.LLAMA = gateway.COMFY
        gateway.RUNTIME_STATE = str(self.state_path)
        app = gateway.build_app()
        self.app_session = ClientSession()
        app["session"] = self.app_session
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.app_session.close()
        await self.upstream.close()
        self.temp_dir.cleanup()

    async def upstream_health(self, request):
        return web.json_response({"status": "ok"})

    async def upstream_unavailable(self, request):
        return web.json_response({"error": "offline"}, status=503)

    async def upstream_chat(self, request):
        self.chat_body = await request.json()
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b'data: {"choices":[{"delta":{"content":"\xe4\xbd\xa0\xe5\xa5\xbd"}}]}\n\n')
        await response.write(b"data: [DONE]\n\n")
        await response.write_eof()
        return response

    async def test_health_reports_ready_chat_mode(self):
        response = await self.client.get("/anima/v1/health")
        self.assertEqual(200, response.status)
        payload = await response.json()
        self.assertTrue(payload["chat"])
        self.assertFalse(payload["comfy"])
        self.assertEqual("chat", payload["mode"])
        self.assertEqual("ready", payload["status"])

    async def test_chat_requires_token_and_streams_upstream_bytes(self):
        unauthorized = await self.client.post("/anima/v1/chat/completions", json={
            "messages": [{"role": "user", "content": "hello"}],
        })
        self.assertEqual(401, unauthorized.status)
        response = await self.client.post(
            "/anima/v1/chat/completions",
            headers={"Authorization": "Bearer test-token"},
            json={"messages": [{"role": "user", "content": "hello"}], "max_tokens": 512},
        )
        self.assertEqual(200, response.status)
        body = await response.text()
        self.assertIn('data: {"choices"', body)
        self.assertTrue(body.endswith("data: [DONE]\n\n"))
        self.assertEqual("qwen3.8-27b", self.chat_body["model"])
        self.assertTrue(self.chat_body["stream"])
        self.assertEqual(512, self.chat_body["max_tokens"])

    async def test_invalid_chat_request_is_rejected(self):
        response = await self.client.post(
            "/anima/v1/chat/completions",
            headers={"Authorization": "Bearer test-token"},
            json={"messages": [{"role": "tool", "content": "invalid"}]},
        )
        self.assertEqual(400, response.status)
        self.assertEqual("invalid_chat_request", (await response.json())["error"])


if __name__ == "__main__":
    unittest.main()
