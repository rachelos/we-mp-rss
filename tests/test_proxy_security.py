"""Exercise the actual FastAPI routes without external requests or production data."""

import asyncio
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from PIL import Image

# core.config imports a release checker; keep that unrelated request offline.
with patch("requests.get") as release_check:
    release_check.return_value.json.return_value = {"tag_name": "v1.5.3"}
    from core.config import cfg


_database = tempfile.TemporaryDirectory(prefix="proxy-tests-")
# Export jobs are unrelated to these routes and initialize schedulers on import.
_exports = ModuleType("tools.mdtools.export")
_exports.export_md_to_doc = None
_exports.process_articles = None
_previous_exports = sys.modules.get("tools.mdtools.export")
sys.modules["tools.mdtools.export"] = _exports
try:
    with patch.dict(os.environ, {"SECRET_KEY": "test-only-proxy-regression-secret"}), patch.dict(
        cfg.config, {"db": "sqlite:///" + (Path(_database.name) / "test.db").as_posix()},
    ):
        from apis import tools, proxy
        from core import auth
finally:
    if _previous_exports is None:
        sys.modules.pop("tools.mdtools.export", None)
    else:
        sys.modules["tools.mdtools.export"] = _previous_exports

from test_safe_http import ChunkStream, PUBLIC_IP, dns_records


def tearDownModule():
    tools.DB.engine.dispose()
    auth.DB.engine.dispose()
    _database.cleanup()


class ProxySecurityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(tools.router, prefix="/api/v1/wx")
        app.include_router(proxy.router, prefix="/api/v1/wx")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
        self.addAsyncCleanup(self.client.aclose)
        self.requests = []
        self.upstream_status = 200
        self.upstream_headers = {"content-type": "image/png"}
        buffer = io.BytesIO()
        Image.new("RGB", (8, 6), "blue").save(buffer, format="PNG")
        self.image = self.upstream_body = buffer.getvalue()
        self.send_patch = patch.object(httpx.AsyncHTTPTransport, "handle_async_request", self.send)
        self.send_patch.start()
        self.addCleanup(self.send_patch.stop)
        self.dns_patch = patch.object(asyncio.get_running_loop(), "getaddrinfo", new_callable=AsyncMock, return_value=dns_records(PUBLIC_IP))
        self.dns = self.dns_patch.start()
        self.addCleanup(self.dns_patch.stop)
        self.user_patch = patch.object(auth, "get_user", return_value=SimpleNamespace(username="tester", role="admin", permissions=[]))
        self.user_patch.start()
        self.addCleanup(self.user_patch.stop)
        self.headers = {"Authorization": "Bearer " + auth.create_access_token({"sub": "tester"})}
        self.image_path = "/api/v1/wx/tools/image/proxy"
        self.proxy_path = "/api/v1/wx/proxy/t"

    async def send(self, request):
        self.requests.append(request)
        return httpx.Response(self.upstream_status, headers=self.upstream_headers, stream=ChunkStream([self.upstream_body]))

    async def test_image_requires_authentication_before_fetch(self):
        for headers in ({}, {"Authorization": "Bearer invalid"}):
            response = await self.client.get(self.image_path, params={"url": "https://example.com/a.png"}, headers=headers)
            self.assertEqual(response.status_code, 401)
        self.assertFalse(self.requests)
        self.dns.assert_not_awaited()

    async def test_image_accepts_jwt_and_keeps_image_and_dimensions(self):
        response = await self.client.get(self.image_path, params={"url": "https://example.com/a.png"}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, self.image)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.headers["x-original-width"], "8")
        self.assertEqual(response.headers["x-original-height"], "6")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertNotIn("authorization", self.requests[0].headers)

    async def test_image_accepts_existing_access_key_authentication(self):
        with patch.object(auth, "authenticate_cascade_node", return_value=None), patch.object(auth, "authenticate_ak", return_value={"username": "tester"}):
            response = await self.client.get(self.image_path, params={"url": "https://example.com/a.png"}, headers={"Authorization": "AK-SK test-ak:test-sk"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("authorization", self.requests[0].headers)

    async def test_image_crop_still_works(self):
        response = await self.client.get(self.image_path, params={"url": "https://example.com/a.png", "width": 4, "height": 4}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.content)) as image:
            self.assertEqual(image.size, (4, 4))

    async def test_gif_is_returned_with_its_actual_media_type(self):
        buffer = io.BytesIO()
        Image.new("RGB", (8, 6), "blue").save(buffer, format="GIF")
        self.upstream_body = buffer.getvalue()
        response = await self.client.get(self.image_path, params={"url": "https://example.com/a.gif"}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/gif")

    async def test_response_limit_is_enforced_by_both_routes(self):
        self.upstream_headers["content-length"] = str(100 * 1024 * 1024)
        for path, url, headers in (
            (self.image_path, "https://example.com/a.png", self.headers),
            (self.proxy_path, "https://mp.weixin.qq.com/s", {}),
        ):
            response = await self.client.get(path, params={"url": url}, headers=headers)
            self.assertEqual(response.status_code, 413)

    async def test_upstream_network_errors_do_not_disclose_connection_details(self):
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", new_callable=AsyncMock, side_effect=httpx.ConnectError("sensitive connection detail")):
            for path, url, headers in (
                (self.image_path, "https://example.com/a.png", self.headers),
                (self.proxy_path, "https://mp.weixin.qq.com/s", {}),
            ):
                response = await self.client.get(path, params={"url": url}, headers=headers)
                self.assertEqual(response.status_code, 502)
                self.assertNotIn("sensitive", response.text)

    async def test_non_image_is_rejected_even_with_forged_content_type(self):
        for body in (b'{"secret":"private"}', b'<html>private</html>', b'\x89PNG\r\n\x1a\n'):
            self.upstream_body = body
            response = await self.client.get(self.image_path, params={"url": "https://example.com/a.png"}, headers=self.headers)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn(b"private", response.content)

    async def test_image_blocks_private_addresses_and_dns_failures(self):
        for url in ("http://127.0.0.1:8001/", "http://[::1]/", "http://169.254.169.254/", "http://[::ffff:127.0.0.1]/", "http://mp.weixin.qq.com:80@example.com/"):
            response = await self.client.get(self.image_path, params={"url": url}, headers=self.headers)
            self.assertEqual(response.status_code, 403)
        self.dns.side_effect = OSError("resolver detail should not be exposed")
        response = await self.client.get(self.image_path, params={"url": "https://example.com/a.png"}, headers=self.headers)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("resolver", response.text)
        self.assertFalse(self.requests)

    async def test_image_blocks_redirect_to_loopback(self):
        self.upstream_status = 302
        self.upstream_headers = {"location": "http://127.0.0.1:8001/"}
        response = await self.client.get(self.image_path, params={"url": "https://example.com/a.png"}, headers=self.headers)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self.requests), 1)

    async def test_both_proxy_methods_reject_userinfo_and_external_hosts(self):
        for method in ("GET", "POST"):
            for url in ("http://mp.weixin.qq.com:80@httpbin.org/anything", "http://mp.weixin.qq.com:80@[::1]/", "https://httpbin.org/"):
                response = await self.client.request(method, self.proxy_path, params={"url": url})
                self.assertEqual(response.status_code, 403)
        self.assertFalse(self.requests)

    async def test_both_proxy_methods_check_dns_and_redirect_destinations(self):
        for method in ("GET", "POST"):
            self.dns.return_value = dns_records(PUBLIC_IP, "10.0.0.1")
            response = await self.client.request(method, self.proxy_path, params={"url": "https://mp.weixin.qq.com/"})
            self.assertEqual(response.status_code, 403)
            self.dns.return_value = dns_records(PUBLIC_IP)
            self.upstream_status = 307
            self.upstream_headers = {"location": "https://evil.example/"}
            response = await self.client.request(method, self.proxy_path, params={"url": "https://mp.weixin.qq.com/"})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self.requests), 2)

    async def test_allowed_proxy_get_and_post_remain_anonymous(self):
        self.upstream_body = b'{"ok":true}'
        self.upstream_headers = {"content-type": "application/json"}
        for method in ("GET", "POST"):
            response = await self.client.request(method, self.proxy_path, params={"url": "https://mp.weixin.qq.com/s", "foo": "bar"}, content=b"body" if method == "POST" else None, headers={
                "Cookie": "secret=value", "Authorization": "Bearer private",
                "X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1",
                "Content-Type": "application/json",
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True})
            sent = self.requests[-1]
            self.assertEqual(sent.url.params["foo"], "bar")
            self.assertEqual(sent.headers["host"], "mp.weixin.qq.com")
            for name in ("authorization", "cookie", "x-forwarded-for", "x-real-ip"):
                self.assertNotIn(name, sent.headers)
            if method == "POST":
                self.assertEqual(await sent.aread(), b"body")

    async def test_html_rewriting_and_options_remain_available(self):
        self.upstream_body = b'<html><head></head><body><img src="image.png"></body></html>'
        self.upstream_headers = {"content-type": "text/html"}
        response = await self.client.get(self.proxy_path, params={"url": "https://mp.weixin.qq.com/s/"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("/proxy/proxy?url=", response.text)
        response = await self.client.options(self.proxy_path)
        self.assertEqual(response.status_code, 200)

    async def test_remote_crop_uses_same_destination_policy(self):
        response = await self.client.post("/api/v1/wx/tools/image/crop", data={"image_url": "http://127.0.0.1/"}, headers=self.headers)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.requests)

    async def test_uploaded_crop_does_not_require_an_outbound_connection(self):
        response = await self.client.post("/api/v1/wx/tools/image/crop", files={"file": ("test.png", self.image, "image/png")}, data={"return_base64": "true", "width": "4", "height": "4"}, headers=self.headers)
        self.assertEqual(response.json()["code"], 0)
        self.assertEqual(response.json()["data"]["width"], 4)
        self.assertFalse(self.requests)


if __name__ == "__main__":
    unittest.main()
