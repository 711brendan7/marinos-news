"""公開サイトへ通信せずに巡回結果を検証する。"""
import unittest
from unittest.mock import AsyncMock, patch
import httpx
import parsers
import scraper


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_marufuji_excludes_only_ad_and_rental_cards(self):
        base = "https://tochi.marufuji.info/"
        html = """
          <div class="item"><a href="detail/ad.html">店</a><img alt="広告"></div>
          <div class="item"><a href="detail/rent.html"><img alt="売地"></a>
            <img alt="賃貸">賃料:----</div>
          <div class="item"><a href="detail/sale.html">賃貸中の売戸建</a>
            <img alt="中古戸建">価格:5,980万円</div>
          <a href="detail/old.html">土地</a>
        """
        fetch = AsyncMock(return_value=html)
        rows = await parsers.discover_marufuji(base, fetch)
        self.assertEqual([row["url"] for row in rows],
                         [base + "detail/sale.html", base + "detail/old.html"])
        fetch.assert_awaited_once_with(base)

    url = "https://www.rehouse.co.jp/buy/keyword/?keyword=三浦市"
    empty = ('<div class="property-index-no-result-title">'
             '<span>ご指定の条件に一致する物件は</span>'
             '<span>見つかりませんでした。</span></div>')

    def setUp(self):
        self.enterContext(patch.object(scraper, "FETCH_FAILURES", 0))
        self.enterContext(patch.object(scraper, "FETCH_ISSUES", {}, create=True))
        self.enterContext(patch.object(scraper, "LIST_STATUS", {}))

    async def test_empty_city_and_denied_list_are_distinct_in_control(self):
        from unittest.mock import Mock
        gc = Mock()
        dream = "https://www.dream-planning.co.jp/buy_list/"
        denied = httpx.Response(403, request=httpx.Request("GET", dream))
        empty = httpx.Response(200, text=self.empty, request=httpx.Request("GET", self.url))
        get = AsyncMock(side_effect=[empty, denied])
        with patch.object(httpx.AsyncClient, "get", get):
            await scraper.scrape_company("三井のリハウス", self.url, {})
            await scraper.scrape_company("ドリームプランニング", dream, {})
        self.assertEqual(get.await_count, 2)
        self.assertEqual(scraper.FETCH_FAILURES, 1)
        scraper.record_last_run(gc, 0, 1, scraper.FETCH_FAILURES)
        summary = gc.open_by_key.return_value.worksheet.return_value.update.call_args.kwargs["values"][1][1]
        self.assertIn("三井のリハウス（三浦市）該当なし", summary)
        self.assertIn("ドリームプランニング未確認", summary)
        self.assertIn("HTTP 403", summary)
        self.assertNotIn("新着なし", summary)
        self.assertNotIn("keyword", summary)

    async def test_partial_detail_failure_preserves_unique_listing_count(self):
        url = self.url.replace("三浦市", "横須賀市")
        row = {"url": "https://www.rehouse.co.jp/buy/kodate/bkdetail/ABC123/"}
        async def fail(u):
            scraper.record_fetch_issue(u, "HTTP 503")
        with patch.object(scraper, "fetch_html", fail):
            await scraper.scrape_company_parser("三井のリハウス", url, {}, AsyncMock(return_value=[row, row]))
        self.assertEqual(scraper.LIST_STATUS[url], "三井のリハウス（横須賀市）1件（一部未確認）")

    async def test_fallback_reports_extraction_before_filtering_without_network(self):
        url = "https://example.org/"
        prop = {"url": url + "1", "title": "土地", "address": "三浦市"}
        with patch.multiple(scraper, _anthropic_client=object(), fetch_with_fallback=AsyncMock(return_value="html"),
                            find_listing_pages=lambda *args: [], extract_properties_from_page=lambda *args: [prop]):
            new, _ = await scraper.scrape_company("会社", url, {prop["url"]: {}})
        self.assertEqual(new, [])
        self.assertEqual(scraper.LIST_STATUS[url], "会社（AI抽出1件）")

    async def test_no_results_ignores_related_cards(self):
        get = AsyncMock(return_value=self.empty + '<a href="/buy/kodate/bkdetail/ABC123/">他地域</a>')
        rows = await parsers.discover_rehouse(self.url, get)
        self.assertEqual(rows, [])
        get.assert_awaited_once()

    async def test_trust_keyword_and_explicit_empty_result(self):
        url = "https://smtrc.jp/list/listViewLive/index?search=word&keyWord=三浦市"
        page = '<div id="main"><div class="err"><p class="caption">検索条件に一致する物件が存在しません。</p></div></div>'
        other = url.replace("三浦市", "横須賀市")
        with patch.object(scraper, "fetch_html", AsyncMock(side_effect=[
                page, page.replace("検索条件に一致する物件が存在しません。", "メンテナンス中")])):
            await scraper.scrape_company("三井住友トラスト", url, {})
            await scraper.scrape_company("三井住友トラスト", other, {})
        self.assertEqual(scraper.LIST_STATUS[url], "三井住友トラスト（三浦市）該当なし")
        self.assertEqual(scraper.LIST_STATUS[other], "三井住友トラスト（横須賀市）未確認")

    async def test_trust_keeps_result_cards_and_ignores_unrelated_text(self):
        url = "https://smtrc.jp/list/listViewLive/index?search=word&keyWord=横須賀市"
        notice = '<div id="main"><div class="err"><p class="caption">検索条件に一致する物件が存在しません。</p></div></div>'
        card = '<div class="block_list"><a href="/detail/CompareDetails?propertyCode=test">横須賀市</a></div>'
        rows = await parsers.discover_smtrc(url, AsyncMock(return_value=notice + card))
        self.assertEqual([r["address"] for r in rows], ["横須賀市"])
        outside = await parsers.discover_smtrc(url, AsyncMock(return_value=notice.replace('id="main"', 'id="footer"')))
        self.assertNotIsInstance(outside, parsers.ConfirmedEmpty)

    async def test_confirmed_zero_is_not_a_failure(self):
        with patch.object(scraper, 'fetch_html', AsyncMock(return_value=self.empty)):
            await scraper.scrape_company("三井のリハウス", self.url, {})
        self.assertEqual(scraper.FETCH_FAILURES, 0)

    async def test_unrecognized_response_is_not_success(self):
        for name in ("三井のリハウス","三協ハウジング","マルフジ住宅","ドリームプランニング"):
            with patch.object(scraper, 'fetch_html', AsyncMock(return_value="<html></html>")):
                await scraper.scrape_company(name, self.url, {})
        self.assertEqual(scraper.FETCH_FAILURES, 4)

    async def test_access_denied_is_not_retried(self):
        url = "https://www.dream-planning.co.jp/buy_list/"
        get = AsyncMock(return_value=httpx.Response(403, request=httpx.Request('GET', url)))
        with patch.object(httpx.AsyncClient, "get", get):
            await scraper.scrape_company("ドリームプランニング",url,{})
        get.assert_awaited_once()
        self.assertEqual(scraper.FETCH_FAILURES, 1)
        self.assertIn("403", str(scraper.FETCH_ISSUES))

    async def test_short_retry_after_once(self):
        url = 'https://tochi.marufuji.info/'
        req = httpx.Request('GET', url)
        get = AsyncMock(side_effect=[httpx.Response(503, headers={"Retry-After":"5"}, request=req),
                                     httpx.Response(200, text="ok", request=req)])
        with patch.object(httpx.AsyncClient, "get", get), patch("scraper.asyncio.sleep",new_callable=AsyncMock) as sleep:
            self.assertEqual(await scraper.fetch_html(url), "ok")
        sleep.assert_awaited_once_with(5)
        self.assertEqual(scraper.FETCH_FAILURES, 0)

    async def test_long_retry_after_waits_for_next_run(self):
        url = 'https://tochi.marufuji.info/'
        get = AsyncMock(return_value=httpx.Response(503, headers={"Retry-After":"3600"}, request=httpx.Request('GET', url)))
        with patch.object(httpx.AsyncClient, "get", get):
            self.assertIsNone(await scraper.fetch_html(url))
        get.assert_awaited_once()
        self.assertEqual(scraper.FETCH_FAILURES, 1)

    async def test_second_page_no_results_keeps_real_first_page(self):
        fetch = AsyncMock(side_effect=['<a href="/buy/s_kodate/bkdetail/ABC123/">戸建</a>', self.empty])
        found = await parsers.discover_rehouse(self.url, fetch)
        self.assertEqual([x['url'] for x in found], ['https://www.rehouse.co.jp/buy/s_kodate/bkdetail/ABC123/'])

    async def test_failure_summary_omits_query(self):
        from unittest.mock import Mock
        gc = Mock()
        scraper.record_fetch_issue(self.url, 'HTTP 503')
        scraper.record_last_run(gc, 0, 0, 1)
        update = gc.open_by_key.return_value.worksheet.return_value.update
        summary = update.call_args.kwargs['values'][1][1]
        self.assertIn('www.rehouse.co.jp HTTP 503', summary)
        self.assertNotIn('keyword',summary)

    async def test_marufuji_listing_without_detail_host(self):
        base = "https://tochi.marufuji.info/"
        url = "https://miurahanto.com/detail/marufuji/sample/sample.html"
        card = f"""<div class="item"><a href="{url}"><img alt="別の地名"></a>
        価格:5,480万円　海まで徒歩20分<br>神奈川県三浦市南下浦町毘沙門 土地面:1063.52㎡<br>
        リフォーム済古民家</div>"""
        for old, expected in [(None, (1, 0)), ("5480万円", (0, 0)), ("5980万円", (0, 1))]:
            existing = {url: {"price": old, "row": 3}} if old else {}
            with patch.object(scraper, "fetch_html", AsyncMock(return_value=card)) as fetch:
                new, changed = await scraper.scrape_company_parser(
                    "マルフジ住宅", base, existing, parsers.discover_marufuji)
                fetch.assert_awaited_once_with(base)
                self.assertEqual((len(new), len(changed)), expected)
                if new:
                    self.assertEqual(new[0]["address"], "神奈川県三浦市南下浦町毘沙門")
                    self.assertEqual(new[0]["price"], "5,480万円")
                    self.assertEqual(new[0]["url"], url)
        for value in ("----", "成約済"):
            self.assertEqual(await parsers.discover_marufuji(
                base, AsyncMock(return_value=card.replace("5,480万円", value))), [])
