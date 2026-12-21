#!/usr/bin/env python3
"""REINS 売買物件 全自動スクレイパー → Google Docs"""

import asyncio
import base64
import json
import os
import re
import shutil
import sys
import time
import uuid
from datetime import datetime

import requests
from drawing_name import read_drawing_name
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from playwright.async_api import async_playwright, TimeoutError as PWTimeout
try:
    from pywebpush import webpush, WebPushException
except ImportError:
    webpush = None
    WebPushException = Exception

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), ".env"))

LOGIN_URL        = "https://system.reins.jp/login/main/KG/GKG001200"
USER_ID          = os.getenv("REINS_USER_ID")
PASSWORD         = os.getenv("REINS_PASSWORD")
CONDITION        = os.getenv("REINS_CONDITION", "三浦")  # キャッシュ/シートの区分キー（単一）
# 検索対象に含める保存条件のキーワード（カンマ区切り）。既定は CONDITION のみ。
# 例: REINS_CONDITIONS=三浦,秋谷 で「三浦」「秋谷」を含む保存条件を全て巡回。
# 取得物件はすべて CONDITION（三浦）の同一シート/フォルダにまとめて記録する。
CONDITION_KEYWORDS = [k.strip() for k in
                      os.getenv("REINS_CONDITIONS", CONDITION).split(",") if k.strip()]
GAS_URL          = os.getenv("GAS_URL")
HEADLESS             = os.getenv("HEADLESS", "false").lower() == "true"
ENABLE_DOWNLOADS     = os.getenv("ENABLE_DOWNLOADS", "true").lower() == "true"
TEST_LIMIT           = int(os.getenv("TEST_LIMIT", "0"))  # 0=無制限、N=N件でストップ
LINE_CHANNEL_TOKEN   = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_USER_ID         = os.getenv("LINE_USER_ID", "")
# 通知の宛先。LINE_TO を指定するとそこへ push（グループIDや別ユーザーID）。
# 未指定なら従来通り自分（LINE_USER_ID）へ。条件ごとに宛先を変えたい時は
# run_adachi.sh のように LINE_TO を渡して同じスクレイパーを別条件で走らせる。
LINE_TARGET          = os.getenv("LINE_TO", "").strip() or LINE_USER_ID
# 新着通知に図面そのもの（Driveサムネイルの画像）を続けて送るか。0 で従来どおりリンクのみ。
# 物件名をタップしなくても LINE 上で図面が読めるようにするための機能。
LINE_SEND_IMAGES     = os.getenv("REINS_LINE_IMAGES", "1").strip() != "0"
# 1回の新着通知で送る図面画像の上限（多すぎるとトークが流れるため）。
LINE_IMAGES_MAX      = int(os.getenv("REINS_LINE_IMAGES_MAX", "10"))

CACHE_FILE = os.path.join(os.path.dirname(__file__), "cache.json")

# PWA(reins.html) アプリアイコンのバッジ表示用（Web Push）。
_VAPID_PRIVATE_KEY_FILE = os.getenv("VAPID_PRIVATE_KEY_FILE", "vapid_private.pem")
VAPID_PRIVATE_KEY_PATH  = os.path.join(os.path.dirname(__file__), _VAPID_PRIVATE_KEY_FILE)
VAPID_SUBJECT            = os.getenv("VAPID_SUBJECT", "")


def wait_for_network(max_wait=180, host="script.google.com"):
    """名前解決できるまで待つ。復帰しなければ False。"""
    import socket
    import time as _time
    for i in range(0, max_wait, 10):
        try:
            socket.getaddrinfo(host, 443)
            if i:
                print(f"🌐 ネットワーク復帰を確認（{i}秒待機）")
            return True
        except socket.gaierror:
            if not i:
                print(f"🌐 ネットワーク未接続。最大{max_wait}秒待ちます…")
            _time.sleep(10)
    return False


# 制御シートに巡回完了を書き込むためのトークン（reins/Code.gs の SCRAPE_DONE_TOKEN と一致）
SCRAPE_DONE_TOKEN = os.getenv("REINS_SCRAPE_DONE_TOKEN", "")
# 物件データ読み出し用トークン（reins/Code.gs の READ_TOKEN と一致させる）
READ_TOKEN = os.getenv("REINS_READ_TOKEN", "")


def record_last_run(result_text):
    """最終巡回日時と結果を制御シートに記録（新着ゼロでも巡回した事実を残す）。
    従来は trigger_watch.py（PWAの「今すぐ巡回」経由）でしか記録しておらず、
    launchd の定期巡回では最終巡回日時が更新されないままだった。"""
    if not GAS_URL:
        print(f"⚠️ 制御シート記録なし（未設定）: {result_text}")
        return
    try:
        response = requests.get(GAS_URL, params={
            "action": "markScrape", "token": SCRAPE_DONE_TOKEN,
            "phase": "done", "result": result_text}, timeout=20)
        if response.status_code != 200:
            print(f"⚠️ 制御シート記録未確認 HTTP {response.status_code}: {result_text}")
            return
        data = response.json()
        if not isinstance(data, dict) or data.get("ok") is not True or data.get("error"):
            print(f"⚠️ 制御シート記録未確認（成功応答なし）: {result_text}")
            return
        print(f"🕒 最終巡回を記録: {result_text}")
    except Exception as e:
        # 例外文はトークン付きURLを含み得る。送信結果だけは巡回ログに残す。
        print(f"⚠️ 制御シート記録未確認 {type(e).__name__}: {result_text}")


def send_web_push(new_count):
    """新着件数をアプリアイコンのバッジに反映するため、登録済みの全端末へ Web Push を送る。
    LINE通知とは独立（LINE_CHANNEL_TOKEN 等は不要）。GAS未設定/鍵未生成なら黙って何もしない。"""
    if webpush is None or new_count <= 0 or not GAS_URL:
        return
    if not os.path.exists(VAPID_PRIVATE_KEY_PATH):
        return
    try:
        res = requests.get(GAS_URL, params={"action": "pushSubscriptions",
                                            "token": READ_TOKEN}, timeout=15)
        subs = res.json()
    except Exception as e:
        print(f"⚠️  Push購読者取得エラー: {e}")
        return
    if not subs:
        return

    payload = json.dumps({
        "title": "REINS仕入れ",
        "body": f"新着 {new_count}件",
        "count": new_count,
    })
    sent, expired = 0, 0
    for sub in subs:
        try:
            webpush(
                subscription_info=sub,
                data=payload,
                vapid_private_key=VAPID_PRIVATE_KEY_PATH,
                vapid_claims={"sub": VAPID_SUBJECT},
                timeout=10,
            )
            sent += 1
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            if code in (404, 410):  # 購読が失効（アプリ削除・通知拒否など）→ GAS側の登録も消す
                expired += 1
                try:
                    requests.post(GAS_URL, json={"action": "pushUnsubscribe",
                                                  "endpoint": sub.get("endpoint", "")}, timeout=10)
                except Exception:
                    pass
            else:
                print(f"⚠️  Push送信エラー: {e}")
    print(f"🔔 バッジPush送信完了（{sent}件" + (f"・失効{expired}件を解除" if expired else "") + "）")


def send_line_notify(message):
    return _push_messages([{"type": "text", "text": message}])


def _walk_minutes(p):
    """物件の駅徒歩分を int で返す。取れなければ None（=確認不可）。"""
    w = p.get("walkMinutes")
    if w is None or str(w).strip() == "":
        return None
    try:
        return int(str(w).strip())
    except (ValueError, TypeError):
        return None


# 足立区の優先駅（LINE通知で ◎ を付ける）。徒歩フィルタとは独立。
ADACHI_PRIORITY_STATIONS = {
    "北千住", "五反野", "梅島", "西新井", "江北", "青井", "六町", "綾瀬", "北綾瀬",
}


def _station_name(p):
    """物件の駅名を返す（末尾の「駅」は除去）。取れなければ ""。"""
    st = p.get("station")
    if not st:
        return ""
    return str(st).strip().rstrip("駅").strip()


def _tsubo_by_land_area(p):
    """価格 ÷ 土地面積 を 万円/坪 に換算して返す（1坪 = 3.3058㎡）。取れなければ None。"""
    try:
        price = float(str(p.get("price", "")).replace(",", "").strip())
        land  = float(str(p.get("landArea", "")).replace(",", "").strip())
    except (ValueError, TypeError):
        return None
    if price > 0 and land > 0:
        return round(price / land * 3.3058, 1)
    return None


def _land_tsubo_for_notify(p):
    """LINE通知の坪単価フィルタ／ラベル用の坪単価（万円/坪）。取れなければ None（=確認不可）。
    戸建は必ず「価格 ÷ 土地面積」で評価する（REINS表示の坪単価＝建物条件込みの値は使わない）。
    土地はREINS表示の坪単価（tsuboPrice）を使い、無ければ「価格 ÷ 土地面積」で代用。"""
    ptype = p.get("propertyType")
    if ptype == "戸建":
        return _tsubo_by_land_area(p)
    if ptype == "土地":
        v = p.get("tsuboPrice")
        if v is not None and str(v).strip() != "":
            try:
                fv = float(str(v).replace(",", "").strip())
                if fv > 0:
                    return fv
            except (ValueError, TypeError):
                pass
        return _tsubo_by_land_area(p)
    return None


def _drive_file_id(drive_url):
    """Drive の共有URL（/d/<id>/view）から fileId を取り出す。取れなければ None。"""
    if not drive_url:
        return None
    m = re.search(r'/d/([^/?]+)', drive_url)
    return m.group(1) if m else None


def _drive_image_url(file_id, width):
    """Drive のサムネイル画像の直リンク。
    drive.google.com/thumbnail?id= は 302 で lh3 に飛ぶため、LINE には
    リダイレクト無しで image/png を返す lh3 の直リンクを渡す。
    PDF（図面）でも1ページ目の画像が返る。ファイルは
    uploadFileToDrive で ANYONE_WITH_LINK 公開済みなので LINE 側から取得できる。"""
    return f"https://lh3.googleusercontent.com/d/{file_id}=w{width}"


def _image_ready(url):
    """LINE に渡す前にサムネイルが生成済みか確認する。
    アップロード直後はサムネイル未生成で 404 のことがあり、そのまま送ると
    LINE 側で「画像を読み込めません」になるため、生成前の分は送らない。"""
    try:
        r = requests.head(url, timeout=10, allow_redirects=True)
        return r.status_code == 200 and r.headers.get("Content-Type", "").startswith("image/")
    except Exception:
        return False


def _push_messages(messages):
    """分割ごとに同じキーと内容で再試行。API受付と端末到達は区別する。"""
    if not LINE_CHANNEL_TOKEN or not LINE_TARGET:
        return "未送信（未設定）"
    if not messages:
        return "対象なし"
    batches = (len(messages) + 4) // 5
    for batch, offset in enumerate(range(0, len(messages), 5)):
        headers = {
            "Authorization": f"Bearer {LINE_CHANNEL_TOKEN}",
            "Content-Type": "application/json",
            "X-Line-Retry-Key": str(uuid.uuid4()),
        }
        payload = {"to": LINE_TARGET, "messages": messages[offset:offset + 5]}
        for attempt in range(3):
            if attempt:
                time.sleep(2 ** attempt)
            try:
                response = requests.post(
                    "https://api.line.me/v2/bot/message/push",
                    headers=headers, json=payload, timeout=15, allow_redirects=False,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                reason = f"受付不明 {type(exc).__name__}"
                if attempt < 2:
                    continue
            except requests.RequestException as exc:
                reason = f"受付不明 {type(exc).__name__}"
            else:
                status = response.status_code
                if status == 200 or (status == 409 and response.headers.get("x-line-accepted-request-id")):
                    print(f"LINE API受付 {batch+1}/{batches} HTTP {status} 試行{attempt+1}回")
                    break
                if 500 <= status < 600 and attempt < 2:
                    continue
                # 先のタイムアウト・5xxで受理された可能性は、後続の4xxでは否定できない。
                rejected = attempt == 0 and 400 <= status < 500 and status != 409
                reason = ("受付失敗" if rejected else "受付不明") + f" HTTP {status}"
            # 一覧が届かなかった場合、残りの図面だけを送らない。
            if batch:
                result = f"一部受付（一覧API受付済・受付確認{batch}/{batches}、{batch+1}通目{reason}）"
            else:
                result = f"{reason}（受付確認0/{batches}）"
            print(f"⚠️ LINE {result}")
            return result
    return f"API受付済 {batches}/{batches}"


def _drawing_image_messages(new_props):
    """新着物件の図面を LINE の画像メッセージにして返す（Flex と同じ並び順）。
    タップせずにトーク上で図面が読め、タップすれば LINE の画像ビューアで拡大できる。"""
    messages = []
    for p in new_props:
        if len(messages) >= LINE_IMAGES_MAX:
            break
        file_id = _drive_file_id(p.get("driveUrl", ""))
        if not file_id:
            continue
        url = _drive_image_url(file_id, 1200)
        if not _image_ready(url):
            print(f"  ⚠️  図面サムネイル未生成のため画像送信をスキップ: {p.get('reinsNo', '')}")
            continue
        messages.append({
            "type": "image",
            "originalContentUrl": url,
            "previewImageUrl": _drive_image_url(file_id, 480),
        })
    return messages


def _notify_new_props(new_props, sheet_url, condition, cache, walk_label=False,
                      tsubo_label=False):
    if not LINE_CHANNEL_TOKEN or not LINE_TARGET:
        return "未送信（未設定）"

    folder_meta = cache.get(f"_folder_{condition}", {})
    folder_url  = folder_meta.get("url", "")
    folder_id   = folder_meta.get("id", "")

    body_contents = [{
        "type": "text",
        "text": f"🏠 REINS新着 {len(new_props)}件（{condition}）",
        "weight": "bold",
        "size": "md",
        "wrap": True,
    }]
    for p in new_props:
        addr      = p.get("address") or f"No.{p.get('reinsNo', '')}"
        price     = f" {p.get('price')}万円" if p.get("price") else ""
        ptype     = p.get("propertyType", "")
        ptype_s   = f" ［{ptype}］" if ptype else ""   # 住所・金額の後ろに種目（土地/戸建）を表示
        walk_s    = ""
        if walk_label:
            # 🚉 の後ろに「駅名 徒歩◯分」。優先駅は駅名に ◎ を付ける。駅名が取れなければ徒歩のみ。
            st    = _station_name(p)
            w     = _walk_minutes(p)
            parts = []
            if st:
                mark = "◎" if st in ADACHI_PRIORITY_STATIONS else ""
                parts.append(f"{mark}{st}駅")
            parts.append(f"徒歩{w}分" if w is not None else "徒歩不明")
            walk_s = " 🚉" + " ".join(parts)
        tsubo_s   = ""
        if tsubo_label:
            tp = _land_tsubo_for_notify(p)
            tsubo_s = f" 坪@{tp:g}万" if tp is not None else " 坪@不明"
        text      = f"・{addr}{price}{ptype_s}{walk_s}{tsubo_s}"
        file_id   = _drive_file_id(p.get("driveUrl", ""))
        viewer_url = (
            f"{GAS_URL}?folderId={folder_id}&fileId={file_id}"
            if file_id and folder_id and GAS_URL else None
        )
        if viewer_url:
            body_contents.append({
                "type": "box",
                "layout": "vertical",
                "action": {"type": "uri", "label": "PDF", "uri": viewer_url},
                "contents": [{
                    "type": "text",
                    "text": text,
                    "size": "sm",
                    "wrap": True,
                    "color": "#0066CC",
                }],
            })
        else:
            body_contents.append({
                "type": "text",
                "text": text,
                "size": "sm",
                "wrap": True,
                "color": "#555555",
            })

    body_contents.append({"type": "separator", "margin": "md"})

    # フォルダは GAS 図面ビューア（最終更新の降順）で開く。Drive ネイティブは名前順固定で並び順を変えられないため。
    folder_link = (
        f"{GAS_URL}?folderId={folder_id}"
        if folder_id and GAS_URL else folder_url
    )
    if folder_link:
        body_contents.append({
            "type": "button",
            "action": {"type": "uri", "label": "📁 フォルダ", "uri": folder_link},
            "style": "link",
            "height": "sm",
            "margin": "sm",
        })
    if sheet_url:
        body_contents.append({
            "type": "button",
            "action": {"type": "uri", "label": "📊 シート", "uri": sheet_url},
            "style": "link",
            "height": "sm",
        })

    flex = {
        "type": "flex",
        "altText": f"REINS新着 {len(new_props)}件（{condition}）",
        "contents": {
            "type": "bubble",
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": body_contents,
                "paddingAll": "lg",
            },
        },
    }
    try:
        messages = [flex]
        if LINE_SEND_IMAGES:
            images = _drawing_image_messages(new_props)
            if images:
                # 一覧（Flex）と同じ並び順で図面が続く旨を添える
                body_contents.insert(1, {
                    "type": "text",
                    "text": f"（図面{len(images)}枚をこの下に同じ順で送ります）",
                    "size": "xs",
                    "color": "#888888",
                    "wrap": True,
                })
            messages += images
        return _push_messages(messages)
    except Exception as e:
        print(f"⚠️  LINE通知エラー: {type(e).__name__}")
        return f"受付不明 {type(e).__name__}"


def load_cache():
    # 本体が壊れていたら .bak にフォールバック。
    # 破損を黙って {} で返すと _spreadsheet_*/_sheet_sent_* を失い、
    # シート再作成＋全件を新着として再通知してしまうため、バックアップを必ず試す。
    for path in (CACHE_FILE, CACHE_FILE + ".bak"):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                print(f"⚠️  キャッシュ読込失敗 {os.path.basename(path)}: {e}")
                continue
    return {}


def save_cache(cache):
    # アトミック保存: 一時ファイルに書き切って fsync → 直前の正本を .bak に退避 → rename で置換。
    # 書き込み途中でプロセスが落ちても cache.json が truncate されない
    # （破損→空扱い→シート再作成＋全件再通知、という事故を防ぐ）。
    tmp = CACHE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(CACHE_FILE):
        try:
            shutil.copy2(CACHE_FILE, CACHE_FILE + ".bak")
        except OSError:
            pass
    os.replace(tmp, CACHE_FILE)  # アトミック置換


# ── モーダル確実クローズ ──────────────────────────────────────
async def dismiss_dialogs(page, attempts=6):
    """表示中のモーダルを閉じる。検索ボタン等のクリックがモーダルに
    インターセプトされて 30 秒タイムアウト→実行停止するのを防ぐ。"""
    for _ in range(attempts):
        if await page.locator("[role='dialog']:visible").count() == 0:
            return True
        # OK/閉じる系ボタンがあればクリック
        for btn_text in ["OK", "はい", "確認", "閉じる", "キャンセル"]:
            close_btn = page.locator(
                f"[role='dialog'] button:has-text('{btn_text}'),"
                f".modal button:has-text('{btn_text}')"
            )
            if await close_btn.count() > 0:
                try:
                    await close_btn.first.click(timeout=1500)
                    break
                except PWTimeout:
                    pass
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(500)
    remaining = await page.locator("[role='dialog']:visible").count()
    if remaining:
        print(f"  ⚠️  モーダルが閉じきりません（残 {remaining}）")
    return remaining == 0


# ── ローディングスピナー待機 ──────────────────────────────────
async def wait_no_loading(page, timeout=15000):
    """<div class="p-loading"> オーバーレイが消えるまで待つ。残っている間に
    クリックすると pointer events を奪われて 30 秒タイムアウト→停止するため、
    クリック前に必ず呼ぶ。"""
    try:
        await page.wait_for_selector(".p-loading", state="hidden", timeout=timeout)
    except PWTimeout:
        cnt = await page.locator(".p-loading:visible").count()
        if cnt:
            print(f"  ⚠️  ローディングが消えません（残 {cnt}）")


# ── ローディングに阻まれない安全クリック ──────────────────────
async def safe_click(page, locator, timeout=10000):
    """p-loading / モーダルに阻まれても停止せず再試行するクリック。"""
    await wait_no_loading(page)
    try:
        await locator.click(timeout=timeout)
    except PWTimeout:
        # まだ阻まれている → ローディング/モーダルを片付けて短く再試行
        await wait_no_loading(page)
        await dismiss_dialogs(page)
        try:
            await locator.scroll_into_view_if_needed(timeout=5000)  # 無指定だと不可視要素で30秒ハング
        except PWTimeout:
            pass
        await locator.click(timeout=timeout)


# ── ログイン ──────────────────────────────────────────────────
async def login(page):
    print("🔑 ログイン中...")
    await page.goto(LOGIN_URL)
    try:
        await page.wait_for_load_state("networkidle", timeout=20000)
    except PWTimeout:
        pass

    # headless 環境でページの描画完了を待つ
    await page.wait_for_selector("input[type='text']", timeout=30000)

    # ユーザID・パスワード入力
    await page.locator("input[type='text']").first.fill(USER_ID)
    await page.locator("input[type='password']").first.fill(PASSWORD)

    # 「所属機構の規程及びガイドラインを遵守します」チェック
    # Bootstrap Vue のカスタムチェックボックスは label をクリックする必要がある
    await page.locator("label:has-text('所属機構')").click()

    await page.locator("button:has-text('ログイン'), input[value='ログイン']").first.click()
    await page.wait_for_load_state("domcontentloaded")
    print("✅ ログイン完了")


# ── ワンタッチ検索でキーワードにマッチする全条件テキストを列挙 ─────
async def list_conditions(page):
    """売買物件検索のワンタッチ検索から CONDITION_KEYWORDS のいずれかを含む条件を返す"""
    await page.locator("a:has-text('売買 物件検索'), button:has-text('売買 物件検索')").first.click()
    await page.wait_for_load_state("networkidle")
    try:
        await page.locator("a:has-text('検索条件を表示'), button:has-text('検索条件を表示')").first.click(timeout=5000)
        await page.wait_for_timeout(1000)
    except PWTimeout:
        return [CONDITION]

    selects_info = await page.evaluate("""
() => Array.from(document.querySelectorAll('select')).map(s => ({
    options: Array.from(s.options).map(o => ({value: o.value, text: o.text.trim()}))
}))
""")
    seen = set()
    matching = []
    for s in selects_info:
        for o in s['options']:
            if (any(kw in o['text'] for kw in CONDITION_KEYWORDS)
                    and o['value'] and o['text'] not in seen):
                matching.append(o['text'])
                seen.add(o['text'])

    # ドロップダウンを閉じる
    try:
        await page.locator("a:has-text('検索条件を表示'), button:has-text('検索条件を表示')").first.click(timeout=3000)
        await page.wait_for_timeout(300)
    except PWTimeout:
        pass

    return matching if matching else [CONDITION]


# ── ワンタッチ検索で条件を読み込み → 検索実行 ────────────────
async def search(page, condition_text):
    print(f"🔍 検索条件「{condition_text}」を読み込み中...")

    # 1. 売買物件検索ページへ遷移（既にいる場合は短いタイムアウトでスキップ）
    print("  → 売買 物件検索 をクリック")
    try:
        await page.locator("a:has-text('売買 物件検索'), button:has-text('売買 物件検索')").first.click(timeout=5000)
        await page.wait_for_load_state("networkidle")
    except PWTimeout:
        if "GBK001210" not in page.url:
            await page.goto("https://system.reins.jp/main/BK/GBK001210")
            await page.wait_for_load_state("networkidle")
    print(f"  URL: {page.url}")

    # 2. ワンタッチ検索の「検索条件を表示」をクリック（最初のもの）
    try:
        await page.locator("a:has-text('検索条件を表示'), button:has-text('検索条件を表示')").first.click(timeout=5000)
        await page.wait_for_timeout(1000)
        print("  ✅ ワンタッチ検索ドロップダウンを開きました")
    except PWTimeout:
        print("  ⚠️  検索条件を表示ボタンが見つかりません")

    # 3. 「保存した条件の選択」selectから条件を選ぶ
    matched = False
    try:
        selects_info = await page.evaluate("""
() => Array.from(document.querySelectorAll('select')).map(s => ({
    id: s.id, name: s.name,
    options: Array.from(s.options).map(o => ({value: o.value, text: o.text.trim()}))
}))
""")
        print(f"  保存条件: {len(selects_info[0]['options']) if selects_info else 0} 件")

        # condition_text に完全一致する選択肢を探して選択
        for si, s in enumerate(selects_info):
            for o in s['options']:
                if o['text'] == condition_text or condition_text in o['text']:
                    sel = page.locator("select").nth(si)
                    await sel.select_option(value=o['value'])
                    print(f"  ✅ 条件選択: {o['text']}")
                    matched = True
                    break
            if matched:
                break
    except Exception as e:
        print(f"  ⚠️  条件選択エラー: {e}")

    if not matched:
        print(f"  ⚠️  「{condition_text}」を含む条件が見つかりませんでした")

    await page.screenshot(path="debug_04_condition_selected.png")

    # 4. 「読込」ボタンをクリック → 確認モーダルを自動で閉じる
    try:
        await page.locator("button:has-text('読込'), input[value='読込']").first.click(timeout=3000)
        await page.wait_for_timeout(800)

        # 確認モーダルが出た場合は「OK」「はい」「確認」をクリック
        for btn_text in ["OK", "はい", "確認", "閉じる"]:
            try:
                ok_btn = page.locator(
                    f"[role='dialog'] button:has-text('{btn_text}'),"
                    f".modal button:has-text('{btn_text}')"
                )
                if await ok_btn.count() > 0:
                    await ok_btn.first.click(timeout=2000)
                    print(f"  ✅ モーダル「{btn_text}」をクリック")
                    await page.wait_for_timeout(500)
                    break
            except PWTimeout:
                pass

        # フォーカスをモーダル外に外すためEscも試みる
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(300)
        print("  ✅ 条件を読み込みました")
    except PWTimeout:
        print("  ⚠️  読込ボタンなし（スキップ）")

    await page.screenshot(path="debug_05_before_search.png")

    # 5. ワンタッチ検索パネルを閉じてから「検索」ボタンをクリック
    try:
        await page.wait_for_selector("[role='dialog']", state="hidden", timeout=3000)
    except PWTimeout:
        pass

    # パネルを閉じる（「検索条件を表示」を再クリックしてトグル）
    try:
        await page.locator("a:has-text('検索条件を表示'), button:has-text('検索条件を表示')").first.click(timeout=3000)
        await page.wait_for_timeout(500)
        print("  ✅ ワンタッチ検索パネルを閉じました")
    except PWTimeout:
        pass

    await page.screenshot(path="debug_05_before_search.png")

    # フォーム最下部の「検索」ボタンをスクロールして確実にクリック
    # 残存モーダルにクリックを阻まれて 30 秒詰まらないよう、先に確実に閉じる
    await dismiss_dialogs(page)
    search_btn = page.locator("button").filter(has_text=re.compile(r'^検索$')).last
    await search_btn.scroll_into_view_if_needed()
    await page.wait_for_timeout(300)
    try:
        await search_btn.click(timeout=10000)
    except PWTimeout:
        # まだモーダルに阻まれている → もう一度閉じて短いタイムアウトで再試行
        await dismiss_dialogs(page)
        await search_btn.scroll_into_view_if_needed()
        await search_btn.click(timeout=10000)

    # SPA なので URL が変わらない場合は結果の出現を待つ
    try:
        await page.wait_for_url(re.compile(r'GBK0012[2-9]|GBK001[3-9]'), timeout=8000)
    except PWTimeout:
        await page.wait_for_timeout(3000)

    print(f"✅ 検索完了 URL: {page.url}")
    await page.screenshot(path="debug_06_results.png")


# ── テーブルから物件データを抽出 ──────────────────────────────
def parse_properties(html, tab_label):
    soup = BeautifulSoup(html, "html.parser")
    properties = []

    # 結果テーブルを探す（物件番号が12桁の数字で識別）
    tables = soup.find_all("table")
    target = None
    for t in tables:
        text = t.get_text()
        if re.search(r'\d{12}', text) and ("万円" in text or "㎡" in text):
            target = t
            break
    if not target:
        return properties

    rows = target.find_all("tr")
    current = {}
    no_pattern = re.compile(r'^\d+$')

    for row in rows:
        cells = [td.get_text(separator=" ", strip=True) for td in row.find_all(["td", "th"])]
        if not cells:
            continue
        row_text = " ".join(cells)

        # 物件番号行（12桁の数字）を検出 → 新しい物件の開始
        prop_no_match = re.search(r'(\d{12})', row_text)
        if prop_no_match:
            if current:
                properties.append(current)
            current = {
                "propertyType": tab_label,
                "reinsNo": prop_no_match.group(1),
            }
            # 同じ行から可能な限り情報取得
            _extract_from_text(current, row_text)
            continue

        if current:
            _extract_from_text(current, row_text)

    if current:
        properties.append(current)

    return properties


def _building_name(text):
    match = re.search(r'(?:マンション名|建物名(?:称)?)[ \t　]*[：:\t　 ]+[ \t　]*([^\n\r\t]+)|(?:マンション名|建物名称?)\s*\n[ \t　]*([^\n\r\t]+)', text)
    if not match:
        return ""
    value = (match.group(1) or match.group(2)).strip()
    return re.split(r'\s+(?:所在地|部屋番号|所在階|専有面積|間取り)[：:\s]', value)[0].strip()


def _extract_from_text(p, text):
    name = _building_name(text)
    if name:
        p.setdefault("buildingName", name)
    # 物件種目（売土地・売地→土地 に正規化）
    type_map = {"売土地": "土地", "売地": "土地", "売一戸建": "戸建",
                "売マンション": "区分", "売外全": "アパート", "売外一": "収益物件（区分）"}
    for raw_type, normalized in type_map.items():
        if raw_type in text:
            p["propertyType"] = normalized
            break

    # 取引態様（長いものを先にマッチ）
    torihiki = re.search(r'(専属専任|専任|一般|代理)', text)
    if torihiki:
        p.setdefault("torihiki", torihiki.group(1))

    # 取引状況
    status = re.search(r'(公開中|書面による購入申(?:し込(?:み)?|込(?:み)?)(?:あり|有り|のみ)|売主都合で一時紹介停止中)', text)
    if status:
        p.setdefault("torihikiStatus", status.group(1))

    # 価格（最初の「X万円」または「X,XXX万円」）
    price = re.search(r'([\d,]+)万円', text)
    if price and "price" not in p:
        p["price"] = price.group(1).replace(",", "")

    # 用途地域
    yoto = re.search(r'(一低|二低|一中|二中|一住|二住|準住|近商|商業|準工|工業|工専|定めなし)', text)
    if yoto:
        p.setdefault("yoto", yoto.group(1))

    # 建ぺい率・容積率（個別に取得）
    percents = re.findall(r'(\d+)%', text)
    if len(percents) >= 2:
        p.setdefault("kenpei", percents[0] + "%")
        p.setdefault("yoseki", percents[1] + "%")

    # 土地面積（ラベル付きを優先、なければ最初の㎡値）
    area = re.search(r'(?:土地面積|土地|地積)\s*[：:\s]*([\d.]+)\s*㎡', text)
    if not area:
        area = re.search(r'([\d.]+)㎡', text)
    if area and "landArea" not in p:
        p["landArea"] = area.group(1)

    # ㎡単価・坪単価（㎡の直後に続く2つの小数万円値）
    unit_prices = re.search(r'[\d.]+㎡\s+([\d.]+)万円\s+([\d.]+)万円', text)
    if unit_prices:
        p.setdefault("sqmPrice", unit_prices.group(1))
        p.setdefault("tsuboPrice", unit_prices.group(2))

    # 接道状況
    setsu = re.search(r'(角地|一方|二方|三方|四方)', text)
    if setsu:
        p.setdefault("setsuDoStatus", setsu.group(1))

    # 接道１（方角＋距離、例: 北6.2m 北東2.7m）
    setsu1 = re.search(r'([北南東西][北南東西]?\s*[\d.]+\s*[mｍ])', text)
    if setsu1:
        p.setdefault("setsuDo1", setsu1.group(1).replace(" ", ""))

    # 所在地（都道府県を含む）
    addr = re.search(r'((?:東京都|神奈川県|千葉県|埼玉県|大阪府|京都府|兵庫県|\S+[都道府県])\S+)', text)
    if addr and "address" not in p:
        p["address"] = addr.group(1)

    # 路線・駅
    station = re.search(r'([^\s]+線)\s+([^\s]+駅?)', text)
    if station:
        p.setdefault("line", station.group(1))
        p.setdefault("station", station.group(2))

    # 交通（徒歩・バス）
    walk = re.search(r'徒歩\s*(\d+)分', text)
    if walk:
        p.setdefault("walkMinutes", walk.group(1))
    bus = re.search(r'バス\s*(\d+)分', text)
    if bus:
        p.setdefault("bus", f"バス{bus.group(1)}分")

    # 会社名
    company = re.search(r'((?:株式会社|（株）|\(株\)|有限会社|（有）).+?)(?:\s{2,}|\d{2,4}-|$)', text)
    if company:
        p.setdefault("company", company.group(1).strip())

    # 電話番号
    phone = re.search(r'(\d{2,4}-\d{2,4}-\d{3,4})', text)
    if phone:
        p.setdefault("phone", phone.group(1))


# ── 1タブ分を全ページスクレイプ ───────────────────────────────
async def extract_with_js(page):
    """結果一覧の行テキストを物件番号で分割して抽出（table不要）

    対象はページ全体ではなく表の行(.p-table-body-row)に限定する。
    ページ全体の innerText を見ると、表の外にある12桁の数字まで物件として
    拾ってしまう（2026-09-19: 全タブ・全エリアで 477000002754 を検出。
    価格も住所も持たない空の行で、ダウンロード時は毎回「行なし」で失敗していた）。
    ダウンロード側 download_from_list_row() が探すのも .p-table-body-row なので、
    抽出とダウンロードで同じ行を見ることになり齟齬がなくなる。
    複数タブ分の行がDOMに同居するため、表示中のタブの行だけに絞る。
    セレクタが将来変わって0件になった場合は、従来どおりページ全体にフォールバックする。
    """
    rows_text = await page.evaluate(
        """() => Array.from(document.querySelectorAll('.p-table-body-row'))
                     .filter(r => r.offsetParent !== null)
                     .map(r => r.innerText).join('\\n')"""
    )
    body_text = rows_text or await page.evaluate("() => document.body.innerText")

    # 12桁の物件番号を区切りとしてセクション分割
    sections = re.split(r'(?=\d{12})', body_text)
    properties = []
    for section in sections:
        m = re.match(r'(\d{12})', section)
        if not m:
            continue
        prop = {"reinsNo": m.group(1), "_raw": section}
        properties.append(prop)
    return properties


def _extract_detail_fields(text):
    """詳細ページテキストから各種フィールドを抽出して dict を返す"""
    result = {}

    name = _building_name(text)
    if name:
        result["buildingName"] = name

    # 商号
    for pat in [r'商\s*号\s*[：:\s]+([^\n\t　]{2,40})',
                r'((?:株式会社|㈱|（株）|\(株\)|有限会社|㈲)[^\n\t　]{1,30})']:
        m = re.search(pat, text)
        if m:
            result["shogo"] = m.group(1).strip()
            break

    # 建ぺい率（全角/半角%、ラベルと値の間に改行・スペース・記号が入っても対応）
    for pat in [r'建ぺい率\s*[：:]\s*(\d+)\s*[%％]',
                r'建蔽率\s*[：:]\s*(\d+)\s*[%％]',
                r'建ぺい率\s+(\d+)\s*[%％]',
                r'建ぺい率\D{0,30}?(\d+)\s*[%％]',
                r'建蔽率\D{0,30}?(\d+)\s*[%％]']:
        m = re.search(pat, text)
        if m:
            result["kenpei"] = m.group(1) + "%"
            break

    # 容積率
    for pat in [r'容積率\s*[：:]\s*(\d+)\s*[%％]',
                r'容積率\s+(\d+)\s*[%％]',
                r'容積率\D{0,30}?(\d+)\s*[%％]']:
        m = re.search(pat, text)
        if m:
            result["yoseki"] = m.group(1) + "%"
            break

    # ㎡単価（戸建は表示されないことがある）
    for pat in [r'㎡単価\s*[：:]\s*([\d,.]+)\s*万円',
                r'㎡単価\D{0,20}?([\d,.]+)\s*万円',
                r'平米単価\D{0,20}?([\d,.]+)\s*万円']:
        m = re.search(pat, text)
        if m:
            result["sqmPrice"] = m.group(1).replace(",", "")
            break

    # 建物面積（戸建のみ）
    m = re.search(r'建物面積\D{0,30}?([\d.]+)\s*㎡', text)
    if m:
        result["buildingArea"] = m.group(1)

    # 土地面積（戸建の 価格÷土地面積 評価・㎡単価計算に使う。一覧に載らない足立区等は詳細が権威）。
    # 登記/実測や私道分が併記されることがあるため、ラベル直後の最初の㎡値を採用。
    for pat in [r'土地面積\D{0,30}?([\d,.]+)\s*(?:㎡|平米|m2|m²)',
                r'敷地面積\D{0,30}?([\d,.]+)\s*(?:㎡|平米|m2|m²)',
                r'地積\D{0,30}?([\d,.]+)\s*(?:㎡|平米|m2|m²)']:
        m = re.search(pat, text)
        if m:
            result["landArea"] = m.group(1).replace(",", "")
            break

    # 路線名トークン（駅名と地の文の境界／路線名の除去に使う）。
    _LINE_TOKENS = r'(?:ライナー|ライン|エクスプレス|本線|新線|線)'

    # 駅からの徒歩分（図面/詳細が権威。一覧に徒歩が載らない足立区等で使う）。
    # 実書式は「○○駅より徒歩◯分」で、駅名と徒歩の間に「より/から」や改行が入る。
    # まず「駅…徒歩◯分」だけを対象に最短を採用（複数駅は最短）。バス停より徒歩・施設の
    # 徒歩◯分を拾わないための優先。取れなければ従来どおりページ内の徒歩◯分の最短（保険）。
    station_walks = re.findall(r'駅\s*(?:より|から|まで)?\s*徒歩\s*(\d+)\s*分', text)
    if station_walks:
        walks = station_walks
    else:
        # 保険（駅由来が取れない時）。「バス停より徒歩」はバスアクセスで駅徒歩ではないため除外。
        cleaned = re.sub(r'バス停\s*(?:より|から)?\s*徒歩\s*\d+\s*分', '', text)
        walks = re.findall(r'徒歩\s*(\d+)\s*分', cleaned)
    if walks:
        result["walkMinutes"] = str(min(int(w) for w in walks))

    # 駅名（一覧に路線・駅が載らない足立区等を詳細ページで拾う）。
    # 「○○駅（より/から）（徒歩／バス）」の駅名を採用。駅名と徒歩の間の「より/から」「改行」を許容。
    # 路線名が駅名にくっついた場合（例: 舎人ライナー西新井大師西）は末尾側の駅名だけ残す。
    m = re.search(r'([^\s　\d]{2,12})\s*駅\s*(?:より|から|まで)?\s*(?:徒歩|バス)', text)
    if m:
        name = re.split(_LINE_TOKENS, m.group(1))[-1]
        if name:
            result["station"] = name + "駅"
    else:
        # フォールバック: 「駅」表記が無い書式でも拾う。
        #   例: 「日暮里・舎人ライナー 西新井大師西 徒歩9分」→「西新井大師西駅」
        # 施設（スーパー等）の徒歩を誤検出しないよう、直前に路線名がある場合に限る。
        m = re.search(_LINE_TOKENS + r'[\s　･・]*([^\s　\d･・]{2,12}?)\s*(?:より|から|まで)?\s*(?:徒歩|バス)', text)
        if m:
            result["station"] = m.group(1) + "駅"
        elif re.search(r'徒歩\s*\d+\s*分', text):
            # まだ取れない書式。次回チューニング用に前後を可視化（改行は · で表示）。
            ctx = re.search(r'.{0,24}徒歩\s*\d+\s*分', text, re.S)
            snippet = re.sub(r'\s+', '·', ctx.group(0)) if ctx else ''
            print(f"⚠ 駅名抽出できず（徒歩あり）: …{snippet}")

    return result


async def _visit_detail_page_for_fields(page, row):
    """図面ダウンロード後、詳細ページを訪問して各種フィールドを抽出してから戻る"""
    try:
        detail_btn = row.locator("button:has-text('詳細'), a:has-text('詳細')")
        if await detail_btn.count() == 0:
            return {}
        prev_url = page.url
        await detail_btn.first.click()
        await page.wait_for_timeout(2500)
        if page.url != prev_url:
            try:
                await page.wait_for_load_state("networkidle", timeout=10000)
            except PWTimeout:
                pass
            text = await page.evaluate("() => document.body.innerText")
            fields = _extract_detail_fields(text)
            await page.go_back()
            await page.wait_for_load_state("domcontentloaded")
            await page.wait_for_timeout(1000)
            return fields
    except Exception:
        pass
    return {}


async def download_from_list_row(page, context, reins_no, download_dir):
    """結果一覧の行にある 図面/詳細 ボタンを直接クリックしてファイル取得。
    クリック後に発生しうる3パターンを並行検出:
      ① 新タブ/ウィンドウ open → PDF化してclose
      ② ブラウザダウンロード発火 → save_as（その後詳細ページで商号取得）
      ③ 同タブSPAナビゲーション → PDF化してgo_back（遷移中に商号取得）
    戻り値: (file_path, file_type, detail_dict)
      detail_dict のキー: shogo, kenpei, yoseki, sqmPrice, tsuboPrice
    """
    os.makedirs(download_dir, exist_ok=True)

    # 複数タブ分の行が DOM に同居するため :visible で現在タブの行に限定（別タブの隠れ行を掴まない）
    row = page.locator(".p-table-body-row:visible").filter(has_text=reins_no).first
    if await row.count() == 0:
        print("(行なし) ", end="", flush=True)
        return None, None, None

    # 図面ボタン優先、なければ詳細ボタン
    for btn_text, file_type in [("図面", "図面"), ("詳細", "詳細")]:
        btn = row.locator(f"button:has-text('{btn_text}'), a:has-text('{btn_text}')")
        if await btn.count() == 0:
            continue

        prev_url = page.url

        # タブ切替直後は p-loading オーバーレイが残っており、素の click が吸われて
        # ダウンロード検出の待ち時間を食い潰し失敗していた。先に消滅を待つ。
        await wait_no_loading(page)

        # ① ② を並行検出するためクリック前にタスクを作成
        # 新着物件は 販売図面PDF の生成に時間がかかり 6 秒では間に合わず失敗していた
        # （＝W列が空→PWAが別物件の最新図面を表示）。待ち時間を 15 秒に延長。
        new_page_task = asyncio.create_task(
            context.wait_for_event("page", timeout=15000)
        )
        download_task = asyncio.create_task(
            page.wait_for_event("download", timeout=15000)
        )
        await asyncio.sleep(0)  # タスクにリスナー登録の機会を与える

        try:
            await btn.first.click(timeout=15000)
        except PWTimeout:
            await btn.first.click(timeout=15000, force=True)

        done, pending = await asyncio.wait(
            [new_page_task, download_task],
            timeout=16.0,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

        # ① 新タブが開いた
        if new_page_task in done:
            try:
                new_page = new_page_task.result()
                try:
                    await new_page.wait_for_load_state("networkidle", timeout=20000)
                except PWTimeout:
                    pass
                text = await new_page.evaluate("() => document.body.innerText")
                detail = _extract_detail_fields(text)
                file_path = os.path.join(download_dir, f"{datetime.now().strftime('%Y%m%d')}_{reins_no}_{file_type}.pdf")
                await new_page.pdf(path=file_path, format="A4")
                await new_page.close()
                return file_path, file_type, detail
            except Exception:
                pass

        # ② ダウンロードが発火した（結果一覧に留まっている → 詳細ページで商号取得）
        if download_task in done:
            file_path = None
            try:
                dl = download_task.result()
                ext = os.path.splitext(dl.suggested_filename)[1] or ".pdf"
                file_path = os.path.join(download_dir, f"{datetime.now().strftime('%Y%m%d')}_{reins_no}_{file_type}{ext}")
                await dl.save_as(file_path)
            except Exception:
                file_path = None
            # 保存に成功したら、商号取得(詳細ページ巡回)が失敗しても図面は必ず返す
            # （以前はここで例外が出ると保存済みPDFごと握り潰され「失敗」になっていた）
            if file_path:
                detail = {}
                try:
                    detail = await _visit_detail_page_for_fields(page, row)
                except Exception:
                    detail = {}
                return file_path, file_type, detail

        # ③ 同タブSPAナビゲーション（詳細ページ上で商号取得してからPDF・go_back）
        if page.url != prev_url:
            try:
                await page.wait_for_load_state("networkidle", timeout=15000)
            except PWTimeout:
                pass
            text = await page.evaluate("() => document.body.innerText")
            detail = _extract_detail_fields(text)
            file_path = os.path.join(download_dir, f"{datetime.now().strftime('%Y%m%d')}_{reins_no}_{file_type}.pdf")
            await page.pdf(path=file_path, format="A4")
            await page.go_back()
            await page.wait_for_load_state("domcontentloaded")
            await page.wait_for_timeout(1500)
            return file_path, file_type, detail

        # どれでもなければ次のボタンを試す
        print(f"({btn_text}:反応なし) ", end="", flush=True)
        continue

    return None, None, None


async def download_property_file(context, detail_url, reins_no, download_dir):
    """詳細ページを新タブで開いて図面(PDF)または詳細(PDF)を取得"""
    if not detail_url:
        return None, None

    os.makedirs(download_dir, exist_ok=True)
    detail_page = await context.new_page()

    try:
        await detail_page.goto(detail_url, wait_until="networkidle", timeout=30000)
        await detail_page.wait_for_timeout(1000)

        # 図面リンクを探す
        zumen_loc = None
        for kw in ["図面", "物件図面", "建物図面", "間取り図"]:
            loc = detail_page.locator(f"a:has-text('{kw}'), button:has-text('{kw}')")
            if await loc.count() > 0:
                zumen_loc = loc.first
                break

        if zumen_loc:
            # 図面ダウンロードを試みる
            try:
                async with detail_page.expect_download(timeout=15000) as dl_info:
                    await zumen_loc.click()
                dl = await dl_info.value
                ext = os.path.splitext(dl.suggested_filename)[1] or ".pdf"
                file_path = os.path.join(download_dir, f"{datetime.now().strftime('%Y%m%d')}_{reins_no}_図面{ext}")
                await dl.save_as(file_path)
                return file_path, "図面"
            except PWTimeout:
                # インライン表示の場合はスクリーンショット
                await detail_page.wait_for_timeout(1000)
                file_path = os.path.join(download_dir, f"{datetime.now().strftime('%Y%m%d')}_{reins_no}_図面.png")
                await detail_page.screenshot(path=file_path, full_page=True)
                return file_path, "図面"
        else:
            # 詳細ページをPDF化
            file_path = os.path.join(download_dir, f"{datetime.now().strftime('%Y%m%d')}_{reins_no}_詳細.pdf")
            await detail_page.pdf(path=file_path, format="A4")
            return file_path, "詳細"

    except Exception as e:
        print(f"⚠️  {reins_no} ファイルエラー: {e}")
        return None, None
    finally:
        await detail_page.close()


def create_drive_folder(condition):
    """Google DriveにREINSフォルダを作成して {id, url} を返す"""
    payload = {"action": "createFolder", "folderName": f"REINS_{condition}"}
    try:
        session = requests.Session()
        resp = session.post(GAS_URL, json=payload, timeout=30, allow_redirects=True)
        data = resp.json()
        if data.get("status") == "ok":
            return {"id": data["folderId"], "url": data.get("folderUrl", "")}
        print(f"  ⚠️  フォルダ作成エラー: {data.get('message')}")
    except Exception as e:
        print(f"  ⚠️  フォルダ作成エラー: {e}")
    return None


def upload_to_drive(file_path, folder_id):
    """ファイルをbase64エンコードしてGAS経由でDriveにアップロード"""
    try:
        with open(file_path, "rb") as f:
            raw = f.read()
        content = base64.b64encode(raw).decode()
        ext = os.path.splitext(file_path)[1].lower()
        mime = "application/pdf" if ext == ".pdf" else "image/png"
        payload = {
            "action": "uploadFile",
            "fileName": os.path.basename(file_path),
            "base64": content,
            "mimeType": mime,
            "folderId": folder_id,
        }
        session = requests.Session()
        # GAS はタイムアウトやペイロード過大時に JSON でなく空/HTMLを返すため
        # レスポンス内容を表に出し、1回だけリトライする
        for attempt in range(2):
            resp = session.post(GAS_URL, json=payload, timeout=120, allow_redirects=True)
            try:
                data = resp.json()
            except ValueError:
                if attempt == 0:
                    continue
                print(f"⚠️  アップロード失敗: HTTP {resp.status_code} / "
                      f"{len(raw)//1024}KB / resp={resp.text[:120]!r}")
                return ""
            if data.get("status") == "ok":
                return data.get("fileUrl", "")
            print(f"⚠️  アップロードGASエラー: {data.get('message')}")
            return ""
    except Exception as e:
        print(f"⚠️  アップロードエラー: {e}")
    return ""


async def scrape_tab(page, tab_label, known_ids=None):
    """1タブ(=物件種目)を全ページ取得する。
    REINS のデフォルト並びは「最新順(最終更新年月日＋物件番号)」なので、
    DOM順に付ける通し番号 reinsOrder がそのまま REINS 掲載順になる。
    価格改定・取引状況の更新を拾うため、既知物件でもページを打ち切らず全件読む。
    known_ids は互換のため残すが打ち切り判定には使わない。
    """
    print(f"\n📋 {tab_label} をスクレイプ中...")
    all_props = []
    page_num = 1
    prev_first = None

    while True:
        print(f"  ページ {page_num} ...", end=" ", flush=True)

        # 物件番号が描画されるまで待機（最大10秒）
        for _ in range(10):
            count = await page.evaluate("() => (document.body.innerText.match(/\\d{12}/g)||[]).length")
            if count > 0:
                break
            await page.wait_for_timeout(1000)

        # JavaScriptで直接DOMから抽出
        raw_props = await extract_with_js(page)

        # _raw テキストを既存の抽出関数でパース
        props = []
        for r in raw_props:
            p = {"reinsNo": r["reinsNo"], "propertyType": tab_label}
            _extract_from_text(p, r["_raw"])
            # タブ内通し番号 = REINS掲載順（1始まり。REINSのNo.列に合わせ、
            # かつ空セルとの Number("")===0 衝突で先頭が書き込まれない問題を避ける）
            p["reinsOrder"] = len(all_props) + len(props) + 1
            props.append(p)

        print(f"{len(props)} 件取得")

        # 無限ループ防止: 先頭物件番号がページ送り後も変わらなければ終了
        first_no = props[0]["reinsNo"] if props else None
        if first_no is not None and first_no == prev_first:
            print("  → ページが変わらないため終了")
            break
        prev_first = first_no

        all_props.extend(props)

        # 次ページへ（REINS は Bootstrap-Vue ページャ。有効な「次」は
        # <button aria-label="Go to next page" class="page-link">、最終ページでは
        # <span> に変わり button が消える。SPA 再描画なので先頭物件番号が
        # 変わるまで待ってから次ページを読む）
        nxt = page.locator("button.page-link[aria-label='Go to next page']").first
        try:
            if await nxt.count() > 0 and await nxt.is_enabled():
                await wait_no_loading(page)
                await safe_click(page, nxt)
                changed = False
                for _ in range(16):  # 最大約8秒、再描画で先頭が変わるのを待つ
                    await page.wait_for_timeout(500)
                    fn = await page.evaluate(
                        "() => { const m=document.body.innerText.match(/\\d{12}/); return m?m[0]:''; }")
                    if fn and fn != first_no:
                        changed = True
                        break
                if not changed:
                    print("  → 次ページに切り替わらないため終了")
                    break
                page_num += 1
                if page_num > 30:  # 安全弁
                    break
            else:
                break
        except PWTimeout:
            break

    print(f"  → 合計 {len(all_props)} 件")
    return all_props


async def goto_row_page(page, reins_no, max_pages=30):
    """結果一覧で reins_no の行があるページまで送る（無ければ次ページへ）。
    まず1ページ目へ戻してから前方向に探す。
    重要: 検索結果は種目タブ分のページャ・行が同一DOMに同居するため、ページャ・行は
    すべて :visible で「現在表示中のタブ」に限定する（.first だと別タブの隠れ要素を掴み、
    戸建など特定種目だけ最終ページに居座って「行なし」を量産する）。
    ページャ操作は safe_click を使わない（不可視要素で scroll_into_view が30秒ハングするため
    素の click(timeout付き)＋try/except で回す）。
    """
    # 対象行が現在ページに描画されるまで待ってから判定するヘルパ。
    # タブ切替・ページ送り直後は行が未描画で、即判定すると誤って「行なし」になるため、
    # まず行(.p-table-body-row)が1つ以上描画されるのを待ってから has_text を確認する。
    # 複数タブ分の .p-table-body-row が DOM に同居するため :visible で現在タブに限定する。
    async def _found_on_page():
        for _try in range(10):
            rows = page.locator(".p-table-body-row:visible")
            if await rows.count() > 0:
                if await rows.filter(has_text=reins_no).count() > 0:
                    return True
                return False  # 行は描画済みだが対象は居ない → 次ページへ
            await page.wait_for_timeout(400)  # 行がまだ描画されていない → 少し待つ
        return False

    # まず1ページ目へ戻す。scrape_tab が最終ページに居座ったまま download_phase に入ると
    # 上位ページの物件が「行なし」になる。このページャは数字ボタン式（'Go to page 1'…）なので
    # page1 を直接クリックする。複数タブ分の pager が DOM に同居するため :visible で現在タブに限定
    # （これを怠ると別タブ=隠れた pager を操作してしまい、表示中テーブルが動かない）。
    await wait_no_loading(page)
    p1 = page.locator("button.page-link[aria-label='Go to page 1']:visible").first
    if await p1.count() > 0 and await p1.is_enabled():
        try:
            await p1.click(timeout=5000)
            await page.wait_for_timeout(700)
            await wait_no_loading(page)
        except Exception:
            pass

    for _pg in range(max_pages):
        await wait_no_loading(page)
        if await _found_on_page():
            return True
        # 次ページも :visible で現在タブのページャに限定（最終ページでは span になり button は消える）
        nxt = page.locator("button.page-link[aria-label='Go to next page']:visible").first
        if await nxt.count() == 0 or not await nxt.is_enabled():
            return False
        await wait_no_loading(page)
        try:
            await nxt.click(timeout=5000)  # safe_click（30秒ハング）は使わない
        except Exception:
            return False
        await page.wait_for_timeout(1200)
    return False


async def download_phase(page, context, all_properties, condition):
    """結果一覧の 図面/詳細 ボタンを直接クリックして Drive にアップロード。
    cache.json で既DL済みをスキップし、条件ごとに永続フォルダを再利用する。
    """
    print(f"\n📥 図面/詳細ダウンロード開始（{len(all_properties)} 件）")

    # ── キャッシュ・フォルダ準備 ──────────────────────────────────
    cache = load_cache()
    cache_key_folder = f"_folder_{condition}"

    # 新規のみDL（毎回の全件巡回を避ける）。既知(_sheet_sent)の物件は download_phase を丸ごとスキップ
    # ＝過去に「行なし」で失敗した行を毎回リトライしない。価格/状況の更新はリスト走査側で従来どおり行う。
    download_new_only = os.getenv("REINS_DOWNLOAD_NEW_ONLY", "").strip() == "1"
    known_sent = set(cache.get(f"_sheet_sent_{condition}", [])) if download_new_only else set()

    known_sent.difference_update(cache.get(f"_retry_files_{condition}", []))
    if cache_key_folder in cache:
        folder_id  = cache[cache_key_folder]["id"]
        folder_url = cache[cache_key_folder]["url"]
        print(f"  📁 既存Driveフォルダを利用: {folder_url}")
    else:
        result = create_drive_folder(condition)
        if not result:
            print("⚠️  Driveフォルダ作成失敗 → スキップ")
            return
        folder_id  = result["id"]
        folder_url = result["url"]
        cache[cache_key_folder] = {"id": folder_id, "url": folder_url}
        save_cache(cache)
        print(f"  📁 Driveフォルダ: {folder_url}")

    download_dir = os.path.join(os.path.dirname(__file__),
                                f"files_{datetime.now().strftime('%Y%m%d_%H%M')}")

    # ── 種別ごとにグループ化してタブ操作 ─────────────────────────
    by_type = {}
    for prop in all_properties:
        t = prop.get("propertyType", "物件")
        by_type.setdefault(t, []).append(prop)

    tab_type_map = {"土地": "売土地", "戸建": "売一戸建", "区分": "売マンション", "アパート": "売外全",
                    "マンション": "売マンション", "収益物件（一棟）": "売外全"}

    # download側のタブ切替は、リスト走査（main）と同じ「全タブ列挙→ラベル一致タブをクリック」に統一。
    # 旧実装は a:has-text('売一戸建') の .first を1回押すだけで、非タブ要素（見出し等）を掴むと
    # タブが切り替わらず、戸建の行が全滅して「行なし」を量産していた。
    TAB_RE = re.compile(r'売土地|売一戸建|売マンション|売外全|売外一')

    for prop_type, props in by_type.items():
        print(f"\n  📂 {prop_type} タブ（{len(props)} 件）")

        tab_text = tab_type_map.get(prop_type, prop_type)   # 例: 戸建 → 売一戸建
        tabs = page.locator("a").filter(has_text=TAB_RE)
        n = await tabs.count()
        clicked = False
        for i in range(n):
            tab = tabs.nth(i)
            label = re.sub(r'[\(（].*', '', (await tab.inner_text()).strip()).strip()
            if label == tab_text:
                await wait_no_loading(page)
                await safe_click(page, tab)
                clicked = True
                break
        if not clicked:
            print(f"    ⚠️  {tab_text} タブが見つかりません（候補{n}個）")
            continue

        # タブ切替直後は行が未描画。ローディング消滅＋行(.p-table-body-row)の描画を待つ。
        # ここで待たずに先頭物件を探すと「行なし」で取りこぼす（戸建タブで多発していた）。
        await wait_no_loading(page)
        for _ in range(20):
            if await page.locator(".p-table-body-row").count() > 0:
                break
            await page.wait_for_timeout(500)

        target_props = props[:TEST_LIMIT] if TEST_LIMIT > 0 else props
        if download_new_only:
            skipped = [p for p in target_props if p["reinsNo"] in known_sent]
            target_props = [p for p in target_props if p["reinsNo"] not in known_sent]
            if skipped:
                print(f"    ⏭  既知 {len(skipped)}件はDLスキップ（新規のみ）")
        for i, prop in enumerate(target_props):
          reins_no   = prop["reinsNo"]
          cache_key  = f"{condition}_{reins_no}"
          # 1件のDL失敗（図面ボタンのclick Timeout・p-loading等）で run 全体が落ちないよう隔離。
          # 失敗物件は _upload_failed 扱いで追記保留＝次回再試行。残骸を掃除して次へ進む。
          try:
            # ── キャッシュヒット: ダウンロードをスキップ ──────────
            if cache_key in cache:
                cached = cache[cache_key]
                prop.update({
                    "driveUrl":    cached["driveUrl"],
                    "fileType":    cached["fileType"],
                    "shogo":       cached.get("shogo", ""),
                    "kenpei":      cached.get("kenpei", "") or prop.get("kenpei", ""),
                    "yoseki":      cached.get("yoseki", "") or prop.get("yoseki", ""),
                    "sqmPrice":    cached.get("sqmPrice", "") or prop.get("sqmPrice", ""),
                    "tsuboPrice":  cached.get("tsuboPrice", "") or prop.get("tsuboPrice", ""),
                    "buildingName": prop.get("buildingName") or cached.get("buildingName", ""),
                    "buildingArea": cached.get("buildingArea", ""),
                    "landArea":    cached.get("landArea", "") or prop.get("landArea", ""),
                    "fetchedAt":   cached["fetchedAt"],
                    "folderUrl":   folder_url,
                    "address":      cached.get("address", "") or prop.get("address", ""),
                    "price":        cached.get("price", "") or prop.get("price", ""),
                    "propertyType": cached.get("propertyType", "") or prop.get("propertyType", ""),
                })
                print(f"    [{i+1}/{len(target_props)}] {reins_no} ... キャッシュ済み")
                continue

            # ── 新規: ダウンロード → アップロード ────────────────
            print(f"    [{i+1}/{len(target_props)}] {reins_no} ...", end=" ", flush=True)
            # 2ページ目以降の物件は結果画面が1ページ目のままだと行が見つからない
            # → 対象行のあるページまで送ってからDL
            await goto_row_page(page, reins_no)
            file_path, file_type, detail = await download_from_list_row(
                page, context, reins_no, download_dir)

            fetched_at = datetime.now().strftime("%Y/%m/%d %H:%M")
            detail = detail or {}

            if (file_path and ("区分" in prop["propertyType"] or "マンション" in prop["propertyType"])
                    and not prop.get("buildingName") and not detail.get("buildingName")):
                detail["buildingName"] = await asyncio.to_thread(read_drawing_name, file_path)
            if file_path:
                drive_url = upload_to_drive(file_path, folder_id)
                prop.update({
                    "driveUrl":  drive_url or "",
                    "fileType":  file_type or "",
                    "fetchedAt": fetched_at,
                    "folderUrl": folder_url,
                })
                # 詳細ページで取得したフィールドで上書き（空の場合のみ）
                # landArea は一覧に載らない足立区等で詳細から補完（戸建の 価格÷土地面積 評価に使う）。
                for field in ["shogo", "kenpei", "yoseki", "sqmPrice", "tsuboPrice",
                              "buildingArea", "landArea", "buildingName"]:
                    if detail.get(field) and not prop.get(field):
                        prop[field] = detail[field]
                # 徒歩分は図面/詳細を優先（一覧に載らない足立区等で拾う）＝取れたら上書き
                if detail.get("walkMinutes"):
                    prop["walkMinutes"] = detail["walkMinutes"]
                # 駅名は一覧に無い場合のみ詳細で補完（既存の一覧値・シートQ列を壊さない）
                if detail.get("station") and not prop.get("station"):
                    prop["station"] = detail["station"]
                # 保険ログ: 戸建/土地なのに土地面積が取れない＝坪単価フィルタが効かず通知される。
                # 詳細ページの土地面積書式が想定外＝_extract_detail_fields の正規表現を要調整。
                if prop.get("propertyType") in ("戸建", "土地") and not prop.get("landArea"):
                    print(f"⚠ 土地面積が取れず（{prop.get('propertyType')} {reins_no}）＝坪単価フィルタ対象外")
                # 戸建: ㎡単価が未取得なら 価格÷土地面積 で計算
                if prop.get("propertyType") == "戸建" and prop.get("price") and prop.get("landArea") and not prop.get("sqmPrice"):
                    try:
                        sqm = round(float(str(prop["price"]).replace(",", "")) / float(prop["landArea"]), 1)
                        prop["sqmPrice"] = str(sqm)
                    except (ValueError, TypeError):
                        pass
                # 坪単価が未取得なら㎡単価から計算（1坪 = 3.3058㎡）
                if prop.get("sqmPrice") and not prop.get("tsuboPrice"):
                    try:
                        prop["tsuboPrice"] = str(round(float(str(prop["sqmPrice"]).replace(",", "")) * 3.3058, 1))
                    except (ValueError, TypeError):
                        pass
                if drive_url:
                    cache[cache_key] = {
                        "driveUrl":    drive_url,
                        "fileType":    file_type or "",
                        "shogo":       prop.get("shogo", ""),
                        "kenpei":      prop.get("kenpei", ""),
                        "yoseki":      prop.get("yoseki", ""),
                        "sqmPrice":    prop.get("sqmPrice", ""),
                        "tsuboPrice":  prop.get("tsuboPrice", ""),
                        "buildingName": prop.get("buildingName", ""),
                        "buildingArea": prop.get("buildingArea", ""),
                        "landArea":    prop.get("landArea", ""),
                        "fetchedAt":    fetched_at,
                        "address":      prop.get("address", ""),
                        "price":        prop.get("price", ""),
                        "propertyType": prop.get("propertyType", ""),
                    }
                    save_cache(cache)
                    shogo_str = f" 商号:{prop.get('shogo')}" if prop.get("shogo") else ""
                    print(f"{file_type} → Drive ✓{shogo_str}")
                else:
                    # 図面のみ次回再試行。物件情報は今回保存する
                    prop["_upload_failed"] = True
                    print("⚠️  アップロード失敗（図面のみ再試行）")
                try:
                    os.remove(file_path)
                except OSError:
                    pass
            else:
                prop.update({
                    "driveUrl":  "",
                    "fileType":  "",
                    "fetchedAt": fetched_at,
                    "folderUrl": folder_url,
                })
                print("失敗")
          except Exception as e:
            prop["_upload_failed"] = True
            print(f"⚠️  DL失敗（スキップ・次回再試行）: {reins_no} {type(e).__name__}: {e}")
            try:
                await dismiss_dialogs(page)
                await wait_no_loading(page)
            except Exception:
                pass
            continue

    try:
        os.rmdir(download_dir)
    except OSError:
        pass


# ── GAS へ POST して結果を返す ────────────────────────────────
def _post_to_gas(payload):
    session = requests.Session()
    session.max_redirects = 5
    resp = session.post(GAS_URL, json=payload, timeout=180, allow_redirects=True)
    print(f"  HTTP {resp.status_code}, Content-Type: {resp.headers.get('Content-Type','')}")
    try:
        return resp.json()
    except Exception:
        print(f"⚠️  レスポンスをJSONとして解析できません: {resp.text[:200]}")
        return {}


# ── Google Spreadsheet に送信（初回: 全件作成 / 以降: 新規追記）─
def send_to_sheets(all_properties, condition):
    if not GAS_URL:
        out = f"reins_result_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
        with open(out, "w", encoding="utf-8") as f:
            json.dump(all_properties, f, ensure_ascii=False, indent=2)
        print(f"💾 保存: {out}")
        # 呼び出し側は (sheet_url, new_props) のタプルを前提にしているため、
        # 素の return だと GAS_URL 未設定時（ローカル検証時）に TypeError で落ちる。
        return None, []

    cache = load_cache()
    ss_url_key   = f"_spreadsheet_{condition}"
    sent_set_key = f"_sheet_sent_{condition}"

    # スプレッドシートURLのピン（env）。設定時は常にこのシートへ追記し、新規作成しない
    # ＝シートIDが巡回ごとに変わらず、PWAの merge 先とも一致し続ける（足立区で使用）。
    pinned_url = os.getenv("REINS_SPREADSHEET_URL", "").strip()
    existing_url = pinned_url or cache.get(ss_url_key)
    if pinned_url and cache.get(ss_url_key) != pinned_url:
        cache[ss_url_key] = pinned_url
        save_cache(cache)
        print(f"📌 スプレッドシート固定: {pinned_url}")
    sent_set     = set(cache.get(sent_set_key, []))

    # 内部キー(_raw, _is_new 等)を除去
    def clean(p):
        return {k: v for k, v in p.items() if not k.startswith("_")}

    # 図面と物件の保存を分離し、新規のみDLモードでも図面を後から補完する。
    key = f"_retry_files_{condition}"
    pending = set(cache.get(key, []))
    unique = {}
    for prop in all_properties:
        no = prop.get("reinsNo")
        if not no:
            raise ValueError("物件番号がありません")
        if not prop.get("fetchedAt"):
            prop["fetchedAt"] = datetime.now().strftime("%Y/%m/%d %H:%M")
        if no not in unique or prop.get("driveUrl"):
            unique[no] = prop
        if prop.get("_upload_failed"):
            pending.add(no)
    all_properties = list(unique.values())
    pending.difference_update(p["reinsNo"] for p in all_properties if p.get("driveUrl") and p["reinsNo"] not in sent_set)
    cache[key] = sorted(pending)
    save_cache(cache)
    new_props = [p for p in all_properties if p["reinsNo"] not in sent_set]
    print(f"一覧{len(all_properties)}件、新規候補{len(new_props)}件、図面保留{len(pending)}件")

    if existing_url and new_props:
        # ── 既存スプレッドシートに追記 ──────────────────────────
        m = re.search(r'/spreadsheets/d/([^/]+)', existing_url)
        ss_id = m.group(1) if m else None
        if not ss_id:
            existing_url = None  # 無効なURL → 新規作成へ

    if not existing_url:
        # ── 初回: スプレッドシートを新規作成 ───────────────────
        print(f"\n📤 Google Spreadsheetsに送信中... ({len(all_properties)}件)")
        data = _post_to_gas({
            "action": "createSheet",
            "properties": [clean(p) for p in all_properties],
            "condition": condition,
        })
        if data.get("status") == "ok":
            url = data.get("sheetUrl", "")
            cache[ss_url_key] = url
            for p in all_properties:
                sent_set.add(p.get("reinsNo", ""))
            cache[sent_set_key] = list(sent_set)
            save_cache(cache)
            print(f"✅ Google Spreadsheet 作成完了！\n   {url}")
            return url, list(all_properties)
        else:
            print(f"⚠️  GASエラー: {data.get('message')}")

    elif new_props:
        # ── 差分追記 ───────────────────────────────────────────
        m = re.search(r'/spreadsheets/d/([^/]+)', existing_url)
        ss_id = m.group(1)
        print(f"\n📤 新規物件 {len(new_props)}件 を追記中...")
        data = _post_to_gas({
            "action": "appendToSheet",
            "spreadsheetId": ss_id,
            "properties": [clean(p) for p in new_props],
        })
        if data.get("status") == "ok":
            for p in new_props:
                sent_set.add(p.get("reinsNo", ""))
            cache[sent_set_key] = list(sent_set)
            save_cache(cache)
            print(f"✅ 追記完了！\n   {existing_url}")
            return existing_url, list(new_props)
        elif data.get("status") == "notFound":
            # スプレッドシートが削除された → キャッシュをリセットして再作成
            print("⚠️  スプレッドシートが見つかりません。新規作成します。")
            del cache[ss_url_key]
            cache[sent_set_key] = []
            save_cache(cache)
            return send_to_sheets(all_properties, condition)
        else:
            print(f"⚠️  GASエラー: {data.get('message')}")

    else:
        # ── 新規なし ────────────────────────────────────────────
        print(f"\n✅ 新規物件なし。スプレッドシートを更新しません。\n   {existing_url}")
        return existing_url, []

    return None, []


# ── 既知物件の価格・取引状況・掲載順を更新 ────────────────────
def _update_existing_props(fresh_updates, listed_by_type, complete_types, known_ids, cache):
    """既知物件（既にシートにある物件番号）の価格・取引状況・掲載順を GAS で更新する。
    全ページ取得しきった種目(complete_types)だけ、掲載外になった行の掲載順を末尾へ沈める。
    取り切れなかった種目は掲載中の物件を誤って沈めないよう沈下対象から除外する。
    """
    existing_url = cache.get(f"_spreadsheet_{CONDITION}", "")
    m = re.search(r'/spreadsheets/d/([^/]+)', existing_url)
    if not (GAS_URL and m and fresh_updates):
        return
    ss_id = m.group(1)

    updates = [u for no, u in fresh_updates.items() if no in known_ids]
    listed = {t: list(s) for t, s in listed_by_type.items() if t in complete_types}
    if not updates:
        print("🔄 既知物件の更新対象なし")
        return

    print(f"\n🔄 既知物件 {len(updates)}件 の価格・状況・掲載順を更新中...")
    data = _post_to_gas({
        "action": "updateProps",
        "spreadsheetId": ss_id,
        "updates": updates,
        "listedByType": listed,
    })
    if isinstance(data, dict) and data.get("status") == "ok":
        key = f"_retry_files_{CONDITION}"
        restored = {u["reinsNo"] for u in updates if u.get("driveUrl")}
        if restored.intersection(cache.get(key, [])):
            cache[key] = sorted(set(cache[key]) - restored)
            save_cache(cache)
        print(f"✅ 更新完了: 価格{data.get('priceChanged', 0)}件 / "
              f"状況{data.get('statusChanged', 0)}件 / 掲載順{data.get('orderSet', 0)}件 / "
              f"図面リンク後埋め{data.get('linkFilled', 0)}件 / "
              f"掲載外へ沈めた{data.get('sunk', 0)}件")
    else:
        print("⚠️  既存物件の更新成功を確認できません")
        return False


# ── メイン ────────────────────────────────────────────────────
async def main():
    if not USER_ID or not PASSWORD:
        print("❌ .env に REINS_USER_ID と REINS_PASSWORD を設定してください")
        sys.exit(1)

    # スリープ復帰直後など、ネットワーク確立前に launchd が起動することがある
    if not wait_for_network():
        print("❌ ネットワークに接続できないため巡回を中止します")
        sys.exit(1)

    all_properties = []
    tab_type_map = {"売土地": "土地", "売地": "土地", "売一戸建": "戸建",
                    "売マンション": "区分", "売外全": "アパート", "売外一": "収益物件（区分）"}

    # 既送信済みの物件番号を取得（新規=追記 / 既知=更新 の振り分け用）
    cache = load_cache()
    known_ids = set(cache.get(f"_sheet_sent_{CONDITION}", []))
    if known_ids:
        print(f"📦 既知物件: {len(known_ids)} 件（新規は追記・既知は価格/状況/掲載順を更新）")

    # 既知物件の更新用に、download_phase がキャッシュ価格で上書きする前の
    # 「一覧に出ている生の値」を控えておく（reinsNo → 更新フィールド）。
    fresh_updates = {}
    listed_by_type = {}
    complete_types = set()  # 全ページ取得しきった種目のみ「掲載外を沈める」対象にする
    # 掲載順は「種目ごとの通し番号」を実行全体で連番にする。複数条件（三浦/秋谷）が
    # 同じ種目シートに書くと、各条件で1から振ると衝突するため（土地の掲載順=1が2物件に
    # なる等）。種目内で先の条件から連番＝三浦→秋谷の順・各エリアはREINS順で並ぶ。
    type_order = {}

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=HEADLESS,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"],
        )
        context = await browser.new_context()
        page = await context.new_page()

        await login(page)

        # CONDITIONにマッチする全保存条件を列挙
        conditions = await list_conditions(page)
        print(f"📋 実行条件 ({len(conditions)}件): {', '.join(conditions)}")

        for cond_text in conditions:
            await search(page, cond_text)

            cond_props = []
            tabs = page.locator("a").filter(
                has_text=re.compile(r'売土地|売一戸建|売マンション|売外全|売外一'))
            tab_count = await tabs.count()

            if tab_count == 0:
                props = await scrape_tab(page, "物件", known_ids=known_ids or None)
                cond_props.extend(props)
            else:
                for i in range(tab_count):
                    tab = tabs.nth(i)
                    raw_label = (await tab.inner_text()).strip()
                    label = re.sub(r'[\(（].*', '', raw_label).strip()
                    label = tab_type_map.get(label, label)
                    print(f"\n🗂  タブ切替: {raw_label}")
                    await safe_click(page, tab)
                    await page.wait_for_timeout(1500)
                    props = await scrape_tab(page, label, known_ids=known_ids or None)
                    cond_props.extend(props)
                    # タブ表示件数（例: 売土地(78件)）と取得数を突き合わせ、
                    # 取り切れた種目だけ「掲載外を沈める」対象にする（誤沈防止）
                    em = re.search(r'(\d+)\s*件', raw_label)
                    expected = int(em.group(1)) if em else 0
                    if expected and len(props) >= expected:
                        complete_types.add(label)

            # download_phase 前に「一覧の生の価格・状況・掲載順」を控える
            # （download_phase は既知物件をキャッシュの古い価格で上書きするため）
            for p in cond_props:
                no = p.get("reinsNo")
                if not no:
                    continue
                # 掲載順を種目ごとの実行通し番号で振り直す（条件をまたいで連番＝衝突防止）
                t = p.get("propertyType", "")
                type_order[t] = type_order.get(t, 0) + 1
                p["reinsOrder"] = type_order[t]
                fresh_updates[no] = {
                    "reinsNo":        no,
                    "price":          p.get("price", ""),
                    "torihikiStatus": p.get("torihikiStatus", ""),
                    "sqmPrice":       p.get("sqmPrice", ""),
                    "tsuboPrice":     p.get("tsuboPrice", ""),
                    "reinsOrder":     p.get("reinsOrder"),
                }
                listed_by_type.setdefault(t, set()).add(no)

            # 条件ごとにダウンロード（ブラウザが検索結果ページにある間に実行）
            if ENABLE_DOWNLOADS and GAS_URL:
                await download_phase(page, context, cond_props, CONDITION)

            # download_phase で図面を取得できた既知物件は、その driveUrl も更新へ渡す
            # （W列が空の行だけ GAS 側で後埋めされる。既存リンクは上書きしない）
            for p in cond_props:
                no = p.get("reinsNo")
                if no in fresh_updates and p.get("buildingName"):
                    fresh_updates[no]["buildingName"] = p["buildingName"]
                if no and no in fresh_updates and p.get("driveUrl"):
                    fresh_updates[no]["driveUrl"]  = p.get("driveUrl", "")
                    fresh_updates[no]["folderUrl"] = p.get("folderUrl", "")
                    fresh_updates[no]["fileType"]  = p.get("fileType", "")

            all_properties.extend(cond_props)

        await browser.close()

    print(f"\n🏠 合計 {len(all_properties)} 件取得")
    if len(all_properties) == 0:
        record_last_run(f"{CONDITION} 取得未確認（一覧0件）")
        raise RuntimeError("一覧0件のため新着判定不能")
    # 新規物件は追記（掲載順つき）
    sheet_url, new_props = send_to_sheets(all_properties, CONDITION)
    if GAS_URL and not sheet_url:
        record_last_run(f"{CONDITION} 保存失敗")
        raise RuntimeError("シート保存失敗")
    cache = load_cache()

    # 既知物件は価格・取引状況・掲載順を更新（追記対象=新規は除く）。
    # download_phase 前に控えた fresh_updates を使う。
    # 保存済み新着は次回の差分から外れる。既存行の通信エラーは通知結果の記録後に伝える。
    update_error = None
    try:
        updated = _update_existing_props(fresh_updates, listed_by_type, complete_types, known_ids, cache)
    except requests.RequestException as exc:
        if not (sheet_url and new_props):
            raise
        updated = False
        update_error = exc
        print(f"⚠️  既存更新未確認 {type(exc).__name__}・保存済み新着の通知判定を継続")

    # 駅徒歩フィルタ（足立区）: REINS_WALK_MAX_MIN=10 なら「徒歩10分超」と確定した物件を
    # LINE通知からのみ除外する（シート/PWA には全件記録する）。徒歩不明（図面が画像で読めない等）は
    # 確認不可なので除外せず通知する＝安全側。三浦は env 未設定＝従来どおり全件通知。
    _wm = os.getenv("REINS_WALK_MAX_MIN", "").strip()
    walk_max = int(_wm) if _wm.isdigit() else None
    notify_props = new_props
    if walk_max is not None and new_props:
        notify_props = [p for p in new_props
                        if _walk_minutes(p) is None or _walk_minutes(p) <= walk_max]
        dropped = len(new_props) - len(notify_props)
        if dropped:
            print(f"🚉 徒歩{walk_max}分超のため通知除外: {dropped}件（シートには記録済み）")

    # 優先駅フィルタ（足立区）: REINS_PRIORITY_STATIONS_ONLY=1 なら ADACHI_PRIORITY_STATIONS（◎）
    # 以外の駅と確定した物件を LINE通知からのみ除外する（シート/PWA には全件記録）。徒歩フィルタとは
    # 併用（両方を満たす物件だけ通知）。駅名不明（図面が画像で読めない等）は確認不可なので除外せず通知＝安全側。
    if os.getenv("REINS_PRIORITY_STATIONS_ONLY", "").strip() == "1" and notify_props:
        before = len(notify_props)
        notify_props = [p for p in notify_props
                        if not _station_name(p) or _station_name(p) in ADACHI_PRIORITY_STATIONS]
        dropped = before - len(notify_props)
        if dropped:
            print(f"🚉 優先駅以外のため通知除外: {dropped}件（シートには記録済み）")

    # 坪単価フィルタ（足立区）: REINS_TSUBO_MAX=220 なら坪単価が上限超と確定した土地・戸建を
    # LINE通知からのみ除外する（シート/PWA には全件記録）。**戸建は 価格÷土地面積 で評価**
    # （REINS表示の坪単価は使わない）。土地はREINS表示の坪単価。坪単価不明（図面が画像で読めず
    # 土地面積も取れない等）は確認不可なので除外せず通知＝安全側。区分/アパート等は「土地の
    # 坪単価」に当たらないため対象外（従来どおり通知）。徒歩・優先駅フィルタと併用。
    _tm = os.getenv("REINS_TSUBO_MAX", "").strip()
    try:
        tsubo_max = float(_tm) if _tm else None
    except ValueError:
        tsubo_max = None
    if tsubo_max is not None and notify_props:
        before = len(notify_props)
        notify_props = [p for p in notify_props
                        if p.get("propertyType") not in ("土地", "戸建")
                        or _land_tsubo_for_notify(p) is None
                        or _land_tsubo_for_notify(p) <= tsubo_max]
        dropped = before - len(notify_props)
        if dropped:
            print(f"💰 坪単価{tsubo_max:g}万円超のため通知除外: {dropped}件（シートには記録済み）")

    if notify_props and sheet_url:
        line_status = _notify_new_props(notify_props, sheet_url, CONDITION, cache,
                          walk_label=(walk_max is not None),
                          tsubo_label=(tsubo_max is not None))
        try:
            send_web_push(len(notify_props))
        except Exception as exc:
            print(f"Web Pushエラー: {type(exc).__name__}")
    elif os.getenv("REINS_NOTIFY_ONLY_NEW", "").strip() == "1":
        # 新着のみ通知モード（足立区）: 新規0件（または全件が徒歩超過で除外）のときは通知しない。
        line_status = "条件で全件除外" if new_props else "新着なし・送信対象外"
        print("🔕 新着通知対象なし・新着のみ通知モードのため通知しません")
    else:
        sheet_url = sheet_url or cache.get(f"_spreadsheet_{CONDITION}", "")
        line_status = send_line_notify(f"✅ REINS確認完了（新着なし）\n📊 シート: {sheet_url}")

    # 新着が無くても「いつ巡回したか」を残す（PWAの「最終巡回」表示用）
    pending_count = len(cache.get(f"_retry_files_{CONDITION}", []))
    update_note = " / 既存更新未確認" if updated is False else ""
    record_last_run(f"{CONDITION} 新規{len(new_props)}件 / 一覧{len(fresh_updates)}件 / 図面保留{pending_count}件"
                    f" / LINE対象{len(notify_props)}件 {line_status}{update_note}")
    if update_error is not None:
        raise update_error


if __name__ == "__main__":
    asyncio.run(main())
