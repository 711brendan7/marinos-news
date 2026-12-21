#!/usr/bin/env python3
"""parsers.py の正規表現ベース抽出関数のユニットテスト（標準 unittest）。

実行方法: realestate/ ディレクトリ内で
    ./venv/bin/python3 test_parsers.py
（bs4 が venv 前提のため、システムの python3 では実行できない）
"""
import unittest

from parsers import is_rental, norm_price, norm_area, extract_layout, extract_address, parse_detail


class TestIsRental(unittest.TestCase):
    def test_detects_rental_keywords(self):
        self.assertTrue(is_rental("賃料 8万円/月"))
        self.assertTrue(is_rental("敷金1ヶ月 礼金1ヶ月"))

    def test_sale_text_is_not_rental(self):
        self.assertFalse(is_rental("価格 2,280万円 売買物件"))

    def test_empty_or_none(self):
        self.assertFalse(is_rental(""))
        self.assertFalse(is_rental(None))


class TestNormPrice(unittest.TestCase):
    def test_man_yen(self):
        self.assertEqual(norm_price("価格：2,280万円"), "2,280万円")

    def test_oku_yen(self):
        self.assertEqual(norm_price("1億2,000万円"), "1億2,000万円")

    def test_no_price_returns_empty(self):
        self.assertEqual(norm_price("価格応相談"), "")

    def test_empty_input(self):
        self.assertEqual(norm_price(""), "")


class TestNormArea(unittest.TestCase):
    def test_square_meter_symbol(self):
        self.assertEqual(norm_area("土地面積 89.24㎡"), "89.24㎡")

    def test_m2_notation_converted(self):
        self.assertEqual(norm_area("敷地面積 120.5m2"), "120.5㎡")

    def test_m_with_space_2_notation(self):
        self.assertEqual(norm_area("120.5m 2"), "120.5㎡")

    def test_no_area_returns_empty(self):
        self.assertEqual(norm_area("面積不明"), "")


class TestExtractLayout(unittest.TestCase):
    def test_ldk_pattern(self):
        self.assertEqual(extract_layout("間取り：3LDK"), "3LDK")

    def test_oneroom_keyword(self):
        self.assertEqual(extract_layout("ワンルームタイプ"), "ワンルーム")

    def test_1r_prefix(self):
        # 「\d[SLDKR]{1,4}」が先に "1R" にマッチするため、"1R"表記のまま返る
        # （ワンルームへのフォールバック分岐は「1R」表記には実質到達しない）。
        # "1R" 自体が間取り表記として一般的なため、これは許容仕様として扱う。
        self.assertEqual(extract_layout("1R 20㎡"), "1R")

    def test_no_match(self):
        self.assertEqual(extract_layout("詳細はお問い合わせください"), "")


class TestExtractAddress(unittest.TestCase):
    def test_prefecture_prefixed_address(self):
        self.assertEqual(
            extract_address("所在地：神奈川県横須賀市佐島３丁目"),
            "神奈川県横須賀市佐島３丁目",
        )

    def test_fallback_without_prefecture(self):
        addr = extract_address("三浦市初声町")
        self.assertIn("市", addr)

    def test_avoids_kukakuzu_false_positive(self):
        # 「区画図」を市区町村と誤検出しない
        self.assertEqual(extract_address("区画図はこちら"), "")


class TestParseDetailPrice(unittest.TestCase):
    """加藤不動産の縦並び概要表（見出し行の下に値の行）と、手数料の誤読防止。"""
    OVERVIEW = ("<table><tr><th>所在地</th><th>土地面積</th><th>価格<br>坪単価</th></tr>"
                "<tr><td>三浦市南下浦町上宮田</td><td>186.46m<sup>2</sup></td><td>{price}</td></tr></table>")
    FEE = "<table><tr><th>仲介手数料</th><td>3.00% ＋ 0.6万円</td></tr></table>"

    def test_column_table_price(self):
        html = self.OVERVIEW.format(price="2,180万円 38.6万円") + self.FEE
        d = parse_detail(html, "u")
        self.assertEqual(d["price"], "2,180万円")
        self.assertEqual(d["address"], "三浦市南下浦町上宮田")

    def test_sold_page_has_no_price(self):
        html = "<p>この物件は既に成約されました。</p>" + self.OVERVIEW.format(price="ご成約") + self.FEE
        self.assertEqual(parse_detail(html, "u")["price"], "")

    def test_fee_is_not_taken_as_price(self):
        html = "<h1>三浦市南下浦町上宮田</h1>" + self.FEE
        self.assertEqual(parse_detail(html, "u")["price"], "")


class TestRehouseMansion(unittest.TestCase):
    url = "https://www.rehouse.co.jp/buy/mansion/bkdetail/TEST/"
    html = """
    <h1 class="property-detail-carousel-luxury__building-name">海辺のマンション</h1>
    <table>
      <tr><td>所在地</td><td>神奈川県 横須賀市 平成町 <a>GoogleMaps</a></td></tr>
      <tr><td>価格</td><td>4,490万円</td></tr>
      <tr><td>間取り</td><td>3LDK</td></tr>
      <tr><td>バルコニー面積</td><td>9㎡</td></tr>
      <tr><td>専有面積</td><td><span>76.23㎡(約23.05坪)</span></td></tr>
    </table>"""

    def test_unit_area_and_building(self):
        p = parse_detail(self.html, self.url)
        self.assertEqual(p["area_layout"], "専有76.23㎡ / 3LDK")
        self.assertEqual(p["title"], "海辺のマンション")
        self.assertEqual(p["address"], "神奈川県 横須賀市 平成町")
        self.assertEqual((p["price"], p["url"]), ("4,490万円", self.url))

    def test_no_guess_from_balcony_or_unrelated_heading(self):
        html = self.html.replace("専有面積", "共有面積").replace("__building-name", "__other")
        p = parse_detail(html, self.url)
        self.assertEqual(p["area_layout"], "3LDK")
        self.assertEqual(p["title"], p["address"])

    def test_rehouse_house_map_link_is_not_part_of_address_or_title(self):
        url = self.url.replace("/mansion/", "/kodate/")
        html = """<table>
        <tr><th>所在地</th><td>神奈川県 横須賀市 湘南国際村 ２丁目 <a>GoogleMaps</a></td></tr>
        <tr><th>価格</th><td>8,280万円</td></tr>
        <tr><th>建物面積</th><td>113.24㎡</td></tr></table>"""
        p = parse_detail(html, url)
        self.assertEqual(p["address"], "神奈川県 横須賀市 湘南国際村 ２丁目")
        self.assertEqual(p["title"], p["address"])
        self.assertEqual((p["price"], p["area_layout"]), ("8,280万円", "113.24㎡"))
        other = parse_detail(html, url.replace("www.rehouse.co.jp", "example.org"))
        self.assertTrue(other["address"].endswith(" GoogleMaps"))

    def test_new_houses_at_same_address_keep_their_numbers(self):
        base = self.url.replace("/mansion/", "/s_kodate/")
        for n in (1,3):
            name = f"横須賀市浦郷町4丁目新築戸建 {n}号棟"
            html = self.html.replace("海辺のマンション", name).replace("平成町", "浦郷町 ４丁目")
            html = html.replace("専有面積", "建物面積")
            url = base.replace("TEST", str(n))
            p = parse_detail(html, url)
            self.assertEqual(p["title"], name)
            self.assertEqual(p["address"], "神奈川県 横須賀市 浦郷町 ４丁目")
            self.assertEqual((p["url"],p["area_layout"],p["price"]), (url,"76.23㎡ / 3LDK","4,490万円"))
            fallback = parse_detail(html.replace("__building-name","__other"), url)
            self.assertEqual(fallback["title"],p["address"])

    def test_other_sources_unchanged(self):
        for url in (self.url.replace("www.rehouse.co.jp", "example.org"),
                    self.url.replace("/mansion/", "/kodate/")):
            p = parse_detail(self.html, url)
            self.assertEqual(p["title"], p["address"])
            self.assertEqual(p["area_layout"], "3LDK")


class TestKatouUnit(unittest.TestCase):
    url = "https://www.katou-fudousan.com/estate/ebm/123/0/1"
    html = """
    <table><tr><th>所在地</th><th>間取り</th><th>価格</th></tr>
    <tr><td>三浦市上宮田</td><td>3LDK</td><td>3,350万円</td></tr>
    <tr><th>建物名</th><td colspan="3">海辺の壱番館</td></tr>
    <tr><th>専有面積</th><td>80.61m<sup>2</sup>（24.38坪）</td>
    <th>バルコニー面積</th><td>10.20㎡</td></tr></table>"""

    def test_name_and_unit_area(self):
        p = parse_detail(self.html, self.url)
        self.assertEqual(p["title"], "海辺の壱番館")
        self.assertEqual(p["area_layout"], "専有80.61㎡ / 3LDK")
        self.assertEqual((p["address"], p["price"], p["url"]), ("三浦市上宮田", "3,350万円", self.url))
        self.assertEqual(parse_detail(self.html, self.url, {"title_hint": "指定名"})["title"], "指定名")

    def test_no_balcony_or_formula_as_name(self):
        html = self.html.replace("80.61m<sup>2</sup>（24.38坪）", "").replace("海辺の壱番館", "=1+1")
        p = parse_detail(html, self.url)
        self.assertEqual((p["title"], p["area_layout"]), (p["address"], "3LDK"))

    def test_other_paths_unchanged(self):
        for url in (self.url.replace("ebm", "ebk"), self.url.replace("www.katou-fudousan.com", "example.org")):
            p = parse_detail(self.html, url)
            self.assertEqual((p["title"], p["area_layout"]), (p["address"], "3LDK"))


if __name__ == "__main__":
    unittest.main()
