"""Independent live probes and conservative membership transitions for Pages."""
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
import json
import time

import verified_catalog as vc
from livevideo.normalize import _protocol

GAP = 1800
DAY = 86400
NETWORK = 'cloud-public'


def identity(row):
    return vc.digest(['live', row['url'], {k.lower(): v for k, v in row['headers'].items()}])


def migrate(seed, candidates, now):
    if seed.get('network') != 'local-public-retry':
        raise ValueError('unexpected seed network')
    return {key: dict(active=True, last=b, success=b, streak=2, network=seed['network'], first=a)
            for key, (a, b) in seed['pairs'].items()
            if key in candidates and now - DAY < a <= b - GAP and b <= now}


def verdict(row):
    if vc.fresh_pass(row):
        return 1
    stage = row.get('stages', {}).get(row.get('failed_stage'), {})
    if (row.get('status') != 'failed' or stage.get('result') != 'fail'
            or 429 in (row.get('http_status'), stage.get('http_status'))):
        return 0
    return -1 if row.get('error_code') in {
        'http_error', 'server_error', 'invalid_playlist', 'decode_failed', 'media_unreadable',
        'dns_failed', 'fetch_timeout', 'connection_failed'} else 0


def transition(previous, result, at, network=NETWORK):
    """Unknown results only move the scheduling cursor. Never count cached evidence."""
    state = dict(previous)
    if at - state.get('attempt', state.get('last', 0)) < GAP:
        return state
    state['attempt'] = at
    if not result:
        return state
    count = state.get('streak', 0)
    if (state.get('network') != network or count * result <= 0
            or (result > 0 and at - state.get('last', 0) >= DAY)):
        count = 0
    count += result
    state.update(last=at, network=network, streak=count)
    if result > 0:
        state['success'] = at
        if count == 1:
            state['first'] = at
        if count >= 2:
            state['active'] = True
            state['admitted_by'] = network
    elif count <= -3:
        state['active'] = False
    return state


def schedule(candidates, states, now, limit=2400, priority=()):
    # Keep capacity for recovery even when many current lines require renewal.
    buckets = [[], [], []]
    for key, row in candidates.items():
        s = states.get(key, {})
        at = s.get('attempt', s.get('last', 0))
        if now - at < GAP:
            continue
        bucket = 0 if s.get('active') else 1 if s.get('streak') == 1 and now-at < DAY else 2
        rank = (0 if row.get('automatic_passed') or row.get('group') in ('央视', '卫视') else
                1 if key in priority else 2)
        buckets[bucket].append((at, rank, key))
    selected, extra = [], []
    for bucket, share in zip(buckets, (limit//2, limit//6, limit-limit//2-limit//6)):
        bucket.sort()
        selected.extend(bucket[:share])
        extra.extend(bucket[share:])
    selected.extend(extra[:limit-len(selected)])
    return [dict(candidates[k], kind='live', id='verified_' + k[:24], identity=k,
                 protocol=_protocol(candidates[k]['url'])) for _, _, k in selected]


def guarded_update(states, results, controls_ok):
    if not controls_ok:
        raise ValueError('network controls failed, retain previous release')
    updated = states.copy()
    affected = active = failures = 0
    for row in results:
        key = identity(row)
        if key != row['identity'] or row['id'] != 'verified_' + key[:24]:
            raise ValueError('probe identity changed')
        stamp = vc.instant(row.get('checked_at'))
        if not stamp or stamp > vc.utcnow():
            continue
        prior = states.get(key, {})
        outcome = verdict(row)
        current = transition(prior, outcome, int(stamp.timestamp()))
        updated[key] = current
        if prior.get('active') and outcome:
            active += 1
            failures += outcome < 0
            affected += not current.get('active')
    if active >= 20 and (failures > active * .8 or affected > active * .25):
        raise ValueError('abnormal loss of active channels, quarantine run')
    return updated


def patrol(candidates, states, seconds=2700, *, quick=False):
    seed = json.loads((vc.ROOT/'config/live-bootstrap.json').read_bytes())
    now = int(time.time())
    states = states.copy()
    for key, at in seed.get('cloud_samples', {}).items():
        if key in candidates and key not in states and now - DAY < at <= now:
            states[key] = transition({}, 1, at)
    rows = schedule(candidates, states, now, priority=set(seed.get('priority', [])))
    if quick:
        # Keep normal probes and controls, change only the size of this batch.
        domestic = [r for r in rows if r['identity'] in seed.get('cloud_samples', {})]
        rows = domestic + [r for r in rows if r['identity'] not in seed.get('cloud_samples', {})][:64]
    if not rows:
        return states, 0
    tools = vc.media_tools(vc.ROOT)
    if not all(tools):
        raise ValueError('media tools required')
    policy = deepcopy(vc.DEFAULT_POLICY)
    policy['limits'].update(light_wall_timeout_seconds=10, media_wall_timeout_seconds=24)
    scheduler = vc.HostScheduler(rows, host_limit=2)
    fetcher = vc.Fetcher(vc.Budget(12 * 1024**3, seconds), allow_public_redirects=True)
    deadline = time.monotonic() + seconds
    controls = ['https://www.githubstatus.com/api/v2/status.json', 'https://www.cloudflare.com/robots.txt',
                'https://www.microsoft.com/robots.txt']

    def healthy():
        count = 0
        for address in controls:
            try:
                vc.request(vc.Fetcher(vc.Budget(1024**2, 10)), address, limit=1024**2, timeout=6)
                count += 1
            except (vc.FetchError, OSError, ValueError):
                pass
        return count >= 2

    if not healthy():
        raise ValueError('opening network control failed')
    results, running, cooling = [], {}, set()
    with ThreadPoolExecutor(max_workers=16) as pool:
        while True:
            while len(running) < 16 and time.monotonic() < deadline:
                row = scheduler.take()
                if not row:
                    break
                if vc.probe_host(row) in cooling:
                    scheduler.complete(row)
                    continue
                running[pool.submit(vc.probe_candidate, row, fetcher, policy, tools, NETWORK)] = row
            if not running:
                break
            for future in wait(running, return_when=FIRST_COMPLETED)[0]:
                original = running.pop(future)
                scheduler.complete(original)
                result = future.result()
                if result.get('http_status') == 429 or result.get('error_code') == 'rate_limited':
                    cooling.add(vc.probe_host(original))
                results.append(result)
                if len(results) % 250 == 0:
                    print('patrol', len(results), Counter(verdict(r) for r in results), flush=True)
                    if not healthy():
                        raise ValueError('network control failed during patrol')
    if not any(verdict(r) == 1 for r in results):
        raise ValueError('no successful media controls, retaining previous state')
    return guarded_update(states, results, healthy()), len(results)


def published(candidates, states):
    counts = Counter()
    lines = []
    for key, row in sorted(candidates.items(), key=lambda item: (
            not item[1].get('automatic_passed'), item[1]['group'], item[1]['name'],
            item[0])):
        if not states.get(key, {}).get('active') or counts[row['name']] >= 3:
            continue
        counts[row['name']] += 1
        lines.append(dict(row, scope='stable', last_success=states[key]['success']))
    return lines
