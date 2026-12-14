// 骨科掛號 App 的 Service Worker
// 原則：API（掛號、問診、帳號）一律走網路、絕不快取，避免看到舊的班表或掛號資料。
// 只快取外殼（頁面、樣式、圖示、React 函式庫），讓 App 開啟更快；沒網路時顯示提示。
const CACHE = "ortho-app-v3";
const SHELL = ["/", "/index.css", "/manifest.webmanifest", "/icons/icon-192.png", "/icons/icon-512.png",
  "/assets/app.js", "/assets/react.production.min.js", "/assets/react-dom.production.min.js"];

self.addEventListener("install", (e) => {
  // 逐一加入：預先編譯檔（/assets/…）不存在時不影響其他檔案
  e.waitUntil(caches.open(CACHE).then((c) => Promise.allSettled(SHELL.map((u) => c.add(u)))).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  const sameOrigin = url.origin === self.location.origin;
  // API、管理頁、醫院方登入：不經過快取
  if (sameOrigin && (url.pathname.startsWith("/api/") || url.pathname.startsWith("/rag/") || url.pathname.startsWith("/staff") || url.pathname.startsWith("/line"))) return;

  // 外殼：先拿網路最新版，失敗才用快取（程式更新後馬上生效）
  if (sameOrigin || url.hostname === "unpkg.com") {
    e.respondWith(
      fetch(req).then((res) => {
        if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
        return res;
      }).catch(() => caches.match(req).then((hit) => hit || (req.mode === "navigate"
        ? new Response("<meta charset='utf-8'><meta name='viewport' content='width=device-width'><div style='font-family:sans-serif;padding:40px;text-align:center'><h2>目前沒有網路</h2><p>請確認手機連上網路，或電腦上的後端已啟動，再重新開啟。</p></div>", { headers: { "Content-Type": "text/html; charset=utf-8" } })
        : Response.error())))
    );
  }
});
