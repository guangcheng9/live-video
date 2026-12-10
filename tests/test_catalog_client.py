"""Single-config clients preserve a complete plugin environment."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import shutil
import unittest
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("catalog_client_under_test", ROOT / "scripts/catalog_client.py")
client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)
BASE = "https://example.com/catalog/"


class CatalogClientTests(unittest.TestCase):
    def setUp(self):
        self.parent = ROOT / ".work" / "test-temp"
        self.work = self.parent / ("catalog-client-" + uuid4().hex)
        self.catalog, self.output = self.work / "catalog", self.work / "site"
        (self.catalog / "configs").mkdir(parents=True)
        self.output.mkdir()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.work.resolve().relative_to(self.parent.resolve())
        shutil.rmtree(self.work)

    def aggregator(self, identity, payload):
        snapshot = "configs/" + identity + ".json"
        (self.catalog / snapshot).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return {"id": identity, "name": identity, "owner": "aggregator", "kind_group": "config",
                "snapshot": snapshot, "urls": ["https://upstream.example/" + identity]}

    def automatic(self, identity="api", api="https://automatic.example/vod"):
        return {"id": identity, "name": identity, "owner": "automatic",
                "kind_group": "api", "urls": [api]}

    def build(self, rows):
        summary = client.build_client_config(self.catalog, rows, self.output, BASE)
        config = json.loads((self.output / "client-box.json").read_text(encoding="utf-8"))
        self.assertEqual(summary, json.loads((self.output / "client-access.json").read_text(encoding="utf-8")))
        return config, summary

    def test_preserves_one_complete_configuration_and_does_not_mix_other_plugins(self):
        payload = {"spider": "https://one.example/global.jar", "wallpaper": "https://one.example/bg.jpg",
                   "parses": [{"name": "解析", "type": 1, "url": "https://parse.example/"}],
                   "rules": [{"name": "规则", "hosts": ["media.example"]}],
                   "sites": [{"key": "plugin", "name": "插件", "type": 3, "api": "csp_One",
                              "jar": "https://one.example/site.jar", "ext": {"rule": "x"}}],
                   "lives": [{"url": "https://old.example/list.m3u"}]}
        before = deepcopy(payload)
        preferred = self.aggregator(client.PREFERRED_CONFIG, payload)
        other = self.aggregator("000-other", {"spider": "https://other.example/global.jar",
                                "sites": [{"key": "other", "type": 3, "api": "csp_Other"}]})
        (self.output / "aggregator-live.m3u").write_text("#EXTM3U\n#EXTINF:-1,电视\nhttps://live.example/live.m3u8\n", encoding="utf-8")
        config, summary = self.build([other, self.automatic(), preferred])
        for key in ("spider", "parses", "rules", "wallpaper"):
            self.assertEqual(config[key], payload[key])
        self.assertEqual(config["sites"][1], payload["sites"][0])
        self.assertEqual(config["sites"][0]["filterable"], 1)
        self.assertNotIn("csp_Other", json.dumps(config))
        self.assertEqual(config["lives"], [{"name": "聚合直播", "type": 0, "url": BASE + "aggregator-live.m3u"}])
        self.assertEqual(summary["selected_aggregator"]["id"], client.PREFERRED_CONFIG)
        self.assertEqual(len(summary["configurations"]), 2)
        self.assertEqual(payload, before)

    def test_native_x4_config_is_preferred_over_previous_python_config(self):
        x4_payload = {"spider": "https://x4.example/native.jar",
                      "parses": [{"name": "X4解析", "type": 1, "url": "https://x4.example/parse/"}],
                      "rules": [{"name": "X4规则", "hosts": ["x4.example"]}],
                      "sites": [{"key": "native", "name": "原生资源", "type": 1,
                                 "api": "https://native.example/api.php/provide/vod", "filterable": 1},
                                {"key": "douban", "name": "豆瓣主页", "type": 3,
                                 "api": "csp_Douban", "jar": "https://x4.example/home.jar"}]}
        x4 = self.aggregator("aggregator-custom-001-1", x4_payload)
        previous = self.aggregator("aggregator-tvbox_config-001", {
            "sites": [{"key": "pants", "name": "旧PY影视", "type": 3,
                       "api": "https://pants.example/movie.py"}]})
        for candidates in ([previous, x4], [x4, previous]):
            with self.subTest(order=[row["id"] for row in candidates]):
                config, summary = self.build(candidates)
                self.assertEqual(summary["selected_aggregator"]["id"], "aggregator-custom-001-1")
                self.assertEqual(config["sites"], x4_payload["sites"])
                for field in ("spider", "parses", "rules"):
                    self.assertEqual(config[field], x4_payload[field])
                self.assertNotIn("movie.py", json.dumps(config))
                self.assertEqual({row["id"] for row in summary["configurations"]},
                                 {"aggregator-custom-001-1", "aggregator-tvbox_config-001"})

    def test_selection_is_stable_and_depots_are_flattened_only_for_manual_access(self):
        first = self.aggregator("a-config", {"sites": [{"key": "a", "type": 1, "api": "https://a.example/"}]})
        last = self.aggregator("z-config", {"sites": [{"key": "z", "type": 1, "api": "https://z.example/"}]})
        depot = self.aggregator("000-depot", {"urls": [{"name": "子仓", "url": "https://child.example/box.json"}]})
        config, summary = self.build([last, depot, first])
        reordered, same = self.build([first, last, depot])
        self.assertEqual(config, reordered)
        self.assertEqual(summary, same)
        self.assertEqual(summary["selected_aggregator"]["id"], "a-config")
        self.assertEqual([s["key"] for s in config["sites"]], ["a"])
        urls = [row["url"] for row in summary["configurations"]]
        self.assertIn("https://child.example/box.json", urls)
        self.assertNotIn(BASE + depot["snapshot"], urls)

    def test_automatic_keys_do_not_collide_and_exact_api_type_is_deduplicated(self):
        aggregate = self.aggregator("config", {"sites": [
            {"key": "auto__same", "type": 3, "api": "csp_Plugin"},
            {"key": "duplicate", "type": "1", "api": "https://AUTOMATIC.example:443/vod/"},
            {"key": "different_type", "type": 0, "api": "https://automatic.example/vod"}]})
        config, summary = self.build([aggregate, self.automatic("same"), self.automatic("same", "https://second.example/"),
                                      self.automatic("same_api")])
        keys = [site["key"] for site in config["sites"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(keys[:2], ["auto__same_2", "auto__same_3"])
        self.assertNotIn("duplicate", keys)
        self.assertIn("different_type", keys)
        self.assertEqual(summary["automatic_accepted_api_count"], 3)
        self.assertEqual(summary["automatic_sites_added_count"], 2)

    def test_no_sites_configuration_falls_back_to_automatic_and_empty_aggregate_playlist(self):
        depot = self.aggregator("depot", {"urls": [{"url": "https://child.example/box.json"}]})
        (self.output / "aggregator-live.m3u").write_text("#EXTM3U\n", encoding="utf-8")
        rejected = self.automatic("rejected", "https://rejected.example/")
        rejected["admission"] = {"eligible": False}
        config, summary = self.build([depot, self.automatic(), rejected])
        self.assertEqual([s["key"] for s in config["sites"]], ["auto__api"])
        self.assertEqual(config["lives"][0]["url"], BASE + "automatic-live.m3u")
        self.assertIsNone(summary["selected_aggregator"])
        self.assertEqual(summary["mode"], "automatic_only")
        self.assertEqual(summary["aggregator_sites"], 0)
        self.assertEqual(summary["automatic_accepted_api_count"], 1)


if __name__ == "__main__":
    unittest.main()
