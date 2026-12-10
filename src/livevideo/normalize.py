"""将第三方配置转换成可追溯模型；不执行来源插件或规则。"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from urllib.parse import parse_qsl, urljoin, urlsplit


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _issue(source: dict, code: str, message: str, **extra: object) -> dict:
    return {"source_id": source["id"], "code": code, "message": message, **extra}


def _url_value(value: object, base: str, *, force: bool = False) -> object:
    """只改写已识别的地址；类名、规则表达式和任意 ext 文本保持原语义。"""
    if not isinstance(value, str) or not value or value.startswith("csp_"):
        return value
    if any(marker in value for marker in ("{{", "${", "\n")):
        return value
    scheme = urlsplit(value).scheme.lower()
    if scheme:
        return value
    looks_path = value.startswith(("./", "../", "/")) or bool(re.search(r"\.(json|js|py|jar|txt|m3u8?)(?:[?;#]|$)", value, re.I))
    if force or looks_path:
        return urljoin(base, value)
    return value


def _normalize_ext(value: object, base: str, semantics: object = None) -> object:
    """ext 为规则文本时原样保留；对象只转换已知地址字段或人工声明字段。"""
    if semantics == "text":
        return copy.deepcopy(value)
    if semantics == "url":
        return _url_value(value, base, force=True)
    if isinstance(value, str):
        return _url_value(value, base)
    if isinstance(value, dict):
        result = copy.deepcopy(value)
        known = {"url", "host", "site", "web_url", "api", "js", "py", "jar", "rule", "config"}
        for key, child in result.items():
            semantic = semantics.get(key) if isinstance(semantics, dict) else None
            if semantic or key in known:
                result[key] = _normalize_ext(child, base, semantic)
        return result
    return copy.deepcopy(value)


def normalize_vod(config: dict, source: dict, effective_url: str) -> dict:
    """维护者接入配置时归一化依赖；不具备执行或隔离条件的站点留在独立仓。"""
    if not isinstance(config, dict) or not isinstance(config.get("sites"), list):
        raise ValueError("点播配置必须包含 sites 数组")
    independent = copy.deepcopy(config)
    dependencies: list[dict] = []
    issues: list[dict] = []
    sites: list[dict] = []
    default_jar = _url_value(config.get("spider"), effective_url)
    if default_jar:
        independent["spider"] = default_jar
        dependencies.append({"url": str(default_jar).split(";", 1)[0], "kind": "jar", "scope": "global"})
    conflicts = [key for key in ("parses", "rules", "headers", "proxy", "doh", "dns", "flags") if config.get(key)]
    seen: set[str] = set()
    normalized_sites = []
    for index, original in enumerate(config["sites"]):
        if not isinstance(original, dict) or not original.get("key") or not original.get("api"):
            issues.append(_issue(source, "invalid_site", "站点缺少 key/api，未纳入统一模型", index=index))
            continue
        current = copy.deepcopy(original)
        original_key = str(current["key"])
        site_id = source["id"] + "__" + original_key
        if original_key in seen:
            issues.append(_issue(source, "duplicate_site_key", "来源包含重复站点 key，后续项不参与合并", site_id=site_id))
            continue
        seen.add(original_key)
        try:
            site_type = int(current.get("type", -1))
        except (TypeError, ValueError):
            site_type = -1
        current["api"] = _url_value(current["api"], effective_url, force=site_type in (0, 1, 4))
        if "ext" in current:
            current["ext"] = _normalize_ext(current["ext"], effective_url, source.get("ext_semantics"))
        if current.get("jar"):
            current["jar"] = _url_value(current["jar"], effective_url)
        elif default_jar:
            current["jar"] = default_jar
        normalized_sites.append(copy.deepcopy(current))
        for field, kind in (("api", "api"), ("jar", "jar"), ("ext", "ext")):
            value = current.get(field)
            if isinstance(value, str) and urlsplit(value).scheme in ("http", "https"):
                dependencies.append({"url": value.split(";", 1)[0] if kind == "jar" else value, "kind": kind, "scope": site_id})
        current["key"] = site_id
        direct = site_type in (0, 1, 4) and urlsplit(str(current["api"])).scheme in ("http", "https")
        reason = None
        if not direct:
            reason = "runtime_unsupported" if site_type == 3 else "site_type_unsupported"
        elif conflicts:
            reason = "global_dependencies_require_isolation"
        merge_mode = "unified" if direct and not conflicts else "independent"
        if reason:
            issues.append(_issue(source, reason, "保留完整独立配置；统一站点尚不满足运行环境或全局隔离条件", site_id=site_id))
        sites.append({
            "site_id": site_id, "source_id": source["id"], "original_key": original_key,
            "name": str(current.get("name", original_key)), "revision": "sha256:" + _digest(current),
            "client_config": current, "supported_stages": ["config", "catalog", "search", "detail", "resolve"] if direct else ["config"],
            "merge_mode": merge_mode, "reason": reason,
        })
    independent["sites"] = normalized_sites
    # 独立配置中的直播 URL 仍以原配置为基准，避免保存到新目录后失去相对依赖。
    if isinstance(independent.get("lives"), list):
        for live in independent["lives"]:
            if isinstance(live, dict):
                if "url" in live:
                    live["url"] = _url_value(live["url"], effective_url, force=True)
                if isinstance(live.get("jar"), str):
                    live["jar"] = _url_value(live["jar"], effective_url)
    for field in ("wallpaper", "logo"):
        if field in independent:
            independent[field] = _url_value(independent[field], effective_url)
    return {"sites": sites, "independent_config": independent, "merge_issues": issues, "dependencies": dependencies}


_ATTR = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")


def _protocol(url: str) -> str:
    path = urlsplit(url).path.lower()
    if path.endswith((".m3u8", ".m3u")):
        return "hls"
    if path.endswith(".flv"):
        return "flv"
    if path.endswith(".ts"):
        return "ts"
    return "http_media"


def _channel(name: str, attributes: dict, group: str, source: dict, aliases: dict | None) -> dict:
    raw = unicodedata.normalize("NFKC", name).strip()
    alias = (aliases or {}).get(raw) or (aliases or {}).get(attributes.get("tvg-id", ""))
    if isinstance(alias, str):
        identity, canonical = alias, raw
        region, edition = source.get("region", ""), "main"
    elif isinstance(alias, dict):
        identity = alias.get("channel_id") or alias.get("id") or raw
        canonical = alias.get("name", raw)
        region, edition = alias.get("region", source.get("region", "")), alias.get("edition", "main")
    else:
        canonical, region, edition = raw, attributes.get("tvg-country", source.get("region", "")), attributes.get("tvg-shift", "main")
        identity = attributes.get("tvg-id") or "|".join((canonical.casefold(), region, edition))
    channel_id = "ch_" + _digest([identity, region, edition])[:20]
    return {"channel_id": channel_id, "name": canonical, "region": region, "edition": edition, "group": group or source.get("group", "未分组"), "aliases": [raw], "epg_id": attributes.get("tvg-id") or None, "logo": attributes.get("tvg-logo") or None, "line_ids": []}


def _parse_headers(value: str) -> dict:
    return {key: child for key, child in parse_qsl(value, keep_blank_values=True)}


def normalize_live(text: str, source: dict, effective_url: str, channel_aliases: dict | None = None) -> dict:
    """维护者导入 M3U/TXT 时分离频道与线路；签名参数和必要请求头参与身份计算。"""
    channels: dict[str, dict] = {}
    lines: dict[str, dict] = {}
    issues: list[dict] = []
    pending: dict | None = None
    group = source.get("group", "未分组")
    is_m3u = source.get("kind") == "live_m3u" or text.lstrip("\ufeff \r\n").startswith("#EXTM3U")

    def add(name: str, raw_url: str, attrs: dict, headers: dict, selected_group: str, number: int) -> None:
        if not name.strip() or any(char in name for char in "\r\n"):
            issues.append(_issue(source, "invalid_channel_name", "频道名为空或包含非法换行", line=number))
            return
        url_part, pipe, options = raw_url.strip().partition("|")
        if any(marker in url_part for marker in ("{{", "}}", "${")):
            issues.append(_issue(source, "invalid_url", "播放地址含未展开占位符，线路未导入", line=number))
            return
        effective_headers = dict(headers)
        if pipe:
            effective_headers.update(_parse_headers(options))
        url = urljoin(effective_url, url_part)
        if urlsplit(url).scheme not in ("http", "https"):
            issues.append(_issue(source, "protocol_unsupported", "公网配置仅纳入 HTTP/HTTPS 线路", line=number))
            return
        if any(char in url for char in "\r\n") or not urlsplit(url).hostname:
            issues.append(_issue(source, "invalid_url", "播放地址格式无效", line=number))
            return
        if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", str(key)) or "\n" in str(value) or "\r" in str(value) for key, value in effective_headers.items()):
            issues.append(_issue(source, "invalid_headers", "请求头包含非法字段或换行，线路未导入", line=number))
            return
        effective_headers = {str(key): str(value) for key, value in effective_headers.items()}
        if attrs.get("tvg-logo"):
            attrs = {**attrs, "tvg-logo": urljoin(effective_url, attrs["tvg-logo"])}
        channel = _channel(name, attrs, selected_group, source, channel_aliases)
        channel_id = channel["channel_id"]
        canonical_headers = sorted((key.lower(), value) for key, value in effective_headers.items())
        identity = [channel_id, url, canonical_headers, _protocol(url)]
        digest = _digest(identity)
        line_id = "ln_" + digest[:24]
        channels.setdefault(channel_id, channel)
        if line_id not in channels[channel_id]["line_ids"]:
            channels[channel_id]["line_ids"].append(line_id)
        if line_id not in lines:
            lines[line_id] = {"line_id": line_id, "channel_id": channel_id, "source_ids": [source["id"]], "url": url, "headers": effective_headers, "protocol": _protocol(url), "revision": "sha256:" + digest, "network_profiles": list(source.get("network_profiles", ["cloud-public"])), "priority": int(source.get("priority", 50)), "known_expires_at": None, "enabled": True}

    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            # 频道标题位于引号外的最后一段；属性值里的逗号不能截断标题。
            in_quote = False
            split_at = -1
            for pos, char in enumerate(line):
                if char == chr(34):
                    in_quote = not in_quote
                elif char == "," and not in_quote:
                    split_at = pos
                    break
            attrs = {match.group(1): match.group(2) if match.group(2) is not None else match.group(3) for match in _ATTR.finditer(line[:split_at] if split_at >= 0 else line)}
            pending = {"name": line[split_at + 1:].strip() if split_at >= 0 else attrs.get("tvg-name", ""), "attrs": attrs, "headers": {}, "group": attrs.get("group-title", group)}
            continue
        if line.startswith("#EXTGRP:") and pending is not None:
            pending["group"] = line.partition(":")[2].strip()
            continue
        if line.startswith("#EXTVLCOPT:") and pending is not None:
            option, _, value = line.partition(":")[2].partition("=")
            key = {"http-user-agent": "User-Agent", "http-referrer": "Referer", "http-referer": "Referer", "http-origin": "Origin"}.get(option.lower())
            if key:
                pending["headers"][key] = value
            continue
        if line.startswith("#EXTHTTP:") and pending is not None:
            try:
                values = json.loads(line.partition(":")[2])
                if isinstance(values, dict):
                    pending["headers"].update(values)
            except (ValueError, TypeError):
                issues.append(_issue(source, "invalid_headers", "EXTHTTP 请求头无法解析", line=number))
            continue
        if line.startswith("#KODIPROP:") and pending is not None and "stream_headers=" in line:
            pending["headers"].update(_parse_headers(line.split("stream_headers=", 1)[1]))
            continue
        if line.startswith("#"):
            continue
        if is_m3u:
            if pending:
                add(pending["name"], line, pending["attrs"], pending["headers"], pending["group"], number)
                pending = None
            continue
        if "," not in line:
            issues.append(_issue(source, "invalid_txt_line", "TXT 行缺少频道名分隔符", line=number))
            continue
        name, raw_urls = line.split(",", 1)
        if raw_urls.strip() == "#genre#":
            group = name.strip() or "未分组"
            continue
        for raw_url in re.split(r"#(?=https?://)", raw_urls):
            add(name, raw_url, {}, {}, group, number)
    if pending:
        issues.append(_issue(source, "missing_media_url", "M3U 频道缺少播放地址"))
    if not lines:
        issues.append(_issue(source, "empty_playlist", "没有解析到可用格式的线路"))
    return {"channels": sorted(channels.values(), key=lambda item: (item["group"], item["name"], item["channel_id"])), "lines": sorted(lines.values(), key=lambda item: item["line_id"]), "issues": issues}


def merge_live(results: list[dict]) -> dict:
    """跨来源合并相同线路，保留来源集合；不同鉴权、请求头和地区身份不碰撞。"""
    channels: dict[str, dict] = {}
    lines: dict[str, dict] = {}
    issues = []
    for result in results:
        issues.extend(copy.deepcopy(result.get("issues", [])))
        for channel in result.get("channels", []):
            cid = channel["channel_id"]
            if cid not in channels:
                channels[cid] = copy.deepcopy(channel)
            else:
                for field in ("line_ids", "aliases"):
                    channels[cid][field] = sorted(set(channels[cid].get(field, [])) | set(channel.get(field, [])))
        for line in result.get("lines", []):
            lid = line["line_id"]
            if lid not in lines:
                lines[lid] = copy.deepcopy(line)
            else:
                for field in ("source_ids", "network_profiles"):
                    lines[lid][field] = sorted(set(lines[lid].get(field, [])) | set(line.get(field, [])))
                lines[lid]["priority"] = max(lines[lid].get("priority", 0), line.get("priority", 0))
    return {"channels": sorted(channels.values(), key=lambda item: (item["group"], item["name"], item["channel_id"])), "lines": sorted(lines.values(), key=lambda item: item["line_id"]), "issues": issues}
