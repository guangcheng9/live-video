"""Two source origins, conservative resource deduplication, and evidence admission.

Discovery evidence is retained independently of the winning source category. A
configuration parsed from the aggregation directory needs structural evidence;
an automatically discovered playback source needs current access/media evidence.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


CATEGORY_LABELS = {"aggregator": "聚合站", "automatic": "自动获取"}
LIVE_STAGES = ("config", "reachability", "media", "decode")
NATIVE_STAGES = ("config", "catalog", "search", "detail", "resolve", "media", "decode")


def canonical_url(url: str) -> str:
    """Normalize endpoint spelling without discarding meaningful API parameters."""
    if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ValueError("source URL must be an HTTP/HTTPS string without whitespace")
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError as exc:
        raise ValueError("invalid source URL") from exc
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("source URL must be public HTTP/HTTPS without credentials")
    host = host.lower()
    if ":" in host:
        host = "[" + host + "]"
    netloc = host if port is None or (scheme, port) in {("http", 80), ("https", 443)} else host + ":" + str(port)
    path = parsed.path.rstrip("/")
    query = parse_qsl(parsed.query, keep_blank_values=True)
    if re.search(r"/provide/vod(?:/|$)", path.lower()):
        query = [(key, value) for key, value in query if (key, value) != ("ac", "list")]
    return urlunsplit((scheme, netloc, path, urlencode(sorted(query)), ""))


def _stable(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _is_plugin(row: dict) -> bool:
    api = row.get("api", "")
    kind = str(row.get("type", ""))
    ext = row.get("ext")
    has_parameters = bool(ext.strip()) if isinstance(ext, str) else bool(ext)
    return (kind == "3" or isinstance(api, str) and api.startswith("csp_")
            or kind == "4" and has_parameters)


def _urls(row: dict) -> list[str]:
    candidates = []
    if isinstance(row.get("api"), str):
        candidates.append(row["api"])
    if isinstance(row.get("url"), str):
        candidates.append(row["url"])
    if isinstance(row.get("urls"), list):
        candidates.extend(row["urls"])
    result = []
    for value in candidates:
        try:
            normalized = canonical_url(value)
        except (ValueError, TypeError):
            continue
        if normalized not in result:
            result.append(normalized)
    return result


def resource_key(row: dict) -> str:
    """Return identity for the primary resource; plugin dependencies stay distinct."""
    if _is_plugin(row):
        api = row.get("api", "")
        try:
            api = canonical_url(api)
        except ValueError:
            pass
        signature = {"type": str(row.get("type", "")), "api": api,
                     "ext": row.get("ext"), "jar": row.get("jar"),
                     "config_spider": row.get("config_spider")}
        return "plugin:" + sha256(_stable(signature).encode()).hexdigest()
    urls = _urls(row)
    if urls:
        return "url:" + urls[0]
    # Unrecognized/local entries cannot merge merely because their display name
    # or csp identifier looks similar. Keep the parent when no URL is available.
    identity = {key: row.get(key) for key in ("id", "parent_id", "key", "name", "api", "ext")}
    return "entry:" + sha256(_stable(identity).encode()).hexdigest()


def _instant(value) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


def assess_admission(row: dict, *, now=None, max_age_seconds=86400) -> dict:
    """Describe admission without converting absent/historical evidence to pass.

    ``validation.stages`` maps stage names to ``"pass"`` or a dictionary with
    ``result`` and optional ``checked_at``. Stage timestamps take precedence
    over ``validation.checked_at``. A saved complete aggregation configuration
    is immutable, so its structural parse does not expire.
    """
    owner = row.get("owner")
    validation = row.get("validation")
    validation = validation if isinstance(validation, dict) else {}
    if owner == "aggregator":
        required = ["config"]
        eligible = validation.get("result") == "pass" and validation.get("complete") is True and validation.get("schema_valid") is True
        return {"eligible": eligible, "reason": "配置解析通过" if eligible else "配置未完整解析或结构校验未通过", "required_stages": required}
    if owner != "automatic":
        return {"eligible": False, "reason": "来源分类无效", "required_stages": []}
    kind = row.get("kind_group") or row.get("kind")
    if kind in {"live", "live_m3u", "live_txt"}:
        required = list(LIVE_STAGES)
    elif kind in {"api", "vod_api", "vod_native"}:
        required = list(NATIVE_STAGES)
    else:
        return {"eligible": False, "reason": "自动获取项尚未提供逐站访问和播放证据", "required_stages": list(NATIVE_STAGES)}
    current = _instant(now) if now is not None else datetime.now(timezone.utc)
    if current is None:
        raise ValueError("now must include a timezone")
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, (int, float)) or not 0 < max_age_seconds < float("inf"):
        raise ValueError("max_age_seconds must be finite and positive")
    stages = validation.get("stages")
    stages = stages if isinstance(stages, dict) else {}
    missing, failed, expired = [], [], []
    for stage in required:
        evidence = stages.get(stage)
        if evidence is None:
            missing.append(stage)
            continue
        result = evidence.get("result") if isinstance(evidence, dict) else evidence
        if result != "pass":
            failed.append(stage)
            continue
        checked = _instant(evidence.get("checked_at", validation.get("checked_at")) if isinstance(evidence, dict) else validation.get("checked_at"))
        if checked is None or not 0 <= (current - checked).total_seconds() <= max_age_seconds:
            expired.append(stage)
    overall_failed = validation.get("result", "pass") != "pass"
    eligible = not (missing or failed or expired or overall_failed)
    problems = []
    if overall_failed:
        problems.append("本轮检测未通过")
    if missing:
        problems.append("缺少检测：" + "/".join(missing))
    if failed:
        problems.append("检测未通过：" + "/".join(failed))
    if expired:
        problems.append("检测证据缺少有效时间或已过期：" + "/".join(expired))
    return {"eligible": eligible, "reason": "访问和播放检测通过" if eligible else "；".join(problems), "required_stages": required}


def _evidence(row: dict, owner: str) -> dict:
    return {"owner": owner, "id": row.get("id"), "name": row.get("name"),
            "origin": row.get("origin"), "urls": deepcopy(row.get("urls", [])),
            "evidence": deepcopy(row.get("evidence", [])), "validation": deepcopy(row.get("validation", {}))}


def _validation_order(row: dict) -> tuple:
    validation = row.get("validation")
    validation = validation if isinstance(validation, dict) else {}
    stages = validation.get("stages")
    stages = stages if isinstance(stages, dict) else {}
    timestamps = [_instant(validation.get("checked_at"))]
    timestamps.extend(_instant(value.get("checked_at")) for value in stages.values() if isinstance(value, dict))
    checked = max((value for value in timestamps if value is not None), default=datetime.min.replace(tzinfo=timezone.utc))
    passed = sum((value.get("result") if isinstance(value, dict) else value) == "pass" for value in stages.values())
    return checked, len(stages), passed


def merge_sources(aggregator_rows: list[dict], automatic_rows: list[dict]) -> list[dict]:
    """Merge exact resource duplicates with aggregation-directory precedence.

    Multiple declared mirror URLs do not union separate aggregation entries.
    An automatic item can match an aggregation mirror, but that match does not
    add aliases and therefore cannot bridge unrelated entries. If a mirror is
    shared by separate aggregation groups, retain those groups and attach the
    automatic evidence to a deterministic winner, recording every matched ID.
    Input records and their original validation evidence remain untouched.
    """
    output, index, aliases = [], {}, {}
    for owner, rows in (("aggregator", aggregator_rows), ("automatic", automatic_rows)):
        for original in rows:
            row = deepcopy(original)
            row["owner"] = owner
            key = resource_key(row)
            target = index.get(key)
            alias_matches = []
            if target is None and owner == "automatic" and not _is_plugin(row):
                matches = {candidate for url in _urls(row) for candidate in aliases.get(url, set())}
                if matches:
                    alias_matches = sorted(matches, key=lambda candidate: output[candidate]["resource_key"])
                    target = alias_matches[0]
            if target is None:
                row.update(resource_key=key, source_category=owner, source_category_label=CATEGORY_LABELS[owner],
                           discovery_channels=[owner], discovery_evidence=[_evidence(original, owner)],
                           merged_ids=[original.get("id")] if original.get("id") is not None else [], duplicate_count=0)
                index[key] = len(output)
                output.append(row)
                if owner == "aggregator" and not _is_plugin(row):
                    for url in _urls(row):
                        aliases.setdefault(url, set()).add(len(output) - 1)
                continue
            winner = output[target]
            if owner == "aggregator" and not _is_plugin(row):
                # A second saved directory record can declare additional
                # mirrors for the same primary configuration. Those aliases
                # have aggregation provenance and must also win over automatic.
                for url in _urls(row):
                    aliases.setdefault(url, set()).add(target)
            winner["duplicate_count"] += 1
            if owner not in winner["discovery_channels"]:
                winner["discovery_channels"].append(owner)
            record = _evidence(original, owner)
            if len(alias_matches) > 1:
                record["matched_aggregator_ids"] = [output[candidate].get("id") for candidate in alias_matches]
            if record not in winner["discovery_evidence"]:
                winner["discovery_evidence"].append(record)
            if original.get("id") is not None and original["id"] not in winner["merged_ids"]:
                winner["merged_ids"].append(original["id"])
            # Prefer a successful structural parse when duplicate aggregation
            # evidence includes both an incomplete request and a complete copy.
            if owner == winner["owner"] == "aggregator" and assess_admission(row)["eligible"] and not assess_admission(winner)["eligible"]:
                # The successful parse and its materialized source are one
                # evidence unit. Retain stable display identity/provenance,
                # but do not pair a new digest with a missing or stale snapshot.
                for field in ("validation", "snapshot", "test_time", "tested", "status", "status_group",
                              "reason", "url", "urls", "api", "type", "ext", "jar", "config_spider",
                              "line", "kind", "kind_group", "size_note"):
                    if field in row:
                        winner[field] = deepcopy(row[field])
                    elif field in {"snapshot", "test_time", "tested", "status", "status_group", "reason"}:
                        winner.pop(field, None)
            elif owner == winner["owner"] == "automatic" and _validation_order(row) > _validation_order(winner):
                # The newest attempt owns admission, including a new failure.
                # Never assemble a synthetic pass from stages of separate runs.
                winner["validation"] = deepcopy(row.get("validation", {}))
    for row in output:
        row["admission"] = assess_admission(row)
    return output
