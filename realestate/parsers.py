#!/usr/bin/env python3
"""
会社別パーサー（API不使用）

各社は「物件詳細ページURLの発見（売買のみ）」だけを実装し、
共通の詳細テーブル解析 parse_detail() で 価格/所在地/面積/間取り を抽出する。
reins と同じくサイト構造に依存した決め打ち方式。サイト改装時は該当社の
discovery 関数のみ修正すればよい。
"""

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

# ── 共通ヘルパ ────────────────────────────────────────────────

RENTAL_KEYWORDS = ["月額", "/月", "円/月", "万円/月", "賃料", "家賃", "敷金", "礼金"]

def is_rental(text: str) -> bool:
    return any(kw in (text or "") for kw in RENTAL_KEYWORDS)


def norm_price(s: str) -> str:
    """価格文字列を「2,280万円」「1億2,000万円」の形に正規化。売買価格が無ければ空。"""
    if not s:
        return ""
    t = s.replace(" ", "").replace("　", "")
    m = re.search(r"\d[\d,]*(?:\.\d+)?億(?:\d[\d,]*万?)?円", t)
    if m:
        return m.group(0)
    m = re.search(r"\d[\d,]*(?:\.\d+)?万円", t)
    if m:
        return m.group(0)
    return ""


def norm_area(s: str) -> str:
    """面積文字列から「89.24㎡」を抜き出す。"""
    if not s:
        return ""
    # 「m 2」「m2」「m²」→「㎡」。全角スペースは除去するが半角スペースは残す
    # （隣接する数字が結合して誤った面積になるのを防ぐ）
    t = re.sub(r"m\s*2", "㎡", s).replace("m²", "㎡").replace("　", "")
    m = re.search(r"\d[\d,]*(?:\.\d+)?\s*㎡", t)
    return m.group(0).replace(" ", "") if m else ""


def extract_layout(s: str) -> str:
    """間取り（3LDK / ワンルーム 等）を抜き出す。該当なしは空。"""
    if not s:
        return ""
    t = s.replace(" ", "").replace("　", "")
    m = re.search(r"\d[SLDKR]{1,4}", t)
    if m:
        return m.group(0)
    if "ワンルーム" in t or t.startswith("1R"):
        return "ワンルーム"
    return ""


def extract_address(text: str) -> str:
    if not text:
        return ""
    # 都道府県付きを優先（例: 神奈川県横須賀市佐島３丁目）
    m = re.search(r"(?:[^\s、。「]{2,4}県)[^\s、。「]*?[市区町村][^\s、。「0-9]*", text)
    if m:
        return _strip_leading_separators(m.group(0).strip())
    # 県なしフォールバック（市・町のみ。「区画図」等の誤ヒットを避けるため区は使わない）
    m = re.search(r"[^\s、。「0-9]{0,6}[市町][^\s、。「0-9]*", text)
    if m and "区画" not in m.group(0) and "図" not in m.group(0):
        return _strip_leading_separators(m.group(0).strip())
    return ""


def _strip_leading_separators(s: str) -> str:
    """ラベルの区切り文字（「所在地：」の「：」等）が県名の前にマッチ範囲の先頭へ
    混入するケースを除去する。マッチ範囲は「[^除外文字]{2,4}県」のように県より前を
    非貪欲に取るため、区切り文字自体が県名の直前2〜4文字に含まれると先頭に残ってしまう。"""
    return s.lstrip("：:　 ・-－―")


def _valid_value(key: str, value: str) -> bool:
    """ヘッダー行由来のゴミ（ラベルがラベルとペアになったもの）を弾く。"""
    if not value:
        return False
    if key == "price":
        return bool(norm_price(value))
    if key in ("building_area", "land_area"):
        return bool(norm_area(value))
    if key == "layout":
        return bool(extract_layout(value))
    if key == "address":
        return any(c in value for c in "県市区町村")
    if key == "type":
        return any(k in value for k in ("戸建", "マンション", "土地", "一戸建"))
    return True


# ラベル → 内部キー
_LABELS = {
    "price":         ["価格", "販売価格", "物件価格"],
    "address":       ["所在地", "住所", "住　所"],
    "layout":        ["間取り", "間取"],
    "building_area": ["建物面積"],
    "land_area":     ["土地面積", "地積"],
    "type":          ["物件種目", "種目", "種別"],
}


def _label_key(label: str):
    label = (label or "").strip()
    for key, names in _LABELS.items():
        if any(label == n or label.startswith(n) for n in names):
            return key
    return None


_NON_PRICE_ROWS = ["手数料", "管理費", "修繕積立"]
_SOLD_KEYWORDS = ["既に成約されました", "成約済みです"]


def _is_sold(soup) -> bool:
    """成約済みページか。価格が消え、本文の別の「〜万円」を拾ってしまうのを防ぐ。"""
    t = soup.get_text(" ", strip=True)
    return any(k in t for k in _SOLD_KEYWORDS)


def parse_detail(html: str, url: str, hints: dict = None) -> dict:
    """詳細ページHTMLから物件情報を抽出。hints で discovery 側の補完値を渡せる。"""
    hints = hints or {}
    soup = BeautifulSoup(html, "html.parser")
    rehouse_unit = url.startswith("https://www.rehouse.co.jp/buy/mansion/bkdetail/")
    rehouse_new = url.startswith("https://www.rehouse.co.jp/buy/s_kodate/bkdetail/")

    fields = {}
    # 加藤不動産の売マンション。空欄の隣にあるバルコニー面積を拾わない。
    if url.startswith("https://www.katou-fudousan.com/estate/ebm/"):
        for heading in soup.select("tr > th"):
            label = heading.get_text(strip=True)
            value = heading.find_next_sibling(["th", "td"])
            if not value or value.name != "td":
                continue
            text = value.get_text(" ", strip=True)
            if label == "専有面積" and not fields.get("unit_area"):
                fields["unit_area"] = norm_area(text)
            if label == "建物名" and text and not text.startswith(("=", "+", "-", "@")):
                fields.setdefault("building_name", text)

    price_label_seen = False  # 価格欄はあるが値が「ご成約」「商談中」等で価格でないケースの検知用
    # テーブルの (ラベル, 値) ペアを収集（同一 tr 内で隣接セルをペア化）
    # 値がその key として妥当なもののみ採用（ヘッダー行のゴミを排除）
    trs = soup.find_all("tr")
    for n, tr in enumerate(trs):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        cells = [c for c in cells if c]
        for i in range(0, len(cells) - 1, 2):
            if rehouse_unit and cells[i] == "専有面積" and not fields.get("unit_area"):
                fields["unit_area"] = norm_area(cells[i + 1])
            key = _label_key(cells[i])
            if key and key not in fields and _valid_value(key, cells[i + 1]):
                fields[key] = cells[i + 1]
        # 見出し行（全セル th）の直下に値の行が並ぶ縦並びの表（加藤不動産の概要表など）
        heads = tr.find_all(["th", "td"])
        if heads and all(c.name == "th" for c in heads) and n + 1 < len(trs):
            vals = trs[n + 1].find_all(["th", "td"])
            if len(vals) == len(heads) and all(c.name == "td" for c in vals):
                for h, v in zip(heads, vals):
                    key = _label_key(h.get_text(" ", strip=True))
                    val = v.get_text(" ", strip=True)
                    if key == "price":
                        price_label_seen = True
                    if key and key not in fields and _valid_value(key, val):
                        fields[key] = val

    # 価格
    price = norm_price(fields.get("price", "")) or norm_price(hints.get("price_hint", ""))
    if not price and not price_label_seen and not _is_sold(soup):
        # 本文からの拾い上げ。仲介手数料（「3.00% ＋ 0.6万円」）等を価格と誤認しないよう除く
        for tr in trs:
            if any(k in tr.get_text() for k in _NON_PRICE_ROWS):
                tr.decompose()
        price = norm_price(soup.get_text(" ", strip=True))

    # 賃貸除外
    if is_rental(fields.get("price", "") + " " + hints.get("price_hint", "")):
        return {}

    # 面積・間取り（建物面積を優先、無ければ土地面積）
    area = norm_area(fields.get("building_area", "")) or norm_area(fields.get("land_area", ""))
    if fields.get("unit_area"):
        area = "専有" + fields["unit_area"]
    layout = extract_layout(fields.get("layout", ""))
    area_layout = " / ".join(x for x in [area, layout] if x)

    # 所在地（テーブル → h1/h2 や本文から補完）
    address = fields.get("address", "").strip()
    if rehouse_unit or rehouse_new or url.startswith("https://www.rehouse.co.jp/buy/kodate/bkdetail/"):
        address = re.sub(r"\s+GoogleMaps$", "", address)
    if not address:
        for h in soup.find_all(["h1", "h2"]):
            address = extract_address(h.get_text(" ", strip=True))
            if address:
                break

    # タイトル（種別＋所在地 を優先。無ければ h1、最後に所在地）
    title = hints.get("title_hint", "").strip()
    if not title and address:
        title = fields.get("building_name", "")
    # 新築分譲は同一住所・価格・建物面積でも号棟が異なる。
    if (rehouse_unit or rehouse_new) and not title and address:
        name = _text(soup.select_one('h1[class*="__building-name"]'))
        if name and not name.startswith(("=", "+", "-", "@")):
            title = name
    if not title:
        ptype = fields.get("type", "").replace(" ", "")
        if ptype and address:
            title = f"{ptype} {address}"
        elif address:
            title = address
    if not title:
        for h in soup.find_all(["h1", "h2"]):
            t = h.get_text(" ", strip=True)
            if t:
                title = t[:60]
                break

    if not (title or address):
        return {}

    return {
        "title": title,
        "price": price,
        "address": address,
        "area_layout": area_layout,
        "url": url,
    }


# ── 会社別 discovery ──────────────────────────────────────────
# 各 discovery は async def f(homepage_url, fetch) -> list[{url, price_hint, title_hint}]
# fetch(url) は HTML文字列 or None を返す非同期関数。

async def discover_katou(homepage_url, fetch):
    """加藤不動産: /buy の /estate/eb*（売買）リンクを収集。er* は賃貸なので除外。"""
    html = await fetch(urljoin(homepage_url, "/buy"))
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        full = urljoin(homepage_url, a["href"])
        # 売買のみ: /estate/eb...  （賃貸 /estate/er... は除外）
        if not re.search(r"/estate/eb[a-z]/", full):
            continue
        if full in seen:
            continue
        seen.add(full)
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        out.append({
            "url": full,
            "price_hint": norm_price(txt),
            "title_hint": "",
        })
    return out


async def discover_saito(homepage_url, fetch):
    """サイトウ住宅: 売買カテゴリ配下の detail-* を収集。"""
    cats = ["/kodate/", "/mansion/", "/uri-tochi/"]  # 一戸建て・マンション・売土地（賃貸/貸土地は除外）
    out, seen = [], set()
    for cat in cats:
        for path in (cat, cat + "kanagawa/"):
            html = await fetch(urljoin(homepage_url, path))
            if not html:
                continue
            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                full = urljoin(homepage_url, a["href"])
                if "/detail-" not in full:
                    continue
                full = full.split("#")[0]
                if full in seen:
                    continue
                seen.add(full)
                out.append({"url": full, "price_hint": "", "title_hint": ""})
    return out


async def discover_marufuji(homepage_url, fetch):
    """マルフジ住宅: 自社・旧掲載先の物件詳細を収集。"""
    html = await fetch(homepage_url)
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        # 広告・賃貸も同じ詳細URL形式。売買物件の「賃貸中」は除外しない。
        card = a.find_parent("div", class_="item")
        if card and card.find("img", alt=["広告", "賃貸"], recursive=False):
            continue
        full = urljoin(homepage_url, a["href"])
        part = urlsplit(full)
        host = (part.hostname or "").removeprefix("www.")
        if part.scheme not in ("https", "http") or not (
            (host == "miurahanto.com" and part.path.startswith("/detail/marufuji/"))
            or (host == "tochi.marufuji.info" and part.path.startswith("/detail/"))
        ) or not part.path.endswith(".html"):
            continue
        full = full.split("#")[0]
        if not full:
            continue
        if full in seen:
            continue
        item = {"url": full, "price_hint": "", "title_hint": ""}
        # 詳細ホストが停止しても、売買一覧の本文で確認できる物件は取得する。
        # 画像altには他物件の地名が残るため使用しない。
        if card:
            body = card.get_text(" ", strip=True)
            if re.search(r"成約済|売約済|販売終了|価格\s*[:：]\s*[-－ー]{2,}", body):
                continue
            price = re.search(r"価格\s*[:：]\s*((?:\d+億)?[\d,]+万円|\d+億円)(?=\s|$)", body)
            address = re.search(r"(神奈川県(?:三浦市|横須賀市)\S+?)\s*(?=土地面積?|専有面積|建物面積|\s|$)", body)
            area = re.search(r"(土地面積?|専有面積|建物面積)\s*[:：]\s*([\d,.]+㎡)", body)
            if price and address and not is_rental(body):
                item.update(title=address[1], address=address[1], price=price[1],
                            area_layout=(area[1] + ":" + area[2]) if area else "")
        seen.add(full)
        out.append(item)
    return out


_PROP_TYPES = ["中古マンション", "新築マンション", "中古一戸建て", "新築一戸建て",
               "中古戸建", "新築戸建", "売地", "土地", "マンション", "一戸建て", "戸建"]

def _detect_type(text: str) -> str:
    for t in _PROP_TYPES:
        if t in text:
            return t
    return ""


async def discover_livable(homepage_url, fetch):
    """東急リバブル: 検索結果カードから直接抽出（詳細ページ不要・売買のみ）。
    設定URLから賃貸(chintai-*)を除いた売買URLに変換し、ページ送りで全件収集する。"""
    m = re.search(r"conditions-type=([^/]+)", homepage_url)
    if m:
        kounyu = [t for t in m.group(1).split(",") if t.startswith("kounyu")]
        if kounyu:
            homepage_url = re.sub(r"conditions-type=[^/]+",
                                  "conditions-type=" + ",".join(kounyu), homepage_url)
    if "mode=image" not in homepage_url:
        homepage_url += ("&" if "?" in homepage_url else "?") + "mode=image"

    out, seen = [], set()
    for page in range(1, 16):
        url = homepage_url + f"&page={page}"
        html = await fetch(url)
        if not html:
            break
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.find_all("div", class_=re.compile("PropertyListCard"))
        if not cards:
            break
        added = 0
        for card in cards:
            # 物件詳細ページ /{mansion|kodate|tochi}/{ID}/ を優先（無ければ問い合わせページ）
            a = card.find("a", href=re.compile(r"/(mansion|kodate|tochi)/[A-Z0-9]{6,}/"))
            if not a:
                a = card.find("a", href=re.compile(r"/kounyu/inquiry/[A-Z0-9]+/"))
            if not a:
                continue
            purl = urljoin(url, a["href"]).split("?")[0]
            if purl in seen:
                continue
            seen.add(purl)
            text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
            if is_rental(text):
                continue
            price = norm_price(text)
            address = extract_address(text)
            layout = extract_layout(text)
            area = norm_area(text)
            ptype = _detect_type(text)
            title = " ".join(x for x in [ptype, address] if x) or (a.get("title") or "")[:40]
            # 東急の区分は同じ町名の別棟を区別し、明記された納戸数も残す。
            if urlsplit(purl).path.startswith("/mansion/"):
                name = _text(card.find("h2"))
                if ptype and address and name and name not in title:
                    title += " " + name
                if layout:
                    storage = re.search(r"(?<![0-9])" + re.escape(layout) + r"[＋+]納戸×[0-9]+", text)
                    if storage:
                        layout = storage.group()
            out.append({
                "url": purl,
                "title": title,
                "price": price,
                "address": address,
                "area_layout": " / ".join(x for x in [area, layout] if x),
            })
            added += 1
        if added == 0:
            break
    return out


class ConfirmedEmpty(list):
    """サイトが検索結果0件と明示。取得エラーの空リストとは区別する。"""


async def discover_rehouse(homepage_url, fetch):
    """三井のリハウス: キーワード検索結果から /buy/*/bkdetail/*/ を収集（ページ送り対応）。"""
    base = homepage_url.split("&page=")[0]
    out, seen = [], set()
    for page in range(1, 16):
        url = base + (f"&page={page}" if "?" in base else f"?page={page}")
        html = await fetch(url)
        if not html:
            break
        # 0件でも別地域のおすすめ物件が下部に表示される。
        soup = BeautifulSoup(html, "html.parser")
        empty = soup.select_one(".property-index-no-result-title")
        if empty and "ご指定の条件に一致する物件は見つかりませんでした" in re.sub(
                r"\s+", "", empty.get_text(strip=True)):
            return out if out else ConfirmedEmpty()
        found = re.findall(r"/buy/[a-z_]+/bkdetail/[A-Z0-9]+/", html)
        new = 0
        for path in dict.fromkeys(found):
            full = urljoin(url, path)
            if full in seen:
                continue
            seen.add(full)
            out.append({"url": full, "price_hint": "", "title_hint": ""})
            new += 1
        if new == 0:
            break
    return out


async def discover_smtrc(homepage_url, fetch):
    """三井住友トラスト不動産: キーワード検索結果のカード（block_list）から直接抽出。
    以前は AI 抽出に任せていたが、物件URLを取りこぼす回が多く、URL無しの行は
    重複判定もできないため同じ物件が毎回「新着」としてLINEに流れていた。
    URL は既存行と一致させるため一覧のhrefそのまま（&pageId=D010 付き）を使う。"""
    base = re.sub(r"&page=\d+", "", homepage_url)
    out, seen = [], set()
    for page in range(1, 11):
        url = base + (f"&page={page}" if page > 1 else "")
        html = await fetch(url)
        if not html:
            break
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.find_all("div", class_="block_list")
        # トラストのゼロ件表示は他のエラーと同じ枠。専用文言がある場合だけ確定する。
        notice = soup.select_one("#main > .err > p.caption")
        if not cards and notice and notice.get_text(strip=True) == "検索条件に一致する物件が存在しません。":
            return out if out else ConfirmedEmpty()
        added = 0
        for card in cards:
            a = card.find("a", href=re.compile(r"/detail/CompareDetails\?propertyCode="))
            if not a:
                continue
            purl = urljoin(url, a["href"])
            if purl in seen:
                continue
            seen.add(purl)
            spec = {}
            for unit in card.find_all("div", class_="spec_unit"):
                ut, ud = unit.find("div", class_="ut"), unit.find("div", class_="ud")
                if ut and ud:
                    spec[ut.get_text(strip=True)] = re.sub(r"\s+", " ", ud.get_text(" ", strip=True))
            icon = card.find("div", class_="bukken_icon")
            ptype = icon.get_text(strip=True) if icon else ""
            name = a.get_text(strip=True)
            # 土地・戸建は物件名が所在地そのもの。マンションは「所在地」欄がある。
            address = spec.get("所在地") or name
            area = norm_area(spec.get("専有面積") or spec.get("面積") or spec.get("土地面積") or "")
            out.append({
                "url": purl,
                "title": " ".join(x for x in [ptype, name] if x),
                "price": norm_price(spec.get("価格", "")),
                "address": address,
                "area_layout": " / ".join(x for x in [area, spec.get("間取り", "")] if x),
            })
            added += 1
        # 1ページ30件。満杯でなければ最終ページ（同じページの再表示なら added=0 で止まる）
        if added < 30:
            break
    return out


# 三浦市・横須賀市の地元4社。会社所在地・最寄駅ではなく物件所在地で判定する。
_LOCAL_ADDRESS = re.compile(r"^(?:神奈川県)?(?:三浦市|横須賀市)")
_CLOSED = re.compile(r"成約済|契約済|販売終了")


def is_closed_title(title):
    return bool(_CLOSED.search(title))


def _text(tag):
    return tag.get_text(" ", strip=True) if tag else ""


def _local_item(url, title, address, price, areas, layout=""):
    address = re.sub(r"\s+", "", address)
    if not _LOCAL_ADDRESS.match(address) or not title:
        return None
    sizes = [label + size for label, value in areas if (size := norm_area(value))]
    if layout:
        sizes.append(layout)
    return dict(url=url, title=title, address=address, price=norm_price(price),
                area_layout=" / ".join(sizes))


async def _local_pages(url, fetch, next_link):
    seen = set()
    while url and url not in seen:
        seen.add(url)
        html = await fetch(url)
        if not html:
            return
        soup = BeautifulSoup(html, "html.parser")
        yield url, soup
        link = next_link(soup)
        url = urljoin(url, link["href"]) if link else None


def _next_link(soup):
    return soup.select_one('a[rel~="next"][href]') or soup.find(
        "a", href=True, string=lambda t: t and t.strip() in ("次へ", "次のページ"))


async def discover_iwano(homepage_url, fetch):
    out, seen = [], set()
    def next_page(soup):
        return soup.select_one(".webgene-pagination .selected + li a[href]")
    async for page, soup in _local_pages(homepage_url, fetch, next_page):
        for card in soup.select("article.webgene-item"):
            if not card.find("p", string="売買"):
                continue
            link = card.select_one('a[href*="property-detail?"]')
            if not link:
                continue
            match = re.search(r"[?&]wgds=(property-\d+)(?:&|$)", link["href"])
            if not match or match[1] in seen:
                continue
            seen.add(match[1])
            url = urljoin(page, "/property-detail?wgds=" + match[1])
            html = await fetch(url)
            if not html:
                continue
            detail = BeautifulSoup(html, "html.parser")
            fields = {_text(e.find("h3")): _text(e.find("p")) for e in detail.select(".property-block")}
            title = _text(card.find("h3"))
            kind = next((_text(p) for p in card.select("p") if _text(p) in ("土地","戸建て","マンション")), "")
            address = fields.get("所在地") or fields.get("住所") or ""
            if not address:
                # 編集記事の見出しでは市と町名が隣の行に分かれることがある。
                headings = "".join(_text(h) for h in detail.select(".article-body h1, .article-body h2"))
                address_match = re.search(r"(?:神奈川県)?(?:三浦市|横須賀市)[一-龥ぁ-んァ-ンヶ々ー０-９0-9丁目－-]*", headings)
                if address_match:
                    address = re.split(r"借地権|中古|古家|売地|土地面積|売土地|戸建|売家|平屋", address_match[0])[0]
            if not _LOCAL_ADDRESS.match(address):
                # 住所は一覧カード本文内の明示された市名・町名だけを使う。
                m = re.search(r"(?:三浦市|横須賀市)[一-龥ヶ々０-９0-9丁目－-]*", _text(card.find("h3"))+" "+_text(card.select_one("h3 + p")))
                address = re.split(r"売地|土地|中古|借地|戸建",m[0])[0] if m else ""
            item = _local_item(url, (kind+" "+title).strip(), address, fields.get("価格",""),
                               [(k[:2],fields.get(k,"")) for k in ("建物面積","土地面積","専有面積")], fields.get("間取り",""))
            if item:
                out.append(item)
    return out


async def discover_sankyo(homepage_url, fetch):
    out = []
    async for page, soup in _local_pages(homepage_url, fetch, _next_link):
        for card in soup.select(".main-item"):
            link = card.select_one(".bk-title a[href]")
            if not link:
                continue
            fields = {_text(d.find("dt")):_text(d.find("dd")) for d in card.select("dl")}
            title = _text(card.select_one(".crui_name")) + " " + _text(link)
            item = _local_item(urljoin(page,link["href"]),title,_text(card.select_one(".ad-kotu .ad")),
                               fields.get("価格",""), [(k[:2],fields.get(k,"")) for k in ("土地面積","建物面積","専有面積")],
                               fields.get("間取り",""))
            if item:
                out.append(item)
    return out


async def discover_usui(homepage_url, fetch):
    out = []
    for category, kind in (("uri-tochi","土地"), ("kodate","戸建"), ("mansion","区分")):
        start = urljoin(homepage_url, f"/{category}/kanagawa/result/")
        async for page, soup in _local_pages(start, fetch, _next_link):
            for card in soup.select(".article-object"):
                link = card.select_one(".object-name a[href]")
                addr = card.select_one("td.cell1")
                if not link or not addr:
                    continue
                address = list(addr.stripped_strings)[-1] if addr.get_text(strip=True) else ""
                price = "".join(_text(e) for e in card.select(".cell3 .price"))
                col = card.select_one(".cell5" if kind=="区分" else ".cell4")
                values = list(col.stripped_strings) if col else []
                area_names = {"土地":["土地"], "戸建":["建物","土地"], "区分":["専有"]}[kind]
                areas = zip(area_names, values if kind=="土地" else values[1:])
                item = _local_item(urljoin(page,link["href"]),kind+" "+_text(link),address,price,areas,
                                   values[0] if kind!="土地" and values else "")
                if item:
                    out.append(item)
    return out


async def discover_dream(homepage_url, fetch):
    html = await fetch(homepage_url)
    if not html:
        return []
    soup = BeautifulSoup(html,"html.parser")
    out, seen = [], set()
    for link in soup.select("a[href]"):
        url = urljoin(homepage_url,link["href"]).split("#")[0].split("?")[0]
        if urlsplit(url).hostname != urlsplit(homepage_url).hostname:
            continue
        title = _text(link) or link.get("title", "").strip()
        if not title and link.find("img"):
            title = link.find("img").get("alt","").strip()
        if not re.search(r"/buy_list/page_\d+\.html$",url) or not title or title=="詳細はこちら" or url in seen:
            continue
        # 物件名と詳細リンクが同じURLを指す最小の物件カード内に限定する。
        for card in link.parents:
            lines = [re.sub(r"[：:]$", "", line).strip() for line in card.stripped_strings]
            if "所在地" not in lines or "販売価格" not in lines:
                continue
            links = {urljoin(homepage_url,a["href"]).split("#")[0].split("?")[0] for a in card.select("a[href]")
                     if re.search(r"page_\d+\.html",a["href"])}
            if links != {url}:
                break
            labels = {"販売価格","所在地","交通","建物面積","敷地面積","専有面積","間取り","詳細はこちら"}
            fields = {}
            field = ""
            for line in lines:
                if line in labels:
                    field = line
                    fields[field] = ""
                elif field:
                    fields[field] += line
            # ドリームは建物面積欄に「専有部分：（登記）…㎡」と載せることがある。
            if fields.get("建物面積", "").startswith("専有部分"):
                unit = fields.pop("建物面積")
                if not norm_area(fields.get("専有面積", "")):
                    fields["専有面積"] = unit
            if "中古マンション" in lines and "マンション" not in title:
                title = "中古マンション " + title
            item = _local_item(url,title,fields.get("所在地",""),fields.get("販売価格",""),
                               [(k,fields.get(field,"")) for k,field in (("建物","建物面積"),("土地","敷地面積"),("専有","専有面積"))],
                               fields.get("間取り",""))
            if item:
                out.append(item)
            seen.add(url)
            break
    return out


# 会社名 → discovery 関数
PARSERS = {
    "いわの不動産": discover_iwano,
    "ドリームプランニング": discover_dream,
    "臼井不動産": discover_usui,
    "三協ハウジング": discover_sankyo,
    "加藤不動産": discover_katou,
    "サイトウ住宅": discover_saito,
    "マルフジ住宅": discover_marufuji,
    "東急リバブル": discover_livable,
    "三井のリハウス": discover_rehouse,
    "三井住友トラスト": discover_smtrc,
}
