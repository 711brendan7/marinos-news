import json
import os
import requests
from datetime import datetime, timezone
from urllib.parse import urlsplit
import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
from news_fetcher import fetch_marinos_news
from youtube_fetcher import fetch_youtube_videos

SETTINGS_FILE = os.path.join(os.path.dirname(__file__), "user_settings.json")

CATEGORY_COLORS = [
    "#E74C3C", "#3498DB", "#2ECC71", "#F39C12",
    "#9B59B6", "#1ABC9C", "#E67E22", "#607D8B",
]

DEFAULT_CATEGORIES = ["横浜F・マリノス", "サッカー日本代表", "前田大然", "Jリーグ移籍"]
DEFAULT_KEYWORD_MAP = {
    "横浜F・マリノス": "マリノス",
    "サッカー日本代表": "サッカー日本代表",
    "前田大然": "前田大然",
    "Jリーグ移籍": "Jリーグ移籍",
}


def load_settings():
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_settings(data):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _save_all_settings():
    checked = [c for c in st.session_state.get("categories", [])
               if st.session_state.get(f"cat_{c}", True)]
    save_settings({
        "categories": st.session_state.get("categories", []),
        "keyword_map": st.session_state.get("keyword_map", {}),
        "checked_cats": checked,
        "max_items": st.session_state.get("opt_max_items", 20),
        "days": st.session_state.get("opt_days", 3),
        "summary_enabled": st.session_state.get("opt_summary", True),
        "youtube_enabled": st.session_state.get("opt_youtube", False),
        "cat_mode": st.session_state.get("opt_cat_mode", "OR"),
    })


st.set_page_config(
    page_title="サッカー 最新ニュース",
    page_icon="⚽",
    layout="wide",
)

# ── 永続設定の読み込み（セッション初回のみ） ──────────────────
if "settings_loaded" not in st.session_state:
    saved = load_settings()
    st.session_state.categories = saved.get("categories", DEFAULT_CATEGORIES.copy())
    st.session_state.keyword_map = {**DEFAULT_KEYWORD_MAP, **saved.get("keyword_map", {})}
    raw_checked = saved.get("checked_cats", saved.get("default_checked", None))
    st.session_state.checked_cats = set(raw_checked) if raw_checked is not None else set(st.session_state.categories)
    st.session_state.opt_max_items = saved.get("max_items", 20)
    st.session_state.opt_days = saved.get("days", 3)
    st.session_state.opt_summary = saved.get("summary_enabled", True)
    st.session_state.opt_youtube = saved.get("youtube_enabled", False)
    st.session_state.opt_cat_mode = saved.get("cat_mode", "OR")
    st.session_state.settings_loaded = True

for cat in st.session_state.categories:
    if cat not in st.session_state.keyword_map:
        st.session_state.keyword_map[cat] = cat


def get_cat_color(cat: str) -> str:
    cats = st.session_state.categories
    idx = cats.index(cat) if cat in cats else 0
    return CATEGORY_COLORS[idx % len(CATEGORY_COLORS)]


SORT_OPTIONS = ["新着順 ↓", "古い順 ↑", "カテゴリー ↑", "カテゴリー ↓"]


def sort_df(df: pd.DataFrame, sort_key: str) -> pd.DataFrame:
    df = df.copy()
    if sort_key == "古い順 ↑":
        df = df.sort_values("公開日時", ascending=True, na_position="last")
    elif sort_key in ("カテゴリー ↑", "カテゴリー ↓"):
        asc = sort_key == "カテゴリー ↑"
        df["_k"] = df["カテゴリー"].apply(lambda x: x[0] if isinstance(x, list) and x else "")
        df = df.sort_values("_k", ascending=asc).drop(columns=["_k"])
    else:
        df = df.sort_values("公開日時", ascending=False, na_position="last")
    return df.reset_index(drop=True)


st.components.v1.html("""
<script>
(function() {
  var head = window.parent.document.head;
  function addTag(tag, attrs) {
    var el = window.parent.document.createElement(tag);
    for (var k in attrs) el.setAttribute(k, attrs[k]);
    head.appendChild(el);
  }
  if (!window.parent.document.querySelector("link[rel='apple-touch-icon']")) {
    addTag('link', { rel: 'apple-touch-icon', href: 'app/static/icon.svg' });
  }
  if (!window.parent.document.querySelector("link[rel='manifest']")) {
    addTag('link', { rel: 'manifest', href: 'app/static/manifest.json' });
  }
})();
</script>
""", height=0)

st.markdown("""
<style>
a.article-link {
    display: block;
    text-decoration: none;
    color: inherit;
    padding: 6px 2px;
    font-size: 0.9em;
    line-height: 1.4;
}
a.article-link:visited { color: #aaa; }
.article-meta { font-size: 0.78em; color: #999; }
a.article-link:visited .article-meta { color: #bbb; }
.cat-badge {
    display: inline-block;
    border-radius: 3px;
    padding: 1px 6px;
    font-size: 0.68em;
    font-weight: bold;
    color: #fff;
    margin-right: 4px;
    vertical-align: middle;
}
</style>
""", unsafe_allow_html=True)

# ── サイドバー ────────────────────────────────────────────────
with st.sidebar:
    st.header("設定")

    fetch_button = st.button("ニュースを取得する", type="primary", use_container_width=True)

    st.subheader("カテゴリ")

    cat_mode = st.radio("絞り込みモード", ["OR", "AND"], key="opt_cat_mode", horizontal=True)
    use_and = (cat_mode == "AND")

    for cat in st.session_state.categories:
        if f"cat_{cat}" not in st.session_state:
            st.session_state[f"cat_{cat}"] = cat in st.session_state.get("checked_cats", set())

    col_all, col_none = st.columns(2)
    with col_all:
        if st.button("全選択", use_container_width=True):
            for cat in st.session_state.categories:
                st.session_state[f"cat_{cat}"] = True
            st.rerun()
    with col_none:
        if st.button("全解除", use_container_width=True):
            for cat in st.session_state.categories:
                st.session_state[f"cat_{cat}"] = False
            st.rerun()

    selected = []
    for cat in st.session_state.categories:
        color = get_cat_color(cat)
        col_dot, col_chk = st.columns([1, 8])
        with col_dot:
            st.markdown(
                f'<div style="width:10px;height:10px;border-radius:2px;'
                f'background:{color};margin-top:10px;"></div>',
                unsafe_allow_html=True,
            )
        with col_chk:
            if st.checkbox(cat, key=f"cat_{cat}"):
                selected.append(cat)

    with st.expander("カテゴリー管理"):
        with st.form("add_cat_form", clear_on_submit=True):
            new_cat = st.text_input("カテゴリ名を追加", placeholder="例：久保建英")
            if st.form_submit_button("追加") and new_cat.strip():
                name = new_cat.strip()
                if name not in st.session_state.categories:
                    st.session_state.categories.append(name)
                    st.session_state.keyword_map[name] = name
                    st.session_state.checked_cats = st.session_state.get("checked_cats", set())
                    st.session_state.checked_cats.add(name)
                    _save_all_settings()
                st.rerun()

        st.write("削除:")
        to_delete = None
        for cat in st.session_state.categories:
            color = get_cat_color(cat)
            col_name, col_del = st.columns([5, 2])
            with col_name:
                st.markdown(
                    f'<span style="display:inline-block;width:8px;height:8px;border-radius:2px;'
                    f'background:{color};margin-right:4px;vertical-align:middle;"></span>{cat}',
                    unsafe_allow_html=True,
                )
            with col_del:
                if st.button("削除", key=f"del_{cat}", use_container_width=True):
                    to_delete = cat

        if to_delete:
            st.session_state.categories.remove(to_delete)
            st.session_state.keyword_map.pop(to_delete, None)
            st.session_state.get("checked_cats", set()).discard(to_delete)
            _save_all_settings()
            st.rerun()

    st.subheader("オプション")
    max_items = st.slider("最大取得件数（カテゴリごと）", min_value=5, max_value=50, step=5, key="opt_max_items")
    days = st.slider("過去N日以内", min_value=1, max_value=30, step=1, key="opt_days")
    summary_enabled = st.checkbox("起動時のニュースダイジェストを表示する", key="opt_summary")
    youtube_enabled = st.checkbox("YouTube動画も取得する", key="opt_youtube")


# The digest is generated outside this app with the owner's existing ChatGPT access.
# This app never calls a metered generative AI API.
DAILY_SUMMARY_URL = "https://raw.githubusercontent.com/711brendan7/marinos-news/main/marinos_news/daily_summary.json"

@st.cache_data(ttl=600, show_spinner=False)
def load_daily_summary():
    def validated(data):
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise ValueError("Invalid digest")
        generated = datetime.fromisoformat(data["generated_at"])
        if generated.tzinfo is None:
            raise ValueError("Missing timezone")
        rows = data.get("items")
        if not isinstance(rows, list) or len(rows) > 30:
            raise ValueError("Invalid items")
        for row in rows:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("category", "summary", "source", "url", "published")):
                raise ValueError("Invalid item")
            u = urlsplit(row["url"])
            if u.scheme != "https" or not u.hostname or len(row["summary"]) > 1000:
                raise ValueError("Invalid digest link")
        return data
    try:
        response = requests.get(DAILY_SUMMARY_URL, timeout=5)
        response.raise_for_status()
        if len(response.content) > 100000:
            raise ValueError("Oversized digest")
        return validated(response.json())
    except Exception:
        try:
            with open(os.path.join(os.path.dirname(__file__), "daily_summary.json"), encoding="utf-8") as f:
                return validated(json.load(f))
        except Exception:
            return None

def render_current_digest(df):
    """Free, deterministic headline selection; not an AI-generated summary."""
    st.subheader("📰 今回のニュースダイジェスト")
    st.caption("起動時・ニュース取得時の最新見出しから抽出。AI APIは利用しません。")
    if df.empty:
        st.caption("新しい記事が見つかりませんでした。")
        return
    seen = set()
    chosen = []
    counts = {}
    for _, row in df.iterrows():
        title = str(row.get("タイトル", "")).strip()
        url = str(row.get("URL", "")).strip()
        categories = row.get("カテゴリー", [])
        category = categories[0] if isinstance(categories, list) and categories else "その他"
        key = "".join(title.split())
        if not title or key in seen or counts.get(category, 0) >= 3:
            continue
        seen.add(key)
        counts[category] = counts.get(category, 0) + 1
        chosen.append((category, title, str(row.get("配信元", "")), url))
        if len(chosen) == 10:
            break
    for category, title, source, url in chosen:
        st.caption(category + ("・" + source if source else ""))
        st.write(title)
        if urlsplit(url).scheme in ("http", "https") and urlsplit(url).hostname:
            st.link_button("記事を開く", url)
    with st.expander("契約済みChatGPTで詳しく要約する"):
        st.caption("下の指示をコピーしてChatGPTで送信してください。追加の従量課金APIは使いません。")
        prompt = ("次の公開ニュースの見出しをテーマ別に3〜5文でまとめ、確認できないことは推測しないでください。"
                  "必要ならリンクを確認し、重要な記事のURLを添えてください。\\n\\n" +
                  "\\n".join(f"{category}：{title}（{source}） {url}" for category,title,source,url in chosen))
        st.code(prompt, language=None)
        st.link_button("ChatGPTを開く", "https://chatgpt.com/")

def render_daily_summary(selected):
    digest = load_daily_summary()
    st.subheader("🤖 前回までのChatGPT確認済み要約")
    if not digest:
        st.caption("要約がまだありません。記事一覧は通常どおり利用できます。")
        return
    generated = datetime.fromisoformat(digest["generated_at"])
    age = datetime.now(timezone.utc) - generated
    st.caption("更新： " + generated.strftime("%Y/%m/%d %H:%M %Z") + "（追加の従量課金AI APIなし）")
    if age.total_seconds() > 36 * 3600:
        st.warning("前回の要約を表示しています。新しいニュースの一覧は下から確認できます。")
    items = [row for row in digest["items"] if row["category"] in selected]
    if not items:
        st.caption("選択カテゴリーの確認済み要約はまだありません。")
        return
    for row in items:
        st.caption(row["category"] + "・" + row["source"] + "・" + row["published"])
        st.write(row["summary"])
        st.link_button("元の記事を開く", row["url"], use_container_width=False)


def render_articles(df: pd.DataFrame):
    if df.empty:
        st.warning("ニュースが見つかりませんでした。")
        return

    articles_data = []
    for _, row in df.iterrows():
        cats = row.get("カテゴリー", [])
        if not isinstance(cats, list):
            cats = []
        articles_data.append({
            "url": str(row["URL"]),
            "title": str(row["タイトル"]),
            "source": str(row["配信元"]),
            "date": str(row["公開日時"]),
            "categories": cats,
        })

    cat_colors = {cat: get_cat_color(cat) for cat in st.session_state.categories}
    articles_json = json.dumps(articles_data, ensure_ascii=False)
    colors_json = json.dumps(cat_colors, ensure_ascii=False)
    height = max(200, len(articles_data) * 82 + 30)

    html = (
        """
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;background:transparent}
.wrap{overflow:hidden;border-bottom:1px solid #e8e8e8}
.item{background:#fff;padding:9px 4px;touch-action:pan-y;cursor:pointer;-webkit-user-select:none;user-select:none;will-change:transform}
.row{display:flex;justify-content:space-between;align-items:flex-start}
.badges{flex:1;min-width:0}
.badge{display:inline-block;border-radius:3px;padding:1px 5px;font-size:10px;font-weight:700;color:#fff;margin-right:3px}
.bm{font-size:14px;flex-shrink:0;padding-left:4px;visibility:hidden}
.bm.on{visibility:visible}
.title{font-size:13.5px;font-weight:600;line-height:1.4;color:#1c1c1e;margin:3px 0 2px}
.meta{font-size:11px;color:#999}
.item.read .title{color:#aaa;font-weight:400}
.item.read .meta{color:#ccc}
.empty{padding:20px;text-align:center;color:#999;font-size:13px}
</style>
<div id="list"></div>
<script>
var BLOCKED_KEY='blocked_news_urls';
var SAVED_KEY='saved_news_urls';
var READ_KEY='read_news_urls';
var articles=__ARTICLES__;
var catColors=__COLORS__;
function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function getSet(k){try{return new Set(JSON.parse(localStorage.getItem(k)||'[]'));}catch(e){return new Set();}}
function saveSet(k,s){localStorage.setItem(k,JSON.stringify([...s]));}
function addBlocked(url){var s=getSet(BLOCKED_KEY);s.add(url);saveSet(BLOCKED_KEY,s);}
function toggleSaved(url){var s=getSet(SAVED_KEY);if(s.has(url)){s.delete(url);}else{s.add(url);}saveSet(SAVED_KEY,s);return s.has(url);}
function addRead(url){var s=getSet(READ_KEY);s.add(url);saveSet(READ_KEY,s);}
var swipeMoved=false;
function render(){
  var blocked=getSet(BLOCKED_KEY);
  var saved=getSet(SAVED_KEY);
  var read=getSet(READ_KEY);
  var visible=articles.filter(function(a){return !blocked.has(a.url);});
  var list=document.getElementById('list');
  if(!visible.length){list.innerHTML='<div class="empty">表示できるニュースがありません</div>';return;}
  list.innerHTML=visible.map(function(a,i){
    var badges=(a.categories||[]).map(function(c){
      return '<span class="badge" style="background:'+(catColors[c]||'#8e8e93')+'">'+esc(c)+'</span>';
    }).join('');
    var bm='<span class="bm'+(saved.has(a.url)?' on':'')+'">🔖</span>';
    var readCls=read.has(a.url)?' read':'';
    return '<div class="wrap" id="w'+i+'">'
      +'<div class="item'+readCls+'" id="it'+i+'">'
      +'<div class="row"><div class="badges">'+badges+'</div>'+bm+'</div>'
      +'<div class="title">'+esc(a.title)+'</div>'
      +'<div class="meta">'+esc(a.source)+' ｜ '+esc(a.date)+'</div>'
      +'</div></div>';
  }).join('');
  function markRead(item,url){
    addRead(url);
    item.classList.add('read');
    var t=item.querySelector('.title');var m=item.querySelector('.meta');
    if(t){t.style.color='#aaa';t.style.fontWeight='400';}
    if(m){m.style.color='#ccc';}
  }
  visible.forEach(function(a,i){
    var item=document.getElementById('it'+i);
    if(read.has(a.url)){
      var t=item.querySelector('.title');var m=item.querySelector('.meta');
      if(t){t.style.color='#aaa';t.style.fontWeight='400';}
      if(m){m.style.color='#ccc';}
    }
    item.addEventListener('click',function(){
      if(!swipeMoved&&a.url.startsWith('http')){
        markRead(item,a.url);
        window.open(a.url,'_blank');
      }
    });
    attachSwipe(item,a.url,i,function(){markRead(item,a.url);});
  });
}
function attachSwipe(item,url,idx,onTap){
  var sx,sy,cx=0,tracking=false;
  var DEL_THR=100,SAVE_THR=60;
  item.addEventListener('touchstart',function(e){
    sx=e.touches[0].clientX;sy=e.touches[0].clientY;tracking=true;swipeMoved=false;
    item.style.transition='none';item.style.background='';
  },{passive:true});
  item.addEventListener('touchmove',function(e){
    if(!tracking)return;
    var dx=e.touches[0].clientX-sx,dy=e.touches[0].clientY-sy;
    if(!swipeMoved&&Math.abs(dy)>Math.abs(dx)+5){tracking=false;return;}
    if(Math.abs(dx)>15)swipeMoved=true;
    cx=dx;
    item.style.transform='translateX('+cx+'px)';
    if(cx<-20){item.style.background='rgba(255,59,48,'+Math.min(0.25,(-cx-20)/200)+')';}
    else if(cx>15){item.style.background='rgba(52,199,89,'+Math.min(0.25,(cx-15)/120)+')';}
    else{item.style.background='';}
  },{passive:true});
  item.addEventListener('touchend',function(){
    if(!tracking)return;tracking=false;
    item.style.background='';
    if(cx<-DEL_THR){
      item.style.transition='transform 0.22s ease';
      item.style.transform='translateX(-110%)';
      setTimeout(function(){
        addBlocked(url);
        var w=document.getElementById('w'+idx);
        if(w){w.style.overflow='hidden';w.style.transition='max-height 0.18s ease,opacity 0.18s ease';w.style.maxHeight=w.offsetHeight+'px';w.style.opacity='1';
          requestAnimationFrame(function(){w.style.maxHeight='0';w.style.opacity='0';});
          setTimeout(function(){if(w)w.remove();},200);}
      },220);
    }else if(cx>SAVE_THR){
      var isSaved=toggleSaved(url);
      item.style.transition='transform 0.2s ease';
      item.style.transform='translateX(0)';
      var bm=item.querySelector('.bm');
      if(bm){bm.classList.toggle('on',isSaved);}
      if(isSaved){
        item.style.background='rgba(52,199,89,0.18)';
        setTimeout(function(){item.style.transition='background 0.5s ease';item.style.background='';},300);
      }
    }else{
      item.style.transition='transform 0.2s ease';
      item.style.transform='translateX(0)';
      if(!swipeMoved&&onTap)onTap();
    }
    cx=0;
  },{passive:true});
}
render();
</script>"""
        .replace("__ARTICLES__", articles_json)
        .replace("__COLORS__", colors_json)
    )

    st.components.v1.html(html, height=height, scrolling=False)


# ── タブ ────────────────────────────────────────────────────
auto_fetch = "df_news" not in st.session_state
tab_news, tab_help = st.tabs(["📰 ニュース", "❓ 使い方"])

# ── ニュース取得・表示 ────────────────────────────────────────
with tab_news:
    if fetch_button or auto_fetch:
        if not selected:
            st.warning("カテゴリを1つ以上選択してください。")
            st.stop()

        per_cat: dict = {}
        with st.spinner("ニュースを取得中..."):
            for label in selected:
                kw = st.session_state.keyword_map.get(label, label)
                df_kw = fetch_marinos_news(keyword=kw, max_items=max_items, days=days)
                if not df_kw.empty:
                    df_kw = df_kw.copy()
                    df_kw["カテゴリー"] = [[label]] * len(df_kw)
                per_cat[label] = df_kw

        # URLごとにカテゴリーをマージ → OR/ANDフィルタ
        url_cats: dict = {}
        url_rows: dict = {}
        for label, df_kw in per_cat.items():
            for _, row in df_kw.iterrows():
                url = row["URL"]
                if url not in url_cats:
                    url_cats[url] = []
                    url_rows[url] = row.to_dict()
                if label not in url_cats[url]:
                    url_cats[url].append(label)

        selected_set = set(selected)
        rows = []
        for url, cats in url_cats.items():
            if use_and and len(selected) > 1 and not selected_set.issubset(set(cats)):
                continue
            r = url_rows[url].copy()
            r["カテゴリー"] = cats
            rows.append(r)

        df_news = pd.DataFrame(rows) if rows else pd.DataFrame()
        if not df_news.empty:
            df_news = df_news.sort_values("公開日時", ascending=False, na_position="last")
            df_news = df_news.reset_index(drop=True)
        st.session_state.df_news = df_news

        df_yt = pd.DataFrame()
        if youtube_enabled:
            try:
                api_key = st.secrets.get("YOUTUBE_API_KEY", "")
            except FileNotFoundError:
                api_key = ""

            if api_key:
                yt_frames = []
                with st.spinner("YouTube動画を取得中..."):
                    for label in selected:
                        kw = st.session_state.keyword_map.get(label, label)
                        df_kw = fetch_youtube_videos(keyword=kw, max_items=10, days=days, api_key=api_key)
                        if not df_kw.empty:
                            df_kw = df_kw.copy()
                            df_kw["カテゴリー"] = [[label]] * len(df_kw)
                            yt_frames.append(df_kw)
                if yt_frames:
                    df_yt = pd.concat(yt_frames, ignore_index=True)
                    df_yt = df_yt.drop_duplicates(subset=["URL"])
                    df_yt = df_yt.sort_values("公開日時", ascending=False, na_position="last")
                    df_yt = df_yt.reset_index(drop=True)
            else:
                st.warning("YouTube APIキーが設定されていません")
        st.session_state.df_yt = df_yt

    if "df_news" in st.session_state:
        if summary_enabled:
            render_current_digest(st.session_state.df_news)
            with st.expander("ChatGPTで確認済みの参考要約", expanded=False):
                render_daily_summary(selected)

        if st.session_state.df_news.empty:
            st.warning("ニュースが見つかりませんでした。")
        else:
            df_news = st.session_state.df_news
            cats_in_data = sorted(set(
                c for row_cats in df_news["カテゴリー"].tolist()
                for c in (row_cats if isinstance(row_cats, list) else [])
            ))
            c1, c2 = st.columns([2, 2])
            with c1:
                st.success(f"{len(df_news)} 件")
            with c2:
                sort_key = st.selectbox("並び順", SORT_OPTIONS, label_visibility="collapsed")
            cat_filter = st.multiselect(
                "カテゴリーで絞り込み",
                cats_in_data,
                placeholder="全カテゴリー（絞り込みなし）",
                label_visibility="collapsed",
            )
            df_view = sort_df(df_news, sort_key)
            if cat_filter:
                df_view = df_view[df_view["カテゴリー"].apply(
                    lambda x: bool(set(cat_filter) & set(x if isinstance(x, list) else []))
                )].reset_index(drop=True)
            render_articles(df_view)

        if youtube_enabled and "df_yt" in st.session_state and not st.session_state.df_yt.empty:
            st.subheader("▶️ YouTube 動画")
            st.success(f"{len(st.session_state.df_yt)} 件の動画を取得しました")
            render_articles(st.session_state.df_yt)
    else:
        st.info("左のサイドバーにある「ニュースを取得する」ボタンを押してください。")

# ── 使い方 ────────────────────────────────────────────────────
with tab_help:
    st.markdown("## 使い方")

    st.markdown("### 📰 ニュースを取得する")
    st.markdown("""
左のサイドバーにある **「ニュースを取得する」** ボタンを押すと、
Google ニュース・Yahoo! ニュース・スポニチ・日刊スポーツ・YouTube から最新記事を取得します。
アプリを開くと自動的に取得します。
    """)

    st.markdown("### 🔍 カテゴリーで絞り込む")
    st.markdown("""
サイドバーのチェックボックスで表示したいカテゴリーを選択します。

| モード | 動作 |
|---|---|
| **OR** | 選択したカテゴリーのどれか1つが一致する記事を表示 |
| **AND** | 選択したカテゴリーすべてが一致する記事を表示 |
    """)

    st.markdown("### ↕️ 並び替え")
    st.markdown("""
記事リスト上部のドロップダウンで並び順を切り替えられます。

| オプション | 内容 |
|---|---|
| 新着順 ↓ | 新しい記事から順に表示（デフォルト） |
| 古い順 ↑ | 古い記事から順に表示 |
| カテゴリー ↑ | カテゴリー名の昇順 |
| カテゴリー ↓ | カテゴリー名の降順 |
    """)

    st.markdown("### スワイプ操作")
    st.markdown("""
| スワイプ方向 | 動作 |
|---|---|
| ⬅️ 左にスワイプ（約100px以上） | 記事を**削除** — 次回以降も非表示 |
| ➡️ 右にスワイプ（約60px以上） | 記事を**保存**🔖 — アプリを閉じても保持 |

- 保存済み記事のタイトル右上に 🔖 マークが表示されます
- もう一度右スワイプで保存解除
- 削除・保存状態はブラウザのローカルストレージに永続保存されます
    """)

    st.markdown("### 🤖 AI要約")
    st.markdown("""
毎日、ChatGPTで事前作成したニュース要約を記事一覧の上部に表示します。\nこのアプリから従量課金のAI APIを呼び出すことはありません。\n更新日時と参照記事を表示し、要約がなくても通常のニュース一覧は利用できます。
    """)

    st.markdown("### ➕ カテゴリーを追加・削除する")
    st.markdown("""
サイドバーの **「カテゴリー管理」** を開くと、キーワードの追加・削除ができます。

- **追加**: キーワードを入力して「追加」ボタンをタップ
- **削除**: 各カテゴリーの「削除」ボタンをタップ
- 設定はこのデバイスに保存されます
    """)

    st.markdown("### ⚙️ 取得オプション")
    st.markdown("""
| オプション | 内容 |
|---|---|
| 最大取得件数 | カテゴリーごとに取得する記事の上限（5〜50件） |
| 過去N日以内 | 何日前までの記事を取得するか（1〜30日） |
| YouTube動画も取得する | YouTube の関連動画も一緒に取得する |
    """)

# ── 設定保存（毎回） ──────────────────────────────────────────
_save_all_settings()
