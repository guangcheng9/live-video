"""读取人工白名单；未知字段和含私密凭据的来源在网络请求前拒绝。"""
from __future__ import annotations

from copy import deepcopy
import ipaddress
import math
from pathlib import Path
import re
from urllib.parse import urlsplit
import yaml

from .source_catalog import canonical_url

AGGREGATOR_ORIGIN = "https://0.12yue.de5.net/"

DEFAULT_POLICY = {
    "schema_version": 1, "timezone": "Asia/Shanghai", "target_network": "local-public",
    "state_branch": "pipeline-state",
    "health": {"fail_threshold": 3, "recover_threshold": 2, "config_ttl_seconds": 21600,
               "reachability_ttl_seconds": 21600, "api_ttl_seconds": 108000, "media_ttl_seconds": 172800,
               "terminal_ttl_seconds": 604800, "vod_snapshot_max_age_seconds": 259200,
               "reference_unreachable_max_age_seconds": 21600, "live_snapshot_max_age_seconds": 86400},
    "limits": {"max_channels": 200, "max_lines": 400, "http_concurrency": 8,
               "host_concurrency": 2, "media_concurrency": 2, "light_wall_timeout_seconds": 15,
               "media_wall_timeout_seconds": 20, "config_max_bytes": 10485760,
               "light_line_max_bytes": 65536, "media_line_max_bytes": 8388608,
               "normal_run_max_bytes": 209715200, "daily_run_max_bytes": 838860800,
               "normal_run_max_seconds": 1800, "daily_run_max_seconds": 2700},
    "sampling": {"media_per_normal_run": 20, "media_per_daily_run": 80, "vod_items_per_source": 2},
    "publication": {"max_site_file_bytes": 20971520, "max_site_total_bytes": 524288000,
                    "max_lines_per_channel": 3, "reject_drop_ratio_above": .30,
                    "keep_release_days": 7, "max_kept_releases": 84},
}
SOURCE_FIELDS = {"id", "name", "kind", "enabled", "url", "origin_repository", "adapter",
                 "publication", "redistribution", "priority", "client_profiles", "network_profiles",
                 "allowed_hosts", "media_allowed_hosts", "media_allowed_ports", "validation", "limit_entries",
                 "license_url", "notes", "sample_keywords", "include_channels",
                 "source_category", "source_origin"}


def _load(path: Path, fallback: dict) -> dict:
    if not path.exists():
        return deepcopy(fallback)
    if path.stat().st_size > 1024 * 1024:
        raise ValueError(f"配置文件过大：{path.name}")
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (yaml.YAMLError, UnicodeError) as exc:
        raise ValueError(f"{path.name} 不是有效的 UTF-8 YAML") from exc
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise ValueError(f"{path.name} 必须是 schema_version=1 的对象")
    return value


def _hosts(values: object, field: str) -> list[str]:
    if not isinstance(values, list) or not values or len(values) > 100:
        raise ValueError(f"{field} 必须是非空且不超过100项的主机白名单")
    result = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError(f"{field} 只接受精确域名，不允许 URL、通配符或端口")
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            labels = value.split(".")
            valid = len(value) <= 253 and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in labels)
            if not valid or value.lower() == "localhost" or value.lower().endswith(".localhost"):
                raise ValueError(f"{field} 只接受精确域名，不允许 URL、通配符或端口")
        else:
            if not address.is_global or address.is_multicast:
                raise ValueError(f"{field} 不允许私网、回环和保留地址")
        if value != value.strip():
            raise ValueError(f"{field} 只接受精确域名，不允许 URL、通配符或端口")
        result.append(value.lower())
    return sorted(set(result))


def load_registry(directory: Path) -> dict:
    """维护者登记少量来源后调用；先完整校验，再允许请求任何上游。"""
    raw = _load(directory / "sources.yaml", {"schema_version": 1, "sources": []})
    if set(raw) != {"schema_version", "sources"}:
        raise ValueError("sources.yaml 出现未知顶层字段")
    sources = raw["sources"]
    if not isinstance(sources, list) or not sources or len(sources) > 50:
        raise ValueError("必须登记 1～50 个来源")
    seen = set()
    for source in sources:
        if not isinstance(source, dict) or set(source) - SOURCE_FIELDS:
            raise ValueError("来源出现未知字段或不是对象")
        sid = source.get("id", "")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", sid) or sid in seen:
            raise ValueError("来源 ID 无效或重复")
        seen.add(sid)
        if not isinstance(source.get("kind"), str) or source["kind"] not in {"vod_config", "vod_native", "live_m3u", "live_txt"}:
            raise ValueError(f"{sid}: 不支持的 kind")
        if not isinstance(source.get("name"), str) or not source["name"].strip() or len(source["name"]) > 100:
            raise ValueError(f"{sid}: name 无效")
        source.setdefault("enabled", True)
        if not isinstance(source["enabled"], bool):
            raise ValueError(f"{sid}: enabled 必须为布尔值")
        url = source.get("url", "")
        if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
            raise ValueError(f"{sid}: url 必须是公开 HTTP/HTTPS URL 字符串")
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError as exc:
            raise ValueError(f"{sid}: url 无效") from exc
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment or port not in {None, 80, 443}:
            raise ValueError(f"{sid}: 来源须是无私有鉴权参数的公开 HTTP/HTTPS URL")
        source["allowed_hosts"] = _hosts(source.get("allowed_hosts"), sid + ".allowed_hosts")
        if parts.hostname.lower() not in source["allowed_hosts"]:
            raise ValueError(f"{sid}: 来源主机不在 allowed_hosts")
        category = source.setdefault("source_category", "automatic")
        if not isinstance(category, str) or category not in {"aggregator", "automatic"}:
            raise ValueError(f"{sid}: source_category 必须为 aggregator 或 automatic")
        origin = source.setdefault("source_origin", AGGREGATOR_ORIGIN if category == "aggregator" else url)
        if not isinstance(origin, str):
            raise ValueError(f"{sid}: source_origin 必须为公开 HTTP/HTTPS 地址")
        try:
            origin_parts = urlsplit(origin)
            origin_port = origin_parts.port
        except ValueError as exc:
            raise ValueError(f"{sid}: source_origin 无效") from exc
        if (origin_parts.scheme not in {"http", "https"} or not origin_parts.hostname
                or origin_parts.username is not None or origin_parts.password is not None
                or origin_parts.query or origin_parts.fragment or origin_port not in {None, 80, 443}
                or any(ord(char) <= 32 or ord(char) == 127 for char in origin)):
            raise ValueError(f"{sid}: source_origin 必须为公开 HTTP/HTTPS 地址")
        if category == "aggregator" and origin != AGGREGATOR_ORIGIN:
            raise ValueError(f"{sid}: 聚合站 source_origin 必须为 {AGGREGATOR_ORIGIN}")
        if source.get("media_allowed_hosts", []) == []:
            source["media_allowed_hosts"] = []
        else:
            source["media_allowed_hosts"] = _hosts(source["media_allowed_hosts"], sid + ".media_allowed_hosts")
        ports = source.setdefault("media_allowed_ports", [80, 443])
        if (not isinstance(ports, list) or not 1 <= len(ports) <= 100
                or any(type(port) is not int or not 1 <= port <= 65535 for port in ports)
                or len(set(ports)) != len(ports)):
            raise ValueError(f"{sid}: media_allowed_ports 必须为1～100个不重复的有效整数端口")
        source["media_allowed_ports"] = sorted(ports)
        if not isinstance(source.get("publication"), str) or source["publication"] not in {"reference", "snapshot", "adapted"}:
            raise ValueError(f"{sid}: publication 无效")
        if source.get("publication") != "reference" and (not isinstance(source.get("redistribution"), str) or source["redistribution"] not in {"permitted", "own"}):
            raise ValueError(f"{sid}: 镜像/适配发布必须登记许可依据")
        source.setdefault("priority", 50)
        if isinstance(source["priority"], bool) or not isinstance(source["priority"], int) or not 0 <= source["priority"] <= 100:
            raise ValueError(f"{sid}: priority 必须在0～100")
        source.setdefault("network_profiles", ["local-public"])
        if not isinstance(source["network_profiles"], list) or not source["network_profiles"] or not all(isinstance(x, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", x) for x in source["network_profiles"]):
            raise ValueError(f"{sid}: network_profiles 无效")
        source.setdefault("limit_entries", 80)
        if type(source["limit_entries"]) is not int or not 1 <= source["limit_entries"] <= 400:
            raise ValueError(f"{sid}: limit_entries 必须在1～400")
        if "include_channels" in source:
            selected = source["include_channels"]
            if (not isinstance(selected, list) or not 1 <= len(selected) <= 200
                    or any(not isinstance(value, str) or not value.strip() or value != value.strip()
                           or any(ord(char) < 32 for char in value) for value in selected)
                    or len(set(selected)) != len(selected)):
                raise ValueError(f"{sid}: include_channels 必须为1～200个不重复的非空频道名称或EPG ID")
        source.setdefault("validation", {"config": True, "api_sample": False, "media_sample": True})
        if not isinstance(source["validation"], dict) or set(source["validation"]) - {"config", "api_sample", "media_sample", "sample_keyword"}:
            raise ValueError(f"{sid}: validation 字段无效")
        for key in ("config", "api_sample", "media_sample"):
            if key in source["validation"] and not isinstance(source["validation"][key], bool):
                raise ValueError(f"{sid}: validation.{key} 必须为布尔值")
        if "sample_keyword" in source["validation"] and (not isinstance(source["validation"]["sample_keyword"], str) or len(source["validation"]["sample_keyword"]) > 100):
            raise ValueError(f"{sid}: validation.sample_keyword 无效")

    policy = deepcopy(DEFAULT_POLICY)
    custom = _load(directory / "policy.yaml", {"schema_version": 1})
    if set(custom) - set(policy):
        raise ValueError("policy.yaml 存在未知顶层字段")
    for key, value in custom.items():
        if isinstance(policy.get(key), dict):
            if not isinstance(value, dict) or set(value) - set(policy[key]):
                raise ValueError(f"policy.{key} 存在未知字段或类型无效")
            policy[key].update(value)
        else:
            policy[key] = value
    for group in ("health", "limits", "sampling", "publication"):
        for key, value in policy[group].items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"policy.{group}.{key} 必须为正数")
    if policy["publication"]["reject_drop_ratio_above"] >= 1:
        raise ValueError("reject_drop_ratio_above 必须小于1")
    clients = _load(directory / "clients.yaml", {"schema_version": 1, "profiles": []})
    aliases = _load(directory / "channels.yaml", {"schema_version": 1, "aliases": {}})
    if set(clients) != {"schema_version", "profiles"} or not isinstance(clients["profiles"], list):
        raise ValueError("clients.yaml 必须包含 profiles 数组")
    if set(aliases) != {"schema_version", "aliases"} or not isinstance(aliases["aliases"], dict):
        raise ValueError("channels.yaml 必须包含 aliases 对象")
    # 同一端点只请求一次；优先保留聚合目录归属，诊断仍保留被合并的登记项。
    selected = {}
    duplicates = []
    for source in sorted(sources, key=lambda item: (item["source_category"] != "aggregator", -item["priority"])):
        identity = (source["kind"], canonical_url(source["url"]))
        if identity in selected:
            duplicates.append({"source_id": source["id"], "preferred_source_id": selected[identity]["id"],
                               "code": "duplicate_source_prefer_aggregator"})
        else:
            selected[identity] = source
    selected_ids = {source["id"] for source in selected.values()}
    return {"sources": [source for source in sources if source["id"] in selected_ids],
            "source_duplicates": duplicates, "policy": policy, "clients": clients, "aliases": aliases.get("aliases", {})}
