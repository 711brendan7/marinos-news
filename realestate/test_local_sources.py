import unittest

from parsers import discover_livable, discover_dream, discover_iwano, discover_sankyo, discover_usui


def fixture(pages):
    async def fetch(url):
        return pages.get(url)
    return fetch


class LocalSources(unittest.IsolatedAsyncioTestCase):
    async def test_dream_fields_are_scoped_to_one_card(self):
        base = "https://www.dream-planning.co.jp/buy_list/"
        def card(n, city, price):
            return f'<article><a href="page_{n}.html">戸建{n}</a><dl><dt>販売価格</dt><dd>{price}</dd><dt>所在地</dt><dd>{city}</dd></dl><a href="page_{n}.html">詳細はこちら</a></article>'
        html = card(1,"横須賀市上町","<b>980</b>万円") + card(2,"足立区","300万円") + card(3,"三浦市三崎","")
        rows = await discover_dream(base,fixture({base:html}))
        self.assertEqual([(r["url"],r["price"]) for r in rows],[(base+"page_1.html","980万円"),(base+"page_3.html","")])
        self.assertEqual(await discover_dream(base,fixture({})),[])

    async def test_dream_exclusive_area_in_building_field(self):
        base = "https://www.dream-planning.co.jp/buy_list/"
        html = """<article><a href="page_1.html">中古マンション</a>
        <dl><dt>販売価格</dt><dd>1,898万円</dd><dt>所在地</dt><dd>横須賀市佐原５丁目</dd>
        <dt>建物面積</dt><dd>専有部分：（登記）80.57㎡</dd>
        <dt>間取り</dt><dd>4LDK</dd></dl></article>"""
        for value, expected in [
            ("専有部分：（登記）80.57㎡", "専有80.57㎡ / 4LDK"),
            ("専有部分：（壁芯）68.23㎡", "専有68.23㎡ / 4LDK"),
            ("80.57㎡", "建物80.57㎡ / 4LDK"),
            ("専有部分：80.57㎡</dd><dt>専有面積</dt><dd>79㎡", "専有79㎡ / 4LDK"),
        ]:
            with self.subTest(value=value):
                page = html.replace("専有部分：（登記）80.57㎡", value)
                rows = await discover_dream(base, fixture({base: page}))
                self.assertEqual(rows[0]["area_layout"], expected)
                self.assertEqual(rows[0]["price"], "1,898万円")

    async def test_only_explicit_sales_in_iwano(self):
        base = "https://iwano-re.com/property"
        item = '<article class="webgene-item"><p>{}</p><p>戸建て</p><h3>三浦市三崎町 戸建</h3><a href="./property-detail?wgds=property-{}&amp;wgdo=sort-ASC">詳しく見る</a></article>'
        url = "https://iwano-re.com/property-detail?wgds=property-1"
        detail = '<div class="property-block"><h3>価格</h3><p>500万円</p></div>'
        rows = await discover_iwano(base,fixture({base:item.format("売買",1)+item.format("賃貸",2),url:detail}))
        self.assertEqual([(r["url"],r["address"]) for r in rows],[(url,"三浦市三崎町")])

    async def test_sankyo_uses_property_address(self):
        base = "https://www.sankyo-housing.jp/sale/result"
        html = '<div class="main-item"><div class="bk-title"><a href="/sale/detail/1">三浦市にも便利</a></div><div class="ad-kotu"><span class="ad">三浦郡葉山町</span></div></div>'
        self.assertEqual(await discover_sankyo(base,fixture({base:html})),[])

    async def test_usui_keeps_total_price_and_follows_pagination(self):
        base = "https://www.usui-fudosan.jp/uri-tochi/kanagawa/result/"
        card = '<div class="article-object"><p class="object-name"><a href="/uri-tochi/detail-{}/">売地</a></p><table><tr><td class="cell1">駅<br>三浦市東岡町</td><td class="cell3"><span class="price">250</span><span class="price">万円</span><br>2万円</td><td class="cell4">350㎡</td></tr></table></div>'
        rows = await discover_usui(base,fixture({base:card.format(1)+'<a href="?page=2">次へ</a>',base+"?page=2":card.format(2)}))
        self.assertEqual([(r["price"],r["area_layout"]) for r in rows],[("250万円","土地350㎡")]*2)

    async def test_livable_mansion_heading_and_storage(self):
        url = "https://www.livable.co.jp/bukken-all/?mode=image"
        card = ('<div class="Card_buiPropertyListCard__test">'
                '<a href="/mansion/C1234567/"></a>中古マンション'
                '<h2>海の丘３号棟</h2>3,298 万円 神奈川県横須賀市坂本町１丁目 '
                '<div>2LDK＋納戸×1</div>80.03m<sup>2</sup></div>')
        async def parse(html):
            rows = await discover_livable(url, fixture({url+"&page=1": html}))
            return rows[0]
        p = await parse(card)
        self.assertEqual(p["title"], "中古マンション 神奈川県横須賀市坂本町１丁目 海の丘３号棟")
        self.assertEqual(p["area_layout"], "80.03㎡ / 2LDK＋納戸×1")
        self.assertEqual(p["price"], "3,298万円")
        self.assertEqual(p["url"], "https://www.livable.co.jp/mansion/C1234567/")
        other = await parse(card.replace("/mansion/", "/kodate/").replace("中古マンション", "中古戸建"))
        self.assertNotIn("海の丘", other["title"])
        self.assertEqual(other["area_layout"], "80.03㎡ / 2LDK")
        plain = await parse(card.replace("<h2>海の丘３号棟</h2>", "").replace("＋納戸×1", ""))
        self.assertEqual(plain["title"], "中古マンション 神奈川県横須賀市坂本町１丁目")
        self.assertEqual(plain["area_layout"], "80.03㎡ / 2LDK")
