import unittest

from livevideo.normalize import merge_live, normalize_live, normalize_vod


class VodNormalizeTests(unittest.TestCase):
    def setUp(self):
        self.source = {"id": "one", "publication": "adapted"}
        self.base = "https://example.com/config/main.json"

    def test_relative_dependencies_namespace_and_rule_text(self):
        config = {"spider": "../jar/spider.jar;md5;123", "sites": [
            {"key": "web", "name": "网页", "type": 3, "api": "csp_Web", "ext": "class:.item&&Text"},
            {"key": "api", "type": 1, "api": "../api.php", "ext": {"web_url": "./site.json", "selector": "body&&Text"}},
        ]}
        result = normalize_vod(config, self.source, self.base)
        first, second = result["sites"]
        self.assertEqual(first["client_config"]["key"], "one__web")
        self.assertEqual(first["client_config"]["api"], "csp_Web")
        self.assertEqual(first["client_config"]["ext"], "class:.item&&Text")
        self.assertEqual(first["client_config"]["jar"], "https://example.com/jar/spider.jar;md5;123")
        self.assertEqual(first["merge_mode"], "independent")
        self.assertEqual(first["supported_stages"], ["config"])
        self.assertEqual(second["client_config"]["api"], "https://example.com/api.php")
        self.assertEqual(second["client_config"]["ext"]["web_url"], "https://example.com/config/site.json")
        self.assertEqual(second["client_config"]["ext"]["selector"], "body&&Text")
        self.assertEqual(second["merge_mode"], "unified")
        self.assertEqual(config["sites"][1]["api"], "../api.php")

    def test_global_rules_block_unified_without_losing_original_context(self):
        config = {"rules": [{"host": "example.com"}], "parses": [{"name": "解析", "url": "https://parser.example/"}], "sites": [{"key": "api", "type": 1, "api": "./api.php"}]}
        result = normalize_vod(config, self.source, self.base)
        self.assertEqual(result["sites"][0]["merge_mode"], "independent")
        self.assertEqual(result["independent_config"]["rules"], config["rules"])
        self.assertEqual(result["independent_config"]["parses"], config["parses"])

    def test_duplicate_keys_do_not_silently_enter_unified(self):
        result = normalize_vod({"sites": [{"key": "a", "type": 1, "api": "https://a.test/"}, {"key": "a", "type": 1, "api": "https://b.test/"}]}, self.source, self.base)
        self.assertEqual(len(result["sites"]), 1)
        self.assertTrue(any(issue["code"] == "duplicate_site_key" for issue in result["merge_issues"]))

    def test_custom_ext_text_semantic_preserves_path_like_rule(self):
        config = {"sites": [{"key": "a", "type": 3, "api": "./spider.js", "ext": "../rule.json"}]}
        result = normalize_vod(config, {**self.source, "ext_semantics": "text"}, self.base)
        self.assertEqual(result["sites"][0]["client_config"]["ext"], "../rule.json")
        self.assertEqual(result["sites"][0]["client_config"]["api"], "https://example.com/config/spider.js")

    def test_relative_live_jar_is_resolved_against_source_config(self):
        config = {"sites": [], "lives": [{"name": "新闻", "url": "./news.m3u", "jar": "./fm.jar"}]}
        result = normalize_vod(config, self.source, self.base)
        self.assertEqual(result["independent_config"]["lives"][0]["url"], "https://example.com/config/news.m3u")
        self.assertEqual(result["independent_config"]["lives"][0]["jar"], "https://example.com/config/fm.jar")
        self.assertEqual(config["lives"][0]["jar"], "./fm.jar")


class LiveNormalizeTests(unittest.TestCase):
    def source(self, source_id="one", **extra):
        return {"id": source_id, "kind": "live_m3u", "network_profiles": ["cloud-public"], "priority": 50, **extra}

    def test_m3u_attributes_headers_and_signed_url_preserved(self):
        text = """#EXTM3U
#EXTINF:-1 tvg-id="news.cn" tvg-logo="https://img.test/a,b.png" group-title="新闻",新闻频道
#EXTVLCOPT:http-user-agent=Test/1.0
#EXTVLCOPT:http-referrer=https://site.test/
https://cdn.test/a.m3u8?token=A%2FB&b=2&a=1
"""
        result = normalize_live(text, self.source(), "https://example.com/list.m3u")
        self.assertEqual(result["channels"][0]["name"], "新闻频道")
        self.assertEqual(result["channels"][0]["group"], "新闻")
        self.assertEqual(result["channels"][0]["logo"], "https://img.test/a,b.png")
        line = result["lines"][0]
        self.assertEqual(line["url"], "https://cdn.test/a.m3u8?token=A%2FB&b=2&a=1")
        self.assertEqual(line["headers"], {"User-Agent": "Test/1.0", "Referer": "https://site.test/"})
        self.assertEqual(line["protocol"], "hls")

    def test_cross_source_merge_preserves_provenance_and_distinct_tokens(self):
        one = normalize_live("#EXTM3U\n#EXTINF:-1 tvg-id=\"a\",台\nhttps://cdn.test/a.m3u8?token=a\n", self.source("one"), "https://example.com/list.m3u")
        two = normalize_live("#EXTM3U\n#EXTINF:-1 tvg-id=\"a\",台\nhttps://cdn.test/a.m3u8?token=a\n#EXTINF:-1 tvg-id=\"a\",台\nhttps://cdn.test/a.m3u8?token=b\n", self.source("two", priority=80), "https://example.com/list.m3u")
        result = merge_live([one, two])
        self.assertEqual(len(result["channels"]), 1)
        self.assertEqual(len(result["lines"]), 2)
        shared = next(line for line in result["lines"] if line["url"].endswith("token=a"))
        self.assertEqual(shared["source_ids"], ["one", "two"])
        self.assertEqual(shared["priority"], 80)

    def test_headers_and_regional_identity_not_collapsed(self):
        text = "#EXTM3U\n#EXTINF:-1 tvg-id=\"a.us\",新闻\nhttps://cdn.test/a.m3u8|User-Agent=One\n#EXTINF:-1 tvg-id=\"a.cn\",新闻\nhttps://cdn.test/a.m3u8|User-Agent=Two\n"
        result = normalize_live(text, self.source(), "https://example.com/list.m3u")
        self.assertEqual(len(result["channels"]), 2)
        self.assertEqual(len(result["lines"]), 2)

    def test_txt_multiline_and_relative_url(self):
        result = normalize_live("新闻,#genre#\n示例,https://a.test/1.m3u8#https://b.test/2.m3u8\n其他,./3.ts\n", self.source(kind="live_txt"), "https://example.com/list.txt")
        self.assertEqual(len(result["channels"]), 2)
        self.assertEqual(len(result["lines"]), 3)
        self.assertTrue(any(line["url"] == "https://example.com/3.ts" for line in result["lines"]))

    def test_no_arbitrary_name_only_region_merge(self):
        one = normalize_live("新闻,https://cdn.test/a.ts", self.source("one", kind="live_txt", region="US"), "https://example.com/list.txt")
        two = normalize_live("新闻,https://cdn.test/a.ts", self.source("two", kind="live_txt", region="CN"), "https://example.com/list.txt")
        self.assertEqual(len(merge_live([one, two])["channels"]), 2)

    def test_empty_hls_media_playlist_is_not_channel_list(self):
        result = normalize_live("#EXTM3U\n#EXT-X-TARGETDURATION:10\nsegment.ts", self.source(), "https://example.com/a.m3u8")
        self.assertEqual(result["lines"], [])
        self.assertEqual(result["issues"][-1]["code"], "empty_playlist")

    def test_invalid_header_does_not_silently_generate_broken_line(self):
        text = "#EXTM3U\n#EXTINF:-1,新闻\n#EXTHTTP:{\"User-Agent\":\"Bad\\r\\nInjected: yes\"}\nhttps://cdn.test/a.m3u8"
        result = normalize_live(text, self.source(), "https://example.com/list.m3u")
        self.assertEqual(result["lines"], [])
        self.assertTrue(any(issue["code"] == "invalid_headers" for issue in result["issues"]))

    def test_unexpanded_network_placeholder_is_not_a_public_line(self):
        result = normalize_live("#EXTM3U\n#EXTINF:-1,新闻\nhttp://{{IP}}/index.m3u8", self.source(), "https://example.com/list.m3u")
        self.assertEqual(result["lines"], [])
        self.assertTrue(any(issue["code"] == "invalid_url" for issue in result["issues"]))


if __name__ == "__main__":
    unittest.main()
