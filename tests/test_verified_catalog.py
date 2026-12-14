"""Unified playback gates, exact resource identity, and evidence expiry."""
from contextlib import contextmanager
from datetime import timedelta
from collections import Counter, deque
import heapq
import importlib.util
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4

from livevideo.fetcher import Budget, FetchError, FetchResult, Fetcher

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('verified_under_test', ROOT / 'scripts/verified_catalog.py')
verified = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verified)


class VerifiedCatalogTests(unittest.TestCase):
    @contextmanager
    def workspace(self):
        parent = ROOT / '.work/test-temp'
        path = parent / ('verified-' + uuid4().hex)
        path.mkdir(parents=True)
        try:
            yield path
        finally:
            path.resolve().relative_to(parent.resolve())
            shutil.rmtree(path)

    def test_atomic_json_retries_transient_windows_reader_lock(self):
        with self.workspace() as path:
            target = path / 'progress.json'
            target.write_text('{"old":true}', encoding='utf-8')
            replace = verified.os.replace
            calls = []
            def locked_then_replace(source, destination):
                calls.append(True)
                if len(calls) < 3:
                    raise PermissionError('reader holds destination')
                replace(source, destination)
            with patch.object(verified.os, 'replace', side_effect=locked_then_replace), \
                 patch.object(verified.time, 'sleep') as sleep:
                verified.atomic_json(target, {'new': True})
            self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'new': True})
            self.assertEqual(len(calls), 3)
            self.assertEqual(sleep.call_count, 2)
            self.assertFalse(target.with_name(target.name + '.tmp').exists())

    def test_atomic_json_persistent_lock_preserves_previous_file_and_raises(self):
        with self.workspace() as path:
            target = path / 'progress.json'
            original = '{"old":true}'
            target.write_text(original, encoding='utf-8')
            with patch.object(verified.os, 'replace', side_effect=PermissionError('locked')) as replace, \
                 patch.object(verified.time, 'sleep'):
                with self.assertRaises(PermissionError):
                    verified.atomic_json(target, {'new': True})
            self.assertEqual(target.read_text(encoding='utf-8'), original)
            self.assertEqual(replace.call_count, 10)

    def response(self, value, url='https://media.example/index.m3u8'):
        if not isinstance(value, str):
            value = json.dumps(value)
        return FetchResult(url, value.encode(), 200, {}, 1)

    def candidate(self, kind='vod', owner='aggregator'):
        inv = verified.Inventory()
        if kind == 'vod':
            inv.add_site({'key': 'api', 'name': '测试', 'type': 1, 'api': 'https://api.example/api.php/provide/vod/'},
                         [{'owner': owner, 'id': 'origin', 'name': '来源', 'url': 'https://origin.example/'}])
        else:
            inv.add({'kind': 'live', 'name': 'CCTV-1', 'url': 'https://media.example/index.m3u8?b=2&a=x%2Fy',
                     'headers': {'Referer': 'https://origin.example/'}, 'protocol': 'hls'}, [])
        return next(iter(inv.candidates.values()))

    def pass_stages(self, kind='vod', at=None):
        checked = verified.timestamp(at)
        return {stage: {'stage': stage, 'result': 'pass', 'checked_at': checked}
                for stage in (verified.VOD_STAGES if kind == 'vod' else verified.LIVE_STAGES)}

    def test_aggregator_and_automatic_use_same_native_gate(self):
        catalog = {'class': [{'type_id': 1, 'type_name': '电影'}], 'list': [{'vod_id': 1, 'vod_name': '样本电影'}]}
        detail = {'list': [{'vod_id': 1, 'vod_name': '样本电影', 'vod_play_url': '正片$https://media.example/index.m3u8'}]}
        for owner in ('aggregator', 'automatic'):
            with self.subTest(owner=owner):
                with patch.object(verified, 'request', side_effect=[self.response(catalog), self.response(catalog), self.response(detail)]), \
                     patch.object(verified, 'discover_media_dependencies', return_value=(['media.example'], [80, 443])), \
                     patch.object(verified, 'media_probe', return_value=list(self.pass_stages().values())[-2:]):
                    result = verified.probe_candidate(self.candidate(owner=owner), object(), verified.DEFAULT_POLICY, ('probe', 'ffmpeg'), 'cloud-public')
                self.assertEqual(result['status'], 'passed')
                self.assertEqual(set(result['stages']), set(verified.VOD_STAGES))
                self.assertEqual(result['site']['api'], 'https://api.example/api.php/provide/vod')
                self.assertTrue(verified.fresh_pass(result))

    def test_missing_decode_never_passes_even_when_media_passes(self):
        row = self.candidate()
        stages = self.pass_stages()
        del stages['decode']
        result = verified._finish(row, stages)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['failed_stage'], 'decode')
        self.assertFalse(verified.fresh_pass(result))

    def test_exact_live_signatures_headers_and_aliases_are_preserved(self):
        inv = verified.Inventory()
        first = self.candidate('live')
        origin = [{'owner': 'aggregator', 'id': 'a', 'name': 'A', 'url': 'https://origin.example/a.m3u'}]
        inv.add(first, origin)
        inv.add({**first, 'name': '中央一套', 'headers': {'referer': 'https://origin.example/'}},
                [{'owner': 'automatic', 'id': 'b', 'name': 'B', 'url': 'https://origin.example/b.m3u'}])
        self.assertEqual(len(inv.candidates), 1)
        row = next(iter(inv.candidates.values()))
        self.assertEqual(row['url'], first['url'])
        self.assertEqual(len(row['aliases']), 2)
        self.assertEqual({r['owner'] for r in row['origins']}, {'aggregator', 'automatic'})
        inv.add({**first, 'url': first['url'].replace('b=2&a=', 'a=x&b=')}, origin)
        inv.add({**first, 'headers': {'Referer': 'https://another.example/'}}, origin)
        self.assertEqual(len(inv.candidates), 3)

    def test_hls_dependencies_follow_only_the_lowest_bandwidth_variant(self):
        address = 'https://entry.example/master.m3u8?token=a%2Fb&order=2'
        selected = 'https://low.example:8443/play?token=x%2Fy&order=1'
        master = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,URI="https://unused-audio.example/list.m3u8"\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=900000\nhttps://broken.example/high.m3u8\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=100000\n' + selected + '\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=100000\nhttps://unused-tie.example/tie.m3u8\n')
        media = ('#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://key.example:9443/key?signature=a%2Fb"\n'
                 '#EXT-X-MAP:URI="https://init.example:8080/init.mp4"\n'
                 '#EXTINF:2,\nhttps://segment.example:9000/first.ts\n'
                 '#EXT-X-KEY:METHOD=AES-128,URI="https://later-key.example/key"\n'
                 '#EXTINF:2,\nhttps://later-segment.example/later.ts\n')
        pages = {address: self.response(master, 'https://redirect.example:7443/master.m3u8'),
                 selected: self.response(media, 'https://cdn.example:6443/channel.m3u8')}
        headers = {'Referer': 'https://origin.example/'}
        with patch.object(verified, 'request', side_effect=lambda _f, url, **_k: pages[url]) as fetch:
            hosts, ports = verified.discover_media_dependencies(object(), address, headers)
        self.assertEqual([call.args[1] for call in fetch.call_args_list], [address, selected])
        self.assertTrue(all(call.kwargs['headers'] == headers for call in fetch.call_args_list))
        self.assertEqual(set(hosts), {'entry.example', 'redirect.example', 'low.example', 'cdn.example',
                                     'key.example', 'init.example', 'segment.example'})
        self.assertEqual(set(ports), {80, 443, 8443, 7443, 6443, 9443, 8080, 9000})

    def test_hls_dependencies_are_passed_to_the_actual_media_gate(self):
        row = self.candidate('live')
        master = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100\nhttps://variant.example/low.m3u8\n'
        media = ('#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://key.example/key"\n'
                 '#EXT-X-MAP:URI="https://init.example/init.mp4"\n'
                 '#EXTINF:2,\nhttps://segment.example/first.ts\n')
        pages = {row['url']: self.response(master, 'https://redirect.example/master.m3u8'),
                 'https://variant.example/low.m3u8': self.response(media, 'https://cdn.example/low.m3u8')}
        with patch.object(verified, 'request', side_effect=lambda _f, url, **_k: pages[url]), \
             patch.object(verified, 'reachability', return_value=self.pass_stages('live')['reachability']), \
             patch.object(verified, 'media_probe', return_value=list(self.pass_stages('live').values())[-2:]) as media_gate:
            result = verified.probe_candidate(row, object(), verified.DEFAULT_POLICY, ('probe', 'ffmpeg'), 'local-public')
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(set(media_gate.call_args.args[2]), {'media.example', 'redirect.example', 'variant.example',
                                                          'cdn.example', 'key.example', 'init.example', 'segment.example'})
        self.assertEqual(media_gate.call_args.args[1]['url'], row['url'])
        self.assertEqual(media_gate.call_args.args[1]['headers'], row['headers'])

    def test_hls_dependencies_still_reject_selected_branch_errors_and_loops(self):
        address = 'https://entry.example/master.m3u8'
        master = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100\nhttps://selected.example/low.m3u8\n'
        with patch.object(verified, 'request', side_effect=[self.response(master, address), FetchError('fetch_timeout')]):
            with self.assertRaises(FetchError) as caught:
                verified.discover_media_dependencies(object(), address)
        self.assertEqual(caught.exception.code, 'fetch_timeout')
        for text in ('#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=bad\nlow.m3u8\n',
                     '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100\nmaster.m3u8\n'):
            with self.subTest(text=text), patch.object(verified, 'request', return_value=self.response(text, address)) as fetch:
                with self.assertRaisesRegex(ValueError, 'invalid_playlist'):
                    verified.discover_media_dependencies(object(), address)
                self.assertLessEqual(fetch.call_count, 5)

    def test_hls_dependency_rate_limit_preserves_retry_after_evidence(self):
        for delay in (5, 7200):
            with self.subTest(delay=delay), \
                 patch.object(verified, 'reachability', return_value=self.pass_stages('live')['reachability']), \
                 patch.object(verified, 'request', side_effect=FetchError('rate_limited', status=429, retry_after=delay)), \
                 patch.object(verified, 'media_probe') as media_gate:
                result = verified.probe_candidate(self.candidate('live'), object(), verified.DEFAULT_POLICY,
                                                  ('probe', 'ffmpeg'), 'local-public')
            self.assertEqual(result['error_code'], 'rate_limited')
            self.assertEqual(result['failed_stage'], 'media')
            self.assertEqual(result['http_status'], 429)
            self.assertEqual(result['stages']['media']['evidence']['retry_after_seconds'], delay)
            media_gate.assert_not_called()

    def test_plugin_dependency_signature_ignores_display_name_and_key(self):
        inv = verified.Inventory()
        site = {'key': 'one', 'name': '一', 'type': 3, 'api': 'csp_Test', 'ext': 'https://rules.example/a.json'}
        inv.add_site(site, [], context='https://rules.example/runtime.jar')
        inv.add_site({**site, 'key': 'two', 'name': '二'}, [], context='https://rules.example/runtime.jar')
        self.assertEqual(len(inv.candidates), 1)
        row = next(iter(inv.candidates.values()))
        self.assertEqual(row['status'], 'unsupported')
        inv.add_site({**site, 'ext': 'https://rules.example/b.json'}, [], context='https://rules.example/runtime.jar')
        self.assertEqual(len(inv.candidates), 2)
        self.assertNotIn('ext', row['site'])
        self.assertNotIn('dependency_context', row)
        self.assertEqual(len(row['dependency_signature']), 64)

    def test_large_single_channel_inventory_scales_with_lines(self):
        count = 5000
        normalized = {'channels': [{'channel_id': 'c', 'name': '频道', 'group': '测试',
                                   'line_ids': ['line' + str(i) for i in range(count)],
                                   'aliases': ['large-unused-alias'] * count}],
                      'lines': [{'channel_id': 'c', 'url': 'https://media.example/' + str(i)}
                                for i in range(count)]}
        inv = verified.Inventory()
        inv.add_live(normalized, [])
        self.assertEqual(len(inv.candidates), count)
        self.assertTrue(all(set(r['channel']) == {'channel_id', 'name', 'group'}
                            for r in inv.candidates.values()))
        with self.workspace() as path:
            target = path / 'catalog.json'
            # The serializer must not allocate a complete JSON string.
            with patch.object(verified.json, 'dumps', side_effect=AssertionError('full JSON allocation')):
                verified.atomic_json(target, {'candidates': list(inv.candidates.values())})
            self.assertLess(target.stat().st_size, count * 1000)
            self.assertEqual(len(json.loads(target.read_bytes())['candidates']), count)
            self.assertFalse(target.with_name(target.name + '.tmp').exists())

    def test_previous_pass_expires_and_never_crosses_network(self):
        row = self.candidate()
        passed = verified._finish(row, self.pass_stages())
        previous = {'schema_version': 2, 'network': 'cloud-public', 'candidates': [passed]}
        current = self.candidate()
        verified.apply_previous([current], previous, 'cloud-public')
        self.assertEqual(current['status'], 'passed')
        self.assertTrue(current['evidence_reused'])
        current = self.candidate()
        verified.apply_previous([current], previous, 'home-v4')
        self.assertEqual(current['status'], 'pending')
        passed['valid_until'] = verified.timestamp(verified.utcnow() - timedelta(seconds=1))
        current = self.candidate()
        verified.apply_previous([current], previous, 'cloud-public')
        self.assertEqual(current['status'], 'pending')
        self.assertEqual(current['error_code'], 'stale_evidence')

    def test_previous_failure_keeps_actual_reason_and_attempt_time(self):
        failed = verified._finish(self.candidate(), {'config': {'result': 'fail'}}, error='dns_failed', failed_stage='config')
        current = self.candidate()
        verified.apply_previous([current], {'schema_version': 2, 'network': 'cloud-public', 'candidates': [failed]}, 'cloud-public')
        self.assertEqual(current['status'], 'failed')
        self.assertEqual(current['error_code'], 'dns_failed')
        self.assertEqual(current['reason'], failed['reason'])
        self.assertEqual(current['last_attempt_at'], failed['last_attempt_at'])
        self.assertEqual(failed['consecutive_failure_count'], 1)
        retry = self.candidate()
        verified.apply_previous([retry], {'schema_version': 2, 'network': 'cloud-public', 'candidates': [failed]}, 'cloud-public')
        failed_again = verified._finish(retry, {'config': {'result': 'fail'}}, error='dns_failed', failed_stage='config')
        self.assertEqual(failed_again['consecutive_failure_count'], 2)
        recovered = verified._finish(failed_again, self.pass_stages())
        self.assertEqual(recovered['consecutive_failure_count'], 0)

    def test_renewals_are_reserved_among_large_never_tested_queue(self):
        rows = []
        for index in range(20):
            row = {**self.candidate('live'), 'id': 'new' + str(index), 'identity': str(index)}
            rows.append(row)
        old = verified.utcnow() - timedelta(hours=22)
        for index in range(3):
            row = {**self.candidate('live'), 'id': 'renew' + str(index)}
            rows.append(verified._finish(row, self.pass_stages('live', old)))
        fresh = verified._finish({**self.candidate('live'), 'id': 'fresh'}, self.pass_stages('live'))
        rows.append(fresh)
        _, selected = verified.select_probe_candidates(rows, 9)
        self.assertEqual(len(selected), 9)
        self.assertEqual(sum(r['id'].startswith('renew') for r in selected), 3)
        self.assertNotIn('fresh', [r['id'] for r in selected])

    def test_omitting_live_limit_selects_every_due_live_candidate(self):
        rows = [{**self.candidate('live'), 'id': 'live' + str(index), 'identity': str(index)}
                for index in range(1005)]
        vod = {**self.candidate(), 'id': 'vod', 'identity': 'vod'}
        rows.append(vod)
        selected_vod, selected_live = verified.select_probe_candidates(rows)
        self.assertEqual(len(selected_live), 1005)
        self.assertEqual(len(selected_vod), 1)

    def test_repeated_failures_only_lists_more_than_three_failed_attempts(self):
        with self.workspace() as path:
            candidates = []
            for index, count in enumerate((3, 4)):
                failed = {**self.candidate('live'), 'id': 'live' + str(index), 'status': 'failed',
                          'consecutive_failure_count': count, 'url': 'https://media.example/' + str(index)}
                candidates.append(failed)
            pending = {**candidates[1], 'id': 'pending', 'status': 'pending'}
            candidates.append(pending)
            rows = verified.write_repeated_failures(path, candidates)
            self.assertEqual([row['id'] for row in rows], ['live1'])
            saved = json.loads((path / 'repeated-failures.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['count'], 1)
            report = (path / 'repeated-failures.md').read_text(encoding='utf-8')
            self.assertIn('本轮共 1 项待确认', report)
            self.assertIn('https://media.example/1', report)

    def test_duplicate_container_url_uses_one_download(self):
        with self.workspace() as path:
            inv = verified.Inventory()
            cfg = {'sites': [{'key': 'n', 'type': 1, 'api': 'https://api.example/api.php/provide/vod'}]}
            with patch.object(verified, 'request', return_value=self.response(cfg)) as fetch:
                for oid in ('aggregator', 'automatic'):
                    verified.expand_container(inv, {'id': oid, 'owner': oid, 'kind_group': 'config',
                                                    'urls': ['https://origin.example/box.json']}, path, object())
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(len(inv.originals), 2)
            self.assertEqual(len(inv.candidates), 1)

    def test_excess_nested_children_are_explicitly_pending(self):
        with self.workspace() as path:
            inv = verified.Inventory()
            cfg = {'urls': [{'name': '配置' + str(i), 'url': 'https://origin.example/' + str(i)} for i in range(27)]}
            leaf = {'sites': [{'key': 'a', 'type': 1, 'api': 'https://api.example/'}]}
            with patch.object(verified, 'request', side_effect=lambda _f, url, **_k: self.response(cfg if url.endswith('root') else leaf)) as fetch:
                verified.expand_container(inv, {'id': 'root', 'owner': 'automatic', 'kind_group': 'config',
                                                'urls': ['https://origin.example/root']}, path, object())
            self.assertEqual(fetch.call_count, 25)
            deferred = [r for r in inv.originals.values() if r.get('error_code') == 'container_limit']
            self.assertEqual(len(deferred), 3)
            self.assertTrue(all(r['status'] == 'pending' for r in deferred))

    def test_nested_children_rotate_using_previous_actual_attempts(self):
        children = [{'url': 'https://origin.example/' + str(i)} for i in range(27)]
        first = verified.select_child_indices(children, 'https://origin.example/root', {})
        self.assertEqual(first, set(range(24)))
        previous = {children[i]['url']: {'checked_at': verified.timestamp(), 'last_attempt_at': verified.timestamp()}
                    for i in first}
        second = verified.select_child_indices(children, 'https://origin.example/root', previous)
        self.assertTrue({24, 25, 26}.issubset(second))
        self.assertEqual(len(second), 24)

    def test_ttl_starts_with_earliest_stage(self):
        old = verified.utcnow() - timedelta(minutes=3)
        stages = self.pass_stages()
        stages['config']['checked_at'] = verified.timestamp(old)
        row = verified._finish(self.candidate(), stages)
        self.assertEqual(row['checked_at'], stages['config']['checked_at'])
        self.assertEqual(verified.instant(row['valid_until']), verified.instant(row['checked_at']) + timedelta(days=1))

    def test_budget_skip_is_pending_and_not_bad_source(self):
        with patch.object(verified, 'request', side_effect=FetchError('skipped_budget')):
            row = verified.probe_candidate(self.candidate(), object(), verified.DEFAULT_POLICY, (None, None), 'cloud-public')
        self.assertEqual(row['status'], 'pending')
        self.assertEqual(row['error_code'], 'skipped_budget')
        self.assertIsNone(row['valid_until'])

    def test_http_status_is_kept_in_failure_reason(self):
        with patch.object(verified, 'request', side_effect=FetchError('http_error', status=403)):
            row = verified.probe_candidate(self.candidate(), object(), verified.DEFAULT_POLICY, (None, None), 'cloud-public')
        self.assertEqual(row['http_status'], 403)
        self.assertEqual(row['stages']['config']['http_status'], 403)
        self.assertIn('HTTP 403', row['reason'])

    def test_container_never_passes_when_only_its_structure_parses(self):
        with self.workspace() as path:
            cfg = {'sites': [{'key': 'native', 'name': '原生', 'type': 1, 'api': 'https://api.example/api.php/provide/vod'},
                             {'key': 'plugin', 'name': '插件', 'type': 3, 'api': 'csp_Rules'}]}
            row = {'id': 'container', 'name': '完整配置', 'owner': 'aggregator', 'kind_group': 'config', 'urls': ['https://origin.example/box.json']}
            inv = verified.Inventory()
            with patch.object(verified, 'request', return_value=self.response(cfg, row['urls'][0])):
                verified.expand_container(inv, row, path, object())
            native = next(r for r in inv.candidates.values() if r['kind'] == 'vod')
            inv.candidates[native['id']] = verified._finish(native, self.pass_stages())
            verified.summarize_originals(inv)
            original = inv.originals['container']
            self.assertTrue(original['accessible'])
            self.assertEqual(original['status'], 'unsupported')
            self.assertEqual(original['passed'], 1)
            self.assertEqual(original['unsupported'], 1)

    def test_failed_nested_live_blocks_original_full_config_advertisement(self):
        with self.workspace() as path:
            cfg = {'sites': [{'key': 'native', 'type': 1, 'api': 'https://api.example/api.php/provide/vod'}],
                   'lives': [{'url': 'https://origin.example/live.m3u'}]}
            inv = verified.Inventory()
            with patch.object(verified, 'request', side_effect=[self.response(cfg), FetchError('connection_failed')]):
                verified.expand_container(inv, {'id': 'c', 'name': '配置', 'owner': 'automatic', 'kind_group': 'config',
                                                'urls': ['https://origin.example/box.json']}, path, object())
            native = next(iter(inv.candidates.values()))
            inv.candidates[native['id']] = verified._finish(native, self.pass_stages())
            verified.summarize_originals(inv)
            self.assertNotEqual(inv.originals['c']['status'], 'passed')
            self.assertIn('子配置', inv.originals['c']['reason'])

    def test_original_single_member_pass_retains_valid_until(self):
        inv = verified.Inventory()
        inv.originals['c'] = {'candidate_ids': [], 'parse_issues': [], 'accessible': True, 'checked_at': verified.timestamp()}
        cid = inv.add_site({'key': 'api', 'type': 1, 'api': 'https://api.example/'}, [], 'c')
        inv.candidates[cid] = verified._finish(inv.candidates[cid], self.pass_stages())
        verified.summarize_originals(inv)
        self.assertEqual(inv.originals['c']['status'], 'passed')
        self.assertEqual(inv.originals['c']['valid_until'], inv.candidates[cid]['valid_until'])

    def test_unexecuted_original_dependencies_block_original_pass(self):
        with self.workspace() as path:
            inv = verified.Inventory()
            cfg = {'spider': 'https://rules.example/runtime.jar',
                   'sites': [{'key': 'n', 'type': 1, 'api': 'https://api.example/'}]}
            with patch.object(verified, 'request', return_value=self.response(cfg)):
                verified.expand_container(inv, {'id': 'c', 'kind_group': 'config',
                                                'urls': ['https://origin.example/box.json']}, path, object())
            cid = next(iter(inv.candidates))
            inv.candidates[cid] = verified._finish(inv.candidates[cid], self.pass_stages())
            verified.summarize_originals(inv)
            self.assertEqual(inv.originals['c']['status'], 'unsupported')
            self.assertIn('spider', inv.originals['c']['reason'])

    def test_original_body_expiry_blocks_fresh_member_pass(self):
        inv = verified.Inventory()
        inv.originals['c'] = {'candidate_ids': [], 'parse_issues': [], 'accessible': True,
                              'checked_at': verified.timestamp(verified.utcnow() - timedelta(days=2))}
        cid = inv.add_site({'key': 'api', 'type': 1, 'api': 'https://api.example/'}, [], 'c')
        inv.candidates[cid] = verified._finish(inv.candidates[cid], self.pass_stages())
        verified.summarize_originals(inv)
        self.assertEqual(inv.originals['c']['status'], 'pending')
        self.assertIn('访问证据已过期', inv.originals['c']['reason'])

    def test_invalid_or_tampered_snapshot_is_not_trusted(self):
        with self.workspace() as path:
            target = path / 'config.json'
            target.write_text('{"sites":[]}', encoding='utf-8')
            for expected in (None, 'wrong'):
                with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, 'snapshot_sha256_mismatch'):
                    verified._snapshot(path, {'snapshot': 'config.json', 'validation': {'sha256': expected}})

    def test_run_output_is_valid_json_and_unattempted_live_stays_pending(self):
        with self.workspace() as path:
            inv = verified.Inventory()
            for index in range(2):
                inv.add({'kind': 'live', 'name': '频道' + str(index), 'url': 'https://media.example/' + str(index), 'headers': {}}, [])
            (path / 'source-catalog.json').write_text('{"sources":[]}', encoding='utf-8')
            def probe(row, *args):
                return verified._finish(row, self.pass_stages('live'))
            with patch.object(verified, 'extract_candidates', return_value=inv), \
                 patch.object(verified, 'probe_candidate', side_effect=probe):
                result = verified.run_verification(path, path / 'output', max_live=1, workers=1)
            self.assertEqual(result['summary']['passed'], 1)
            self.assertEqual(result['summary']['pending'], 1)
            saved = json.loads((path / 'output/verified-catalog.json').read_bytes())
            self.assertEqual(saved['schema_version'], 2)

    def test_interrupted_journal_resumes_completed_probes_automatically(self):
        with self.workspace() as path:
            output = path / 'output'
            output.mkdir()
            row = self.candidate('live')
            passed = verified._finish(row, self.pass_stages('live'))
            journal = output / 'verification-results.jsonl'
            journal.write_text(json.dumps({'schema_version': 2, 'network': 'cloud-public', 'candidate': passed}) +
                               '\n{"candidate":', encoding='utf-8')
            inv = verified.Inventory()
            inv.add(row, [])
            with patch.object(verified, 'extract_candidates', return_value=inv), \
                 patch.object(verified, 'probe_candidate') as probe:
                result = verified.run_verification(path, output, max_live=1, workers=1)
            probe.assert_not_called()
            self.assertEqual(result['summary']['passed'], 1)
            self.assertTrue(result['candidates'][0]['evidence_reused'])
            self.assertEqual(journal.read_text(encoding='utf-8'), '')
            checkpoint = json.loads((output / 'verification-checkpoint.json').read_bytes())
            self.assertEqual(checkpoint['candidates'][0]['id'], passed['id'])

    def test_checkpoint_survives_probe_crash_and_is_saved_every_25_results(self):
        with self.workspace() as path:
            inv = verified.Inventory()
            for index in range(27):
                inv.add({'kind': 'live', 'name': '频道' + str(index),
                         'url': 'https://media.example/' + str(index), 'headers': {}}, [])
            calls = []
            def probe(row, *args):
                calls.append(row['id'])
                if len(calls) == 27:
                    raise RuntimeError('simulated interrupted process')
                return verified._finish(row, self.pass_stages('live'))
            with patch.object(verified, 'extract_candidates', return_value=inv), \
                 patch.object(verified, 'probe_candidate', side_effect=probe):
                with self.assertRaisesRegex(RuntimeError, 'interrupted process'):
                    verified.run_verification(path, path / 'output', max_live=27, workers=1, checkpoint_every=25)
            checkpoint = json.loads((path / 'output/verification-checkpoint.json').read_bytes())
            self.assertEqual(checkpoint['attempted_this_run'], 25)
            recovered = verified.recover_previous(path / 'output', None, 'cloud-public')
            self.assertEqual(len(recovered['candidates']), 26)
            self.assertTrue(all(verified.fresh_pass(r) for r in recovered['candidates']))

    def test_frozen_inventory_and_batch_resume_do_not_reprobe_completed_failures(self):
        with self.workspace() as path:
            row = self.candidate('live')
            frozen = path / 'frozen.json'
            frozen.write_text(json.dumps({'schema_version': 2, 'network': 'cloud-public',
                                          'candidates': [row], 'originals': []}), encoding='utf-8')
            output = path / 'output'
            def probe(candidate, *args):
                return verified._finish(candidate, {'config': {'result': 'fail'}}, error='dns_failed', failed_stage='config')
            with patch.object(verified, 'extract_candidates') as extract, \
                 patch.object(verified, 'probe_candidate', side_effect=probe) as mock_probe:
                first = verified.run_verification(path, output, inventory_file=frozen, batch_id='batch-1')
                second = verified.run_verification(path, output, inventory_file=frozen, batch_id='batch-1')
            extract.assert_not_called()
            self.assertEqual(mock_probe.call_count, 1)
            self.assertEqual(first['summary']['attempted_this_run'], 1)
            self.assertEqual(second['summary']['attempted_this_run'], 0)
            self.assertEqual(second['candidates'][0]['consecutive_failure_count'], 1)
            progress = json.loads((output / 'verification-progress.json').read_text(encoding='utf-8'))
            self.assertEqual(progress['state'], 'completed')
            self.assertEqual(progress['remaining_this_process'], 0)
            self.assertEqual(progress['scheduler'], 'largest_host_backlog')

    def test_older_previous_cannot_overwrite_frozen_batch_evidence(self):
        current = verified._finish(self.candidate('live'), self.pass_stages('live'))
        current['last_batch_id'] = 'new-batch'
        older = {**current, 'status': 'failed', 'last_batch_id': None,
                 'last_attempt_at': verified.timestamp(verified.utcnow() - timedelta(hours=1)),
                 'consecutive_failure_count': 2}
        verified.apply_previous([current], {'schema_version': 2, 'network': 'cloud-public',
                                            'candidates': [older]}, 'cloud-public')
        self.assertEqual(current['status'], 'passed')
        self.assertEqual(current['last_batch_id'], 'new-batch')


class HostSchedulerTests(unittest.TestCase):
    @staticmethod
    def rows(host, count):
        return [{'id': f'{host}-{index}', 'url': f'https://{host}.example/{index}'}
                for index in range(count)]

    def test_largest_backlog_starts_before_earlier_small_hosts(self):
        small = self.rows('small', 1)
        large = self.rows('large', 6)
        scheduler = verified.HostScheduler(small + large)
        self.assertEqual(scheduler.take(), large[0])
        self.assertEqual(scheduler.take(), large[1])
        self.assertEqual(scheduler.take(), small[0])
        self.assertIsNone(scheduler.take())

    def test_completion_releases_one_host_slot_and_preserves_queue_order(self):
        rows = self.rows('one', 4)
        scheduler = verified.HostScheduler(rows)
        first, second = scheduler.take(), scheduler.take()
        self.assertIsNone(scheduler.take())
        scheduler.complete(second)
        self.assertEqual(scheduler.take(), rows[2])
        self.assertIsNone(scheduler.take())
        scheduler.complete(first)
        self.assertEqual(scheduler.take(), rows[3])
        self.assertIsNone(scheduler.take())

    def test_repeated_releases_keep_one_ready_entry_and_cover_every_row_once(self):
        rows = self.rows('large', 31) + self.rows('medium', 8)
        rows += [row for index in range(12) for row in self.rows('small' + str(index), 1)]
        scheduler = verified.HostScheduler(rows)
        running, observed = [], []
        per_host_active, per_host_order = Counter(), {}
        while True:
            while len(running) < 7:
                row = scheduler.take()
                if row is None:
                    break
                host = verified.probe_host(row)
                per_host_active[host] += 1
                self.assertLessEqual(per_host_active[host], 2)
                per_host_order.setdefault(host, []).append(row['id'])
                running.append(row)
                observed.append(row['id'])
            if not running:
                break
            # Complete several probes before another take; releasing a host
            # already in the heap must not introduce duplicate ready entries.
            completed, running = running[:3], running[3:]
            for row in reversed(completed):
                scheduler.complete(row)
                per_host_active[verified.probe_host(row)] -= 1
        self.assertCountEqual(observed, [row['id'] for row in rows])
        self.assertEqual(len(observed), len(set(observed)))
        for host, order in per_host_order.items():
            self.assertEqual(order, [row['id'] for row in rows if verified.probe_host(row) == host])
        self.assertFalse(any(per_host_active.values()))
        self.assertIsNone(scheduler.take())

    def test_invalid_host_falls_back_to_candidate_identity(self):
        rows = [{'id': 'malformed-1', 'url': 'https://[broken'},
                {'id': 'malformed-2', 'url': 12}]
        scheduler = verified.HostScheduler(rows)
        self.assertEqual(verified.probe_host(rows[0]), 'malformed-1')
        self.assertEqual(verified.probe_host(rows[1]), 'malformed-2')
        self.assertEqual([scheduler.take(), scheduler.take()], rows)
        self.assertIsNone(scheduler.take())

    def test_largest_backlog_reduces_tail_in_deterministic_host_workload(self):
        # One large host comes after 40 small hosts in discovery order. Each
        # simulated probe costs one time unit; no real sleeps or network calls.
        rows = [row for index in range(40) for row in self.rows('small' + str(index), 3)]
        rows += self.rows('large', 160)
        def makespan(scheduler):
            now, sequence, running = 0, 0, []
            while True:
                while len(running) < 8:
                    row = scheduler.take()
                    if row is None:
                        break
                    sequence += 1
                    heapq.heappush(running, (now + 1, sequence, row))
                if not running:
                    return now
                now = running[0][0]
                while running and running[0][0] == now:
                    _, _, row = heapq.heappop(running)
                    scheduler.complete(row)
        class RoundRobin:
            def __init__(self):
                self.queues, self.active = {}, Counter()
                for row in rows:
                    self.queues.setdefault(verified.probe_host(row), deque()).append(row)
                self.ready = deque(self.queues)
            def take(self):
                for _ in range(len(self.ready)):
                    host = self.ready.popleft()
                    if not self.queues[host]:
                        continue
                    self.ready.append(host)
                    if self.active[host] >= 2:
                        continue
                    self.active[host] += 1
                    return self.queues[host].popleft()
                return None
            def complete(self, row):
                self.active[verified.probe_host(row)] -= 1
        self.assertEqual(makespan(verified.HostScheduler(rows)), 80)
        self.assertGreater(makespan(RoundRobin()), 80)


if __name__ == '__main__':
    unittest.main()
