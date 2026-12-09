import unittest

from livevideo.health import reduce_health, summarize_target


NOW = "2026-12-08T02:00:00Z"


def observation(run, result="pass", checked=NOW, revision="r1", stage="media", network="cloud-public", **kwargs):
    return {"target_id": "line", "target_revision": revision, "probe_id": "test", "network_profile": network, "stage": stage, "run_id": run, "checked_at": checked, "result": result, **kwargs}


class HealthTests(unittest.TestCase):
    def summary(self, state, revision="r1", network="cloud-public", now="2026-12-08T03:00:00Z", stages=None):
        return summarize_target(state, "line", revision, network, stages or ["media"], now)

    def test_three_failures_quarantine_and_two_passes_recover(self):
        state = {}
        for i in range(1, 4):
            state = reduce_health(state, [observation(str(i), "fail", checked=f"2026-12-08T02:0{i}:00Z")], {}, "2026-12-08T03:00:00Z")
            self.assertEqual(self.summary(state)["status"], "degraded" if i < 3 else "quarantined")
        state = reduce_health(state, [observation("4", checked="2026-12-08T02:04:00Z")], {}, "2026-12-08T03:00:00Z")
        self.assertEqual(self.summary(state)["status"], "quarantined")
        state = reduce_health(state, [observation("5", checked="2026-12-08T02:05:00Z")], {}, "2026-12-08T03:00:00Z")
        self.assertEqual(self.summary(state)["status"], "healthy")

    def test_duplicate_run_and_retries_count_only_once(self):
        item = observation("one")
        state = reduce_health({}, [item, item], {}, NOW)
        state = reduce_health(state, [item], {}, NOW)
        self.assertEqual(self.summary(state)["stages"]["media"]["consecutive_passes"], 1)
        self.assertEqual(self.summary(state)["status"], "unknown")

    def test_skip_does_not_count_failure_or_refresh_evidence(self):
        state = reduce_health({}, [observation("one")], {}, NOW)
        state = reduce_health(state, [observation("two", "skipped", checked="2026-12-09T03:00:00Z")], {}, "2026-12-09T03:00:00Z")
        stage = self.summary(state, now="2026-12-09T03:00:00Z")["stages"]["media"]
        self.assertEqual(stage["last_checked_at"], NOW)
        self.assertEqual(stage["consecutive_failures"], 0)
        self.assertEqual(stage["latest_attempt"]["result"], "skipped")
        self.assertEqual(stage["last_probed_at"], NOW)

    def test_inconclusive_attempt_retains_its_time_across_later_sampling_skips(self):
        state = reduce_health({}, [observation("one", "unsupported")], {}, NOW)
        state = reduce_health(state, [observation("two", "skipped", checked="2026-12-08T02:01:00Z")], {}, "2026-12-08T02:01:00Z")
        stage = self.summary(state)["stages"]["media"]
        self.assertEqual(stage["last_probed_at"], NOW)
        self.assertEqual(stage["latest_attempt"]["checked_at"], "2026-12-08T02:01:00Z")
        self.assertNotIn("last_checked_at", stage)
        self.assertEqual(stage["status"], "unknown")

    def test_expired_evidence_is_stale_and_resets_continuous_chain(self):
        state = reduce_health({}, [observation("one"), observation("two", checked="2026-12-08T02:01:00Z")], {}, "2026-12-08T03:00:00Z")
        self.assertEqual(self.summary(state, now="2026-12-12T03:00:00Z")["freshness"], "stale")
        state = reduce_health(state, [observation("three", checked="2026-12-12T03:00:00Z")], {}, "2026-12-12T03:00:00Z")
        self.assertEqual(self.summary(state, now="2026-12-12T03:00:00Z")["status"], "unknown")
        self.assertEqual(self.summary(state, now="2026-12-12T03:00:00Z")["stages"]["media"]["consecutive_passes"], 1)

    def test_old_revision_and_out_of_order_report_cannot_replace_current(self):
        state = reduce_health({}, [observation("one", checked="2026-12-08T02:00:00Z")], {}, "2026-12-08T03:00:00Z")
        state = reduce_health(state, [observation("two", revision="r2", checked="2026-12-08T02:10:00Z")], {}, "2026-12-08T03:00:00Z")
        state = reduce_health(state, [observation("three", revision="r1", checked="2026-12-08T02:20:00Z")], {}, "2026-12-08T03:00:00Z")
        self.assertEqual(state["targets"]["line"]["revision"], "r2")
        state = reduce_health(state, [observation("old", result="fail", revision="r2", checked="2026-12-08T02:09:00Z")], {}, "2026-12-08T03:00:00Z")
        self.assertEqual(self.summary(state, revision="r2")["stages"]["media"]["last_result"], "pass")

    def test_networks_and_stages_have_independent_evidence(self):
        observations = [observation("one", "fail"), observation("two", network="home-v4"), observation("two", network="home-v4", stage="config")]
        state = reduce_health({}, observations, {}, NOW)
        self.assertEqual(self.summary(state)["status"], "degraded")
        self.assertEqual(self.summary(state, network="home-v4")["verified_level"], "media")
        self.assertNotIn("config", self.summary(state)["stages"])

    def test_missing_required_stage_never_means_healthy(self):
        state = reduce_health({}, [observation("one"), observation("two", checked="2026-12-08T02:01:00Z")], {}, "2026-12-08T03:00:00Z")
        summary = self.summary(state, stages=["config", "media"])
        self.assertEqual(summary["status"], "unknown")
        self.assertEqual(summary["freshness"], "stale")
        self.assertEqual(summary["verified_level"], "media")

    def test_manual_disable_survives_success_and_legacy_snapshot_migration(self):
        legacy = {"targets": {"line": {"revision": "r1", "manual_enabled": False, "networks": {"cloud-public": {"stages": {}}}}}}
        state = reduce_health(legacy, [observation("one"), observation("two", checked="2026-12-08T02:01:00Z")], {}, "2026-12-08T03:00:00Z")
        self.assertEqual(self.summary(state)["status"], "disabled")
        self.assertIn("r1", state["targets"]["line"]["revisions"])


if __name__ == "__main__":
    unittest.main()
