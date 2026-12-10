"""Grouped candidates preserve exact playback identity and source evidence."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import shutil
import unittest
from uuid import uuid4

from livevideo.normalize import normalize_live
from livevideo.source_catalog import LIVE_STAGES


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("catalog_live_under_test", ROOT / "scripts/catalog_live.py")
catalog_live = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(catalog_live)


class CatalogLiveTests(unittest.TestCase):
    def setUp(self):
        self.parent = ROOT / ".work" / "test-temp"
        self.work = self.parent / ("catalog-live-" + uuid4().hex)
        self.catalog, self.output = self.work / "catalog", self.work / "output"
        (self.catalog / "configs").mkdir(parents=True)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.work.resolve().relative_to(self.parent.resolve())
        shutil.rmtree(self.work)

    def parent_row(self, identifier, entries):
        path = "configs/" + identifier + ".m3u"
        (self.catalog / path).write_text("#EXTM3U\n" + entries, encoding="utf-8")
        return {"id": identifier, "name": identifier, "owner": "aggregator", "kind_group": "live",
                "snapshot": path, "urls": ["https://upstream.example/" + identifier + ".m3u"]}

    def automatic(self, name="CCTV-1", url="https://media.example/auto.m3u8", stale=False):
        timestamp = (datetime.now(timezone.utc) - timedelta(days=2 if stale else 0)).isoformat()
        return {"id": "auto", "name": name, "owner": "automatic", "kind_group": "live",
                "line": {"url": url, "headers": {"User-Agent": "TV client"}, "source_ids": ["discovered"]},
                "validation": {"result": "pass", "checked_at": timestamp,
                               "stages": {stage: "pass" for stage in LIVE_STAGES}}}

    def build(self, rows):
        summary = catalog_live.build_live_catalog(self.catalog, rows, self.output)
        inventory = json.loads((self.output / "aggregator-live-inventory.json").read_text(encoding="utf-8"))
        return summary, inventory

    def test_dedup_preserves_sources_groups_and_signed_address(self):
        address = "https://media.example/a.m3u8?z=1&sig=A%2FB&z=2"
        one = self.parent_row("one", '#EXTINF:-1 group-title="新闻",地方新闻\n' + address + '|User-Agent=TV+client\n')
        two = self.parent_row("two", '#EXTINF:-1 group-title="地方",地方新闻\n' + address + '|user-agent=TV+client\n')
        summary, inventory = self.build([two, one])
        self.assertEqual(summary["line_count"], 1)
        self.assertEqual(summary["playlist_count"], 2)
        self.assertEqual(inventory["scope"], "parsed_candidates")
        line = inventory["lines"][0]
        self.assertEqual(line["source_ids"], ["one", "two"])
        self.assertEqual(line["original_groups"], ["地方", "新闻"])
        self.assertEqual(line["url"], address)
        self.assertFalse(line["automatic_passed"])
        self.assertIn(address + "|User-Agent=TV+client", (self.output / "aggregator-live.m3u").read_text(encoding="utf-8"))

    def test_url_query_order_slashes_headers_and_names_remain_distinct(self):
        entries = []
        for name, address in [("频道", "https://media.example/path/?a=1&b=2|User-Agent=A"),
                              ("频道", "https://media.example/path?a=1&b=2|User-Agent=A"),
                              ("频道", "https://media.example/path/?b=2&a=1|User-Agent=A"),
                              ("频道", "https://media.example/path/?a=1&b=2|User-Agent=B"),
                              ("另一频道", "https://media.example/path/?a=1&b=2|User-Agent=A")]:
            entries.extend(["#EXTINF:-1," + name, address])
        summary, _ = self.build([self.parent_row("one", "\n".join(entries))])
        self.assertEqual(summary["line_count"], 5)
        self.assertEqual(summary["channel_count"], 2)

    def test_fresh_automatic_lines_first_stale_and_derived_rows_excluded(self):
        parent = self.parent_row("one", '#EXTINF:-1 group-title="新闻",地方新闻\nhttps://media.example/news.m3u8\n')
        derived = {**parent, "id": "derived", "line": {"url": "https://media.example/should-not-duplicate"}}
        stale = self.automatic("过期频道", "https://media.example/stale.m3u8", stale=True)
        summary, inventory = self.build([parent, derived, stale, self.automatic()])
        self.assertEqual(summary["line_count"], 2)
        self.assertEqual(summary["automatic_line_count"], 1)
        self.assertEqual(summary["playlist_count"], 1)
        first = inventory["lines"][0]
        self.assertEqual(first["name"], "CCTV-1")
        self.assertTrue(first["automatic_passed"])
        self.assertEqual(first["source_ids"], ["auto", "discovered"])
        automatic = (self.output / "automatic-live.m3u").read_text(encoding="utf-8")
        self.assertIn('group-title="央视"', automatic)
        self.assertNotIn("地方新闻", automatic)
        self.assertNotIn("stale.m3u8", automatic)

    def test_global_names_grouped_entries_and_lines_have_distinct_counts(self):
        entries = [
            '#EXTINF:-1 group-title="地方",同名频道', 'https://media.example/local-1.m3u8',
            '#EXTINF:-1 group-title="地方",同名频道', 'https://media.example/local-2.m3u8',
            '#EXTINF:-1 group-title="体育",同名频道', 'https://media.example/sport.m3u8',
            '#EXTINF:-1 group-title="地方",另一频道', 'https://media.example/another.m3u8',
        ]
        summary, inventory = self.build([self.parent_row("one", "\n".join(entries))])
        self.assertEqual(summary["channel_count"], 2)
        self.assertEqual(summary["grouped_channel_count"], 3)
        self.assertEqual(summary["line_count"], 4)
        self.assertEqual(summary["group_count"], 2)
        self.assertEqual(summary["groups"], [
            {"name": "地方", "channel_count": 2, "line_count": 3},
            {"name": "体育", "channel_count": 1, "line_count": 1},
        ])
        self.assertEqual(sum(row["channel_count"] for row in summary["groups"]), summary["grouped_channel_count"])
        self.assertEqual(sum(row["line_count"] for row in summary["groups"]), summary["line_count"])
        self.assertIn("跨分组同名只计一次", inventory["count_semantics"]["channel_count"])
        self.assertIn("不是夜神实显或实播通过数", inventory["count_semantics"]["groups"])

    def test_automatic_duplicate_retains_fresh_evidence_and_original_groups(self):
        auto = self.automatic()
        parent = self.parent_row("one", '#EXTINF:-1 group-title="综合",CCTV-1\n' + auto["line"]["url"] + '|user-agent=TV+client\n')
        summary, inventory = self.build([parent, auto])
        self.assertEqual(summary["line_count"], 1)
        self.assertEqual(summary["automatic_line_count"], 1)
        self.assertEqual(inventory["lines"][0]["source_ids"], ["auto", "discovered", "one"])

    def test_stable_groups_and_round_trip_request_headers(self):
        names = ["CCTV-5", "湖南卫视", "地方新闻", "足球赛事", "少儿卡通", "电影剧场", "香港翡翠", "BBC World", "测试频道"]
        entries = []
        for index, name in enumerate(names):
            entries.extend(['#EXTINF:-1 group-title="原分组",' + name,
                            '#EXTHTTP:{"Origin":"https://origin.example","X-Test":"a+b = c"}',
                            "https://media.example/" + str(index) + ".m3u8|Referer=https%3A%2F%2Fref.example%2Fa%3Fb%3D1"])
        summary, inventory = self.build([self.parent_row("one", "\n".join(entries))])
        self.assertEqual(summary["group_count"], 9)
        self.assertEqual({line["group"] for line in inventory["lines"]}, set(catalog_live.GROUPS))
        text = (self.output / "aggregator-live.m3u").read_text(encoding="utf-8")
        parsed = normalize_live(text, {"id": "roundtrip", "kind": "live_m3u"}, "https://catalog.example/live.m3u")
        self.assertEqual(len(parsed["lines"]), 9)
        self.assertTrue(all(line["headers"] == {"Origin": "https://origin.example", "Referer": "https://ref.example/a?b=1", "x-test": "a+b = c"} for line in parsed["lines"]))

    def test_input_order_does_not_change_output(self):
        one = self.parent_row("one", '#EXTINF:-1 group-title="新闻",地方新闻\nhttps://media.example/news.m3u8\n')
        two = self.parent_row("two", '#EXTINF:-1 group-title="地方",地方新闻\nhttps://media.example/news.m3u8\n')
        self.build([one, two])
        first = {p.name: p.read_bytes() for p in self.output.iterdir()}
        self.build([two, one])
        self.assertEqual(first, {p.name: p.read_bytes() for p in self.output.iterdir()})

    def test_snapshot_cannot_escape_catalog_and_empty_output_is_valid(self):
        with self.assertRaises(ValueError):
            self.build([{"owner": "aggregator", "kind_group": "live", "snapshot": "../outside.m3u"}])
        summary, inventory = self.build([])
        self.assertEqual(summary["line_count"], 0)
        self.assertEqual(summary["channel_count"], 0)
        self.assertEqual(summary["grouped_channel_count"], 0)
        self.assertEqual(summary["groups"], [])
        self.assertEqual(inventory["lines"], [])
        self.assertEqual((self.output / "aggregator-live.m3u").read_text(encoding="utf-8"), "#EXTM3U\n")


if __name__ == "__main__":
    unittest.main()
