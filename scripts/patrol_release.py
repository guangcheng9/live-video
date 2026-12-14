"""Build only the allowlisted public files. Raw discovery snapshots stay off Pages."""
import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from zipfile import ZipFile

import verified_catalog as vc
from build_source_review import build_current
from catalog_live import _render, _group, _playable
from catalog_site import _safe_members
from livevideo.cloud_state import _request
from livevideo.research_report import render_source_review
from live_patrol import identity, migrate, patrol, published
from patrol_configs import configure
from verified_subscriptions import public_address, write_json

STATE = Path('.work/patrol-state.json')
BASELINE = 'e897c74a2c8dcb2dbcf39e14ff3281fe86d6e0d418fc084885399a5835bfeff2'


def read(path):
    return json.loads(path.read_bytes())


def restore(directory):
    repo, token = os.environ['GITHUB_REPOSITORY'], os.environ['GH_TOKEN']
    api = 'https://api.github.com/repos/' + repo + '/actions/'
    def get(path, limit=2*1024**2):
        return _request(api+path, token, limit)
    artifacts = json.loads(get('artifacts?name=patrol-state&per_page=30'))['artifacts']
    for art in sorted(artifacts, key=lambda a: a['created_at'], reverse=True):
        run = art.get('workflow_run') or {}
        if (art['name'] != 'patrol-state' or art['expired'] or not run or
                str(run['id']) == os.environ['GITHUB_RUN_ID'] or run['head_branch'] != os.environ['DEFAULT_BRANCH']):
            continue
        info = json.loads(get('runs/' + str(int(run['id']))))
        if (info['event'] not in ('schedule','workflow_dispatch') or info['head_repository']['full_name'] != repo
                or info['path'] not in ('.github/workflows/cloud.yml','.github/workflows/publish-catalog.yml')
                or info['status'] != 'completed' or info['conclusion'] not in ('success','failure')):
            continue
        with ZipFile(BytesIO(get(f"artifacts/{int(art['id'])}/zip", 64*1024**2))) as z:
            _safe_members(z)
            previous = json.loads(z.read('patrol-state.json'))
            if previous['schema'] != 1 or not previous['members'] or not previous['published']:
                raise ValueError('invalid prior patrol state')
            write_json(STATE, previous)
            print('Restored patrol state from', run['id'])
            return
    # One-time migration uses the exact production snapshot that was audited locally.
    if artifacts or repo != 'guangcheng9/live-video' or os.environ.get('CATALOG_ASSET_URL'):
        raise ValueError('patrol state unavailable, no automatic reset')
    with ZipFile(BytesIO(get('artifacts/16704490487/zip', 32*1024**2))) as z:
        _safe_members(z)
        manifest = z.read('catalog-release.json')
        if sha256(manifest).hexdigest() != BASELINE:
            raise ValueError('incorrect migration baseline')
        for entry in json.loads(manifest)['files']:
            name = entry['path']
            if name == 'source-catalog.json' or name.startswith('configs/'):
                raw = z.read(name)
                if sha256(raw).hexdigest() != entry['sha256']:
                    raise ValueError('damaged migration baseline')
                path = directory / name
                path.resolve().relative_to(directory.resolve())
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
    print('Using audited production inputs for initial migration')


def build(directory, output, base):
    previous = read(STATE) if STATE.exists() else None
    base = base.rstrip('/') + '/'
    if not base.startswith('https://') or not public_address(base) or output.exists():
        raise ValueError('require public HTTPS and a new output directory')
    output.mkdir(parents=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)
        build_current(directory, stage, base, published=True)
        inventory = read(stage/'aggregator-live-inventory.json')
        candidates = {}
        for row in inventory['lines']:
            if (public_address(row['url']) and not vc.contains_credentials(row['headers'])
                    and set(row['headers']) <= {'user-agent','referer','origin','accept','accept-language'}):
                candidates.setdefault(identity(row), row)
        # Curated lines must remain testable even when the legacy single probe fails.
        for line in read(vc.ROOT/'config/source-catalog-inputs.json')['automatic_live_lines']:
            row = _playable(line['name'], line['url'], line.get('headers', {}), '', '')
            if not row or not public_address(row['url']) or vc.contains_credentials(row['headers']):
                continue
            row.update(group=_group(row['name'], ''), line_id=line['line_id'], automatic_passed=False)
            candidates.setdefault(identity(row), row)
        if not previous:
            states = migrate(read(vc.ROOT/'config/live-bootstrap.json'), candidates, int(time.time()))
            attempted = 0
            if len(states) < 100:
                raise ValueError('insufficient fresh bootstrap evidence')
        else:
            if len(candidates) < previous['inventory_size'] * .7:
                raise ValueError('incomplete discovery, retaining last release')
            for key, row in previous.get('reserve', {}).items():
                if identity(row) != key:
                    raise ValueError('invalid reserve identity')
                candidates.setdefault(key, row)
            for key, row in previous['members'].items():
                if key != identity(row) or not previous['states'][key].get('active'):
                    raise ValueError('inconsistent active membership')
                candidates.setdefault(key, row)
            states, attempted = patrol(candidates, previous['states'], quick=os.getenv('QUICK_PATROL') == 'true')
        lines = published(candidates, states)
        if not lines or (previous and len(lines) < .75 * previous['published']):
            raise ValueError('refusing an empty or unexpectedly reduced playlist')
        groups = Counter(r['group'] for r in lines)
        summary = dict(line_count=len(lines), channel_count=len({r['name'] for r in lines}),
                       group_count=len(groups), groups=dict(groups), candidate_count=len(candidates),
                       checked_this_run=attempted, network='cloud-public' if previous else 'local-public-retry',
                       generated_at=vc.timestamp(), minimum_gap_seconds=1800, join_passes=2, remove_failures=3,
                       max_lines_per_name=3, active_before_cap=sum(bool(s.get('active')) for s in states.values()))
        for filename in ('live.m3u','aggregator-live.m3u','automatic-live.m3u'):
            (output/filename).write_text(_render(lines),encoding='utf8')
        write_json(output/'aggregator-live-inventory.json', dict(summary=summary,lines=lines,scope='stable'))
        access = configure(stage, output, base, summary)
        count = len(access['configurations'])
        if previous and count < previous['config_count'] * .8:
            raise ValueError('incomplete configuration discovery')
        summary.update(config_count=count, sites=access['sites'], all_sites=access['all_sites'])
        write_json(output/'patrol.json', summary)
        data = read(stage/'source-review.json')
        data.update(client_access=access, live_catalog=summary, findings=[], downloads=[
            {'name': name, 'path': name} for name in ('box.json','all-sites.json','client-access.json',
                                                      'live.m3u','patrol.json','depot.json')])
        data['source_check_note'] = '来源准入用于发现候选。最终直播以巡检清单 live.m3u 为准。'
        write_json(output/'source-review.json', data)
        (output/'audit.html').write_text(render_source_review(data),encoding='utf8')
    files = [{'path': p.relative_to(output).as_posix(), 'bytes': p.stat().st_size,
              'sha256': sha256(p.read_bytes()).hexdigest()} for p in sorted(output.rglob('*')) if p.is_file()]
    write_json(output/'catalog-release.json', dict(schema_version=3, base_url=base, network=summary['network'],
               generated_at=summary['generated_at'], files=files, counts=summary, stable_live=True))
    verify(output, base)
    members = {k:r for k,r in candidates.items() if states.get(k,{}).get('active')}
    reserve = {k:r for k,r in candidates.items() if k in states and not states[k].get('active')}
    write_json(STATE, dict(schema=1, members=members, reserve=reserve, states={k:s for k,s in states.items() if k in candidates},
                          published=len(lines), inventory_size=len({identity(r) for r in inventory['lines']}), config_count=count))
    print(json.dumps(summary,ensure_ascii=False))


def verify(output, base):
    manifest = read(output/'catalog-release.json')
    files = {p.relative_to(output).as_posix() for p in output.rglob('*') if p.is_file()}
    if files != {e['path'] for e in manifest['files']} | {'catalog-release.json'}:
        raise ValueError('unlisted public files')
    lines = read(output/'aggregator-live-inventory.json')['lines']
    if (not lines or len(lines) != manifest['counts']['line_count'] or len({identity(r) for r in lines}) != len(lines)
            or max(Counter(r['name'] for r in lines).values()) > 3):
        raise ValueError('invalid live membership')
    playlist = _render(lines)
    aliases = {'live.m3u','aggregator-live.m3u','automatic-live.m3u'}
    if {p for p in files if p.endswith('.m3u')} != aliases:
        raise ValueError('unexpected playlist')
    for path in aliases:
        if (output/path).read_text(encoding='utf8') != playlist:
            raise ValueError('playlist mismatch')
    for path in files:
        if path.startswith('configs/') or path in ('box.json','client-box.json','vod.json','all-sites.json',
                                                   'automatic-box.json','aggregator-live.json'):
            cfg = read(output/path)
            if cfg.get('urls') or cfg.get('lives') != [{'name':'稳定直播','type':0,'url':base+'live.m3u'}]:
                raise ValueError('unfiltered live reference')
    for name in ('box.json','all-sites.json'):
        sites = read(output/name)['sites']
        if not sites or len(sites) != len({s['key'] for s in sites}):
            raise ValueError('missing sites or duplicate site keys')
    for item in read(output/'depot.json')['urls']:
        if not item['url'].startswith(base) or item['url'][len(base):] not in files:
            raise ValueError('missing depot target')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=['restore','build'])
    parser.add_argument('--catalog-dir',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('catalog-site'))
    parser.add_argument('--base-url')
    args = parser.parse_args()
    if args.action == 'restore':
        restore(args.catalog_dir)
    else:
        build(args.catalog_dir, args.output, args.base_url)
