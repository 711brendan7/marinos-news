"""物件ウォッチの起動と保存を外部通信なしで検証する。"""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

import scraper
import trigger_watch


class WatchRunTests(unittest.IsolatedAsyncioTestCase):
    def test_startup_without_optional_sdks(self):
        subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.modules['anthropic'] = sys.modules['pywebpush'] = None; "
             "import scraper; assert scraper._anthropic_client is None"],
            cwd=os.path.dirname(os.path.abspath(__file__)), check=True,
        )

    def test_error_message_contains_no_raw_exception(self):
        for message, expected in [
            ("ModuleNotFoundError: private", "必要なライブラリ不足"),
            ("gspread.exceptions.APIError: [429] private", "Google APIの利用制限"),
            ("unknown private", "実行エラー・巡回ログを確認"),
        ]:
            self.assertEqual(trigger_watch.failure_reason(message), expected)

    def setUp(self):
        self.record = Mock()
        self.save = Mock()
        self.notify = Mock()
        self.companies = Mock(return_value=[("会社", "https://example.org/")])
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.multiple(
            scraper, ANTHROPIC_API_KEY="", SPREADSHEET_ID="test", CREDENTIALS_FILE=__file__,
            wait_for_network=Mock(return_value=True), get_sheets_client=Mock(return_value="gc"),
            ensure_output_headers=Mock(), read_company_list=self.companies,
            get_existing_properties=Mock(return_value={}),
            scrape_company=AsyncMock(return_value=([{"address": "三浦市"}], [])),
            record_last_run=self.record, append_properties=self.save, FETCH_FAILURES=0,
            send_line_notify=self.notify, send_web_push=Mock(),
            format_new_property_message=Mock(return_value="one"),
        ))
        self.enterContext(patch("scraper.asyncio.sleep", new_callable=AsyncMock))

    async def test_save_success(self):
        await scraper.main()
        self.save.assert_called_once()
        self.record.assert_called_once_with("gc", 1, 0, 0)

    async def test_no_companies_is_not_success(self):
        self.companies.return_value = []
        with self.assertRaises(SystemExit) as exc:
            await scraper.main()
        self.assertNotEqual(exc.exception.code, 0)
        self.record.assert_not_called()

    async def test_failed_save_does_not_advance_timestamp(self):
        self.save.side_effect = OSError()
        with self.assertRaises(OSError):
            await scraper.main()
        self.notify.assert_not_called()
        self.record.assert_not_called()

    async def test_failed_timestamp_is_not_success(self):
        self.record.side_effect = OSError()
        with self.assertRaises(OSError):
            await scraper.main()
