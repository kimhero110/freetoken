"""同一个结论不该被重复归档二十七次。

查重原本按来源哈希。这些来源是营销首页，内容天天变、哈希跟着变，而提取结论
可以十五天不动——于是 chutes-ai 攒了 10 条、deepinfra 攒了 13 条待审候选，
每一条都在说同一句「免费额度没了」，没有一条被人看过。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import extract

ENTRY = {'name': 'Demo', 'source_urls': ['https://example.com'],
         'free_quota': {'amount': 1}, 'intro': 'old'}
PROPOSED = {'free_quota': {'amount': None, 'unit': None, 'type': None, 'conditions': []},
            'intro': '无免费额度'}


class DedupeTests(unittest.TestCase):
    def run_extract(self, directory, pending_age_days, page='第二版页面'):
        root = Path(directory)
        platforms, candidates = root/'platforms', root/'candidates'
        platforms.mkdir(); candidates.mkdir()
        (platforms/'demo.yaml').write_text(yaml.safe_dump(ENTRY))

        first = extract.hashlib.sha256('第一版页面'.encode()).hexdigest()
        waiting = extract.build_update_candidate(ENTRY, 'demo', 'https://example.com', first, '', PROPOSED, {})
        waiting['captured_at'] = (datetime.now(timezone.utc)-timedelta(days=pending_age_days)).isoformat()
        held = candidates/('update-demo-%s.yaml' % first[:12])
        held.write_text(yaml.safe_dump(waiting))

        second = extract.hashlib.sha256(page.encode()).hexdigest()
        (root/'changed.json').write_text(json.dumps(
            [{'platform': 'demo', 'url': 'https://example.com', 'hash': second, 'text': page}]))

        import contextlib, io as _io
        printed = _io.StringIO()
        with patch.object(extract, 'PLATFORMS_DIR', platforms), \
             patch.object(extract, 'CANDIDATES_DIR', candidates), \
             patch.object(sys, 'argv', ['extract', '--input-dir', directory]), \
             patch.dict(os.environ, {'CHECK_PAID_ENABLED': 'true', 'CHECK_MAX_CALLS': '4',
                                     'CHECK_MAX_OUTPUT_TOKENS': '1024'}), \
             patch('scripts.check_state.GitState'), \
             patch.object(extract, 'resolve_providers', return_value={}), \
             patch.object(extract, 'OpenAI') as api, \
             patch.object(extract, 'execute_llm_call') as paid, \
             contextlib.redirect_stdout(printed):
            code = extract.main()
        summary = json.loads([l for l in printed.getvalue().splitlines() if l.startswith('{')][-1])
        return code, held, sorted(p.stem for p in candidates.glob('*.yaml')), api, paid, summary

    def test_a_changed_page_does_not_file_a_second_proposal(self):
        with tempfile.TemporaryDirectory() as directory:
            code, held, names, api, paid, _ = self.run_extract(directory, pending_age_days=3)
        self.assertEqual(code, 0)
        self.assertEqual(names, [held.stem])
        # 而且一次模型调用都没发生：人没审之前，再提一次也提不出新东西。
        api.assert_not_called()
        paid.assert_not_called()

    def test_the_run_says_which_proposal_is_holding_the_queue(self):
        from scripts.check_state import digest
        with tempfile.TemporaryDirectory() as directory:
            _, held, _, _, _, summary = self.run_extract(directory, pending_age_days=3)
        observed = summary['sources'][0]
        self.assertEqual(observed['source'], digest(['demo', 'https://example.com']))
        self.assertEqual(observed['status'], 'pending_review')
        self.assertEqual(observed['superseded_by'], held.stem)

    def test_evidence_url_authorizes_extraction_when_source_urls_is_absent(self):
        from scripts.check_state import digest
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            platforms, candidates = root / 'platforms', root / 'candidates'
            platforms.mkdir()
            candidates.mkdir()
            entry_no_source_urls = {
                'name': 'Demo',
                'evidence': [
                    {'url': 'https://docs.example.com/pricing'},
                    {'url': 'https://api.example.com/v1/models'},
                ],
                'free_quota': {'amount': 1},
                'intro': 'old',
            }
            (platforms / 'demo.yaml').write_text(yaml.safe_dump(entry_no_source_urls))
            page = 'Official pricing page'
            h = extract.hashlib.sha256(page.encode()).hexdigest()
            (root / 'changed.json').write_text(json.dumps([
                {'platform': 'demo', 'url': 'https://docs.example.com/pricing', 'hash': h, 'text': page},
                {'platform': 'demo', 'url': 'https://api.example.com/v1/models', 'hash': h, 'text': page},
            ]))
            with patch.object(extract, 'PLATFORMS_DIR', platforms), \
                 patch.object(extract, 'CANDIDATES_DIR', candidates), \
                 patch.object(sys, 'argv', ['extract', '--dry-run', '--input-dir', directory]):
                code = extract.main()
            summary = json.loads((root / 'extract-summary.json').read_text())
            self.assertEqual(code, 1)
            self.assertEqual(summary['sources'][0], {
                'source': digest(['demo', 'https://docs.example.com/pricing']),
                'status': 'dry_run',
            })
            self.assertEqual(summary['sources'][1]['source'], digest(['demo', 'https://api.example.com/v1/models']))
            self.assertEqual(summary['sources'][1]['error'], 'SOURCE_NOT_AUTHORIZED')

    def test_a_proposal_nobody_looked_at_for_a_week_stops_holding_it(self):
        # 否则一个没人管的候选会把这个平台永远挡住，免费额度回来了也看不见。
        with tempfile.TemporaryDirectory() as directory:
            _, _, _, _, _, summary = self.run_extract(directory, pending_age_days=9)
        observed = summary['sources'][0]
        # 本用例没有配置 provider，所以它走到预算检查就停了。关键是它走到了那里——
        # 不再在查重这一步被挡掉。
        self.assertEqual(observed['error'], 'PROVIDER_OR_BUDGET_NOT_CONFIGURED')

    def test_expired_saved_result_keeps_the_open_proposal(self):
        # 七天之后会尝试重新提取。提示词没变时账本里已有结果，48 小时后既不复用
        # 也不许再付费。这不是提取失败：待审提案说的就是这个结论。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            platforms, candidates = root / 'platforms', root / 'candidates'
            platforms.mkdir()
            candidates.mkdir()
            (platforms / 'demo.yaml').write_text(yaml.safe_dump(ENTRY))
            first = extract.hashlib.sha256('第一版页面'.encode()).hexdigest()
            waiting = extract.build_update_candidate(
                ENTRY, 'demo', 'https://example.com', first, '', PROPOSED, {})
            waiting['captured_at'] = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
            held = candidates / ('update-demo-%s.yaml' % first[:12])
            held.write_text(yaml.safe_dump(waiting))
            page = '第二版页面，前缀之外才有变化'
            second = extract.hashlib.sha256(page.encode()).hexdigest()
            (root / 'changed.json').write_text(json.dumps(
                [{'platform': 'demo', 'url': 'https://example.com', 'hash': second, 'text': page}]))
            provider = extract.Provider(
                id='witkit', name='Witkit', base_url='https://example.invalid',
                model='deepseek-v4-flash', api_key='test-key')
            from scripts.check_state import StateError
            with patch.object(extract, 'PLATFORMS_DIR', platforms), \
                 patch.object(extract, 'CANDIDATES_DIR', candidates), \
                 patch.object(sys, 'argv', ['extract', '--input-dir', directory]), \
                 patch.dict(os.environ, {'CHECK_PAID_ENABLED': 'true', 'CHECK_MAX_CALLS': '4',
                                         'CHECK_MAX_OUTPUT_TOKENS': '1024'}), \
                 patch('scripts.check_state.GitState'), \
                 patch.object(extract, 'resolve_providers', return_value={'witkit': provider}), \
                 patch.object(extract, 'preflight', return_value={'provider': 'witkit', 'matched': True}), \
                 patch.object(extract, 'execute_llm_call') as paid_call, \
                 patch('scripts.check_runner.paid_result', side_effect=StateError('RESULT_EXPIRED')) as paid:
                code = extract.main()
            summary = json.loads((root / 'extract-summary.json').read_text())
            observed = summary['sources'][0]
            self.assertEqual(code, 0)
            self.assertEqual(summary['status'], 'completed')
            self.assertEqual(observed['status'], 'pending_review')
            self.assertEqual(observed['superseded_by'], held.stem)
            self.assertNotIn('error', observed)
            self.assertEqual([held], list(candidates.glob('*.yaml')))
            paid.assert_called_once()
            paid_call.assert_not_called()

    def test_expired_saved_result_still_fails_when_nothing_is_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            platforms, candidates = root / 'platforms', root / 'candidates'
            platforms.mkdir()
            candidates.mkdir()
            (platforms / 'demo.yaml').write_text(yaml.safe_dump(ENTRY))
            page = '没有待审提案的新页面'
            digest = extract.hashlib.sha256(page.encode()).hexdigest()
            (root / 'changed.json').write_text(json.dumps(
                [{'platform': 'demo', 'url': 'https://example.com', 'hash': digest, 'text': page}]))
            provider = extract.Provider(
                id='witkit', name='Witkit', base_url='https://example.invalid',
                model='deepseek-v4-flash', api_key='test-key')
            from scripts.check_state import StateError
            with patch.object(extract, 'PLATFORMS_DIR', platforms), \
                 patch.object(extract, 'CANDIDATES_DIR', candidates), \
                 patch.object(sys, 'argv', ['extract', '--input-dir', directory]), \
                 patch.dict(os.environ, {'CHECK_PAID_ENABLED': 'true', 'CHECK_MAX_CALLS': '4',
                                         'CHECK_MAX_OUTPUT_TOKENS': '1024'}), \
                 patch('scripts.check_state.GitState'), \
                 patch.object(extract, 'resolve_providers', return_value={'witkit': provider}), \
                 patch.object(extract, 'preflight', return_value={'provider': 'witkit', 'matched': True}), \
                 patch.object(extract, 'execute_llm_call') as paid_call, \
                 patch('scripts.check_runner.paid_result', side_effect=StateError('RESULT_EXPIRED')):
                code = extract.main()
            summary = json.loads((root / 'extract-summary.json').read_text())
            self.assertEqual(code, 1)
            self.assertEqual(summary['status'], 'failed')
            self.assertEqual(summary['sources'][0]['error'], 'RESULT_EXPIRED')
            self.assertEqual(list(candidates.glob('*.yaml')), [])
            paid_call.assert_not_called()

    def test_expired_saved_result_with_persisted_record_skips_unchanged_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            platforms, candidates = root / 'platforms', root / 'candidates'
            platforms.mkdir()
            candidates.mkdir()
            (platforms / 'demo.yaml').write_text(yaml.safe_dump(ENTRY))
            page = '页脚变动但前八千字没变的页面'
            page_hash = extract.hashlib.sha256(page.encode()).hexdigest()
            (root / 'changed.json').write_text(json.dumps(
                [{'platform': 'demo', 'url': 'https://example.com', 'hash': page_hash, 'text': page}]))
            provider = extract.Provider(
                id='witkit', name='Witkit', base_url='https://example.invalid',
                model='deepseek-v4-flash', api_key='test-key')
            from scripts.check_state import StateError, digest
            key = digest({
                'source_id': digest(['demo', 'https://example.com']),
                'message': extract.PROMPT_TEMPLATE.format(text=page[:8000]),
                'provider': provider.id,
                'endpoint_hash': digest(provider.base_url),
                'model': provider.model,
                'temperature': provider.temperature,
                'json': provider.response_format_json,
                'max_tokens': 1024,
                'recipe': 2,
            })
            fake_store = type('Store', (), {
                'read': lambda self: ('sha', {'calls': {key: {'status': 'result_saved', 'run': 'old-1'}}, 'runs': {}}),
                'update': lambda self, fn: fn({'calls': {}, 'runs': {}}),
            })()
            with patch.object(extract, 'PLATFORMS_DIR', platforms), \
                 patch.object(extract, 'CANDIDATES_DIR', candidates), \
                 patch.object(sys, 'argv', ['extract', '--input-dir', directory]), \
                 patch.dict(os.environ, {'CHECK_PAID_ENABLED': 'true', 'CHECK_MAX_CALLS': '4',
                                         'CHECK_MAX_OUTPUT_TOKENS': '1024'}), \
                 patch('scripts.check_state.GitState', return_value=fake_store), \
                 patch.object(extract, 'resolve_providers', return_value={'witkit': provider}), \
                 patch.object(extract, 'preflight', return_value={'provider': 'witkit', 'matched': True}), \
                 patch.object(extract, 'execute_llm_call') as paid_call, \
                 patch('scripts.check_runner.paid_result', side_effect=StateError('RESULT_EXPIRED')):
                code = extract.main()
            summary = json.loads((root / 'extract-summary.json').read_text())
            self.assertEqual(code, 0)
            self.assertEqual(summary['status'], 'completed')
            self.assertEqual(summary['sources'][0]['status'], 'skipped_unchanged_prefix')
            paid_call.assert_not_called()

    def test_prior_run_uncertain_failure_is_skipped_on_later_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            platforms, candidates = root / 'platforms', root / 'candidates'
            platforms.mkdir()
            candidates.mkdir()
            (platforms / 'demo.yaml').write_text(yaml.safe_dump(ENTRY))
            page = '上次超时的页面'
            page_hash = extract.hashlib.sha256(page.encode()).hexdigest()
            (root / 'changed.json').write_text(json.dumps(
                [{'platform': 'demo', 'url': 'https://example.com', 'hash': page_hash, 'text': page}]))
            provider = extract.Provider(
                id='witkit', name='Witkit', base_url='https://example.invalid',
                model='deepseek-v4-flash', api_key='test-key')
            from scripts.check_state import StateError, digest
            key = digest({
                'source_id': digest(['demo', 'https://example.com']),
                'message': extract.PROMPT_TEMPLATE.format(text=page[:8000]),
                'provider': provider.id,
                'endpoint_hash': digest(provider.base_url),
                'model': provider.model,
                'temperature': provider.temperature,
                'json': provider.response_format_json,
                'max_tokens': 1024,
                'recipe': 2,
            })
            fake_store = type('Store', (), {
                'read': lambda self: ('sha', {'calls': {key: {'status': 'uncertain', 'run': 'earlier-run'}}, 'runs': {}}),
                'update': lambda self, fn: fn({'calls': {}, 'runs': {}}),
            })()
            with patch.object(extract, 'PLATFORMS_DIR', platforms), \
                 patch.object(extract, 'CANDIDATES_DIR', candidates), \
                 patch.object(sys, 'argv', ['extract', '--input-dir', directory]), \
                 patch.dict(os.environ, {'CHECK_PAID_ENABLED': 'true', 'CHECK_MAX_CALLS': '4',
                                         'CHECK_MAX_OUTPUT_TOKENS': '1024', 'GITHUB_RUN_ID': 'new-run'}), \
                 patch('scripts.check_state.GitState', return_value=fake_store), \
                 patch.object(extract, 'resolve_providers', return_value={'witkit': provider}), \
                 patch.object(extract, 'preflight', return_value={'provider': 'witkit', 'matched': True}), \
                 patch.object(extract, 'execute_llm_call') as paid_call, \
                 patch('scripts.check_runner.paid_result', side_effect=StateError('UNCERTAIN')):
                code = extract.main()
            summary = json.loads((root / 'extract-summary.json').read_text())
            self.assertEqual(code, 0)
            self.assertEqual(summary['status'], 'completed')
            self.assertEqual(summary['sources'][0]['status'], 'skipped_prior_failure')
            paid_call.assert_not_called()

    def test_prior_abandoned_call_is_skipped_not_failed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            platforms = root / 'platforms'
            candidates = root / 'candidates'
            platforms.mkdir()
            candidates.mkdir()
            (platforms / 'demo.yaml').write_text(yaml.safe_dump({
                'slug': 'demo', 'name': 'Demo',
                'free_quota': {'amount': '5美元'},
                'evidence': [{'url': 'https://example.com'}],
            }), encoding='utf-8')
            page = 'Free tier details unchanged'
            page_hash = extract.hashlib.sha256(page.encode()).hexdigest()
            (root / 'changed.json').write_text(json.dumps(
                [{'platform': 'demo', 'url': 'https://example.com', 'hash': page_hash, 'text': page}]))
            provider = extract.Provider(
                id='witkit', name='Witkit', base_url='https://example.invalid',
                model='deepseek-v4-flash', api_key='test-key')
            from scripts.check_state import StateError, digest
            key = digest({
                'source_id': digest(['demo', 'https://example.com']),
                'message': extract.PROMPT_TEMPLATE.format(text=page[:8000]),
                'provider': provider.id,
                'endpoint_hash': digest(provider.base_url),
                'model': provider.model,
                'temperature': provider.temperature,
                'json': provider.response_format_json,
                'max_tokens': 1024,
                'recipe': 2,
            })
            fake_store = type('Store', (), {
                'read': lambda self: ('sha', {'calls': {key: {'status': 'abandoned', 'run': 'earlier-run'}}, 'runs': {}}),
                'update': lambda self, fn: fn({'calls': {}, 'runs': {}}),
            })()
            with patch.object(extract, 'PLATFORMS_DIR', platforms), \
                 patch.object(extract, 'CANDIDATES_DIR', candidates), \
                 patch.object(sys, 'argv', ['extract', '--input-dir', directory]), \
                 patch.dict(os.environ, {'CHECK_PAID_ENABLED': 'true', 'CHECK_MAX_CALLS': '4',
                                         'CHECK_MAX_OUTPUT_TOKENS': '1024', 'GITHUB_RUN_ID': 'new-run'}), \
                 patch('scripts.check_state.GitState', return_value=fake_store), \
                 patch.object(extract, 'resolve_providers', return_value={'witkit': provider}), \
                 patch.object(extract, 'preflight', return_value={'provider': 'witkit', 'matched': True}), \
                 patch.object(extract, 'execute_llm_call') as paid_call, \
                 patch('scripts.check_runner.paid_result', side_effect=StateError('ABANDONED')):
                code = extract.main()
            summary = json.loads((root / 'extract-summary.json').read_text())
            self.assertEqual(code, 0)
            self.assertEqual(summary['status'], 'completed')
            self.assertEqual(summary['sources'][0]['status'], 'skipped_prior_failure')
            paid_call.assert_not_called()


if __name__ == '__main__':
    unittest.main()
