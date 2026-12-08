"""公网发布复核必须匹配本轮产物，不能仅凭 HTTP 200 判定通过。"""
import io
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit
import uuid

from livevideo.builder import build_release
from scripts.cloud import pages_base_url, verify_public


class CloudCliTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(__file__).resolve().parents[1] / ".work" / "test-temp" / ("cloud-cli-" + uuid.uuid4().hex)
        self.work.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.work)
        self.base = "https://owner.github.io/livevideo/"
        candidate = {"schema_version": 1, "release_id": "cloud1", "generated_at": "2026-12-08T03:00:00Z",
                     "network_profile": "cloud-public", "sources": [], "vod_sites": [], "channels": [],
                     "lines": [], "observations": [], "summary": {}, "policy": {}}
        build_release(candidate, self.base, self.work / "dist")

    def response(self, request, timeout):
        relative = unquote(urlsplit(request.full_url).path).removeprefix("/livevideo/")
        return io.BytesIO((self.work / "dist" / relative).read_bytes())

    def test_pages_project_path_and_custom_domain(self):
        self.assertEqual(pages_base_url("Owner/livevideo"), self.base)
        self.assertEqual(pages_base_url("Owner/owner.github.io"), "https://owner.github.io/")
        self.assertEqual(pages_base_url("Owner/repo", "https://tv.example/sub"), "https://tv.example/sub/")
        for invalid in ("http://tv.example/", "https://tv.example/../sub", "https://tv.example/?x=y", "https://tv.example/\nx=1"):
            with self.assertRaises(ValueError):
                pages_base_url("Owner/repo", invalid)

    def test_public_verification_requires_exact_files_and_never_claims_terminal(self):
        with patch("scripts.cloud.urlopen", side_effect=self.response) as opened:
            result = verify_public(self.work / "dist", self.base)
        self.assertEqual(result["release_id"], "cloud1")
        self.assertFalse(result["terminal_verified"])
        self.assertEqual(result["public_files_verified"], opened.call_count)
        self.assertTrue(any("health.json" in args.args[0].full_url for args in opened.call_args_list))

    def test_http_200_with_wrong_deployment_content_fails(self):
        def wrong(request, timeout):
            if request.full_url.endswith("depot.json"):
                return io.BytesIO(b'{"urls":[]}')
            return self.response(request, timeout)
        with patch("scripts.cloud.urlopen", side_effect=wrong):
            with self.assertRaisesRegex(ValueError, "depot.json"):
                verify_public(self.work / "dist", self.base)


if __name__ == "__main__":
    unittest.main()
