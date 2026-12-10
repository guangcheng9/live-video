"""Extract every saved user-directory site and inspect declared public sources.

Only bounded HTTP reads and data parsing are used. No upstream plugin is run.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from livevideo.fetcher import Budget, FetchError, Fetcher
from build_source_review import ROOT, WORK, parse_config, read_json, safe_url, static_sites


def now():
    return datetime.now(timezone.utc).isoformat()


def write(name, value):
    (WORK / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def canonical(url):
    parsed = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if (k, v) != ("ac", "list")]
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), urlencode(query), ""))


def extract():
    user = read_json(WORK / "user-reference.json")
    previous = read_json(WORK / "user-extracted-sites.json") if (WORK / "user-extracted-sites.json").exists() else {}
    previous_catalogs = {row["url"]: row.get("catalog", {}) for row in previous.get("apis", [])}
    sites = static_sites(user)
    apis = {}
    for row in sites:
        if row["role"] != "直接 HTTP API" or not safe_url(row["api"]):
            continue
        key = canonical(row["api"])
        api = apis.setdefault(key, {"id": "user-api-" + sha256(key.encode()).hexdigest()[:12],
                                   "url": key, "owner": "user", "provenance": "user_provided_derivative",
                                   "names": [], "parents": [], "original_urls": [], "types": [],
                                   "catalog": {"result": "not_tested"}, "playback_tested": False})
        for field, value in (("names", row["name"]), ("parents", row["parent"]), ("original_urls", row["api"]), ("types", row["type"])):
            if value not in api[field]:
                api[field].append(value)
    result = {"generated_at": now(), "scope": "Only complete parsed TVBox configuration snapshots. Raw site entries include duplicates across configurations.",
              "site_records": len(sites), "type_counts": dict(Counter(row["type"] for row in sites)),
              "raw_direct_api_urls": len({row["api"] for row in sites if row["role"] == "直接 HTTP API"}),
              "normalized_direct_api_endpoints": len(apis), "sites": sites, "apis": list(apis.values())}
    for api in result["apis"]:
        if previous_catalogs.get(api["url"]):
            api["catalog"] = previous_catalogs[api["url"]]
    if previous.get("completed_at"):
        result["completed_at"] = previous["completed_at"]
    result["catalog_counts"] = dict(Counter(row["catalog"]["result"] for row in result["apis"]))
    write("user-extracted-sites.json", result)
    return user, result


def request(url, token, budget, max_bytes=3 * 1024 * 1024):
    parsed = urlsplit(url)
    # Explicit ports are carried from the declared public URL; DNS/private and redirect checks remain active.
    ports = [parsed.port] if parsed.port is not None else [80, 443]
    fetcher = Fetcher(budget)
    result = {"checked_at": now(), "url": url, "result": "fail", "playback_tested": False}
    try:
        response = fetcher.get(quote(url, safe=":/?&=%+#|"), [parsed.hostname], max_bytes=max_bytes,
                               timeout=12, retries=0, allowed_ports=ports)
        data = response.data
        path = WORK / "expanded-samples" / (token + ".txt")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        result.update(http_status=response.status, bytes=len(data), sha256=sha256(data).hexdigest(),
                      duration_ms=response.duration_ms, path=str(path), complete=True)
        return result, data
    except FetchError as exc:
        result.update(error_code=exc.code, http_status=exc.status)
        if exc.code in {"host_not_allowed", "network_unsupported"}:
            result["result"] = "blocked"
        elif exc.code == "skipped_budget":
            result["result"] = "skipped"
        return result, None
    except (ValueError, OSError) as exc:
        result.update(error_code="invalid_endpoint", error_type=type(exc).__name__)
        return result, None


def catalog(api, budget):
    parts = urlsplit(api["url"])
    # Type 0/1/4 alone does not prove a MacCMS endpoint: JSON guides and custom T4 require separate adapters.
    if not ("/provide/vod" in parts.path.lower() and "/at/xml" not in parts.path.lower() and "/at/m3u8" not in parts.path.lower()):
        return {"checked_at": now(), "result": "not_supported", "error_code": "custom_adapter_or_nonstandard_api", "playback_tested": False}
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["ac"] = "list"
    url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
    result, data = request(url, api["id"], budget)
    if data is None:
        return result
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        result.update(result="fail", error_code="invalid_json")
        return result
    if isinstance(payload, dict) and isinstance(payload.get("class"), list) and isinstance(payload.get("list"), list):
        result.update(result="pass", classes=len(payload["class"]), items=len(payload["list"]),
                      error_code=None, scope="catalog_only_no_function_or_media_claim")
    else:
        result.update(result="fail", error_code="class_or_list_missing")
    return result


def live(entry, budget, max_bytes=3 * 1024 * 1024):
    validation = entry.get("staticValidation", {})
    if validation.get("status") == "parsed" and validation.get("complete"):
        return {"entry_id": entry["id"], "name": entry["name"], "result": "parsed", "scope": "previous_saved_static_sample", **validation}
    url = next(item["url"] for item in entry["mirrors"] if item["url"].startswith("https://0.12yue.de5.net/"))
    result, data = request(url, entry["id"], budget, max_bytes=max_bytes)
    result.update(entry_id=entry["id"], name=entry["name"])
    if data is None:
        return result
    text = data.decode("utf-8-sig", errors="replace")
    if text.lstrip().startswith("#EXTM3U"):
        urls = [line.strip() for line in text.splitlines() if line.strip().startswith(("http://", "https://", "rtsp://", "rtmp://", "udp://"))]
        result.update(result="parsed", format="m3u", entries=sum(line.lstrip().startswith("#EXTINF") for line in text.splitlines()),
                      stream_urls=len(urls), unique_stream_urls=len(set(urls)), scope="playlist_structure_only_streams_not_probed")
    elif any(re.search(r",\s*(?:https?|rtsp|udp|rtmp)://", line) for line in text.splitlines()):
        result.update(result="parsed", format="tvbox_txt", entries=sum(bool(re.search(r",\s*(?:https?|rtsp|udp|rtmp)://", line)) for line in text.splitlines()),
                      scope="playlist_structure_only_streams_not_probed")
    elif text.lstrip().startswith(("<html", "<!DOCTYPE", "<!doctype")):
        result.update(result="fail", error_code="html_instead_of_playlist")
    else:
        result.update(result="not_supported", error_code="playlist_format_not_supported")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--retry-large", action="store_true")
    args = parser.parse_args()
    user, result = extract()
    print(json.dumps({key: value for key, value in result.items() if key not in {"sites", "apis"}}, ensure_ascii=False), flush=True)
    if args.retry_large:
        saved = read_json(WORK / "user-live-inspection.json")
        budget = Budget(32 * 1024 * 1024, 60)
        for index, row in enumerate(saved["entries"]):
            if row.get("error_code") != "response_too_large":
                continue
            entry = next(e for e in user["entries"] if e["id"] == row["entry_id"])
            answer = live(entry, budget, max_bytes=12 * 1024 * 1024)
            answer["previous_limit_bytes"] = 3 * 1024 * 1024
            saved["entries"][index] = answer
            print(json.dumps({"entry_id": row["entry_id"], "result": answer["result"], "bytes": answer.get("bytes")}), flush=True)
        saved["counts"] = dict(Counter(row["result"] for row in saved["entries"]))
        saved["completed_at"] = now()
        write("user-live-inspection.json", saved)
        return
    if not args.probe:
        return
    budget = Budget(180 * 1024 * 1024, 300)
    live_results = []
    apis = result["apis"]
    jobs = []
    for api in apis:
        jobs.append(("api", api))
    for entry in user["entries"]:
        if entry["entryKind"] == "live_playlist":
            jobs.append(("live", entry))
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = {pool.submit(catalog if kind == "api" else live, item, budget): (kind, item) for kind, item in jobs}
        for index, future in enumerate(as_completed(pending), 1):
            kind, item = pending[future]
            try:
                answer = future.result()
            except Exception as exc:
                answer = {"result": "collector_error", "error_type": type(exc).__name__, "playback_tested": False}
            if kind == "api":
                item["catalog"] = answer
            else:
                live_results.append(answer)
            result["catalog_counts"] = dict(Counter(api["catalog"]["result"] for api in apis))
            result["completed_at"] = now()
            write("user-extracted-sites.json", result)
            write("user-live-inspection.json", {"generated_at": now(), "scope": "Static playlist parsing only; no individual stream playback.",
                                               "counts": dict(Counter(row.get("result") for row in live_results)), "entries": live_results})
            print(f"{index}/{len(jobs)} {kind} {item['id']} {answer.get('result')} {answer.get('error_code') or ''}", flush=True)
    print(json.dumps({"api_catalog": result["catalog_counts"], "live_structure": dict(Counter(row.get("result") for row in live_results))}), flush=True)


if __name__ == "__main__":
    main()
