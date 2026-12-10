from pathlib import Path
import shutil
import unittest
import uuid
from unittest.mock import patch

import yaml

from livevideo.registry import load_registry


def source(**changes):
    value = {"id": "sample_live", "name": "示例直播", "kind": "live_m3u",
             "url": "https://example.org/live.m3u", "allowed_hosts": ["EXAMPLE.org"],
             "publication": "adapted", "redistribution": "permitted"}
    value.update(changes)
    return value


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(".work/tests") / ("registry-" + uuid.uuid4().hex)
        self.directory.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.directory)

    def write(self, filename, value):
        (self.directory / filename).write_text(yaml.safe_dump(value, allow_unicode=True), encoding="utf-8")

    def load_source(self, value):
        self.write("sources.yaml", {"schema_version": 1, "sources": [value]})
        return load_registry(self.directory)

    def test_valid_registry_normalizes_whitelist_without_network_requests(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("登记阶段不发网络请求")):
            registry = self.load_source(source())
        item = registry["sources"][0]
        self.assertEqual(item["allowed_hosts"], ["example.org"])
        self.assertEqual(item["media_allowed_hosts"], [])
        self.assertEqual(item["media_allowed_ports"], [80, 443])
        self.assertEqual(item["network_profiles"], ["local-public"])
        self.assertEqual(registry["policy"]["health"]["fail_threshold"], 3)
        self.assertEqual(item["source_category"], "automatic")
        self.assertEqual(item["source_origin"], item["url"])

    def test_source_categories_and_aggregator_origin_are_validated(self):
        item = self.load_source(source(source_category="aggregator"))["sources"][0]
        self.assertEqual(item["source_origin"], "https://0.12yue.de5.net/")
        for changes in ({"source_category": "both"}, {"source_category": []},
                        {"source_category": "aggregator", "source_origin": "https://other.example/"},
                        {"source_origin": "https://example.org/?token=private"},
                        {"source_origin": "javascript:alert(1)"}, {"source_origin": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load_source(source(**changes))

    def test_duplicate_endpoints_prefer_aggregator_regardless_of_priority_and_order(self):
        automatic = source(id="auto_source", url="https://example.org/live.m3u/", priority=100)
        aggregator = source(id="aggregator_source", source_category="aggregator", priority=1)
        for entries in ([automatic, aggregator], [aggregator, automatic]):
            self.write("sources.yaml", {"schema_version": 1, "sources": entries})
            value = load_registry(self.directory)
            self.assertEqual([item["id"] for item in value["sources"]], ["aggregator_source"])
            self.assertEqual(value["source_duplicates"][0]["preferred_source_id"], "aggregator_source")
        self.write("sources.yaml", {"schema_version": 1, "sources": [aggregator, source(id="other", url="http://example.org/live.m3u")]})
        self.assertEqual(len(load_registry(self.directory)["sources"]), 2)

    def test_unknown_fields_and_duplicate_ids_are_rejected(self):
        for item in (source(secret="token"), source(validation={"unknown": True})):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.load_source(item)
        self.write("sources.yaml", {"schema_version": 1, "sources": [source(), source()]})
        with self.assertRaisesRegex(ValueError, "重复"):
            load_registry(self.directory)

    def test_public_source_must_match_exact_whitelisted_host(self):
        with self.assertRaisesRegex(ValueError, "allowed_hosts"):
            self.load_source(source(allowed_hosts=["other.example.org"]))
        for host in ("*.example.org", "https://example.org", "example.org:443", "example..org", "-example.org", "example.org.", "127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "localhost"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                self.load_source(source(allowed_hosts=[host]))

    def test_source_url_credentials_private_parameters_and_invalid_types_are_rejected(self):
        for url in (None, ["https://example.org"], "https://" + "user" + ":" + "pass" + "@example.org/list",
                    "https://@example.org/list", "https://example.org/list?token=private",
                    "https://example.org/list#secret", "file:///list", "https://example.org:8080/list",
                    "https://example.org:invalid/list", "https://example.org/line\nbreak"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.load_source(source(url=url))

    def test_malformed_validation_and_boolean_limits_are_rejected_as_configuration_errors(self):
        for changes in ({"validation": []}, {"validation": None}, {"validation": {"config": "true"}},
                        {"validation": {"sample_keyword": []}}, {"limit_entries": True},
                        {"media_allowed_hosts": "example.org"}, {"network_profiles": []},
                        {"kind": []}, {"publication": []}, {"redistribution": []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load_source(source(**changes))

    def test_adapted_and_snapshot_sources_require_redistribution_permission(self):
        for publication in ("adapted", "snapshot"):
            with self.subTest(publication=publication), self.assertRaisesRegex(ValueError, "许可"):
                self.load_source(source(publication=publication, redistribution="reference_only"))
        self.load_source(source(publication="reference", redistribution="reference_only"))

    def test_media_ports_are_explicit_sorted_and_do_not_change_config_url_rules(self):
        item = self.load_source(source(media_allowed_ports=[8080, 443, 80]))["sources"][0]
        self.assertEqual(item["media_allowed_ports"], [80, 443, 8080])
        with self.assertRaises(ValueError):
            self.load_source(source(url="https://example.org:8080/list", media_allowed_ports=[8080]))
        for ports in (None, 8080, "8080", [], [True], [0], [65536], [-1], [80.0], ["8080"], [80, 80], list(range(1, 102))):
            with self.subTest(ports=ports), self.assertRaisesRegex(ValueError, "media_allowed_ports"):
                self.load_source(source(media_allowed_ports=ports))

    def test_include_channels_accepts_exact_names_and_epg_ids(self):
        selected = ["CCTV-1", "CCTV1.cn"]
        self.assertEqual(self.load_source(source(include_channels=selected))["sources"][0]["include_channels"], selected)
        self.assertNotIn("include_channels", self.load_source(source())["sources"][0])

    def test_include_channels_rejects_malformed_and_duplicate_values(self):
        for selected in (None, "CCTV-1", {}, [], [""], [" "], ["CCTV-1 "], ["CCTV-1\n"],
                         [1], [True], [["CCTV-1"]], ["CCTV-1", "CCTV-1"], [str(i) for i in range(201)]):
            with self.subTest(selected=selected), self.assertRaisesRegex(ValueError, "include_channels"):
                self.load_source(source(include_channels=selected))

    def test_policy_rejects_unknown_nonfinite_and_boolean_values(self):
        for custom in ({"schema_version": 1, "unknown": True},
                       {"schema_version": 1, "limits": {"config_max_bytes": float("inf")}},
                       {"schema_version": 1, "health": {"config_ttl_seconds": float("nan")}},
                       {"schema_version": 1, "health": {"fail_threshold": True}},
                       {"schema_version": 1, "publication": {"reject_drop_ratio_above": 1}}):
            self.write("policy.yaml", custom)
            with self.subTest(custom=custom), self.assertRaises(ValueError):
                self.load_source(source())

    def test_schema_and_auxiliary_container_shapes_are_validated(self):
        self.write("sources.yaml", {"schema_version": True, "sources": [source()]})
        with self.assertRaises(ValueError):
            load_registry(self.directory)
        self.load_source(source())
        for filename, value in (("clients.yaml", {"schema_version": 1, "profiles": {}}),
                                ("channels.yaml", {"schema_version": 1, "aliases": []})):
            self.write(filename, value)
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                load_registry(self.directory)
            (self.directory / filename).unlink()

    def test_malformed_and_oversized_yaml_are_rejected(self):
        (self.directory / "sources.yaml").write_text("sources: [\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_registry(self.directory)
        (self.directory / "sources.yaml").write_bytes(b"x" * (1024 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, "过大"):
            load_registry(self.directory)


if __name__ == "__main__":
    unittest.main()
