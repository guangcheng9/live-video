"""Refresh admission is checked with bounded-response mocks, without network I/O."""
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from livevideo.fetcher import FetchResult
from livevideo.source_catalog import NATIVE_STAGES, assess_admission


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("catalog_refresh_under_test", ROOT / "scripts/refresh_source_catalog.py")
refresh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(refresh)


class CatalogRefreshTests(unittest.TestCase):
    @contextmanager
    def workspace(self):
        parent = ROOT / ".work" / "test-temp"
        directory = parent / ("catalog-refresh-" + uuid4().hex)
        directory.mkdir(parents=True)
        try:
            yield directory
        finally:
            directory.resolve().relative_to(parent.resolve())
            shutil.rmtree(directory)

    def response(self, text, url="https://0.12yue.de5.net/config/main.json"):
        return FetchResult(url, text.encode("utf-8"), 200, {}, 1)

    def entry(self, kind="tvbox_config"):
        return {"id": "sample", "name": "样本", "entryKind": kind,
                "candidateUrls": [{"url": refresh.BASE + "config/main.json"}]}

    def api_row(self, url="https://auto.example/api.php/provide/vod"):
        return {"id": "automatic_api", "name": "自动 API", "owner": "automatic",
                "kind_group": "api", "urls": [url], "validation": {}}

    def api_responses(self):
        catalog = {"class": [{"type_id": 1, "type_name": "影片"}],
                   "list": [{"vod_id": 7, "vod_name": "样本影片"}]}
        detail = {"list": [{"vod_id": 7, "vod_name": "样本影片",
                            "vod_play_url": "第1集$https://media.example/video/index.m3u8"}]}
        return [self.response(json.dumps(catalog)), self.response(json.dumps(detail))]

    def observations(self, failed_stage=None):
        instant = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        return [{"stage": stage, "result": "fail" if stage == failed_stage else "pass",
                 "checked_at": instant} for stage in NATIVE_STAGES if stage != "config"]

    def test_aggregator_html_is_rejected_for_config_and_live(self):
        for kind in ("tvbox_config", "live_playlist"):
            with self.subTest(kind=kind), self.workspace() as directory:
                with patch.object(refresh, "fetch", return_value=self.response("<!doctype html><html>Homepage</html>")):
                    row, sites, media = refresh.aggregator_entry(self.entry(kind), object(), Path(directory))
                self.assertEqual(row["validation"]["result"], "fail")
                self.assertFalse(assess_admission(row)["eligible"])
                self.assertEqual(sites, [])
                self.assertEqual(media, set())
                self.assertNotIn("snapshot", row)

    def test_jsonc_is_saved_as_strict_json_with_normalized_dependencies(self):
        text = '''{
          // preserve these dependencies after moving the snapshot
          "spider": "../spider.jar",
          "sites": [
            {"key": "rules", "name": "规则", "type": 3, "api": "./rules.js", "ext": "../rules.json",},
            {"key": "direct", "type": 1, "api": "../api.php/provide/vod/",},
          ],
          "lives": [{"name": "直播", "url": "../live/channels.m3u",}],
        }'''
        with self.workspace() as directory:
            with patch.object(refresh, "fetch", return_value=self.response(text)):
                row, sites, media = refresh.aggregator_entry(self.entry(), object(), Path(directory))
            snapshot = (Path(directory) / row["snapshot"]).read_text(encoding="utf-8")
            payload = json.loads(snapshot, parse_constant=lambda value: self.fail("nonfinite JSON: " + value))
        self.assertTrue(assess_admission(row)["eligible"])
        self.assertEqual(payload["spider"], "https://0.12yue.de5.net/spider.jar")
        self.assertEqual(payload["sites"][0]["api"], "https://0.12yue.de5.net/config/rules.js")
        self.assertEqual(payload["sites"][0]["ext"], "https://0.12yue.de5.net/rules.json")
        self.assertEqual(payload["sites"][0]["jar"], payload["spider"])
        self.assertEqual(payload["sites"][1]["api"], "https://0.12yue.de5.net/api.php/provide/vod/")
        self.assertEqual(payload["lives"][0]["url"], "https://0.12yue.de5.net/live/channels.m3u")
        self.assertEqual(len(sites), 2)
        self.assertEqual(media, set())

    def test_malformed_or_nonfinite_config_does_not_produce_snapshot(self):
        for text in ('{"sites": []}', '{"sites": [}',
                     '{"sites":[{"key":"x","type":1,"api":"https://api.example/"}],"value":NaN}',
                     '{"sites":[{"key":"x","type":1,"api":"https://api.example/"}],"value":1e999}'):
            with self.subTest(text=text), self.workspace() as directory:
                with patch.object(refresh, "fetch", return_value=self.response(text)):
                    row, _, _ = refresh.aggregator_entry(self.entry(), object(), Path(directory))
                self.assertFalse(assess_admission(row)["eligible"])
                self.assertNotIn("snapshot", row)

    def test_invalid_site_api_key_or_type_does_not_pass_configuration_schema(self):
        base = {"key": "bad", "type": 3, "api": "csp_Rules"}
        for site in ({**base, "api": {"url": "https://rules.example/"}},
                     {**base, "key": ["not a key"]}, {**base, "type": True},
                     {**base, "type": "plugin"}, {**base, "type": None}):
            with self.subTest(site=site), self.workspace() as directory:
                with patch.object(refresh, "fetch", return_value=self.response(json.dumps({"sites": [site]}))):
                    row, _, _ = refresh.aggregator_entry(self.entry(), object(), Path(directory))
            self.assertFalse(assess_admission(row)["eligible"])

    def test_relative_depot_configuration_urls_are_resolved(self):
        payload, normalized = refresh.config_payload(
            '{"urls":[{"name":"子仓","url":"../other/box.json"}]}',
            {"id": "depot"}, "https://origin.example/config/depot.json")
        self.assertEqual(payload["urls"][0]["url"], "https://origin.example/other/box.json")
        self.assertEqual(normalized["sites"], [])

    def test_relative_live_stream_is_absolute_in_moved_snapshot(self):
        text = "#EXTM3U\n#EXTINF:-1,频道\n../streams/live.m3u8\n"
        with self.workspace() as directory:
            with patch.object(refresh, "fetch", return_value=self.response(text)):
                row, _, media = refresh.aggregator_entry(self.entry("live_playlist"), object(), Path(directory))
            snapshot = (Path(directory) / row["snapshot"]).read_text(encoding="utf-8")
        self.assertEqual(media, {"https://0.12yue.de5.net/streams/live.m3u8"})
        self.assertIn("https://0.12yue.de5.net/streams/live.m3u8", snapshot)
        self.assertNotIn("\n../streams/", snapshot)

    def test_automatic_discovery_history_is_not_current_playback_success(self):
        inputs = {"automatic_items": [
            {"id": "api", "name": "API", "role": "vod_api", "url": "https://api.example/",
             "inclusion_status": "included_latest_local_build", "tested_stages": list(NATIVE_STAGES)},
            {"id": "project", "name": "说明", "role": "project", "url": "https://project.example/"}],
            "automatic_live_lines": []}
        rows = refresh.automatic_rows(inputs)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["validation"], {})
        self.assertFalse(assess_admission(rows[0])["eligible"])

    def test_live_snapshot_retains_epg_logo_group_and_headers(self):
        original = '#EXTM3U\n#EXTINF:-1 tvg-id="cctv1" tvg-logo="../logo.png" tvg-country="CN" group-title="央视",CCTV-1\nhttps://media.example/live.m3u8?sign=a%2Fb|Referer=https%3A%2F%2Forigin.example%2F\n'
        source = {'id': 'sample', 'kind': 'live_m3u'}
        parsed = refresh.normalize_live(original, source, 'https://origin.example/live/list.m3u')
        snapshot = refresh.live_snapshot(parsed)
        reparsed = refresh.normalize_live(snapshot, source, 'https://published.example/list.m3u')
        channel = reparsed['channels'][0]
        self.assertEqual(channel['epg_id'], 'cctv1')
        self.assertEqual(channel['logo'], 'https://origin.example/logo.png')
        self.assertEqual(channel['group'], '央视')
        self.assertEqual(channel['region'], 'CN')
        self.assertEqual(reparsed['lines'][0]['url'], 'https://media.example/live.m3u8?sign=a%2Fb')
        self.assertEqual(reparsed['lines'][0]['headers'], {'Referer': 'https://origin.example/'})

    def test_accessible_automatic_list_does_not_pass_member_media_gate(self):
        samples = {"live": "#EXTM3U\n#EXTINF:-1,频道\nhttps://media.example/live.m3u8\n",
                   "config": '{"sites":[{"key":"site","type":1,"api":"https://api.example/"}]}'}
        for kind, text in samples.items():
            row = {"id": "list", "name": "完整配置或清单", "owner": "automatic",
                   "kind_group": kind, "urls": ["https://list.example/list"]}
            with self.subTest(kind=kind), patch.object(refresh, "fetch", return_value=self.response(text)), \
                    patch.object(refresh, "media_probe") as media, patch.object(refresh, "native_probe") as native:
                result = refresh.probe_automatic(row, object(), {"policy": {}}, "test", (None, None))
            self.assertEqual(result["validation"]["stages"]["config"]["result"], "pass")
            self.assertFalse(result["admission"]["eligible"])
            media.assert_not_called()
            native.assert_not_called()

    def test_automatic_native_requires_successful_decode(self):
        for failed_stage in (None, "decode"):
            with self.subTest(failed_stage=failed_stage):
                records = self.observations(failed_stage)
                with patch.object(refresh, "fetch", side_effect=self.api_responses()), \
                        patch.object(refresh, "media_hosts", return_value=["media.example"]), \
                        patch.object(refresh, "native_probe", return_value=records):
                    row = refresh.probe_automatic(self.api_row(), object(), {"policy": {}}, "test", (None, None))
                self.assertEqual(row["admission"]["eligible"], failed_stage is None)

    def test_latest_failed_stage_is_not_replaced_by_older_success(self):
        records = self.observations()
        records.append({"stage": "decode", "result": "fail",
                        "checked_at": (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()})
        records.append({"stage": "decode", "result": "pass",
                        "checked_at": (datetime.now(timezone.utc) - timedelta(seconds=8)).isoformat()})
        with patch.object(refresh, "fetch", side_effect=self.api_responses()), \
                patch.object(refresh, "media_hosts", return_value=["media.example"]), \
                patch.object(refresh, "native_probe", return_value=records):
            row = refresh.probe_automatic(self.api_row(), object(), {"policy": {}}, "test", (None, None))
        self.assertFalse(row["admission"]["eligible"])
        self.assertEqual(row["validation"]["stages"]["decode"]["result"], "fail")

    def test_automatic_api_probe_preserves_meaningful_endpoint_query(self):
        with patch.object(refresh, "fetch", side_effect=self.api_responses()) as fetched, \
                patch.object(refresh, "media_hosts", return_value=["media.example"]), \
                patch.object(refresh, "native_probe", return_value=self.observations()):
            refresh.probe_automatic(self.api_row("https://auto.example/api.php/provide/vod?source=films"),
                                    object(), {"policy": {}}, "test", (None, None))
        queried = [parse_qs(urlsplit(call.args[1]).query) for call in fetched.call_args_list]
        self.assertEqual(queried[0].get("source"), ["films"])
        self.assertEqual(queried[1].get("source"), ["films"])
        self.assertEqual(queried[0].get("ac"), ["list"])
        self.assertEqual(queried[1].get("ids"), ["7"])


if __name__ == "__main__":
    unittest.main()
