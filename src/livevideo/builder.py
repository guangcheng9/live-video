"""本地订阅构建与校验：先生成不可变版本，再暴露兼容客户端的根入口。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from .report import make_health_report, render_report
from .source_catalog import canonical_url


_ROOT_FILES = {
    "depot.json", "box.json", "vod.json", "live.m3u", "live-primary.m3u",
    "live.txt", "health.json", "index.html",
}
_REQUIRED = {"depot.json", "box.json", "live.m3u", "live-primary.m3u", "live.txt", "health.json", "index.html"}
_SECRET_HEADERS = {"authorization", "cookie", "proxy-authorization", "x-api-key"}
_SUPPORTED_HEADERS = {"user-agent": "http-user-agent", "referer": "http-referrer"}


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _moment(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("时间必须带时区")
    return parsed.astimezone(timezone.utc)


def _expired(value: str | None, now: datetime) -> bool:
    return bool(value) and _moment(str(value)) <= now


def _clean_text(value: Any, *, attribute: bool = False) -> str:
    result = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    if "\x00" in result:
        raise ValueError("导出字段含非法控制字符")
    if attribute:
        result = result.replace('"', "'")
    return result[:512]


def _url(value: str) -> str:
    parsed = urlsplit(str(value))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("订阅地址必须是无内嵌凭据的 HTTP(S) URL")
    if any(char in value for char in ("\r", "\n", "\x00")):
        raise ValueError("地址含非法控制字符")
    return value


def _base_url(value: str) -> str:
    _url(value)
    parsed = urlsplit(value)
    if parsed.query or parsed.fragment or ".." in unquote(parsed.path).split("/"):
        raise ValueError("base_url 不允许 query、fragment 或父目录")
    return value.rstrip("/") + "/"


def _relative(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("清单路径非法")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"..", ".", ""} for part in value.split("/")) or ":" in value:
        raise ValueError("清单路径不能越界")
    return path


def _local_path(value: str, base: str) -> PurePosixPath | None:
    parsed, origin = urlsplit(value), urlsplit(base)
    if (parsed.scheme.lower(), parsed.netloc.lower()) != (origin.scheme.lower(), origin.netloc.lower()):
        return None
    path, prefix = unquote(parsed.path), unquote(origin.path)
    if not path.startswith(prefix):
        raise ValueError("同站依赖位于部署 base_url 之外")
    return _relative(path[len(prefix):])


def _walk_urls(value: Any):
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _walk_urls(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_urls(child)


def _has_secret(value: Any) -> bool:
    if isinstance(value, dict):
        return any(str(key).lower() in _SECRET_HEADERS or _has_secret(child) for key, child in value.items())
    if isinstance(value, list):
        return any(_has_secret(child) for child in value)
    return False


def _eligible_source(source: dict, now: datetime) -> bool:
    category = source.get("source_category", "automatic")
    if category == "aggregator" and source.get("config_status") != "pass":
        return False
    if category == "automatic" and source.get("kind") == "vod_config":
        return False
    return bool(source.get("enabled", True) and source.get("eligible", False) and not _expired(source.get("expires_at"), now))


def _live_exports(channels: list[dict], lines: list[dict], max_lines: int) -> tuple[dict[str, bytes], list[dict], set[str]]:
    """输出者按格式能力编码请求头；无法表达的头不能静默丢弃后发布。"""
    m3u, primary, txt = ["#EXTM3U"], ["#EXTM3U"], []
    issues: list[dict] = []
    exported: set[str] = set()
    grouped: dict[str, list[dict]] = {}
    for line in lines:
        grouped.setdefault(line["channel_id"], []).append(line)
    previous_group = None
    for channel in sorted(channels, key=lambda item: (str(item.get("group", "")), str(item.get("name", "")), item["channel_id"])):
        channel_lines = sorted(
            grouped.get(channel["channel_id"], []),
            key=lambda item: (-int(item.get("priority", 0)), item["line_id"]),
        )
        name = _clean_text(channel.get("name", channel["channel_id"]))
        group = _clean_text(channel.get("group", "其他"))
        accepted_m3u = 0
        accepted_txt: list[str] = []
        for line in channel_lines:
            line_id = line["line_id"]
            address = _url(line["url"])
            headers = line.get("headers", {})
            if not isinstance(headers, dict):
                raise ValueError("线路 headers 必须为对象")
            unsupported = set(str(key).lower() for key in headers) - set(_SUPPORTED_HEADERS)
            if unsupported:
                issues.append({"target_id": line_id, "format": "m3u", "code": "headers_not_representable"})
            elif accepted_m3u < max_lines:
                if any(any(char in str(value) for char in ("\r", "\n", "\x00")) for value in headers.values()):
                    raise ValueError("请求头含非法换行")
                metadata = '#EXTINF:-1 tvg-id="' + _clean_text(channel.get("epg_id") or channel["channel_id"], attribute=True) + '"'
                if channel.get("logo"):
                    metadata += ' tvg-logo="' + _clean_text(_url(channel["logo"]), attribute=True) + '"'
                metadata += ' group-title="' + _clean_text(group, attribute=True) + '",' + name
                block = [metadata]
                for key, value in sorted(headers.items(), key=lambda item: str(item[0]).lower()):
                    block.append("#EXTVLCOPT:" + _SUPPORTED_HEADERS[str(key).lower()] + "=" + str(value))
                block.append(address)
                m3u.extend(block)
                if accepted_m3u == 0:
                    primary.extend(block)
                accepted_m3u += 1
                exported.add(line_id)
            if headers:
                issues.append({"target_id": line_id, "format": "txt", "code": "headers_not_representable"})
            elif "#" in address or "," in name or "#" in name or "," in group or "#" in group:
                issues.append({"target_id": line_id, "format": "txt", "code": "delimiter_not_representable"})
            elif len(accepted_txt) < max_lines:
                accepted_txt.append(address)
        if accepted_txt:
            if group != previous_group:
                txt.append(group + ",#genre#")
                previous_group = group
            txt.append(name + "," + "#".join(accepted_txt))
    result = {
        "live.m3u": ("\n".join(m3u) + "\n").encode("utf-8"),
        "live-primary.m3u": ("\n".join(primary) + "\n").encode("utf-8"),
        "live.txt": ("\n".join(txt) + ("\n" if txt else "")).encode("utf-8"),
    }
    return result, issues, exported


def _copy_history(history: Path | None, out: Path, current_id: str, policy: dict, now: datetime) -> None:
    if history is None or not history.exists() or history.resolve() == out.resolve():
        return
    if not (history / "current.json").exists():
        return
    verify_release(history)
    keep_days = int(policy.get("keep_release_days", 7))
    max_versions = int(policy.get("max_kept_releases", 84))
    current_previous = json.loads((history / "current.json").read_text(encoding="utf-8"))["release_id"]
    versions: list[tuple[datetime, Path]] = []
    for path in (history / "releases").iterdir():
        if path.is_dir() and (path / "manifest.json").is_file():
            manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
            stamp = _moment(manifest["generated_at"])
            if now - stamp <= timedelta(days=keep_days) or path.name == current_previous:
                versions.append((stamp, path))
    previous_path = history / "releases" / current_previous
    retained = [previous_path]
    retained.extend(path for _, path in sorted(versions, key=lambda item: item[0], reverse=True) if path != previous_path)
    retained = retained[:max(1, max_versions - 1)]
    for path in retained:
        shutil.copytree(path, out / "releases" / path.name, dirs_exist_ok=True)
    # 同名历史版本也必须参与不可变内容比较，不能因使用新的临时目录而被覆盖。
    previous_same_id = history / "releases" / current_id
    if previous_same_id.is_dir() and previous_same_id not in retained:
        shutil.copytree(previous_same_id, out / "releases" / current_id, dirs_exist_ok=True)


def build_release(candidate: dict, base_url: str, out: Path, history_dir: Path | None = None) -> dict:
    """维护者构建候选时，仅发布显式 eligible 条目，并生成可自检的版本包。"""
    if not isinstance(candidate, dict) or candidate.get("schema_version") != 1:
        raise ValueError("不支持的候选 schema")
    release_id = candidate.get("release_id", "")
    if not isinstance(release_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", release_id) or release_id in {".", ".."}:
        raise ValueError("release_id 非法")
    for field in ("sources", "vod_sites", "channels", "lines", "observations"):
        if not isinstance(candidate.get(field, []), list):
            raise ValueError(field + " 必须是数组")
    base = _base_url(base_url)
    now = _moment(candidate["generated_at"])
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if out.is_symlink():
        raise ValueError("输出目录不能是符号链接")
    policy = candidate.get("policy", {}).get("publication", {})
    _copy_history(Path(history_dir) if history_dir else None, out, release_id, policy, now)
    prefix = "releases/" + release_id + "/"
    release_url = urljoin(base, prefix)
    version = out / "releases" / release_id
    payload: dict[str, bytes] = {}
    export_issues: list[dict] = []
    enabled_sources = {}
    source_endpoints = set()
    for source in sorted(candidate.get("sources", []), key=lambda item: (item.get("source_category", "automatic") != "aggregator", -int(item.get("priority", 0)))):
        if not _eligible_source(source, now):
            continue
        identity = (source.get("kind"), canonical_url(source.get("url", "")))
        if identity in source_endpoints:
            export_issues.append({"target_id": source["id"], "format": "all", "code": "duplicate_source_prefer_aggregator"})
            continue
        source_endpoints.add(identity)
        enabled_sources[source["id"]] = source
    sites = []
    seen_keys: set[str] = set()
    seen_apis = {}
    exported_sites = set()
    for site in sorted(candidate.get("vod_sites", []), key=lambda item: enabled_sources.get(item.get("source_id"), {}).get("source_category", "automatic") != "aggregator"):
        if not site.get("eligible") or site.get("merge_mode") != "unified" or site.get("source_id") not in enabled_sources:
            continue
        config = site.get("client_config")
        if not isinstance(config, dict) or not config.get("key"):
            raise ValueError("统一站点缺少 client_config/key")
        if config["key"] in seen_keys:
            raise ValueError("统一站点 key 重复")
        if _has_secret(config):
            raise ValueError("统一配置含私人凭据字段")
        seen_keys.add(config["key"])
        if config.get("type") in {0, 1, 4} and isinstance(config.get("api"), str):
            identity = (config["type"], canonical_url(config["api"]),
                        json.dumps({key: config.get(key) for key in ("ext", "jar", "headers")}, sort_keys=True, ensure_ascii=False))
            if identity in seen_apis:
                export_issues.append({"target_id": site["site_id"], "format": "vod", "code": "duplicate_site_prefer_aggregator"})
                continue
            seen_apis[identity] = site["site_id"]
        sites.append(config)
        exported_sites.add(site["site_id"])
    sites.sort(key=lambda item: str(item["key"]))
    lines = []
    for line in candidate.get("lines", []):
        if not line.get("enabled", True) or not line.get("eligible"):
            continue
        if not set(line.get("source_ids", [])) & set(enabled_sources):
            continue
        if _expired(line.get("known_expires_at"), now):
            export_issues.append({"target_id": line["line_id"], "format": "all", "code": "expired_target"})
            continue
        if _has_secret(line.get("headers", {})):
            export_issues.append({"target_id": line["line_id"], "format": "all", "code": "private_headers_excluded"})
            continue
        lines.append(line)
    channels = candidate.get("channels", [])
    channel_ids = [channel["channel_id"] for channel in channels]
    if len(channel_ids) != len(set(channel_ids)):
        raise ValueError("频道 ID 重复")
    if any(line["channel_id"] not in channel_ids for line in lines):
        raise ValueError("线路引用未知频道")
    live_files, live_issues, exported = _live_exports(channels, lines, int(policy.get("max_lines_per_channel", 3)))
    payload.update(live_files)
    export_issues.extend(live_issues)
    box = {"sites": sites, "lives": []}
    if exported:
        box["lives"] = [{"name": "我的聚合直播", "type": 0, "url": urljoin(release_url, "live.m3u")}]
    payload["box.json"] = _json_bytes(box)
    if sites:
        payload["vod.json"] = _json_bytes({"sites": sites})
    depot = {"urls": [{"name": "我的聚合 · 点播与直播" if sites or exported else "我的聚合 · 维护中", "url": urljoin(release_url, "box.json")} ]}
    for source_id, source in sorted(enabled_sources.items(), key=lambda item: (-int(item[1].get("priority", 0)), item[0])):
        if source.get("kind") != "vod_config":
            continue
        if source.get("publication") == "reference":
            address = _url(source["url"])
        else:
            independent = source.get("independent_config")
            if not isinstance(independent, dict):
                raise ValueError("快照来源缺少已归一化的 independent_config")
            if _has_secret(independent):
                raise ValueError("独立配置含私人凭据字段")
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", source_id):
                raise ValueError("来源 ID 非法")
            name = "sources/" + source_id + ".json"
            payload[name] = _json_bytes(independent)
            address = urljoin(release_url, name)
        depot["urls"].append({"name": _clean_text(source.get("name", source_id)), "url": address})
    payload["depot.json"] = _json_bytes(depot)
    report_candidate = dict(candidate)
    report_candidate["sources"] = [{**source, "eligible": source["id"] in enabled_sources} for source in candidate.get("sources", [])]
    report_candidate["vod_sites"] = [{**site, "eligible": site.get("site_id") in exported_sites} for site in candidate.get("vod_sites", [])]
    report_candidate["lines"] = [{**line, "eligible": line.get("line_id") in exported} for line in candidate.get("lines", [])]
    report = make_health_report(report_candidate, export_issues)
    report.setdefault("summary", {})["lines_eligible"] = len(exported)
    report["exported"] = {"m3u_lines": len(exported), "unified_sites": len(sites), "depot_entries": len(depot["urls"])}
    payload["health.json"] = _json_bytes(report)
    payload["index.html"] = render_report(report).encode("utf-8")
    max_file = int(policy.get("max_site_file_bytes", 20 * 1024 * 1024))
    if any(len(data) > max_file for data in payload.values()):
        raise ValueError("产物超过单文件预算")
    manifest = {
        "schema_version": 1,
        "release_id": release_id,
        "mirror_id": candidate.get("mirror_id", "local"),
        "generated_at": candidate["generated_at"],
        "code_revision": candidate.get("code_revision"),
        "base_state_revision": candidate.get("base_state_revision"),
        "base_url": base,
        "source_revisions": {source["id"]: source.get("revision") for source in candidate.get("sources", [])},
        "files": [{"path": path, "bytes": len(data), "sha256": _sha(data)} for path, data in sorted(payload.items())],
        "asset_dependencies": [],
        "coverage": {key: value for key, value in candidate.get("summary", {}).items() if isinstance(value, (int, float))},
        "fallback_source_ids": [source["id"] for source in enabled_sources.values() if source.get("using_snapshot")],
        "unverified_capabilities": [str(value) for value in candidate.get("unverified_capabilities", [])],
    }
    manifest_bytes = _json_bytes(manifest)
    if version.exists():
        previous = {str(file.relative_to(version).as_posix()): file.read_bytes() for file in version.rglob("*") if file.is_file()}
        if previous != {**payload, "manifest.json": manifest_bytes}:
            raise ValueError("不可变 release_id 已存在且内容不同")
    else:
        for path, data in {**payload, "manifest.json": manifest_bytes}.items():
            target = version.joinpath(*_relative(path).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    for name in _ROOT_FILES:
        if name in payload:
            (out / name).write_bytes(payload[name])
        elif (out / name).exists():
            (out / name).unlink()
    current = {
        "schema_version": 1, "release_id": release_id,
        "manifest": urljoin(release_url, "manifest.json"),
        "manifest_sha256": _sha(manifest_bytes),
        "generated_at": candidate["generated_at"],
        "base_url": base,
    }
    (out / "current.json").write_bytes(_json_bytes(current))
    total = sum(path.stat().st_size for path in out.rglob("*") if path.is_file())
    if total > int(policy.get("max_site_total_bytes", 500 * 1024 * 1024)):
        raise ValueError("站点总大小超过预算")
    verification = verify_release(out)
    return {"manifest": manifest, "current": current, "health": report, "verification": verification}


def verify_release(out: Path) -> dict:
    """发布前从磁盘重新验证清单、依赖和根入口，不能用构建时内存结论代替。"""
    out = Path(out)
    if not out.is_dir() or out.is_symlink():
        raise ValueError("产物目录不存在或为符号链接")
    if any(path.is_symlink() for path in out.rglob("*")):
        raise ValueError("产物不能包含符号链接")
    try:
        current = json.loads((out / "current.json").read_text(encoding="utf-8"))
        if current.get("schema_version") != 1:
            raise ValueError("current schema 不支持")
        release_id = current["release_id"]
        if not isinstance(release_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", release_id) or release_id in {".", ".."}:
            raise ValueError("current release_id 非法")
        base = _base_url(current["base_url"])
        version = out / "releases" / release_id
        manifest_path = version / "manifest.json"
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        if _sha(manifest_bytes) != current["manifest_sha256"]:
            raise ValueError("manifest 哈希不匹配")
        if current["manifest"] != urljoin(base, "releases/" + release_id + "/manifest.json"):
            raise ValueError("当前清单地址与 base_url 不一致")
        if manifest["release_id"] != release_id or manifest["base_url"] != base:
            raise ValueError("版本和镜像信息不一致")
        allowed = {"current.json"}
        seen_manifests = 0
        for directory in (out / "releases").iterdir():
            if not directory.is_dir():
                raise ValueError("releases 目录含意外文件")
            old_manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
            if old_manifest.get("schema_version") != 1 or old_manifest.get("release_id") != directory.name:
                raise ValueError("历史清单 schema 或版本 ID 不一致")
            _base_url(old_manifest["base_url"])
            entries = old_manifest["files"]
            names = [entry["path"] for entry in entries]
            if len(names) != len(set(names)) or not _REQUIRED <= set(names):
                raise ValueError("清单有重复路径或缺少必要文件")
            actual = {file.relative_to(directory).as_posix() for file in directory.rglob("*") if file.is_file()}
            if actual != set(names) | {"manifest.json"}:
                raise ValueError("版本目录含未登记或缺失文件")
            for entry in entries:
                name = entry["path"]
                if name not in _ROOT_FILES and not re.fullmatch(r"sources/[a-z][a-z0-9_]{1,63}\.json", name):
                    raise ValueError("版本清单包含未允许的文件类型")
                path = directory.joinpath(*_relative(entry["path"]).parts)
                data = path.read_bytes()
                if len(data) != entry["bytes"] or _sha(data) != entry["sha256"]:
                    raise ValueError("版本文件哈希或大小不匹配: " + entry["path"])
                allowed.add(path.relative_to(out).as_posix())
                if path.suffix == ".json":
                    decoded = json.loads(data)
                    if path.name not in {"health.json"}:
                        for address in _walk_urls(decoded):
                            dependency = _local_path(address, old_manifest["base_url"])
                            if dependency and not out.joinpath(*dependency.parts).is_file():
                                raise ValueError("缺少自有依赖: " + dependency.as_posix())
            for asset in old_manifest.get("asset_dependencies", []):
                if not re.fullmatch(r"assets/[0-9a-f]{64}/[A-Za-z0-9_.-]+\.(jar|js|py)", asset["path"]):
                    raise ValueError("共享资产路径或类型未登记")
                path = out.joinpath(*_relative(asset["path"]).parts)
                data = path.read_bytes()
                if len(data) != asset["bytes"] or _sha(data) != asset["sha256"]:
                    raise ValueError("共享资产哈希不匹配")
                allowed.add(path.relative_to(out).as_posix())
            allowed.add((directory / "manifest.json").relative_to(out).as_posix())
            seen_manifests += 1
        for name in _ROOT_FILES:
            if (version / name).exists():
                if not (out / name).is_file() or (out / name).read_bytes() != (version / name).read_bytes():
                    raise ValueError("根入口与当前版本不一致: " + name)
                allowed.add(name)
            elif (out / name).exists():
                raise ValueError("根入口有未登记文件: " + name)
        actual_out = {path.relative_to(out).as_posix() for path in out.rglob("*") if path.is_file()}
        if actual_out != allowed:
            raise ValueError("站点包含未登记文件")
        depot = json.loads((out / "depot.json").read_text(encoding="utf-8"))
        if not depot.get("urls") or depot["urls"][0]["url"] != urljoin(base, "releases/" + release_id + "/box.json"):
            raise ValueError("多仓默认入口不正确")
        for item in depot["urls"]:
            _url(item["url"])
        box = json.loads((out / "box.json").read_text(encoding="utf-8"))
        if not isinstance(box.get("sites"), list) or not isinstance(box.get("lives"), list):
            raise ValueError("box 缺少 sites/lives 数组")
        keys = [site["key"] for site in box["sites"]]
        if len(keys) != len(set(keys)):
            raise ValueError("站点 key 重复")
        expected_live = urljoin(base, "releases/" + release_id + "/live.m3u")
        if any(live.get("url") != expected_live for live in box["lives"]):
            raise ValueError("直播入口未引用同一不可变版本")
        m3u = (out / "live.m3u").read_text(encoding="utf-8").splitlines()
        if not m3u or m3u[0] != "#EXTM3U":
            raise ValueError("直播不是 M3U")
        return {"valid": True, "release_id": release_id, "files": len(actual_out), "retained_releases": seen_manifests}
    except (KeyError, TypeError, IndexError, AttributeError, OSError, json.JSONDecodeError) as exc:
        raise ValueError("产物验证失败: " + type(exc).__name__) from exc
