"""真实归一化与状态归并链路的确定性集成测试，不连接外部媒体。"""

import copy
import hashlib
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import uuid

from livevideo.builder import verify_release
from livevideo.fetcher import Budget, FetchError, FetchResult
from livevideo.pipeline import PublicationRejected, build as pipeline_build, collect
from livevideo.probes import observation
from livevideo.vod import api_url


SOURCE_VOD = "https://registry.example/vod.json"
SOURCE_LIVE = "https://registry.example/live.m3u"
MEDIA = "https://media.example/demo.m3u8"
BASE = "https://publish.example/project/"
VOD = {"spider": "./plugins/spider.jar", "sites": [{"key": "simple", "name": "公开示例", "type": 1, "api": "./api.php"}], "wallpaper": "./wall.jpg"}
LIVE = '#EXTM3U\n#EXTINF:-1 tvg-id="demo" group-title="公开频道",演示频道 HD\n' + MEDIA + '\n'
PLAYLIST = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nsegment.ts\n"


def build(candidate, base_url, out):
    """普通用例模拟采集完立即构建，避免主机时间影响固定时刻的证据。"""
    with patch("livevideo.pipeline.utc_now", return_value=candidate["generated_at"]):
        return pipeline_build(candidate, base_url, out)


class FakeFetcher:
    """只替代边界 I/O；归一化、观测、归并、门禁和导出均运行真实代码。"""
    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.budget = Budget(1000000, 60)

    def get(self, url, allowed_hosts, *, max_bytes, timeout, **kwargs):
        if urlsplit(url).hostname not in allowed_hosts:
            raise FetchError("host_not_allowed")
        self.calls.append(url)
        answer = self.responses.get(url, FetchError("http_404"))
        if isinstance(answer, Exception):
            raise answer
        data = answer.encode("utf-8") if isinstance(answer, str) else answer
        if len(data) > max_bytes and not kwargs.get("partial"):
            raise FetchError("response_too_large")
        data = data[:max_bytes]
        self.budget.consume(len(data))
        return FetchResult(url, data, 200, {"content-type": "application/octet-stream"}, 2)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(__file__).resolve().parents[1] / ".work/test-temp" / ("pipeline-" + uuid.uuid4().hex)
        self.work.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.work)
        self.config, self.state, self.candidate_dir, self.dist = (self.work / name for name in ("config", "state", "candidate", "dist"))
        self.config.mkdir()
        self.sources = [
            {"id": "vod_reference", "name": "点播参考", "kind": "vod_config", "enabled": True, "url": SOURCE_VOD, "allowed_hosts": ["registry.example"], "publication": "reference", "redistribution": "reference_only", "network_profiles": ["local-public"], "validation": {"config": True, "api_sample": False, "media_sample": False}},
            {"id": "live_adapted", "name": "直播适配", "kind": "live_m3u", "enabled": True, "url": SOURCE_LIVE, "allowed_hosts": ["registry.example"], "media_allowed_hosts": ["media.example"], "publication": "adapted", "redistribution": "own", "network_profiles": ["local-public"], "validation": {"config": True, "api_sample": False, "media_sample": True}},
        ]
        self.policy = {"schema_version": 1}
        self.sources[0]["source_category"] = "aggregator"
        self.responses = {SOURCE_VOD: json.dumps(VOD), SOURCE_LIVE: LIVE, MEDIA: PLAYLIST}
        self.now = "2026-12-08T03:00:00Z"
        self.media_result = "pass"
        self.write_config()

    def write_config(self):
        (self.config / "sources.yaml").write_text(json.dumps({"schema_version": 1, "sources": self.sources}), encoding="utf-8")
        (self.config / "policy.yaml").write_text(json.dumps(self.policy), encoding="utf-8")

    def media(self, fetcher, line, hosts, run_id, network, policy, tools):
        result = []
        for stage in ("media", "decode"):
            status = "unsupported" if stage == "decode" and not tools[1] else self.media_result
            result.append(observation(run_id, line["line_id"], line["revision"], network, stage, status, policy,
                                      error=None if status == "pass" else "runtime_unsupported" if status == "unsupported" else "media_unreadable",
                                      evidence={"video_streams": 1, "audio_streams": 1, "decoder_checked": stage == "decode" and status == "pass"}))
        return result

    def run_round(self, when=None, tools=("fake-ffprobe", "fake-ffmpeg")):
        if when:
            self.now = when
        self.write_config()
        self.fetcher = FakeFetcher(self.responses)
        with patch("livevideo.pipeline.utc_now", return_value=self.now), patch("livevideo.probes.utc_now", return_value=self.now), patch("livevideo.pipeline.media_probe", side_effect=self.media), patch("livevideo.vod.media_probe", side_effect=self.media):
            return collect(self.config, self.state, self.candidate_dir, fetcher=self.fetcher, tools=tools)

    def healthy(self):
        first = self.run_round()
        self.assertFalse(first["lines"][0]["eligible"])
        second = self.run_round("2026-12-08T03:01:00Z")
        self.assertTrue(second["lines"][0]["eligible"])
        return second

    def add_native_vod(self):
        api = "https://registry.example/native/"
        self.sources.append({"id": "native_demo", "name": "原生点播", "kind": "vod_native",
                             "url": api, "allowed_hosts": ["registry.example"], "publication": "adapted",
                             "redistribution": "own", "media_allowed_hosts": ["media.example"],
                             "validation": {"config": True, "api_sample": True, "media_sample": True}})
        catalog = {"class": [{"type_id": 1}], "list": [{"vod_id": 42, "vod_name": "Sample Movie"}]}
        detail = {"list": [{"vod_id": 42, "vod_name": "Sample Movie", "vod_play_url": "正片$https://media.example/movie.m3u8"}]}
        self.responses.update({api: json.dumps(catalog), api_url(api, ac="list"): json.dumps(catalog),
                               api_url(api, ac="list", wd="Sample"): json.dumps(catalog),
                               api_url(api, ac="videolist", ids="42"): json.dumps(detail)})
        return api

    def files(self):
        return {path.relative_to(self.dist).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.dist.rglob("*") if path.is_file()}

    def test_real_model_chain_requires_two_independent_successes(self):
        first = self.run_round()
        line = first["lines"][0]
        self.assertEqual(first["summary"]["sources_valid"], 2)
        self.assertEqual(line["source_ids"], ["live_adapted"])
        self.assertEqual(line["health"]["status"], "unknown")
        self.assertFalse(line["eligible"])
        self.assertEqual(line["health"]["stages"]["decode"]["consecutive_passes"], 1)
        build(first, BASE, self.dist)
        self.assertEqual(json.loads((self.dist / "box.json").read_text(encoding="utf-8"))["lives"], [])
        second = self.run_round("2026-12-08T03:01:00Z")
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(second["lines"][0]["line_id"], line["line_id"])
        self.assertTrue(second["lines"][0]["eligible"])
        self.assertEqual(set(second["lines"][0]["health"]["required_stages"]), {"config", "reachability", "media", "decode"})
        build(second, BASE, self.dist)
        self.assertIn(MEDIA, (self.dist / "live.m3u").read_text(encoding="utf-8"))
        self.assertTrue(verify_release(self.dist)["valid"])

    def test_reference_vod_retains_upstream_without_mirroring_or_uniform_sites(self):
        value = self.healthy()
        self.assertTrue(value["vod_sites"])
        self.assertTrue(all(not site["eligible"] for site in value["vod_sites"]))
        self.assertTrue(any(obs["stage"] == "resolve" and obs["result"] == "unsupported" for obs in value["observations"]))
        build(value, BASE, self.dist)
        depot = json.loads((self.dist / "depot.json").read_text(encoding="utf-8"))
        self.assertEqual(depot["urls"][1]["url"], SOURCE_VOD)
        self.assertEqual(json.loads((self.dist / "box.json").read_text(encoding="utf-8"))["sites"], [])
        self.assertFalse(any(path.name == "sources" for path in self.dist.rglob("*")))
        self.assertFalse(any(path.suffix in {".jar", ".js", ".py"} for path in self.dist.rglob("*")))
        self.assertNotIn("https://registry.example/plugins/spider.jar", self.fetcher.calls)

    def test_automatic_reference_config_remains_diagnostic_without_playback_evidence(self):
        self.sources[0]["source_category"] = "automatic"
        value = self.run_round()
        self.assertEqual(value["sources"][0]["config_status"], "pass")
        self.assertFalse(value["sources"][0]["eligible"])
        self.assertIn("automatic_config_playback_unverified", {issue["code"] for issue in value["sources"][0]["issues"]})
        build(value, BASE, self.dist)
        self.assertEqual(len(json.loads((self.dist / "depot.json").read_text(encoding="utf-8"))["urls"]), 1)

    def test_aggregator_accepts_json_comments_and_records_category_on_sites(self):
        self.responses[SOURCE_VOD] = '// upstream comment\n{"sites":[{"key":"sample","type":1,"api":"./api.php",},],}'
        value = self.run_round()
        self.assertEqual(value["sources"][0]["config_status"], "pass")
        self.assertEqual(value["vod_sites"][0]["source_category"], "aggregator")
        self.assertEqual(value["vod_sites"][0]["source_origin"], "https://0.12yue.de5.net/")

    def test_duplicate_live_media_prefers_aggregator_even_with_different_channel_names(self):
        aggregator_url = "https://registry.example/aggregator.m3u"
        aggregator = copy.deepcopy(self.sources[1])
        aggregator.update(id="aggregator_live", url=aggregator_url, source_category="aggregator")
        self.sources.append(aggregator)
        self.responses[aggregator_url] = LIVE.replace('tvg-id="demo"', 'tvg-id="aggregate"').replace("演示频道 HD", "聚合频道")
        value = self.healthy()
        self.assertEqual(len(value["lines"]), 1)
        self.assertEqual(value["lines"][0]["source_category"], "aggregator")
        self.assertEqual(value["lines"][0]["source_ids"], ["aggregator_live", "live_adapted"])
        self.assertEqual(len(value["channels"]), 1)
        self.assertEqual(value["channels"][0]["name"], "聚合频道")

    def test_live_dedup_retains_distinct_signatures_and_required_headers(self):
        aggregator_url = "https://registry.example/aggregator.m3u"
        aggregator = copy.deepcopy(self.sources[1])
        aggregator.update(id="aggregator_live", url=aggregator_url, source_category="aggregator")
        self.sources.append(aggregator)
        signed = MEDIA + "?variant=alternate"
        self.responses[signed] = PLAYLIST
        for playlist in (LIVE.replace(MEDIA, signed), LIVE.replace(MEDIA, '#EXTVLCOPT:http-user-agent=OtherPlayer\n' + MEDIA)):
            with self.subTest(playlist=playlist):
                self.responses[aggregator_url] = playlist
                value = self.run_round()
                self.assertEqual(len(value["lines"]), 2)
                self.assertEqual({line["source_category"] for line in value["lines"]}, {"aggregator", "automatic"})

    def test_channel_allowlist_matches_exact_names_or_epg_ids_before_entry_limit(self):
        unrelated = "https://media.example/other.m3u8"
        named = "https://media.example/cctv1.m3u8"
        identified = "https://media.example/cctv13.m3u8"
        self.responses[SOURCE_LIVE] = (
            '#EXTM3U\n#EXTINF:-1 tvg-id="other",CCTV-10\n' + unrelated + '\n'
            '#EXTINF:-1 tvg-id="one",CCTV-1\n' + named + '\n'
            '#EXTINF:-1 tvg-id="CCTV13.cn",新闻频道\n' + identified + '\n'
        )
        for address in (unrelated, named, identified):
            self.responses[address] = PLAYLIST
        self.sources[1].update(include_channels=["CCTV-1", "CCTV13.cn"], limit_entries=2)
        value = self.run_round()
        self.assertEqual({line["url"] for line in value["lines"]}, {named, identified})
        self.assertEqual({channel["name"] for channel in value["channels"]}, {"CCTV-1", "新闻频道"})
        self.assertNotIn(unrelated, self.fetcher.calls)
        self.assertEqual(value["sources"][1]["stats"], {"channels": 2, "lines": 2})
        self.sources[1].pop("include_channels")
        value = self.run_round("2026-12-08T03:01:00Z")
        self.assertEqual({line["url"] for line in value["lines"]}, {unrelated, identified})

    def test_inconclusive_media_attempts_rotate_instead_of_starving_other_lines(self):
        other = "https://media.example/other.m3u8"
        self.responses[SOURCE_LIVE] = LIVE + '#EXTINF:-1 tvg-id="other",Another channel\n' + other + '\n'
        self.responses[other] = PLAYLIST
        self.policy["sampling"] = {"media_per_normal_run": 1}
        self.media_result = "unsupported"
        first = self.run_round()
        second = self.run_round("2026-12-08T03:01:00Z")
        def sampled(value):
            return {obs["target_id"] for obs in value["observations"] if obs["stage"] == "media" and obs["result"] == "unsupported"}
        self.assertEqual(len(sampled(first)), 1)
        self.assertEqual(len(sampled(second)), 1)
        self.assertFalse(sampled(first) & sampled(second))

    def test_registered_media_ports_reach_both_light_and_media_probes(self):
        self.sources[1]["media_allowed_ports"] = [80, 443, 8080]
        self.write_config()
        self.fetcher = FakeFetcher(self.responses)
        def media(*args, **kwargs):
            self.assertEqual(kwargs, {"allowed_ports": [80, 443, 8080]})
            return self.media(*args)
        from livevideo.probes import reachability
        with patch("livevideo.pipeline.utc_now", return_value=self.now), patch("livevideo.probes.utc_now", return_value=self.now), patch("livevideo.pipeline.media_probe", side_effect=media) as media_call, patch("livevideo.pipeline.reachability", wraps=reachability) as light_call:
            collect(self.config, self.state, self.candidate_dir, fetcher=self.fetcher, tools=("fake-ffprobe", "fake-ffmpeg"))
        self.assertEqual(light_call.call_args.kwargs, {"allowed_ports": [80, 443, 8080]})
        self.assertEqual(media_call.call_count, 1)

    def test_native_vod_requires_two_function_rounds_and_builds_without_plugins(self):
        api = self.add_native_vod()
        first = self.run_round()
        site = next(site for site in first["vod_sites"] if site["source_id"] == "native_demo")
        self.assertFalse(site["eligible"])
        second = self.run_round("2026-12-08T03:01:00Z")
        site = next(site for site in second["vod_sites"] if site["source_id"] == "native_demo")
        self.assertTrue(site["eligible"])
        self.assertEqual(site["health"]["verified_level"], "media")
        self.assertEqual(set(site["health"]["required_stages"]), {"config", "catalog", "search", "detail", "resolve", "media", "decode"})
        self.assertEqual({obs["stage"] for obs in second["observations"] if obs["target_id"] == site["site_id"]}, {"config", "catalog", "search", "detail", "resolve", "media", "decode"})
        build(second, BASE, self.dist)
        box = json.loads((self.dist / "box.json").read_text(encoding="utf-8"))
        self.assertEqual(len(box["sites"]), 1)
        self.assertEqual(box["sites"][0]["api"], api)
        self.assertEqual(box["sites"][0]["type"], 1)
        self.assertEqual(box["sites"][0]["filterable"], 1)
        self.assertNotIn("jar", box["sites"][0])
        self.assertNotIn("spider", box)
        self.assertNotIn("https://media.example/movie.m3u8", self.fetcher.calls)
        report = json.loads((self.dist / "health.json").read_text(encoding="utf-8"))
        limitations = "；".join(report["unverified_capabilities"])
        self.assertIn("其他影片与终端实播未验证", limitations)
        self.assertIn("JAR/脚本未执行", limitations)
        self.assertNotIn("点播仅检查配置，JAR/脚本和播放功能未验证", limitations)
        html = (self.dist / "index.html").read_text(encoding="utf-8")
        for stage_label in ("分类列表", "搜索", "详情", "播放地址解析"):
            self.assertIn(stage_label + ": 通过", html)
        self.responses[api_url(api, ac="list", wd="Sample")] = FetchError("http_403")
        third = self.run_round("2026-12-08T03:02:00Z")
        site = next(site for site in third["vod_sites"] if site["source_id"] == "native_demo")
        self.assertFalse(site["eligible"])
        self.assertEqual(site["health"]["stages"]["search"]["last_result"], "fail")
        self.assertEqual(site["health"]["stages"]["search"]["error_code"], "http_403")
        build(third, BASE, self.dist)
        self.assertEqual(json.loads((self.dist / "box.json").read_text(encoding="utf-8"))["sites"], [])

    def test_native_api_success_cannot_publish_when_media_or_decoder_fails(self):
        self.add_native_vod()
        self.media_result = "fail"
        self.run_round()
        failed = self.run_round("2026-12-08T03:01:00Z")
        site = next(item for item in failed["vod_sites"] if item["source_id"] == "native_demo")
        self.assertFalse(site["eligible"])
        self.assertEqual(site["health"]["stages"]["resolve"]["last_result"], "pass")
        self.assertEqual(site["health"]["stages"]["media"]["last_result"], "fail")
        self.media_result = "pass"
        self.run_round("2026-12-08T03:02:00Z")
        recovered = self.run_round("2026-12-08T03:03:00Z")
        self.assertTrue(next(item for item in recovered["vod_sites"] if item["source_id"] == "native_demo")["eligible"])
        self.sources[-1]["validation"]["media_sample"] = False
        disabled = self.run_round("2026-12-08T03:04:00Z")
        self.assertFalse(next(item for item in disabled["vod_sites"] if item["source_id"] == "native_demo")["eligible"])

    def test_native_search_403_blocks_initial_publication_and_needs_two_recovery_rounds(self):
        api = self.add_native_vod()
        search_url = api_url(api, ac="list", wd="Sample")
        success = self.responses[search_url]
        self.responses[search_url] = FetchError("http_403")
        for when in ("2026-12-08T03:00:00Z", "2026-12-08T03:01:00Z"):
            with self.subTest(when=when):
                value = self.run_round(when)
                source = next(source for source in value["sources"] if source["id"] == "native_demo")
                site = next(site for site in value["vod_sites"] if site["source_id"] == "native_demo")
                self.assertEqual(source["config_status"], "pass")
                self.assertFalse(site["eligible"])
                self.assertEqual(site["health"]["stages"]["search"]["error_code"], "http_403")
        build(value, BASE, self.dist)
        self.assertEqual(json.loads((self.dist / "box.json").read_text(encoding="utf-8"))["sites"], [])
        self.responses[search_url] = success
        for when, eligible in (("2026-12-08T03:02:00Z", False), ("2026-12-08T03:03:00Z", True)):
            with self.subTest(when=when):
                value = self.run_round(when)
                site = next(site for site in value["vod_sites"] if site["source_id"] == "native_demo")
                self.assertEqual(site["eligible"], eligible)

    def test_native_leaf_category_change_updates_revision_and_needs_two_rounds(self):
        api = self.add_native_vod()
        self.run_round()
        previous = self.run_round("2026-12-08T03:01:00Z")
        old_site = next(site for site in previous["vod_sites"] if site["source_id"] == "native_demo")
        self.assertTrue(old_site["eligible"])
        catalog = json.loads(self.responses[api])
        catalog["class"] = [
            {"type_id": 1, "type_pid": 0, "type_name": "电影片"},
            {"type_id": 2, "type_pid": 1, "type_name": "动作片"},
        ]
        self.responses[api] = json.dumps(catalog)
        changed = self.run_round("2026-12-08T03:02:00Z")
        site = next(site for site in changed["vod_sites"] if site["source_id"] == "native_demo")
        self.assertNotEqual(site["revision"], old_site["revision"])
        self.assertNotEqual(changed["sources"][-1]["revision"], previous["sources"][-1]["revision"])
        self.assertEqual(site["client_config"]["categories"], ["动作片"])
        self.assertFalse(site["eligible"])
        validated = self.run_round("2026-12-08T03:03:00Z")
        site = next(site for site in validated["vod_sites"] if site["source_id"] == "native_demo")
        self.assertTrue(site["eligible"])
        build(validated, BASE, self.dist)
        box = json.loads((self.dist / "box.json").read_text(encoding="utf-8"))
        self.assertEqual(box["sites"][0]["categories"], ["动作片"])

    def test_channel_allowlist_without_matches_fails_source_instead_of_exporting_others(self):
        self.sources[1]["include_channels"] = ["missing-channel"]
        value = self.run_round()
        self.assertEqual(value["sources"][1]["config_status"], "fail")
        self.assertEqual(value["sources"][1]["issues"], [{"code": "invalid_config"}])
        self.assertEqual(value["lines"], [])
        self.assertNotIn(MEDIA, self.fetcher.calls)

    def test_missing_decoder_cannot_lower_required_stages_after_two_rounds(self):
        self.run_round(tools=("fake-ffprobe", None))
        value = self.run_round("2026-12-08T03:01:00Z", tools=("fake-ffprobe", None))
        line = value["lines"][0]
        self.assertFalse(line["eligible"])
        self.assertIn("decode", line["health"]["required_stages"])
        self.assertEqual(line["health"]["stages"]["decode"]["latest_attempt"]["result"], "unsupported")
        self.assertEqual(line["health"]["verified_level"], "media")

    def test_reference_live_is_diagnostic_and_is_not_exported(self):
        self.sources[1].update(publication="reference", redistribution="reference_only")
        value = self.run_round()
        self.assertEqual(value["sources"][1]["config_status"], "pass")
        self.assertEqual(value["lines"], [])
        build(value, BASE, self.dist)
        self.assertEqual((self.dist / "live.m3u").read_text(encoding="utf-8"), "#EXTM3U\n")

    def test_disabled_source_removes_old_live_even_when_drop_is_total(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        self.sources[1]["enabled"] = False
        value = self.run_round("2026-12-08T03:02:00Z")
        self.assertNotIn(SOURCE_LIVE, self.fetcher.calls)
        self.assertEqual(value["lines"], [])
        self.assertEqual(value["sources"][1]["health"]["status"], "disabled")
        build(value, BASE, self.dist)
        self.assertNotIn(MEDIA, (self.dist / "live.m3u").read_text(encoding="utf-8"))

    def test_removed_source_and_withdrawn_line_are_mandatory_deletions(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        self.responses[SOURCE_LIVE] = LIVE.replace(MEDIA, "https://media.example/replacement.m3u8")
        self.responses["https://media.example/replacement.m3u8"] = PLAYLIST
        replacement = self.run_round("2026-12-08T03:02:00Z")
        self.assertNotEqual(replacement["lines"][0]["line_id"], previous["lines"][0]["line_id"])
        self.assertFalse(replacement["lines"][0]["eligible"])
        build(replacement, BASE, self.dist)
        self.assertNotIn(MEDIA, (self.dist / "live.m3u").read_text(encoding="utf-8"))
        self.sources = self.sources[:1]
        deleted = self.run_round("2026-12-08T03:03:00Z")
        self.assertEqual(deleted["lines"], [])
        build(deleted, BASE, self.dist)

    def test_removed_source_total_drop_is_mandatory(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        self.sources = self.sources[:1]
        value = self.run_round("2026-12-08T03:02:00Z")
        self.assertEqual(value["lines"], [])
        build(value, BASE, self.dist)
        self.assertNotIn(MEDIA, (self.dist / "live.m3u").read_text(encoding="utf-8"))

    def test_url_change_cannot_inherit_previous_source_cache(self):
        self.healthy()
        changed = "https://registry.example/changed.m3u"
        self.sources[1]["url"] = changed
        self.responses[changed] = FetchError("network_timeout")
        value = self.run_round("2026-12-08T03:02:00Z")
        source = value["sources"][1]
        self.assertFalse(source["eligible"])
        self.assertEqual(source["config_status"], "fail")
        self.assertNotIn("last_success_at", source)
        self.assertEqual(value["lines"], [])
        cache = json.loads((self.state / "sources.json").read_text(encoding="utf-8"))
        self.assertNotIn("live_adapted", cache)

    def test_temporary_source_failure_keeps_validated_cache_until_expiry(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        self.responses[SOURCE_LIVE] = FetchError("network_timeout")
        value = self.run_round("2026-12-08T03:02:00Z")
        source = value["sources"][1]
        self.assertTrue(source["using_snapshot"])
        self.assertTrue(source["eligible"])
        self.assertEqual(source["revision"], previous["sources"][1]["revision"])
        self.assertTrue(value["lines"][0]["eligible"])
        self.assertEqual(source["last_success_at"], "2026-12-08T03:01:00Z")
        build(value, BASE, self.dist)
        expired = self.run_round("2026-12-09T03:02:00Z")
        self.assertFalse(expired["sources"][1]["eligible"])
        self.assertEqual(expired["lines"], [])
        build(expired, BASE, self.dist)
        self.assertEqual(json.loads((self.dist / "box.json").read_text(encoding="utf-8"))["lives"], [])

    def test_malformed_new_config_fallback_reports_cached_content_revision(self):
        previous = self.healthy()
        self.responses[SOURCE_LIVE] = "not a valid live list"
        value = self.run_round("2026-12-08T03:02:00Z")
        source = value["sources"][1]
        self.assertTrue(source["using_snapshot"])
        self.assertTrue(source["eligible"])
        self.assertEqual(source["revision"], previous["sources"][1]["revision"])
        self.assertEqual(value["lines"][0]["revision"], previous["lines"][0]["revision"])
        self.assertEqual(source["health"]["status"], "degraded")
        failed = next(obs for obs in value["observations"] if obs["target_id"] == "live_adapted" and obs["stage"] == "config")
        self.assertEqual(failed["target_revision"], "sha256:" + hashlib.sha256(b"not a valid live list").hexdigest())

    def test_aggregator_reference_requires_current_config_parse_after_fetch_failure(self):
        self.sources = self.sources[:1]
        self.run_round()
        self.run_round("2026-12-08T03:01:00Z")
        self.responses[SOURCE_VOD] = FetchError("network_timeout")
        value = self.run_round("2026-12-08T03:02:00Z")
        source = value["sources"][0]
        self.assertFalse(source["eligible"])
        self.assertFalse(source["using_snapshot"])
        build(value, BASE, self.dist)
        self.assertEqual(len(json.loads((self.dist / "depot.json").read_text(encoding="utf-8"))["urls"]), 1)
        expired = self.run_round("2026-12-08T09:02:00Z")
        self.assertFalse(expired["sources"][0]["eligible"])
        build(expired, BASE, self.dist)
        self.assertEqual(len(json.loads((self.dist / "depot.json").read_text(encoding="utf-8"))["urls"]), 1)

    def test_nonmandatory_drop_gate_preserves_previous_artifacts(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        before = self.files()
        self.media_result = "fail"
        candidate = self.run_round("2026-12-08T03:02:00Z")
        self.assertFalse(candidate["lines"][0]["eligible"])
        self.assertEqual(candidate["lines"][0]["health"]["freshness"], "fresh")
        with self.assertRaises(PublicationRejected):
            build(candidate, BASE, self.dist)
        self.assertEqual(self.files(), before)
        self.assertTrue(verify_release(self.dist)["valid"])
        self.assertEqual(json.loads((self.candidate_dir / "candidate.json").read_text(encoding="utf-8"))["summary"]["media_pass"], 0)

    def test_build_failure_cleans_partial_stage_and_preserves_previous_directory(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        before = self.files()
        candidate = self.run_round("2026-12-08T03:02:00Z")
        def broken_builder(value, base_url, out, history_dir=None):
            out.mkdir()
            (out / "partial.json").write_text("{", encoding="utf-8")
            raise ValueError("simulated generation failure")
        with patch("livevideo.pipeline.build_release", side_effect=broken_builder):
            with self.assertRaisesRegex(ValueError, "simulated"):
                build(candidate, BASE, self.dist)
        self.assertEqual(self.files(), before)
        self.assertTrue(verify_release(self.dist)["valid"])
        self.assertFalse(list(self.work.glob(".dist-build-*")))
        self.assertFalse(list(self.work.glob(".dist-previous-*")))

    def test_expired_media_evidence_is_removed_even_when_budget_skips_new_sample(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        self.sources[1]["validation"]["media_sample"] = False
        expired = self.run_round("2026-12-10T03:02:00Z")
        self.assertFalse(expired["lines"][0]["eligible"])
        self.assertEqual(expired["lines"][0]["health"]["freshness"], "stale")
        build(expired, BASE, self.dist)
        self.assertNotIn(MEDIA, (self.dist / "live.m3u").read_text(encoding="utf-8"))

    def test_failed_swap_and_failed_restore_keep_recoverable_backup(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        before = self.files()
        candidate = self.run_round("2026-12-08T03:02:00Z")
        rename = Path.rename
        def failing_rename(path, target):
            if path.name.startswith(".dist-build-"):
                raise OSError("simulated swap failure")
            if path.name.startswith(".dist-previous-"):
                raise OSError("simulated rollback failure")
            return rename(path, target)
        with patch.object(Path, "rename", failing_rename):
            with self.assertRaises(OSError):
                build(candidate, BASE, self.dist)
        backups = list(self.work.glob(".dist-previous-*"))
        self.assertEqual(len(backups), 1, "恢复失败时不得删除唯一旧产物")
        preserved = {path.relative_to(backups[0]).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in backups[0].rglob("*") if path.is_file()}
        self.assertEqual(preserved, before)
        self.assertTrue(verify_release(backups[0])["valid"])

    def test_delayed_build_rejects_expired_candidate_and_preserves_previous(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        before = self.files()
        candidate = self.run_round("2026-12-08T03:02:00Z")
        with patch("livevideo.pipeline.utc_now", return_value="2026-12-08T09:03:00Z"):
            with self.assertRaises(ValueError):
                pipeline_build(candidate, BASE, self.dist)
        self.assertEqual(self.files(), before)
        self.assertTrue(verify_release(self.dist)["valid"])

    def test_build_checks_source_stage_address_and_future_time_at_publication(self):
        previous = self.healthy()
        build(previous, BASE, self.dist)
        before = self.files()
        candidate = self.run_round("2026-12-08T03:02:00Z")
        cases = [
            ("source", lambda value: value["sources"][1].update(expires_at=value["generated_at"]), "来源"),
            ("stage", lambda value: value["lines"][0]["health"]["stages"]["decode"].update(expires_at=value["generated_at"]), "证据"),
            ("missing_stage", lambda value: value["lines"][0]["health"]["stages"].pop("decode"), "证据"),
            ("address", lambda value: value["lines"][0].update(known_expires_at=value["generated_at"]), "地址"),
        ]
        for name, mutate, message in cases:
            with self.subTest(case=name):
                value = copy.deepcopy(candidate)
                mutate(value)
                with self.assertRaisesRegex(PublicationRejected, message):
                    build(value, BASE, self.dist)
                self.assertEqual(self.files(), before)
        with patch("livevideo.pipeline.utc_now", return_value="2026-12-08T02:00:00Z"):
            with self.assertRaisesRegex(PublicationRejected, "时间异常"):
                pipeline_build(candidate, BASE, self.dist)
        self.assertEqual(self.files(), before)

    def test_older_candidate_cannot_replace_newer_current_release(self):
        older = self.healthy()
        build(older, BASE, self.dist)
        newer = self.run_round("2026-12-08T03:02:00Z")
        build(newer, BASE, self.dist)
        before = self.files()
        with patch("livevideo.pipeline.utc_now", return_value="2026-12-08T03:03:00Z"):
            with self.assertRaisesRegex(PublicationRejected, "旧候选"):
                pipeline_build(older, BASE, self.dist)
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
