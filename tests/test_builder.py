"""订阅导出、公开报告以及磁盘产物完整性契约。"""

import copy
import hashlib
import json
import shutil
import unittest
import uuid
from pathlib import Path

from livevideo.builder import build_release, verify_release
from livevideo.report import make_health_report, public_health


BASE = "https://publish.example/project/"
NOW = "2026-12-08T03:00:00Z"


def candidate(release_id="r1", generated_at=NOW):
    health = {
        "status": "unknown", "freshness": "fresh", "verified_level": "media",
        "expires_at": "2026-12-08T05:00:00Z",
        "stages": {"media": {"last_result": "pass", "last_checked_at": NOW, "expires_at": "2026-12-08T05:00:00Z"}},
    }
    return {
        "schema_version": 1, "release_id": release_id, "generated_at": generated_at,
        "network_profile": "cn-home",
        "sources": [
            {"id": "vod_demo", "name": "点播参考", "kind": "vod_config", "url": "https://vod.example/config.json?token=config-private", "enabled": True, "eligible": True, "publication": "reference", "source_category": "aggregator", "revision": "s1", "config_status": "pass", "health": health},
            {"id": "live_demo", "name": "直播参考", "kind": "live_m3u", "url": "https://upstream.example/channels.m3u", "enabled": True, "eligible": True, "publication": "adapted", "revision": "s2", "config_status": "pass", "health": health},
        ],
        "vod_sites": [{"site_id": "vod_demo_one", "source_id": "vod_demo", "name": "站点一", "eligible": True, "merge_mode": "unified", "client_config": {"key": "vod_demo_one", "name": "站点一", "type": 1, "api": "https://vod.example/api.php"}, "health": {"verified_level": "config", "status": "unknown"}}],
        "channels": [{"channel_id": "demo_hd", "name": "演示频道 HD", "group": "公开频道", "region": "CN", "edition": "HD", "epg_id": "demo", "logo": "https://logos.example/demo.png"}],
        "lines": [
            {"line_id": "line_a", "channel_id": "demo_hd", "source_ids": ["live_demo"], "url": "https://media.example/a.m3u8?token=playback-private", "headers": {}, "protocol": "hls", "priority": 90, "enabled": True, "eligible": True, "health": health},
            {"line_id": "line_b", "channel_id": "demo_hd", "source_ids": ["live_demo"], "url": "https://media.example/b.m3u8", "headers": {}, "protocol": "hls", "priority": 70, "enabled": True, "eligible": True, "health": health},
        ],
        "observations": [{"run_id": release_id, "target_id": "line_a", "target_revision": "l1", "probe_id": "local", "network_profile": "cn-home", "stage": "media", "result": "pass", "checked_at": NOW, "url": "https://media.example/a.m3u8?token=observation-private", "headers": {"Authorization": "Bearer internal-private"}, "response_body": "body-private", "evidence": {"video_streams": 1, "decoder_checked": False, "url": "evidence-private"}}],
        "summary": {"sources_total": 2, "sources_valid": 2, "channels_total": 1, "lines_total": 2, "lines_eligible": 2, "media_checked": 2, "media_pass": 2, "skipped": 1},
        "policy": {"publication": {"max_lines_per_channel": 3, "keep_release_days": 7, "max_kept_releases": 3}},
        "unverified_capabilities": ["未执行电视终端实播"],
    }


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(__file__).resolve().parents[1] / ".work" / "test-temp" / ("builder-" + uuid.uuid4().hex)
        self.work.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.work)
        self.out = self.work / "dist"

    def test_automatic_reference_config_is_excluded_even_if_marked_eligible(self):
        value = candidate()
        value["sources"][0]["source_category"] = "automatic"
        build_release(value, BASE, self.out)
        self.assertEqual(len(self.read_json("depot.json")["urls"]), 1)
        self.assertEqual(self.read_json("box.json")["sites"], [])

    def test_report_projects_and_displays_two_source_categories(self):
        value = candidate()
        value["sources"][0]["source_origin"] = "https://0.12yue.de5.net/"
        report = make_health_report(value)
        self.assertEqual([source["source_category"] for source in report["sources"]], ["aggregator", "automatic"])
        self.assertEqual(report["sources"][0]["source_origin"], "https://0.12yue.de5.net/")
        self.assertEqual(report["vod_sites"][0]["source_category"], "aggregator")
        self.assertEqual(report["lines"][0]["source_category"], "automatic")
        build_release(value, BASE, self.out)
        html = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn("聚合站", html)
        self.assertIn("自动获取", html)
        self.assertIn("https://0.12yue.de5.net/", html)

    def test_aggregator_reference_with_failed_current_parse_is_excluded(self):
        value = candidate()
        value["sources"][0].update(source_category="aggregator", config_status="fail")
        build_release(value, BASE, self.out)
        self.assertEqual(len(self.read_json("depot.json")["urls"]), 1)
        self.assertEqual(self.read_json("box.json")["sites"], [])

    def test_duplicate_direct_api_prefers_aggregator_and_marks_duplicate_unexported(self):
        value = candidate()
        duplicate_source = copy.deepcopy(value["sources"][0])
        duplicate_source.update(id="auto_native", source_category="automatic", kind="vod_native", publication="adapted", url="https://vod.example/api.php")
        duplicate_site = copy.deepcopy(value["vod_sites"][0])
        duplicate_site.update(site_id="auto_site", source_id="auto_native")
        duplicate_site["client_config"]["key"] = "auto_site"
        value["sources"].insert(0, duplicate_source)
        value["vod_sites"].insert(0, duplicate_site)
        build_release(value, BASE, self.out)
        self.assertEqual([site["key"] for site in self.read_json("box.json")["sites"]], ["vod_demo_one"])
        report = self.read_json("health.json")
        self.assertFalse(next(site for site in report["vod_sites"] if site["site_id"] == "auto_site")["eligible"])
        self.assertIn("duplicate_site_prefer_aggregator", {issue["code"] for issue in report["export_issues"]})

    def read_json(self, name):
        return json.loads((self.out / name).read_text(encoding="utf-8"))

    def rewrite_version_file(self, name, data):
        """重算摘要模拟语义有错但校验和自洽的输入。"""
        version = self.out / "releases" / "r1"
        (version / name).write_bytes(data)
        if (self.out / name).exists():
            (self.out / name).write_bytes(data)
        manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
        entry = next((item for item in manifest["files"] if item["path"] == name), None)
        if entry is None:
            entry = {"path": name}
            manifest["files"].append(entry)
        entry.update({"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        encoded = json.dumps(manifest).encode("utf-8")
        (version / "manifest.json").write_bytes(encoded)
        current = self.read_json("current.json")
        current["manifest_sha256"] = hashlib.sha256(encoded).hexdigest()
        (self.out / "current.json").write_text(json.dumps(current), encoding="utf-8")

    def test_client_entries_and_subpath_pin_one_release(self):
        result = build_release(candidate(), BASE, self.out)
        self.assertTrue(result["verification"]["valid"])
        self.assertEqual(self.read_json("depot.json")["urls"][0]["url"], BASE + "releases/r1/box.json")
        self.assertEqual(self.read_json("box.json")["lives"][0]["url"], BASE + "releases/r1/live.m3u")
        self.assertEqual(self.read_json("box.json")["sites"][0]["key"], "vod_demo_one")
        self.assertEqual(self.read_json("depot.json")["urls"][1]["url"], candidate()["sources"][0]["url"])
        self.assertEqual(self.read_json("current.json")["manifest"], BASE + "releases/r1/manifest.json")
        m3u = (self.out / "live.m3u").read_text(encoding="utf-8")
        self.assertEqual(m3u.count("#EXTINF:"), 2)
        self.assertEqual((self.out / "live-primary.m3u").read_text(encoding="utf-8").count("#EXTINF:"), 1)
        txt = (self.out / "live.txt").read_text(encoding="utf-8")
        self.assertIn("公开频道,#genre#", txt)
        self.assertIn("#https://media.example/b.m3u8", txt)

    def test_snapshot_is_independent_and_complete(self):
        value = candidate()
        config = {"spider": "https://vod.example/spider.jar", "sites": [], "parses": [{"name": "公开解析", "url": "https://vod.example/parse?url="}], "wallpaper": "https://vod.example/wall.png"}
        value["sources"][0].update(publication="snapshot", independent_config=config)
        build_release(value, BASE, self.out)
        self.assertEqual(self.read_json("releases/r1/sources/vod_demo.json"), config)
        self.assertEqual(self.read_json("depot.json")["urls"][1]["url"], BASE + "releases/r1/sources/vod_demo.json")

    def test_supported_headers_are_preserved_and_txt_is_omitted(self):
        value = candidate()
        value["lines"][0]["headers"] = {"User-Agent": "TVClient/1", "Referer": "https://media.example/"}
        build_release(value, BASE, self.out)
        m3u = (self.out / "live.m3u").read_text(encoding="utf-8")
        self.assertIn("#EXTVLCOPT:http-user-agent=TVClient/1", m3u)
        self.assertIn("#EXTVLCOPT:http-referrer=https://media.example/", m3u)
        self.assertNotIn("a.m3u8", (self.out / "live.txt").read_text(encoding="utf-8"))
        self.assertIn({"target_id": "line_a", "format": "txt", "code": "headers_not_representable"}, self.read_json("health.json")["export_issues"])

    def test_unsupported_and_private_headers_never_silently_disappear(self):
        value = candidate()
        value["lines"][0]["headers"] = {"X-Custom": "required"}
        value["lines"][1]["headers"] = {"Authorization": "Bearer never-public"}
        build_release(value, BASE, self.out)
        self.assertEqual((self.out / "live.m3u").read_text(encoding="utf-8"), "#EXTM3U\n")
        self.assertEqual(self.read_json("box.json")["lives"], [])
        report = self.read_json("health.json")
        self.assertEqual(report["summary"]["lines_eligible"], 0)
        self.assertTrue(all(not line["eligible"] for line in report["lines"]))
        self.assertIn("private_headers_excluded", {issue["code"] for issue in report["export_issues"]})

    def test_disabled_and_expired_entries_produce_maintenance_box(self):
        value = candidate()
        value["sources"][0]["enabled"] = False
        value["sources"][1]["expires_at"] = "2026-12-08T02:59:59Z"
        build_release(value, BASE, self.out)
        self.assertEqual(self.read_json("box.json"), {"sites": [], "lives": []})
        depot = self.read_json("depot.json")["urls"]
        self.assertEqual(len(depot), 1)
        self.assertIn("维护中", depot[0]["name"])
        self.assertFalse((self.out / "vod.json").exists())

    def test_expired_and_disabled_lines_are_excluded(self):
        value = candidate()
        value["lines"][0]["known_expires_at"] = NOW
        value["lines"][1]["enabled"] = False
        build_release(value, BASE, self.out)
        self.assertEqual((self.out / "live.m3u").read_text(encoding="utf-8"), "#EXTM3U\n")
        self.assertIn("expired_target", {issue["code"] for issue in self.read_json("health.json")["export_issues"]})

    def test_live_only_keeps_own_box_as_depot_default(self):
        value = candidate()
        value["sources"] = value["sources"][1:]
        value["vod_sites"] = []
        build_release(value, BASE, self.out)
        self.assertEqual(len(self.read_json("depot.json")["urls"]), 1)
        self.assertTrue(self.read_json("box.json")["lives"])

    def test_report_is_escaped_complete_and_does_not_publish_credentials(self):
        value = candidate()
        attack = '<img src=x onerror=alert(1)>'
        value["sources"][0]["name"] = attack
        value["channels"][0]["name"] = attack
        value["unverified_capabilities"] = ['</li><script>alert(2)</script>']
        value["sources"][0]["issues"] = [{"code": "fetch_error", "message": "error-private"}]
        build_release(value, BASE, self.out)
        html = (self.out / "index.html").read_text(encoding="utf-8")
        report_text = (self.out / "health.json").read_text(encoding="utf-8")
        self.assertTrue(html.endswith("</body></html>"))
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
        self.assertNotIn(attack, html)
        self.assertNotIn("<script>alert(2)</script>", html)
        self.assertIn("点播站点", html)
        self.assertIn("data-expiry=", html)
        for secret in ("config-private", "playback-private", "observation-private", "internal-private", "body-private", "evidence-private", "error-private", "https://media.example/a.m3u8"):
            self.assertNotIn(secret, report_text)
            self.assertNotIn(secret, html)
        report = json.loads(report_text)
        self.assertIsNone(report["last_published_at"])
        self.assertEqual(report["build_mode"], "local_artifacts")
        self.assertEqual(report["observations"][0]["evidence"], {"video_streams": 1, "decoder_checked": False})

    def test_duplicate_site_key_unknown_channel_and_secret_config_rejected(self):
        for mutation in (
            lambda data: data["vod_sites"].append(copy.deepcopy(data["vod_sites"][0])),
            lambda data: data["lines"][0].update(channel_id="missing"),
            lambda data: data["vod_sites"][0]["client_config"].update(headers={"Cookie": "private"}),
        ):
            with self.subTest(mutation=mutation):
                value = candidate()
                mutation(value)
                with self.assertRaises(ValueError):
                    build_release(value, BASE, self.out)

    def test_same_id_is_immutable_in_existing_or_history_directory(self):
        value = candidate()
        build_release(value, BASE, self.out)
        build_release(value, BASE, self.out)
        value["channels"][0]["name"] = "changed"
        with self.assertRaisesRegex(ValueError, "不可变"):
            build_release(value, BASE, self.out)
        with self.assertRaisesRegex(ValueError, "不可变"):
            build_release(value, BASE, self.work / "new", history_dir=self.out)

    def test_history_retains_rollback_and_removes_stale_optional_root(self):
        build_release(candidate(), BASE, self.out)
        next_out = self.work / "next"
        value = candidate("r2", "2026-12-08T04:00:00Z")
        value["vod_sites"] = []
        result = build_release(value, BASE, next_out, history_dir=self.out)
        self.assertEqual(result["verification"]["retained_releases"], 2)
        self.assertTrue((next_out / "releases/r1/vod.json").is_file())
        self.assertFalse((next_out / "vod.json").exists())
        self.assertEqual(json.loads((next_out / "box.json").read_text(encoding="utf-8"))["lives"][0]["url"], BASE + "releases/r2/live.m3u")

    def test_root_version_and_manifest_tampering_fail(self):
        for target in ("box.json", "releases/r1/live.m3u", "releases/r1/manifest.json"):
            with self.subTest(target=target):
                build_release(candidate(), BASE, self.out)
                path = self.out / target
                original = path.read_bytes()
                path.write_bytes(original + b" " )
                with self.assertRaises(ValueError):
                    verify_release(self.out)
                path.write_bytes(original)

    def test_well_hashed_but_invalid_live_reference_and_m3u_fail(self):
        build_release(candidate(), BASE, self.out)
        box = self.read_json("box.json")
        box["lives"][0]["url"] = "https://other.example/live.m3u"
        self.rewrite_version_file("box.json", json.dumps(box).encode("utf-8"))
        with self.assertRaisesRegex(ValueError, "同一不可变版本"):
            verify_release(self.out)
        box["lives"][0]["url"] = BASE + "releases/r1/live.m3u"
        self.rewrite_version_file("box.json", json.dumps(box).encode("utf-8"))
        self.rewrite_version_file("live.m3u", b"")
        with self.assertRaisesRegex(ValueError, "M3U"):
            verify_release(self.out)

    def test_unlisted_and_listed_executables_are_rejected(self):
        build_release(candidate(), BASE, self.out)
        (self.out / "unexpected.exe").write_bytes(b"unused")
        with self.assertRaisesRegex(ValueError, "未登记文件"):
            verify_release(self.out)
        (self.out / "unexpected.exe").unlink()
        self.rewrite_version_file("unexpected.exe", b"unused")
        with self.assertRaisesRegex(ValueError, "未允许"):
            verify_release(self.out)

    def test_manifest_path_escape_and_deployment_prefix_escape_rejected(self):
        for base in ("https://example.com/repo/../", "https://example.com/repo/?key=x", "https://user:secret@example.com/"):
            with self.subTest(base=base), self.assertRaises(ValueError):
                build_release(candidate(), base, self.out)
        value = candidate()
        value["vod_sites"][0]["client_config"]["api"] = "https://publish.example/outside/api"
        with self.assertRaisesRegex(ValueError, "base_url 之外"):
            build_release(value, BASE, self.out)

    def test_line_cap_and_budget_are_enforced(self):
        value = candidate()
        value["policy"]["publication"]["max_lines_per_channel"] = 1
        build_release(value, BASE, self.out)
        self.assertEqual((self.out / "live.m3u").read_text(encoding="utf-8").count("#EXTINF:"), 1)
        value["release_id"] = "r2"
        value["policy"]["publication"]["max_site_file_bytes"] = 10
        with self.assertRaisesRegex(ValueError, "预算"):
            build_release(value, BASE, self.out)

    def test_report_expiry_is_derived_from_required_stage_evidence(self):
        summary = {"status": "unknown", "freshness": "fresh", "verified_level": "media", "required_stages": ["media", "config"], "stages": {
            "media": {"last_result": "pass", "expires_at": "2026-12-08T04:00:00Z"},
            "config": {"last_result": "pass", "expires_at": "2026-12-08T06:00:00Z"},
            "terminal": {"last_result": "unsupported", "expires_at": "2026-12-08T03:00:00Z"},
        }}
        public = public_health(summary)
        self.assertEqual(public["expires_at"], "2026-12-08T04:00:00Z")
        self.assertEqual(public["verified_level"], "media")

    def test_report_preserves_safe_media_scope_flags_and_limits_liveness_enum(self):
        value = candidate()
        value["observations"][0]["evidence"] = {"playlist_live": True, "encrypted": False, "sample_truncated": True, "liveness": "not_checked", "url": "https://media.example/private"}
        evidence = make_health_report(value)["observations"][0]["evidence"]
        self.assertEqual(evidence, {"playlist_live": True, "encrypted": False, "sample_truncated": True, "liveness": "not_checked"})
        for invalid in ("https://secret.example/path", {"url": "secret"}):
            value["observations"][0]["evidence"]["liveness"] = invalid
            self.assertNotIn("liveness", make_health_report(value)["observations"][0]["evidence"])

    def test_report_shows_latest_skipped_attempt_without_overwriting_fresh_evidence(self):
        value = candidate()
        health = {"status": "unknown", "freshness": "fresh", "verified_level": "media", "stages": {
            "media": {"last_result": "pass", "last_checked_at": "2026-12-08T02:00:00Z", "expires_at": "2026-12-08T05:00:00Z", "latest_attempt": {"run_id": "r1", "checked_at": NOW, "result": "skipped", "error_code": "skipped_budget", "duration_ms": 3, "bytes_read": 0, "url": "https://secret.example/private", "response_body": "attempt-private"}},
            "decode": {"latest_attempt": {"run_id": "r1", "checked_at": NOW, "result": "unsupported", "error_code": "network_unsupported"}},
        }}
        value["sources"][0]["health"] = health
        value["sources"][0]["stats"] = {"sites": 4, "channels": 13, "lines": 13}
        build_release(value, BASE, self.out)
        public = self.read_json("health.json")["sources"][0]["health"]["stages"]
        self.assertEqual(public["media"]["last_result"], "pass")
        self.assertEqual(public["media"]["latest_attempt"]["result"], "skipped")
        self.assertNotIn("url", public["media"]["latest_attempt"])
        self.assertNotIn("response_body", public["media"]["latest_attempt"])
        html = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn("本轮尝试: 未执行", html)
        self.assertIn("本轮尝试: 环境不支持", html)
        self.assertIn("短时解码: 尚无有效证据", html)
        self.assertIn("skipped_budget", html)
        self.assertIn("network_unsupported", html)
        self.assertIn("频道 13 · 线路 13", html)
        self.assertNotIn("attempt-private", html)


if __name__ == "__main__":
    unittest.main()
