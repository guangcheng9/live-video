"""Build the local source inventory and coverage audit page.

This reads only saved JSON/config snapshots. It never executes third-party code.
"""
from __future__ import annotations

import collections
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import sys
import shutil
from zipfile import ZipFile, ZIP_DEFLATED
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from livevideo.research_report import render_source_review
from livevideo.source_catalog import assess_admission
from catalog_live import build_live_catalog
from catalog_client import build_client_config


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".work" / "source-review-20261209"
OUT = WORK / "final-report"
CATALOG = ROOT / '.work/source-catalog-20261210'


def current_data(catalog: dict, *, published=False):
    inventory = catalog['sources']
    for row in inventory:
        row['admission'] = assess_admission(row)
    summary = {owner: {'total': sum(r['owner'] == owner for r in inventory),
                       'eligible': sum(r['owner'] == owner and r['admission']['eligible'] for r in inventory),
                       'rejected': sum(r['owner'] == owner and not r['admission']['eligible'] for r in inventory)}
               for owner in ('aggregator', 'automatic')}
    duplicates = sum(r.get('duplicate_count', 0) for r in inventory)
    return {
        'generated_at': datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds'),
        'snapshot_note': '本轮实测: ' + catalog['generated_at'] + '；网络 ' + str(catalog.get('network', 'unknown')),
        'publication_note': '公开发布构建' if published else '本地报告 · 未推送或发布',
        'inventory': inventory, 'admission_summary': summary,
        'facts': [
            {'label': '聚合站目录', 'value': str(catalog['directory_entries']) + ' 个独立配置地址',
             'note': '从指定聚合站重新读取目录；自定义组的多个配置分别解析，镜像只保留为证据。'},
            {'label': '直播地址展开', 'value': str(catalog['expanded_live_urls']) + ' 个去重节目地址',
             'note': '用于识别与自动获取的重复线路；整份聚合清单只承诺结构解析。'},
            {'label': '重复发现', 'value': str(duplicates) + ' 条记录已汇总',
             'note': '同一资源在两类中出现时统一取聚合站，原发现渠道保存在 JSON 证据内。'},
            {'label': '自动获取播放范围', 'value': '访问 / 功能 / 媒体 / 短解码',
             'note': '逐端点、逐线路检测；远程大清单和完整配置仅访问成功时不会整批算作可播。'},
        ],
        'findings': [], 'provenance': [
            {'category': '聚合站', 'source': '0.12yue.de5.net', 'url': catalog['origin_url'],
             'scope': '目录、配置内部站点、直播清单及与自动获取重复的资源',
             'method': '完整拉取后解析 JSON/JSONC/M3U/TXT；失败配置不进入导出。'},
            {'category': '自动获取', 'source': '此前助手发现的 GitHub / API / 直播线路',
             'url': 'https://github.com/guangcheng9/live-video',
             'scope': '去掉聚合站重复项后的独立候选',
             'method': '本轮访问、API 功能、媒体样本和 FFmpeg 短解码；未通过或缺证据的项目保留原因。'},
        ],
        'limitations': [
            '聚合站的准入表示导出配置能解析；插件型站点没有执行上游插件，未据此承诺站内所有节目可播。',
            '自动获取只纳入本轮抽样访问、功能、媒体识别和短时解码通过项；24 小时后需重新验证，报告重建会重新计算准入。',
            '直播大清单中的候选不整体继承个别线路的成功；失败和未覆盖项目不进入可用订阅。',
            '本轮未进行电视端操作和长时间播放；检测网络是 ' + str(catalog.get('network', 'unknown')) + '。',
        ],
        'downloads': [
            {'name': '完整来源与准入证据 JSON', 'path': 'source-catalog.json'},
            {'name': '聚合站已解析配置台账', 'path': 'aggregator-sources.json'},
            {'name': '自动获取可播台账', 'path': 'automatic-sources.json'},
            {'name': '聚合站多仓订阅', 'path': 'aggregator-depot.json'},
            {'name': '自动获取点播配置', 'path': 'automatic-vod.json'},
            {'name': '自动获取可播直播', 'path': 'automatic-live.m3u'},
            {'name': '两类统一入口', 'path': 'depot.json'},
        ],
        'counts': {**summary, 'merged_duplicate_records': duplicates},
        'native': [], 'lines': [], 'line_exclusions': [], 'manifests': [], 'external_evidence': [],
        'validation_note': '本轮检测记录见每个来源的检测阶段和可下载 JSON。',
    }


def build_current(catalog_dir: Path, output: Path, base_url: str, *, published=False):
    catalog = read_json(catalog_dir / 'source-catalog.json')
    # A parsed-status flag alone cannot authorize missing/tampered snapshots.
    from livevideo.config_parser import parse_config_text
    snapshot_checks = {}
    for row in catalog['sources']:
        snapshot = row.get('snapshot')
        if row['owner'] != 'aggregator':
            continue
        try:
            if not snapshot:
                raise ValueError('missing_snapshot')
            path = (catalog_dir / snapshot).resolve()
            path.relative_to(catalog_dir.resolve())
            if snapshot not in snapshot_checks:
                raw = path.read_bytes()
                digest = sha256(raw).hexdigest()
                if path.suffix == '.json':
                    payload = parse_config_text(raw.decode('utf-8-sig'))
                    if contains_inline_credentials(payload):
                        raise ValueError('embedded_credentials')
                elif not raw.lstrip().startswith(b'#EXTM3U'):
                    raise ValueError('invalid_playlist_snapshot')
                snapshot_checks[snapshot] = digest
            if snapshot_checks[snapshot] != row['validation'].get('sha256'):
                raise ValueError('snapshot_sha256_mismatch')
        except (ValueError, OSError, UnicodeError) as exc:
            row['validation'] = {**row.get('validation', {}), 'result': 'fail', 'schema_valid': False, 'error': str(exc)}
            if str(exc) == 'embedded_credentials':
                row.pop('snapshot', None)
    data = current_data(catalog, published=published)
    output.mkdir(parents=True, exist_ok=True)
    config_output = output / 'configs'
    if config_output.is_symlink():
        raise ValueError('output configs directory must not be a symlink')
    if config_output.exists():
        shutil.rmtree(config_output)
    for row in data['inventory']:
        if row['owner'] != 'aggregator' or not row['admission']['eligible'] or not row.get('snapshot'):
            continue
        source_path = (catalog_dir / row['snapshot']).resolve()
        source_path.relative_to(catalog_dir.resolve())
        target_path = config_output / Path(row['snapshot']).relative_to('configs')
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, target_path)
    def save(name, value):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    save('source-catalog.json', catalog)
    save('source-review.json', data)
    accepted = [r for r in data['inventory'] if r['admission']['eligible']]
    for owner in ('aggregator', 'automatic'):
        save(owner + '-sources.json', [r for r in accepted if r['owner'] == owner])
    # Regenerate executable automatic subscriptions from current (TTL checked)
    # admission, never copy a previously accepted but now expired playlist.
    auto_vod = {'sites': [{'key': r['id'], 'name': r['name'], 'type': 1, 'api': r['urls'][0], 'searchable': 1, 'quickSearch': 1, 'filterable': 1}
                          for r in accepted if r['owner'] == 'automatic' and r['kind_group'] == 'api']}
    save('automatic-vod.json', auto_vod)
    live = ['#EXTM3U']
    for row in accepted:
        if row['owner'] == 'automatic' and row.get('line'):
            address = row['urls'][0]
            if row['line'].get('headers'):
                address += '|' + urlencode(row['line']['headers'])
            live.extend(['#EXTINF:-1,' + row['name'].replace('\n', ' ').replace('\r', ' '), address])
    (output / 'automatic-live.m3u').write_text('\n'.join(live) + '\n', encoding='utf-8')
    live_summary = build_live_catalog(catalog_dir, accepted, output)
    prefix = base_url.rstrip('/') + '/'
    configs = [r for r in accepted if r['owner'] == 'aggregator' and r['kind_group'] == 'config' and r.get('snapshot')]
    aggregator_live = [r for r in accepted if r['owner'] == 'aggregator' and r['kind_group'] == 'live' and r.get('snapshot') and not r.get('line')]
    aggregate_entries = []
    for row in configs:
        config = read_json(catalog_dir / row['snapshot'])
        if isinstance(config.get('urls'), list) and not config.get('sites'):
            # Keep the top-level subscription a single depot, since clients do
            # not consistently support depots that point to another depot.
            aggregate_entries.extend({'name': row['name'] + ' / ' + str(child.get('name', '配置')), 'url': child['url']}
                                     for child in config['urls'])
        else:
            aggregate_entries.append({'name': row['name'], 'url': prefix + row['snapshot']})
    if aggregator_live:
        save('aggregator-live.json', {'sites': [], 'lives': [{'name': '聚合直播 · 已解析候选', 'type': 0, 'url': prefix + 'aggregator-live.m3u'}]})
        aggregate_entries.append({'name': '聚合站 · 已解析直播清单', 'url': prefix + 'aggregator-live.json'})
    save('aggregator-depot.json', {'urls': aggregate_entries})
    auto_box = dict(auto_vod)
    if len(live) > 1:
        auto_box['lives'] = [{'name': '自动获取', 'type': 0, 'url': prefix + 'automatic-live.m3u'}]
    save('automatic-box.json', auto_box)
    client = build_client_config(catalog_dir, accepted, output, base_url)
    entries = [{**r, 'name': '聚合站 / ' + r['name']} for r in aggregate_entries]
    if auto_vod['sites'] or len(live) > 1:
        entries.append({'name': '自动获取', 'url': prefix + 'automatic-box.json'})
    save('depot.json', {'urls': entries})
    data['client_access'] = client
    data['live_catalog'] = live_summary
    data['findings'] = [
        {'title': '夜神使用单仓接入', 'body': '当前夜神 TVBox 不支持本目录的 urls 多仓格式。配置地址填写本站 box.json；它保留一份完整聚合配置及当轮通过的自动原生站，当前共 ' + str(client['sites']) + ' 个站点。其他完整配置地址见 client-access.json，可单独填入配置栏切换。'},
        {'title': '直播使用统一清单', 'body': '独立直播地址填写本站 live.m3u。统一清单含 ' + str(live_summary['group_count']) + ' 个分组、' + str(live_summary['channel_count']) + ' 个去重频道名、' + str(live_summary['grouped_channel_count']) + ' 个分组内频道条目、' + str(live_summary['line_count']) + ' 条候选线路；聚合部分仅完成结构解析，目录计数不代表终端实显或实播通过数。'},
    ]
    data['downloads'] = [
        {'name': '夜神兼容单仓配置', 'path': 'client-box.json'},
        {'name': '全部配置切换地址', 'path': 'client-access.json'},
        {'name': '聚合直播统一候选清单', 'path': 'aggregator-live.m3u'},
        {'name': '直播来源与分组台账', 'path': 'aggregator-live-inventory.json'},
        *data['downloads'],
    ]
    save('source-review.json', data)
    (output / 'index.html').write_text(render_source_review(data), encoding='utf-8')
    print(json.dumps(data['counts'], ensure_ascii=False, indent=2))


_CREDENTIAL_FIELD = re.compile(r'(?:cookie|password|passwd|authorization|access[_-]?token|refresh[_-]?token|session[_-]?id|client[_-]?secret)', re.I)


def contains_inline_credentials(value):
    """Do not republish literal login credentials embedded in parsed configs.

    URL/file references are configuration dependencies, not cookie contents.
    Values are inspected locally and never included in diagnostics.
    """
    if isinstance(value, dict):
        for key, child in value.items():
            if _CREDENTIAL_FIELD.search(str(key)) and isinstance(child, (str, int, float)):
                text = str(child).strip()
                if text and not text.lower().startswith(('http://', 'https://', 'file://')):
                    return True
            if contains_inline_credentials(child):
                return True
    elif isinstance(value, list):
        return any(contains_inline_credentials(child) for child in value)
    return False


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def relaxed_json(text: str):
    """Parse common JSON-with-comments/trailing-commas without evaluating code."""
    chars = []
    i = 0
    quoted = False
    escaped = False
    while i < len(text):
        char = text[i]
        if quoted:
            chars.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            i += 1
            continue
        if char == '"':
            quoted = True
            chars.append(char)
            i += 1
            continue
        if text[i:i + 2] == "//":
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        if text[i:i + 2] == "/*":
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        chars.append(char)
        i += 1
    clean = "".join(chars)
    chars = []
    i = 0
    quoted = False
    escaped = False
    while i < len(clean):
        char = clean[i]
        if quoted:
            chars.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            i += 1
            continue
        if char == '"':
            quoted = True
            chars.append(char)
            i += 1
            continue
        if char == ",":
            j = i + 1
            while j < len(clean) and clean[j].isspace():
                j += 1
            if j < len(clean) and clean[j] in "]}":
                i += 1
                continue
        chars.append(char)
        i += 1
    return json.loads("".join(chars))


def safe_url(value: str) -> bool:
    try:
        parts = urlsplit(str(value))
        return parts.scheme in {"http", "https"} and bool(parts.hostname) and not parts.username and not parts.password
    except ValueError:
        return False


def normalized_api(value: str) -> str:
    parts = urlsplit(value)
    query = [(key, item) for key, item in parse_qsl(parts.query, keep_blank_values=True)
             if (key, item) != ("ac", "list")]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))


def parse_config(path: Path):
    try:
        payload = relaxed_json(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError, UnicodeError):
        return None
    return payload if isinstance(payload, dict) else None


def static_sites(user_doc: dict):
    rows = []
    seen = set()
    for entry in user_doc.get("entries", []):
        validation = entry.get("staticValidation", {})
        paths = []
        if validation.get("status") == "parsed" and validation.get("complete") and validation.get("path"):
            paths.append((validation["path"], validation.get("sha256")))
        for alternative in entry.get("alternativeValidations", []):
            if alternative.get("status") == "parsed" and alternative.get("complete") and alternative.get("path"):
                paths.append((alternative["path"], alternative.get("sha256")))
        for path_value, digest in paths:
            path = Path(path_value)
            if not path.is_absolute():
                path = ROOT / path
            payload = parse_config(path)
            if not isinstance(payload, dict) or not isinstance(payload.get("sites"), list):
                continue
            source_key = entry["id"] + ":" + (digest or path.name)
            for index, site in enumerate(payload["sites"]):
                if not isinstance(site, dict):
                    continue
                api = site.get("api")
                kind = str(site.get("type", ""))
                row_key = (source_key, index)
                if row_key in seen:
                    continue
                seen.add(row_key)
                if isinstance(api, str) and safe_url(api):
                    role = "直接 HTTP API" if kind in {"0", "1", "4"} else "插件 / 规则站点"
                else:
                    role = "插件 / 规则站点" if kind == "3" or str(api).startswith("csp_") else "未识别站点"
                rows.append({
                    "parent": entry.get("name", entry["id"]),
                    "parent_id": entry["id"],
                    "name": str(site.get("name") or site.get("key") or "未命名站点"),
                    "key": str(site.get("key") or ""),
                    "type": kind,
                    "role": role,
                    "api": api if isinstance(api, str) else "",
                    "ext": site.get("ext"),
                    "jar": site.get("jar"),
                    "config_spider": payload.get("spider"),
                    "original_site": site,
                    "static_source": str(path),
                    "playback": "未测试",
                })
    return rows


def user_inventory(user_doc: dict):
    rows = []
    for entry in user_doc.get("entries", []):
        kind = entry.get("entryKind", "other")
        validation = entry.get("staticValidation", {})
        status = validation.get("status", "not_tested")
        if status in {"parsed", "alternatives_inspected"}:
            tested = "静态配置解析"
            reason = "结构可解析；playbackTested=false，未执行站点功能、媒体或终端播放。"
            status_group = "untested"
        elif status == "unparsed":
            tested = "HTTP/正文已取到"
            reason = validation.get("reason", "静态解析器未能解析；不等同于源失效。")
            status_group = "untested"
        elif status == "fetch_failed":
            tested = "请求失败"
            reason = validation.get("reason", validation.get("error", "请求失败，未进入播放测试。"))
            status_group = "untested"
        else:
            tested = "未抽样解析"
            reason = "目录条目已登记，但本次只对有限样本做静态解析，未执行播放测试。"
            status_group = "untested"
        if kind == "live_playlist" and (WORK / "user-live-inspection.json").exists():
            expanded = read_json(WORK / "user-live-inspection.json")
            current = next((row for row in expanded.get("entries", []) if row.get("entry_id") == entry.get("id")), None)
            if current:
                validation = current
                status = current.get("result", current.get("status", "not_tested"))
                tested = "直播清单结构解析" if status == "parsed" else "直播清单读取受限"
                reason = ("只读取节目清单，没有逐节目播放验证。" if status == "parsed" else
                          "超过 3 MB 读取上限，属于检测预算限制。" if current.get("error_code") == "response_too_large" else str(current.get("error_code", "未完成读取")))
        if kind == "tvbox_config":
            kind_group = "config"
            kind_label = "点播配置"
        elif kind == "live_playlist":
            kind_group = "live"
            kind_label = "直播清单"
        else:
            kind_group = "other"
            kind_label = "自定义配置组"
        urls = []
        for candidate in entry.get("candidateUrls", []):
            if isinstance(candidate, dict) and safe_url(candidate.get("url", "")):
                urls.append(candidate["url"])
        rows.append({
            "id": entry.get("id"), "name": entry.get("name", entry.get("id")), "owner": "user",
            "origin": "0.12yue.de5.net / 聚合目录", "kind": kind_label, "kind_group": kind_group,
            "status_group": status_group, "urls": list(dict.fromkeys(urls)),
            "origin_note": "用户提供的聚合目录派生条目；镜像域名保留为地址证据，不重复计为独立源。",
            "evidence": ["目录: " + str(entry.get("discoveredVia", "https://0.12yue.de5.net/")),
                         "静态状态: " + str(status)],
            "size_note": str(validation.get("playlistEntries", validation.get("entries", entry.get("advertisedSize") or ""))), "tested": tested,
            "test_time": str(validation.get("fetchedAt") or "2026-12-09 静态审计"),
            "status": "已解析，未做播放验证" if status in {"parsed", "alternatives_inspected"} else "未完成静态解析",
            "reason": reason,
        })
    for entry in user_doc.get("ancillaryDirectories", []):
        rows.append({
            "id": "ancillary-" + str(entry.get("name")), "name": entry.get("name", "附属目录"),
            "owner": "user", "origin": "0.12yue.de5.net / 聚合目录", "kind": str(entry.get("entryKind", "附属")),
            "kind_group": "other", "status_group": "untested", "urls": [entry["metadataUrl"]] if safe_url(entry.get("metadataUrl", "")) else [],
            "origin_note": "目录中的工具、下载、书源、音源或其他附属入口，未计入电视播放源。",
            "evidence": [str(entry.get("metadataUrl", ""))], "size_note": "", "tested": "未展开",
            "test_time": "2026-12-09 静态审计", "status": "不计入播放源", "reason": str(entry.get("reason", "非电视播放源")),
        })
    return rows


def assistant_inventory(doc: dict):
    rows = []
    for item in doc.get("items", []):
        role = item.get("role", "other")
        if role == "vod_api":
            kind_group, kind = "api", "原生 VOD API"
        elif role == "live_playlist":
            kind_group, kind = "live", "直播清单"
        elif role == "vod_manifest":
            kind_group, kind = "config", "完整配置清单"
        else:
            kind_group, kind = "other", "GitHub 项目 / 说明"
        inclusion = item.get("inclusion_status", "discovered_not_tested")
        if inclusion == "included_latest_local_build":
            status_group, status = "exported", "本地本轮已纳入"
        elif inclusion in {"registered_not_eligible_latest", "candidate_reference"}:
            status_group, status = "tested", "有检测但未纳入"
        elif inclusion == "registered_disabled":
            status_group, status = "disabled", "已停用"
        elif inclusion == "reference_only":
            status_group, status = "untested", "仅作参考"
        else:
            status_group, status = "untested", "已发现，未进入最新注册"
        stages = item.get("tested_stages", [])
        if status_group == "untested" and role == "vod_api" and stages:
            status_group, status = "tested", "历史抽样，未进入最新导出"
        reason = item.get("exclusion_reason") or status
        rows.append({
            "id": item.get("id"), "name": item.get("name", item.get("id")), "owner": "assistant",
            "origin": "此前 GitHub / API 调研", "kind": kind, "kind_group": kind_group,
            "status_group": status_group, "urls": [item["url"]] if safe_url(item.get("url", "")) else [],
            "origin_note": "独立助手调研证据；如同一地址也出现在用户聚合目录，页面仍保留两个发现渠道。",
            "evidence": ["发现来源: " + ", ".join(item.get("discovery", {}).get("origins", [])),
                         "阶段: " + ", ".join(stages or ["无"])],
            "size_note": "", "tested": ", ".join(stages or ["未测试"]),
            "test_time": "历史/本轮本地证据", "status": status, "reason": reason,
        })
    return rows


def line_rows(audit: dict):
    rows = []
    excluded = {item["line_id"]: item for item in audit.get("live_exclusions", [])}
    candidate = read_json(ROOT / ".work/continuation-20261209-validation/round-2.json")
    channels = {row["channel_id"]: row for row in candidate["channels"]}
    for item in candidate["lines"]:
        obs = [row for row in candidate["observations"] if row.get("target_id") == item["line_id"]]
        def stage_text(stage):
            record = next((row for row in obs if row.get("stage") == stage), {})
            return str(record.get("result", "未执行")) + (" · " + record["error_code"] if record.get("error_code") else "")
        channel = channels[item["channel_id"]]
        rows.append({"name": channel["name"] + " " + channel.get("edition", "") + " / " + item["line_id"][-6:],
                     "media": stage_text("media"), "decode": stage_text("decode"),
                     "outcome": "已导出" if item.get("eligible") else excluded.get(item["line_id"], {}).get("reason_category", "未达双轮")})
    return rows


def native_rows(audit: dict):
    result = []
    for source in audit.get("sources", []):
        if source.get("kind") != "vod_native":
            continue
        rounds = source.get("rounds", [])
        def describe(record):
            failures = [row["stage"] + ": " + str(row.get("error_code") or row["result"])
                        for row in record.get("observations", []) if row.get("result") not in {"pass", "skipped", "unsupported"}]
            return "；".join(failures) if failures else "七阶段通过" if record.get("site_targets") else str(record.get("config_status"))
        result.append({"name": source.get("name", source.get("source_id")),
                       "round_1": describe(rounds[0]) if rounds else "—",
                       "round_2": describe(rounds[1]) if len(rounds) > 1 else "—",
                       "outcome": source.get("reason", source.get("reason_code", "—"))})
    return result


def make_data():
    user_doc = read_json(WORK / "user-reference.json")
    assistant_doc = read_json(WORK / "assistant-inventory.json")
    audit = read_json(WORK / "audit.json")
    validation = read_json(ROOT / ".work" / "continuation-20261209" / "validation-summary.json")
    users = user_inventory(user_doc)
    assistants = assistant_inventory(assistant_doc)
    sites = static_sites(user_doc)
    expanded = read_json(WORK / "user-extracted-sites.json") if (WORK / "user-extracted-sites.json").exists() else {"apis": []}
    live_expanded = read_json(WORK / "user-live-inspection.json") if (WORK / "user-live-inspection.json").exists() else {"counts": {}, "entries": []}
    assistant_api_keys = {normalized_api(item["url"]) for item in assistant_doc["items"] if item.get("role") == "vod_api" and safe_url(item.get("url", ""))}
    api_rows = []
    for api in expanded.get("apis", []):
        status = api.get("catalog", {})
        passed = status.get("result") == "pass"
        api_rows.append({"id": api["id"], "name": " / ".join(api["names"][:3]), "owner": "both" if normalized_api(api["url"]) in assistant_api_keys else "user",
                         "origin": "用户目录内部 API 提取；双方重合项保留此前助手证据", "kind": "直接 HTTP API", "kind_group": "api",
                         "status_group": "tested" if passed or status.get("result") == "fail" else "untested",
                         "urls": api["original_urls"], "origin_note": "提取自: " + "、".join(api["parents"]),
                         "evidence": ["目录结果: " + str(status.get("result")), "错误代码: " + str(status.get("error_code")),
                                      "响应 SHA-256: " + str(status.get("sha256", "未取得完整响应"))],
                         "size_note": "type " + "/".join(api["types"]),
                         "tested": "目录结构通过" if passed else "需要其他适配器" if status.get("result") == "not_supported" else "目录请求: " + str(status.get("result")),
                         "test_time": status.get("checked_at", "—"), "status": "目录通过，未验证播放" if passed else "未纳入播放订阅",
                         "reason": "仅验证 class/list；未做搜索、详情、媒体和解码。" if passed else str(status.get("error_code", "未测试"))})
    manifests = collections.defaultdict(list)
    manifest_labels = {"qist_reference": "qist/tvbox · 161 个引用站点", "gao_reference": "gaotianliuyun/gao · 135 个引用站点"}
    for row in assistant_doc.get("manifest_entries", []):
        parent = row.get("parent_id", "other")
        manifests[parent].append({"name": row.get("name") or row.get("manifest_entry", {}).get("name"),
                                  "type": row.get("manifest_entry", {}).get("type", ""),
                                  "api": row.get("manifest_entry", {}).get("api", ""),
                                  "ext": row.get("manifest_entry", {}).get("ext")})
    manifest_groups = []
    for parent, entries in manifests.items():
        manifest_groups.append({"name": manifest_labels.get(parent, parent), "note": "仅从完整配置清单发现，未逐站执行功能/媒体测试；清单成员不计入可播放分母。", "entries": entries})
    user_groups = collections.defaultdict(list)
    for row in sites:
        user_groups[row["parent"]].append(row)
    for parent, entries in user_groups.items():
        manifest_groups.append({"name": "用户目录 / " + parent, "note": "从完整已保存正文提取全部站点，含重复和说明项；插件未执行。", "entries": entries})
    inventory = users + api_rows + assistants
    counts = user_doc.get("counts", {})
    funnel = audit.get("latest_funnel", {})
    facts = [
        {"label": "用户聚合目录", "value": "159 条目录项", "note": "48 点播配置 + 110 直播清单 + 1 自定义配置组；另有 17 个附属工具/下载/书源目录。"},
        {"label": "地址展开", "value": f"{counts.get('renderedCandidateUrls', 0)} 个候选 URL / {counts.get('uniqueCandidateUrls', 0)} 个去重 URL", "note": f"其中 {counts.get('generatedMirrorUrls', 0)} 个是镜像地址，不能重复计为独立内容源。"},
        {"label": "用户点播配置解析", "value": "47 / 48 份备份可解析", "note": "X4少儿频道返回了首页 HTML；另有 3/4 个自定义配置解析成功，1 个读取超时。"},
        {"label": "用户目录内部站点", "value": f"{len(sites)} 条原始站点记录", "note": "跨配置会重复出现；插件型站点与直连 API 分列，未知插件未执行。"},
        {"label": "用户目录内部 API", "value": f"{len(api_rows)} 个规范化端点 / {expanded.get('catalog_counts', {}).get('pass', 0)} 目录通过", "note": "保留不同域名、协议和路径；去掉尾斜杠及 ac=list 等重复。目录通过尚未做播放验证。"},
        {"label": "用户直播清单读取", "value": f"110 尝试 / {live_expanded.get('counts', {}).get('parsed', 0)} 解析成功", "note": "两份大清单提高到 12 MB 上限后完整读取；未逐条播放这些清单中的节目。"},
        {"label": "助手独立 API 台账", "value": f"{assistant_doc.get('summary', {}).get('unique_vod_api_endpoints', 35)} 个去重端点", "note": f"其中 {assistant_doc.get('summary', {}).get('catalog_attempted_api_endpoints', 28)} 做过目录抽检，{assistant_doc.get('summary', {}).get('latest_two_round_eligible_native_api_endpoints', 2)} 个最新双轮合格。"},
        {"label": "最新直播门禁", "value": f"{funnel.get('live_media_attempted', 59)} 尝试 → {funnel.get('live_double_round_eligible_lines', 45)} 条导出", "note": f"{funnel.get('live_media_pass', 53)} 条媒体识别通过，{funnel.get('live_decode_pass', 51)} 条 1 秒解码通过；导出还要求第二轮成功。"},
    ]
    findings = [
        {"title": "页面来源多，测试对象少", "body": "此前报告的来源数来自 config_status=pass，实际含义是配置读取/解析，不是可播放来源。完整 qist/gao 配置的 295 个归一化站点只做过配置级处理和运行时不支持记录，没有逐站媒体证据。"},
        {"title": "用户聚合站本身还包含镜像和非播放入口", "body": "5 组点播镜像域名和 5 组直播镜像域名会把同一文件展开成多个 URL；下载、工具、书源、音源也在同一目录导航里。页面保留它们，但不把镜像或附属入口加进可播放分母。"},
        {"title": "本轮真正的上游失败", "body": "百度搜索超时、魔都配置连续超时、U 酷首轮分类超时，以及直播媒体超时、连接失败和短解码失败，都会使对象暂时无法通过双轮门禁。它们是具体样本的失败，不等于永久失效。"},
        {"title": "历史测试确有流程缺陷", "body": "旧流程曾在 eligible=0 时仍通过静态产物校验并发布空配置；旧原生准入没有把媒体和解码列为必需阶段；抽样排序还会被不支持结果干扰。当前修复只在本地验证，未发布到远端。"},
    ]
    line_exclusions = [{"name": "白名单/策略限制", "count": 4, "meaning": "检测器主动阻止未登记主机或重定向；不能直接判定源坏。"},
                       {"name": "媒体超时", "count": 2, "meaning": "本轮样本在媒体阶段超时。"},
                       {"name": "连接失败", "count": 1, "meaning": "本轮样本连接失败。"},
                       {"name": "短解码失败", "count": 2, "meaning": "媒体可读但未通过当前短解码要求。"},
                       {"name": "恢复但不足两轮", "count": 5, "meaning": "最近一轮恢复，尚无第二次独立成功证据。"}]
    limitations = [
        "用户聚合目录的 48 份点播备份、4 个自定义地址及 110 份直播清单已尝试读取；API 目录结构检测不等于播放，所有 playbackTested 均为 false。",
        "未执行第三方 JAR、JavaScript、Python、APK 或 WebView 规则；插件型站点的静态存在不等于运行时可用。",
        "最新直播媒体通过记录的 liveness=not_checked；没有本轮播放列表推进、长播、电视端或 72 小时证据。",
        "此前提到的 154 项是程序与本地夹具测试；加上本次 4 项覆盖/转义回归测试共 158 项，不代表 158 个公网源播放通过。公网源证据以 audit.json 和两轮 round JSON 为准。",
    ]
    downloads = [
        {"name": "来源审计 JSON", "path": "source-review.json"},
        {"name": "用户聚合目录静态证据", "path": "user-reference.json"},
        {"name": "助手来源台账", "path": "assistant-inventory.json"},
        {"name": "检测审计 JSON", "path": "audit.json"},
        {"name": "全部提取站点 / API 结果", "path": "user-extracted-sites.json"},
        {"name": "110 份直播清单检测结果", "path": "user-live-inspection.json"},
        {"name": "全部 845 个去重来源 URL", "path": "all-source-urls.txt"},
        {"name": "136 个去重直接 API", "path": "direct-api-urls.txt"},
        {"name": "160 份源文件原文归档", "path": "source-snapshots.zip"},
        {"name": "源文件原文 SHA-256 清单", "path": "snapshot-manifest.json"},
    ]
    external = [{"name": "用户提供的聚合目录", "url": "https://0.12yue.de5.net/"},
                {"name": "iptv-org/iptv", "url": "https://github.com/iptv-org/iptv"},
                {"name": "qist/tvbox", "url": "https://github.com/qist/tvbox"},
                {"name": "Guovin/iptv-api", "url": "https://github.com/Guovin/iptv-api"}]
    provenance = [
        {"category": "用户直接提供", "source": "0.12yue.de5.net 聚合目录", "url": "https://0.12yue.de5.net/", "scope": "159 个目录项；展开 845 个去重 URL、3840 条内部站点、136 个直接 API、110 份直播清单", "method": "获取入口是你给的网址；内部配置可能来自多个原作者或镜像，未把目录提交者视为底层 API/媒体所有者。镜像、附属工具和重复记录保留为证据，不当作独立播放源。"},
        {"category": "助手 API 交叉去重", "source": "qist / KVideo 等配置中的点播 API", "url": "https://github.com/puppet680/KVideo-config", "scope": "此前助手独立台账 35 个去重 API；26 个也出现在用户聚合站内容中，9 个未在这批用户内容中出现", "method": "按规范化后的 API URL 比对；重复项标为双方来源均出现。发现出处不代表上游运营或 API 当前可用。"},
        {"category": "助手独立发现", "source": "qist/tvbox · jsm.json", "url": "https://github.com/qist/tvbox", "scope": "161 个配置引用站点；其中部分 API 形成原生点播候选", "method": "此前通过公开 GitHub 文件/Contents 证据保存；完整配置只作参考，未逐站执行插件。"},
        {"category": "助手独立发现", "source": "puppet680/KVideo-config", "url": "https://github.com/puppet680/KVideo-config", "scope": "lite.json 与 KVideo-config.json；发现 35 个去重点播 API 台账的一部分", "method": "此前公开 GitHub 配置读取；其中 5 个端点被改写为本项目原生适配器候选。"},
        {"category": "助手独立发现", "source": "gaotianliuyun/gao · 0825.json", "url": "https://github.com/gaotianliuyun/gao", "scope": "135 个配置引用站点", "method": "此前公开 GitHub 配置快照；保留为参考清单，不计入已播放源。"},
        {"category": "助手独立发现", "source": "iptv-org/iptv · streams/cn.m3u", "url": "https://github.com/iptv-org/iptv", "scope": "国内直播候选；历史 59 条候选中有 16 条匹配", "method": "此前保存并按 URL 比对；当前固定 commit 只证明文件存在，不代表全部线路当前可播。"},
        {"category": "助手独立发现", "source": "best-fan/iptv-sources", "url": "https://github.com/best-fan/iptv-sources", "scope": "国内大表；历史 59 条候选中有 47 条匹配", "method": "此前保存清单并逐 URL 比对；未把整张大表直接当作播放通过。"},
        {"category": "助手独立发现", "source": "Guovin/iptv-api", "url": "https://github.com/Guovin/iptv-api", "scope": "历史 IPv4 输出；历史 59 条候选中有 21 条匹配", "method": "此前保存输出快照；当前 README 已说明旧 output 不再更新，仅作候选发现和交叉比对。"},
        {"category": "助手独立发现", "source": "fanmingming/live", "url": "https://github.com/fanmingming/live", "scope": "历史直播清单参考", "method": "此前保存快照用于候选发现；未全量纳入最新媒体双轮。"},
        {"category": "本地整理结果", "source": "本项目 config/live-domestic.m3u", "url": "https://github.com/guangcheng9/live-video", "scope": "41 个频道名、48 个频道条目、59 条候选线路", "method": "由此前独立发现的多仓候选人工整理并固定到本项目；不是第三方上游原始清单。"},
        {"category": "仅项目参考", "source": "FongMi/TV、CatVodSpider、TVBoxOSC 等", "url": "https://github.com/FongMi/TV", "scope": "客户端、插件和适配实现参考", "method": "只读取公开项目元数据或说明；没有从这些项目直接抽取可播放源。"},
    ]
    return {
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "snapshot_note": "来源文件为本地保存快照；页面不代表远端实时状态。",
        "facts": facts, "findings": findings, "provenance": provenance, "inventory": inventory,
        "native": native_rows(audit), "lines": line_rows(audit), "line_exclusions": line_exclusions,
        "manifests": manifest_groups, "limitations": limitations, "downloads": downloads,
        "external_evidence": external, "extracted_sites": sites,
        "counts": {"user_directory_entries": counts.get("directoryEntries"), "user_candidate_urls": counts.get("renderedCandidateUrls"),
                   "user_unique_urls": counts.get("uniqueCandidateUrls"), "inventory_rows": len(inventory), "extracted_site_rows": len(sites),
                   "assistant_manifest_entries": len(assistant_doc.get("manifest_entries", [])), "latest": funnel},
        "validation": validation,
        "validation_note": "原生与直播双轮检测完成于北京时间 2026-12-09 15:23:39。用户目录 API/清单结构检测是后续独立时段，不计入此双轮门禁。",
        "user_extraction": {key: value for key, value in expanded.items() if key not in {"sites", "apis"}},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog-dir', type=Path, default=CATALOG)
    parser.add_argument('--output', type=Path, default=OUT)
    parser.add_argument('--base-url', default='http://127.0.0.1:18766/')
    args = parser.parse_args()
    if (args.catalog_dir / 'source-catalog.json').exists():
        build_current(args.catalog_dir, args.output, args.base_url)
        return
    parser.error('来源台账不存在；请先运行 python scripts/refresh_source_catalog.py')
    data = make_data()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "source-review.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT / "user-reference.json").write_text((WORK / "user-reference.json").read_text(encoding="utf-8"), encoding="utf-8")
    (OUT / "assistant-inventory.json").write_text((WORK / "assistant-inventory.json").read_text(encoding="utf-8"), encoding="utf-8")
    (OUT / "audit.json").write_text((WORK / "audit.json").read_text(encoding="utf-8"), encoding="utf-8")
    for name in ("user-extracted-sites.json", "user-live-inspection.json"):
        if (WORK / name).exists():
            (OUT / name).write_bytes((WORK / name).read_bytes())
    user = read_json(WORK / "user-reference.json")
    urls = {url["url"] for entry in user["entries"] for url in entry["candidateUrls"]}
    (OUT / "all-source-urls.txt").write_text("\n".join(sorted(urls)) + "\n", encoding="utf-8")
    extracted = read_json(WORK / "user-extracted-sites.json")
    (OUT / "direct-api-urls.txt").write_text("\n".join(api["url"] for api in extracted["apis"]) + "\n", encoding="utf-8")
    archive_records = []
    for entry in user["entries"]:
        records = [entry.get("staticValidation", {})] + entry.get("alternativeValidations", [])
        for index, record in enumerate(records):
            if entry["entryKind"] == "live_playlist" or record.get("status") != "parsed" or not record.get("complete"):
                continue
            archive_records.append(("configs/" + entry["id"] + "-" + str(index) + ".json", record))
    for row in read_json(WORK / "user-live-inspection.json")["entries"]:
        if row.get("result") == "parsed" and row.get("path"):
            archive_records.append(("live/" + row["entry_id"] + ".txt", row))
    manifest = []
    with ZipFile(OUT / "source-snapshots.zip", "w", ZIP_DEFLATED) as archive:
        for name, record in archive_records:
            raw = Path(record["path"]).read_bytes()
            digest = sha256(raw).hexdigest()
            if digest != record["sha256"]:
                raise ValueError("saved snapshot hash mismatch: " + name)
            archive.writestr(name, raw)
            manifest.append({"file": name, "url": record.get("url"), "sha256": digest, "bytes": len(raw),
                             "origin": "user_provided_derivative", "playback_tested": False})
        archive.writestr("manifest.json", json.dumps({"scope": "Source configuration and playlist text only; no executable or media files; playback not verified.", "files": manifest}, ensure_ascii=False, indent=2))
    (OUT / "snapshot-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "index.html").write_text(render_source_review(data), encoding="utf-8")
    print(json.dumps(data["counts"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
