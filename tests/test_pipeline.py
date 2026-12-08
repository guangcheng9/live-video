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
        with patch("livevideo.pipeline.utc_now", return_value=self.now), patch("livevideo.probes.utc_now", return_value=self.now), patch("livevideo.pipeline.media_probe", side_effect=self.media):
            return collect(self.config, self.state, self.candidate_dir, fetcher=self.fetcher, tools=tools)

    def healthy(self):
        first = self.run_round()
        self.assertFalse(first["lines"][0]["eligible"])
        second = self.run_round("2026-12-08T03:01:00Z")
        self.assertTrue(second["lines"][0]["eligible"])
        return second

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

    def test_reference_fallback_never_claims_recoverable_snapshot(self):
        self.sources = self.sources[:1]
        self.run_round()
        self.run_round("2026-12-08T03:01:00Z")
        self.responses[SOURCE_VOD] = FetchError("network_timeout")
        value = self.run_round("2026-12-08T03:02:00Z")
        source = value["sources"][0]
        self.assertTrue(source["eligible"])
        self.assertFalse(source["using_snapshot"])
        build(value, BASE, self.dist)
        self.assertEqual(json.loads((self.dist / "depot.json").read_text(encoding="utf-8"))["urls"][1]["url"], SOURCE_VOD)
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
