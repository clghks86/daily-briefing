/* 데일리 브리핑 — 서비스 워커
 *
 * 원칙: 브리핑은 매일 새 데이터라서 HTML·Supabase(외부 API) 응답은 캐시로 가두지 않는다.
 *  - 페이지(navigation) 요청: 네트워크 우선. 오프라인일 때만 마지막으로 성공한 HTML을 보여 준다.
 *  - Supabase·CDN 등 다른 출처(origin) 요청: 손대지 않고 그대로 네트워크로 보낸다.
 *  - 같은 출처의 정적 자산(아이콘·매니페스트): 캐시 우선 + 뒤에서 갱신.
 */
const VERSION = 'db-pwa-v10';
const SHELL_CACHE = `${VERSION}-shell`;
const HTML_CACHE = `${VERSION}-html`;

const OFFLINE_URL = './';

const PRECACHE = [
  './manifest.webmanifest',
  './icons/apple-touch-icon.png',
  './icons/icon-192.png',
  './icons/icon-512.png'
];

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(SHELL_CACHE);
    await Promise.all(PRECACHE.map(async (url) => {
      try {
        await cache.add(new Request(url, { cache: 'reload' }));
      } catch (err) {
        // 한 파일이 실패해도 설치 자체는 계속한다.
        console.warn('[sw] precache 실패:', url, err);
      }
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const keep = new Set([SHELL_CACHE, HTML_CACHE]);
    const names = await caches.keys();
    await Promise.all(names.map((name) => (keep.has(name) ? null : caches.delete(name))));
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', (event) => {
  const req = event.request;

  // GET 이외(쓰기 요청)는 서비스 워커가 건드리지 않는다.
  if (req.method !== 'GET') return;

  let url;
  try {
    url = new URL(req.url);
  } catch (err) {
    return;
  }

  // Supabase·CDN·외부 API 등 다른 출처는 캐시에 가두지 않고 그대로 통과.
  if (url.origin !== self.location.origin) return;

  // 페이지 이동: 네트워크 우선(항상 최신 브리핑), 실패 시에만 오프라인 사본.
  if (req.mode === 'navigate') {
    event.respondWith((async () => {
      try {
        const res = await fetch(req, { cache: 'no-store' });
        if (res && res.ok) {
          const cache = await caches.open(HTML_CACHE);
          cache.put(OFFLINE_URL, res.clone()).catch(() => {});
        }
        return res;
      } catch (err) {
        const cached = await caches.match(OFFLINE_URL);
        if (cached) return cached;
        throw err;
      }
    })());
    return;
  }

  // 정적 자산: 캐시 우선 + 백그라운드 갱신.
  const isStatic = /\.(?:png|jpe?g|svg|webp|ico|webmanifest|css|js|woff2?)$/i.test(url.pathname);
  if (!isStatic) return; // 그 밖의 같은 출처 요청은 네트워크로.

  event.respondWith((async () => {
    const cache = await caches.open(SHELL_CACHE);
    const cached = await cache.match(req);
    const network = fetch(req).then((res) => {
      if (res && res.ok) cache.put(req, res.clone()).catch(() => {});
      return res;
    }).catch(() => null);
    if (cached) {
      event.waitUntil(network.then(() => undefined));
      return cached;
    }
    const res = await network;
    if (res) return res;
    const fallback = await cache.match('./icons/icon-192.png');
    return fallback || new Response('', { status: 504, statusText: 'offline' });
  })());
});
