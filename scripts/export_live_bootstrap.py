"""Export address-free, independently verified migration evidence from completed retry runs."""
from pathlib import Path
import json
from verified_catalog import digest, fresh_pass, instant, utcnow


def pairs(directory):
    audit = json.loads((directory / 'coverage-audit.json').read_bytes())
    if not all(audit.get(k) is True for k in ('identity_sets_match', 'exact_id_url_headers_match',
                                              'healthy_window_evidence_only', 'independent_gap_satisfied')):
        raise ValueError('incomplete retry audit')
    result = []
    now = utcnow()
    for number in (1, 2):
        path = directory / f'round{number}/observations.jsonl'
        healthy = set()
        with path.open(encoding='utf8') as stream:
            for line in stream:
                if '"window_end"' in line:
                    event = json.loads(line)
                    if event['type'] == 'window_end' and event['healthy']:
                        healthy.add(event['window'])
        rows = {}
        with path.open(encoding='utf8') as stream:
            for line in stream:
                event = json.loads(line)
                if event['type'] != 'result' or event['window'] not in healthy:
                    continue
                row = event['candidate']
                key = digest(['live', row['url'], row['headers']])
                if key != row['identity'] or row['id'] != 'verified_' + key[:24]:
                    raise ValueError('identity mismatch')
                rows[key] = int(instant(row['checked_at']).timestamp()) if fresh_pass(row, now) else 0
        if len(rows) != audit['target_count']:
            raise ValueError('incomplete round')
        result.append(rows)
    first, second = result
    if first.keys() != second.keys():
        raise ValueError('round mismatch')
    return {k: [first[k], second[k]] if first[k] and second[k]-first[k] >= 1800 else None for k in second}


def cloud_samples(snapshot):
    from livevideo.source_catalog import assess_admission
    samples = {}
    for row in snapshot['sources']:
        if row['owner'] != 'automatic' or not row.get('line') or not assess_admission(row)['eligible']:
            continue
        line = row['line']
        stages = row['validation']['stages']
        if not all(stages[k].get('network_profile') == 'cloud-public'
                   and stages[k].get('target_id') == line['line_id']
                   and stages[k].get('target_revision') == line['revision']
                   for k in ('reachability','media','decode')):
            continue
        key = digest(['live', line['url'], {k.lower():v for k,v in line['headers'].items()}])
        samples[key] = int(min(instant(s['checked_at']) for s in stages.values()).timestamp())
    return samples


if __name__ == '__main__':
    evidence = pairs(Path('.work/live-retry-20261211'))
    evidence.update(pairs(Path('.work/retest-intermittent-inconclusive-20261214')))
    passed = {k: v for k, v in sorted(evidence.items()) if v}
    baseline = json.loads(Path('.work/patrol-baseline/aggregator-live-inventory.json').read_bytes())
    known = {digest(['live', row['url'], row['headers']]) for row in baseline['lines']}
    full = json.loads(Path('.work/recheck-20261211/full-check/verified-catalog.json').read_bytes())
    priority = sorted(known & {r['identity'] for r in full['candidates']
                               if r['kind'] == 'live' and r['status'] == 'passed'})
    cloud = cloud_samples(json.loads(Path('.work/patrol-baseline/source-catalog.json').read_bytes()))
    print(len(passed))
    Path('config/live-bootstrap.json').write_text(json.dumps({'network':'local-public-retry','pairs':passed,'priority':priority,'cloud_samples':cloud}, indent=1)+'\n', encoding='utf8')
