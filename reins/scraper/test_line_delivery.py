"""LINEへ実送信せず、受付と失敗の区別、分割、再試行を検証する。"""
import ast
import contextlib
import io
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
        names = {'_push_messages','_notify_new_props','send_line_notify','_drive_file_id'}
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
        self.assertIn('1/2', result)
        self.assertIn('400',result)
        keys = [c.kwargs['headers']['X-Line-Retry-Key'] for c in self.post.call_args_list]
        self.assertEqual(len(set(keys)),2)

    def test_no_image_only_after_first_error(self):
        self.post.return_value=self.reply(400)
        self.push([{}]*6)
        self.post.assert_called_once()

    def test_main_notification_and_summary(self):
        src = Path(__file__).with_name('reins_scraper.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        main = next(f for f in tree.body if getattr(f,'name','')=='main')
        start = next(i for i,s in enumerate(main.body) if 'if notify_props and sheet_url:' in ast.get_source_segment(src,s))
        props = [{'reinsNo':'123'}]
        self.env.update(notify_props=props, new_props=props, sheet_url='https://example.org',
                        cache={}, CONDITION='三浦',walk_max=None,tsubo_max=None,
                        send_web_push=Mock(),fresh_updates={'123':{}},record_last_run=Mock())
        self.post.return_value=self.reply(403)
        tail = ast.Module(body=main.body[start:], type_ignores=[])
        exec(compile(tail,'reins_scraper.py','exec'), self.env)
        self.assertIn('LINE対象1件 受付失敗 HTTP 403', self.env['record_last_run'].call_args.args[0])
