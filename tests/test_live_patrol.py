from datetime import timedelta
from unittest.mock import patch
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import live_patrol as lp
from patrol_configs import merge


class PatrolTests(unittest.TestCase):
    def test_independent_recovery_and_removal(self):
        now, state = 100000, {}
        for result, expected in [(1,False),(-1,False),(1,False),(1,True),(-1,True),
                                 (0,True),(-1,True),(1,True),(-1,True),(-1,True),
                                 (-1,False),(1,False),(1,True)]:
            state = lp.transition(state, result, now)
            self.assertEqual(bool(state.get('active')), expected)
            for delta in (-2000, 0, 1799):
                self.assertEqual(lp.transition(state, 1, now + delta), state)
            now += 1800

    def test_old_or_cross_network_pass_not_counted_twice(self):
        first = lp.transition({}, 1, 100000)
        self.assertFalse(lp.transition(first, 1, 190000).get('active'))
        self.assertFalse(lp.transition(first, 1, 102000, 'local-public').get('active'))

    def test_migration_requires_recent_pair_and_exact_match(self):
        seed = dict(network='local-public-retry', pairs={'a':[99000,100000], 'b':[98000,100000],
                                                      'c':[100,2000], 'd':[98000,100000]})
        self.assertEqual(set(lp.migrate(seed, {'a','b','c'}, 100000)), {'b'})
        row = dict(url='https://example.org/a?b=2',headers={'Referer':'foo'})
        self.assertNotEqual(lp.identity(row),lp.identity(dict(row,headers={})))
        self.assertEqual(lp.identity(row),lp.identity(dict(row,headers={'referer':'foo'})))

    def test_unknown_and_rate_limit_do_not_count(self):
        row = dict(status='failed', failed_stage='media',error_code='http_error',stages={'media':{'result':'fail'}})
        self.assertEqual(lp.verdict(row), -1)
        for change in [dict(http_status=429),dict(error_code='rate_limited'),dict(status='unsupported'),
                       dict(error_code='partial_media'),dict(stages={}),dict(status='passed')]:
            self.assertEqual(lp.verdict(dict(row,**change)),0)

    def test_control_outage_or_mass_failure_quarantined(self):
        states, results = {}, []
        for index in range(20):
            row = dict(url='https://example.org/'+str(index), headers={}, status='failed',failed_stage='media',
                       error_code='decode_failed',stages={'media':{'result':'fail'}}, checked_at=lp.vc.timestamp())
            key=lp.identity(row)
            states[key] = dict(active=True,streak=-2,network=lp.NETWORK,last=100000)
            results.append(dict(row, identity=key,id='verified_'+key[:24]))
        with self.assertRaisesRegex(ValueError,'network controls'):
            lp.guarded_update(states, results, False)
        with self.assertRaisesRegex(ValueError,'abnormal loss'):
            lp.guarded_update(states, results, True)
        self.assertTrue(all(s['active'] for s in states.values()))

    def test_complete_decode_required(self):
        now = lp.vc.utcnow()-timedelta(seconds=1)
        row = dict(status='passed',kind='live',checked_at=lp.vc.timestamp(now),
                   valid_until=lp.vc.timestamp(now+timedelta(hours=24)),
                   stages={s:dict(result='pass',checked_at=lp.vc.timestamp(now)) for s in lp.vc.LIVE_STAGES})
        self.assertEqual(lp.verdict(row),1)
        del row['stages']['decode']
        self.assertEqual(lp.verdict(row),0)

    def test_schedule_and_backups(self):
        candidates={str(i):dict(url='https://example.org/'+str(i),name='央视',group='央视') for i in range(20)}
        states={str(i):dict(active=True,last=10000,success=10000) for i in range(14)}
        rows=lp.schedule(candidates,states,15000,limit=6)
        self.assertEqual(len(rows),6)
        self.assertTrue(any(r['identity'] not in states for r in rows))
        self.assertEqual(len(lp.published(candidates,states)),3)

    def test_merge_preserves_native_and_plugin_dependencies(self):
        site = dict(key='x',name='A',type=1,api='https://a.example/api')
        box = dict(sites=[site],spider='base')
        configs=[({'name':'X'},dict(sites=[site,dict(site,api='https://b.example/api'),
                   dict(site,type=3,api='csp_news')],spider='other'))]
        standard=merge(box,configs)
        full=merge(standard,configs,plugins=True)
        self.assertEqual(len(standard['sites']),2)
        self.assertEqual(len({s['key'] for s in full['sites']}),3)
        self.assertEqual(full['sites'][-1]['jar'],'other')
        self.assertEqual(full['spider'],'base')

    def test_only_fresh_unseen_cloud_examples_seed_one_success(self):
        candidates = dict(a={}, b={}, c={}, d={})
        original = {'d': {'streak': -2}}
        samples = dict(cloud_samples=dict(a=99000,b=10000,c=100001,d=99000,e=99000))
        with patch.object(lp.time, 'time', return_value=100000), patch.object(lp.json, 'loads', return_value=samples):
            with patch.object(lp, 'schedule', return_value=[]):
                states, _ = lp.patrol(candidates, original)
        self.assertEqual(set(states), {'a','d'})
        self.assertEqual(states['d'], original['d'])
        self.assertEqual(states['a']['streak'],1)
        self.assertFalse(states['a'].get('active'))
        self.assertNotIn('a',original)
