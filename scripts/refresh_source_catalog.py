"""Refresh the two source classes, parse aggregator data and probe automatic media.

Only accepted records enter the exported subscriptions. Rejections remain in the
audit catalog. Upstream plugin code is never executed.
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
from urllib.parse import quote, urlencode, urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from livevideo.config_parser import parse_config_text
from livevideo.fetcher import Budget, FetchError, Fetcher
from livevideo.normalize import normalize_live, normalize_vod
from livevideo.probes import media_probe, media_tools, observation, reachability
from livevideo.registry import load_registry
from livevideo.source_catalog import assess_admission, canonical_url, merge_sources
from livevideo.vod import api_url, native_config, native_probe, playable_address

BASE = 'https://0.12yue.de5.net/'


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def fetch(fetcher, url, *, limit=12 * 1024 * 1024, timeout=15):
    parts = urlsplit(url)
    return fetcher.get(quote(url, safe=':/?&=%+#'), [parts.hostname], max_bytes=limit,
                       timeout=timeout, retries=0,
                       allowed_ports=[parts.port] if parts.port else [80, 443])


def load_directory(fetcher, inputs):
    """Read the directory metadata anew; never relabel saved metadata as current."""
    base = inputs.get('aggregator_url', BASE).rstrip('/') + '/'
    canonical_url(base)
    cfg = parse_config_text(fetch(fetcher, base + 'config.json', limit=100000).text())
    rows = []
    for filename, kind, domains in [('list.txt', 'tvbox_config', cfg['apiDomains']),
                                    ('livelist.txt', 'live_playlist', cfg['liveDomains'])]:
        text = fetch(fetcher, base + filename, limit=300000).text()
        for index, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            fields = line.strip().split('|') + [''] * 6
            mirrors = [{'url': item['base'] + fields[0], 'label': item['tag']} for item in domains]
            rows.append({'id': f'aggregator-{kind}-{index:03d}', 'name': re.sub(r'\.[^.]+$', '', fields[0]),
                         'entryKind': kind, 'mirrors': mirrors,
                         'candidateUrls': ([{'url': fields[3]}] if fields[3] else []) + mirrors})
    # Custom alternatives are distinct configs, unlike mirrors of one file.
    custom = json.loads(fetch(fetcher, base + 'cy/自定义点播混排.json', limit=300000).text())
    for index, group in enumerate(custom, 1):
        for number, item in enumerate(group.get('urls', []), 1):
            rows.append({'id': f'aggregator-custom-{index:03d}-{number}',
                         'name': group['name'] + ' / ' + str(number), 'entryKind': 'tvbox_config',
                         'mirrors': [], 'candidateUrls': [item]})
    return rows


def config_payload(text, source, effective_url):
    payload = parse_config_text(text)
    if isinstance(payload.get('sites'), list) and payload['sites']:
        valid_sites = []
        for site in payload['sites']:
            if not isinstance(site, dict):
                continue
            kind = site.get('type')
            if (not isinstance(site.get('key'), str) or not site['key'].strip()
                    or not isinstance(site.get('api'), str) or not site['api'].strip()
                    or isinstance(kind, bool) or not str(kind).isdigit()):
                continue
            valid_sites.append(site)
        if not valid_sites:
            raise ValueError('no_valid_sites')
        payload = {**payload, 'sites': valid_sites}
        parsed = normalize_vod(payload, source, effective_url)
        if not parsed['sites']:
            raise ValueError('no_valid_sites')
        return parsed['independent_config'], parsed
    if isinstance(payload.get('urls'), list) and payload['urls']:
        urls = []
        for item in payload['urls']:
            if not isinstance(item, dict) or not isinstance(item.get('url'), str):
                raise ValueError('invalid_depot_entry')
            target = urljoin(effective_url, item['url'])
            if urlsplit(target).scheme not in {'http', 'https'}:
                raise ValueError('invalid_depot_url')
            urls.append({**item, 'url': target})
        return {**payload, 'urls': urls}, {'sites': [], 'merge_issues': []}
    raise ValueError('missing_sites_or_depot_urls')


def live_snapshot(normalized):
    """Relocated snapshots retain absolute media URLs and required headers."""
    channels = {row['channel_id']: row for row in normalized['channels']}
    text = ['#EXTM3U']
    for line in normalized['lines']:
        channel = channels[line['channel_id']]
        name = channel['name'].replace('\r', ' ').replace('\n', ' ')
        def attribute(value):
            return str(value or '').replace('"', '').replace('\n', ' ').replace('\r', ' ')
        attrs = {'group-title': channel.get('group', ''), 'tvg-id': channel.get('epg_id'),
                 'tvg-logo': channel.get('logo'), 'tvg-country': channel.get('region')}
        metadata = ' '.join(key + '="' + attribute(value) + '"' for key, value in attrs.items() if value)
        text.append('#EXTINF:-1 ' + metadata + ',' + name)
        text.append(line['url'] + ('|' + urlencode(line['headers']) if line.get('headers') else ''))
    return '\n'.join(text) + '\n'


def valid_live(normalized):
    lines = []
    for line in normalized['lines']:
        try:
            canonical_url(line['url'])
        except ValueError:
            continue
        lines.append(line)
    if not lines:
        raise ValueError('no_valid_public_http_streams')
    return {**normalized, 'lines': lines}


def aggregator_entry(entry, fetcher, out):
    live = entry['entryKind'] == 'live_playlist'
    urls = list(dict.fromkeys(item['url'] for item in entry.get('candidateUrls', []) if item.get('url')))
    # Mirrors share identity; use the supplied aggregator host first.
    ordered = sorted(urls, key=lambda url: not url.startswith(BASE))
    row = {'id': entry['id'], 'name': entry['name'], 'owner': 'aggregator',
           'origin': BASE, 'kind_group': 'live' if live else 'config',
           'kind': '直播清单' if live else '点播配置', 'urls': urls,
           'origin_note': '从聚合站目录读取并展开；重复发现归入聚合站。',
           'evidence': [], 'tested': '配置解析', 'status_group': 'untested',
           'validation': {'result': 'fail', 'checked_at': now(), 'complete': False, 'schema_valid': False}}
    attempts = []
    for url in ordered[:2]:
        try:
            response = fetch(fetcher, url)
            text = response.text()
            source = {'id': entry['id'], 'name': entry['name'], 'kind': 'live_m3u' if text.lstrip().startswith('#EXTM3U') else 'live_txt'}
            if live:
                if text.lstrip().lower().startswith(('<!doctype', '<html')):
                    raise ValueError('html_instead_of_playlist')
                normalized = valid_live(normalize_live(text, source, response.url))
                payload = live_snapshot(normalized)
                sites = []
                media = {canonical_url(line['url']) for line in normalized['lines']}
                suffix = '.m3u'
            else:
                payload, normalized = config_payload(text, source, response.url)
                sites = normalized['sites']
                media = set()
                suffix = '.json'
            relative = 'configs/' + entry['id'] + suffix
            path = out / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(payload, str):
                path.write_text(payload, encoding='utf-8')
            else:
                dump(path, payload)
            digest = sha256(path.read_bytes()).hexdigest()
            row.update(snapshot=relative, test_time=now(), status='配置解析通过', reason='完整读取并解析；站内插件未执行。',
                       validation={'result': 'pass', 'checked_at': now(), 'complete': True, 'schema_valid': True,
                                   'sha256': digest, 'url': url, 'effective_url': response.url, 'bytes': len(response.data)})
            return row, sites, media
        except (FetchError, ValueError, UnicodeError, OSError) as exc:
            attempts.append({'url': url, 'error': exc.code if isinstance(exc, FetchError) else str(exc)[:160]})
    row['validation']['attempts'] = attempts
    row['reason'] = '；'.join(item['error'] for item in attempts) or '没有可读取的地址'
    row['status'] = '解析失败，未纳入'
    return row, [], set()


def site_rows(parent, sites):
    rows = []
    for site in sites:
        config = site['client_config']
        kind = str(config.get('type'))
        direct = kind in {'0', '1', '4'} and urlsplit(str(config.get('api'))).scheme in {'http', 'https'}
        rows.append({'id': site['site_id'], 'name': site['name'], 'owner': 'aggregator',
                     'origin': BASE, 'origin_note': '提取自: ' + parent['name'], 'kind_group': 'api' if direct else 'plugin',
                     'kind': '直接 HTTP API' if direct else '插件 / 规则站点',
                     'urls': [config['api']] if direct else [], 'api': config['api'], 'type': kind,
                     'ext': config.get('ext'), 'jar': config.get('jar'), 'config_spider': config.get('jar'),
                     'parents': [parent['id']], 'snapshot': parent.get('snapshot'),
                     'tested': '父配置完整解析 / 站点结构解析', 'status_group': 'untested',
                     'status': '配置解析通过', 'reason': '站点结构可解析；不表示已做播放检测。',
                     'validation': {**parent['validation'], 'schema_valid': True}})
    return rows


def automatic_rows(inputs):
    rows = []
    for item in inputs['automatic_items']:
        role = item['role']
        if role not in {'vod_api', 'vod_manifest', 'live_playlist'}:
            continue
        rows.append({'id': item['id'], 'name': item['name'], 'owner': 'automatic', 'urls': [item['url']],
                     'kind_group': {'vod_api': 'api', 'vod_manifest': 'config', 'live_playlist': 'live'}[role],
                     'kind': {'vod_api': '原生 VOD API', 'vod_manifest': '点播配置', 'live_playlist': '直播清单'}[role],
                     'origin': '此前助手自动获取', 'origin_note': '发现出处: ' + '、'.join(item.get('discovery', {}).get('origins', [])),
                     'registered_id': item.get('registered_id'), 'evidence': [], 'status_group': 'untested',
                     'validation': {}, 'reason': '待本轮访问与播放验证'})
    for line in inputs['automatic_live_lines']:
        rows.append({'id': line['line_id'], 'name': line['name'], 'owner': 'automatic', 'urls': [line['url']],
                     'kind_group': 'live', 'kind': '直播线路', 'origin': '此前助手自动获取 / 国内频道',
                     'origin_note': '从本项目整理清单逐条复核。', 'line': line, 'evidence': [], 'validation': {},
                     'status_group': 'untested', 'reason': '待本轮访问与播放验证'})
    return rows


def media_hosts(fetcher, address):
    """Read bounded HLS declarations to discover exact public dependency hosts."""
    hosts = {urlsplit(address).hostname}
    pending = [address]
    seen = set()
    for _ in range(4):
        if not pending:
            break
        target = pending.pop(0)
        if target in seen or not urlsplit(target).path.lower().endswith(('.m3u', '.m3u8')):
            continue
        seen.add(target)
        response = fetch(fetcher, target, limit=1024 * 1024, timeout=10)
        text = response.text()
        if not text.lstrip().startswith('#EXTM3U'):
            raise ValueError('invalid_playlist')
        children = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith('#')]
        children += re.findall(r'URI="([^"]+)"', text)
        for child in children:
            url = urljoin(response.url, child)
            parsed = urlsplit(url)
            if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
                continue
            hosts.add(parsed.hostname)
            if parsed.path.lower().endswith(('.m3u', '.m3u8')):
                pending.append(url)
    return sorted(hosts)


def probe_automatic(row, fetcher, registry, run_id, tools, network='local-public'):
    row = dict(row)
    policy = registry['policy']
    stages = {}
    started = now()
    try:
        if row['kind_group'] == 'api':
            base = canonical_url(row['urls'][0])
            payload = json.loads(fetch(fetcher, api_url(base, ac='list'), limit=3 * 1024 * 1024).text())
            source = {'id': row['id'], 'name': row['name'], 'url': base, 'allowed_hosts': [urlsplit(base).hostname],
                      'validation': {'api_sample': True, 'media_sample': True}, 'media_allowed_hosts': []}
            native_config(source, payload)
            stages['config'] = {'result': 'pass', 'checked_at': now()}
            first = payload['list'][0]
            detail = json.loads(fetch(fetcher, api_url(base, ac='videolist', ids=str(first['vod_id'])), limit=3 * 1024 * 1024).text())
            address = playable_address(detail['list'][0].get('vod_play_url'))
            if not address:
                raise ValueError('playback_address_unsupported')
            source['media_allowed_hosts'] = media_hosts(fetcher, address)
            observations = native_probe(fetcher, source, {'site_id': row['id'], 'revision': 'current'},
                                        run_id, network, policy, tools=tools)
            row['sample'] = {'title': first.get('vod_name'), 'media_host': urlsplit(address).hostname,
                             'media_allowed_hosts': source['media_allowed_hosts']}
        elif row.get('line'):
            line = row['line']
            source = next(s for s in registry['sources'] if s['id'] == 'domestic_curated')
            stages['config'] = {'result': 'pass', 'checked_at': now()}
            allowed = source['media_allowed_hosts']
            ports = source['media_allowed_ports']
            observations = [reachability(fetcher, line, allowed, run_id, network, policy, allowed_ports=ports)]
            observations += media_probe(fetcher, line, allowed, run_id, network, policy, tools, allowed_ports=ports)
        else:
            # A whole remote list/config is a discovery container. Its members
            # must pass individually before any media is exported.
            response = fetch(fetcher, row['urls'][0])
            if row['kind_group'] == 'config':
                config_payload(response.text(), {'id': row['id']}, response.url)
            else:
                live = normalize_live(response.text(), {'id': row['id'], 'kind': 'live_m3u'}, response.url)
                if not live['lines']:
                    raise ValueError('no_public_http_streams')
            stages['config'] = {'result': 'pass', 'checked_at': now()}
            row['reason'] = '配置可访问；成员尚未逐条通过媒体与解码，暂不纳入。'
            observations = []
        for record in observations:
            previous = stages.get(record['stage'])
            if previous is None or record.get('checked_at', '') >= previous.get('checked_at', ''):
                stages[record['stage']] = record
        row['validation'] = {'checked_at': now(), 'stages': stages, 'result': 'pass'}
        row['observations'] = observations
    except (FetchError, ValueError, KeyError, IndexError, TypeError, OSError) as exc:
        error = exc.code if isinstance(exc, FetchError) else str(exc)[:160]
        row['validation'] = {'checked_at': now(), 'result': 'fail', 'stages': stages, 'error': error}
        row['reason'] = error
    row['test_time'] = started
    row['tested'] = '、'.join(stages) or '访问失败'
    row['status_group'] = 'tested'
    row['admission'] = assess_admission(row)
    row['status'] = '本轮访问与短解码通过' if row['admission']['eligible'] else '验证未通过，暂不纳入'
    return row


def refresh(args):
    inputs = read(args.inputs)
    registry = load_registry(ROOT / 'config')
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    if inputs.get('discovery'):
        dump(out / 'discovery.json', inputs['discovery'])
    fetcher = Fetcher(Budget(800 * 1024 * 1024, args.budget_seconds))
    directory_error = None
    try:
        directory = load_directory(fetcher, inputs)
    except (FetchError, ValueError, OSError, UnicodeError, KeyError) as exc:
        directory_error = exc.code if isinstance(exc, FetchError) else str(exc)[:160]
        # Saved entry URLs are discovery seeds only. Every body is fetched
        # again below; a failed directory cannot grant fresh admission.
        directory = inputs.get('directory_entries', [])
        print('aggregator directory unavailable; re-reading registered entry URLs: ' + directory_error, flush=True)
    dump(out / 'directory.json', {'fetched_at': now(), 'url': inputs.get('aggregator_url', BASE),
                                 'entries': directory, 'directory_error': directory_error})
    aggregator = []
    media_parents = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = {pool.submit(aggregator_entry, entry, fetcher, out): entry for entry in directory}
        for index, future in enumerate(as_completed(pending), 1):
            row, sites, media = future.result()
            aggregator.append(row)
            aggregator.extend(site_rows(row, sites))
            for address in media:
                media_parents.setdefault(address, row)
            if index % 20 == 0 or index == len(directory):
                print(f'aggregator configs {index}/{len(directory)}', flush=True)
    automatic = automatic_rows(inputs)
    retained = []
    for row in automatic:
        if row.get('line') and canonical_url(row['urls'][0]) in media_parents:
            parent = media_parents[canonical_url(row['urls'][0])]
            aggregator.append({**row, 'owner': 'aggregator', 'origin': BASE, 'parents': [parent['id']],
                               'origin_note': '聚合站直播清单与自动获取重复，归聚合站。',
                               'validation': parent['validation'], 'snapshot': parent['snapshot']})
        retained.append(row)
    merged = merge_sources(aggregator, retained)
    automatic = [row for row in merged if row['owner'] == 'automatic']
    tools = media_tools(ROOT)
    run_id = 'catalog-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    checked = {}
    if not getattr(args, 'skip_playback', False):
        with ThreadPoolExecutor(max_workers=5) as pool:
            pending = {pool.submit(probe_automatic, row, fetcher, registry, run_id, tools, args.network): row for row in automatic}
            for index, future in enumerate(as_completed(pending), 1):
                row = future.result()
                checked[row['id']] = row
                print(f'automatic {index}/{len(automatic)} {row["name"]} {row["admission"]["eligible"]}', flush=True)
    rows = [checked.get(row['id'], row) for row in merged]
    for row in rows:
        row['admission'] = assess_admission(row)
    summary = {owner: {'total': sum(row['owner'] == owner for row in rows),
                       'eligible': sum(row['owner'] == owner and row['admission']['eligible'] for row in rows),
                       'rejected': sum(row['owner'] == owner and not row['admission']['eligible'] for row in rows)}
               for owner in ('aggregator', 'automatic')}
    result = {'schema_version': 1, 'generated_at': now(), 'run_id': run_id, 'origin_url': BASE,
              'network': args.network, 'policy': {'duplicate_preference': 'aggregator', 'automatic_max_age_seconds': 86400,
                  'automatic_playback_scope': 'current access, API functions, media sample and one-second local decode'},
              'summary': summary, 'directory_entries': len(directory), 'directory_error': directory_error,
              'parsed_directory_entries': sum(r['kind_group'] in {'live', 'config'} and r['validation'].get('schema_valid') for r in aggregator),
              'expanded_live_urls': len(media_parents), 'sources': rows}
    dump(out / 'source-catalog.json', result)
    accepted = [row for row in rows if row['admission']['eligible']]
    dump(out / 'aggregator-sources.json', [row for row in accepted if row['owner'] == 'aggregator'])
    dump(out / 'automatic-sources.json', [row for row in accepted if row['owner'] == 'automatic'])
    live = ['#EXTM3U']
    for row in accepted:
        if row['owner'] == 'automatic' and row.get('line'):
            address = row['urls'][0] + ('|' + urlencode(row['line']['headers']) if row['line'].get('headers') else '')
            live.extend(['#EXTINF:-1,' + row['name'].replace('\n', ' ').replace('\r', ' '), address])
    (out / 'automatic-live.m3u').write_text('\n'.join(live) + '\n', encoding='utf-8')
    dump(out / 'automatic-vod.json', {'sites': [{'key': row['id'], 'name': row['name'], 'type': 1, 'api': row['urls'][0], 'searchable': 1, 'quickSearch': 1, 'filterable': 1}
                                               for row in accepted if row['owner'] == 'automatic' and row['kind_group'] == 'api']})
    print(json.dumps(summary, ensure_ascii=False), flush=True)


def retry_failed(args):
    """Retry rejected configs; reparse saved snapshots without redating probes."""
    out = args.output
    previous = read(out / 'source-catalog.json')
    directory = read(out / 'directory.json')['entries']
    existing = {r['id']: r for r in previous['sources']}
    inputs = read(args.inputs)
    fetcher = Fetcher(Budget(250 * 1024 * 1024, args.budget_seconds))
    aggregator, media_parents = [], {}
    for index, entry in enumerate(directory, 1):
        row = existing.get(entry['id'], {})
        if row.get('snapshot') and row.get('validation', {}).get('schema_valid'):
            path = out / row['snapshot']
            effective = row['validation'].get('effective_url') or row['validation']['url']
            source = {'id': row['id'], 'kind': 'live_m3u'}
            try:
                if row['kind_group'] == 'live':
                    normalized = valid_live(normalize_live(path.read_text(encoding='utf-8-sig'), source, effective))
                    path.write_text(live_snapshot(normalized), encoding='utf-8')
                    sites, media = [], {canonical_url(r['url']) for r in normalized['lines']}
                else:
                    payload, normalized = config_payload(path.read_text(encoding='utf-8-sig'), source, effective)
                    dump(path, payload)
                    sites, media = normalized['sites'], set()
                row['validation']['sha256'] = sha256(path.read_bytes()).hexdigest()
            except (ValueError, OSError) as exc:
                row, sites, media = aggregator_entry(entry, fetcher, out)
        else:
            row, sites, media = aggregator_entry(entry, fetcher, out)
        # Reconstruct identities from the original directory and current parsed
        # contents, instead of retaining stale duplicate/admission projections.
        for field in ('discovery_evidence', 'discovery_channels', 'merged_ids', 'duplicate_count', 'resource_key', 'admission'):
            row.pop(field, None)
        aggregator.append(row)
        aggregator.extend(site_rows(row, sites))
        for address in media:
            media_parents.setdefault(address, row)
        if index % 40 == 0:
            print(f'revalidated snapshots {index}/{len(directory)}', flush=True)
    automatic = automatic_rows(inputs)
    for row in automatic:
        old = existing.get(row['id'])
        if old and old['owner'] == 'automatic':
            row.update({k: old[k] for k in ('validation', 'sample', 'observations', 'tested', 'test_time', 'status', 'reason') if k in old})
        if row.get('line') and canonical_url(row['urls'][0]) in media_parents:
            parent = media_parents[canonical_url(row['urls'][0])]
            aggregator.append({**row, 'owner': 'aggregator', 'origin': BASE, 'parents': [parent['id']],
                               'origin_note': '与聚合站节目地址重复，汇总取聚合站。',
                               'validation': parent['validation'], 'snapshot': parent['snapshot']})
    rows = merge_sources(aggregator, automatic)
    summary = {owner: {'total': sum(r['owner'] == owner for r in rows),
                       'eligible': sum(r['owner'] == owner and r['admission']['eligible'] for r in rows),
                       'rejected': sum(r['owner'] == owner and not r['admission']['eligible'] for r in rows)}
               for owner in ('aggregator', 'automatic')}
    result = {**previous, 'summary': summary, 'sources': rows, 'snapshots_revalidated_at': now(),
              'expanded_live_urls': len(media_parents),
              'parsed_directory_entries': sum(r['validation'].get('schema_valid') is True for r in aggregator if r['id'] in {e['id'] for e in directory})}
    dump(out / 'source-catalog.json', result)
    print(json.dumps(summary, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, default=ROOT / 'config/source-catalog-inputs.json')
    parser.add_argument('--output', type=Path, default=ROOT / '.work/source-catalog-20261210')
    parser.add_argument('--budget-seconds', type=int, default=900)
    parser.add_argument('--network', choices=['local-public', 'cloud-public', 'home-v4'], default='local-public')
    parser.add_argument('--retry-failed', action='store_true', help='reparse saved snapshots and retry only failed aggregator entries')
    parser.add_argument('--skip-playback', action='store_true', help='discovery-only stage; unified verified_catalog performs playback for every origin')
    args = parser.parse_args()
    if args.retry_failed:
        retry_failed(args)
    else:
        refresh(args)


if __name__ == '__main__':
    main()
