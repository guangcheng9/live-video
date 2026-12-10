"""Coverage accounting and untrusted upstream text must stay separate and safe."""
import unittest

from livevideo.report import make_health_report, render_report, source_coverage
from livevideo.research_report import render_source_review


class SourceReviewTests(unittest.TestCase):
    def test_coverage_counts_current_targets_once_and_separates_restrictions(self):
        source = {"id": "one", "enabled": True, "publication": "adapted"}
        value = {"release_id": "new", "vod_sites": [{"site_id": "site", "source_id": "one", "eligible": True}],
                 "lines": [{"line_id": "a", "source_ids": ["one"], "eligible": False},
                           {"line_id": "b", "source_ids": ["one"], "eligible": True}], "observations": []}
        for target, stage, result, run in [("site", "catalog", "pass", "new"), ("site", "search", "pass", "new"),
                                          ("a", "media", "unsupported", "new"), ("b", "media", "fail", "new"),
                                          ("a", "decode", "pass", "old"), ("site", "media", "skipped", "new"),
                                          ("site", "decode", None, "new"), ("other", "media", "pass", "new")]:
            value["observations"].append({"target_id": target, "stage": stage, "result": result, "run_id": run})
        count = source_coverage(value, source)
        self.assertEqual(count["function_tested"], 1)
        self.assertEqual(count["media_tested"], 1)
        self.assertEqual(count["media_pass"], 0)
        self.assertEqual(count["decode_tested"], 0)
        self.assertEqual(count["decode_pass"], 0)
        self.assertEqual(count["eligible_sites"], 1)
        self.assertEqual(count["eligible_lines"], 1)

    def test_reference_config_is_not_a_playback_test(self):
        source = {"id": "ref", "name": "完整配置", "enabled": True, "publication": "reference", "config_status": "pass"}
        value = {"release_id": "r", "generated_at": "2026-12-09T00:00:00Z", "sources": [source],
                 "vod_sites": [{"source_id": "ref", "site_id": "plugin"}],
                 "observations": [{"target_id": "plugin", "stage": "config", "result": "pass", "run_id": "r"},
                                  {"target_id": "plugin", "stage": "resolve", "result": "unsupported", "run_id": "r"}]}
        report = make_health_report(value)
        coverage = report["sources"][0]["coverage"]
        self.assertEqual(coverage["mode"], "reference")
        self.assertEqual(coverage["function_tested"], 0)
        self.assertEqual(coverage["media_tested"], 0)
        html = render_report(report)
        self.assertIn("配置读取通过", html)
        self.assertNotIn("有效来源", html)
        self.assertIn("内部站点未做功能和媒体检测", html)

    def test_disabled_source_has_explicit_scope(self):
        value = {"release_id": "r", "generated_at": "2026-12-09T00:00:00Z", "sources": [{"id": "x", "enabled": False}]}
        self.assertIn("已停用，本轮不检测", render_report(make_health_report(value)))

    def test_review_escapes_upstream_and_filters_unsafe_links(self):
        attack = '<img src=x onerror="alert(1)">'
        data = {"inventory": [{"name": attack, "id": "x", "owner": "user", "urls": ["javascript:alert(1)", "https://example.com/?x=\" onclick=\"bad"],
                               "reason": '</td><script>alert(2)</script>', "evidence": [attack]}],
                "downloads": [{"path": path, "name": "download"} for path in ["javascript:alert(1)", "//evil.test/x", "../secret", "a\\b", "a\nb", "ok.json"]],
                "manifests": [{"name": attack, "note": attack, "entries": [{"name": attack, "api": "data:text/html,bad", "type": 3}]}]}
        html = render_source_review(data)
        self.assertNotIn(attack, html)
        self.assertNotIn('<script>alert(2)</script>', html)
        self.assertIn("&lt;img", html)
        self.assertNotIn('href="javascript:', html)
        self.assertNotIn('<a href="data:', html)
        self.assertNotIn('href="//', html)
        self.assertNotIn('href="../', html)
        self.assertNotIn('href="a\\b', html)
        self.assertNotIn('href="a\nb', html)
        self.assertIn('href="ok.json" download', html)
        self.assertTrue(html.endswith("</body></html>"))

    def test_review_has_two_categories_and_separate_admission_filter(self):
        rows = [
            {"name": "聚合样本", "id": "agg", "owner": "aggregator",
             "admission": {"eligible": True, "reason": "结构解析通过", "required_stages": ["config"]}},
            {"name": "自动样本", "id": "auto", "owner": "automatic",
             "admission": {"eligible": False, "reason": "媒体检测超时"}},
            {"name": "缺少证据", "id": "missing", "owner": "automatic", "status": "历史通过"},
        ]
        html = render_source_review({"inventory": rows})
        self.assertIn('<option value="aggregator">聚合站</option>', html)
        self.assertIn('<option value="automatic">自动获取</option>', html)
        for owner in ("user", "assistant", "both", "unknown"):
            self.assertNotIn('<option value="' + owner + '">', html)
        self.assertIn('<select id="admission">', html)
        self.assertEqual(html.count('data-admission="accepted"'), 1)
        self.assertEqual(html.count('data-admission="rejected"'), 2)
        self.assertIn("媒体检测超时", html)
        self.assertIn("缺少当前准入检测证据", html)
        self.assertIn("已纳入 1 项", html)
        self.assertNotIn('<section id="validation">', html)
        self.assertNotIn("双方来源均出现", html)

    def test_large_catalog_keeps_only_first_page_in_live_table(self):
        rows = [{"id": str(index), "name": "来源 " + str(index), "owner": "aggregator"}
                for index in range(205)]
        html = render_source_review({"inventory": rows})
        first, rest = html.split('<template id="inventory-rest">', 1)
        self.assertEqual(first.count("<tr data-inventory"), 100)
        self.assertEqual(rest.count("<tr data-inventory"), 105)
        self.assertIn('id="previous-page"', html)
        self.assertIn('id="next-page"', html)
        self.assertIn("台账共 205 项", html)

    def test_historical_section_only_appears_when_it_has_records(self):
        html = render_source_review({"native": [{"name": "历史站", "round_1": "pass"}]})
        self.assertIn('<section id="validation">', html)
        self.assertIn("历史播放检测 · 2026-12-09", html)


if __name__ == "__main__":
    unittest.main()
