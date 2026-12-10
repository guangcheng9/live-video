"""Pages deployment waits for the exact artifact from the current run."""
import importlib.util
from io import BytesIO, StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError, URLError


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wait_pages_artifact_under_test", ROOT / "scripts/wait_pages_artifact.py")
pages = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pages)


def response(artifacts):
    return BytesIO(json.dumps({"artifacts": artifacts}).encode())


def artifact(**changes):
    return {"id": 42, "name": "github-pages", "expired": False, **changes}


class WaitPagesArtifactTests(unittest.TestCase):
    def wait(self, opener, sleep):
        return pages.wait_for_artifact("owner/repo", "123", "42", "private-token", opener=opener, sleep=sleep)

    def test_ready_artifact_uses_current_run_and_no_sleep(self):
        opener, sleep = Mock(return_value=response([artifact()])), Mock()
        result = self.wait(opener, sleep)
        self.assertEqual(result, {"pages_artifact_ready": True, "artifact_id": 42, "run_id": 123, "attempts": 1})
        request = opener.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/owner/repo/actions/runs/123/artifacts?per_page=100")
        self.assertEqual(request.get_header("Authorization"), "Bearer private-token")
        sleep.assert_not_called()

    def test_waits_until_id_name_and_expiry_all_match(self):
        opener = Mock(side_effect=[
            response([]), response([artifact(id=41)]), response([artifact(name="catalog-site")]),
            response([artifact(expired=True)]), response([{"id": 42, "name": "github-pages"}]),
            response([artifact()]),
        ])
        sleep = Mock()
        self.assertEqual(self.wait(opener, sleep)["attempts"], 6)
        self.assertEqual(opener.call_count, 6)
        self.assertEqual(sleep.call_args_list, [call(5)] * 5)

    def test_gives_up_after_six_checks_without_sleeping_after_last(self):
        opener = Mock(side_effect=lambda *args, **kwargs: response([]))
        sleep = Mock()
        with self.assertRaisesRegex(RuntimeError, r"artifact 42.*run 123 after 6 checks"):
            self.wait(opener, sleep)
        self.assertEqual(opener.call_count, 6)
        self.assertEqual(sleep.call_args_list, [call(5)] * 5)

    def test_retries_transient_http_network_and_invalid_json(self):
        opener = Mock(side_effect=[
            HTTPError("https://api.github.com/", 503, "unavailable", {}, None),
            URLError("temporary failure"), BytesIO(b"not json"), BytesIO(b"{}"), response([artifact()]),
        ])
        sleep = Mock()
        self.assertEqual(self.wait(opener, sleep)["attempts"], 5)
        self.assertEqual(sleep.call_args_list, [call(5)] * 4)

    def test_permission_failure_is_explicit_and_does_not_expose_token(self):
        for code in (401, 403):
            opener = Mock(side_effect=HTTPError("https://api.github.com/", code, "private-token", {}, None))
            sleep = Mock()
            with self.assertRaises(RuntimeError) as raised:
                self.wait(opener, sleep)
            self.assertIn("actions: read", str(raised.exception))
            self.assertNotIn("private-token", str(raised.exception))
            opener.assert_called_once()
            sleep.assert_not_called()

    def test_failed_transport_does_not_expose_token(self):
        opener, sleep = Mock(side_effect=URLError("private-token")), Mock()
        with self.assertRaises(RuntimeError) as raised:
            self.wait(opener, sleep)
        self.assertNotIn("private-token", str(raised.exception))

    def test_missing_artifact_output_fails_before_request(self):
        opener, sleep = Mock(), Mock()
        with self.assertRaisesRegex(ValueError, "ARTIFACT_ID"):
            pages.wait_for_artifact("owner/repo", "123", "", "private-token", opener=opener, sleep=sleep)
        opener.assert_not_called()
        sleep.assert_not_called()

    def test_cli_reports_failure_without_token(self):
        env = {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_RUN_ID": "123",
               "ARTIFACT_ID": "", "GH_TOKEN": "private-token"}
        with patch.dict(pages.os.environ, env, clear=True), patch("sys.stderr", new_callable=StringIO) as error:
            self.assertEqual(pages.main(), 1)
        self.assertIn("Pages artifact readiness check failed", error.getvalue())
        self.assertNotIn("private-token", error.getvalue())


if __name__ == "__main__":
    unittest.main()
