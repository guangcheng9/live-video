"""Expand every discovery source and apply one playback admission policy.

Configuration parsing is evidence about a container, never playback evidence.
Only fresh, complete probe results can enter the published subscriptions.
No upstream JavaScript, Python, JAR or APK is executed.
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import heapq
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import quote, urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from livevideo.config_parser import parse_config_text
from livevideo.fetcher import Budget, FetchError, Fetcher
from livevideo.normalize import normalize_live, normalize_vod
from livevideo.probes import media_probe, media_tools, reachability
from livevideo.registry import DEFAULT_POLICY
from livevideo.source_catalog import canonical_url
from livevideo.vod import api_url, native_config, playable_address

TTL_SECONDS = 86400
RENEW_BEFORE_SECONDS = 21600
MAX_CHILDREN_PER_CONTAINER = 24
MAX_ORIGINALS = 600
VOD_STAGES = ('config', 'catalog', 'search', 'detail', 'resolve', 'media', 'decode')
LIVE_STAGES = ('config', 'reachability', 'media', 'decode')
_CREDENTIAL = re.compile(r'cookie|password|passwd|authorization|access[_-]?token|refresh[_-]?token|session[_-]?id|client[_-]?secret', re.I)
REASONS = {
    'fetch_timeout': '连接或读取超时', 'connection_failed': '连接失败',
    'dns_failed': '域名解析失败', 'http_error': '服务器拒绝访问',
    'server_error': '上游服务器错误', 'rate_limited': '上游限流',
    'host_not_allowed': '重定向或媒体依赖主机尚未验证',
    'network_unsupported': '地址为非公网或端口不受支持',
    'runtime_unsupported': '未安装所需媒体检测工具',
    'private_credentials': '请求需要私有凭据，不能作为公开配置',
    'embedded_credentials': '原始配置含私有凭据，不公开使用',
    'invalid_playlist': '返回内容不是有效媒体清单',
    'media_unreadable': '没有识别到可播放的音视频',
    'decode_failed': '媒体短时解码失败', 'partial_media': '媒体样本不足，无法确认可播',
    'encrypted_unsupported': '加密或分片格式暂不支持检测',
    'skipped_budget': '本轮检测预算用尽，等待后续检测',
    'unsupported_plugin_runtime': '插件运行环境尚未适配，不能确认可播',
    'unsupported_api_protocol': '接口协议尚未适配，不能确认可播',
    'snapshot_sha256_mismatch': '保存配置的完整性校验失败',
    'missing_snapshot': '没有可读取的完整配置',
    'empty_playlist': '清单没有有效公网播放地址',
    'invalid_api_response': '接口未返回有效分类或影片数据',
    'catalog_empty': '分类或影片列表为空', 'search_empty': '搜索未找到样本影片',
    'detail_empty': '详情未返回对应影片和播放列表',
    'playback_address_unsupported': '详情没有可直接检测的媒体地址',
    'stale_evidence': '播放证据已过期，等待重新检测',
}


def utcnow():
    return datetime.now(timezone.utc)


def instant(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, TypeError):
        return None


def timestamp(value=None):
    return (value or utcnow()).isoformat(timespec='seconds')


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def reason(code, stage=None):
    text = REASONS.get(code, code or '缺少播放检测证据')
    return (stage + '：' if stage else '') + text


def consecutive_failures(row):
    value = row.get('consecutive_failure_count', 0)
    return value if type(value) is int and value >= 0 else 0


def contains_credentials(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if _CREDENTIAL.search(str(key)) and isinstance(item, (str, int, float)):
                text = str(item).strip()
                if text and not text.lower().startswith(('http://', 'https://', 'file://')):
                    return True
            if contains_credentials(item):
                return True
    return isinstance(value, list) and any(contains_credentials(item) for item in value)


def request(fetcher, url, *, limit=12 * 1024 * 1024, timeout=12, headers=None):
    parts = urlsplit(url)
    if not parts.hostname:
        raise FetchError('invalid_url')
    return fetcher.get(quote(url, safe=':/?&=%+#'), [parts.hostname], max_bytes=limit,
                       timeout=timeout, retries=0, headers=headers or {},
                       allowed_ports=[parts.port] if parts.port else [80, 443])


def _origin(row, url=None):
    return {'owner': row.get('owner', 'automatic'), 'id': str(row.get('id', 'unknown')),
            'name': str(row.get('name', row.get('id', '来源'))),
            'url': url or row.get('validation', {}).get('effective_url') or next(iter(row.get('urls', [])), '')}


def _origins(row):
    found = [_origin(row)]
    for item in row.get('discovery_evidence', []):
        child = _origin(item)
        if child not in found:
            found.append(child)
    return found


class Inventory:
    def __init__(self, previous=None):
        self.candidates = {}
        self.originals = {}
        self.issues = []
        self.followed = set()
        self.text_cache = {}
        self.previous_originals = {r.get('url'): r for r in (previous or {}).get('originals', [])}

    def add(self, item, origins, original_id=None):
        item = deepcopy(item)
        kind = item['kind']
        if kind == 'live':
            # Exact signed URL and headers define a playable resource. Channel
            # spelling never rewrites a signature or creates another probe.
            item['headers'] = dict(sorted((str(k).lower(), str(v)) for k, v in item.get('headers', {}).items()))
            identity = ['live', item['url'], item['headers']]
        elif kind == 'vod':
            item['url'] = canonical_url(item['url'])
            identity = ['vod', item['url'], item.get('headers', {})]
        else:
            site = item.get('site', {})
            identity = [kind, item.get('dependency_signature') or digest({
                'site': {key: site.get(key) for key in ('type', 'api', 'ext', 'jar', 'config_spider')},
                'context': item.get('dependency_context')})]
        key = 'verified_' + digest(identity)[:24]
        if key not in self.candidates:
            item.update(id=key, identity=digest(identity), origins=[], aliases=[], original_ids=[],
                        status=item.get('status', 'pending'), reason=item.get('reason', '等待播放检测'),
                        stages={}, checked_at=None, valid_until=None)
            self.candidates[key] = item
        target = self.candidates[key]
        for source in origins:
            if source not in target['origins']:
                target['origins'].append(source)
        label = str(item.get('name', key))
        if label not in target['aliases']:
            target['aliases'].append(label)
        if original_id and original_id not in target['original_ids']:
            target['original_ids'].append(original_id)
            self.originals[original_id]['candidate_ids'].append(key)
        return key

    def add_site(self, site, origins, original_id=None, context=None):
        api = str(site.get('api', ''))
        site_type = str(site.get('type', ''))
        safe_site = {}
        for key in ('key', 'name', 'type', 'api', 'searchable', 'quickSearch', 'filterable'):
            if key in site and isinstance(site.get(key), (str, int, float, bool)):
                safe_site[key] = site[key]
        categories = site.get('categories')
        if isinstance(categories, list):
            safe_site['categories'] = [str(item)[:120] for item in categories[:200] if isinstance(item, (str, int, float))]
        direct = site_type == '1' and urlsplit(api).scheme in {'http', 'https'}
        item = {'kind': 'vod' if direct else 'plugin', 'name': str(site.get('name', site.get('key', api))),
                'url': api, 'headers': {}, 'site': safe_site}
        if not direct:
            code = 'unsupported_plugin_runtime' if site_type == '3' or api.startswith('csp_') else 'unsupported_api_protocol'
            # Large inline rules are identity evidence, not candidate metadata.
            # Keep a digest so two plugin dependencies cannot collapse together.
            item.update(status='unsupported', reason=reason(code), error_code=code,
                        dependency_signature=digest({'site': {key: site.get(key) for key in
                            ('type', 'api', 'ext', 'jar', 'config_spider')}, 'context': context}))
        try:
            return self.add(item, origins, original_id)
        except ValueError:
            item.update(kind='plugin', status='unsupported', reason='接口地址格式无效', error_code='invalid_url')
            return self.add(item, origins, original_id)

    def add_live(self, normalized, origins, original_id=None):
        # A channel may contain thousands of line_ids. Copying that list into
        # every line makes a normal playlist grow quadratically in memory.
        fields = ('channel_id', 'name', 'group', 'epg_id', 'logo', 'region', 'edition')
        channels = {r['channel_id']: {key: r[key] for key in fields if key in r}
                    for r in normalized['channels']}
        for line in normalized['lines']:
            channel = channels[line['channel_id']]
            self.add({'kind': 'live', 'name': channel['name'], 'url': line['url'],
                      'headers': line.get('headers', {}), 'group': channel.get('group', '其他'),
                      'protocol': line.get('protocol', 'http_media'), 'channel': channel}, origins, original_id)
        # Parsing rejections are material: an original containing an invalid
        # address cannot be advertised as entirely verified.
        if original_id and normalized.get('issues'):
            self.originals[original_id]['parse_issues'].extend(normalized['issues'])


def _snapshot(catalog_dir, row):
    relative = row.get('snapshot')
    if not relative:
        raise ValueError('missing_snapshot')
    path = (catalog_dir / relative).resolve()
    path.relative_to(catalog_dir.resolve())
    raw = path.read_bytes()
    expected = row.get('validation', {}).get('sha256')
    if not expected or sha256(raw).hexdigest() != expected:
        raise ValueError('snapshot_sha256_mismatch')
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw.decode('gb18030')


def expand_container(inventory, row, catalog_dir, fetcher, *, depth=0):
    kind = 'config' if row.get('kind_group') == 'config' else 'live'
    url = row.get('validation', {}).get('effective_url') or next(iter(row.get('urls', [])), '')
    oid = str(row.get('id') or 'original_' + digest(url)[:16])
    if oid in inventory.originals:
        return
    original = {'id': oid, 'name': row.get('name', oid), 'url': url, 'urls': row.get('urls', [url]),
                'kind': kind, 'owner': row.get('owner', 'automatic'), 'origins': _origins(row),
                'status': 'pending', 'reason': '等待成员播放检测', 'candidate_ids': [],
                'parse_issues': [], 'accessible': False, 'checked_at': None}
    inventory.originals[oid] = original
    origins = original['origins']
    try:
        if depth > 3:
            raise ValueError('nested_container_limit')
        if len(inventory.originals) > MAX_ORIGINALS:
            raise FetchError('skipped_budget')
        fresh = instant(row.get('validation', {}).get('checked_at'))
        if row.get('snapshot') and fresh and 0 <= (utcnow() - fresh).total_seconds() <= TTL_SECONDS:
            text = _snapshot(catalog_dir, row)
            checked = timestamp(fresh)
            inventory.text_cache[url] = (text, url, checked)
            for alias in row.get('urls', []):
                inventory.text_cache.setdefault(alias, (text, url, checked))
        elif row.get('snapshot') and not row.get('validation', {}).get('complete', True):
            raise ValueError('missing_snapshot')
        elif url in inventory.text_cache:
            text, url, checked = inventory.text_cache[url]
        else:
            response = request(fetcher, url)
            text, url, checked = response.text(), response.url, timestamp()
            inventory.text_cache[url] = (text, url, checked)
            for alias in row.get('urls', []):
                inventory.text_cache.setdefault(alias, (text, url, checked))
        original.update(accessible=True, checked_at=checked, last_attempt_at=timestamp(), effective_url=url)
        if kind == 'live':
            normalized = normalize_live(text, {'id': oid, 'kind': 'live_m3u' if text.lstrip().startswith('#EXTM3U') else 'live_txt'}, url)
            if not normalized['lines']:
                raise ValueError('empty_playlist')
            inventory.add_live(normalized, origins, oid)
            return
        payload = parse_config_text(text)
        if contains_credentials(payload):
            raise ValueError('embedded_credentials')
        original['unverified_dependencies'] = [key for key in
            ('spider', 'parses', 'rules', 'proxy', 'jar', 'header', 'headers') if payload.get(key)]
        if isinstance(payload.get('sites'), list):
            normalized = normalize_vod(payload, {'id': oid}, url)
            original['parse_issues'].extend(issue for issue in normalized.get('merge_issues', [])
                                           if issue.get('code') in {'invalid_site', 'duplicate_site_key'})
            for site in normalized['sites']:
                inventory.add_site(site['client_config'], origins, oid, context=payload.get('spider'))
            lives = normalized['independent_config'].get('lives', [])
            selected_lives = select_child_indices(lives, url, inventory.previous_originals)
            for index, live in enumerate(lives):
                if not isinstance(live, dict):
                    continue
                if isinstance(live.get('channels'), list):
                    for channel in live['channels']:
                        for address in channel.get('urls', []):
                            name = str(channel.get('name', '直播'))
                            text_live = '#EXTM3U\n#EXTINF:-1,' + name + '\n' + address + '\n'
                            inventory.add_live(normalize_live(text_live, {'id': oid, 'kind': 'live_m3u'}, url), origins, oid)
                elif isinstance(live.get('url'), str):
                    child = {'id': oid + '__live_' + str(index), 'name': live.get('name', original['name'] + '直播'),
                             'owner': original['owner'], 'kind_group': 'live', 'urls': [urljoin(url, live['url'])]}
                    if index not in selected_lives:
                        _defer_child(inventory, child, '子清单超过每配置24项检测额度，等待后续适配')
                    else:
                        _follow(inventory, child, catalog_dir, fetcher, depth)
                    original.setdefault('child_original_ids', []).append(child['id'])
        elif isinstance(payload.get('urls'), list):
            selected_children = select_child_indices(payload['urls'], url, inventory.previous_originals)
            for index, child in enumerate(payload['urls']):
                if not isinstance(child, dict) or not isinstance(child.get('url'), str):
                    original['parse_issues'].append({'code': 'invalid_depot_entry'})
                    continue
                next_row = {'id': oid + '__child_' + str(index), 'name': child.get('name', original['name']),
                            'owner': original['owner'], 'kind_group': 'config', 'urls': [urljoin(url, child['url'])]}
                if index not in selected_children:
                    _defer_child(inventory, next_row, '子配置超过每配置24项检测额度，等待后续检测')
                else:
                    _follow(inventory, next_row, catalog_dir, fetcher, depth)
                original.setdefault('child_original_ids', []).append(next_row['id'])
        else:
            raise ValueError('missing_sites_or_depot_urls')
        if not original['candidate_ids'] and not original.get('child_original_ids'):
            raise ValueError('missing_sites_or_depot_urls')
    except (FetchError, ValueError, OSError, UnicodeError, TypeError, KeyError) as exc:
        code = exc.code if isinstance(exc, FetchError) else str(exc)[:120]
        if code in {'nested_container_limit', 'container_limit'}:
            code = 'skipped_budget'
        original.update(status='pending' if code == 'skipped_budget' else 'failed',
                        reason=reason(code), error_code=code, checked_at=timestamp(), last_attempt_at=timestamp())
        if isinstance(exc, FetchError) and exc.status is not None:
            original.update(http_status=exc.status, reason=reason(code) + f'（HTTP {exc.status}）')


def select_child_indices(children, base, previous_originals, limit=MAX_CHILDREN_PER_CONTAINER):
    """Rotate a bounded container window using prior actual attempts."""
    indexed = []
    for index, child in enumerate(children):
        if not isinstance(child, dict) or not isinstance(child.get('url'), str):
            continue
        previous = previous_originals.get(urljoin(base, child['url']), {})
        attempted = previous.get('last_attempt_at') or previous.get('checked_at')
        indexed.append((bool(attempted), attempted or '', index))
    return {item[2] for item in sorted(indexed)[:limit]}


def _defer_child(inventory, child, detail):
    previous = inventory.previous_originals.get(child['urls'][0], {})
    inventory.originals[child['id']] = {'id': child['id'], 'name': child['name'], 'url': child['urls'][0],
        'urls': child['urls'], 'owner': child['owner'], 'origins': _origins(child),
        'kind': 'config' if child['kind_group'] == 'config' else 'live', 'accessible': False,
        'status': 'pending', 'reason': detail, 'error_code': 'container_limit',
        'candidate_ids': [], 'parse_issues': [], 'checked_at': None,
        'last_attempt_at': previous.get('last_attempt_at') or previous.get('checked_at')}


def _follow(inventory, child, catalog_dir, fetcher, depth):
    target = next(iter(child.get('urls', [])), '')
    if target in inventory.followed:
        # Reuse already expanded children rather than recursively loading loops.
        existing = next((v for v in inventory.originals.values() if target in v.get('urls', [])), None)
        if existing:
            inventory.originals[child['id']] = {**existing, 'id': child['id'], 'name': child['name']}
        return
    inventory.followed.add(target)
    expand_container(inventory, child, catalog_dir, fetcher, depth=depth + 1)


def extract_candidates(catalog_dir, fetcher, *, inputs=None, previous=None):
    catalog_dir = Path(catalog_dir)
    catalog = json.loads((catalog_dir / 'source-catalog.json').read_text(encoding='utf-8-sig'))
    inventory = Inventory(previous)
    rows = list(catalog.get('sources', []))
    discovery_file = catalog_dir / 'discovery.json'
    if discovery_file.is_file():
        discovery = json.loads(discovery_file.read_text(encoding='utf-8-sig'))
        for snapshot in discovery.get('snapshots', []):
            kind = {'vod_manifest': 'config', 'live_playlist': 'live', 'config': 'config', 'live': 'live'}.get(snapshot.get('role'))
            if kind and snapshot.get('url') and (snapshot.get('snapshot') or snapshot.get('path')):
                rows.append({'id': snapshot.get('id') or 'discovered_' + digest(snapshot['url'])[:20],
                             'name': snapshot.get('name', snapshot['url']), 'owner': 'automatic',
                             'kind_group': kind, 'urls': [snapshot['url']],
                             'snapshot': snapshot.get('snapshot') or snapshot['path'],
                             'validation': {'checked_at': snapshot.get('checked_at') or snapshot.get('fetched_at') or discovery.get('generated_at'),
                                            'sha256': snapshot.get('sha256'), 'effective_url': snapshot.get('effective_url') or snapshot['url']}})
    # Inputs include raw automatically discovered containers whose merged
    # identity may have been attached to a parsed aggregation record.
    if inputs is not None:
        for row in inputs.get('automatic_items', []):
            kind = {'vod_api': 'api', 'vod_manifest': 'config', 'live_playlist': 'live'}.get(row.get('role'))
            if kind:
                rows.append({'id': row['id'], 'name': row['name'], 'owner': 'automatic', 'kind_group': kind, 'urls': [row['url']]})
        for line in inputs.get('automatic_live_lines', []):
            rows.append({'id': line.get('line_id'), 'name': line.get('name'), 'owner': 'automatic',
                         'kind_group': 'live', 'line': line, 'urls': [line['url']]})
    # Prime the shared URL cache before any missing-snapshot duplicate reads.
    # Every cached body is independently hashed before use.
    for row in rows:
        checked = instant(row.get('validation', {}).get('checked_at'))
        if not row.get('snapshot') or not checked or not 0 <= (utcnow() - checked).total_seconds() <= TTL_SECONDS:
            continue
        try:
            body = _snapshot(catalog_dir, row)
        except (ValueError, OSError, UnicodeError):
            continue
        effective = row.get('validation', {}).get('effective_url') or next(iter(row.get('urls', [])), '')
        for alias in [effective, *row.get('urls', [])]:
            if alias:
                inventory.text_cache.setdefault(alias, (body, effective, timestamp(checked)))
    containers = [r for r in rows if r.get('kind_group') in {'config', 'live'} and not r.get('line') and not r.get('parents')]
    # Container reads are bounded by the same total budget as media probes.
    for row in containers:
        expand_container(inventory, row, catalog_dir, fetcher)
    for row in rows:
        origins = _origins(row)
        if row.get('line'):
            line = row['line']
            inventory.add({'kind': 'live', 'name': str(row.get('name') or line.get('name') or row['id']),
                           'url': line.get('url') or row['urls'][0], 'headers': line.get('headers', {}),
                           'protocol': line.get('protocol', 'hls'), 'group': line.get('group', '其他')}, origins)
        elif row.get('kind_group') in {'api', 'plugin'}:
            # Parent snapshots supply complete client fields. Do not invent
            # independent copies from stale child rows of a failed parent.
            api = row.get('api') or next(iter(row.get('urls', [])), '')
            site = {'key': row.get('id'), 'name': row.get('name', api), 'api': api,
                    'type': row.get('type', 1 if row.get('kind_group') == 'api' else 3)}
            for field in ('ext', 'jar', 'config_spider'):
                if field in row:
                    site[field] = row[field]
            if row.get('parents'):
                # Reattach discovery evidence to a site actually recovered
                # from a verified snapshot; a missing parent never creates it.
                if str(site['type']) == '1':
                    try:
                        normalized_api = canonical_url(api)
                    except ValueError:
                        continue
                    existing = next((c for c in inventory.candidates.values()
                                     if c['kind'] == 'vod' and c['url'] == normalized_api), None)
                    if existing:
                        for origin in origins:
                            if origin not in existing['origins']:
                                existing['origins'].append(origin)
                continue
            inventory.add_site(site, origins)
    return inventory


def discover_media_dependencies(fetcher, address, headers=None):
    """Learn hosts on the same lowest-bandwidth HLS path used by media_probe.

    Every fetch still uses Fetcher's DNS/IP guard, including public redirects.
    Unselected variants never contribute requests or dependency allowlists.
    """
    hosts, ports = set(), {80, 443}
    def remember(url):
        parts = urlsplit(url)
        if parts.scheme in {'http', 'https'} and parts.hostname:
            hosts.add(parts.hostname)
            if parts.port:
                ports.add(parts.port)
    def attrs(line):
        return {key: quoted if quoted else plain for key, quoted, plain in
                re.findall(r'([A-Z0-9-]+)=(?:"([^"]*)"|([^,]*))', line.partition(':')[2])}
    remember(address)
    if not urlsplit(address).path.lower().endswith(('.m3u', '.m3u8')):
        return sorted(hosts), sorted(ports)
    response = request(fetcher, address, limit=1024 * 1024, timeout=8, headers=headers)
    for _ in range(4):
        remember(response.url)
        text = response.text()
        if not text.lstrip().startswith('#EXTM3U'):
            raise ValueError('invalid_playlist')
        rows = [line.strip() for line in text.splitlines() if line.strip()]
        variants = []
        for index, line in enumerate(rows):
            if line.startswith('#EXT-X-STREAM-INF:') and index + 1 < len(rows) and not rows[index + 1].startswith('#'):
                bandwidth = attrs(line).get('BANDWIDTH', '0') or '0'
                if not bandwidth.isdigit():
                    raise ValueError('invalid_playlist')
                variants.append((int(bandwidth), urljoin(response.url, rows[index + 1])))
        if variants:
            selected = min(variants, key=lambda pair: pair[0])[1]
            remember(selected)
            response = request(fetcher, selected, limit=1024 * 1024, timeout=8, headers=headers)
            continue
        key, init, segment = None, None, None
        for line in rows:
            if line.startswith('#EXT-X-KEY:'):
                key = attrs(line)
            elif line.startswith('#EXT-X-MAP:'):
                init = attrs(line)
            elif not line.startswith('#'):
                segment = line
                break
        if not segment:
            raise ValueError('invalid_playlist')
        children = [segment]
        if key and key.get('METHOD') not in {None, 'NONE'} and key.get('URI'):
            children.append(key['URI'])
        if init and init.get('URI'):
            children.append(init['URI'])
        for child in children:
            remember(urljoin(response.url, child))
        break
    else:
        raise ValueError('invalid_playlist')
    return sorted(hosts), sorted(ports)


def _finish(row, stages, *, error=None, failed_stage=None):
    checked = timestamp()
    required = VOD_STAGES if row['kind'] == 'vod' else LIVE_STAGES
    all_pass = all(stages.get(stage, {}).get('result') == 'pass' for stage in required)
    row = {**row, 'checked_at': checked, 'last_attempt_at': checked, 'stages': stages, 'valid_until': None}
    if all_pass and not error:
        # A long probe cannot extend an earlier stage beyond its own TTL.
        checked = min((value.get('checked_at') for value in stages.values() if value.get('checked_at')), default=checked)
        row['checked_at'] = checked
        row.update(status='passed', reason='访问、功能和媒体短解码通过' if row['kind'] == 'vod' else '访问、媒体识别和短解码通过',
                   valid_until=timestamp(instant(checked) + timedelta(seconds=TTL_SECONDS)), error_code=None, failed_stage=None)
        row['last_success_at'] = checked
        row['consecutive_failure_count'] = 0
        return row
    if not error:
        failed_stage = next((s for s in required if stages.get(s, {}).get('result') != 'pass'), None)
        record = stages.get(failed_stage, {})
        error = record.get('error_code') or record.get('error') or 'missing_playback_evidence'
    stage_result = stages.get(failed_stage, {}).get('result')
    status = ('pending' if error == 'skipped_budget' or stage_result == 'skipped' else
              'unsupported' if stage_result == 'unsupported' or error in {'runtime_unsupported', 'network_unsupported', 'host_not_allowed', 'private_credentials'} else 'failed')
    row.update(status=status, error_code=error, failed_stage=failed_stage, reason=reason(error, failed_stage))
    if status == 'failed':
        row['consecutive_failure_count'] = consecutive_failures(row) + 1
    elif status == 'unsupported':
        row['consecutive_failure_count'] = 0
    http_status = stages.get(failed_stage, {}).get('http_status')
    if http_status is not None:
        row.update(http_status=http_status, reason=row['reason'] + f'（HTTP {http_status}）')
    return row


def probe_candidate(row, fetcher, policy, tools, network):
    stages, stage = {}, 'config'
    try:
        if row['kind'] == 'vod':
            base = row['url']
            payload = json.loads(request(fetcher, api_url(base, ac='list'), limit=3 * 1024 * 1024).text())
            source = {'id': row['id'], 'name': row['name'], 'url': base}
            adapted = native_config(source, payload)['sites'][0]
            stages['config'] = {'result': 'pass', 'checked_at': timestamp()}
            stage = 'catalog'
            items = [r for r in payload.get('list', []) if isinstance(r, dict) and str(r.get('vod_id', '')).strip() and str(r.get('vod_name', '')).strip()]
            if not payload.get('class') or not items:
                raise ValueError('catalog_empty')
            sample = items[0]
            stages[stage] = {'result': 'pass', 'checked_at': timestamp()}
            stage = 'search'
            keyword = str(sample['vod_name']).strip()[:8]
            found = json.loads(request(fetcher, api_url(base, ac='list', wd=keyword), limit=3 * 1024 * 1024).text())
            matches = [r for r in found.get('list', []) if isinstance(r, dict) and
                       (str(r.get('vod_id')) == str(sample['vod_id']) or keyword.casefold() in str(r.get('vod_name', '')).casefold())]
            if not matches:
                raise ValueError('search_empty')
            stages[stage] = {'result': 'pass', 'checked_at': timestamp()}
            stage = 'detail'
            detail = json.loads(request(fetcher, api_url(base, ac='videolist', ids=str(sample['vod_id'])), limit=3 * 1024 * 1024).text())
            match = next((r for r in detail.get('list', []) if isinstance(r, dict) and str(r.get('vod_id')) == str(sample['vod_id'])), None)
            if not match or not isinstance(match.get('vod_play_url'), str):
                raise ValueError('detail_empty')
            stages[stage] = {'result': 'pass', 'checked_at': timestamp()}
            stage = 'resolve'
            address = playable_address(match['vod_play_url'])
            if not address:
                raise ValueError('playback_address_unsupported')
            stages[stage] = {'result': 'pass', 'checked_at': timestamp()}
            row = {**row, 'site': adapted, 'sample': {'title': sample['vod_name'], 'vod_id': sample['vod_id'],
                                                    'media_host': urlsplit(address).hostname}}
            stage = 'media'
            hosts, ports = discover_media_dependencies(fetcher, address)
            line = {'line_id': row['id'], 'revision': row['identity'], 'url': address, 'headers': {},
                    'protocol': 'hls' if urlsplit(address).path.lower().endswith('.m3u8') else 'http_media'}
            observations = media_probe(fetcher, line, hosts, 'verified-catalog', network, policy, tools, allowed_ports=ports)
        else:
            canonical_url(row['url'])
            stages['config'] = {'result': 'pass', 'checked_at': timestamp()}
            line = {'line_id': row['id'], 'revision': row['identity'], 'url': row['url'],
                    'headers': row.get('headers', {}), 'protocol': row.get('protocol', 'http_media')}
            parts = urlsplit(row['url'])
            stage = 'reachability'
            reach = reachability(fetcher, line, [parts.hostname], 'verified-catalog', network, policy,
                                 allowed_ports=[parts.port] if parts.port else [80, 443])
            stages[stage] = reach
            if reach['result'] != 'pass':
                return _finish(row, stages)
            stage = 'media'
            hosts, ports = discover_media_dependencies(fetcher, row['url'], row.get('headers'))
            observations = media_probe(fetcher, line, hosts, 'verified-catalog', network, policy, tools, allowed_ports=ports)
        for record in observations:
            stages[record['stage']] = record
        return _finish(row, stages)
    except (FetchError, ValueError, OSError, UnicodeError, KeyError, IndexError, TypeError) as exc:
        code = exc.code if isinstance(exc, FetchError) else str(exc)[:120]
        if isinstance(exc, json.JSONDecodeError):
            code = 'invalid_api_response'
        stages[stage] = {'result': 'skipped' if code == 'skipped_budget' else 'fail',
                         'error_code': code, 'checked_at': timestamp()}
        if isinstance(exc, FetchError) and exc.status is not None:
            stages[stage]['http_status'] = exc.status
        if isinstance(exc, FetchError) and exc.retry_after is not None:
            stages[stage]['evidence'] = {'retry_after_seconds': exc.retry_after}
        return _finish(row, stages, error=code, failed_stage=stage)


def fresh_pass(row, now=None):
    now = now or utcnow()
    required = VOD_STAGES if row.get('kind') == 'vod' else LIVE_STAGES
    expiry = instant(row.get('valid_until'))
    checked = instant(row.get('checked_at'))
    stages = row.get('stages', {})
    times = [instant(stages.get(stage, {}).get('checked_at')) for stage in required]
    return (row.get('status') == 'passed' and expiry is not None and checked is not None
            and checked <= now < expiry and (expiry - checked).total_seconds() <= TTL_SECONDS + 2
            and all(stages.get(s, {}).get('result') == 'pass' for s in required)
            and all(at is not None and at <= now and (now - at).total_seconds() < TTL_SECONDS
                    and expiry <= at + timedelta(seconds=TTL_SECONDS + 2) for at in times))


def apply_previous(candidates, previous, network):
    if not previous or previous.get('schema_version') != 2 or previous.get('network') != network:
        return
    old = {r.get('identity'): r for r in previous.get('candidates', [])}
    for row in candidates:
        record = old.get(row.get('identity'))
        if not record or row['kind'] not in {'vod', 'live'}:
            continue
        current_attempt = row.get('last_attempt_at') or row.get('checked_at') or ''
        record_attempt = record.get('last_attempt_at') or record.get('checked_at') or ''
        if current_attempt > record_attempt:
            continue
        row['last_attempt_at'] = record.get('last_attempt_at') or record.get('checked_at')
        row['last_success_at'] = record.get('last_success_at') or (record.get('checked_at') if record.get('status') == 'passed' else None)
        if record.get('last_batch_id'):
            row['last_batch_id'] = record['last_batch_id']
        else:
            row.pop('last_batch_id', None)
        if record.get('status') == 'failed':
            row['consecutive_failure_count'] = max(1, consecutive_failures(record))
        elif record.get('status') == 'passed':
            row['consecutive_failure_count'] = 0
        elif 'consecutive_failure_count' in record:
            row['consecutive_failure_count'] = consecutive_failures(record)
        if fresh_pass(record):
            for field in ('status', 'reason', 'stages', 'checked_at', 'valid_until', 'last_attempt_at', 'sample', 'site', 'error_code', 'failed_stage'):
                if field in record:
                    row[field] = deepcopy(record[field])
            row['evidence_reused'] = True
        elif record.get('status') == 'passed':
            row.update(status='pending', reason=reason('stale_evidence'), error_code='stale_evidence')
        elif record.get('status') in {'failed', 'unsupported', 'pending'}:
            for field in ('status', 'reason', 'stages', 'checked_at', 'last_attempt_at', 'sample', 'error_code', 'failed_stage'):
                if field in record:
                    row[field] = deepcopy(record[field])
            row['valid_until'] = None


def select_probe_candidates(candidates, max_live=None):
    """Reserve renewals so a large discovery queue cannot expire every pass."""
    current = utcnow()
    rank = lambda r: (bool(r.get('last_attempt_at')), r.get('last_attempt_at') or '',
                      0 if any(token in r.get('name', '').upper() for token in ('CCTV', '卫视', '央视')) else 1, r['id'])
    def due(row):
        if row.get('status') != 'passed':
            return True
        expires = instant(row.get('valid_until'))
        return expires is None or (expires - current).total_seconds() <= RENEW_BEFORE_SECONDS
    live = [r for r in candidates if r['kind'] == 'live' and due(r)]
    renew = sorted((r for r in live if r.get('last_success_at')),
                   key=lambda r: (r.get('valid_until') or '', r.get('last_success_at') or '', r['id']))
    capacity = len(live) if max_live is None else max_live
    reserved = min(len(renew), max(1, capacity // 3)) if capacity else 0
    selected = renew[:reserved]
    selected_ids = {r['id'] for r in selected}
    selected.extend(sorted((r for r in live if r['id'] not in selected_ids), key=rank)[:capacity - len(selected)])
    return sorted((r for r in candidates if r['kind'] == 'vod' and due(r)), key=rank), selected


def probe_host(row):
    try:
        address = row.get('url', '')
        host = urlsplit(address).hostname if isinstance(address, str) else None
    except (TypeError, ValueError):
        host = None
    return (host or str(row['id'])).lower()


class HostScheduler:
    """Start the largest host backlogs first without exceeding host concurrency.

    Only the coordinator thread calls take/complete. Each available host has
    exactly one heap entry; its own candidate queue retains the original order.
    """
    def __init__(self, rows, host_limit=2):
        if type(host_limit) is not int or host_limit <= 0:
            raise ValueError('host_limit must be a positive integer')
        self._host_limit = host_limit
        self._queues = {}
        for row in rows:
            self._queues.setdefault(probe_host(row), deque()).append(row)
        self._active = Counter()
        self._ready = []
        self._queued = set()
        self._ticket = 0
        for host in self._queues:
            self._enqueue(host)

    def _enqueue(self, host):
        queue = self._queues[host]
        if queue and self._active[host] < self._host_limit and host not in self._queued:
            heapq.heappush(self._ready, (-len(queue), self._ticket, host))
            self._ticket += 1
            self._queued.add(host)

    def take(self):
        if not self._ready:
            return None
        _, _, host = heapq.heappop(self._ready)
        self._queued.remove(host)
        row = self._queues[host].popleft()
        self._active[host] += 1
        self._enqueue(host)
        return row

    def complete(self, row):
        host = probe_host(row)
        if self._active[host] <= 0:
            raise ValueError('host has no active probe to complete')
        self._active[host] -= 1
        self._enqueue(host)


def write_repeated_failures(output, candidates):
    """Write failed candidates with more than three consecutive failed probes."""
    rows = []
    for candidate in candidates:
        count = consecutive_failures(candidate)
        if candidate.get('kind') not in {'vod', 'live'} or candidate.get('status') != 'failed' or count <= 3:
            continue
        rows.append({
            'id': candidate.get('id'), 'identity': candidate.get('identity'),
            'kind': candidate.get('kind'), 'name': candidate.get('name'),
            'aliases': candidate.get('aliases', []), 'url': candidate.get('url'),
            'status': candidate.get('status'), 'consecutive_failure_count': count,
            'last_attempt_at': candidate.get('last_attempt_at'),
            'error_code': candidate.get('error_code'), 'failed_stage': candidate.get('failed_stage'),
            'reason': candidate.get('reason'), 'origins': candidate.get('origins', []),
        })
    target = Path(output) / 'repeated-failures.json'
    atomic_json(target, {'schema_version': 1, 'threshold': 'more than 3 consecutive failed playback probes',
                         'count': len(rows), 'candidates': rows})
    def cell(value):
        return str(value or '').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ')
    lines = ['# 连续失败超过三次：待确认清单', '',
             '仅统计同一资源、同一检测网络下真实完成的播放检测；至少四次连续失败才列入。',
             '待检测、运行预算跳过和插件待适配不计为失败。此清单不会触发自动删除。', '',
             f'本轮共 {len(rows)} 项待确认。', '']
    if rows:
        lines.extend(['| 类型 | 名称 | 连续失败次数 | 失败阶段 | 原因 | 地址 |',
                      '| --- | --- | ---: | --- | --- | --- |'])
        lines.extend('| ' + ' | '.join(cell(row.get(key)) for key in
                     ('kind', 'name', 'consecutive_failure_count', 'failed_stage', 'reason', 'url')) + ' |'
                     for row in rows)
    else:
        lines.append('当前没有达到门槛的项目；不将缺失的历史检测记录推算为失败。')
    (Path(output) / 'repeated-failures.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return rows


def summarize_originals(inventory):
    originals, candidates = inventory.originals, inventory.candidates
    visiting = set()
    def complete(oid):
        row = originals[oid]
        if oid in visiting:
            return set()
        visiting.add(oid)
        ids = set(row.get('candidate_ids', []))
        for child in row.get('child_original_ids', []):
            if child in originals:
                ids.update(complete(child))
        visiting.remove(oid)
        row['candidate_ids'] = sorted(ids)
        counts = Counter(candidates[cid]['status'] for cid in ids)
        row.update(total=len(ids), passed=counts['passed'], failed=counts['failed'],
                   pending=counts['pending'], unsupported=counts['unsupported'])
        if row.get('error_code'):
            return ids
        child_failures = [originals.get(child, {'status': 'pending'}) for child in row.get('child_original_ids', [])
                          if child not in originals or originals[child].get('status') != 'passed']
        body_checked = instant(row.get('checked_at'))
        body_fresh = body_checked is not None and 0 <= (utcnow() - body_checked).total_seconds() < TTL_SECONDS
        if ids and counts['passed'] == len(ids) and not row.get('parse_issues') and not child_failures and body_fresh and not row.get('unverified_dependencies'):
            row.update(status='passed', reason='全部成员通过统一播放检测',
                       valid_until=min([timestamp(body_checked + timedelta(seconds=TTL_SECONDS)),
                                        *(candidates[cid]['valid_until'] for cid in ids),
                                        *(originals[child]['valid_until'] for child in row.get('child_original_ids', [])
                                          if child in originals and originals[child].get('valid_until'))]))
        else:
            row['status'] = 'unsupported' if counts['unsupported'] else 'failed' if counts['failed'] or row.get('parse_issues') else 'pending'
            row['reason'] = f'原始入口可读取；{len(ids)}项中通过{counts["passed"]}、失败{counts["failed"]}、待检测{counts["pending"]}、待适配{counts["unsupported"]}'
            if row.get('parse_issues'):
                row['reason'] += '；含无法解析的成员'
            if row.get('unverified_dependencies'):
                if row['status'] == 'pending' and not counts['pending']:
                    row['status'] = 'unsupported'
                row['reason'] += '；原始配置含未执行验证的依赖或规则：' + '、'.join(row['unverified_dependencies'])
            if child_failures:
                row['reason'] += '；子配置或直播清单未全部通过'
                if row['status'] == 'pending' and any(child.get('status') == 'failed' for child in child_failures):
                    row['status'] = 'failed'
            if not body_fresh:
                row['status'] = 'pending'
                row['reason'] += '；原始配置访问证据已过期'
        return ids
    for oid in list(originals):
        complete(oid)


def atomic_json(path, value):
    """Serialize incrementally; never allocate a second full catalog string."""
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w', encoding='utf-8', newline='\n') as handle:
        json.dump(value, handle, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
    for attempt in range(10):
        try:
            os.replace(temporary, path)
            break
        except PermissionError:
            if attempt == 9:
                raise
            # Windows readers can briefly hold a handle without delete sharing.
            time.sleep(.05 * (attempt + 1))


def recover_previous(output, previous, network):
    """Recover completed probes even when a previous process never finalized."""
    combined = {'schema_version': 2, 'network': network, 'candidates': [], 'originals': []}
    candidates, originals = {}, {}
    def merge(payload):
        if not isinstance(payload, dict) or payload.get('schema_version') != 2 or payload.get('network') != network:
            return
        for row in payload.get('candidates', []):
            key = row.get('identity')
            old = candidates.get(key)
            if key and (old is None or (row.get('last_attempt_at') or row.get('checked_at') or '') >=
                       (old.get('last_attempt_at') or old.get('checked_at') or '')):
                candidates[key] = row
        for row in payload.get('originals', []):
            key = row.get('id') or row.get('url')
            old = originals.get(key)
            if key and (old is None or (row.get('last_attempt_at') or row.get('checked_at') or '') >=
                       (old.get('last_attempt_at') or old.get('checked_at') or '')):
                originals[key] = row
    for source in (previous, Path(output) / 'verified-catalog.json', Path(output) / 'verification-checkpoint.json'):
        if isinstance(source, (str, Path)):
            try:
                with Path(source).open(encoding='utf-8-sig') as handle:
                    merge(json.load(handle))
            except (OSError, ValueError):
                continue
        elif source:
            merge(source)
    journal = Path(output) / 'verification-results.jsonl'
    if journal.is_file():
        with journal.open(encoding='utf-8') as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                    merge({**record, 'candidates': [record['candidate']]})
                except (ValueError, KeyError, TypeError):
                    # An interrupted final line never invalidates earlier probes.
                    continue
    combined.update(candidates=list(candidates.values()), originals=list(originals.values()))
    return combined


def save_checkpoint(output, inventory, network, attempted):
    # Pending untested lines are re-extracted from snapshots on resume. Keeping
    # only actual observations makes frequent checkpoints cheap for 50k lines.
    evidence = [r for r in inventory.candidates.values() if r.get('last_attempt_at') or r.get('checked_at')]
    atomic_json(Path(output) / 'verification-checkpoint.json', {
        'schema_version': 2, 'network': network, 'generated_at': timestamp(),
        'attempted_this_run': attempted, 'candidates': evidence,
        'originals': list(inventory.originals.values())})


def run_verification(catalog_dir: Path, output: Path, *, budget_seconds=None, max_live=None, workers=8,
                     network='cloud-public', previous=None, inputs=None, inventory_file=None,
                     batch_id=None, checkpoint_every=250):
    if ((budget_seconds is not None and budget_seconds <= 0)
            or (max_live is not None and max_live < 0) or not 1 <= workers <= 32
            or type(checkpoint_every) is not int or checkpoint_every <= 0):
        raise ValueError('invalid verification budget, live limit or workers')
    started = time.monotonic()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    # Fresh local snapshots cost no request. Bound additional nested-container
    # reads so a failing remote depot cannot consume the entire playback run.
    container_fetcher = Fetcher(Budget(512 * 1024 * 1024, min(300, budget_seconds * .25)
                                       if budget_seconds is not None else 300), allow_public_redirects=True)
    if isinstance(inputs, (str, Path)):
        inputs = json.loads(Path(inputs).read_text(encoding='utf-8-sig'))
    previous = recover_previous(output, previous, network)
    if inventory_file is None:
        inventory = extract_candidates(Path(catalog_dir), container_fetcher, inputs=inputs, previous=previous)
    else:
        with Path(inventory_file).open(encoding='utf-8-sig') as handle:
            frozen = json.load(handle)
        if frozen.get('schema_version') != 2 or frozen.get('network') != network:
            raise ValueError('frozen inventory schema or network mismatch')
        inventory = Inventory(previous)
        inventory.candidates = {row['id']: row for row in frozen['candidates']}
        inventory.originals = {row['id']: row for row in frozen.get('originals', [])}
        frozen = None
    remaining = (max(.1, budget_seconds - (time.monotonic() - started))
                 if budget_seconds is not None else None)
    fetcher = Fetcher(Budget(None, remaining), allow_public_redirects=True)
    candidates = list(inventory.candidates.values())
    apply_previous(candidates, previous, network)
    # One batch traverses a frozen inventory once, including after interruption.
    # A later independent batch may retry failed candidates again.
    completed_in_batch = {r['id'] for r in candidates if batch_id and r.get('last_batch_id') == batch_id
                          and r.get('status') in {'passed', 'failed', 'unsupported'}}
    previously_completed = len(completed_in_batch)
    previous = None
    save_checkpoint(output, inventory, network, 0)
    # The checkpoint now contains every recovered observation. Starting a new
    # journal also removes any incomplete tail left by an interrupted process.
    (output / 'verification-results.jsonl').write_text('', encoding='utf-8')
    policy = deepcopy(DEFAULT_POLICY)
    policy['limits'].update(light_wall_timeout_seconds=8, media_wall_timeout_seconds=16)
    tools = media_tools(ROOT)
    # Never-tested first, then oldest attempt; known domestic channels break
    # ties without preventing eventual traversal of the complete inventory.
    vod, live = select_probe_candidates([r for r in candidates if r['id'] not in completed_in_batch], max_live)
    # VOD cannot be starved by a large live list; both use the same gate.
    work = []
    vod, live = deque(vod), deque(live)
    while vod or live:
        if vod:
            work.append(vod.popleft())
        for _ in range(3):
            if live:
                work.append(live.popleft())
    attempted = 0
    total_work = len(work)
    scheduler = HostScheduler(work)
    statuses = Counter(r['status'] for r in candidates)
    last_checkpoint = time.monotonic()
    def progress(state):
        atomic_json(output / 'verification-progress.json', {
            'state': state, 'network': network, 'batch_id': batch_id, 'updated_at': timestamp(),
            'total_candidates': len(candidates), 'scheduled_this_process': total_work,
            'completed_this_process': attempted, 'completed_earlier_in_batch': previously_completed,
            'remaining_this_process': total_work - attempted, 'statuses': dict(statuses),
            'workers': workers, 'scheduler': 'largest_host_backlog',
            'elapsed_seconds': round(time.monotonic() - started, 2),
        })
    progress('running')
    with ThreadPoolExecutor(max_workers=workers) as pool:
        running = {}
        def submit():
            try:
                fetcher.budget.check()
            except FetchError:
                return False
            row = scheduler.take()
            if row is None:
                return False
            running[pool.submit(probe_candidate, row, fetcher, policy, tools, network)] = row
            return True
        for _ in range(workers):
            if not submit():
                break
        while running:
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                original = running.pop(future)
                scheduler.complete(original)
                checked = future.result()
                if batch_id:
                    checked['last_batch_id'] = batch_id
                inventory.candidates[original['id']] = checked
                statuses[original['status']] -= 1
                statuses[checked['status']] += 1
                attempted += 1
                # Append and flush before the next probe is submitted. A crash
                # loses neither the last 25 observations nor the whole run.
                with (output / 'verification-results.jsonl').open('a', encoding='utf-8', newline='\n') as journal:
                    json.dump({'schema_version': 2, 'network': network, 'candidate': checked}, journal,
                              ensure_ascii=False, separators=(',', ':'), allow_nan=False)
                    journal.write('\n')
                    journal.flush()
                    os.fsync(journal.fileno())
                if attempted % checkpoint_every == 0 or time.monotonic() - last_checkpoint >= 60:
                    save_checkpoint(output, inventory, network, attempted)
                    last_checkpoint = time.monotonic()
                if attempted % 25 == 0:
                    progress('running')
                    print(f'verified {attempted}/{len(work)}; last={checked["status"]}', flush=True)
                while len(running) < workers and submit():
                    pass
    # Evidence may expire during a long run. Never leave a stale pass exported.
    for row in inventory.candidates.values():
        if row['status'] == 'passed' and not fresh_pass(row):
            row.update(status='pending', reason=reason('stale_evidence'), valid_until=None, error_code='stale_evidence')
    summarize_originals(inventory)
    candidates = sorted(inventory.candidates.values(), key=lambda r: (r['kind'], r['name'], r['id']))
    counts = Counter(r['status'] for r in candidates)
    statuses = counts
    by_kind = {kind: dict(Counter(r['status'] for r in candidates if r['kind'] == kind)) for kind in ('vod', 'live', 'plugin')}
    generated = utcnow()
    result = {'schema_version': 2, 'generated_at': timestamp(generated), 'network': network,
              'valid_until': min((r['valid_until'] for r in candidates if r['status'] == 'passed'), default=timestamp(generated)),
              'probe_policy': {'same_gate_for_all_origins': True, 'ttl_seconds': TTL_SECONDS,
                               'vod_stages': list(VOD_STAGES), 'live_stages': list(LIVE_STAGES),
                               'decode_seconds': 1, 'scope': 'current sampled media; not every VOD title or long playback',
                               'third_party_plugins_executed': False},
              'summary': {'total': len(candidates), **dict(counts), 'by_kind': by_kind, 'attempted_this_run': attempted,
                          'elapsed_seconds': round(time.monotonic() - started, 2),
                          'bytes_read': container_fetcher.budget.bytes_used + fetcher.budget.bytes_used},
              'candidates': candidates, 'originals': list(inventory.originals.values())}
    atomic_json(output / 'verified-catalog.json', result)
    write_repeated_failures(output, candidates)
    save_checkpoint(output, inventory, network, attempted)
    progress('completed' if attempted == total_work else 'incomplete')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--budget-seconds', type=int, default=None,
                        help='optional total run time limit; per-request timeouts still apply')
    parser.add_argument('--max-live', type=int, default=None,
                        help='optional live candidate cap; omitted means verify every live candidate')
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--inventory-file', type=Path, help='resume the exact candidates in an existing verified catalog')
    parser.add_argument('--batch-id', help='stable id for resuming one complete traversal without repeating its observations')
    parser.add_argument('--checkpoint-every', type=int, default=250)
    parser.add_argument('--network', choices=['local-public', 'cloud-public', 'home-v4'], default='cloud-public')
    parser.add_argument('--previous', type=Path)
    parser.add_argument('--inputs', type=Path)
    args = parser.parse_args()
    result = run_verification(args.catalog_dir, args.output, budget_seconds=args.budget_seconds, max_live=args.max_live,
                              workers=args.workers, network=args.network, previous=args.previous, inputs=args.inputs,
                              inventory_file=args.inventory_file, batch_id=args.batch_id, checkpoint_every=args.checkpoint_every)
    print(json.dumps(result['summary'], ensure_ascii=False))


if __name__ == '__main__':
    main()
