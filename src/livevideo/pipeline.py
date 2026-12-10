"""本地采集闭环：登记来源、独立证据、健康归并和有门禁的静态构建。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import time
import uuid

from .builder import build_release, verify_release
from .config_parser import parse_config_text
from .fetcher import Budget, FetchError, Fetcher
from .health import reduce_health, summarize_target
from .normalize import normalize_live, normalize_vod, merge_live
from .probes import observation, failure_result, reachability, media_probe, media_tools
from .registry import load_registry
from .util import add_seconds, digest, parse_time, read_json, utc_now, write_json
from .vod import NATIVE_STAGES, native_config, native_probe


class PublicationRejected(ValueError):
    pass


@contextmanager
def state_lock(directory: Path):
    """本地并发运行须串行；异常退出残留锁由维护者确认进程结束后清理。"""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "collect.lock"
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise ValueError(f"已有采集任务或残留锁：{path}") from exc
    try:
        os.write(descriptor, str(os.getpid()).encode())
        os.close(descriptor)
        yield
    finally:
        path.unlink(missing_ok=True)


def _configured_identity(source):
    # URL、模式、白名单和适配器变化不能沿用另一个登记项的旧内容。
    return digest({key: value for key, value in source.items() if key not in {"name", "notes", "priority"}})


def _source_probe(source, cache, fetcher, registry, run_id, network, now):
    policy = registry["policy"]
    current = deepcopy(source)
    current.update({"eligible": False, "config_status": "unknown", "issues": [], "stats": {}, "using_snapshot": False,
                    "externally_mutable": source["publication"] == "reference"})
    identity = _configured_identity(source)
    if cache.get("identity") != identity:
        cache = {}
    revision = cache.get("revision", digest(identity))
    if not source["enabled"]:
        current.update({"config_status": "disabled", "revision": revision})
        return current, None, [], cache
    if network not in source["network_profiles"]:
        current.update({"config_status": "unsupported", "revision": revision})
        obs = observation(run_id, source["id"], revision, network, "config", "unsupported", policy, error="network_unsupported")
        return current, None, [obs], cache
    normalized = None
    try:
        if not source["validation"].get("config", True):
            raise FetchError("runtime_unsupported")
        result = fetcher.get(source["url"], source["allowed_hosts"], max_bytes=int(policy["limits"]["config_max_bytes"]),
                             timeout=float(policy["limits"]["light_wall_timeout_seconds"]))
        revision = digest(result.data)
        text = result.text()
        if source["kind"] in {"vod_config", "vod_native"}:
            config = (parse_config_text(text) if source["source_category"] == "aggregator" and source["kind"] == "vod_config"
                      else json.loads(text, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value))))
            if source["kind"] == "vod_native":
                config = native_config(source, config)
                revision = digest(config)
            normalized = normalize_vod(config, source, result.url)
            current["stats"] = {"sites": len(config["sites"])}
            current["issues"] = normalized["merge_issues"]
            normalized["sites"] = normalized["sites"][:source["limit_entries"]]
            # 首批仅支持完整上游引用；复杂依赖的许可快照需要后续闭包适配器。
            if source["kind"] == "vod_config" and source["publication"] != "reference":
                current["issues"].append({"code": "snapshot_adapter_not_implemented"})
        else:
            normalized = normalize_live(text, source, result.url, registry["aliases"])
            if "include_channels" in source:
                selected = set(source["include_channels"])
                selected_ids = {channel["channel_id"] for channel in normalized["channels"]
                                if channel.get("name") in selected or channel.get("epg_id") in selected
                                or selected.intersection(channel.get("aliases", []))}
                normalized["lines"] = [line for line in normalized["lines"] if line["channel_id"] in selected_ids]
            if not normalized["lines"]:
                raise ValueError("直播列表没有有效线路")
            normalized["lines"] = normalized["lines"][:source["limit_entries"]]
            kept = {line["channel_id"] for line in normalized["lines"]}
            normalized["channels"] = [channel for channel in normalized["channels"] if channel["channel_id"] in kept]
            current["stats"] = {"channels": len(normalized["channels"]), "lines": len(normalized["lines"])}
            current["issues"] = normalized["issues"]
        checked_at = utc_now()
        cache = {"identity": identity, "revision": revision, "validated_at": checked_at,
                 "normalized": normalized, "stats": current["stats"], "issues": current["issues"]}
        current.update({"config_status": "pass", "last_success_at": checked_at, "eligible": True})
        obs = observation(run_id, source["id"], revision, network, "config", "pass", policy,
                          duration=result.duration_ms, size=len(result.data))
    except (FetchError, ValueError, UnicodeError, TypeError) as exc:
        normalized = None
        code = exc.code if isinstance(exc, FetchError) else "invalid_config"
        status = failure_result(code)
        current.update({"config_status": status, "issues": [{"code": code}]})
        obs = observation(run_id, source["id"], revision, network, "config", status, policy, error=code)
        if cache.get("validated_at"):
            ttl = policy["health"]["reference_unreachable_max_age_seconds" if source["publication"] == "reference" else "live_snapshot_max_age_seconds"]
            if parse_time(add_seconds(cache["validated_at"], int(ttl))) > parse_time(now):
                normalized = deepcopy(cache["normalized"])
                current.update({"eligible": True, "last_success_at": cache["validated_at"], "stats": cache["stats"],
                                "using_snapshot": source["publication"] != "reference"})
    # 失败候选的修订保留在 observation；来源展示对应实际采用的旧内容。
    current["revision"] = cache["revision"] if normalized is not None and current["config_status"] != "pass" else revision
    if cache.get("validated_at"):
        ttl = policy["health"]["reference_unreachable_max_age_seconds" if source["publication"] == "reference" else "live_snapshot_max_age_seconds"]
        current["expires_at"] = add_seconds(cache["validated_at"], int(ttl))
    if source["kind"] == "vod_config" and source["publication"] != "reference":
        current["eligible"] = False
    if source["source_category"] == "aggregator" and current["config_status"] != "pass":
        # 引用内容由上游实时提供；旧解析记录不能证明当前配置仍能解析。
        current["eligible"] = False
    if source["source_category"] == "automatic" and source["kind"] == "vod_config":
        current["eligible"] = False
        current["issues"].append({"code": "automatic_config_playback_unverified"})
    return current, normalized, [obs], cache


def _categorize_live(merged, source_map):
    """媒体地址重合时归入聚合站；发现渠道继续保留在 source_ids。"""
    def identity(line):
        headers = sorted((key.lower(), value) for key, value in line.get("headers", {}).items())
        # 媒体签名参数和路径尾斜杠都参与播放身份，不能按配置/API规则折叠。
        return line["url"], json.dumps(headers, ensure_ascii=False), line["protocol"]
    for line in merged["lines"]:
        origins = [source_map[sid] for sid in line["source_ids"]]
        preferred = next((source for source in origins if source["source_category"] == "aggregator"), origins[0])
        line["source_category"] = preferred["source_category"]
        line["source_origin"] = preferred["source_origin"]
    aggregator_lines = {identity(line): line for line in merged["lines"] if line["source_category"] == "aggregator"}
    kept = []
    for line in merged["lines"]:
        preferred = aggregator_lines.get(identity(line))
        if line["source_category"] == "automatic" and preferred is not None:
            preferred["source_ids"] = sorted(set(preferred["source_ids"]) | set(line["source_ids"]))
            merged["issues"].append({"code": "duplicate_line_prefer_aggregator", "line_id": line["line_id"],
                                     "preferred_line_id": preferred["line_id"]})
        else:
            kept.append(line)
    merged["lines"] = kept
    channel_ids = {line["channel_id"] for line in kept}
    merged["channels"] = [channel for channel in merged["channels"] if channel["channel_id"] in channel_ids]
    return merged


def collect(config: Path, state_dir: Path, out: Path, *, mode="light", network=None, root=None, fetcher=None, tools=None, progress=None, probe_id="local-cli", mirror_id="local", code_revision=None):
    """执行一轮真实检测；失败、预算跳过及未实现能力分别记录。"""
    if mode not in {"light", "daily"}:
        raise ValueError("mode 仅支持 light/daily")
    registry = load_registry(Path(config))
    policy = registry["policy"]
    network = network or policy["target_network"]
    root = Path(root or Path.cwd())
    tools = media_tools(root) if tools is None else tools
    limits = policy["limits"]
    prefix = "daily" if mode == "daily" else "normal"
    budget = fetcher.budget if fetcher is not None else Budget(int(limits[prefix + "_run_max_bytes"]), float(limits[prefix + "_run_max_seconds"]))
    fetcher = fetcher or Fetcher(budget)
    now = utc_now()
    run_id = now.replace("-", "").replace(":", "") + "-" + uuid.uuid4().hex[:8]
    tell = progress or (lambda message: None)
    with state_lock(Path(state_dir)):
        state = read_json(Path(state_dir) / "snapshot.json", {})
        caches = read_json(Path(state_dir) / "sources.json", {})
        tell(f"登记 {len(registry['sources'])} 个来源；开始配置拉取")
        def source_task(source):
            return _source_probe(source, caches.get(source["id"], {}), fetcher, registry, run_id, network, now)
        with ThreadPoolExecutor(max_workers=int(limits["http_concurrency"])) as executor:
            results = list(executor.map(source_task, registry["sources"]))
        sources, observations, live_parts, vod_sites = [], [], [], []
        for registered, (source, normalized, evidence, cache) in zip(registry["sources"], results):
            sources.append(source)
            observations.extend(evidence)
            if cache:
                caches[source["id"]] = cache
            else:
                caches.pop(source["id"], None)
            tell(f"{source['id']}: {source['config_status']} {source.get('stats', {})}")
            if not normalized or not source["eligible"]:
                continue
            if source["kind"] in {"vod_config", "vod_native"}:
                for site in normalized["sites"]:
                    site = deepcopy(site)
                    site["source_category"] = source["source_category"]
                    site["source_origin"] = source["source_origin"]
                    site["eligible"] = False
                    if source["publication"] == "reference":
                        site["merge_mode"] = "independent"
                        site["reason"] = "reference_only"
                    if source["config_status"] == "pass":
                        observations.append(observation(run_id, site["site_id"], site["revision"], network, "config", "pass", policy))
                    if source["kind"] == "vod_native":
                        observations.extend(native_probe(fetcher, source, site, run_id, network, policy, tools=tools))
                    else:
                        # 完整上游配置只保留引用，不执行 JAR/JS/Python。
                        observations.append(observation(run_id, site["site_id"], site["revision"], network, "resolve", "unsupported", policy, error="runtime_unsupported"))
                    vod_sites.append(site)
            else:
                # reference_only 的直播登记仅诊断，不能导出成自有列表。
                if source["publication"] != "reference" and source.get("redistribution") in {"permitted", "own"}:
                    live_parts.append(normalized)
        source_map = {source["id"]: source for source in sources}
        merged = _categorize_live(merge_live(live_parts), source_map)
        channels = merged["channels"][:int(limits["max_channels"])]
        channel_ids = {channel["channel_id"] for channel in channels}
        lines = [line for line in merged["lines"] if line["channel_id"] in channel_ids][:int(limits["max_lines"])]
        active_ids = {line["line_id"] for line in lines}
        for channel in channels:
            channel["line_ids"] = [lid for lid in channel["line_ids"] if lid in active_ids]
        def hosts(line):
            return sorted({host for sid in line["source_ids"] for host in source_map[sid]["media_allowed_hosts"]})
        def media_options(line):
            ports = sorted({port for sid in line["source_ids"] for port in source_map[sid]["media_allowed_ports"]})
            return {"allowed_ports": ports} if ports != [80, 443] else {}
        for line in lines:
            if any(source_map[sid]["config_status"] == "pass" for sid in line["source_ids"]):
                observations.append(observation(run_id, line["line_id"], line["revision"], network, "config", "pass", policy))
        tell(f"直播去重后 {len(lines)} 条；开始有界连通检查")
        with ThreadPoolExecutor(max_workers=int(limits["http_concurrency"])) as executor:
            observations.extend(executor.map(lambda line: reachability(fetcher, line, hosts(line), run_id, network, policy, **media_options(line)), lines))
        def media_age(line):
            old = summarize_target(state, line["line_id"], line["revision"], network, ["media"], now)
            stage = old["stages"].get("media", {})
            # 无结论尝试也占用一次抽检机会，避免永久不支持的线路饿死其余候选。
            attempt = stage.get("latest_attempt", {})
            attempted_at = (stage.get("last_probed_at")
                            or (attempt.get("checked_at") if attempt.get("result") != "skipped" else None)
                            or stage.get("last_checked_at", ""))
            return (attempted_at, -line.get("priority", 0), line["line_id"])
        sample_limit = int(policy["sampling"]["media_per_daily_run" if mode == "daily" else "media_per_normal_run"])
        samples = sorted([line for line in lines if any(source_map[sid]["validation"].get("media_sample", False) for sid in line["source_ids"])], key=media_age)[:sample_limit]
        sampled_ids = {line["line_id"] for line in samples}
        tell(f"媒体抽样 {len(samples)} 条；识别音视频并短时解码")
        with ThreadPoolExecutor(max_workers=int(limits["media_concurrency"])) as executor:
            for evidence in executor.map(lambda line: media_probe(fetcher, line, hosts(line), run_id, network, policy, tools, **media_options(line)), samples):
                observations.extend(evidence)
                tell(", ".join(item["target_id"] + " " + item["stage"] + "=" + item["result"] for item in evidence))
        for line in lines:
            if line["line_id"] not in sampled_ids:
                observations.append(observation(run_id, line["line_id"], line["revision"], network, "media", "skipped", policy, error="skipped_budget"))
        finished = utc_now()
        for item in observations:
            item["probe_id"] = probe_id
        state = reduce_health(state, observations, policy, finished)
        for source in sources:
            source["health"] = summarize_target(state, source["id"], source["revision"], network, ["config"], finished)
            if source["config_status"] == "fail" and source["eligible"] and source["health"]["status"] == "healthy":
                source["health"]["status"] = "degraded"
            if not source["enabled"]:
                source["health"]["status"] = "disabled"
            if source.get("expires_at") and parse_time(source["expires_at"]) <= parse_time(finished):
                source["eligible"] = False
        for site in vod_sites:
            source = source_map[site["source_id"]]
            required_stages = ["config", *NATIVE_STAGES] if source["kind"] == "vod_native" else ["config"]
            health = summarize_target(state, site["site_id"], site["revision"], network, required_stages, finished)
            site["health"] = health
            if source["kind"] == "vod_native":
                site["eligible"] = bool(source["eligible"] and source["publication"] == "adapted"
                                        and source["validation"].get("api_sample", False)
                                        and source["validation"].get("media_sample", False)
                                        and site["merge_mode"] == "unified" and health["status"] == "healthy"
                                        and health["freshness"] == "fresh"
                                        and all(health["stages"].get(stage, {}).get("last_result") == "pass" for stage in required_stages))
        # 本版固定启用解码门禁；工具缺失不能在运行时悄悄降低准入标准。
        required = ["config", "reachability", "media", "decode"]
        for line in lines:
            health = summarize_target(state, line["line_id"], line["revision"], network, required, finished)
            line["health"] = health
            line["eligible"] = bool(health["status"] == "healthy" and health["freshness"] == "fresh"
                                    and all(health["stages"].get(stage, {}).get("last_result") == "pass" for stage in required)
                                    and any(source_map[sid]["eligible"] for sid in line["source_ids"]))
        candidate = {"schema_version": 1, "release_id": run_id, "run_id": run_id, "mode": mode,
                     "mirror_id": mirror_id, "code_revision": code_revision,
                     "generated_at": finished, "last_run_finished_at": finished, "last_published_at": None,
                     "network_profile": network, "sources": sources, "vod_sites": vod_sites,
                     "channels": channels, "lines": lines, "observations": observations, "policy": policy,
                     "base_state_revision": state.get("state_revision"),
                     "unverified_capabilities": ["原生点播逐站抽检分类、搜索、详情、播放地址和一个样本的媒体及短解码；其他影片与终端实播未验证",
                                                   "引用型点播仅检查配置；JAR/脚本未执行，插件功能未验证", "电视客户端兼容与终端实播未验证",
                                                   "直播时间推进与长时间播放未验证", "72 小时稳定性观察未完成", "本报告不包含公网部署验证结果"],
                     "summary": {"sources_total": len(sources), "sources_valid": sum(s["config_status"] == "pass" for s in sources),
                                 "sources_failed": sum(s["config_status"] == "fail" for s in sources),
                                 "channels_total": len(channels), "lines_total": len(lines), "lines_eligible": sum(line["eligible"] for line in lines),
                                 "media_checked": sum(obs["stage"] == "media" and obs["result"] not in {"skipped", "unsupported"} for obs in observations),
                                 "media_pass": sum(obs["stage"] == "media" and obs["result"] == "pass" for obs in observations),
                                 "skipped": sum(obs["result"] == "skipped" for obs in observations)},
                     "diagnostics": {"bytes_read": budget.bytes_used, "issues": merged["issues"],
                                     "source_duplicates": registry.get("source_duplicates", [])}}
        state["state_revision"] = run_id
        state["last_run_finished_at"] = finished
        write_json(Path(state_dir) / "snapshot.json", state)
        write_json(Path(state_dir) / "sources.json", caches)
        write_json(Path(out) / "candidate.json", candidate)
        write_json(Path(state_dir) / "latest-run.json", {key: candidate[key] for key in ("run_id", "generated_at", "summary", "diagnostics")})
        tell("本轮完成：" + json.dumps(candidate["summary"], ensure_ascii=False))
        return candidate


def _drop_gate(candidate, previous):
    old = {line["line_id"]: line for line in previous.get("lines", []) if line.get("eligible")}
    new = {line["line_id"] for line in candidate["lines"] if line.get("eligible")}
    if not old:
        return
    sources = {source["id"]: source for source in candidate["sources"]}
    current = {line["line_id"]: line for line in candidate["lines"]}
    unexpected = []
    for lid in set(old) - new:
        item = current.get(lid)
        # 撤回、禁用、到期优先移除，不能让下降门禁无限保留旧入口。
        provenance = [sources[sid] for sid in old[lid].get("source_ids", []) if sid in sources]
        mandatory = not provenance or all(not s.get("enabled", True) or not s.get("eligible") for s in provenance)
        mandatory = mandatory or (item is None and all(s.get("config_status") == "pass" for s in provenance))
        mandatory = mandatory or bool(item and item.get("health", {}).get("freshness") == "stale")
        if not mandatory:
            unexpected.append(lid)
    ratio = len(unexpected) / len(old)
    if ratio > float(candidate["policy"]["publication"]["reject_drop_ratio_above"]):
        raise PublicationRejected(f"有效线路非强制减少 {len(unexpected)}/{len(old)}，超过门禁；原产物保留，检测详情见候选文件")


def build(candidate, base_url, out: Path):
    """先在旁路目录构建和校验；任何构建失败均保留上一目录。"""
    out = Path(out).absolute()
    if out.is_symlink() or out.parent.is_symlink():
        raise ValueError("输出不能指向符号链接")
    out.parent.mkdir(parents=True, exist_ok=True)
    lock_dir = out.parent / ".work" / "build-lock"
    with state_lock(lock_dir):
        now = parse_time(utc_now())
        age = (now - parse_time(candidate["generated_at"])).total_seconds()
        if age < -300 or age >= int(candidate["policy"]["health"]["config_ttl_seconds"]):
            raise PublicationRejected("候选时间异常或已过期，请重新 collect")
        for source in candidate["sources"]:
            if source.get("eligible") and source.get("expires_at") and parse_time(source["expires_at"]) <= now:
                raise PublicationRejected("候选来源在构建前已过期，请重新 collect")
        for site in candidate["vod_sites"]:
            if site.get("eligible") and any(not site.get("health", {}).get("stages", {}).get(stage, {}).get("expires_at")
                                             or parse_time(site["health"]["stages"][stage]["expires_at"]) <= now
                                             for stage in ("config", *NATIVE_STAGES)):
                raise PublicationRejected("候选点播证据在构建前已过期，请重新 collect")
        for line in candidate["lines"]:
            if not line.get("eligible"):
                continue
            health = line.get("health", {})
            if any(not health.get("stages", {}).get(stage, {}).get("expires_at")
                   or parse_time(health["stages"][stage]["expires_at"]) <= now
                   for stage in ("config", "reachability", "media", "decode")):
                raise PublicationRejected("候选直播证据在构建前已过期，请重新 collect")
            if line.get("known_expires_at") and parse_time(line["known_expires_at"]) <= now:
                raise PublicationRejected("候选媒体地址在构建前已过期，请重新 collect")
        if (out / "current.json").exists():
            verify_release(out)
            previous_current = read_json(out / "current.json")
            if parse_time(candidate["generated_at"]) < parse_time(previous_current["generated_at"]):
                raise PublicationRejected("旧候选不能覆盖较新的本地产物")
            _drop_gate(candidate, read_json(out / "health.json", {}))
        stage = out.with_name("." + out.name + "-build-" + uuid.uuid4().hex)
        backup = out.with_name("." + out.name + "-previous-" + uuid.uuid4().hex)
        promoted = False
        try:
            result = build_release(candidate, base_url, stage, history_dir=out if out.exists() else None)
            verify_release(stage)
            if out.exists():
                out.rename(backup)
            try:
                stage.rename(out)
                promoted = True
            except OSError:
                if backup.exists():
                    backup.rename(out)
                raise
            return result
        finally:
            if stage.exists():
                shutil.rmtree(stage)
            # 恢复重命名也失败时保留唯一旧目录，供人工恢复；不能在 finally 删除。
            if backup.exists() and promoted:
                shutil.rmtree(backup)
