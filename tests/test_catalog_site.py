"""Published catalog packages keep provenance, admission, and hashes intact."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import importlib.util
from io import BytesIO, StringIO
import json
from pathlib import Path
from urllib.error import HTTPError
import shutil
import stat
import sys
import unittest
from unittest.mock import call, patch
from uuid import uuid4
from zipfile import ZipFile, ZipInfo

from livevideo.source_catalog import LIVE_STAGES, NATIVE_STAGES

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location("catalog_site_under_test", ROOT / "scripts/catalog_site.py")
site = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(site)
PUBLIC = "https://guangcheng9.github.io/live-video/"
ASSET = "https://github.com/guangcheng9/live-video/releases/download/catalog-test/catalog.zip"


class CatalogSiteTests(unittest.TestCase):
    def setUp(self):
        self.parent = ROOT / ".work" / "test-temp"
        self.work = self.parent / ("catalog-site-" + uuid4().hex)
        self.catalog = self.work / "catalog"
        self.output = self.work / "site"
        (self.catalog / "configs").mkdir(parents=True)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.work.resolve().relative_to(self.parent.resolve())
        shutil.rmtree(self.work)

    def catalog_data(self, *, stale=False):
        raw = json.dumps({"sites": [{"key": "agg", "name": "聚合源", "type": 1,
                                      "api": "https://aggregate-api.example/"}]}, ensure_ascii=False).encode()
        (self.catalog / "configs/aggregate.json").write_bytes(raw)
        checked = (datetime.now(timezone.utc) - timedelta(days=2 if stale else 0, seconds=10)).isoformat()
        aggregate = {"id": "aggregate", "name": "聚合配置", "owner": "aggregator", "kind_group": "config",
                     "urls": ["https://aggregate.example/box.json"], "snapshot": "configs/aggregate.json",
                     "validation": {"result": "pass", "complete": True, "schema_valid": True,
                                    "sha256": sha256(raw).hexdigest()}}
        automatic = []
        for kind, stages in (("api", NATIVE_STAGES), ("live", LIVE_STAGES)):
            row = {"id": "auto_" + kind, "name": "自动" + kind, "owner": "automatic", "kind_group": kind,
                   "urls": ["https://auto.example/" + kind],
                   "validation": {"checked_at": checked, "result": "pass",
                                  "stages": {stage: {"result": "pass", "checked_at": checked} for stage in stages}}}
            if kind == "live":
                row["line"] = {"line_id": "auto_live", "url": row["urls"][0], "headers": {}}
            automatic.append(row)
        value = {"schema_version": 1, "generated_at": checked, "network": "local-public",
                 "run_id": "local-test", "origin_url": "https://0.12yue.de5.net/",
                 "directory_entries": 1, "expanded_live_urls": 0, "sources": [aggregate, *automatic]}
        (self.catalog / "source-catalog.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        verified = []
        for identifier, name, kind, address, owner in (
            ("agg", "聚合源", "vod", "https://aggregate-api.example/", "aggregator"),
            ("auto_api", "自动api", "vod", "https://auto.example/api", "automatic"),
            ("auto_live", "自动live", "live", "https://auto.example/live", "automatic")):
            required = NATIVE_STAGES if kind == "vod" else LIVE_STAGES
            verified.append({"id": identifier, "name": name, "kind": kind, "url": address,
                             "status": "passed", "checked_at": checked,
                             "valid_until": (datetime.fromisoformat(checked) + timedelta(hours=24)).isoformat(),
                             "stages": {stage: {"result": "pass", "checked_at": checked} for stage in required},
                             "origins": [{"owner": owner, "id": identifier}], "headers": {}})
        (self.catalog / "verified-catalog.json").write_text(json.dumps({
            "schema_version": 2, "network": "local-public", "generated_at": checked,
            "candidates": verified, "originals": []}), encoding="utf-8")
        return value

    def build(self, *, stale=False):
        self.catalog_data(stale=stale)
        with patch("sys.stdout", new_callable=StringIO):
            site.build_site(self.catalog, self.output, PUBLIC)

    def test_build_preserves_local_evidence_network_and_public_aliases(self):
        self.build()
        exported = json.loads((self.output / "verified-catalog.json").read_text(encoding="utf-8"))
        manifest = json.loads((self.output / "catalog-release.json").read_text(encoding="utf-8"))
        self.assertEqual(exported["network"], "local-public")
        self.assertEqual(manifest["network"], "local-public")
        self.assertEqual(manifest["base_url"], PUBLIC)
        for alias, original in (("box.json", "client-box.json"), ("vod.json", "client-box.json")):
            self.assertEqual((self.output / alias).read_bytes(), (self.output / original).read_bytes())
        box = json.loads((self.output / "box.json").read_text(encoding="utf-8"))
        self.assertEqual({row["key"] for row in box["sites"]}, {"verified__agg", "verified__auto_api"})
        self.assertEqual(len(box["sites"]), 2)
        self.assertEqual(box["lives"][0]["url"], PUBLIC + "live.m3u")
        site.verify_site(self.output)

    def test_rebuild_drops_expired_automatic_media_without_redating_it(self):
        self.build(stale=True)
        self.assertEqual(json.loads((self.output / "vod.json").read_text(encoding="utf-8"))["sites"], [])
        self.assertEqual(json.loads((self.output / "single-automatic.json").read_text(encoding="utf-8"))["sites"], [])
        self.assertEqual((self.output / "live.m3u").read_text(encoding="utf-8"), "#EXTM3U\n")
        exported = json.loads((self.output / "verified-catalog.json").read_text(encoding="utf-8"))
        self.assertTrue(all(row["status"] == "pending" for row in exported["candidates"]))

    def test_public_build_marks_report_as_a_publication_build(self):
        self.build()
        review = json.loads((self.output / "subscriptions.json").read_text(encoding="utf-8"))
        page = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertEqual(review["schema_version"], 2)
        self.assertIn("TVBox", page)
        self.assertNotIn("本地报告 · 未推送或发布", page)

    def test_manifest_detects_modified_or_missing_public_files(self):
        self.build()
        target = self.output / "depot.json"
        original = target.read_bytes()
        target.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            site.verify_site(self.output)
        target.write_bytes(original)
        target.unlink()
        with self.assertRaises((ValueError, OSError)):
            site.verify_site(self.output)

    def test_public_verification_compares_every_file_and_requires_the_built_base(self):
        self.build()
        manifest = json.loads((self.output / "catalog-release.json").read_text(encoding="utf-8"))
        responses = {PUBLIC + row["path"]: (self.output / row["path"]).read_bytes()
                     for row in manifest["files"]}
        responses[PUBLIC + "catalog-release.json"] = (self.output / "catalog-release.json").read_bytes()

        def response(request, timeout):
            return BytesIO(responses[request.full_url])

        with patch.object(site, "urlopen", side_effect=response):
            result = site.verify_public(self.output, PUBLIC)
        self.assertEqual(result["public_files_verified"], len(manifest["files"]) + 1)
        self.assertEqual(result["network"], "local-public")
        with patch.object(site, "urlopen", side_effect=response), self.assertRaises(ValueError):
            site.verify_public(self.output, "https://example.com/")
        first = manifest["files"][0]
        responses[PUBLIC + first["path"]] = b"not the published file"
        with patch.object(site, "urlopen", side_effect=response), patch.object(site.time, "sleep") as sleep, self.assertRaises(ValueError):
            site.verify_public(self.output, PUBLIC)
        self.assertEqual(sleep.call_args_list, [call(2), call(4)])

    def test_public_verification_retries_temporary_cdn_errors_with_fresh_requests(self):
        self.build()
        delayed_url = PUBLIC + "catalog-release.json"
        requests = []

        def response(request, timeout):
            if request.full_url == delayed_url:
                requests.append(request)
                if len(requests) == 1:
                    raise HTTPError(delayed_url, 404, "CDN has not propagated", {}, None)
                if len(requests) == 2:
                    return BytesIO(b"old manifest")
            return BytesIO((self.output / request.full_url.removeprefix(PUBLIC)).read_bytes())

        with patch.object(site, "urlopen", side_effect=response), patch.object(site.time, "sleep") as sleep:
            result = site.verify_public(self.output, PUBLIC)
        self.assertGreater(result["public_files_verified"], 1)
        self.assertEqual(len(requests), 3)
        self.assertEqual(len({id(request) for request in requests}), 3)
        self.assertTrue(all(request.get_header("Cache-control") == "no-cache" for request in requests))
        self.assertEqual(sleep.call_args_list, [call(2), call(4)])

    def test_public_verification_rejects_a_manifest_that_never_propagates(self):
        self.build()
        with patch.object(site, "urlopen", side_effect=lambda request, timeout: BytesIO(b"old manifest")) as opened, patch.object(site.time, "sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "catalog-release.json"):
                site.verify_public(self.output, PUBLIC)
        self.assertEqual(opened.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(2), call(4)])

    def test_parsing_evidence_alone_cannot_publish(self):
        self.catalog_data()
        (self.catalog / "verified-catalog.json").unlink()
        with self.assertRaises((ValueError, FileNotFoundError)), patch("sys.stdout", new_callable=StringIO):
            site.build_site(self.catalog, self.output, PUBLIC)

    def test_export_verifier_rejects_external_live_and_escaping_depot_targets(self):
        self.build()
        path = self.output / 'box.json'
        original = path.read_text(encoding='utf-8')
        value = json.loads(original)
        value['lives'][0]['url'] = 'https://unchecked.example/live.m3u'
        path.write_text(json.dumps(value), encoding='utf-8')
        with self.assertRaises(ValueError):
            site._verify_playback_exports(self.output, PUBLIC)
        path.write_text(original, encoding='utf-8')
        depot = self.output / 'depot.json'
        depot.write_text(json.dumps({'urls': [{'name': 'outside', 'url': PUBLIC + '../outside.json'}]}), encoding='utf-8')
        (self.work / 'outside.json').write_text(original, encoding='utf-8')
        with self.assertRaises(ValueError):
            site._verify_playback_exports(self.output, PUBLIC)

    def test_import_rejects_external_or_ambiguous_asset_urls_before_download(self):
        for url in ("https://example.com/catalog.zip",
                    "https://github.com/other/repo/releases/download/t/catalog.zip",
                    ASSET + "?download=1", ASSET + "#fragment",
                    "http://github.com/guangcheng9/live-video/releases/download/t/catalog.zip"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                site.import_catalog(url, "0" * 64, self.work / "imported")

    def archive(self, extra=None):
        self.catalog_data()
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            for name in ("source-catalog.json", "configs/aggregate.json"):
                archive.writestr(name, (self.catalog / name).read_bytes())
            if extra is not None:
                archive.writestr(*extra)
        return stream.getvalue()

    def download(self, payload):
        return patch.object(site, "urlopen", return_value=BytesIO(payload))

    def test_import_verifies_hash_and_extracts_only_catalog_package(self):
        raw = self.archive()
        output = self.work / "imported"
        with self.download(raw):
            site.import_catalog(ASSET, sha256(raw).hexdigest(), output)
        self.assertEqual((output / "configs/aggregate.json").read_bytes(),
                         (self.catalog / "configs/aggregate.json").read_bytes())
        with self.download(raw), self.assertRaises(ValueError):
            site.import_catalog(ASSET, "0" * 64, self.work / "bad-hash")
        self.assertFalse((self.work / "bad-hash/source-catalog.json").exists())

    def test_import_rejects_traversal_and_symlink_entries(self):
        link = ZipInfo("configs/link.json")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for extra in (("../outside.json", "{}"), ("configs/../outside.json", "{}"),
                      ("/absolute.json", "{}"), (link, "../../outside.json")):
            raw = self.archive(extra)
            with self.subTest(entry=str(extra[0])), self.download(raw), self.assertRaises(ValueError):
                site.import_catalog(ASSET, sha256(raw).hexdigest(), self.work / ("unsafe-" + uuid4().hex))
        self.assertFalse((self.work / "outside.json").exists())


if __name__ == "__main__":
    unittest.main()
