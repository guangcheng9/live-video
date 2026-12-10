"""Source ownership, resource identity, and evidence must agree before admission."""
from copy import deepcopy
import unittest

from livevideo.source_catalog import (LIVE_STAGES, NATIVE_STAGES, assess_admission,
                                      canonical_url, merge_sources, resource_key)


NOW = "2026-12-10T08:00:00+00:00"
FRESH = "2026-12-10T07:00:00Z"


class SourceCatalogTests(unittest.TestCase):
    def row(self, identifier, url, **extra):
        return {"id": identifier, "name": identifier, "urls": [url], "kind_group": "api", **extra}

    def validation(self, stages=NATIVE_STAGES):
        return {"result": "pass", "checked_at": FRESH, "stages": {stage: "pass" for stage in stages}}

    def test_url_normalization_preserves_semantic_differences(self):
        self.assertEqual(canonical_url("HTTPS://API.Example:443/api.php/provide/vod/?z=2&ac=list&a=1#part"),
                         "https://api.example/api.php/provide/vod?a=1&z=2")
        for left, right in [("http://api.example/vod", "https://api.example/vod"),
                            ("https://api.example/Vod", "https://api.example/vod"),
                            ("https://api.example/api?ac=list", "https://api.example/api"),
                            ("https://api.example/provide/vodextra?ac=list", "https://api.example/provide/vodextra"),
                            ("https://api.example/provide/vod?token=a", "https://api.example/provide/vod?token=b")]:
            self.assertNotEqual(canonical_url(left), canonical_url(right))

    def test_invalid_urls_cannot_become_resource_aliases(self):
        credential_url = "https://user:secret" + "@" + "example.com/"
        for url in ("javascript:alert(1)", credential_url, "https://example.com/a b", "https://example.com:bad/"):
            with self.assertRaises(ValueError):
                canonical_url(url)

    def test_aggregator_wins_and_preserves_both_discovery_records(self):
        primary = self.row("directory", "https://api.example/provide/vod/", validation={"result": "pass", "complete": True, "schema_valid": True})
        discovered = self.row("assistant", "https://API.example:443/provide/vod?ac=list", validation=self.validation())
        original = deepcopy([primary, discovered])
        merged = merge_sources([primary], [discovered])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["id"], "directory")
        self.assertEqual(merged[0]["owner"], "aggregator")
        self.assertEqual(merged[0]["source_category_label"], "聚合站")
        self.assertEqual(merged[0]["discovery_channels"], ["aggregator", "automatic"])
        self.assertEqual(len(merged[0]["discovery_evidence"]), 2)
        self.assertEqual(merged[0]["duplicate_count"], 1)
        self.assertTrue(merged[0]["admission"]["eligible"])
        self.assertEqual([primary, discovered], original)

    def test_automatic_matches_unambiguous_aggregator_mirror(self):
        directory = self.row("directory", "https://primary.example/main.json")
        directory["urls"].append("https://mirror.example/main.json")
        merged = merge_sources([directory], [self.row("found", "https://mirror.example/main.json")])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["owner"], "aggregator")

    def test_alias_overlap_does_not_transitively_union_directory_groups(self):
        first = self.row("first", "https://one.example/config")
        first["urls"].append("https://shared.example/config")
        second = self.row("second", "https://two.example/config")
        second["urls"].extend(["https://shared.example/config", "https://last.example/config"])
        ambiguous = self.row("ambiguous", "https://shared.example/config")
        merged = merge_sources([first, second], [ambiguous])
        self.assertEqual(len(merged), 2)
        self.assertEqual([row["id"] for row in merged], ["first", "second"])
        self.assertTrue(all(row["owner"] == "aggregator" for row in merged))
        record = next(evidence for row in merged for evidence in row["discovery_evidence"] if evidence["id"] == "ambiguous")
        self.assertEqual(set(record["matched_aggregator_ids"]), {"first", "second"})

    def test_duplicate_aggregator_evidence_registers_additional_declared_mirrors(self):
        first = self.row("first", "https://primary.example/config")
        first["urls"].append("https://mirror-one.example/config")
        second = self.row("second", "https://primary.example/config")
        second["urls"].append("https://mirror-two.example/config")
        merged = merge_sources([first, second], [self.row("found", "https://mirror-two.example/config")])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["owner"], "aggregator")
        self.assertEqual(set(merged[0]["merged_ids"]), {"first", "second", "found"})

    def test_automatic_aliases_do_not_expand_aggregator_mirror_identity(self):
        directory = self.row("directory", "https://primary.example/config")
        found = self.row("found", "https://primary.example/config")
        found["urls"].append("https://unrelated.example/config")
        unrelated = self.row("unrelated", "https://unrelated.example/config")
        merged = merge_sources([directory], [found, unrelated])
        self.assertEqual(len(merged), 2)
        self.assertEqual([row["owner"] for row in merged], ["aggregator", "automatic"])

    def test_same_plugin_identifier_with_different_dependencies_is_distinct(self):
        base = {"api": "csp_XPath", "type": 3, "ext": "https://one.example/rule.json", "config_spider": "https://jar.example/spider.jar"}
        keys = {resource_key(base), resource_key({**base, "ext": "https://two.example/rule.json"}),
                resource_key({**base, "jar": "https://jar.example/custom.jar"}),
                resource_key({**base, "config_spider": "https://jar.example/other.jar"})}
        self.assertEqual(len(keys), 4)
        self.assertEqual(resource_key(base), resource_key({**base, "name": "other display name"}))

    def test_type4_rule_parameters_are_part_of_identity(self):
        api = "https://adapter.example/api"
        first = self.row("first", api, api=api, type="4", ext={"site": "one", "rule": "a"}, config_spider="https://jar.example/spider.jar")
        second = self.row("second", api, api=api, type="4", ext={"site": "two", "rule": "a"}, config_spider="https://jar.example/spider.jar")
        duplicate = {**first, "id": "duplicate", "ext": {"rule": "a", "site": "one"}}
        merged = merge_sources([first, second, duplicate], [])
        self.assertEqual(len(merged), 2)
        self.assertEqual(set(merged[0]["merged_ids"]), {"first", "duplicate"})
        self.assertNotEqual(resource_key(first), resource_key({**first, "config_spider": "https://jar.example/other.jar"}))

    def test_plain_native_type1_endpoint_still_matches_automatic_url(self):
        directory = self.row("directory", "https://api.example/provide/vod/", api="https://api.example/provide/vod/", type="1")
        automatic = self.row("found", "https://api.example/provide/vod?ac=list")
        merged = merge_sources([directory], [automatic])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["owner"], "aggregator")
        for ext in (None, "", "  ", {}, []):
            self.assertEqual(resource_key({**directory, "type": "4", "ext": ext}), resource_key(directory))

    def test_invalid_aggregation_parse_never_inherits_automatic_playback_pass(self):
        url = "https://api.example/provide/vod"
        merged = merge_sources([self.row("directory", url, validation={"result": "fail"})],
                               [self.row("found", url, validation=self.validation())])
        self.assertFalse(merged[0]["admission"]["eligible"])
        self.assertEqual(merged[0]["validation"]["result"], "fail")

    def test_complete_aggregation_parse_replaces_incomplete_duplicate_evidence(self):
        url = "https://api.example/provide/vod"
        merged = merge_sources([self.row("bad", url), self.row("good", url, validation={"result": "pass", "complete": True, "schema_valid": True})], [])
        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0]["admission"]["eligible"])
        self.assertEqual(len(merged[0]["discovery_evidence"]), 2)

    def test_successful_duplicate_keeps_snapshot_and_validation_together(self):
        url = "https://config.example/main.json"
        failed = self.row("stable", url, name="original", kind_group="config",
                          validation={"result": "fail"}, status="failed", reason="timeout")
        successful = self.row("working", url, name="alternate", kind_group="config", snapshot="snapshots/good.json",
                              test_time=FRESH, status="parsed", reason="complete parse",
                              validation={"result": "pass", "complete": True, "schema_valid": True, "sha256": "good-digest"})
        merged = merge_sources([failed, successful], [])[0]
        self.assertEqual(merged["id"], "stable")
        self.assertEqual(merged["name"], "original")
        self.assertEqual(merged["snapshot"], "snapshots/good.json")
        self.assertEqual(merged["validation"]["sha256"], "good-digest")
        self.assertEqual((merged["test_time"], merged["status"], merged["reason"]), (FRESH, "parsed", "complete parse"))
        self.assertTrue(merged["admission"]["eligible"])
        self.assertEqual(len(merged["discovery_evidence"]), 2)

    def test_aggregation_requires_complete_parse_and_schema(self):
        for validation in ({}, {"result": "pass"}, {"result": "pass", "complete": True},
                           {"result": "pass", "complete": True, "schema_valid": False}):
            self.assertFalse(assess_admission({"owner": "aggregator", "validation": validation})["eligible"])
        self.assertTrue(assess_admission({"owner": "aggregator", "validation": {"result": "pass", "complete": True, "schema_valid": True}})["eligible"])

    def test_native_requires_all_current_access_function_and_media_evidence(self):
        row = {"owner": "automatic", "kind_group": "api", "validation": self.validation()}
        self.assertTrue(assess_admission(row, now=NOW)["eligible"])
        row["validation"]["stages"].pop("decode")
        result = assess_admission(row, now=NOW)
        self.assertFalse(result["eligible"])
        self.assertIn("decode", result["reason"])
        row["validation"]["stages"]["decode"] = "fail"
        self.assertFalse(assess_admission(row, now=NOW)["eligible"])

    def test_stale_missing_or_future_media_evidence_is_not_current(self):
        for timestamp in ("2026-12-08T07:00:00Z", None, "2026-12-10T09:00:00Z", "2026-12-10T07:00:00"):
            row = {"owner": "automatic", "kind_group": "api", "validation": self.validation()}
            row["validation"]["stages"]["media"] = {"result": "pass", "checked_at": timestamp}
            self.assertFalse(assess_admission(row, now=NOW)["eligible"])

    def test_live_requires_reachability_and_decode_not_only_a_readable_playlist(self):
        row = {"owner": "automatic", "kind_group": "live", "validation": self.validation(LIVE_STAGES)}
        self.assertTrue(assess_admission(row, now=NOW)["eligible"])
        row["validation"]["stages"]["reachability"] = "unsupported"
        self.assertFalse(assess_admission(row, now=NOW)["eligible"])
        row["validation"] = self.validation(NATIVE_STAGES)
        self.assertFalse(assess_admission(row, now=NOW)["eligible"])

    def test_project_references_and_wrong_categories_cannot_be_playable(self):
        for owner, kind in (("automatic", "other"), ("automatic", "config"), ("both", "api")):
            self.assertFalse(assess_admission({"owner": owner, "kind_group": kind, "validation": self.validation()}, now=NOW)["eligible"])

    def test_explicit_failed_run_overrides_individual_stage_passes(self):
        validation = self.validation()
        validation["result"] = "fail"
        self.assertFalse(assess_admission({"owner": "automatic", "kind_group": "api", "validation": validation}, now=NOW)["eligible"])

    def test_newest_automatic_attempt_wins_even_when_it_failed(self):
        url = "https://api.example/provide/vod"
        old = self.validation()
        old["checked_at"] = "2026-12-09T00:00:00Z"
        current = self.validation()
        newer = self.validation()
        newer["checked_at"] = "2026-12-10T07:30:00Z"
        newer["stages"]["decode"] = "fail"
        merged = merge_sources([], [self.row("old", url, validation=old), self.row("current", url, validation=current), self.row("newer", url, validation=newer)])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["validation"], newer)
        self.assertFalse(assess_admission(merged[0], now=NOW)["eligible"])


if __name__ == "__main__":
    unittest.main()
