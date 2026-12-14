"""The final TVBox exports share the same playback gate for both origins."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sys
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from verified_subscriptions import build_subscriptions, fresh_pass
from livevideo.source_catalog import LIVE_STAGES, NATIVE_STAGES


class VerifiedSubscriptionsTests(unittest.TestCase):
    def setUp(self):
        self.work = ROOT / '.work/test-temp' / ('verified-exports-' + uuid4().hex)
        self.catalog, self.output = self.work / 'catalog', self.work / 'site'
        self.catalog.mkdir(parents=True)
        self.addCleanup(lambda: shutil.rmtree(self.work))

    def row(self, identifier, owner='aggregator', kind='vod'):
        stamp = datetime.now(timezone.utc) - timedelta(seconds=5)
        return {'id': identifier, 'name': identifier, 'url': 'https://media.example/' + identifier,
                'kind': kind, 'status': 'passed', 'checked_at': stamp.isoformat(),
                'valid_until': (stamp + timedelta(hours=24)).isoformat(),
                'stages': {key: {'result': 'pass', 'checked_at': stamp.isoformat()}
                           for key in (NATIVE_STAGES if kind == 'vod' else LIVE_STAGES)},
                'origins': [{'id': identifier, 'owner': owner}], 'headers': {}}

    def build(self, candidates):
        payload = {'schema_version': 2, 'network': 'cloud-public', 'candidates': candidates, 'originals': []}
        (self.catalog / 'verified-catalog.json').write_text(json.dumps(payload), encoding='utf-8')
        return build_subscriptions(self.catalog, self.output, 'https://subscriptions.example/')

    def read(self, filename):
        return json.loads((self.output / filename).read_text(encoding='utf-8'))

    def test_origin_never_bypasses_missing_or_failed_playback_stages(self):
        passed = self.row('passed')
        unchecked = self.row('only_parsed')
        unchecked['stages'] = {'config': unchecked['stages']['config']}
        failed = self.row('failed', 'automatic')
        failed['stages']['decode']['result'] = 'fail'
        data = self.build([passed, unchecked, failed])
        self.assertEqual([item['api'] for item in self.read('box.json')['sites']], [passed['url']])
        self.assertEqual(data['counts']['vod'], 1)
        self.assertEqual(data['counts']['pending'], 2)
        self.assertFalse((self.output / 'configs/aggregator.json').exists())

    def test_expiry_and_future_evidence_are_rejected_for_both_origins(self):
        for owner in ('aggregator', 'automatic'):
            row = self.row(owner, owner)
            row['valid_until'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            self.assertFalse(fresh_pass(row))
            row = self.row(owner, owner)
            row['stages']['decode']['checked_at'] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            self.assertFalse(fresh_pass(row))

    def test_shards_and_origin_profiles_contain_only_passed_native_apis(self):
        rows = [self.row('item' + str(index), 'automatic' if index % 2 else 'aggregator') for index in range(25)]
        plugin = self.row('plugin')
        plugin.update(kind='plugin', status='unsupported')
        data = self.build([*rows, plugin])
        depot = self.read('depot.json')['urls']
        self.assertEqual(len(depot), 2)
        multi = next(item for item in data['subscriptions'] if item['kind'] == 'multi')
        self.assertEqual((multi['count'], multi['site_count']), (2, 25))
        self.assertEqual(len(self.read('single-automatic.json')['sites']), 12)
        self.assertEqual(len(self.read('single-aggregator.json')['sites']), 13)
        exported = []
        for entry in depot:
            filename = entry['url'].removeprefix('https://subscriptions.example/')
            exported.extend(self.read(filename)['sites'])
        self.assertEqual({entry['api'] for entry in exported}, {entry['url'] for entry in rows})
        self.assertTrue(all(entry['type'] == 1 for entry in exported))
        self.assertEqual(data['counts']['unsupported'], 1)

    def test_live_signatures_and_headers_survive_without_untested_lines(self):
        live = self.row('CCTV1', kind='live')
        live['url'] += '?sig=b%2Fa&token=one&token=two'
        live['headers'] = {'User-Agent': 'TVBox viewer', 'Referer': 'https://origin.example/'}
        failed = self.row('failed-live', kind='live')
        failed.update(status='failed', reason='media timeout')
        self.build([live, failed])
        text = (self.output / 'live.m3u').read_text(encoding='utf-8')
        self.assertIn(live['url'] + '|', text)
        self.assertIn('User-Agent=TVBox+viewer', text)
        self.assertNotIn(failed['url'], text)
        self.assertEqual(text.count('#EXTINF:'), 1)

    def test_invalid_headers_and_private_addresses_cannot_be_passed(self):
        row = self.row('header', kind='live')
        row['headers'] = {'User-Agent': 'client' + chr(13) + chr(10) + 'Injected: yes'}
        self.assertFalse(fresh_pass(row))
        row = self.row('private')
        row['url'] = 'http://127.0.0.1/media'
        self.assertFalse(fresh_pass(row))

    def test_original_cannot_claim_members_that_are_unverified_or_missing(self):
        row = self.row('good')
        original = {'id': 'original', 'name': 'original', 'kind': 'config', 'accessible': True,
                    'status': 'passed', 'url': 'https://origin.example/box.json',
                    'candidate_ids': ['good', 'missing'], 'total': 2, 'passed': 2,
                    'checked_at': row['checked_at'], 'valid_until': row['valid_until']}
        payload = {'schema_version': 2, 'network': 'cloud-public', 'candidates': [row], 'originals': [original]}
        (self.catalog / 'verified-catalog.json').write_text(json.dumps(payload), encoding='utf-8')
        data = build_subscriptions(self.catalog, self.output, 'https://subscriptions.example/')
        self.assertEqual(data['originals'][0]['status'], 'pending')

    def test_empty_exports_are_visible_as_empty_and_have_no_upstream_fallback(self):
        row = self.row('bad')
        row.update(status='failed', reason='HTTP 403')
        data = self.build([row])
        self.assertEqual(self.read('box.json'), {'sites': []})
        self.assertEqual(self.read('depot.json'), {'urls': []})
        self.assertTrue(all(offer['empty'] for offer in data['subscriptions']))
        self.assertEqual((self.output / 'live.m3u').read_text(encoding='utf-8'), '#EXTM3U' + chr(10))


if __name__ == '__main__':
    unittest.main()
