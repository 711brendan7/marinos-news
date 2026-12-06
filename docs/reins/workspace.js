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
        navigateSource(message.source);
      }
    });
  }
  window.addEventListener('popstate',showSource);
  showSource();
}
