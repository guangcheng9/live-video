"""Subscription UI refuses stale recommendations and keeps source data inert."""
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import shutil
import subprocess
import unittest

from livevideo.subscription_page import render_subscription_page


class PageParser(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.buttons = []
        self.payload = ""
        self.in_payload = False
        self.tags = []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "button":
            self.buttons.append(attrs)
        self.in_payload = tag == "script" and attrs.get("id") == "catalog-data"

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_payload = False

    def handle_data(self, value):
        if self.in_payload:
            self.payload += value


class SubscriptionPageTests(unittest.TestCase):
    def data(self):
        now = datetime.now(timezone.utc)
        return {"schema_version": 2, "generated_at": now.isoformat(),
                "network": "cloud-public", "valid_until": (now + timedelta(hours=1)).isoformat(),
                "counts": {"vod": 2, "live": 7, "failed": 3, "pending": 8, "unsupported": 5},
                "subscriptions": [{"id": "single", "name": "综合单仓", "kind": "single",
                                   "url": "https://example.com/box.json", "count": 2,
                                   "description": "合并两类来源的通过项"}],
                "originals": [], "candidates": [], "discovery": {"paths": []}}

    def test_current_nonempty_subscription_has_enabled_copy(self):
        parsed = PageParser(render_subscription_page(self.data()))
        copy = next(button for button in parsed.buttons if button.get("data-copy"))
        self.assertEqual(copy["data-copy"], "https://example.com/box.json")
        self.assertNotIn("disabled", copy)
        self.assertIn("data-expiry", copy)

    def test_expired_empty_missing_deadline_and_bad_url_cannot_be_copied(self):
        for mode in ("expired", "empty", "no_deadline", "bad_url"):
            with self.subTest(mode=mode):
                data = self.data()
                if mode == "expired":
                    data["valid_until"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
                elif mode == "empty":
                    data["subscriptions"][0]["count"] = 0
                elif mode == "no_deadline":
                    data.pop("valid_until")
                else:
                    data["subscriptions"][0]["url"] = "javascript:alert(1)"
                parsed = PageParser(render_subscription_page(data))
                copies = [button for button in parsed.buttons if "data-copy" in button]
                self.assertTrue(copies)
                self.assertTrue(all("disabled" in button for button in copies))

    def test_untrusted_source_text_and_script_terminator_are_inert(self):
        data = self.data()
        attack = '</script><img src=x onerror=alert(1)>\u2028&'
        data["subscriptions"][0]["name"] = attack
        data["candidates"] = [{"id": "attack", "name": attack, "kind": "vod",
                               "url": "javascript:alert(2)", "reason": attack, "status": "failed"}]
        page = render_subscription_page(data)
        parsed = PageParser(page)
        self.assertFalse(any(tag == "img" for tag, _ in parsed.tags))
        self.assertNotIn(attack, page)
        payload = json.loads(parsed.payload)
        self.assertEqual(payload["candidates"][0]["name"], attack)
        self.assertEqual(payload["candidates"][0]["url"], "")
        self.assertIn(r"\u003c/script\u003e", parsed.payload)

    def test_large_catalog_stays_out_of_first_document(self):
        data = self.data()
        data["candidates_url"] = "candidate-index.json"
        data["candidates"] = [{"id": str(index), "name": "频道" + str(index), "kind": "live",
                               "status": "pending", "url": "https://example.com/live/" + str(index)}
                              for index in range(40000)]
        page = render_subscription_page(data)
        payload = json.loads(PageParser(page).payload)
        self.assertLessEqual(len(payload["candidates"]), 100)
        self.assertEqual(payload["candidate_count"], 40000)
        self.assertEqual(payload["candidates_url"], "candidate-index.json")
        self.assertLess(len(page.encode("utf-8")), 200000)

    def test_original_structure_is_preserved_with_failure_reason(self):
        data = self.data()
        data["originals"] = [{"id": "origin", "name": "原始聚合配置", "kind": "config",
                              "url": "https://example.com/original.json", "status": "structure",
                              "reason": "插件待适配；内部节目尚未完成播放检测", "total": 20, "passed": 0}]
        payload = json.loads(PageParser(render_subscription_page(data)).payload)
        self.assertEqual(payload["originals"][0]["status"], "structure")
        self.assertIn("待适配", payload["originals"][0]["reason"])
        self.assertEqual(payload["originals"][0]["url"], "https://example.com/original.json")

    def test_copy_fallback_and_lazy_index_failure_are_accessible(self):
        page = render_subscription_page(self.data())
        tags = PageParser(page).tags
        ids = {attrs.get("id"): (tag, attrs) for tag, attrs in tags if attrs.get("id")}
        self.assertEqual(ids["copy-value"][0], "textarea")
        self.assertIn("readonly", ids["copy-value"][1])
        self.assertEqual(ids["copy-status"][1]["role"], "status")
        self.assertEqual(ids["index-status"][1]["aria-live"], "polite")
        self.assertIn("index-retry", ids)
        self.assertIn("audit.html", page)
        self.assertIn("config/source-discovery.json", page)

    def test_original_copy_evidence_and_stage_error_code_are_preserved(self):
        data = self.data()
        data["originals"] = [{"id": "original", "name": "原始配置", "kind": "config",
                              "url": "https://example.com/original.json", "status": "partial",
                              "accessible": True, "error_code": None, "checked_at": data["generated_at"],
                              "total": 12, "passed": 2}]
        data["candidates"] = [{"id": "failed", "name": "失败接口", "kind": "vod",
                               "status": "failed", "stages": {"media": {"result": "fail",
                                                                      "error_code": "fetch_timeout"}}}]
        page = render_subscription_page(data)
        payload = json.loads(PageParser(page).payload)
        self.assertTrue(payload["originals"][0]["accessible"])
        self.assertEqual(payload["originals"][0]["error_code"], None)
        self.assertEqual(payload["originals"][0]["checked_at"], data["generated_at"])
        self.assertEqual(payload["candidates"][0]["stages"]["media"]["error_code"], "fetch_timeout")
        self.assertIn("请求超时", page)

    @unittest.skipUnless(shutil.which("node"), "Node is needed to exercise the browser evidence guards")
    def test_browser_original_copy_requires_fresh_parsed_container(self):
        page = render_subscription_page(self.data())
        script = page.split("function fresh(value)", 1)[1].split("function date(value)", 1)[0]
        script = "function fresh(value)" + script
        fixture = r'''
const assert=require('node:assert/strict');
const catalog={valid_until:new Date(Date.now()+3600000).toISOString()};
const base={kind:'config',status:'partial',accessible:true,total:8,passed:2,checked_at:new Date().toISOString()};
assert.equal(originalAccessible(base),true);
assert.equal(originalStatus(base),'structure');
for(const changed of [{accessible:false},{error_code:'invalid_json'},{total:0},{kind:'vod'},
                       {checked_at:new Date(Date.now()-86400001).toISOString()}]){
 assert.equal(originalAccessible({...base,...changed}),false,JSON.stringify(changed));
}
assert.equal(originalStatus({...base,status:'failed'}),'failed');
assert.equal(originalStatus({...base,status:'passed',passed:8}),'passed');
assert.equal(originalStatus({...base,status:'passed',passed:8,valid_until:new Date(Date.now()-1).toISOString()}),'expired');
'''
        completed = subprocess.run([shutil.which("node"), "-e", script + fixture],
                                   capture_output=True, text=True, timeout=20)
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
