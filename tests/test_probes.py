"""本地 HTTP 样本和真实媒体工具共同验证播放证据。"""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from livevideo.fetcher import Budget, FetchError, Fetcher, FetchResult
from livevideo.probes import media_probe, media_tools, reachability
from livevideo.registry import DEFAULT_POLICY


ROOT = Path(__file__).resolve().parents[1]


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.path)
        body = self.server.files.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def log_message(self, *_args):
        pass


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.policy = deepcopy(DEFAULT_POLICY)
        self.policy["limits"]["media_wall_timeout_seconds"] = 15
        self.fetcher = Fetcher(Budget(16 * 1024 * 1024, 30), allow_private=True)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        self.server.files = {}
        self.server.requests = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:" + str(self.server.server_port)
        self.line = {"line_id": "fixture", "revision": "r1", "protocol": "hls", "url": self.base + "/playlist.m3u8"}

    def probe(self, tools=None):
        return media_probe(self.fetcher, self.line, ["127.0.0.1"], "run1", "fixture", self.policy, tools or media_tools(ROOT))

    def test_missing_probe_is_unsupported_without_network(self):
        result = self.probe((None, None))
        self.assertEqual((result[0]["result"], result[0]["error_code"]), ("unsupported", "runtime_unsupported"))
        self.assertEqual(self.server.requests, [])

    def test_http_200_html_is_not_a_valid_hls_or_reachability(self):
        self.server.files["/playlist.m3u8"] = b"<html>not media</html>"
        result = reachability(self.fetcher, self.line, ["127.0.0.1"], "run1", "fixture", self.policy)
        self.assertEqual((result["result"], result["error_code"]), ("fail", "media_unreadable"))
        result = self.probe(("unneeded", None))
        self.assertEqual((result[0]["result"], result[0]["error_code"]), ("fail", "invalid_playlist"))

    def test_low_bitrate_continuous_entry_keeps_received_media_within_entry_budget(self):
        self.line.update(protocol="http_media", url=self.base + "/radio.mp3")
        self.fetcher = Fetcher(Budget(None, None), allow_private=True)
        clock = [100.0]
        response = Mock()
        response.status, response.headers = 200, {}
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        def read(_size):
            clock[0] += 1
            return b"\xff\xfb" + b"\x00" * 3998

        response.read1 = Mock(side_effect=read)
        opener = Mock()
        opener.open.return_value = response
        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), \
             patch("livevideo.probes.time.monotonic", side_effect=lambda: clock[0]):
            result = reachability(self.fetcher, self.line, ["127.0.0.1"], "run1", "fixture", self.policy)
        self.assertEqual((result["stage"], result["result"]), ("reachability", "pass"))
        self.assertTrue(result["evidence"]["truncated"])
        self.assertEqual(result["bytes_read"], 60000)
        self.assertLess(result["bytes_read"], self.policy["limits"]["light_line_max_bytes"])
        self.assertEqual(clock[0] - 100, self.policy["limits"]["light_wall_timeout_seconds"])
        self.assertEqual(response.read1.call_count, 15)
        self.assertEqual(self.server.requests, [])

    def test_partial_entry_rejects_error_pages_and_leaves_unknown_samples_inconclusive(self):
        self.line.update(protocol="http_media", url=self.base + "/continuous")
        for body, expected in ((b"<html>upstream error", "media_unreadable"),
                               (b" { \"message\": \"unavailable\" }", "media_unreadable"),
                               (b"[\"unavailable\"]", "media_unreadable"),
                               (b"<?xml version=\"1.0\"?><Error>Unavailable</Error>", "media_unreadable"),
                               (b"upstream service unavailable", "partial_media"),
                               (b"", "media_unreadable")):
            with self.subTest(body=body), patch.object(self.fetcher, "get", return_value=FetchResult(
                    self.line["url"], body, 200, {"content-type": "audio/mpeg"}, 15000, True)):
                result = reachability(self.fetcher, self.line, ["127.0.0.1"], "run1", "fixture", self.policy)
            self.assertEqual(result["error_code"], expected)
            self.assertNotEqual(result["result"], "pass")

    def test_hls_entry_stays_strict_while_continuous_media_allows_partial_timeout(self):
        for protocol, path in (("hls", "/playlist"), ("http_media", "/playlist.m3u8"),
                               ("http_media", "/playlist.m3u")):
            self.line.update(protocol=protocol, url=self.base + path)
            with self.subTest(protocol=protocol, path=path), \
                 patch.object(self.fetcher, "get", side_effect=FetchError("fetch_timeout")) as get:
                result = reachability(self.fetcher, self.line, ["127.0.0.1"], "run1", "fixture", self.policy)
            self.assertNotIn("allow_partial_timeout", get.call_args.kwargs)
            self.assertEqual(result["error_code"], "fetch_timeout")
            self.assertEqual(get.call_args.kwargs["timeout"], 15)

    def test_fetch_failures_preserve_http_status_and_retry_after_in_both_stages(self):
        for code, status, retry_after in (("http_error", 403, None), ("server_error", 503, None),
                                          ("rate_limited", 429, 7), ("rate_limited", 429, 0)):
            with self.subTest(code=code, retry_after=retry_after), \
                 patch.object(self.fetcher, "get", side_effect=FetchError(code, status=status, retry_after=retry_after)):
                reach = reachability(self.fetcher, self.line, ["127.0.0.1"], "run1", "fixture", self.policy)
                media = self.probe(("unneeded", None))[0]
                self.assertEqual((reach["stage"], media["stage"]), ("reachability", "media"))
                for result in (reach, media):
                    self.assertEqual(result["error_code"], code)
                    self.assertEqual(result["http_status"], status)
                    self.assertEqual(result["evidence"]["http_status"], status)
                    if retry_after is None:
                        self.assertNotIn("retry_after_seconds", result["evidence"])
                    else:
                        self.assertEqual(result["evidence"]["retry_after_seconds"], retry_after)
        self.assertEqual(self.server.requests, [])

    def test_unregistered_hls_segment_host_is_not_requested(self):
        self.server.files["/playlist.m3u8"] = ("#EXTM3U\n#EXTINF:2,\nhttp://localhost:" + str(self.server.server_port) + "/segment.ts\n").encode()
        result = self.probe(("unneeded", None))
        self.assertEqual((result[0]["result"], result[0]["error_code"]), ("unsupported", "host_not_allowed"))
        self.assertEqual(self.server.requests, ["/playlist.m3u8"])

    def test_malformed_media_sequence_reports_playlist_error(self):
        self.server.files["/playlist.m3u8"] = b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:bad\n#EXTINF:2,\nsegment.ts\n"
        result = self.probe(("unneeded", None))
        self.assertEqual(result[0]["error_code"], "invalid_playlist")

    def test_every_hls_reference_keeps_the_explicit_port_allowlist(self):
        port = self.server.server_port
        denied = "http://127.0.0.1:" + str(port + 1 if port < 65535 else port - 1) + "/denied"
        playlists = {
            "variant": "#EXT-X-STREAM-INF:BANDWIDTH=100\n" + denied + "\n",
            "key": '#EXT-X-KEY:METHOD=AES-128,URI="' + denied + '"\n#EXTINF:2,\nsegment.ts\n',
            "map": '#EXT-X-MAP:URI="' + denied + '"\n#EXTINF:2,\nsegment.ts\n',
            "segment": "#EXTINF:2,\n" + denied + "\n",
        }
        for kind, body in playlists.items():
            with self.subTest(kind=kind):
                self.server.requests.clear()
                self.server.files["/playlist.m3u8"] = ("#EXTM3U\n" + body).encode()
                result = media_probe(self.fetcher, self.line, ["127.0.0.1"], "run1", "fixture", self.policy, ("unneeded", None), allowed_ports=[port])
                self.assertEqual((result[0]["result"], result[0]["error_code"]), ("unsupported", "network_unsupported"))
                self.assertEqual(self.server.requests, ["/playlist.m3u8"])

    def test_configured_sample_deadline_keeps_playlist_key_and_init_strict(self):
        self.policy["limits"].update(media_wall_timeout_seconds=40, media_download_timeout_seconds=12)
        clock, calls = [100.0], []
        playlist = (b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key"\n'
                    b'#EXT-X-MAP:URI="init"\n#EXTINF:3,\nsegment.ts\n')
        pages = {self.line["url"]: playlist, self.base + "/key": b"x" * 16,
                 self.base + "/init": b"init", self.base + "/segment.ts": b"sample"}
        def get(url, _hosts, **kwargs):
            calls.append((url, kwargs))
            truncated = url.endswith("segment.ts")
            if truncated:
                clock[0] += 12
            return FetchResult(url, pages[url], 200, {}, 1, truncated)
        commands = [subprocess.CompletedProcess([], 0, b'{"streams":[{"codec_type":"video"}]}', b''),
                    subprocess.CompletedProcess([], 0, b'frame=1\nout_time_us=1000000\n', b'')]
        with patch.object(self.fetcher, "get", side_effect=get), \
             patch("livevideo.probes.time.monotonic", side_effect=lambda: clock[0]), \
             patch("livevideo.probes.subprocess.run", side_effect=commands) as run:
            observations = self.probe(("probe", "decode"))
        self.assertEqual([(row["stage"], row["result"]) for row in observations], [("media", "pass"), ("decode", "pass")])
        self.assertEqual([url for url, _ in calls], [self.line["url"], self.base + "/key",
                                                    self.base + "/init", self.base + "/segment.ts"])
        self.assertTrue(all(0 < kwargs["timeout"] <= 12 for _, kwargs in calls))
        self.assertTrue(all(not kwargs.get("allow_partial_timeout", False) for _, kwargs in calls[:3]))
        self.assertTrue(calls[3][1]["allow_partial_timeout"])
        self.assertEqual([kwargs["partial"] for _, kwargs in calls], [False, False, False, True])
        self.assertTrue(observations[0]["evidence"]["sample_truncated"])
        self.assertTrue(all(call.kwargs["timeout"] == 28 for call in run.call_args_list))

    def test_default_sampling_does_not_enable_partial_timeout(self):
        self.line.update(protocol="http_media", url=self.base + "/stream.ts")
        with patch.object(self.fetcher, "get", side_effect=FetchError("fetch_timeout")) as get:
            observations = self.probe(("probe", "decode"))
        self.assertNotIn("allow_partial_timeout", get.call_args.kwargs)
        self.assertEqual(observations[0]["error_code"], "fetch_timeout")


class RealMediaProbeTests(ProbeTests):
    @classmethod
    def setUpClass(cls):
        cls.tools = media_tools(ROOT)
        if not all(cls.tools):
            raise unittest.SkipTest("ffprobe/ffmpeg 未安装，真实媒体集成测试未执行")
        cls.directory = ROOT / ".work" / "tests" / uuid4().hex
        cls.directory.mkdir(parents=True)
        cls.addClassCleanup(shutil.rmtree, cls.directory)
        playlist = cls.directory / "playlist.m3u8"
        command = [cls.tools[1], "-nostdin", "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=25", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "3", "-c:v", "mpeg2video", "-g", "25", "-c:a", "mp2", "-f", "hls", "-hls_time", "1", "-hls_list_size", "0", "-hls_segment_filename", str(cls.directory / "segment%03d.ts"), str(playlist)]
        subprocess.run(command, capture_output=True, check=True, timeout=20, stdin=subprocess.DEVNULL)
        cls.files = {"/" + path.name: path.read_bytes() for path in cls.directory.iterdir()}

    def setUp(self):
        super().setUp()
        self.server.files.update(self.files)

    def test_actual_hls_identification_and_short_decode(self):
        observations = self.probe(self.tools)
        self.assertEqual([(row["stage"], row["result"]) for row in observations], [("media", "pass"), ("decode", "pass")])
        evidence = observations[0]["evidence"]
        self.assertEqual((evidence["audio_streams"], evidence["video_streams"]), (1, 1))
        self.assertFalse(evidence["sample_truncated"])
        self.assertEqual(evidence["liveness"], "not_checked")
        self.assertEqual(self.server.requests, ["/playlist.m3u8", "/segment000.ts"])

    def test_slow_continuous_transport_sample_keeps_time_for_actual_decode(self):
        self.policy["limits"].update(media_wall_timeout_seconds=40, media_download_timeout_seconds=12)
        self.line.update(protocol="http_media", url=self.base + "/continuous.ts")
        sample = self.files["/segment000.ts"]
        clock, payload = [100.0], [sample]
        response = Mock()
        response.status, response.headers = 200, {}
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        def read(size):
            if payload[0]:
                chunk, payload[0] = payload[0][:size], payload[0][size:]
                return chunk
            clock[0] += 12
            raise TimeoutError("continuous stream sample deadline")
        response.read1 = Mock(side_effect=read)
        opener = Mock()
        opener.open.return_value = response
        self.fetcher = Fetcher(Budget(None, None), allow_private=True)
        with patch("livevideo.fetcher.urllib.request.build_opener", return_value=opener), \
             patch("livevideo.probes.time.monotonic", side_effect=lambda: clock[0]):
            observations = self.probe(self.tools)
        self.assertEqual([(row["stage"], row["result"]) for row in observations], [("media", "pass"), ("decode", "pass")])
        self.assertEqual(observations[0]["bytes_read"], len(sample))
        self.assertTrue(observations[0]["evidence"]["sample_truncated"])
        self.assertLess(clock[0] - 100, 40)

    def test_truncated_sample_is_inconclusive(self):
        self.policy["limits"]["media_line_max_bytes"] = len(self.files["/playlist.m3u8"]) + 100
        observations = self.probe(self.tools)
        self.assertEqual((observations[0]["result"], observations[0]["error_code"]), ("inconclusive", "partial_media"))
        self.assertGreater(observations[0]["bytes_read"], 100)

    def test_missing_decode_runtime_preserves_media_evidence(self):
        observations = self.probe((self.tools[0], str(self.directory / "missing_ffmpeg.exe")))
        self.assertEqual([(row["stage"], row["result"]) for row in observations], [("media", "pass"), ("decode", "unsupported")])
        self.assertEqual(observations[1]["error_code"], "runtime_unsupported")

    def test_decoder_must_produce_output_and_exit_successfully(self):
        real_run = subprocess.run
        for return_code, progress in ((0, b"progress=end\n"), (1, b"frame=25\nout_time_us=1000000\n")):
            with self.subTest(return_code=return_code):
                def run(command, **kwargs):
                    if command[0] == self.tools[1]:
                        return subprocess.CompletedProcess(command, return_code, stdout=progress, stderr=b"")
                    return real_run(command, **kwargs)

                with patch("livevideo.probes.subprocess.run", side_effect=run):
                    observations = self.probe(self.tools)
                self.assertEqual([(row["stage"], row["result"]) for row in observations], [("media", "pass"), ("decode", "fail")])
                self.assertEqual(observations[1]["error_code"], "decode_failed")


if __name__ == "__main__":
    unittest.main()
