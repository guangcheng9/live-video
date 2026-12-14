from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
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

from livevideo.fetcher import Budget, FetchError, Fetcher, _connect_addresses, _pinned_connection, _retry_after, validate_url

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


class FakeResponse:
    def __init__(self, data=b"abcdef", status=200, headers=None):
        self.data = data
        self.status = status
        self.headers = headers or {}
        self.length = len(data)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, size=-1):
        if not self.data:
            return b""
        data, self.data = self.data[:size], self.data[size:]
        self.length = len(self.data)
        return data


class PartialSampleTimeoutTests(unittest.TestCase):
    def fetch(self, response, *, budget=None, **options):
        fetcher = Fetcher(budget or Budget(None, None))
        opener = Mock()
        opener.open.return_value = response
        with patch("livevideo.fetcher._validate_endpoint", return_value=("example.org", 443, ["93.184.216.34"])), \
             patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener):
            return fetcher.get(HTTPS + "example.org/stream", ["example.org"], max_bytes=1024, timeout=5,
                               retries=0, **options)

    def response(self, steps, headers=None):
        response = FakeResponse(headers=headers)
        response.read1 = Mock(side_effect=steps)
        return response

    def test_partial_timeout_requires_both_explicit_opt_in_and_partial_mode(self):
        for options in ({"partial": True}, {"allow_partial_timeout": True},
                        {"partial": True, "allow_partial_timeout": False}):
            with self.subTest(options=options):
                response = self.response([b"sample", TimeoutError("read timed out")])
                with self.assertRaises(FetchError) as caught:
                    self.fetch(response, **options)
                self.assertEqual(caught.exception.code, "fetch_timeout")

    def test_opted_in_partial_sample_survives_socket_and_url_read_timeouts(self):
        for error in (TimeoutError("read timed out"), urllib.error.URLError(TimeoutError("read timed out"))):
            with self.subTest(error=type(error).__name__):
                budget = Budget(None, None)
                response = self.response([b"sample", error])
                result = self.fetch(response, budget=budget, partial=True, allow_partial_timeout=True)
                self.assertEqual(result.data, b"sample")
                self.assertTrue(result.truncated)
                self.assertEqual(budget.bytes_used, 6)

    def test_opted_in_sample_survives_its_own_read_deadline(self):
        clock = [100.0]
        response = self.response([])
        def read(_size):
            clock[0] += 6
            return b"sample"
        response.read1.side_effect = read
        with patch("livevideo.fetcher.time.monotonic", side_effect=lambda: clock[0]):
            result = self.fetch(response, partial=True, allow_partial_timeout=True)
        self.assertEqual(result.data, b"sample")
        self.assertTrue(result.truncated)
        response.read1.assert_called_once()

    def test_empty_or_gzip_samples_still_fail_on_timeout(self):
        cases = ([TimeoutError("empty")], None), ([b"gzip-prefix", TimeoutError("read")], {"Content-Encoding": "gzip"})
        for steps, headers in cases:
            with self.subTest(headers=headers):
                with self.assertRaises(FetchError) as caught:
                    self.fetch(self.response(steps, headers), partial=True, allow_partial_timeout=True)
                self.assertEqual(caught.exception.code, "fetch_timeout")

    def test_partial_sample_never_swallows_other_transport_or_budget_errors(self):
        for error in (OSError("connection reset"), urllib.error.URLError(OSError("connection reset")),
                      ValueError("invalid response")):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(FetchError) as caught:
                    self.fetch(self.response([b"sample", error]), partial=True, allow_partial_timeout=True)
                self.assertEqual(caught.exception.code, "connection_failed")
        with self.assertRaises(FetchError) as caught:
            self.fetch(self.response([b"sample"]), budget=Budget(5, None), partial=True, allow_partial_timeout=True)
        self.assertEqual(caught.exception.code, "skipped_budget")

    def test_total_budget_deadline_is_not_turned_into_a_partial_success(self):
        clock = [100.0]
        with patch("livevideo.fetcher.time.monotonic", side_effect=lambda: clock[0]):
            budget = Budget(None, 2)
            def read(_size):
                clock[0] += 3
                return b"sample"
            response = self.response([])
            response.read1.side_effect = read
            with self.assertRaises(FetchError) as caught:
                self.fetch(response, budget=budget, partial=True, allow_partial_timeout=True)
        self.assertEqual(caught.exception.code, "skipped_budget")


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

    def test_unbounded_round_budget_keeps_per_request_limits(self):
        fetcher = Fetcher(Budget(None, None), allow_private=True)
        result = fetcher.get(self.base + "/exact", ["127.0.0.1"], max_bytes=6)
        self.assertEqual(result.data, b"abcdef")
        self.assertIsNone(fetcher.budget.deadline)
        self.assertIsNone(fetcher.budget.max_bytes)
        self.assert_code("response_too_large", lambda: fetcher.get(self.base + "/oversize", ["127.0.0.1"], max_bytes=6))

    def test_configurable_connection_timeout_keeps_the_request_deadline(self):
        for configured, request_timeout, expected in ((None, 30, 5), (12, 30, 12), (12, 2, 2)):
            with self.subTest(configured=configured, request_timeout=request_timeout):
                options = {} if configured is None else {"connect_timeout_seconds": configured}
                fetcher = Fetcher(Budget(None, None), **options)
                opener = Mock()
                opener.open.return_value = FakeResponse()
                with patch("livevideo.fetcher._validate_endpoint", return_value=("example.org", 443, ["93.184.216.34"])), \
                     patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener):
                    result = fetcher.get(HTTPS + "example.org/media", ["example.org"], max_bytes=6,
                                         timeout=request_timeout, retries=0)
                self.assertEqual(result.data, b"abcdef")
                actual = opener.open.call_args.kwargs["timeout"]
                self.assertLessEqual(actual, expected)
                self.assertGreater(actual, expected - .2)

    def test_configurable_host_concurrency_limits_simultaneous_requests(self):
        for configured, capacity in ((None, 2), (1, 1), (3, 3)):
            with self.subTest(configured=configured):
                options = {} if configured is None else {"host_concurrency": configured}
                fetcher = Fetcher(Budget(None, None), **options)
                entered, release = threading.Semaphore(0), threading.Event()
                opener = Mock()
                def open_response(*_args, **_kwargs):
                    entered.release()
                    if not release.wait(3):
                        raise TimeoutError("test request not released")
                    return FakeResponse()
                opener.open.side_effect = open_response
                with patch("livevideo.fetcher._validate_endpoint", return_value=("example.org", 443, ["93.184.216.34"])), \
                     patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), \
                     ThreadPoolExecutor(max_workers=4) as pool:
                    futures = [pool.submit(fetcher.get, HTTPS + "example.org/media", ["example.org"],
                                           max_bytes=6, timeout=5, retries=0) for _ in range(4)]
                    try:
                        for _ in range(capacity):
                            self.assertTrue(entered.acquire(timeout=1))
                        self.assertFalse(entered.acquire(timeout=.05))
                    finally:
                        release.set()
                    self.assertTrue(all(future.result(timeout=2).data == b"abcdef" for future in futures))

    def test_invalid_connection_timeout_and_host_concurrency_are_rejected(self):
        for value in (True, None, 0, -1, float("nan"), float("inf"), "5"):
            with self.subTest(connect_timeout_seconds=value), self.assertRaises(ValueError):
                Fetcher(Budget(None, None), connect_timeout_seconds=value)
        for value in (True, None, 0, -1, 1.5, float("inf"), "2"):
            with self.subTest(host_concurrency=value), self.assertRaises(ValueError):
                Fetcher(Budget(None, None), host_concurrency=value)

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

    def test_explicit_media_ports_are_checked_before_dns_and_keep_private_ip_rules(self):
        target = HTTP + "example.org:8080/media"
        with patch("livevideo.fetcher.socket.getaddrinfo") as resolver:
            self.assert_code("network_unsupported", lambda: validate_url(target, ["example.org"]))
        resolver.assert_not_called()
        for address, accepted in (("93.184.216.34", True), ("127.0.0.1", False)):
            answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 8080))]
            with self.subTest(address=address), patch("livevideo.fetcher.socket.getaddrinfo", return_value=answer) as resolver:
                if accepted:
                    self.assertEqual(validate_url(target, ["example.org"], allowed_ports=[8080]), "example.org")
                else:
                    self.assert_code("network_unsupported", lambda: validate_url(target, ["example.org"], allowed_ports=[8080]))
            resolver.assert_called_once_with("example.org", 8080, type=socket.SOCK_STREAM)

    def test_explicit_ports_allow_real_requests_and_still_apply_in_private_fixtures(self):
        port = getattr(self.service, "ser" + "ver_port")
        result = self.fetcher().get(self.base + "/redirect", ["127.0.0.1"], max_bytes=10, allowed_ports=[port])
        self.assertEqual(result.data, b"abcdef")
        self.service.hits.clear()
        with patch("livevideo.fetcher.socket.getaddrinfo") as resolver:
            self.assert_code("network_unsupported", lambda: self.fetcher().get(self.base + "/exact", ["127.0.0.1"], max_bytes=10, allowed_ports=[80, 443]))
        resolver.assert_not_called()
        self.assertEqual(self.service.hits, [])

    def test_redirect_cannot_escape_the_explicit_port_allowlist(self):
        initial = HTTP + "public.example:8080/list"
        headers = Message()
        headers["Location"] = HTTP + "public.example:8081/media"
        opener = Mock()
        opener.open.side_effect = urllib.error.HTTPError(initial, 302, "redirect", headers, io.BytesIO())
        public_ip = socket.inet_ntoa(bytes((93, 184, 216, 34)))
        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (public_ip, 8080))]
        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), patch("livevideo.fetcher.socket.getaddrinfo", return_value=answer) as resolver:
            self.assert_code("network_unsupported", lambda: Fetcher(Budget(1000, 10)).get(initial, ["public.example"], max_bytes=100, allowed_ports=[8080]))
        self.assertEqual(opener.open.call_count, 1)
        resolver.assert_called_once_with("public.example", 8080, type=socket.SOCK_STREAM)

    def test_malformed_port_allowlists_are_rejected_before_io(self):
        for ports in ([], [True], [0], [65536], [80, 80], ["80"], 8080, {8080}, list(range(1, 102))):
            with self.subTest(ports=ports), patch("livevideo.fetcher.socket.getaddrinfo") as resolver, self.assertRaises(ValueError):
                self.fetcher().get(self.base + "/exact", ["127.0.0.1"], max_bytes=10, allowed_ports=ports)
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

    def test_public_redirects_are_opt_in_and_clear_source_headers(self):
        initial = HTTPS + "public.example/list"
        destination = HTTPS + "cdn.example/media"
        headers = Message()
        headers["Location"] = destination
        redirect = urllib.error.HTTPError(initial, 302, "redirect", headers, io.BytesIO())
        opener = Mock()
        opener.open.side_effect = [redirect, FakeResponse()]

        def addresses(host, port, **_):
            self.assertEqual(port, 443)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (".".join(map(str, (93, 184, 216, 34))), port))]

        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), patch(
                "livevideo.fetcher.socket.getaddrinfo", side_effect=addresses):
            result = Fetcher(Budget(1000, 10), allow_public_redirects=True).get(
                initial, ["public.example"], max_bytes=100, headers={"X-Source": "origin"})
        self.assertEqual(result.url, destination)
        self.assertEqual(result.data, b"abcdef")
        self.assertEqual(opener.open.call_count, 2)
        first_request, second_request = (call.args[0] for call in opener.open.call_args_list)
        self.assertEqual(first_request.get_header("X-source"), "origin")
        self.assertIsNone(second_request.get_header("X-source"))

    def test_public_redirects_default_to_strict_host_allowlist(self):
        initial = HTTPS + "public.example/list"
        headers = Message()
        headers["Location"] = HTTPS + "cdn.example/media"
        opener = Mock()
        opener.open.side_effect = urllib.error.HTTPError(initial, 302, "redirect", headers, io.BytesIO())
        public_ip = socket.inet_ntoa(bytes((93, 184, 216, 34)))
        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (public_ip, 443))]
        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), patch(
                "livevideo.fetcher.socket.getaddrinfo", return_value=answer):
            self.assert_code("host_not_allowed", lambda: Fetcher(Budget(1000, 10)).get(
                initial, ["public.example"], max_bytes=100))
        self.assertEqual(opener.open.call_count, 1)

    def test_public_redirects_still_reject_private_destination_dns(self):
        initial = HTTPS + "public.example/list"
        destination = HTTPS + "internal.example/media"
        headers = Message()
        headers["Location"] = destination
        redirect = urllib.error.HTTPError(initial, 302, "redirect", headers, io.BytesIO())
        opener = Mock()
        opener.open.side_effect = redirect

        def addresses(host, port, **_):
            address = ".".join(map(str, (93, 184, 216, 34))) if host == "public.example" else "127.0.0.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), patch(
                "livevideo.fetcher.socket.getaddrinfo", side_effect=addresses):
            self.assert_code("network_unsupported", lambda: Fetcher(
                Budget(1000, 10), allow_public_redirects=True).get(
                    initial, ["public.example"], max_bytes=100))
        self.assertEqual(opener.open.call_count, 1)

    def test_public_redirects_cannot_escape_explicit_port_allowlist(self):
        initial = HTTP + "public.example:8080/list"
        destination = HTTP + "cdn.example:8081/media"
        headers = Message()
        headers["Location"] = destination
        redirect = urllib.error.HTTPError(initial, 302, "redirect", headers, io.BytesIO())
        opener = Mock()
        opener.open.side_effect = redirect
        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (".".join(map(str, (93, 184, 216, 34))), 8080))]
        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), patch(
                "livevideo.fetcher.socket.getaddrinfo", return_value=answer) as resolver:
            self.assert_code("network_unsupported", lambda: Fetcher(
                Budget(1000, 10), allow_public_redirects=True).get(
                    initial, ["public.example"], max_bytes=100, allowed_ports=[8080]))
        self.assertEqual(opener.open.call_count, 1)
        resolver.assert_called_once_with("public.example", 8080, type=socket.SOCK_STREAM)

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

    def test_slow_first_ip_leaves_time_for_the_next_validated_ip(self):
        clock = [100.0]
        first, second = Mock(), Mock()
        def slow_connect(endpoint):
            clock[0] += first.settimeout.call_args.args[0]
            raise TimeoutError("首个地址没有响应")
        def successful_connect(endpoint):
            clock[0] += .25
        first.connect.side_effect = slow_connect
        second.connect.side_effect = successful_connect
        addresses = ["93.184.216.34", "93.184.216.35"]
        with patch("livevideo.fetcher.time.monotonic", side_effect=lambda: clock[0]), \
             patch("livevideo.fetcher.socket.socket", side_effect=[first, second]) as factory, \
             patch("livevideo.fetcher.socket.getaddrinfo") as resolver:
            connection = _connect_addresses(addresses, 443, 5, ("0.0.0.0", 0))
        self.assertIs(connection, second)
        self.assertEqual(factory.call_count, 2)
        first.connect.assert_called_once_with((addresses[0], 443))
        second.connect.assert_called_once_with((addresses[1], 443))
        first.close.assert_called_once_with()
        second.close.assert_not_called()
        for item in (first, second):
            item.bind.assert_called_once_with(("0.0.0.0", 0))
            self.assertAlmostEqual(item.settimeout.call_args_list[0].args[0], 2.5)
        self.assertAlmostEqual(second.settimeout.call_args.args[0], 2.25)
        self.assertLess(clock[0], 105)
        resolver.assert_not_called()

    def test_all_slow_ips_share_one_connection_deadline_and_close_every_socket(self):
        clock = [100.0]
        addresses = ["93.184.216.34", "93.184.216.35", "2606:2800:220:1:248:1893:25c8:1946"]
        connections = [Mock() for _ in addresses]
        for connection in connections:
            def timed_out(endpoint, current=connection):
                clock[0] += current.settimeout.call_args.args[0]
                raise TimeoutError("地址没有响应")
            connection.connect.side_effect = timed_out
        with patch("livevideo.fetcher.time.monotonic", side_effect=lambda: clock[0]), \
             patch("livevideo.fetcher.socket.socket", side_effect=connections) as factory:
            with self.assertRaises(TimeoutError):
                _connect_addresses(addresses, 443, 3)
        self.assertEqual(factory.call_count, 3)
        self.assertAlmostEqual(clock[0], 103)
        self.assertLessEqual(clock[0], 103)
        for index, connection in enumerate(connections):
            self.assertAlmostEqual(connection.settimeout.call_args.args[0], 1)
            connection.connect.assert_called_once_with((addresses[index], 443))
            connection.close.assert_called_once_with()
        self.assertEqual(factory.call_args_list[-1].args, (socket.AF_INET6, socket.SOCK_STREAM))

    def test_late_connect_success_is_closed_instead_of_escaping_the_deadline(self):
        clock = [100.0]
        connection = Mock()
        def late_connect(endpoint):
            clock[0] += 3.1
        connection.connect.side_effect = late_connect
        with patch("livevideo.fetcher.time.monotonic", side_effect=lambda: clock[0]), \
             patch("livevideo.fetcher.socket.socket", return_value=connection):
            with self.assertRaises(TimeoutError):
                _connect_addresses(["93.184.216.34"], 443, 3)
        connection.close.assert_called_once_with()
        connection.settimeout.assert_called_once_with(3)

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
