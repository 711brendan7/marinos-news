const Watch = (() => {
const LS_URL   = 'realestate_gas_url';
const LS_TOKEN = 'realestate_gas_token';
const LS_SEEN  = 'realestate_seen_max';    // 前回までに見た最新の取得日時
const LS_SEEN_INIT = 'realestate_seen_init'; // 初期化済みフラグ
const LS_CACHE = 'realestate_cache';         // 前回取得した一覧。起動直後の即描画に使う
const LS_LASTRUN = 'realestate_lastrun';     // 最終巡回の日時と結果。起動直後から出すため保存する

let gasUrl = localStorage.getItem(LS_URL)   || '';
let token  = localStorage.getItem(LS_TOKEN) || '';
let allProps = [];

let seenThreshold = localStorage.getItem(LS_SEEN) || '';  // これより新しい取得日時がNEW
let lastDiag = '';

// ── アプリアイコンのバッジ表示（Web Push）───────────────────
// realestate/scraper.py の .env の VAPID_PUBLIC_KEY と同じ値。秘密鍵は Mac 側にのみ置く。
const VAPID_PUBLIC_KEY = 'BPfDxGXMXtAtmRLyV2sj71t2yWzPRQm2EiNudWqBheNR4PIACWpIGG4u3k1RsI1i7pox8wTSwQFoBPgF9c9knRk';
const LS_PUSH_SUB = 'realestate_push_subscribed';

function urlB64ToUint8Array(base64String) {
  const padding = '='.repeat((4 - base64String.length % 4) % 4);
  const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(base64);
  return Uint8Array.from([...raw].map(c => c.charCodeAt(0)));
}
// The Watch worker retains its own subscription and scope. serviceWorker.ready
// on the integrated page would wait for the REINS worker instead.
async function watchRegistration() {
  const reg = await navigator.serviceWorker.register('../watch/sw.js');
  if (reg.active) return reg;
  const worker = reg.installing || reg.waiting;
  if (!worker) throw new Error('通知の準備ができていません。');
  await new Promise((resolve,reject) => {
    function changed() {
      if (!['activated','redundant'].includes(worker.state)) return;
      worker.removeEventListener('statechange',changed);
      if (worker.state === 'activated') resolve();
      else reject(new Error('通知の登録に失敗しました。'));
    }
    worker.addEventListener('statechange',changed);
    changed();
  });
  return reg;
}
async function initPush() {
  // アプリを開いた＝新着を確認しにきたタイミングなのでバッジは消す（SW側のカウンタも0に戻す）
  try { if ('clearAppBadge' in navigator) await navigator.clearAppBadge(); } catch (_) {}

  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) return;  // 非対応ブラウザ
  const btn = document.getElementById('watch-push-btn');
  if (Notification.permission === 'granted' && localStorage.getItem(LS_PUSH_SUB) === '1') {
    btn.style.display = 'none';
    // 購読が切れていないか静かに確認（ユーザー操作なしで再subscribe可能）
    try {
      const reg = await watchRegistration();
      if (reg.active) reg.active.postMessage({ type: 'clearBadge' });
      const sub = await reg.pushManager.getSubscription();
      if (!sub) await subscribePush(reg);
    } catch (_) {}
  } else if (Notification.permission === 'denied') {
    btn.style.display = 'none';
  } else {
    btn.style.display = 'inline-block';
  }
}
async function subscribePush(reg) {
  const sub = await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: urlB64ToUint8Array(VAPID_PUBLIC_KEY),
  });
  await fetch(gasUrl, {
    method: 'POST',
    body: JSON.stringify({ token, action: 'pushSubscribe', endpoint: sub.endpoint, subscription: sub.toJSON() }),
  });
  localStorage.setItem(LS_PUSH_SUB, '1');
  return sub;
}
async function enablePush() {
  const btn = document.getElementById('watch-push-btn');
  try {
    const perm = await Notification.requestPermission();
    if (perm !== 'granted') { alert('通知が許可されませんでした。設定アプリから許可できます。'); return; }
    await subscribePush(await watchRegistration());
    btn.style.display = 'none';
    alert('新着通知をオンにしました。以後、新着があるとアプリアイコンに件数バッジが表示されます。');
  } catch (e) {
    alert('通知の設定に失敗しました: ' + (e.message || e));
  }
}

let sheetRequest = 0;
const watchEl = id => document.getElementById('watch-' + id);

function openImport() {
  watchEl('setup-view').style.display = 'block';
  watchEl('main-view').style.display = 'none';
  watchEl('back').hidden = !allProps.length;
}

function closeImport() {
  watchEl('setup-view').style.display = 'none';
  watchEl('main-view').style.display = 'block';
}

function init() {
  prepareWatchMarkets();
  const connected = Boolean(gasUrl && token);
  const cached = renderFromCache();
  watchEl('scrape-btn').style.display = connected ? '' : 'none';
  watchEl('import-options').hidden = connected;
  if (connected) {
    ++sheetRequest;
    closeImport();
    showLastRunFromCache();
    fetchLastRun();
    loadProps(cached);
    initPush();
  } else {
    watchEl('push-btn').style.display = 'none';
    if (cached) closeImport();
    else openImport();
    reloadSheet();
  }
}

function listingsFromCSV(text) {
  const rows = parseCSV(text.replace(/^\uFEFF/, ''));
  const names = ['取得日時','会社名','物件名・タイトル','価格・賃料','所在地','面積・間取り','物件URL','会社URL'];
  const header = rows.findIndex(row => names.every(name => row.includes(name)));
  if (header < 0) throw new Error('「物件情報」シートのCSVを選んでください。');
  const keys = ['date','company','title','price','address','layout','url','source','priceChange'];
  const indices = [...names, '価格変更'].map(name => rows[header].indexOf(name));
  // 初期のシートでは価格変更が見出しのないI列に入っている。
  if (indices[8] === -1 && indices[7] === 7 && !rows[header][8]) indices[8] = 8;
  const props = [];
  for (const row of rows.slice(header + 1)) {
    if (!row[indices[6]]?.trim()) continue;
    const p = Object.fromEntries(keys.map((key, i) => [key, row[indices[i]] || '']));
    p.date = p.date.replace(/^(\d{4})[/-](\d{1,2})[/-](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$/, (_,y,m,d,h,min,sec) =>
      y+'-'+m.padStart(2,'0')+'-'+d.padStart(2,'0')+' '+h.padStart(2,'0')+':'+min+':'+(sec || '00'));
    for (const [label,field] of [['販売状況','saleStatus'],['取引状況','tradeStatus'],['物件種目','ptype'],['マンション名','buildingName']]) {
      const index = rows[header].indexOf(label);
      if (index >= 0 && row[index]) p[field] = row[index];
    }
    props.push(p);
  }
  if (!props.length) throw new Error('CSVに物件URLのある行がありません。');
  return props;
}

function importSheet(csv) {
  const props = listingsFromCSV(csv);
  // 保存に失敗した場合は以前の一覧を保持して、やり直せるようにする。
  localStorage.setItem(LS_CACHE, JSON.stringify(props));
  const maxDate = applyProps(props);
  if (!localStorage.getItem(LS_SEEN_INIT)) {
    localStorage.setItem(LS_SEEN_INIT, '1');
    seenThreshold = maxDate;
    render();
  }
  if (maxDate > (localStorage.getItem(LS_SEEN) || '')) localStorage.setItem(LS_SEEN, maxDate);
  closeImport();
}

function sheetStatus(message) {
  watchEl('import-status').textContent = message;
  watchEl('last-run').textContent = message;
}

async function reloadSheet() {
  const request = ++sheetRequest;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 8000);
  sheetStatus(allProps.length ? '保存済みの一覧を表示中。元シートを確認しています…' : '元シートを確認しています…');
  try {
    const res = await fetch(watchEl('sheet-csv').href, {credentials:'include', cache:'no-store', signal:ctrl.signal});
    if (!res.ok) throw new Error();
    const csv = await res.text();
    if (request !== sheetRequest) return;
    importSheet(csv);
    sheetStatus('元シートから ' + allProps.length + ' 件を取得しました。');
  } catch (_) {
    if (request !== sheetRequest) return;
    sheetStatus(allProps.length ? 'この端末の保存済み一覧です。元シートの取得には「引き継ぎ設定」からCSVを選択できます。' :
      '元シートを自動で読み込めませんでした。閲覧できるGoogleアカウントで下のリンクを開いてください。');
  } finally {
    clearTimeout(timer);
  }
}

watchEl('import-file').addEventListener('change', async event => {
  const file = event.target.files[0];
  if (!file) return;
  const request = ++sheetRequest;
  try {
    const csv = await file.text();
    if (request !== sheetRequest) return;
    importSheet(csv);
    sheetStatus('CSVから ' + allProps.length + ' 件を引き継ぎました。');
  } catch (err) {
    if (request === sheetRequest) sheetStatus('読み込みに失敗しました。' + (err.message || 'CSVを確認してください。'));
  } finally {
    event.target.value = '';
  }
});

function saveConfig() {
  const url = document.getElementById('watch-cfg-url').value.trim();
  const tok = document.getElementById('watch-cfg-token').value.trim();
  if (!url || !tok) { alert('URLとトークンを入力してください'); return; }
  localStorage.setItem(LS_URL, url); localStorage.setItem(LS_TOKEN, tok);
  gasUrl = url; token = tok; init();
}

function showError(msg, detail) {
  const box = document.getElementById('watch-errbox');
  box.style.display = 'block';
  box.innerHTML =
    `<div>${escapeHtml(msg)}</div>` +
    (detail ? `<div class="err-detail">${escapeHtml(detail)}</div>` : '') +
    `<button class="btn-retry" onclick="Watch.reload()">再試行</button>` +
    `<button class="btn-reset" onclick="Watch.resetConfig()">接続設定をやり直す</button>`;
}
function resetConfig() {
  localStorage.removeItem(LS_URL);
  localStorage.removeItem(LS_TOKEN);
  gasUrl = ''; token = '';
  document.getElementById('watch-errbox').style.display = 'none';
  init();
}

// ── 最終巡回日時の表示 ──────────────────────────────────
// 新着ゼロでも常に画面上部に出す。取得失敗を含む結果は警告色にする。
function showLastRun(data) {
  const el = document.getElementById('watch-last-run');
  if (!data || !data.lastRun) {
    el.textContent = '🕒 最終巡回 —（未取得）';
    el.classList.remove('warn');
    return;
  }
  el.textContent = `🕒 最終巡回 ${data.lastRun}` + (data.lastResult ? `（${data.lastResult}）` : '');
  el.classList.toggle('warn', /[⚠]|失敗/.test(data.lastResult || ''));
}
function showLastRunFromCache() {
  try { showLastRun(JSON.parse(localStorage.getItem(LS_LASTRUN) || 'null')); }
  catch (_) { showLastRun(null); }
}
// GAS は混雑時に 404 や数十秒の遅延を返す。ここで黙って失敗すると
// キャッシュの古い日時が残り続けるので、一覧取得と同じく引き直す。
async function fetchLastRun() {
  const qs = new URLSearchParams({ token, action: 'scrapeStatus' }).toString();
  for (let attempt = 1; attempt <= 3; attempt++) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 25000);
    try {
      const res = await fetch(`${gasUrl}?${qs}`,
        { redirect: 'follow', cache: 'no-store', signal: ctrl.signal });
      clearTimeout(timer);
      if (res.ok) {
        const data = await res.json();
        if (data && data.lastRun) {
          showLastRun(data);
          try {
            localStorage.setItem(LS_LASTRUN,
              JSON.stringify({ lastRun: data.lastRun, lastResult: data.lastResult }));
          } catch (_) { /* 容量超過時は諦める */ }
          return;
        }
        if (data && data.error) { showLastRun(null); return; }  // トークン不一致など
      }
    } catch (_) {
      clearTimeout(timer);
    }
    if (attempt < 3) await new Promise(r => setTimeout(r, 2000));
  }
  // 3回とも取れなかった。キャッシュの日時を出したままだと最新と区別がつかないので明示する。
  const el = document.getElementById('watch-last-run');
  if (el && el.textContent && !el.textContent.includes('更新できず')) {
    el.textContent += '（更新できず）';
    el.classList.add('warn');
  }
}

// ── 手動巡回トリガー ────────────────────────────────────
let scrapePollTimer = null;

function setScrapeStatus(msg) {
  const el = document.getElementById('watch-scrape-status');
  el.style.display = 'block';
  el.textContent = msg;
}

async function requestScrape() {
  const btn = document.getElementById('watch-scrape-btn');
  btn.disabled = true;
  setScrapeStatus('🕐 巡回をリクエスト中…');
  try {
    const qs = new URLSearchParams({ token, action: 'requestScrape' }).toString();
    const res = await fetch(`${gasUrl}?${qs}`, { redirect: 'follow' });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    setScrapeStatus('🏃 巡回を開始しました。完了までお待ちください（1〜3分）…');
    pollScrapeStatus(0);
  } catch (e) {
    setScrapeStatus('⚠️ 巡回リクエストに失敗しました: ' + (e.message || e));
    btn.disabled = false;
  }
}

async function pollScrapeStatus(tries) {
  if (scrapePollTimer) clearTimeout(scrapePollTimer);
  if (tries > 90) {  // 約6分でタイムアウト
    setScrapeStatus('⏱️ 時間がかかっています。しばらくして「更新」を押してください。');
    document.getElementById('watch-scrape-btn').disabled = false;
    return;
  }
  try {
    const qs = new URLSearchParams({ token, action: 'scrapeStatus' }).toString();
    const res = await fetch(`${gasUrl}?${qs}`, { redirect: 'follow' });
    const data = await res.json();
    if (data.status) setScrapeStatus(data.status);
    // 処理済み（pending=false）なら終了。✅ なら一覧を更新、⚠️（失敗）なら状態を出したまま再押下可に
    if (!data.pending && /[✅⚠]/.test(data.status || '')) {
      document.getElementById('watch-scrape-btn').disabled = false;
      fetchLastRun();
      if (/✅/.test(data.status)) await loadProps(allProps.length > 0);
      return;
    }
  } catch (_) { /* 一時的なエラーは無視して継続 */ }
  scrapePollTimer = setTimeout(() => pollScrapeStatus(tries + 1), 4000);
}

// 物件配列を描画に反映する。起動直後のキャッシュ描画と本体の描画で同じ経路を通す。
// 戻り値は取得日時の最大値（既読化の判定に使う）。
function applyProps(props) {
  allProps = props.map(p => p.company === 'ドリームプランニング' && /価格変更/.test(p.title) && !p.priceChange
    ? {...p,priceChange:'掲載元に価格変更の表示あり'} : p);
  seenThreshold = localStorage.getItem(LS_SEEN) || '';
  render();
  return allProps.reduce((m, p) => p.date > m ? p.date : m, '');
}

// 前回の一覧で即描画する（GASの応答は数秒〜数十秒かかるため、待たずに中身を出す）。
// 既読化はここでは行わない＝NEW判定は本体取得時のみ動かす。
function renderFromCache() {
  const raw = localStorage.getItem(LS_CACHE);
  if (!raw) return false;
  try {
    const props = JSON.parse(raw);
    if (!Array.isArray(props) || !props.length) return false;
    applyProps(props);
    return true;
  } catch (_) { return false; }
}

async function loadProps(keepView) {
  if (keepView) {
    document.getElementById('watch-updating').style.display = 'inline';
  } else {
    document.getElementById('watch-spinner').style.display = 'block';
    document.getElementById('watch-list').innerHTML = '';
  }
  document.getElementById('watch-errbox').style.display  = 'none';

  // URL 形式の軽いチェック
  if (!/^https:\/\/script\.google\.com\/macros\/s\/.+\/exec/.test(gasUrl)) {
    document.getElementById('watch-spinner').style.display = 'none';
    showError('GAS デプロイ URL の形式が正しくないようです。', '末尾が /exec の「ウェブアプリ URL」を貼り付けてください: ' + gasUrl);
    return;
  }

  // GAS の応答は同じ内容でも 2秒〜80秒とばらつき、混雑時は一時的に 404 を返す。
  // 遅い応答を待ち続けるより引き直した方が速いので、1回あたり25秒で見切って3回試す。
  let timer = null;
  try {
    const qs  = new URLSearchParams({ token, action: 'list' }).toString();
    let res;
    for (let attempt = 1; ; attempt++) {
      const ctrl = new AbortController();
      timer = setTimeout(() => ctrl.abort(), 25000);
      try {
        res = await fetch(`${gasUrl}?${qs}`, { redirect: 'follow', signal: ctrl.signal });
        clearTimeout(timer);
        if (res.status !== 404 || attempt >= 3) break;
      } catch (e) {
        clearTimeout(timer);
        if (attempt >= 3) throw e;
      }
      await new Promise(r => setTimeout(r, 2000));
    }
    lastDiag = `URL: ${gasUrl}\nHTTP: ${res.status} ${res.redirected ? '(redirected→' + res.url.slice(0, 60) + '…)' : ''}`;
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const text = await res.text();
    lastDiag += `\n応答先頭: ${text.slice(0, 160)}`;
    let data;
    try { data = JSON.parse(text); }
    catch(_) { throw new Error('JSONではない応答: ' + text.slice(0, 120)); }
    if (data.error) {
      showError('サーバーがエラーを返しました: ' + data.error,
        data.error === 'Unauthorized' ? 'SECRET_TOKEN が一致していません。' : '');
      return;
    }
    // URL取り違えの検知：物件用でないエンドポイントを弾く
    if (!Array.isArray(data.properties)) {
      const hint = Array.isArray(data.todos)
        ? 'これは TODO アプリの URL です。物件ウォッチ用の GAS URL（末尾が …Qr1Kkgo/exec）を入力してください。'
        : '応答に物件データ（properties）がありません。GAS URL が物件ウォッチ用か確認してください。';
      showError('URL が正しくないようです。', hint);
      return;
    }
    const maxDate = applyProps(data.properties);
    // 初回のみ: 既存を全て「既読」にして、以降に増えた物件だけNEWにする
    if (!localStorage.getItem(LS_SEEN_INIT)) {
      localStorage.setItem(LS_SEEN, maxDate);
      localStorage.setItem(LS_SEEN_INIT, '1');
      seenThreshold = maxDate;
      render();
    }
    try { localStorage.setItem(LS_CACHE, JSON.stringify(allProps)); } catch (_) { /* 容量超過時は諦める */ }
    document.getElementById('watch-updating').style.display = 'none';
    // 見た分は既読化（次回開くとNEWが消え、新たに増えた物件だけNEWになる）
    if (maxDate && maxDate > (localStorage.getItem(LS_SEEN) || '')) {
      localStorage.setItem(LS_SEEN, maxDate);
    }
    fetchLastRun();
  } catch(e) {
    console.error(e);
    // キャッシュで中身が出ているときは、更新の失敗で画面を消さない
    if (keepView) {
      const u = document.getElementById('watch-updating');
      u.textContent = '更新できませんでした';
      setTimeout(() => { u.style.display = 'none'; u.textContent = '更新中…'; }, 4000);
      return;
    }
    if (e.name === 'AbortError') {
      showError('応答がありません（3回試して届きませんでした）。', 'GAS が混雑している可能性があります。少し待って「更新」を押してください。');
    } else {
      showError('読み込みに失敗しました。', String(e && e.message || e));
    }
  } finally {
    clearTimeout(timer);
    document.getElementById('watch-spinner').style.display = 'none';
  }
}

function parseDate(s) {
  if (!s) return null;
  const d = new Date(String(s).replace(/\//g, '-').replace(' ', 'T'));
  return isNaN(d) ? null : d;
}
function isFresh(p) {
  // 前回見たとき以降に追加された物件だけ NEW（取得日時の文字列比較）
  if (!seenThreshold) return false;
  return String(p.date || '') > seenThreshold;
}

const selections = {area:new Set(), type:'', sale:'', profit:'', company:'', flags:new Set()};
const profitLabels = {ask:'売値で達成',offer:'指値で達成',review:'要査定'};
const flagLabels = {favorite:'お気に入り',changed:'価格変更'};
const favoriteKey = 'realestate_favorites_v1';
let favorites = new Set();
try { favorites = new Set(JSON.parse(localStorage.getItem(favoriteKey) || '[]')); } catch (_) {}
const statusKey = 'realestate_verified_status_v1';
let verified = {};
try { verified = JSON.parse(localStorage.getItem(statusKey) || '{}') || {}; } catch (_) {}
const saleOptions = ['販売中','申込みあり','紹介停止','成約','掲載外'];
const models = new WeakMap();
function saleFor(m) { return verified[m.key]?.status || m.sale; }

const groupNames = Object.keys(selections);
const pageSize = 40;
let visible = pageSize;

function model(p) {
  if (!models.has(p)) models.set(p, WatchListing.describe(p));
  return models.get(p);
}

function valuesFor(p, group) {
  const m = model(p);
  switch (group) {
    case 'area': return [m.area];
    case 'type': return [m.ptype];
    case 'sale': return [saleFor(m)];
    case 'company': return [p.company || '掲載元不明'];
    case 'profit': {
      if (m.ptype === '賃貸') return [];
      const input = watchEl('limit').querySelector('input');
      const limit = input.value !== '' && input.validity.valid ? input.valueAsNumber : -1;
      return Object.keys(profitLabels).filter(key => Appraisal.matchesFilter(m,key,limit));
    }
    case 'flags': return [favorites.has(m.key) && 'favorite', p.priceChange?.trim() && 'changed'].filter(Boolean);
  }
}

function drawGroups(counts) {
  for (const group of groupNames) {
    const current = selections[group], tally = counts[group];
    const fixed = group === 'profit' ? Object.keys(profitLabels) : group === 'flags' ? Object.keys(flagLabels) :
      group === 'sale' ? [...new Set(['販売中','掲載外','未確認', ...tally.keys()])] : [...tally.keys()];
    const selected = current instanceof Set ? [...current] : [current];
    const values = [...new Set([...fixed, ...selected])].filter(Boolean);
    if (['area','type','company'].includes(group)) values.sort((a,b)=>(tally.get(b)||0)-(tally.get(a)||0) || a.localeCompare(b,'ja'));
    const html = ['', ...values].map(value => {
      const active = current instanceof Set ? (value ? current.has(value) : !current.size) : current === value;
      const label = profitLabels[value] || flagLabels[value] || value || 'すべて';
      return '<button type="button" class="filter-btn'+(active?' active':'')+'" data-group="'+group+'" data-choice="'+
        escapeAttr(value)+'" aria-pressed="'+active+'">'+escapeHtml(label)+' <small>'+(tally.get(value)||0)+'</small></button>';
    }).join('');
    const bar = watchEl(group+'-bar');
    if (bar.innerHTML !== html) bar.innerHTML = html;
  }
}

function clearSearch() {
  selections.area.clear(); selections.flags.clear();
  selections.type = selections.company = selections.sale = selections.profit = '';
  watchEl('limit').querySelector('input').value = '15';
  watchEl('search').value = '';
  search();
}
function search() { visible = pageSize; render(); }

function render() {
  const query = WatchListing.clean(watchEl('search').value).toLowerCase();
  const words = query.split(/\s+/).filter(Boolean);
  const counts = Object.fromEntries(groupNames.map(group => [group,new Map()]));
  const list = [];
  for (const p of allProps) {
    const m = model(p);
    if (!words.every(word => (m.terms + saleFor(m)).includes(word))) continue;
    const values = groupNames.map(group => valuesFor(p,group));
    const misses = groupNames.filter((group,i) => {
      const choice = selections[group], row = values[i];
      if (group === 'area') return choice.size && !row.some(value => choice.has(value));
      if (group === 'flags') return [...choice].some(value => !row.includes(value));
      return choice && !row.includes(choice);
    });
    if (!misses.length) list.push(p);
    for (const [i,group] of groupNames.entries()) {
      if (misses.length && !(misses.length===1 && misses[0]===group)) continue;
      const tally = counts[group];
      tally.set('',(tally.get('')||0)+1);
      for (const key of values[i]) {
        if (group === 'flags' && [...selections.flags].some(flag => flag !== key && !values[i].includes(flag))) continue;
        tally.set(key,(tally.get(key)||0)+1);
      }
    }
  }
  drawGroups(counts);
  watchEl('limit').hidden = selections.profit !== 'offer';
  const labels = [...selections.area,selections.type,selections.sale,profitLabels[selections.profit],selections.company,
    ...[...selections.flags].map(flag=>flagLabels[flag]), query];
  watchEl('summary').textContent = labels.filter(Boolean).join(' · ');
  watchEl('clear').hidden = !labels.some(Boolean);
  const sort = watchEl('sort').value;
  list.sort((a,b) => {
    if (sort !== 'new') {
      const ap = model(a).price_man, bp = model(b).price_man;
      if (ap && bp && ap !== bp) return sort === 'low' ? ap-bp : bp-ap;
      if (Boolean(ap) !== Boolean(bp)) return ap ? -1 : 1;
    }
    return (parseDate(b.date)?.getTime() || 0) - (parseDate(a.date)?.getTime() || 0);
  });
  watchEl('more').hidden = list.length <= visible;
  watchEl('more').textContent = '次の'+Math.min(pageSize,Math.max(0,list.length-visible))+'件を表示';
  document.getElementById('watch-count').textContent =
    `${list.length} 件` + (allProps.length !== list.length ? ` / 全${allProps.length}件` : '');

  const el = document.getElementById('watch-list');
  if (!list.length) {
    if (allProps.length === 0) {
      // サーバーから0件：設定・接続の問題の可能性が高い
      el.innerHTML =
        '<div class="empty">サーバーから物件を取得できませんでした（0件）。<br>' +
        '接続設定が正しいか確認してください。' +
        (lastDiag ? '<pre style="text-align:left;white-space:pre-wrap;word-break:break-all;background:#f2f2f7;color:#636366;font-size:11px;padding:10px;border-radius:8px;margin-top:12px">' + escapeHtml(lastDiag) + '</pre>' : '') +
        '<div style="margin-top:14px">' +
        '<button class="btn-retry" style="padding:9px 16px;border:none;border-radius:9px;background:#007aff;color:#fff;font-weight:600;margin-right:8px" onclick="Watch.reload()">更新</button>' +
        '<button class="btn-reset" style="padding:9px 16px;border:none;border-radius:9px;background:#f2f2f7;color:#636366;font-weight:600" onclick="Watch.resetConfig()">接続設定をやり直す</button>' +
        '</div></div>';
    } else {
      // 読み込めているがフィルタ/検索で0件
      el.innerHTML = '<div class="empty">該当する物件がありません（絞り込みを解除してください）</div>';
    }
    return;
  }
  el.innerHTML = list.slice(0,visible).map(cardHtml).join('');
}

function cardHtml(p) {
  const fresh = isFresh(p);
  const m = model(p);
  const favorite = favorites.has(m.key);
  const pc = (p.priceChange || '').trim();
  const down = pc.indexOf('値下げ') >= 0;
  const meta = [];
  if (p.address) meta.push(`<div><span class="lbl">所在地</span>${escapeHtml(p.address)}</div>`);
  if (p.layout)  meta.push(`<div><span class="lbl">面積</span>${escapeHtml(p.layout)}</div>`);
  return `
    <div data-watch-row="${allProps.indexOf(p)}" class="card ${fresh ? 'fresh' : ''} ${pc ? 'changed' : ''}">
      <div class="card-top">
        <span class="ptype">${escapeHtml(m.ptype)}</span>
        <span class="company">${escapeHtml(p.company || '')}</span>
        ${fresh ? '<span class="badge-new">NEW</span>' : ''}
        ${pc ? `<span class="badge-price ${down ? 'down' : 'up'}">💰 価格変更</span>` : ''}
        <span class="date">${escapeHtml(fmtDate(p.date))}</span>
        <button class="fav-btn ${favorite?'on':''}" type="button" data-watch-fav="${escapeAttr(m.key)}" aria-pressed="${favorite}" aria-label="お気に入り">${favorite?'★':'☆'}</button>
      </div>
      <label class="watch-sale">販売状況
        <select data-watch-status="${escapeAttr(m.key)}" aria-label="この物件の販売状況">
          <option value="">元データ · ${escapeHtml(m.sale)}</option>
          ${saleOptions.map(status => '<option '+(verified[m.key]?.status===status?'selected ':'')+'value="'+status+'">'+status+'</option>').join('')}
        </select>
        ${verified[m.key] ? '<small>自分で確認 '+escapeHtml(verified[m.key].date)+'</small>' : ''}
      </label>
      <div class="title">${escapeHtml(p.title || '（無題）')}</div>
      ${p.price ? `<div class="price">${escapeHtml(p.price)}</div>` : ''}
      ${pc ? `<div class="pricechange ${down ? 'down' : 'up'}">${escapeHtml(pc)}</div>` : ''}
      ${meta.length ? `<div class="meta">${meta.join('')}</div>` : ''}
      ${m.ptype==='賃貸' ? '' : Appraisal.card(m,true)}
      ${p.address ? `<button type="button" class="compare-link" data-address="${escapeAttr(p.address)}">周辺のREINS物件と比較</button>` : ''}
      ${/^https?:\/\//i.test(p.url || '') ? `<a class="open-btn" href="${escapeAttr(p.url)}" target="_blank" rel="noopener">物件ページを開く →</a>` : ''}
    </div>`;
}

function fmtDate(s) {
  const d = parseDate(s);
  if (!d) return s || '';
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  return `${d.getFullYear()}/${mm}/${dd}`;
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function escapeAttr(s) { return escapeHtml(s); }

// ホーム画面アプリは前回のページをそのまま復帰させるため、init() が走らず
// 一覧が古いまま残る（通知をタップして開いても新着が出ない）。前面に戻るたびに
// 最新を取り直し、バッジも消す。短時間の切り替えで GAS を叩きすぎないよう 30 秒は空ける。
let lastResumeLoad = Date.now();
function refreshOnResume() {
  if (document.getElementById('source-watch').hidden || document.visibilityState !== 'visible' || !gasUrl || !token) return;
  if (Date.now() - lastResumeLoad < 30000) return;
  lastResumeLoad = Date.now();
  fetchLastRun();
  loadProps(true);
  initPush();
}
document.addEventListener('visibilitychange', refreshOnResume);
window.addEventListener('pageshow', (e) => { if (e.persisted) refreshOnResume(); });

watchEl('filters').addEventListener('click', event => {
  const button = event.target.closest('[data-group]');
  if (!button) return;
  const {group,choice} = button.dataset;
  const current = selections[group];
  if (current instanceof Set) {
    if (!choice) current.clear();
    else if (current.has(choice)) current.delete(choice);
    else current.add(choice);
  } else selections[group] = choice;
  search();
  if (group === 'profit' && choice) refreshWatchMarkets();
  [...watchEl(group+'-bar').children].find(b=>b.dataset.choice===choice)?.focus({preventScroll:true});
});
watchEl('clear').addEventListener('click',clearSearch);
watchEl('sort').addEventListener('change',search);
watchEl('limit').querySelector('input').addEventListener('input',search);
watchEl('more').addEventListener('click',()=>{visible+=pageSize;render();});
watchEl('list').addEventListener('change', event => {
  const input = event.target.closest('[data-watch-status]');
  if (!input) return;
  const key = input.dataset.watchStatus;
  if (saleOptions.includes(input.value)) verified[key] = {status:input.value,date:new Date().toLocaleDateString('ja-JP')};
  else delete verified[key];
  try { localStorage.setItem(statusKey, JSON.stringify(verified)); } catch (_) {}
  render();
  [...watchEl('list').querySelectorAll('[data-watch-status]')].find(el=>el.dataset.watchStatus===key)?.focus({preventScroll:true});
});
document.getElementById('watch-list').addEventListener('click', event => {
  const favorite = event.target.closest('[data-watch-fav]');
  if (favorite) {
    const key = favorite.dataset.watchFav;
    if (favorites.has(key)) favorites.delete(key); else favorites.add(key);
    try { localStorage.setItem(favoriteKey,JSON.stringify([...favorites])); } catch (_) {}
    render();
    [...watchEl('list').querySelectorAll('[data-watch-fav]')].find(b=>b.dataset.watchFav===key)?.focus({preventScroll:true});
    return;
  }
  const value = event.target.closest('[data-value-key]');
  if (value) {
    const card = value.closest('[data-watch-row]');
    const p = allProps[Number(card.dataset.watchRow)];
    if (p) Appraisal.openProperty(model(p));
    return;
  }
  const button = event.target.closest('[data-address]');
  if (button) compareAddress(button.dataset.address);
});
return {init, render, search, openImport, closeImport, requestScrape, enablePush, saveConfig, resetConfig, refreshOnResume, reload: () => gasUrl && token ? loadProps(allProps.length > 0) : reloadSheet()};
})();
