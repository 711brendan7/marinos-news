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


class WatchLineTests(unittest.TestCase):
    def test_acceptance_is_not_delivery(self):
        with patch.multiple(scraper, LINE_CHANNEL_TOKEN="test", LINE_TARGET="test"), \
                patch.object(scraper.requests, "post") as post, \
                contextlib.redirect_stdout(io.StringIO()) as log:
            post.side_effect = [
                Mock(status_code=200, history=[]), Mock(status_code=403, history=[], text="private"),
                Mock(status_code=503, history=[]), scraper.requests.Timeout("private"),
                Mock(status_code=200, history=[Mock()]),
            ]
            for status in ["API受付", "受付失敗 HTTP 403", "受付不明 HTTP 503",
                           "受付不明 Timeout", "受付不明 HTTP 200"]:
                self.assertEqual(scraper.send_line_notify("test"), status)
            self.assertEqual(post.call_count, 5)
            self.assertNotIn("private", log.getvalue())
            self.assertNotIn("送信完了", log.getvalue())

    def test_missing_target(self):
        with patch.object(scraper, "LINE_TARGET", ""), patch.object(scraper.requests, "post") as post:
            self.assertIn("未送信", scraper.send_line_notify("test"))
            post.assert_not_called()

    def test_control_batch_status(self):
        gc = Mock()
        update = gc.open_by_key.return_value.worksheet.return_value.update
        for count, results, expected in [
            (0, [], "新着なし・対象外"), (1, [], "受付不明"),
            (1, ["受付失敗 HTTP 403"], "LINE 受付失敗（全1通、受付確認0通）"),
            (1, ["受付不明 Timeout"], "LINE 受付不明（全1通、受付確認0通）"),
            (1, ["未送信（未設定）"], "LINE 未送信（全1通、受付確認0通）"),
            (21, ["受付失敗 HTTP 403", "受付不明 HTTP 503"], "LINE 受付不明（全2通、受付確認0通）"),
            (1, ["API受付"], "API受付確認1/1通"),
            (21, ["API受付", "受付不明 Timeout"], "一部受付1/2通 2通目:受付不明 Timeout"),
        ]:
            scraper.record_last_run(gc, count, 0, line_results=results)
            self.assertIn(expected, update.call_args.kwargs["values"][1][1])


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
        self.notify.return_value = "API受付"
        await scraper.main()
        self.save.assert_called_once()
        self.record.assert_called_once_with("gc", 1, 0, 0, line_results=["API受付"])

    async def test_partial_receipt_no_resend(self):
        scraper.scrape_company.return_value = ([{"address": "三浦市"}] * 21, [])
        self.notify.side_effect = ["API受付", "受付失敗 HTTP 403"]
        await scraper.main()
        self.assertEqual(self.notify.call_count, 2)
        self.record.assert_called_once_with("gc", 21, 0, 0,
                                            line_results=["API受付", "受付失敗 HTTP 403"])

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


class DuplicateUrlTests(unittest.IsolatedAsyncioTestCase):
    async def test_compare_and_save_use_same_first_row(self):
        gc = Mock()
        sheet = gc.open_by_key.return_value.worksheet.return_value
        url = "https://example.org/property/1"
        sheet.get_all_values.return_value = [
            ["取得日時", "会社名", "タイトル", "価格", "所在地", "面積", "URL"],
            ["", "", "更新済", "2,080万円", "", "", url],
            ["", "", "旧行", "2,280万円", "", "", " " + url + " "],
        ]
        existing = scraper.get_existing_properties(gc)
        listing = {"url": url, "title": "更新済", "price": "2,080万円"}
        discover = AsyncMock(return_value=[listing])
        scan = scraper.scrape_company_parser
        self.assertEqual(await scan("三井住友トラスト", "test", existing, discover), ([], []))
        self.assertEqual(existing[url], {"row": 2, "title": "更新済", "price": "2,080万円"})
        listing["price"] = "1,980万円"
        new, changes = await scan("三井住友トラスト", "test", existing, discover)
        self.assertEqual(new, [])
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["old_price"], "2,080万円")
        # 新着が先頭に挿入された後も、更新先は同じURLの先頭行。
        sheet.get_all_values.return_value.insert(1, ["", "", "新着", "", "", "", "other"])
        with patch.object(scraper, "get_change_log_sheet") as log:
            scraper.apply_price_changes(gc, changes)
        sheet.update_cell.assert_any_call(3, scraper.PRICE_COL, "1,980万円")
        log.return_value.insert_rows.assert_called_once()
