const openedSources = new Map();
const sourceScroll = {reins:0, watch:0};
let currentSource;

function loadSource(source) {
  if (!openedSources.has(source)) {
    openedSources.set(source, Promise.resolve(source === 'watch' ? Watch.init() : init()));
  }
  return openedSources.get(source);
}

function showSource() {
  const next = new URL(location.href).searchParams.get('source') === 'watch' ? 'watch' : 'reins';
  if (currentSource === next) return;
  if (currentSource) sourceScroll[currentSource] = window.scrollY;
  currentSource = next;
  for (const link of document.querySelectorAll('nav [data-source]')) {
    const selected = link.dataset.source === next;
    document.getElementById('source-' + link.dataset.source).hidden = !selected;
    if (selected) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  document.title = next === 'watch' ? '物件ウォッチ｜REINS仕入れ' : 'REINS仕入れ';
  if (!openedSources.has(next)) loadSource(next);
  else if (next === 'reins') refreshOnResume();
  else Watch.refreshOnResume();
  window.scrollTo(0, sourceScroll[next]);
}

function navigateSource(source) {
  if (source === currentSource) return;
  const url = new URL(location.href);
  if (source === 'watch') url.searchParams.set('source','watch');
  else url.searchParams.delete('source');
  history.pushState(null, '', url);
  showSource();
}

function townOf(address) {
  return String(address || '').normalize('NFKC').trim()
    .replace(/^(東京都|北海道|大阪府|京都府|.{2,3}県)/, '')
    .replace(/[\s　]+/g, '')
    .replace(/[一二三四五六七八九十]+丁目.*$/, '')
    .split(/[0-9０-９]/)[0];
}

async function compareAddress(address) {
  const dialog = document.getElementById('comparison');
  const list = document.getElementById('comparison-list');
  const town = townOf(address);
  document.getElementById('comparison-address').textContent = address;
  const setup = '<p>比較にはREINSの接続設定が必要です。</p><button type="button" data-reins>REINSの接続設定へ</button>';
  const request = Symbol();
  dialog.currentRequest = request;
  list.innerHTML = '';
  dialog.showModal();
  if (!token || !gasUrl) { list.innerHTML = setup; return; }
  const loading = loadSource('reins');
  if (!allProps.length) {
    list.textContent = 'REINSの一覧を読み込み中…';
    await loading;
    if (!dialog.open || dialog.currentRequest !== request) return;
  }
  if (!token) { list.innerHTML = setup; return; }
  if (!allProps.length) {
    list.innerHTML = '<p>REINSの一覧を取得できませんでした。</p><button type="button" data-reins>REINSの一覧を開く</button>';
    return;
  }
  const nearby = town ? allProps.filter(p => townOf(p.address) === town)
    .sort((a,b)=>b.ts-a.ts || a.reinsOrder-b.reinsOrder) : [];
  if (!nearby.length) { list.textContent = '同じ町名のREINS物件は見つかりませんでした。'; return; }
  list.innerHTML = '<p>同じ町名の物件 '+nearby.length+'件 · 新着順</p>' + nearby.map(p =>
    '<button type="button" class="comparison-item" data-appraise="'+escapeAttr(p.key)+'"><span><strong>'+
    escapeHtml(p.buildingName || p.address)+'</strong><small>'+escapeHtml(p.ptype)+' · '+escapeHtml(listingStatus(p))+
    ' · '+escapeHtml(p.key)+'</small></span><span><strong>'+(p.price_man?p.price_man.toLocaleString()+'万円':'価格未取得')+
    '</strong><small>仕入れ査定 ›</small></span></button>').join('');
}

function startWorkspace() {
  installReinsPatrol();
  for (const el of document.querySelectorAll('#last-run,#watch-last-run,#scrape-status,#watch-scrape-status')) {
    el.setAttribute('role','status');
  }
  document.querySelector('nav[aria-label="物件の情報源"]').addEventListener('click', event => {
    const link = event.target.closest('[data-source]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigateSource(link.dataset.source);
  });
  document.getElementById('comparison-list').addEventListener('click',event=>{
    const b = event.target.closest('button');
    if (!b) return;
    if (b.hasAttribute('data-reins')) {
      document.getElementById('comparison').close();
      navigateSource('reins');
    } else if (b.dataset.appraise) {
      const p=allProps.find(item=>item.key===b.dataset.appraise);
      if(p) Appraisal.openProperty(p);
    }
  });
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('message', event => {
      const message = event.data;
      if (message?.type === 'selectPropertySource' && ['watch','reins'].includes(message.source)) {
        if (currentSource !== message.source) navigateSource(message.source);
        else if (currentSource === 'watch') Watch.reload();
        else if (token && gasUrl) loadProps(allProps.length > 0);
      }
    });
  }
  window.addEventListener('popstate',showSource);
  showSource();
}

// 時刻は両方の Cloud Scheduler と同じ日本時間。定時の30分後から遅延扱い。
function patrolTime(value) {
  const m = /^(\d{4})[/-](\d\d?)[/-](\d\d?)[ T](\d\d?):(\d\d)(?::\d\d)?$/.exec(String(value).trim());
  if (!m) return NaN;
  const [y,mo,d,h,mi] = m.slice(1).map(Number);
  const jst = new Date(Date.UTC(y,mo-1,d,h,mi));
  if (jst.getUTCMonth() !== mo-1 || jst.getUTCDate() !== d || h>23 || mi>59) return NaN;
  return jst.getTime()-9*3600000;
}
function lastDuePatrol(now) {
  const hour = 3600000;
  const t = new Date(now + 9*hour - 30*60000);
  const h = t.getUTCHours();
  return Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), t.getUTCDate(), h>=16?16:h>=12?12:h>=8?8:-8) - 9*hour;
}

function createPatrol(prefix, key, settings, reload) {
  const el = name => document.getElementById(prefix + name);
  const run = el('last-run'), status = el('scrape-status'), btn = el('scrape-btn');
  let saved, state, revision=0, active=false, listWarning='';
  const pause = ms => new Promise(resolve => setTimeout(resolve,ms));
  function display() {
    const time = patrolTime(saved?.lastRun);
    const now = Date.now();
    const result = saved?.lastResult || '';
    const messages = [];
    if (state === 'cache') messages.push('保存済みの巡回記録を確認中');
    if (state === 'failed') messages.push('巡回時刻を確認できません。接続を確認して「更新」を押してください');
    if (listWarning) messages.push(listWarning);
    if (!Number.isFinite(time) || time>now+300000) messages.push('巡回日時が未確認です');
    else if (time<lastDuePatrol(now)) messages.push('定時巡回の更新が遅れています');
    const detail = saved?.lastRun ? '最終巡回 '+saved.lastRun+(result?'　'+result:'') : '';
    const warning = messages.length>0 || /⚠|失敗|未取得|設定待ち|重複|エラー/.test(result);
    run.textContent = (warning?'⚠️ ':'🕒 ')+[...messages,detail].filter(Boolean).join(' ｜ ');
    run.classList.toggle('warn', warning);
  }
  function cache() {
    try { saved=JSON.parse(localStorage.getItem(key) || 'null'); } catch (_) { saved=null; }
    state='cache'; display();
  }
  function listState(warning) {
    listWarning=warning;
    display();
  }
  async function query(action, timeout=25000) {
    const {gasUrl,token}=settings();
    const qs=new URLSearchParams({action,token,t:String(Date.now())});
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),timeout);
    try {
      const res=await fetch(gasUrl+'?'+qs,{redirect:'follow',cache:'no-store',signal:controller.signal});
      if (!res.ok) throw new Error('HTTP '+res.status);
      const data=await res.json();
      if (!data || data.error) throw new Error('巡回状態を確認できません');
      return data;
    } finally { clearTimeout(timer); }
  }
  async function refresh() {
    const id=++revision;
    for (let i=0;i<3;i++) {
      try {
        const data=await query('scrapeStatus');
        if (id!==revision) return;
        if (data.lastRun) {
          saved={lastRun:data.lastRun,lastResult:data.lastResult};
          state='live'; display();
          try { localStorage.setItem(key,JSON.stringify(saved)); } catch (_) {}
          return;
        }
      } catch (_) {}
      if (id!==revision) return;
      if (i<2) await pause(2000);
      if (id!==revision) return;
    }
    state='failed'; display();
  }
  function tell(message) {
    status.style.display='block';
    status.textContent='手動巡回　'+message;
    status.classList.toggle('warn',/⚠|失敗|エラー|未確認/.test(message));
  }
  async function request() {
    if (active) return;
    active=true; btn.disabled=true;
    let ticket;
    try {
      tell('受付を確認しています…');
      const start=await query('requestScrape');
      ticket=Number(start.requested);
      if (!start.ok || !ticket) throw new Error();
      tell('受付済み。実行結果を待っています…');
      const deadline=Date.now()+(prefix?6:8)*60000;
      while (Date.now()<deadline) {
        let data;
        try { data=await query('scrapeStatus',Math.min(15000,deadline-Date.now())); } catch (_) {}
        if (data && Number(data.requested)>=ticket) {
          if (Number(data.requested)>ticket) {
            tell('別のリクエストが届きました。最新の巡回日時を確認してください');
            return;
          }
          if (data.pending && data.status) tell(data.status);
          if (data.pending===false && Number(data.processed)>=ticket && /✅|⚠|失敗|エラー|完了/.test(data.status || '')) {
            tell(data.status);
            if (/✅|一部取得失敗/.test(data.status)) await reload();
            return;
          }
        }
        await pause(4000);
      }
      tell('⚠️ 結果未確認。実行端末と最終巡回日時を確認してください');
    } catch (_) {
      tell('⚠️ 受付状況が未確認です。再送の前に「更新」で確認してください');
    } finally {
      active=false; btn.disabled=false;
      refresh();
    }
  }
  // 画面を開いたまま定刻をまたいだ場合にも、情報源ごとに一度確認する。
  let checkedSlot=lastDuePatrol(Date.now());
  setInterval(() => {
    const slot=lastDuePatrol(Date.now());
    if (slot===checkedSlot || document.visibilityState!=='visible' ||
        document.getElementById(prefix?'source-watch':'source-reins').hidden) return;
    checkedSlot=slot;
    const {gasUrl,token}=settings();
    if (gasUrl && token && !active) {
      display();
      refresh();
      reload();
    }
  },60000);
  return {cache,listState,refresh,request};
}

// REINSの従来の描画とキャッシュを利用し、巡回と一覧を別々に確認する。
function installReinsPatrol() {
  const monitor=createPatrol('', LS_LASTRUN, ()=>({gasUrl,token}), ()=>loadProps(allProps.length>0));
  requestScrape=monitor.request;
  showLastRunFromCache=monitor.cache;
  fetchLastRun=monitor.refresh;
  const parse=applyCsv, read=loadProps;
  let pending, received=false;
  applyCsv=function(text,live=false) {
    if (live && allProps.length) {
      const [header,...rows]=parseCSV(text);
      const col=header.findIndex(h=>stripParen(h)==='物件番号');
      if (col<0 || !rows.some(r=>r[col]?.trim())) throw new Error('有効な物件を取得できませんでした');
    }
    const latest=parse(text,live);
    if (live) {
      received=true;
      monitor.listState('');
    }
    return latest;
  };
  loadProps=function(keepView) {
    if (pending) return pending;
    received=false;
    if (keepView) monitor.listState('保存済みの一覧を表示中。更新を確認しています');
    pending=read(keepView).finally(()=>{
      if (!received && keepView) monitor.listState('一覧を更新できませんでした。保存済みの内容です');
      pending=null;
    });
    return pending;
  };
}

// 破損したお気に入りで両画面とも起動できなくなるのを防ぐ。元の値は端末内に退避。
if (typeof window !== 'undefined') {
  try {
    const raw=localStorage.getItem('reins_favs');
    if (raw!==null) {
      let valid=false;
      try { valid=Array.isArray(JSON.parse(raw)); } catch (_) {}
      if (!valid) {
        localStorage.setItem('reins_favs_backup_'+Date.now(),raw);
        localStorage.setItem('reins_favs','[]');
      }
    }
  } catch (_) {}
}
