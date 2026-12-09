"""原生点播 JSON 契约与有界功能抽检；仅替换 HTTP I/O。"""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from livevideo.fetcher import FetchError, FetchResult
from livevideo.registry import DEFAULT_POLICY
from livevideo.vod import FUNCTION_STAGES, api_url, native_config, native_probe, playable_address


API = "https://api.example/vod/"
SOURCE = {"id": "native_demo", "name": "示例点播", "url": API, "allowed_hosts": ["api.example"],
          "validation": {"api_sample": True}}
SITE = {"site_id": "native_demo__native_demo", "revision": "sha256:site"}
CATALOG = {"class": [{"type_id": 1, "type_name": "电影"}],
           "list": [{"vod_id": 42, "vod_name": "Sample Movie"}]}
DETAIL = {"list": [{"vod_id": 42, "vod_name": "Sample Movie",
                     "vod_play_url": "预告$https://media.example/preview.html$$$正片$https://media.example/movie.m3u8?signature=secret#备用$https://media.example/movie.mp4"}]}


class ApiFetcher:
    def __init__(self):
        self.responses = {api_url(API, ac="list"): CATALOG,
                          api_url(API, ac="list", wd="Sample"): CATALOG,
                          api_url(API, ac="videolist", ids="42"): DETAIL}
        self.calls = []

    def get(self, url, allowed_hosts, *, max_bytes, timeout, **options):
        self.calls.append((url, allowed_hosts, max_bytes, timeout, options))
        answer = self.responses.get(url, FetchError("http_404"))
        if isinstance(answer, Exception):
            raise answer
        raw = answer.encode() if isinstance(answer, str) else json.dumps(answer).encode()
        if len(raw) > max_bytes:
            raise FetchError("response_too_large")
        return FetchResult(url, raw, 200, {"Content-Type": "application/json"}, 2)


class NativeVodTests(unittest.TestCase):
    def setUp(self):
        self.source = deepcopy(SOURCE)
        self.policy = deepcopy(DEFAULT_POLICY)
        self.fetcher = ApiFetcher()

    def probe(self):
        return native_probe(self.fetcher, self.source, SITE, "run1", "home-v4", self.policy)

    def test_config_requires_native_arrays_and_ignores_external_plugins(self):
        payload = {**CATALOG, "spider": "https://malicious.example/plugin.jar", "sites": [{"jar": "plugin.jar"}]}
        config = native_config(self.source, payload)
        self.assertEqual(config, {"sites": [{"key": "native_demo", "name": "示例点播", "type": 1,
                                            "api": API, "searchable": 1, "quickSearch": 1, "filterable": 1}]})
        for invalid in ([], {}, {"class": [], "list": {}}, {"class": {}, "list": []}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                native_config(self.source, invalid)

    def test_hierarchical_categories_keep_only_leaves_in_api_order(self):
        payload = {"class": [
            {"type_id": 1, "type_pid": 0, "type_name": "电影片"},
            {"type_id": "2", "type_pid": "1", "type_name": "动作片"},
            {"type_id": 3, "type_pid": 1, "type_name": "喜剧片"},
            {"type_id": 4, "type_pid": 2, "type_name": "武侠动作"},
            {"type_id": 5, "type_pid": 0, "type_name": "纪录片"},
        ], "list": []}
        site = native_config(self.source, payload)["sites"][0]
        self.assertEqual(site["categories"], ["喜剧片", "武侠动作", "纪录片"])
        self.assertEqual(site["filterable"], 1)

    def test_flat_categories_do_not_override_client_category_selection(self):
        for classes in ([], CATALOG["class"], [
            {"type_id": 1, "type_pid": 0, "type_name": "电影"},
            {"type_id": 2, "type_pid": 0, "type_name": "电视剧"},
        ]):
            with self.subTest(classes=classes):
                self.assertNotIn("categories", native_config(self.source, {"class": classes, "list": []})["sites"][0])

    def test_malformed_category_fields_are_ignored_without_inventing_relationships(self):
        invalid = [None, "电影", {},
                   {"type_id": [], "type_pid": 1, "type_name": "坏 ID"},
                   {"type_id": 3, "type_pid": [], "type_name": "坏父 ID"},
                   {"type_id": 4, "type_pid": 1, "type_name": []},
                   {"type_id": 5, "type_pid": 1, "type_name": " \n"},
                   {"type_id": True, "type_pid": 0, "type_name": "布尔 ID"},
                   {"type_id": 6, "type_pid": True, "type_name": "布尔父 ID"}]
        parent = {"type_id": 1, "type_pid": 0, "type_name": "电影片"}
        payload = {"class": [parent, *invalid], "list": []}
        self.assertNotIn("categories", native_config(self.source, payload)["sites"][0])
        payload["class"].append({"type_id": 2, "type_pid": 1, "type_name": "动作片"})
        self.assertEqual(native_config(self.source, payload)["sites"][0]["categories"], ["动作片"])

    def test_all_function_stages_pass_without_requesting_media_or_leaking_addresses(self):
        result = self.probe()
        self.assertEqual([(item["stage"], item["result"]) for item in result], [(stage, "pass") for stage in FUNCTION_STAGES])
        self.assertEqual(len(self.fetcher.calls), 3)
        self.assertNotIn("media.example", json.dumps(result))
        self.assertNotIn("secret", json.dumps(result))
        for _, hosts, maximum, timeout, options in self.fetcher.calls:
            self.assertEqual(hosts, ["api.example"])
            self.assertEqual(maximum, self.policy["limits"]["config_max_bytes"])
            self.assertEqual(timeout, self.policy["limits"]["light_wall_timeout_seconds"])
            self.assertEqual(options, {"retries": 0})

    def test_search_failure_does_not_invent_detail_or_resolve_failures(self):
        self.fetcher.responses[api_url(API, ac="list", wd="Sample")] = {"list": []}
        result = {item["stage"]: item for item in self.probe()}
        self.assertEqual(result["search"]["result"], "fail")
        self.assertEqual(result["detail"]["result"], "pass")
        self.assertEqual(result["resolve"]["result"], "pass")

    def test_search_prefers_configured_sample_keyword_over_catalog_title(self):
        self.source["validation"]["sample_keyword"] = "西游记"
        search_url = api_url(API, ac="list", wd="西游记")
        self.fetcher.responses[search_url] = {"list": [{"vod_id": 99, "vod_name": "西游记续集"}]}
        self.fetcher.responses[api_url(API, ac="videolist", ids="99")] = {"list": [{"vod_id": 99, "vod_name": "西游记续集", "vod_play_url": "正片$https://media.example/movie.m3u8"}]}
        result = {item["stage"]: item for item in self.probe()}
        self.assertEqual(result["search"]["result"], "pass")
        self.assertIn(search_url, [call[0] for call in self.fetcher.calls])
        self.assertNotIn(api_url(API, ac="list", wd="Sample"), [call[0] for call in self.fetcher.calls])
        self.assertEqual(result["detail"]["result"], "pass")
        self.assertIn(api_url(API, ac="videolist", ids="99"), [call[0] for call in self.fetcher.calls])

    def test_media_sampling_uses_resolved_address_and_exact_source_hosts(self):
        self.source["validation"]["media_sample"] = True
        self.source["media_allowed_hosts"] = ["media.example"]
        with patch("livevideo.vod.media_probe", return_value=[{"stage": "media", "result": "fail", "error_code": "http_403"}]) as media:
            result = native_probe(self.fetcher, self.source, SITE, "run1", "home-v4", self.policy, tools=("ffprobe", "ffmpeg"))
        args = media.call_args.args
        self.assertEqual(args[1]["line_id"], SITE["site_id"])
        self.assertEqual(args[1]["protocol"], "hls")
        self.assertEqual(args[2], ["media.example"])
        self.assertEqual(args[-1], ("ffprobe", "ffmpeg"))
        self.assertEqual(result[-1]["result"], "fail")
        self.assertNotIn("media.example", json.dumps(result))

    def test_unresolved_media_never_calls_media_probe(self):
        self.source["validation"]["media_sample"] = True
        self.fetcher.responses[api_url(API, ac="videolist", ids="42")] = {"list": [{"vod_id": 42, "vod_name": "Sample Movie", "vod_play_url": "https://media.example/player.html"}]}
        with patch("livevideo.vod.media_probe") as media:
            result = self.probe()
        media.assert_not_called()
        self.assertEqual(result[-1]["stage"], "media")
        self.assertEqual(result[-1]["result"], "unsupported")

    def test_catalog_errors_leave_dependent_stages_unverified(self):
        for answer, expected in (("not JSON", "fail"), ({"class": [], "list": []}, "fail"),
                                 (FetchError("host_not_allowed"), "unsupported"),
                                 (FetchError("skipped_budget"), "skipped")):
            with self.subTest(answer=answer):
                self.fetcher = ApiFetcher()
                self.fetcher.responses[api_url(API, ac="list")] = answer
                result = self.probe()
                self.assertEqual(result[0]["result"], expected)
                self.assertTrue(all(item["result"] == "unsupported" for item in result[1:]))
                self.assertEqual(len(self.fetcher.calls), 1)

    def test_detail_must_match_sample_and_provide_a_supported_playback_address(self):
        detail_url = api_url(API, ac="videolist", ids="42")
        self.fetcher.responses[detail_url] = {"list": [{"vod_id": 99, "vod_name": "Other", "vod_play_url": "https://media.example/a.mp4"}]}
        result = {item["stage"]: item for item in self.probe()}
        self.assertEqual(result["detail"]["result"], "fail")
        self.assertEqual(result["resolve"]["result"], "unsupported")
        self.fetcher.responses[detail_url] = {"list": [{"vod_id": 42, "vod_name": "Sample Movie", "vod_play_url": "正片$https://media.example/player.html"}]}
        result = {item["stage"]: item for item in self.probe()}
        self.assertEqual(result["detail"]["result"], "pass")
        self.assertEqual(result["resolve"]["result"], "fail")

    def test_response_budget_and_disabled_sampling_never_fake_success(self):
        self.policy["limits"]["config_max_bytes"] = 4
        result = self.probe()
        self.assertEqual(result[0]["result"], "inconclusive")
        self.assertEqual(result[0]["error_code"], "response_too_large")
        self.fetcher.calls.clear()
        self.source["validation"]["api_sample"] = False
        self.assertTrue(all(item["result"] == "unsupported" for item in self.probe()))
        self.assertEqual(self.fetcher.calls, [])

    def test_playback_parser_rejects_credentials_private_hosts_and_nonmedia_paths(self):
        self.assertEqual(playable_address("A$https://media.example/a.html$$$B$https://media.example/b.MP4?k=1"), "https://media.example/b.MP4?k=1")
        for value in (None, "", "javascript:alert(1)", "https://media.example/player.html",
                      "http://127.0.0.1/a.m3u8", "https://localhost/a.mp4", "http://user:pass@media.example/a.mp4"):
            with self.subTest(value=value):
                self.assertIsNone(playable_address(value))


if __name__ == "__main__":
    unittest.main()
