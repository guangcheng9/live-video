"""Publish only fresh playback evidence, with identical rules for all origins."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import ipaddress
import json
from pathlib import Path
import re
from urllib.parse import urlencode, urlsplit

from livevideo.source_catalog import canonical_url, LIVE_STAGES, NATIVE_STAGES
from livevideo.subscription_page import render_subscription_page
from catalog_live import _group


TTL = timedelta(hours=24)


def instant(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def public_address(value):
    if not isinstance(value, str) or any(ord(char) <= 32 for char in value):
        return False
    try:
        parts = urlsplit(value)
        if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None or parts.password is not None:
            return False
        if parts.hostname.lower() == 'localhost' or parts.hostname.lower().endswith('.localhost'):
            return False
        try:
            address = ipaddress.ip_address(parts.hostname)
        except ValueError:
            return True
        return address.is_global and not address.is_multicast
    except ValueError:
        return False


def fresh_pass(row, *, now=None):
    """Do not trust a passed label without every fresh required stage."""
    now = now or datetime.now(timezone.utc)
    kind = row.get('kind')
    stages = row.get('stages') or {}
    if row.get('status') != 'passed' or kind not in {'vod', 'live'} or not public_address(row.get('url')):
        return False
    checked, expiry = instant(row.get('checked_at')), instant(row.get('valid_until'))
    if not checked or not expiry or checked > now or expiry <= now or expiry > checked + TTL:
        return False
    required = NATIVE_STAGES if kind == 'vod' else LIVE_STAGES
    for name in required:
        stage = stages.get(name)
        if not isinstance(stage, dict) or stage.get('result') != 'pass':
            return False
        stamp = instant(stage.get('checked_at'))
        if not stamp or stamp > now or stamp + TTL <= now or expiry > stamp + TTL:
            return False
    headers = row.get('headers') or {}
    if not isinstance(headers, dict) or any(not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]*', str(key))
           or any(char in str(value) for char in (chr(13), chr(10), chr(0))) for key, value in headers.items()):
        return False
    return True


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        handle.write(chr(10))


def _site(row):
    # Keep native APIs independent of unexecuted upstream plugin environments.
    site = {'key': 'verified__' + row['id'], 'name': row['name'], 'type': 1,
            'api': row['url'], 'searchable': 1, 'quickSearch': 1, 'filterable': 1}
    categories = (row.get('site') or {}).get('categories')
    if isinstance(categories, list) and all(isinstance(item, str) for item in categories):
        site['categories'] = categories
    return site


def _playlist(rows):
    result = ['#EXTM3U']
    for row in rows:
        name = str(row['name']).replace(chr(13), ' ').replace(chr(10), ' ')
        group = _group(name, row.get('group', '')).replace(chr(34), '')
        result.append('#EXTINF:-1 group-title="' + group + '",' + name)
        address = row['url']
        if row.get('headers'):
            address += '|' + urlencode(row['headers'])
        result.append(address)
    return chr(10).join(result) + chr(10)


def build_subscriptions(catalog_dir: Path, output: Path, base_url: str):
    catalog_dir, output = Path(catalog_dir), Path(output)
    verification = json.loads((catalog_dir / 'verified-catalog.json').read_text(encoding='utf-8-sig'))
    if verification.get('schema_version') != 2 or verification.get('network') not in {'cloud-public', 'local-public', 'home-v4'}:
        raise ValueError('fresh unified playback verification is required before publication')
    now = datetime.now(timezone.utc)
    base = base_url.rstrip('/') + '/'
    candidates = verification.get('candidates', [])
    if not isinstance(candidates, list):
        raise ValueError('verified candidates must be an array')
    rows = []
    identities = set()
    for original in candidates:
        row = dict(original)
        if row.get('status') == 'passed' and not fresh_pass(row, now=now):
            row.update(status='pending', reason='播放证据缺失、超过24小时或检测阶段不完整；等待复测')
        if fresh_pass(row, now=now):
            key = (row['kind'], canonical_url(row['url']) if row['kind'] == 'vod' else row['url'],
                   tuple(sorted((str(key).lower(), str(value)) for key, value in (row.get('headers') or {}).items())))
            if key in identities:
                continue
            identities.add(key)
        rows.append(row)
    passed = [row for row in rows if fresh_pass(row, now=now)]
    vod = sorted([row for row in passed if row['kind'] == 'vod'], key=lambda row: (row['name'], row['id']))
    live = sorted([row for row in passed if row['kind'] == 'live'], key=lambda row: (_group(row['name'], row.get('group', '')), row['name'], row['id']))
    output.mkdir(parents=True, exist_ok=True)
    offers = []

    def offer(name, kind, filename, members, description, compatible):
        expiries = [row['valid_until'] for row in members]
        checked = [row['checked_at'] for row in members]
        offers.append({'id': filename.replace('.', '-'), 'name': name, 'kind': kind, 'url': base + filename,
                       'count': len(members), 'description': description, 'compatible': compatible,
                       'checked_at': min(checked, key=instant) if checked else None,
                       'valid_until': min(expiries, key=instant) if expiries else None, 'empty': not bool(members)})

    def box(members):
        value = {'sites': [_site(row) for row in members]}
        if live:
            value['lives'] = [{'name': '检测通过直播', 'type': 0, 'url': base + 'live.m3u'}]
        return value

    write_json(output / 'box.json', box(vod))
    write_json(output / 'client-box.json', box(vod))
    write_json(output / 'vod.json', box(vod))
    offer('统一点播单仓', 'single', 'box.json', vod, '合并两类来源通过检测的原生点播站；同一API只保留一次，附带检测通过直播。', 'TVBox配置地址；适合当前夜神')
    for owner, title in [('aggregator', '聚合发现'), ('automatic', '自动发现')]:
        members = [row for row in vod if any(origin.get('owner') == owner for origin in row.get('origins', []))]
        filename = 'single-' + owner + '.json'
        write_json(output / filename, box(members))
        offer(title + '单仓', 'single', filename, members, '使用同一播放门槛，仅按发现出处筛选；与统一单仓可能重叠。', 'TVBox配置地址')
    depots = []
    for start in range(0, len(vod), 20):
        subset = vod[start:start + 20]
        filename = 'configs/verified-' + str(start // 20 + 1).zfill(3) + '.json'
        write_json(output / filename, box(subset))
        depots.append({'name': '已检测点播 ' + str(start + 1) + '—' + str(start + len(subset)), 'url': base + filename})
    write_json(output / 'depot.json', {'urls': depots})
    offer('分仓点播合集', 'multi', 'depot.json', vod, '与统一单仓是同一批通过站点，每20站一仓；切仓使用，数量不会增加。', '仅支持urls多仓的客户端；当前夜神请选择单仓')
    offers[-1].update(count=len(depots), site_count=len(vod))
    (output / 'live.m3u').write_text(_playlist(live), encoding='utf-8')
    offer('检测通过直播', 'live', 'live.m3u', live, '两类来源统一逐线路检测；同频道不同可用线路作为备用。', 'TVBox独立直播或M3U播放器')
    common = [row for row in live if _group(row['name'], row.get('group', '')) in {'央视', '卫视'}]
    (output / 'live-tv.m3u').write_text(_playlist(common), encoding='utf-8')
    offer('央视卫视直播', 'live', 'live-tv.m3u', common, '从已检测直播筛选央视与卫视分类，内容更精简。', 'TVBox独立直播或M3U播放器')
    originals = verification.get('originals', [])
    admitted_ids = {row['id'] for row in passed}
    admitted_expiries = {row['id']: instant(row['valid_until']) for row in passed}
    for item in originals:
        if item.get('status') == 'passed':
            expiry = instant(item.get('valid_until'))
            checked = instant(item.get('checked_at'))
            members = set(item.get('candidate_ids') or [])
            if (not expiry or expiry <= now or not checked or checked > now or checked + TTL <= now
                    or not item.get('accessible') or item.get('error_code')
                    or not members or not members.issubset(admitted_ids)
                    or item.get('total') != len(members) or item.get('passed') != len(members)):
                item.update(status='pending', reason='原始入口或其成员的完整播放证据缺失、已过期，等待复测')
            else:
                item['valid_until'] = min(expiry, checked + TTL, *(admitted_expiries[cid] for cid in members)).isoformat(timespec='seconds')
    discovery_path = catalog_dir / 'discovery.json'
    discovery = json.loads(discovery_path.read_text(encoding='utf-8-sig')) if discovery_path.is_file() else {}
    discovery.setdefault('schedule', '北京时间每两小时 :17 更新，03:43 深度检测；GitHub调度可能延迟')
    status_counts = Counter(row.get('status', 'pending') for row in rows)
    data = {'schema_version': 2, 'base_url': base, 'generated_at': now.isoformat(timespec='seconds'),
            'network': verification['network'], 'valid_until': min((row['valid_until'] for row in passed), key=instant, default=None),
            'counts': {'vod': len(vod), 'live': len(live), 'failed': status_counts['failed'],
                       'pending': status_counts['pending'], 'unsupported': status_counts['unsupported'],
                       'originals': len(originals), 'candidates': len(rows)},
            'subscriptions': offers, 'originals': originals, 'candidates': rows, 'discovery': discovery,
            'candidates_url': 'candidate-index.json'}
    summary = {**verification.get('summary', {}), 'total': len(rows),
               **{status: status_counts[status] for status in ('passed', 'failed', 'pending', 'unsupported')},
               'by_kind': {kind: dict(Counter(row.get('status', 'pending') for row in rows if row.get('kind') == kind))
                           for kind in ('vod', 'live', 'plugin')}}
    write_json(output / 'verified-catalog.json', {**verification, 'summary': summary, 'valid_until': data['valid_until'],
                                               'candidates': rows, 'originals': originals})
    write_json(output / 'subscriptions.json', {key: value for key, value in data.items() if key != 'candidates'})
    compact = [{key: row.get(key) for key in ('id', 'name', 'kind', 'url', 'status', 'reason', 'checked_at', 'valid_until', 'origins', 'stages')} for row in rows]
    write_json(output / 'candidate-index.json', compact)
    (output / 'index.html').write_text(render_subscription_page(data), encoding='utf-8')
    # No unverified upstream config is copied into executable subscriptions.
    audit = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>完整检测证据</title><style>body{font:16px/1.8 system-ui;max-width:900px;margin:50px auto;padding:0 24px}a{color:#19543b}</style><h1>完整检测证据</h1><p>两类来源使用相同播放门槛。失败、待检、插件待适配均不进入最终订阅。</p><ul><li><a href="verified-catalog.json">下载完整候选、检测阶段与原始入口证据</a></li><li><a href="candidate-index.json">下载候选索引</a></li><li><a href="subscriptions.json">下载本轮配置清单与区别</a></li></ul><p><a href="index.html#checks">返回订阅中心查看筛选台账</a></p></html>'
    (output / 'audit.html').write_text(audit, encoding='utf-8')
    return data
