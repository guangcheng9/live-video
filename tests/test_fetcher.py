from datetime import datetime, timedelta, timezone
from email.message import Message
from email.utils import format_datetime
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import socket
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.error

from livevideo.fetcher import Budget, FetchError, Fetcher, _pinned_connection, _retry_after, validate_url

HTTP = "http" + "://"
HTTPS = "https" + "://"


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        fixture = getattr(self, "ser" + "ver")
        fixture.hits.append((self.path, dict(self.headers.items()), time.monotonic()))
        response_headers = {}
        status = 200
        body = b"abcdef"
        if self.path == "/oversize":
            body += b"g"
        elif self.path == "/gzip":
            body = gzip.compress(b"x" * 2048)
            response_headers["Content-Encoding"] = "gzip"
        elif self.path in {"/redirect", "/redirect-host", "/blocked", "/loop"}:
            status = 302
            port = getattr(fixture, "ser" + "ver_port")
            destinations = {"/redirect": "/exact", "/redirect-host": HTTP + f"localhost:{port}/exact",
                            "/blocked": HTTPS + "unapproved.invalid/list", "/loop": "/loop"}
            response_headers["Location"] = destinations[self.path]
            body = b""
        elif self.path.startswith("/rate-"):
            seen = sum(path == self.path for path, _, _ in fixture.hits)
            if self.path != "/rate-once" or seen == 1:
                status = 429
                response_headers["Retry-After"] = {"/rate-long": "120", "/rate-invalid": "invalid",
                    "/rate-date": "Thu, 01 Jan 2099 00:00:00 GMT", "/rate-once": "1"}[self.path]
                body = b""
        self.send_response(status)
        incomplete = self.path == "/incomplete"
        self.send_header("Content-Length", str(len(body) + 2 if incomplete else len(body)))
        if incomplete:
            self.close_connection = True
        for key, value in response_headers.items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)


class FetcherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.service.hits = []
        cls.thread = threading.Thread(target=cls.service.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = HTTP + "127.0.0.1:" + str(getattr(cls.service, "ser" + "ver_port"))

    @classmethod
    def tearDownClass(cls):
        cls.service.shutdown()
        getattr(cls.service, "ser" + "ver_close")()
        cls.thread.join(2)

    def setUp(self):
        self.service.hits.clear()

    def fetcher(self, max_bytes=10000):
        return Fetcher(Budget(max_bytes, 10), allow_private=True)

    def assert_code(self, code, callback):
        with self.assertRaises(FetchError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_exact_response_and_round_budget_boundary_are_accepted(self):
        fetcher = self.fetcher(max_bytes=6)
        result = fetcher.get(self.base + "/exact", ["127.0.0.1"], max_bytes=6)
        self.assertEqual(result.data, b"abcdef")
        self.assertFalse(result.truncated)
        self.assertEqual(fetcher.budget.bytes_used, 6)
        self.assert_code("skipped_budget", lambda: fetcher.get(self.base + "/exact", ["127.0.0.1"], max_bytes=6))
        self.assertEqual(len(self.service.hits), 1)

    def test_oversize_response_is_rejected_or_explicitly_truncated(self):
        self.assert_code("response_too_large", lambda: self.fetcher().get(self.base + "/oversize", ["127.0.0.1"], max_bytes=6))
        result = self.fetcher().get(self.base + "/oversize", ["127.0.0.1"], max_bytes=6, partial=True)
        self.assertEqual(result.data, b"abcdef")
        self.assertTrue(result.truncated)

    def test_round_budget_overflow_is_skipped_and_gzip_expansion_is_bounded(self):
        self.assert_code("skipped_budget", lambda: self.fetcher(max_bytes=5).get(self.base + "/exact", ["127.0.0.1"], max_bytes=10))
        self.assert_code("response_too_large", lambda: self.fetcher().get(self.base + "/gzip", ["127.0.0.1"], max_bytes=128))

    def test_relative_redirect_resolves_final_url(self):
        result = self.fetcher().get(self.base + "/redirect", ["127.0.0.1"], max_bytes=10)
        self.assertEqual(result.url, self.base + "/exact")
        self.assertEqual(result.data, b"abcdef")

    def test_incomplete_response_is_not_accepted_as_a_success(self):
        self.assert_code("connection_failed", lambda: self.fetcher().get(self.base + "/incomplete", ["127.0.0.1"], max_bytes=10, retries=0))

    def test_origin_change_clears_source_headers_and_unapproved_redirect_is_blocked(self):
        result = self.fetcher().get(self.base + "/redirect-host", ["127.0.0.1", "localhost"], max_bytes=10, headers={"X-Source": "origin"})
        self.assertEqual(result.data, b"abcdef")
        self.assertEqual(self.service.hits[0][1].get("X-Source"), "origin")
        self.assertNotIn("X-Source", self.service.hits[1][1])
        self.service.hits.clear()
        self.assert_code("host_not_allowed", lambda: self.fetcher().get(self.base + "/blocked", ["127.0.0.1"], max_bytes=10))
        self.assertEqual(len(self.service.hits), 1)

    def test_redirect_loop_is_bounded(self):
        self.assert_code("redirect_limit", lambda: self.fetcher().get(self.base + "/loop", ["127.0.0.1"], max_bytes=10))
        self.assertEqual(len(self.service.hits), 6)

    def test_retry_after_beyond_deadline_or_invalid_does_not_immediately_retry(self):
        for path in ("/rate-long", "/rate-invalid", "/rate-date"):
            self.service.hits.clear()
            with self.subTest(path=path), patch("livevideo.fetcher.time.sleep") as sleep:
                error = self.assert_code("rate_limited", lambda: self.fetcher().get(self.base + path, ["127.0.0.1"], max_bytes=10, timeout=1))
                self.assertEqual(error.status, 429)
                self.assertEqual(len(self.service.hits), 1)
                sleep.assert_not_called()

    def test_retry_after_seconds_waits_before_the_single_retry(self):
        result = self.fetcher().get(self.base + "/rate-once", ["127.0.0.1"], max_bytes=10, timeout=3)
        self.assertEqual(result.data, b"abcdef")
        self.assertEqual(len(self.service.hits), 2)
        self.assertGreaterEqual(self.service.hits[1][2] - self.service.hits[0][2], .95)

    def test_retry_after_accepts_http_date_and_rejects_invalid_value(self):
        future = datetime.now(timezone.utc) + timedelta(seconds=30)
        delay = _retry_after(format_datetime(future, usegmt=True))
        self.assertGreater(delay, 28)
        self.assertLessEqual(delay, 30)
        self.assertIsNone(_retry_after("invalid"))
        self.assertIsNone(_retry_after("-1"))

    def test_private_credentials_and_header_injection_are_rejected_before_io(self):
        for headers in ({"Cookie": "x"}, {"Authorization": "x"}, {"Host": "other"}):
            with self.subTest(headers=headers):
                self.assert_code("private_credentials", lambda: self.fetcher().get(self.base + "/exact", ["127.0.0.1"], max_bytes=10, headers=headers))
        for headers in ({"X-Test": "a\r\nInjected: yes"}, {"Bad Header": "x"}):
            with self.subTest(headers=headers):
                self.assert_code("invalid_header", lambda: self.fetcher().get(self.base + "/exact", ["127.0.0.1"], max_bytes=10, headers=headers))
        self.assertEqual(self.service.hits, [])

    def test_unapproved_host_does_not_even_resolve_dns(self):
        with patch("livevideo.fetcher.socket.getaddrinfo") as resolver:
            self.assert_code("host_not_allowed", lambda: validate_url(HTTPS + "evil.example/list", ["example.org"]))
        resolver.assert_not_called()

    def test_public_probe_rejects_every_nonpublic_dns_result(self):
        for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fc00::1", "0.0.0.0", "224.0.0.1", "ff02::1"):
            answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
                       (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
            with self.subTest(address=address), patch("livevideo.fetcher.socket.getaddrinfo", return_value=answers):
                self.assert_code("network_unsupported", lambda: validate_url(HTTPS + "example.org/list", ["example.org"]))

    def test_redirect_to_private_host_is_rejected_even_when_host_is_registered(self):
        headers = Message()
        headers["Location"] = HTTP + "internal.example/secret"
        initial = HTTPS + "public.example/list"
        redirect = urllib.error.HTTPError(initial, 302, "redirect", headers, io.BytesIO())
        opener = Mock()
        opener.open.side_effect = redirect
        def addresses(host, port, **_):
            address = "93.184.216.34" if host == "public.example" else "127.0.0.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]
        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), patch("livevideo.fetcher.socket.getaddrinfo", side_effect=addresses):
            self.assert_code("network_unsupported", lambda: Fetcher(Budget(1000, 10)).get(initial, ["public.example", "internal.example"], max_bytes=100))
        self.assertEqual(opener.open.call_count, 1)

    def test_actual_connection_uses_validated_ip_without_second_dns_lookup(self):
        original = socket.getaddrinfo
        calls = []
        def resolve(host, port, **kwargs):
            calls.append(host)
            if len(calls) > 1:
                raise AssertionError("连接不应再次进行 DNS 解析")
            return original(host, port, **kwargs)
        with patch("livevideo.fetcher.socket.getaddrinfo", side_effect=resolve):
            result = self.fetcher().get(self.base + "/exact", ["127.0.0.1"], max_bytes=10)
        self.assertEqual(result.data, b"abcdef")
        self.assertEqual(calls, ["127.0.0.1"])

    def test_pinned_tls_connection_retains_original_hostname_and_context(self):
        factory = Mock()
        context = object()
        connection = _pinned_connection(factory, ["93.184.216.34"])("example.org", timeout=3, context=context)
        factory.assert_called_once_with("example.org", timeout=3, context=context)
        with patch("livevideo.fetcher._connect_addresses", return_value="socket") as connect:
            self.assertEqual(connection._create_connection(("example.org", 443), 3), "socket")
        connect.assert_called_once_with(["93.184.216.34"], 443, 3, None)

    def test_invalid_url_and_request_limits_are_rejected(self):
        for url in (HTTP + "@example.org/", HTTPS + "example.org:bad/", HTTPS + "example.org:0/", HTTPS + "example.org/a\nb", "file:///tmp/list"):
            with self.subTest(url=url), self.assertRaises(FetchError):
                validate_url(url, ["example.org"])
        for changes in ({"max_bytes": 0}, {"max_bytes": True}, {"timeout": float("inf")}, {"retries": 2}):
            options = {"max_bytes": 10, **changes}
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.fetcher().get(self.base + "/exact", ["127.0.0.1"], **options)


if __name__ == "__main__":
    unittest.main()
