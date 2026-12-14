"""有界 HTTP 读取，维护来源白名单与本轮下载预算。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import gzip
import http.client
import ipaddress
import io
import math
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit


class FetchError(Exception):
    def __init__(self, code: str, message: str = "", status: int | None = None, *, retry_after: float | None = None):
        self.code, self.status = code, status
        self.retry_after = retry_after
        super().__init__(message or code)


class Budget:
    """同一轮共享可选总预算；预算跳过不作为来源失败。"""
    def __init__(self, max_bytes: int | None, max_seconds: float | None):
        if ((max_bytes is not None and (type(max_bytes) is not int or max_bytes <= 0))
                or (max_seconds is not None and (isinstance(max_seconds, bool)
                    or not isinstance(max_seconds, (int, float)) or not math.isfinite(max_seconds)
                    or max_seconds <= 0))):
            raise ValueError("下载预算必须为正数；None 表示本轮不设总量或总时长上限")
        self.max_bytes = max_bytes
        self.deadline = time.monotonic() + max_seconds if max_seconds is not None else None
        self.bytes_used = 0
        self.lock = threading.Lock()

    def check(self) -> None:
        if ((self.deadline is not None and time.monotonic() >= self.deadline)
                or (self.max_bytes is not None and self.bytes_used >= self.max_bytes)):
            raise FetchError("skipped_budget")

    def consume(self, size: int) -> None:
        with self.lock:
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise FetchError("skipped_budget")
            if self.max_bytes is not None and self.bytes_used + size > self.max_bytes:
                raise FetchError("skipped_budget")
            self.bytes_used += size


@dataclass
class FetchResult:
    url: str
    data: bytes
    status: int
    headers: dict
    duration_ms: int
    truncated: bool = False

    def text(self) -> str:
        try:
            return self.data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return self.data.decode("gb18030")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _port_allowlist(allowed_ports):
    if allowed_ports is None:
        return None
    if (not isinstance(allowed_ports, (list, tuple)) or not 1 <= len(allowed_ports) <= 100
            or any(type(port) is not int or not 1 <= port <= 65535 for port in allowed_ports)
            or len(set(allowed_ports)) != len(allowed_ports)):
        raise ValueError("allowed_ports 必须为1～100个不重复的有效整数端口")
    return set(allowed_ports)


def _validate_endpoint(url: str, allowed_hosts: list[str], allow_private: bool = False, allowed_ports=None):
    ports = _port_allowlist(allowed_ports)
    if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise FetchError("invalid_url")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise FetchError("invalid_url") from exc
    if parts.scheme not in {"https", "http"} or not host or parts.username is not None or parts.password is not None:
        raise FetchError("network_unsupported", "仅允许无用户凭据的 HTTP/HTTPS 端点")
    if port not in (ports if ports is not None else {80, 443}) and (ports is not None or not allow_private):
        raise FetchError("network_unsupported", "目标端口未登记，未执行请求")
    if host not in {x.lower() for x in allowed_hosts}:
        raise FetchError("host_not_allowed", "目标主机未登记，未执行请求")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise FetchError("dns_failed") from exc
    parsed_addresses = [ipaddress.ip_address(value.split("%")[0]) for value in addresses]
    if not addresses or not allow_private and any(not address.is_global or address.is_multicast for address in parsed_addresses):
        raise FetchError("network_unsupported", "公共探针拒绝私网、回环和保留地址")
    return host, port, sorted(addresses, key=lambda address: (":" in address, address))


def validate_url(url: str, allowed_hosts: list[str], allow_private: bool = False, *, allowed_ports=None) -> str:
    """抓取及每个重定向均重新校验；私网测试仅由测试代码显式开启。"""
    return _validate_endpoint(url, allowed_hosts, allow_private, allowed_ports)[0]


def _connect_addresses(addresses, port, timeout, source_address=None):
    """连接仅使用本次已校验的 IP；TLS 仍由原主机名执行 SNI 和证书验证。"""
    deadline = time.monotonic() + timeout
    last_error = None
    for index, address in enumerate(addresses):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("连接超时")
        connection = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM)
        try:
            # 黑洞 IP 不能占满本次连接预算，给其余已校验地址保留尝试机会。
            connection.settimeout(remaining / (len(addresses) - index))
            if source_address:
                connection.bind(source_address)
            connection.connect((address, port))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("连接超时")
            # 单 IP 时限只约束 connect；TLS 与响应读取仍受原连接时限约束。
            connection.settimeout(remaining)
            return connection
        except OSError as exc:
            connection.close()
            last_error = exc
    raise last_error or OSError("无已校验的连接地址")


def _pinned_connection(connection_class, addresses):
    def create(host, **kwargs):
        connection = connection_class(host, **kwargs)
        connection._create_connection = lambda address, timeout, source_address=None: _connect_addresses(addresses, address[1], timeout, source_address)
        return connection
    return create


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, addresses):
        super().__init__()
        self.addresses = addresses

    def http_open(self, request):
        return self.do_open(_pinned_connection(http.client.HTTPConnection, self.addresses), request)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, addresses):
        super().__init__()
        self.addresses = addresses

    def https_open(self, request):
        return self.do_open(_pinned_connection(http.client.HTTPSConnection, self.addresses), request, context=self._context)


def _retry_after(value: str) -> float | None:
    value = value.strip()
    if value.isdigit():
        try:
            return float(value)
        except (ValueError, OverflowError):
            return None
    try:
        instant = parsedate_to_datetime(value)
        if instant.tzinfo is None:
            return None
        return max(0.0, (instant - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


class Fetcher:
    def __init__(self, budget: Budget, *, allow_private: bool = False, allow_public_redirects: bool = False,
                 connect_timeout_seconds: float = 5, host_concurrency: int = 2):
        if (isinstance(connect_timeout_seconds, bool) or not isinstance(connect_timeout_seconds, (int, float))
                or not math.isfinite(connect_timeout_seconds) or connect_timeout_seconds <= 0
                or type(host_concurrency) is not int or host_concurrency <= 0):
            raise ValueError("连接超时必须为有限正数，同一主机并发必须为正整数")
        self.budget = budget
        self.allow_private = allow_private
        self.allow_public_redirects = allow_public_redirects
        self.connect_timeout_seconds = connect_timeout_seconds
        self.host_concurrency = host_concurrency
        self._host_locks: dict[str, threading.Semaphore] = {}
        self._lock = threading.Lock()

    def get(self, url: str, allowed_hosts: list[str], *, max_bytes: int, timeout: float = 15,
            headers: dict | None = None, partial: bool = False, retries: int = 1, allowed_ports=None,
            allow_partial_timeout: bool = False) -> FetchResult:
        """维护者执行拉取/探测；重试仅处理暂时错误，单轮不会产生多份成功证据。"""
        if type(max_bytes) is not int or max_bytes <= 0 or isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0 or type(retries) is not int or not 0 <= retries <= 1:
            raise ValueError("请求必须有正整数字节上限、有限超时，且最多重试1次")
        if type(allow_partial_timeout) is not bool:
            raise ValueError("allow_partial_timeout 必须为布尔值")
        _port_allowlist(allowed_ports)
        deadline = time.monotonic() + timeout
        if self.budget.deadline is not None:
            deadline = min(deadline, self.budget.deadline)
        initial = url
        for attempt in range(retries + 1):
            try:
                return self._once(initial, allowed_hosts, max_bytes, deadline, headers or {}, partial, allowed_ports, allow_partial_timeout)
            except FetchError as exc:
                if exc.code not in {"rate_limited", "server_error", "fetch_timeout", "connection_failed"} or attempt >= retries:
                    raise
                remaining = deadline - time.monotonic()
                delay = exc.retry_after if exc.code == "rate_limited" else .3
                # 未知或超出本轮预算的 Retry-After 留给后续调度，绝不立即重试。
                if delay is None or not math.isfinite(delay) or remaining <= delay + .1:
                    raise
                time.sleep(delay)
        raise FetchError("connection_failed")

    def _once(self, url, allowed_hosts, max_bytes, deadline, headers, partial, allowed_ports=None, allow_partial_timeout=False):
        started = time.monotonic()
        # Cross-host destinations are trusted only after an actual redirect, and
        # are still validated and pinned independently on every request.
        redirect_hosts = set()
        for _ in range(6):
            self.budget.check()
            request_hosts = [*allowed_hosts, *redirect_hosts]
            host, _, addresses = _validate_endpoint(url, request_hosts, self.allow_private, allowed_ports)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(), _PinnedHTTPHandler(addresses), _PinnedHTTPSHandler(addresses))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError("fetch_timeout")
            safe_headers = {"User-Agent": "LiveVideo-Aggregator/0.1", "Accept-Encoding": "identity"}
            for key, value in headers.items():
                if not isinstance(key, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+", key) or not isinstance(value, str) or any(c in value for c in ("\r", "\n", "\0")):
                    raise FetchError("invalid_header")
                if key.lower() in {"host", "cookie", "authorization", "proxy-authorization"}:
                    raise FetchError("private_credentials")
                safe_headers[key] = value
            with self._lock:
                semaphore = self._host_locks.setdefault(host, threading.Semaphore(self.host_concurrency))
            if not semaphore.acquire(timeout=remaining):
                raise FetchError("fetch_timeout")
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise FetchError("fetch_timeout")
                request = urllib.request.Request(url, headers=safe_headers)
                try:
                    response = opener.open(request, timeout=min(remaining, self.connect_timeout_seconds))
                except urllib.error.HTTPError as exc:
                    if exc.code in {301, 302, 303, 307, 308} and exc.headers.get("Location"):
                        new_url = urljoin(url, exc.headers["Location"])
                        # 跨域重定向不转发来源专属请求头，防止泄露鉴权或来源信息。
                        if urlsplit(new_url).netloc.lower() != urlsplit(url).netloc.lower() or urlsplit(new_url).scheme != urlsplit(url).scheme:
                            headers = {}
                        if self.allow_public_redirects:
                            redirect_host = (urlsplit(new_url).hostname or "").lower()
                            if redirect_host:
                                redirect_hosts.add(redirect_host)
                        url = new_url
                        exc.close()
                        continue
                    code = "rate_limited" if exc.code == 429 else "server_error" if exc.code >= 500 else "http_error"
                    retry_after = _retry_after(exc.headers.get("Retry-After", "")) if exc.code == 429 else None
                    exc.close()
                    raise FetchError(code, status=exc.code, retry_after=retry_after)
                with response:
                    chunks, size, truncated = [], 0, False
                    sample_timeout = (partial and allow_partial_timeout
                                      and response.headers.get("Content-Encoding", "").lower() != "gzip")
                    while True:
                        if time.monotonic() >= deadline:
                            if sample_timeout and size:
                                self.budget.check()
                                truncated = True
                                break
                            raise FetchError("fetch_timeout")
                        # 上限处仍须允许读到 EOF；下一条请求由 Budget.check 拒绝。
                        budget_read_size = (max(1, self.budget.max_bytes - self.budget.bytes_used + 1)
                                            if self.budget.max_bytes is not None else 16384)
                        read_size = min(16384, max_bytes + 1 - size, budget_read_size)
                        try:
                            chunk = response.read1(read_size) if hasattr(response, "read1") else response.read(read_size)
                        except (TimeoutError, socket.timeout):
                            if not sample_timeout or not size:
                                raise
                            self.budget.check()
                            truncated = True
                            break
                        except urllib.error.URLError as exc:
                            if not isinstance(exc.reason, (TimeoutError, socket.timeout)) or not sample_timeout or not size:
                                raise
                            self.budget.check()
                            truncated = True
                            break
                        if not chunk:
                            if getattr(response, "length", None):
                                raise FetchError("connection_failed", "响应提前结束")
                            break
                        self.budget.consume(len(chunk))
                        size += len(chunk)
                        chunks.append(chunk)
                        if size > max_bytes:
                            if not partial:
                                raise FetchError("response_too_large")
                            truncated = True
                            break
                    data = b"".join(chunks)[:max_bytes]
                    response_headers = dict(response.headers.items())
                    if response.headers.get("Content-Encoding", "").lower() == "gzip":
                        if truncated:
                            raise FetchError("response_too_large")
                        with gzip.GzipFile(fileobj=io.BytesIO(data)) as zipped:
                            data = zipped.read(max_bytes + 1)
                        if len(data) > max_bytes:
                            raise FetchError("response_too_large")
                    return FetchResult(url, data, response.status, response_headers, int((time.monotonic() - started) * 1000), truncated)
            except (TimeoutError, socket.timeout) as exc:
                raise FetchError("fetch_timeout") from exc
            except urllib.error.URLError as exc:
                code = "fetch_timeout" if isinstance(exc.reason, (TimeoutError, socket.timeout)) else "connection_failed"
                raise FetchError(code) from exc
            except (OSError, ValueError, EOFError, http.client.HTTPException) as exc:
                raise FetchError("connection_failed") from exc
            finally:
                semaphore.release()
        raise FetchError("redirect_limit")
