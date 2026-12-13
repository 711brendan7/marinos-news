// REINS仕入れ PWA の Service Worker。
// 役割は「push通知を受けてアプリアイコンにバッジを立てる」ことだけ（オフラインキャッシュ等は行わない）。
// スコープを /reins/ 配下に閉じてあるので、同じリポジトリの他アプリ（物件ウォッチ等）の
// 登録を奪わない＝アプリごとに独立したバッジになる。
const SW_VERSION = 'reins-sw-3';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

// setAppBadge() は上書きなので、開かれずに複数回巡回が走っても件数が積み上がるよう
// バッジ数だけ Cache Storage に保持する（IndexedDB を使うまでもない単純なカウンタ）。
async function addBadgeCount(delta) {
  const cache = await caches.open('reins-badge-count');
  const res = await cache.match('count');
  const cur = res ? (Number(await res.text()) || 0) : 0;
  const next = Math.max(0, cur + delta);
  await cache.put('count', new Response(String(next)));
  return next;
}
async function resetBadgeCount() {
  const cache = await caches.open('reins-badge-count');
  await cache.put('count', new Response('0'));
}

self.addEventListener('push', (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (_) { data = {}; }
  const delta = Number(data.count || 0);
  const title = data.title || 'REINS仕入れ';
  const body  = data.body  || (delta ? `新着 ${delta}件` : '新着があります');

  event.waitUntil((async () => {
    const total = await addBadgeCount(delta);
    const tasks = [
      self.registration.showNotification(title, {
        body,
        icon: 'icon-192.png',
        badge: 'icon-192.png',
        tag: 'reins-new',
        renotify: true,
        data: { url: data.url || './' },
      }),
    ];
    if ('setAppBadge' in self.navigator) {
      tasks.push(total > 0 ? self.navigator.setAppBadge(total) : self.navigator.clearAppBadge());
    }
    await Promise.all(tasks);
  })());
});

// アプリを開いた側（index.html）から「見た」通知が来たらバッジを0に戻す。
self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'clearBadge') {
    event.waitUntil((async () => {
      await resetBadgeCount();
      if ('clearAppBadge' in self.navigator) await self.navigator.clearAppBadge();
    })());
  }
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const dest = new URL('../reins/', self.registration.scope);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type:'window', includeUncontrolled:true});
    for (const client of windows) {
      const url = new URL(client.url);
      if (url.origin === dest.origin && url.pathname === dest.pathname) {
        client.postMessage({type:'selectPropertySource', source:'reins'});
        return client.focus();
      }
    }
    return self.clients.openWindow(dest.href);
  })());
});

// ブラウザ側で購読が失効/更新された場合。サーバ側の登録簿は古い endpoint のままになるが、
// 次に有効な購読からのpushが届く方の endpoint で上書き登録されるため実害は小さい。
self.addEventListener('pushsubscriptionchange', (event) => {
  event.waitUntil(
    self.registration.pushManager.subscribe(event.oldSubscription ? event.oldSubscription.options : { userVisibleOnly: true })
      .then((sub) => self.clients.matchAll())
      .catch(() => {})
  );
});

// ページ本体は必ずネットワークから取り直す。iOSのホーム画面アプリは
// 古いHTMLを掴んだままになることがあり、修正を入れても端末に届かない。
// 取れなかったときだけ前回のページを返す（機内モード等のフォールバック）。
self.addEventListener('fetch', (event) => {
  // 画面本体だけ更新され、古い一覧処理が残るのを防ぐ。データAPIは扱わない。
  const request = event.request;
  if (request.mode !== 'navigate') {
    if (request.method !== 'GET' || !['script','style'].includes(request.destination)) return;
    const scope = new URL(self.registration.scope);
    const url = new URL(request.url);
    if (url.origin !== scope.origin || !url.pathname.startsWith(scope.pathname)) return;
    const asset = url.pathname.slice(scope.pathname.length);
    if (!['workspace.js','workspace.css','watch.js','watch-search.js','appraisal.js'].includes(asset)) return;
    event.respondWith((async () => {
      try {
        const res=await fetch(request, {cache:'no-cache'});
        if (res.ok || res.status<500) return res;
      } catch (_) {}
      return fetch(request, {cache:'force-cache'});
    })());
    return;
  }
  event.respondWith((async () => {
    try {
      const res = await fetch(event.request, { cache: 'no-store' });
      const cache = await caches.open('reins-pages');
      cache.put(event.request, res.clone());
      return res;
    } catch (_) {
      const cached = await caches.match(event.request);
      return cached || Response.error();
    }
  })());
});
