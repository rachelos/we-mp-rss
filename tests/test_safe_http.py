import asyncio
import socket
import ssl
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import httpcore

from core.safe_http import (
    MAX_REDIRECTS, PublicHTTPTransport, ResponseTooLarge, UnsafeURLError,
    fetch_public_url, is_public_address, resolve_public_addresses, validate_url,
)


PUBLIC_IP = "93.184.216.34"


def dns_records(*addresses):
    return [
        (socket.AF_INET6 if ":" in address else socket.AF_INET,
         socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 443))
        for address in addresses
    ]


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False
        self.reads = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    async def aclose(self):
        self.closed = True


class HTTPWireStream(httpcore.AsyncNetworkStream):
    """Simulate only the socket; HTTPX and HTTPcore still serialize and parse HTTP."""

    def __init__(self, response):
        self.response = response
        self.writes = []
        self.tls = None
        self.closed = False

    async def read(self, max_bytes, timeout=None):
        result, self.response = self.response[:max_bytes], self.response[max_bytes:]
        return result

    async def write(self, buffer, timeout=None):
        self.writes.append(buffer)

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.tls = (ssl_context, server_hostname)
        return self

    async def aclose(self):
        self.closed = True

    def get_extra_info(self, info):
        return None


class URLPolicyTest(unittest.TestCase):
    def test_rejects_userinfo_and_ambiguous_urls(self):
        for url in (
            "http://mp.weixin.qq.com:80@evil.example/",
            "http://mp.weixin.qq.com:80@[::1]/",
            "https://@mp.weixin.qq.com/",
            "https://user@mp.weixin.qq.com/",
            "https://mp.weixin.qq.com\\@evil.example/",
            "https://mp.weixin.qq.com\n.evil.example/",
            "file:///etc/passwd", "gopher://example.com/", "/relative",
            "http://[fe80::1%25eth0]/", "http://example.com:0/",
            "http://example.com:99999/",
        ):
            with self.subTest(url=url), self.assertRaises(UnsafeURLError):
                validate_url(url, {"mp.weixin.qq.com"})

    def test_allowlist_uses_exact_normalized_hostname(self):
        self.assertEqual(validate_url("https://MP.WEIXIN.QQ.COM.:443/s", {"mp.weixin.qq.com"}).host, "mp.weixin.qq.com")
        for host in ("mp.weixin.qq.com.evil.example", "evil.example", "sub.mp.weixin.qq.com"):
            with self.subTest(host=host), self.assertRaises(UnsafeURLError):
                validate_url("https://" + host, {"mp.weixin.qq.com"})
        with self.assertRaises(UnsafeURLError):
            validate_url("https://mp.weixin.qq.com/", [])

    def test_address_policy_covers_ipv4_and_ipv6(self):
        for address in (
            "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.0.1",
            "169.254.169.254", "100.100.100.200", "0.0.0.0", "224.0.0.1",
            "240.0.0.1", "192.0.2.1", "::", "::1", "fc00::1", "fe80::1",
            "fec0::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:169.254.169.254",
            "64:ff9b::7f00:1", "64:ff9b:1::1", "2002:7f00:1::1",
            "2001::1", "not-an-ip",
        ):
            with self.subTest(address=address):
                self.assertFalse(is_public_address(address))
        self.assertTrue(is_public_address(PUBLIC_IP))
        self.assertTrue(is_public_address("2606:4700:4700::1111"))


class SafeHTTPTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dns = patch.object(
            asyncio.get_running_loop(), "getaddrinfo", new_callable=AsyncMock,
            return_value=dns_records(PUBLIC_IP),
        ).start()
        self.addCleanup(patch.stopall)
        self.requests = []
        self.streams = []

    def response(self, status=200, body=b"ok", headers=None):
        stream = ChunkStream([body])
        self.streams.append(stream)
        return httpx.Response(status, headers=headers, stream=stream)

    async def test_resolution_errors_and_mixed_answers_fail_closed(self):
        for records in ([], dns_records(PUBLIC_IP, "127.0.0.1"), dns_records(PUBLIC_IP, "::1")):
            self.dns.return_value = records
            with self.assertRaises(UnsafeURLError):
                await resolve_public_addresses("example.com", 443)
        for error in (socket.gaierror(), asyncio.TimeoutError()):
            self.dns.side_effect = error
            with self.assertRaises(UnsafeURLError):
                await resolve_public_addresses("example.com", 443)

    async def test_connection_is_pinned_and_retains_host_and_tls_name(self):
        async def send(transport, request):
            self.requests.append(request)
            return self.response()
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            response = await fetch_public_url("https://example.com:8443/a?q=1")
        request = self.requests[0]
        self.assertEqual(str(request.url), "https://93.184.216.34:8443/a?q=1")
        self.assertEqual(request.headers["host"], "example.com:8443")
        self.assertEqual(request.extensions["sni_hostname"], "example.com")
        self.assertEqual(str(response.url), "https://example.com:8443/a?q=1")
        self.dns.assert_awaited_once()

    async def test_rebinding_on_redirect_is_blocked_before_second_connection(self):
        self.dns.side_effect = [dns_records(PUBLIC_IP), dns_records("127.0.0.1")]
        async def send(transport, request):
            self.requests.append(request)
            return self.response(302, headers={"location": "/next"})
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            with self.assertRaises(UnsafeURLError):
                await fetch_public_url("http://example.com/")
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(self.streams[0].closed)
        self.assertEqual(self.streams[0].reads, 0)

    async def test_redirects_to_internal_or_disallowed_destinations_are_blocked(self):
        for location in ("http://127.0.0.1/", "http://[::1]/", "http://169.254.169.254/",
                         "https://evil.example/", "http://mp.weixin.qq.com:80@evil.example/"):
            async def send(transport, request):
                self.requests.append(request)
                return self.response(302, headers={"location": location})
            self.requests.clear()
            with self.subTest(location=location), patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
                with self.assertRaises(UnsafeURLError):
                    await fetch_public_url("https://mp.weixin.qq.com/", allowed_hosts={"mp.weixin.qq.com"})
            self.assertEqual(len(self.requests), 1)

    async def test_public_redirects_preserve_post_and_strip_sensitive_headers(self):
        async def send(transport, request):
            self.requests.append(request)
            if len(self.requests) == 1:
                return self.response(307, headers={"location": "https://other.example/next", "set-cookie": "secret=value"})
            return self.response()
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            await fetch_public_url("https://example.com/", method="POST", content=b"hello", headers={
                "Authorization": "Bearer private", "Cookie": "private=value",
                "X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1",
                "Host": "127.0.0.1", "Content-Type": "text/plain",
            })
        self.assertEqual(len(self.requests), 2)
        for request in self.requests:
            self.assertEqual(request.method, "POST")
            self.assertEqual(await request.aread(), b"hello")
            self.assertEqual(request.headers["content-type"], "text/plain")
            self.assertEqual(request.headers["content-length"], "5")
            for header in ("authorization", "cookie", "x-forwarded-for", "x-real-ip"):
                self.assertNotIn(header, request.headers)

    async def test_redirect_limit(self):
        async def send(transport, request):
            self.requests.append(request)
            return self.response(302, headers={"location": "/next"})
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            with self.assertRaisesRegex(UnsafeURLError, "Too many redirects"):
                await fetch_public_url("https://example.com/")
        self.assertEqual(len(self.requests), MAX_REDIRECTS + 1)
        self.assertTrue(all(stream.closed and stream.reads == 0 for stream in self.streams))

    async def test_response_limits_with_and_without_content_length(self):
        for headers in ({}, {"content-length": "100"}):
            async def send(transport, request):
                return self.response(body=b"0123456789", headers=headers)
            with self.subTest(headers=headers), patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
                with self.assertRaises(ResponseTooLarge):
                    await fetch_public_url("https://example.com/", max_bytes=5)
            self.assertTrue(self.streams[-1].closed)

    async def test_no_proxy_from_environment(self):
        async def send(transport, request):
            self.requests.append(request)
            return self.response()
        with patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9"}), patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            self.assertEqual((await fetch_public_url("https://example.com/")).content, b"ok")
        self.assertEqual(self.requests[0].url.host, PUBLIC_IP)

    async def test_public_ip_literal_does_not_require_dns(self):
        self.assertEqual(await resolve_public_addresses(PUBLIC_IP, 80), [PUBLIC_IP])
        self.dns.assert_not_awaited()
        with self.assertRaises(UnsafeURLError):
            await resolve_public_addresses("::ffff:127.0.0.1", 80)

    async def test_httpcore_connects_to_ip_with_verified_original_tls_name(self):
        streams = []
        async def connect_tcp(backend, host, port, **kwargs):
            self.assertEqual(host, PUBLIC_IP)
            self.assertEqual(port, 443)
            # Both hostnames resolve to the same IP: TLS must not be reused.
            wire = (b"HTTP/1.1 302 Found\r\nLocation: https://other.example/next\r\nContent-Length: 0\r\n\r\n"
                    if not streams else b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            stream = HTTPWireStream(wire)
            streams.append(stream)
            return stream
        with patch.object(httpcore.AnyIOBackend, "connect_tcp", connect_tcp):
            response = await fetch_public_url("https://example.com/start")
        self.assertEqual(response.content, b"ok")
        self.assertEqual(len(streams), 2)
        for stream, hostname in zip(streams, ("example.com", "other.example")):
            context, server_hostname = stream.tls
            self.assertEqual(server_hostname, hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertIn(("Host: " + hostname + "\r\n").encode(), b"".join(stream.writes))
            self.assertTrue(stream.closed)

    async def test_falls_back_only_to_other_validated_addresses(self):
        self.dns.return_value = dns_records("2606:4700:4700::1111", PUBLIC_IP)
        async def send(transport, request):
            self.requests.append(request)
            if len(self.requests) == 1:
                raise httpx.ConnectError("IPv6 is unavailable")
            return self.response()
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            response = await fetch_public_url("https://example.com/")
        self.assertEqual(response.content, b"ok")
        self.assertEqual([request.url.host for request in self.requests], ["2606:4700:4700::1111", PUBLIC_IP])
        self.dns.assert_awaited_once()

    async def test_gzip_response_is_decoded_once_and_limited(self):
        import gzip
        encoded = gzip.compress(b"content")
        async def send(transport, request):
            return self.response(body=encoded, headers={"content-encoding": "gzip", "content-type": "text/plain"})
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            response = await fetch_public_url("https://example.com/")
            self.assertEqual(response.content, b"content")
            self.assertNotIn("content-encoding", response.headers)
            with self.assertRaises(ResponseTooLarge):
                await fetch_public_url("https://example.com/", max_bytes=3)


if __name__ == "__main__":
    unittest.main()
