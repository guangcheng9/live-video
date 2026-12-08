import io
import json
from pathlib import Path
import re
import shutil
import unittest
from unittest.mock import patch
import uuid
from zipfile import ZipFile, ZipInfo

from livevideo import cloud_state
from livevideo.builder import build_release, verify_release

BASE_URL = "https://publish.example/project/"
REPOSITORY = "owner/livevideo"


def snapshot():
    return {"schema_version": 1, "targets": {"line-1": {"status": "healthy", "success_count": 2}},
            "updated_at": "2026-12-08T03:00:00Z", "last_processed_runs": ["r1"]}


def trusted_run(run_id, **overrides):
    return {"id": run_id, "head_branch": "main", "event": "schedule", "status": "completed",
            "conclusion": "success", "head_repository": {"full_name": REPOSITORY}, **overrides}


def zip_bytes(entries):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, payload in entries:
            archive.writestr(name, payload)
    return buffer.getvalue()


def health_zip(value=None):
    return zip_bytes([("health-snapshot.json", json.dumps(snapshot() if value is None else value).encode("utf-8"))])


class CloudStateTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(__file__).resolve().parents[1] / ".work" / "tests" / ("cloud-state-" + uuid.uuid4().hex)
        self.folder.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def request_fixture(self, runs, artifact_lists=None, archives=None):
        artifact_lists, archives, requested = artifact_lists or {}, archives or {}, []

        def request(url, token, maximum):
            requested.append(url)
            self.assertEqual(token, "test-token")
            self.assertGreater(maximum, 0)
            if "/workflows/" in url:
                return json.dumps({"workflow_runs": runs}).encode()
            match = re.search(r"/actions/runs/(\d+)/artifacts(?:\?|$)", url)
            if match:
                run_id = int(match.group(1))
                values = artifact_lists.get(run_id, [{"id": run_id + 1000, "name": "health-state", "expired": False}])
                return json.dumps({"artifacts": values}).encode()
            match = re.search(r"/actions/artifacts/(\d+)/zip$", url)
            if match:
                return archives.get(int(match.group(1)), b"archive")
            self.fail("Unexpected request: " + url)

        return request, requested

    def select_health(self):
        return cloud_state._artifact_zip(REPOSITORY, "cloud.yml", "main", "99", "health-state", "test-token")

    def make_site_zip(self):
        site = self.folder / "fixture-site"
        candidate = {"schema_version": 1, "release_id": "r1", "generated_at": "2026-12-08T03:00:00Z",
                     "network_profile": "cloud-public", "sources": [], "vod_sites": [], "channels": [],
                     "lines": [], "observations": [], "summary": {}, "policy": {}, "unverified_capabilities": []}
        build_release(candidate, BASE_URL, site)
        return zip_bytes([(path.relative_to(site).as_posix(), path.read_bytes())
                          for path in sorted(site.rglob("*")) if path.is_file()])

    def old_site(self):
        output = self.folder / "site"
        output.mkdir()
        (output / "old.txt").write_text("previous site", encoding="utf-8")
        return output

    def test_minimal_health_snapshot_roundtrip(self):
        value = snapshot()
        self.assertEqual(cloud_state.validate_health_snapshot(value), value)
        output = self.folder / "state" / "snapshot.json"
        self.assertTrue(cloud_state._restore_health(health_zip(value), output))
        self.assertEqual(cloud_state.validate_health_file(output), value)
        self.assertFalse(output.with_name("snapshot.json.tmp").exists())

    def test_health_snapshot_rejects_forbidden_fields_recursively(self):
        for key in ("url", "uri", "headers", "cookie", "authorization", "token", "password", "secret", "apikey"):
            with self.subTest(key=key):
                value = snapshot()
                value["targets"]["line-1"]["observations"] = [{"nested": {key: "private"}}]
                with self.assertRaises(ValueError):
                    cloud_state.validate_health_snapshot(value)

    def test_health_snapshot_rejects_url_values_and_keys(self):
        for address in ("https://example.invalid/media", "HTTP://example.invalid", "ftp://example.invalid", "www.example.invalid"):
            for use_key in (False, True):
                with self.subTest(address=address, use_key=use_key):
                    value = snapshot()
                    value["targets"][address if use_key else "note"] = "value" if use_key else address
                    with self.assertRaises(ValueError):
                        cloud_state.validate_health_snapshot(value)

    def test_health_snapshot_rejects_compound_sensitive_keys(self):
        for key in ("api_url", "media_headers", "access_token", "api_key", "client_secret", "AUTHORIZATION", "request-cookie"):
            with self.subTest(key=key):
                value = snapshot()
                value["targets"]["line-1"][key] = "private"
                with self.assertRaises(ValueError):
                    cloud_state.validate_health_snapshot(value)

    def test_health_snapshot_rejects_nonfinite_deep_and_oversized_values(self):
        for number in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(number=number):
                value = snapshot()
                value["note"] = number
                with self.assertRaises(ValueError):
                    cloud_state.validate_health_snapshot(value)
        value = snapshot()
        nested = value
        for _ in range(42):
            nested["nested"] = {}
            nested = nested["nested"]
        with self.assertRaises(ValueError):
            cloud_state.validate_health_snapshot(value)
        value = snapshot()
        value["note"] = "x" * (2 * 1024 * 1024)
        with self.assertRaises(ValueError):
            cloud_state.validate_health_snapshot(value)

    def test_zip_rejects_traversal_absolute_backslash_and_symlink_paths(self):
        for name in ("../snapshot.json", "/snapshot.json", "a/../../snapshot.json", "C:/snapshot.json", "a\\snapshot.json", "..\\snapshot.json"):
            with self.subTest(name=name):
                with ZipFile(io.BytesIO(zip_bytes([(name, b"x")]))) as archive:
                    # Windows ZipInfo normalizes native separators; preserve the
                    # original member spelling to exercise the guard on every OS.
                    if chr(92) in name:
                        archive.infolist()[0].filename = name
                    with self.assertRaises(ValueError):
                        cloud_state._members(archive)
        info = ZipInfo("health-snapshot.json")
        info.create_system = 3
        info.external_attr = 0o120777 << 16
        with ZipFile(io.BytesIO(zip_bytes([(info, b"x")]))) as archive:
            with self.assertRaises(ValueError):
                cloud_state._members(archive)

    def test_health_extra_file_preserves_previous_snapshot(self):
        output = self.folder / "snapshot.json"
        output.write_text("previous state", encoding="utf-8")
        archive = zip_bytes([("health-snapshot.json", json.dumps(snapshot())), ("extra.json", "{}")])
        with self.assertRaises(ValueError):
            cloud_state._restore_health(archive, output)
        self.assertEqual(output.read_text(encoding="utf-8"), "previous state")

    def test_health_invalid_payload_preserves_previous_snapshot(self):
        output = self.folder / "snapshot.json"
        output.write_text("previous state", encoding="utf-8")
        malicious = snapshot()
        malicious["access_token"] = "private"
        for archive in (health_zip(malicious), zip_bytes([("health-snapshot.json", b"invalid json")]), b"invalid zip"):
            with self.subTest(archive_size=len(archive)):
                with self.assertRaises(ValueError):
                    cloud_state._restore_health(archive, output)
                self.assertEqual(output.read_text(encoding="utf-8"), "previous state")

    def test_first_run_without_artifacts_creates_no_snapshot_or_site(self):
        request, requested = self.request_fixture([])
        state, site = self.folder / "state", self.folder / "site"
        with patch("livevideo.cloud_state._request", side_effect=request):
            result = cloud_state.restore_cloud_state(repository=REPOSITORY, workflow="cloud.yml", branch="main",
                current_run_id="99", token="test-token", state_dir=state, site_dir=site, base_url=BASE_URL)
        self.assertEqual(result, {"health_state": False, "release_site": False})
        self.assertFalse((state / "snapshot.json").exists())
        self.assertFalse(site.exists())
        self.assertEqual(len(requested), 2)

    def test_artifact_selection_skips_current_run_and_other_branch(self):
        request, requested = self.request_fixture([trusted_run(99), trusted_run(98, head_branch="other"), trusted_run(97)])
        with patch("livevideo.cloud_state._request", side_effect=request):
            self.assertEqual(self.select_health(), b"archive")
        self.assertFalse(any("/runs/99/" in url or "/runs/98/" in url for url in requested))
        self.assertTrue(any("/runs/97/" in url for url in requested))

    def test_artifact_selection_requires_trusted_repository_event_and_status(self):
        runs = [trusted_run(98, head_repository={"full_name": "fork/livevideo"}), trusted_run(97, event="pull_request"),
                trusted_run(96, event="pull_request_target"), trusted_run(95, status="in_progress"),
                trusted_run(94, conclusion="cancelled"), trusted_run(93, event="workflow_dispatch")]
        request, requested = self.request_fixture(runs)
        with patch("livevideo.cloud_state._request", side_effect=request):
            self.assertEqual(self.select_health(), b"archive")
        for run_id in range(94, 99):
            self.assertFalse(any(f"/runs/{run_id}/" in url for url in requested))
        self.assertTrue(any("/runs/93/" in url for url in requested))

    def test_expired_and_differently_named_artifacts_are_ignored(self):
        artifacts = {98: [{"id": 1001, "name": "health-state", "expired": True},
                          {"id": 1002, "name": "release-site", "expired": False}],
                     97: [{"id": 1003, "name": "health-state", "expired": False}]}
        request, requested = self.request_fixture([trusted_run(98), trusted_run(97)], artifacts, {1003: b"fresh archive"})
        with patch("livevideo.cloud_state._request", side_effect=request):
            self.assertEqual(self.select_health(), b"fresh archive")
        self.assertFalse(any("/artifacts/1001/" in url or "/artifacts/1002/" in url for url in requested))

    def test_completed_failed_run_can_restore_health_state(self):
        request, requested = self.request_fixture([trusted_run(98, conclusion="failure")], archives={1098: health_zip()})
        state = self.folder / "state"
        with patch("livevideo.cloud_state._request", side_effect=request):
            result = cloud_state.restore_cloud_state(repository=REPOSITORY, workflow="cloud.yml", branch="main",
                current_run_id="99", token="test-token", state_dir=state, site_dir=self.folder / "site", base_url=BASE_URL)
        self.assertEqual(result, {"health_state": True, "release_site": False})
        self.assertEqual(json.loads((state / "snapshot.json").read_text(encoding="utf-8")), snapshot())
        self.assertTrue(any("/runs/98/" in url for url in requested))

    def test_site_restore_requires_same_base_url_and_valid_manifest(self):
        archive, output = self.make_site_zip(), self.old_site()
        self.assertFalse(cloud_state._restore_site(archive, output, "https://other.example/project/"))
        self.assertEqual((output / "old.txt").read_text(encoding="utf-8"), "previous site")
        self.assertTrue(cloud_state._restore_site(archive, output, BASE_URL))
        self.assertEqual(verify_release(output)["release_id"], "r1")
        self.assertFalse((output / "old.txt").exists())
        self.assertEqual(list(self.folder.glob(".restore-*")), [])

    def test_invalid_restored_history_blocks_cloud_run(self):
        with patch.object(cloud_state, "_artifact_zip", side_effect=[None, b"invalid zip"]):
            with self.assertRaisesRegex(ValueError, "历史站点"):
                cloud_state.restore_cloud_state(repository=REPOSITORY, workflow="cloud.yml", branch="main",
                                                current_run_id="100", token="test", state_dir=self.folder / "state",
                                                site_dir=self.folder / "site", base_url=BASE_URL)

    def test_invalid_site_zip_preserves_previous_output(self):
        with ZipFile(io.BytesIO(self.make_site_zip())) as archive:
            entries = [(info.filename, archive.read(info)) for info in archive.infolist()]
        tampered = zip_bytes([(name, b"{}" if name == "box.json" else value) for name, value in entries])
        output = self.old_site()
        for archive in (b"invalid zip", zip_bytes([("../outside.txt", b"outside")]), tampered):
            with self.subTest(archive_size=len(archive)):
                self.assertFalse(cloud_state._restore_site(archive, output, BASE_URL))
                self.assertEqual((output / "old.txt").read_text(encoding="utf-8"), "previous site")
                self.assertFalse((self.folder / "outside.txt").exists())
                self.assertEqual(list(self.folder.glob(".restore-*")), [])

    def test_site_promotion_failure_restores_previous_output(self):
        archive, output, rename = self.make_site_zip(), self.old_site(), Path.rename

        def fail_promotion(path, target):
            if path.name.startswith(".restore-site-"):
                raise OSError("simulated promotion failure")
            return rename(path, target)

        with patch.object(Path, "rename", fail_promotion):
            with self.assertRaises(OSError):
                cloud_state._restore_site(archive, output, BASE_URL)
        self.assertEqual((output / "old.txt").read_text(encoding="utf-8"), "previous site")
        self.assertEqual(list(self.folder.glob(".restore-*")), [])

    def test_site_double_rename_failure_preserves_recoverable_backup(self):
        archive, output, rename = self.make_site_zip(), self.old_site(), Path.rename

        def fail_promotion_and_rollback(path, target):
            if path.name.startswith((".restore-site-", ".restore-backup-")):
                raise OSError("simulated promotion or rollback failure")
            return rename(path, target)

        with patch.object(Path, "rename", fail_promotion_and_rollback):
            with self.assertRaises(OSError):
                cloud_state._restore_site(archive, output, BASE_URL)
        self.assertFalse(output.exists())
        backups = list(self.folder.glob(".restore-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "old.txt").read_text(encoding="utf-8"), "previous site")
        self.assertEqual(list(self.folder.glob(".restore-site-*")), [])


if __name__ == "__main__":
    unittest.main()
