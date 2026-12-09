"""公网发布复核必须匹配本轮产物，不能仅凭 HTTP 200 判定通过。"""
import io
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit
import uuid

from livevideo.builder import build_release
from scripts.cloud import pages_base_url, require_usable, verify_public


class CloudCliTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(__file__).resolve().parents[1] / ".work" / "test-temp" / ("cloud-cli-" + uuid.uuid4().hex)
        self.work.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.work)
        self.base = "https://owner.github.io/livevideo/"
        candidate = {"schema_version": 1, "release_id": "cloud1", "generated_at": "2026-12-08T03:00:00Z",
                     "network_profile": "cloud-public", "sources": [], "vod_sites": [], "channels": [],
                     "lines": [], "observations": [], "summary": {}, "policy": {}}
        build_release(candidate, self.base, self.work / "dist")

    def response(self, request, timeout):
        relative = unquote(urlsplit(request.full_url).path).removeprefix("/livevideo/")
        return io.BytesIO((self.work / "dist" / relative).read_bytes())

    def test_pages_project_path_and_custom_domain(self):
        self.assertEqual(pages_base_url("Owner/livevideo"), self.base)
        self.assertEqual(pages_base_url("Owner/owner.github.io"), "https://owner.github.io/")
        self.assertEqual(pages_base_url("Owner/repo", "https://tv.example/sub"), "https://tv.example/sub/")
        for invalid in ("http://tv.example/", "https://tv.example/../sub", "https://tv.example/?x=y", "https://tv.example/\nx=1"):
            with self.assertRaises(ValueError):
                pages_base_url("Owner/repo", invalid)

    def test_usable_gate_counts_native_sites_and_distinct_live_channels(self):
        candidate = {
            "sources": [{"id": "native", "kind": "vod_native", "publication": "adapted"},
                        {"id": "live", "kind": "live_m3u", "publication": "adapted"}],
            "vod_sites": [{"source_id": "native", "eligible": True},
                          {"source_id": "native", "eligible": False}],
            "lines": [{"channel_id": "one", "source_ids": ["live"], "eligible": True},
                      {"channel_id": "one", "source_ids": ["live"], "eligible": True},
                      {"channel_id": "two", "source_ids": ["live"], "eligible": False}],
        }
        self.assertEqual(require_usable(candidate), {"usable_sites": 1, "usable_channels": 1})

    def test_usable_gate_rejects_empty_enabled_native_or_live_sources(self):
        for kind in ("vod_native", "live_m3u", "live_txt"):
            for entries in ({}, {"vod_sites": [{"source_id": "active", "eligible": False}],
                                 "lines": [{"channel_id": "one", "source_ids": ["active"], "eligible": False}]}):
                candidate = {"sources": [{"id": "active", "kind": kind, "publication": "adapted", "enabled": True}], **entries}
                with self.subTest(kind=kind, entries=entries), self.assertRaisesRegex(ValueError, "没有合格条目"):
                    require_usable(candidate)

    def test_usable_gate_checks_each_enabled_service_and_ignores_foreign_entries(self):
        sources = [{"id": "native", "kind": "vod_native", "publication": "adapted"},
                   {"id": "live", "kind": "live_m3u", "publication": "adapted"}]
        variants = [
            {"vod_sites": [{"source_id": "native", "eligible": True}], "lines": []},
            {"vod_sites": [], "lines": [{"channel_id": "one", "source_ids": ["live"], "eligible": True}]},
            {"vod_sites": [{"source_id": "other", "eligible": True}],
             "lines": [{"channel_id": "one", "source_ids": ["other"], "eligible": True}]},
        ]
        for entries in variants:
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                require_usable({"sources": sources, **entries})

    def test_usable_gate_allows_deliberately_disabled_sources_and_reference_only_configs(self):
        candidate = {"sources": [
            {"id": "native", "kind": "vod_native", "publication": "adapted", "enabled": False},
            {"id": "live", "kind": "live_m3u", "publication": "adapted", "enabled": False},
            {"id": "reference", "kind": "vod_config", "publication": "reference", "enabled": True},
        ], "vod_sites": [], "lines": []}
        self.assertEqual(require_usable(candidate), {"usable_sites": 0, "usable_channels": 0})
        self.assertEqual(require_usable({"sources": candidate["sources"][2:]}), {"usable_sites": 0, "usable_channels": 0})

    def test_public_verification_requires_exact_files_and_never_claims_terminal(self):
        with patch("scripts.cloud.urlopen", side_effect=self.response) as opened:
            result = verify_public(self.work / "dist", self.base)
        self.assertEqual(result["release_id"], "cloud1")
        self.assertFalse(result["terminal_verified"])
        self.assertEqual(result["public_files_verified"], opened.call_count)
        self.assertTrue(any("health.json" in args.args[0].full_url for args in opened.call_args_list))

    def test_http_200_with_wrong_deployment_content_fails(self):
        def wrong(request, timeout):
            if request.full_url.endswith("depot.json"):
                return io.BytesIO(b'{"urls":[]}')
            return self.response(request, timeout)
        with patch("scripts.cloud.urlopen", side_effect=wrong):
            with self.assertRaisesRegex(ValueError, "depot.json"):
                verify_public(self.work / "dist", self.base)


if __name__ == "__main__":
    unittest.main()
