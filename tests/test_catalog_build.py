"""Subscription rebuilds must verify saved files and current playback evidence."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4

from livevideo.source_catalog import LIVE_STAGES, NATIVE_STAGES


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("catalog_build_under_test", ROOT / "scripts/build_source_review.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
BASE = "http://127.0.0.1:18766/"


class CatalogBuildTests(unittest.TestCase):
    def setUp(self):
        self.parent = ROOT / ".work" / "test-temp"
        self.work = self.parent / ("catalog-build-" + uuid4().hex)
        self.catalog = self.work / "catalog"
        self.output = self.work / "report"
        (self.catalog / "configs").mkdir(parents=True)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.work.resolve().relative_to(self.parent.resolve())
        shutil.rmtree(self.work)

    def read(self, name):
        return json.loads((self.output / name).read_text(encoding="utf-8"))

    def aggregator(self, name="box", kind="config", payload=None):
        relative = "configs/" + name + (".m3u" if kind == "live" else ".json")
        if payload is None:
            payload = {"sites": [{"key": "site", "name": "站点", "type": 1, "api": "https://api.example/"}]}
        raw = (payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)).encode("utf-8")
        (self.catalog / relative).write_bytes(raw)
        return {"id": name, "name": name, "owner": "aggregator", "kind_group": kind,
                "urls": ["https://aggregate.example/" + name], "snapshot": relative,
                "validation": {"result": "pass", "complete": True, "schema_valid": True,
                               "sha256": sha256(raw).hexdigest()}}

    def automatic(self, name="auto", kind="api", stale=False, failed=None):
        checked = (datetime.now(timezone.utc) - timedelta(days=2 if stale else 0, seconds=10)).isoformat()
        stages = LIVE_STAGES if kind == "live" else NATIVE_STAGES
        row = {"id": name, "name": name, "owner": "automatic", "kind_group": kind,
               "urls": ["https://media.example/" + name + ".m3u8" if kind == "live" else "https://api.example/" + name],
               "validation": {"result": "pass", "checked_at": checked,
                              "stages": {stage: {"result": "fail" if failed == stage else "pass", "checked_at": checked} for stage in stages}},
               "admission": {"eligible": True}}
        if kind == "live":
            row["line"] = {"line_id": name, "url": row["urls"][0], "headers": {"Referer": "https://origin.example/"}}
        return row

    def build(self, sources, *, network='local-public', published=False):
        value = {"schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
                 "origin_url": "https://0.12yue.de5.net/", "directory_entries": 1,
                 "expanded_live_urls": 0, "network": network, "sources": sources}
        (self.catalog / "source-catalog.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        with patch("sys.stdout", new_callable=io.StringIO):
            builder.build_current(self.catalog, self.output, BASE, published=published)

    def test_tampered_aggregator_snapshot_is_excluded(self):
        row = self.aggregator()
        (self.catalog / row["snapshot"]).write_text('{"sites":[]}', encoding="utf-8")
        self.build([row])
        self.assertEqual(self.read("aggregator-sources.json"), [])
        self.assertEqual(self.read("depot.json")["urls"], [])
        source = self.read("source-catalog.json")["sources"][0]
        self.assertFalse(source["admission"]["eligible"])
        self.assertEqual(source["validation"]["error"], "snapshot_sha256_mismatch")

    def test_stale_automatic_evidence_is_rechecked_and_not_exported(self):
        stale_api = self.automatic("stale_api", stale=True)
        stale_live = self.automatic("stale_live", kind="live", stale=True)
        (self.catalog / "automatic-live.m3u").write_text("#EXTM3U\n#EXTINF:-1,stale\nhttps://stale.example/live\n", encoding="utf-8")
        (self.catalog / "automatic-vod.json").write_text('{"sites":[{"key":"stale"}]}', encoding="utf-8")
        self.build([stale_api, stale_live])
        self.assertEqual(self.read("automatic-sources.json"), [])
        self.assertEqual(self.read("automatic-vod.json")["sites"], [])
        self.assertEqual((self.output / "automatic-live.m3u").read_text(encoding="utf-8"), "#EXTM3U\n")
        self.assertEqual(self.read("depot.json")["urls"], [])

    def test_only_qualified_fresh_automatic_media_is_exported(self):
        sources = [self.automatic("good_api"), self.automatic("bad_api", failed="decode"),
                   self.automatic("good_live", kind="live"), self.automatic("bad_live", kind="live", failed="reachability")]
        self.build(sources)
        self.assertEqual([row["id"] for row in self.read("automatic-sources.json")], ["good_api", "good_live"])
        self.assertEqual([row["key"] for row in self.read("automatic-vod.json")["sites"]], ["good_api"])
        live = (self.output / "automatic-live.m3u").read_text(encoding="utf-8")
        self.assertIn("good_live.m3u8|Referer=https%3A%2F%2Forigin.example%2F", live)
        self.assertNotIn("bad_live", live)
        self.assertEqual(self.read("automatic-box.json")["lives"][0]["url"], BASE + "automatic-live.m3u")
        self.assertEqual(self.read("depot.json")["urls"], [{"name": "自动获取", "url": BASE + "automatic-box.json"}])

    def test_aggregator_live_playlists_are_included_as_playable_box_config(self):
        row = self.aggregator("live", kind="live", payload="#EXTM3U\n#EXTINF:-1,频道\nhttps://media.example/live.m3u8\n")
        self.build([row])
        live_box = self.read("aggregator-live.json")
        self.assertEqual(live_box["sites"], [])
        self.assertEqual(live_box["lives"][0]["url"], BASE + 'aggregator-live.m3u')
        self.assertEqual(self.read("aggregator-depot.json")["urls"][0]["url"], BASE + "aggregator-live.json")
        self.assertEqual(self.read("depot.json")["urls"][0]["url"], BASE + "aggregator-live.json")

    def test_top_level_depot_contains_config_urls_instead_of_nested_depot(self):
        direct = self.aggregator("direct")
        nested = self.aggregator("nested", payload={"urls": [{"name": "子配置", "url": "https://upstream.example/box.json"}]})
        self.build([direct, nested])
        entries = self.read("depot.json")["urls"]
        addresses = [entry["url"] for entry in entries]
        self.assertIn(BASE + direct["snapshot"], addresses)
        self.assertIn("https://upstream.example/box.json", addresses)
        self.assertNotIn(BASE + nested["snapshot"], addresses)
        self.assertNotIn(BASE + "aggregator-depot.json", addresses)

    def test_embedded_cookie_excludes_config_and_does_not_copy_its_snapshot(self):
        row = self.aggregator(payload={"sites": [{"key": "site", "type": 1, "api": "https://api.example/",
                                                    "ext": {"cookie": "sessionid=private-value; token=another-value"}}]})
        stale = self.output / row["snapshot"]
        stale.parent.mkdir(parents=True)
        stale.write_text('{"sites":[{"ext":{"cookie":"old-secret"}}]}', encoding="utf-8")
        self.build([row])
        self.assertEqual(self.read("aggregator-sources.json"), [])
        self.assertEqual(self.read("depot.json")["urls"], [])
        self.assertFalse((self.output / row["snapshot"]).exists())
        source = self.read("source-catalog.json")["sources"][0]
        self.assertEqual(source["validation"]["error"], "embedded_credentials")
        self.assertNotIn("private-value", (self.output / "source-catalog.json").read_text(encoding="utf-8"))

    def test_published_report_labels_publication_and_actual_network(self):
        row = self.aggregator()
        self.build([row], network="cloud-public", published=True)
        html = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertIn("公开发布构建", html)
        self.assertIn("网络 cloud-public", html)
        self.assertNotIn("本地报告 · 未推送或发布", html)


if __name__ == "__main__":
    unittest.main()
