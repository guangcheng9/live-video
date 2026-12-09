"""按目标修订、网络和阶段归并检测证据，保留可恢复的连续状态。"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return None


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _ttl(policy: dict, stage: str) -> int:
    health = policy.get("health", policy)
    field = {"config": "config_ttl_seconds", "reachability": "reachability_ttl_seconds", "catalog": "api_ttl_seconds", "search": "api_ttl_seconds", "detail": "api_ttl_seconds", "resolve": "api_ttl_seconds", "media": "media_ttl_seconds", "decode": "media_ttl_seconds", "terminal": "terminal_ttl_seconds"}.get(stage, "config_ttl_seconds")
    return int(health.get(field, 21600 if stage in ("config", "reachability") else 172800 if stage in ("media", "decode") else 604800 if stage == "terminal" else 108000))


def reduce_health(previous: dict, observations: list, policy: dict, now: str) -> dict:
    """完成一轮检测后应用独立证据；重试、旧报告和无结论结果不能增加故障计数。"""
    snapshot = copy.deepcopy(previous) if previous else {"schema_version": 1, "targets": {}}
    snapshot.setdefault("schema_version", 1)
    snapshot.setdefault("targets", {})
    snapshot.setdefault("last_processed_runs", [])
    current_time = _dt(now)
    if current_time is None:
        raise ValueError("now 必须是有效 RFC3339 时间")
    health_policy = policy.get("health", policy)
    fail_threshold = int(health_policy.get("fail_threshold", 3))
    recover_threshold = int(health_policy.get("recover_threshold", 2))
    for obs in sorted(observations, key=lambda item: (item.get("checked_at", ""), item.get("run_id", ""))):
        if not all(obs.get(key) for key in ("target_id", "target_revision", "stage", "run_id", "network_profile")):
            continue
        checked = _dt(obs.get("checked_at"))
        if checked is None or checked > current_time + timedelta(minutes=5):
            continue
        target = snapshot["targets"].setdefault(obs["target_id"], {"manual_enabled": True, "revisions": {}})
        target.setdefault("revisions", {})
        # 兼容旧快照的 current networks 视图，首次写入时迁到修订目录。
        if target.get("revision") and target.get("networks") and target["revision"] not in target["revisions"]:
            target["revisions"][target["revision"]] = {"networks": copy.deepcopy(target["networks"])}
        revision = obs["target_revision"]
        known_revision = revision in target["revisions"]
        rev_state = target["revisions"].setdefault(revision, {"networks": {}})
        network = rev_state.setdefault("networks", {}).setdefault(obs["network_profile"], {"stages": {}})
        stage = network.setdefault("stages", {}).setdefault(obs["stage"], {"consecutive_passes": 0, "consecutive_failures": 0, "status": "unknown", "processed_runs": []})
        runs = stage.setdefault("processed_runs", [])
        if obs["run_id"] in runs:
            continue
        latest_attempt = _dt(stage.get("latest_attempt", {}).get("checked_at"))
        if latest_attempt and checked < latest_attempt:
            continue
        runs.append(obs["run_id"])
        del runs[:-1024]
        attempt = {key: copy.deepcopy(obs.get(key)) for key in ("run_id", "probe_id", "checked_at", "result", "error_code", "duration_ms", "bytes_read")}
        stage["latest_attempt"] = attempt
        result = obs.get("result")
        if result in ("pass", "fail", "inconclusive", "unsupported"):
            # 抽样调度需要保留实际尝试时刻；后续预算跳过不能将其覆盖。
            stage["last_probed_at"] = obs["checked_at"]
        if result in ("pass", "fail"):
            previous_expiry = _dt(stage.get("expires_at"))
            previous_status = stage.get("status", "unknown")
            if previous_expiry and checked >= previous_expiry:
                stage["consecutive_passes"] = 0
                stage["consecutive_failures"] = 0
                # 隔离状态不能只因过期自行解除；仍需要完整恢复链。
                if previous_status != "quarantined":
                    previous_status = "unknown"
            stage["last_result"] = result
            stage["last_checked_at"] = obs["checked_at"]
            supplied_expiry = _dt(obs.get("expires_at"))
            maximum_expiry = checked + timedelta(seconds=_ttl(policy, obs["stage"]))
            stage["expires_at"] = _stamp(min(supplied_expiry, maximum_expiry) if supplied_expiry else maximum_expiry)
            stage["error_code"] = obs.get("error_code")
            stage["duration_ms"] = obs.get("duration_ms")
            stage["evidence"] = copy.deepcopy(obs.get("evidence", {}))
            stage["probe_id"] = obs.get("probe_id")
            if result == "pass":
                stage["consecutive_passes"] += 1
                stage["consecutive_failures"] = 0
                if stage["consecutive_passes"] >= recover_threshold:
                    stage["status"] = "healthy"
                elif previous_status == "quarantined":
                    stage["status"] = "quarantined"
                elif previous_status in ("degraded", "healthy"):
                    stage["status"] = "degraded" if previous_status == "degraded" else "healthy"
                else:
                    stage["status"] = "unknown"
            else:
                stage["consecutive_failures"] += 1
                stage["consecutive_passes"] = 0
                stage["status"] = "quarantined" if stage["consecutive_failures"] >= fail_threshold or previous_status == "quarantined" else "degraded"
        elif result not in ("inconclusive", "skipped", "unsupported"):
            continue
        # 旧修订可以补充其历史证据，永远不能把 current 指针拨回旧修订。
        current_revision = target.get("revision")
        changed_at = _dt(target.get("revision_changed_at"))
        if not current_revision or (not known_revision and (changed_at is None or checked >= changed_at)):
            target["revision"] = revision
            target["revision_changed_at"] = obs["checked_at"]
        if target.get("revision") == revision:
            target["networks"] = copy.deepcopy(rev_state["networks"])
        if obs["run_id"] not in snapshot["last_processed_runs"]:
            snapshot["last_processed_runs"].append(obs["run_id"])
    snapshot["last_processed_runs"] = snapshot["last_processed_runs"][-1024:]
    snapshot["updated_at"] = now
    return snapshot


def summarize_target(snapshot: dict, target_id: str, revision: str, network_profile: str, required_stages: list[str], now: str) -> dict:
    """读取时计算过期，不改写证据；配置、媒体和终端结论分别展示。"""
    current_time = _dt(now)
    if current_time is None:
        raise ValueError("now 必须是有效 RFC3339 时间")
    target = snapshot.get("targets", {}).get(target_id, {})
    revisions = target.get("revisions", {})
    networks = revisions.get(revision, {}).get("networks", {})
    if not networks and target.get("revision") == revision:
        networks = target.get("networks", {})
    states = copy.deepcopy(networks.get(network_profile, {}).get("stages", {}))
    for stage_name, state in states.items():
        expiry = _dt(state.get("expires_at"))
        state["freshness"] = "fresh" if expiry and current_time < expiry else "stale"
        # 公开摘要不暴露内部去重明细。
        state.pop("processed_runs", None)
    required = [states.get(name) for name in required_stages]
    freshness = "fresh" if required and all(state and state.get("freshness") == "fresh" for state in required) else "stale"
    if target.get("manual_enabled") is False:
        status = "disabled"
    elif any(state and state.get("status") == "quarantined" for state in required):
        status = "quarantined"
    elif any(state and state.get("status") == "degraded" for state in required):
        status = "degraded"
    elif required and all(state and state.get("status") == "healthy" for state in required):
        status = "healthy"
    else:
        status = "unknown"

    def passed(name: str) -> bool:
        value = states.get(name, {})
        return value.get("last_result") == "pass" and value.get("freshness") == "fresh"

    level = None
    if passed("config"):
        level = "config"
    function_stages = [name for name in required_stages if name in ("catalog", "search", "detail", "resolve")]
    if function_stages and all(passed(name) for name in function_stages):
        level = "function"
    if passed("media"):
        level = "media"
    if passed("terminal"):
        level = "terminal"
    return {"target_id": target_id, "revision": revision, "network_profile": network_profile, "status": status, "freshness": freshness, "stages": states, "required_stages": list(required_stages), "verified_level": level}
