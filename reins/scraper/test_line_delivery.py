"""LINEへ実送信せず、受付と失敗の区別、分割、再試行を検証する。"""
import ast
import contextlib
import io
import os
import re
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch
import requests


class LineDelivery(unittest.TestCase):
    def setUp(self):
        self.stdout = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.stdout))
        self.post = self.enterContext(patch('requests.post'))
        self.sleep = self.enterContext(patch('time.sleep'))
        tree = ast.parse(Path(__file__).with_name('reins_scraper.py').read_text(encoding='utf-8'))
        names = {'_push_messages','_notify_new_props','send_line_notify','_drive_file_id','record_last_run'}
        tree.body = [node for node in tree.body if getattr(node,'name','') in names]
        self.env = dict(requests=requests, uuid=uuid, time=time, LINE_TARGET='test',
                        LINE_CHANNEL_TOKEN='test', LINE_SEND_IMAGES=False,GAS_URL='')
        exec(compile(tree,'reins_scraper.py','exec'), self.env)
        self.push = self.env['_push_messages']

    def notify(self):
        return self.env['_notify_new_props']([{'reinsNo':'123'}], 'https://example.org', '三浦', {})

    def reply(self, code, **headers):
        return Mock(status_code=code,headers=headers,text='private body')

    def test_rejected_flex_no_success(self):
        self.post.return_value = self.reply(401)
        result = self.notify()
        self.assertNotIn('送信完了', self.stdout.getvalue())
        self.assertNotIn('private body', self.stdout.getvalue())
        self.assertIn('401', result)
        self.post.assert_called_once()

    def test_text_rejected(self):
        self.post.return_value = self.reply(429)
        self.assertIn('429',self.env['send_line_notify']('確認'))
        self.post.assert_called_once()

    def test_missing_settings(self):
        self.env['LINE_TARGET']=''
        self.assertIn('未設定',self.notify())
        self.post.assert_not_called()

    def test_timeout_then_already_accepted(self):
        self.post.side_effect = [requests.Timeout(),self.reply(409, **{'x-line-accepted-request-id':'prev'})]
        self.assertIn('受付',self.notify())
        self.assertEqual(self.post.call_count,2)
        self.assertEqual(self.post.call_args_list[0],self.post.call_args_list[1])
        uuid.UUID(self.post.call_args.kwargs['headers']['X-Line-Retry-Key'])

    def test_transient_error(self):
        self.post.side_effect = [self.reply(503),self.reply(200)]
        self.assertIn('受付',self.notify())
        self.assertEqual(self.post.call_count,2)
        self.assertEqual(self.post.call_args_list[0],self.post.call_args_list[1])

    def test_retry_limit(self):
        self.post.side_effect = requests.Timeout()
        self.assertIn('不明',self.notify())
        self.assertEqual(self.post.call_count,3)

    def test_partial_failure(self):
        self.post.side_effect = [self.reply(200),self.reply(400)]
        result = self.push([{'type':'text','text':'test'}]*6)
        self.assertTrue(result.startswith('一部受付'))
        self.assertIn('一覧API受付済',result)
        self.assertIn('1/2', result)
        self.assertIn('400',result)
        keys = [c.kwargs['headers']['X-Line-Retry-Key'] for c in self.post.call_args_list]
        self.assertEqual(len(set(keys)),2)

    def test_retry_rejected_does_not_clear_uncertainty(self):
        for first in (requests.Timeout(), self.reply(503)):
            self.post.reset_mock()
            self.post.side_effect = [first,self.reply(429)]
            result = self.notify()
            self.assertIn('受付不明 HTTP 429',result)
            self.assertEqual(self.post.call_count,2)
            self.assertEqual(*self.post.call_args_list)

    def test_partial_after_image_timeout(self):
        self.post.side_effect = [self.reply(200)] + [requests.Timeout()] * 3
        result = self.push([{'type':'flex'}] + [{'type':'image'}]*10)
        self.assertTrue(result.startswith('一部受付'))
        self.assertIn('1/3',result)
        self.assertIn('2通目受付不明',result)
        self.assertEqual(self.post.call_count,4)

    def test_unconfirmed_reply_is_not_a_rejection(self):
        for code in (302,409):
            self.post.return_value = self.reply(code)
            self.assertIn('受付不明',self.notify())

    def test_no_image_only_after_first_error(self):
        self.post.return_value=self.reply(400)
        self.push([{}]*6)
        self.post.assert_called_once()

    def test_control_requires_explicit_success(self):
        self.env.update(GAS_URL='mock', SCRAPE_DONE_TOKEN='private')
        result = '三浦 LINE対象2件 受付不明'
        for code, data in [(503, {}), (200, {'error': 'private'}), (200, []),
                           (200, {'ok': 'false'}), (200, ValueError('private')),
                           (200, {'ok': True})]:
            with self.subTest(code=code, data=data), patch('requests.get') as get:
                get.return_value.status_code = code
                if isinstance(data, Exception):
                    get.return_value.json.side_effect = data
                else:
                    get.return_value.json.return_value = data
                with contextlib.redirect_stdout(io.StringIO()) as log:
                    self.env['record_last_run'](result)
                get.assert_called_once()
                self.assertIn(result, log.getvalue())
                self.assertNotIn('private', log.getvalue())
                self.assertEqual('最終巡回を記録' in log.getvalue(), data == {'ok': True})
                self.post.assert_not_called()

    def test_control_no_resend_on_timeout_or_missing_url(self):
        self.env.update(SCRAPE_DONE_TOKEN='private')
        with patch('requests.get', side_effect=requests.Timeout('private')) as get:
            for url in ['', 'mock']:
                self.env['GAS_URL'] = url
                self.env['record_last_run']('LINE対象1件 API受付済')
            get.assert_called_once()
        self.assertEqual(self.stdout.getvalue().count('LINE対象1件 API受付済'), 2)
        self.assertNotIn('private', self.stdout.getvalue())
        self.assertNotIn('最終巡回を記録', self.stdout.getvalue())
        self.post.assert_not_called()

    def test_main_notification_and_summary(self):
        src = Path(__file__).with_name('reins_scraper.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        main = next(f for f in tree.body if getattr(f,'name','')=='main')
        start = next(i for i,s in enumerate(main.body) if 'if notify_props and sheet_url:' in ast.get_source_segment(src,s))
        props = [{'reinsNo':'123'}]
        self.env.update(notify_props=props, new_props=props, sheet_url='https://example.org',
                        updated=None, update_error=None,
                        cache={}, CONDITION='三浦',walk_max=None,tsubo_max=None,
                        send_web_push=Mock(),fresh_updates={'123':{}},record_last_run=Mock())
        self.post.return_value=self.reply(403)
        tail = ast.Module(body=main.body[start:], type_ignores=[])
        exec(compile(tail,'reins_scraper.py','exec'), self.env)
        self.assertIn('LINE対象1件 受付失敗 HTTP 403', self.env['record_last_run'].call_args.args[0])

    def run_after_download(self, saved_url, update_result):
        tree = ast.parse(Path(__file__).with_name('reins_scraper.py').read_text(encoding='utf-8'))
        main = next(f for f in tree.body if getattr(f, 'name', '') == 'main')
        start = next(i for i, s in enumerate(main.body) if isinstance(s, ast.Assign)
                     and getattr(getattr(s.value, 'func', None), 'id', '') == 'send_to_sheets')
        update = next(f for f in tree.body if getattr(f, 'name', '') == '_update_existing_props')
        cache = {'_spreadsheet_三浦': 'https://docs.google.com/spreadsheets/d/test/edit'}
        props = [{'reinsNo': 'new'}]
        self.env.update(os=os, re=re, CONDITION='三浦', GAS_URL='mock', all_properties=props,
                        send_to_sheets=Mock(return_value=(saved_url, props)), load_cache=lambda: cache,
                        fresh_updates={'old': {'reinsNo': 'old'}}, known_ids={'old'},
                        complete_types=set(), listed_by_type={}, send_web_push=Mock(),
                        _post_to_gas=Mock(side_effect=[update_result]), record_last_run=Mock())
        self.post.return_value = self.reply(200)
        tail = ast.Module(body=[update] + main.body[start:], type_ignores=[])
        with patch.dict(os.environ, {}, clear=True):
            exec(compile(tail, 'reins_scraper.py', 'exec'), self.env)

    def test_saved_new_row_survives_old_row_timeout(self):
        with self.assertRaises(requests.Timeout):
            self.run_after_download('https://example.org', requests.Timeout())
        self.post.assert_called_once()
        summary = self.env['record_last_run'].call_args.args[0]
        self.assertIn('API受付済 1/1', summary)
        self.assertIn('既存更新未確認', summary)

    def test_existing_update_error_visible(self):
        self.run_after_download('https://example.org', {'status': 'error'})
        self.post.assert_called_once()
        self.assertIn('既存更新未確認', self.env['record_last_run'].call_args.args[0])

    def test_unsaved_new_row_does_not_notify(self):
        with self.assertRaisesRegex(RuntimeError, 'シート保存失敗'):
            self.run_after_download(None, {'status': 'ok'})
        self.post.assert_not_called()
        self.env['_post_to_gas'].assert_not_called()


class SheetRecovery(unittest.TestCase):
    url = 'https://docs.google.com/spreadsheets/d/test/edit'

    def setUp(self):
        from datetime import datetime
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        tree = ast.parse(Path(__file__).with_name('reins_scraper.py').read_text(encoding='utf-8'))
        tree.body = [f for f in tree.body if getattr(f, 'name', '') == 'send_to_sheets']
        self.cache = {'_spreadsheet_area': self.url, '_sheet_sent_area': ['old']}
        self.post = Mock(side_effect=[{'status':'notFound'}, {'status':'ok', 'sheetUrl':self.url}])
        env = dict(os=os, re=re, datetime=datetime, GAS_URL='mock', load_cache=lambda: self.cache,
                   save_cache=Mock(), _post_to_gas=self.post)
        exec(compile(tree, 'reins_scraper.py', 'exec'), env)
        self.save = env['send_to_sheets']
        self.props = [{'reinsNo':'old'}, {'reinsNo':'new'}]

    def check_unavailable_sheet_then_next_patrol(self):
        self.assertEqual(self.save(self.props, 'area'), (None, []))
        self.post.assert_called_once()
        self.assertEqual(self.cache['_sheet_sent_area'], ['old'])
        self.assertEqual(self.cache['_spreadsheet_area'], self.url)
        self.assertEqual(self.save(self.props, 'area'), (self.url, self.props[1:]))
        for call in self.post.call_args_list:
            self.assertEqual(call.args[0]['action'], 'appendToSheet')
            self.assertEqual(call.args[0]['properties'], self.props[1:])

    def test_cached_sheet_does_not_rebuild(self):
        self.check_unavailable_sheet_then_next_patrol()

    def test_pinned_sheet_does_not_recurse(self):
        os.environ['REINS_SPREADSHEET_URL'] = self.url
        self.check_unavailable_sheet_then_next_patrol()

    def test_bad_pin_does_not_replace_cached_destination(self):
        os.environ['REINS_SPREADSHEET_URL'] = 'invalid'
        self.assertEqual(self.save(self.props, 'area'), (None, []))
        self.assertEqual(self.cache['_spreadsheet_area'], self.url)
        self.post.assert_not_called()

    def test_lost_or_malformed_destination_does_not_rebuild_history(self):
        for url in ('', 'invalid'):
            self.cache['_spreadsheet_area'] = url
            self.assertEqual(self.save(self.props, 'area'), (None, []))
            self.assertEqual(self.cache['_sheet_sent_area'], ['old'])
        self.post.assert_not_called()

    def test_initial_creation_still_works(self):
        self.cache.clear()
        self.post.side_effect = [{'status':'ok', 'sheetUrl':self.url}]
        self.assertEqual(self.save(self.props, 'area'), (self.url, self.props))
        self.assertEqual(self.post.call_args.args[0]['action'], 'createSheet')
