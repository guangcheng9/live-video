"""原生 type=1 JSON 点播的功能和媒体抽检，不执行上游插件。"""
from __future__ import annotations

import ipaddress
import json
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .fetcher import FetchError
from .probes import failure_result, observation, media_probe


FUNCTION_STAGES = ("catalog", "search", "detail", "resolve")
NATIVE_STAGES = (*FUNCTION_STAGES, "media", "decode")


def api_url(base: str, **parameters) -> str:
    parts = urlsplit(base)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in parameters]
    query.extend(parameters.items())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def native_config(source: dict, payload: object) -> dict:
    """只构造本项目的直连站点，不采纳响应内的 spider、脚本或全局规则。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("class"), list) or not isinstance(payload.get("list"), list):
        raise ValueError("原生点播 API 必须返回 class/list 数组")
    site = {"key": source["id"], "name": source["name"], "type": 1,
            "api": source["url"], "searchable": 1, "quickSearch": 1, "filterable": 1}
    classes = []
    for item in payload["class"]:
        if not isinstance(item, dict):
            continue
        key, parent, name = item.get("type_id"), item.get("type_pid", 0), item.get("type_name")
        if (type(key) not in (str, int) or type(parent) not in (str, int)
                or not str(key).strip() or not str(parent).strip()
                or not isinstance(name, str) or not name.strip()
                or any(ord(char) < 32 for char in name)):
            continue
        classes.append((str(key).strip(), str(parent).strip(), name.strip()))
    ids = {key for key, _, _ in classes}
    parents = {parent for key, parent, _ in classes if parent in ids and parent != key}
    if parents:
        # 只有明确的父子关系才收窄分类，扁平 API 保留客户端原有分类行为。
        categories = list(dict.fromkeys(name for key, _, name in classes if key not in parents))
        if categories:
            site["categories"] = categories
    return {"sites": [site]}


def _records(payload: object) -> list[dict]:
    if not isinstance(payload, dict) or not isinstance(payload.get("list"), list):
        raise ValueError("点播响应缺少 list 数组")
    result = [item for item in payload["list"] if isinstance(item, dict)
              and type(item.get("vod_id")) in (str, int) and str(item["vod_id"]).strip()
              and isinstance(item.get("vod_name"), str) and item["vod_name"].strip()]
    if not result:
        raise ValueError("点播响应没有有效条目")
    return result


def playable_address(value: object) -> str | None:
    """有限识别常见线路/剧集分隔符；只证明提取到媒体地址。"""
    if not isinstance(value, str):
        return None
    for route in value.split("$$$"):
        for episode in route.split("#"):
            address = episode.partition("$")[2] if "$" in episode else episode
            address = address.strip()
            try:
                parts = urlsplit(address)
                if (parts.scheme not in {"http", "https"} or not parts.hostname
                        or parts.username is not None or parts.password is not None
                        or not parts.path.lower().endswith((".m3u8", ".mp4"))
                        or any(ord(char) <= 32 for char in address)):
                    continue
                try:
                    host = ipaddress.ip_address(parts.hostname)
                except ValueError:
                    if parts.hostname.lower() == "localhost" or parts.hostname.lower().endswith(".localhost"):
                        continue
                else:
                    if not host.is_global or host.is_multicast:
                        continue
                return address
            except ValueError:
                continue
    return None


def native_probe(fetcher, source: dict, site: dict, run_id: str, network: str, policy: dict, *, tools=None) -> list[dict]:
    """有限抽检分类、搜索、详情，并按精确白名单读取媒体分片和短解码。"""
    observations = []

    def record(stage, result, *, error=None, duration=0, size=0):
        observations.append(observation(run_id, site["site_id"], site["revision"], network, stage, result, policy,
                                        error=error, duration=duration, size=size, evidence={"sampled": 1} if result == "pass" else {}))

    if not source["validation"].get("api_sample", False):
        for stage in FUNCTION_STAGES:
            record(stage, "unsupported", error="runtime_unsupported")
        return observations

    def request(stage, parameters, validate):
        started = time.monotonic()
        try:
            response = fetcher.get(api_url(source["url"], **parameters), source["allowed_hosts"],
                                   max_bytes=int(policy["limits"]["config_max_bytes"]),
                                   timeout=float(policy["limits"]["light_wall_timeout_seconds"]), retries=0)
            if response.truncated:
                raise FetchError("response_too_large")
            payload = json.loads(response.text(), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
            result = validate(payload)
            record(stage, "pass", duration=response.duration_ms, size=len(response.data))
            return result
        except (FetchError, ValueError, UnicodeError, TypeError) as exc:
            error = exc.code if isinstance(exc, FetchError) else "invalid_api_response"
            record(stage, failure_result(error), error=error, duration=int((time.monotonic() - started) * 1000))
            return None

    def catalog(payload):
        native_config(source, payload)
        if not payload["class"]:
            raise ValueError("分类为空")
        return _records(payload)[0]

    item = request("catalog", {"ac": "list"}, catalog)
    if item is None:
        for stage in FUNCTION_STAGES[1:]:
            record(stage, "unsupported", error="dependency_unavailable")
        return observations
    keyword = source["validation"].get("sample_keyword") or item["vod_name"].strip()[:6]

    def search(payload):
        matches = _records(payload)
        matched = [match for match in matches if keyword.casefold() in match["vod_name"].casefold() or str(match["vod_id"]) == str(item["vod_id"])]
        if not matched:
            raise ValueError("搜索结果没有样本")
        return matched[0]

    searched = request("search", {"ac": "list", "wd": keyword}, search)
    if source["validation"].get("sample_keyword") and searched:
        item = searched

    def detail(payload):
        records = _records(payload)
        match = next((value for value in records if str(value["vod_id"]) == str(item["vod_id"])), None)
        if match is None or not isinstance(match.get("vod_play_url"), str) or not match["vod_play_url"].strip():
            raise ValueError("详情没有样本或播放列表")
        return match

    result = request("detail", {"ac": "videolist", "ids": str(item["vod_id"])}, detail)
    if result is None:
        record("resolve", "unsupported", error="dependency_unavailable")
    elif playable_address(result["vod_play_url"]) is None:
        record("resolve", "fail", error="playback_address_unsupported")
    else:
        record("resolve", "pass")
    if source["validation"].get("media_sample", False):
        address = playable_address(result["vod_play_url"]) if result else None
        if address:
            line = {"line_id": site["site_id"], "revision": site["revision"],
                    "url": address, "headers": {},
                    "protocol": "hls" if urlsplit(address).path.lower().endswith(".m3u8") else "http"}
            options = {}
            ports = source.get("media_allowed_ports", [80, 443])
            if ports != [80, 443]:
                options["allowed_ports"] = ports
            observations.extend(media_probe(fetcher, line, source.get("media_allowed_hosts", []),
                                            run_id, network, policy, tools or (None, None), **options))
        else:
            record("media", "unsupported", error="dependency_unavailable")
    return observations
