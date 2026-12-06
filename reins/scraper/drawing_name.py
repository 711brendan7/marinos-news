"""区分の図面の1ページ目から建物名を抽出。画像PDFは日本語OCRで読む。"""
import logging
import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path

LABEL = re.compile(r"(?:マンション名|建\s*物\s*名(?:\s*称)?|物\s*件\s*名|名\s*称)\s*[：:]?\s*")
# 名称欄が独立した文字領域になっている販売図面用。広告文や交通案内は採用しない。
NAME_PART = re.compile(r"マンション|レジデンス|ガーデン|ハイツ|パレス|ハイム|タワー|コート|ヒルズ|ヒル|コーポ|タウン|ハウス|メゾン|プラザ|ヴィラ|パーク|プラウド|ブリリア|シティテラス|ライオンズ|クレスト")
FIELD = re.compile(r"所在地|物件番号|交通|間取|構造|面積|売買|価格|分譲中|募集中|徒歩|万円|管理|株式会社|お問い合わせ|ご案内|おすすめ|リフォーム|最寄駅|バス停|中古|戸建|可能|最適|にも|から|まで|できます|ランキング|仲介|物件|買取|駅|管理|売主|売主代理|オーナー|売主都合")
NAME_CHARS = re.compile(r"[一-鿿々ぁ-んァ-ヿーA-Za-z0-9・＆& '.Ⅰ-Ⅹ\-]{4,50}")


def candidate(line):
    line = re.split(r"\s+(?:交通|所在地|価格|[0-9,]+\s*万円|[0-9]+\s*(?:号室|階))|[（(]", line)[0]
    line = line.strip(" ・『』「」【】《》")
    if re.match(r"^[ー・0-9]", line) or re.search(r"\s{2,}|\s+[A-Za-z]*[0-9]+$", line):
        return ""
    if not NAME_CHARS.fullmatch(line) or FIELD.search(line) or line in ("売マンション", "中古マンション", "マンション", "区分マンション"):
        return ""
    return line if re.search(r"[ァ-ヶ一-鿿]", line) else ""


def name_from_text(text):
    lines = [unicodedata.normalize("NFKC", s).strip() for s in text.splitlines() if s.strip()]
    for i, line in enumerate(lines):
        label = LABEL.search(line)
        if label:
            rest = line[label.end():]
            if rest:
                name = candidate(rest)
                if name:
                    return name
            else:
                for following in lines[i+1:i+6]:
                    name = candidate(following)
                    if name and NAME_PART.search(name):
                        return name
    titles = {candidate(line) for line in lines[:22] if NAME_PART.search(line)}
    titles.discard("")
    return titles.pop() if len(titles) == 1 else ""


def read_drawing_name(file_path):
    path = Path(file_path).resolve()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            if path.suffix.lower() == ".pdf":
                import pymupdf
                with pymupdf.open(path) as pdf:
                    page = pdf[0]
                    name = name_from_text(page.get_text(sort=True))
                    if name:
                        return name
                    image = Path(tmp) / "drawing.png"
                    scale = min(2.5, 3000 / max(page.rect.width, page.rect.height))
                    page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).save(image)
            elif path.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
                image = path
            else:
                return ""
            result = subprocess.run(["tesseract", str(image), "stdout", "-l", "jpn", "--psm", "11"],
                                    capture_output=True, timeout=40, check=True)
            return name_from_text(result.stdout.decode("utf-8", "replace"))
    except (ImportError, OSError, ValueError, IndexError, RuntimeError, subprocess.SubprocessError) as exc:
        logging.warning("図面の名称抽出をスキップ (%s)", type(exc).__name__)
        return ""
