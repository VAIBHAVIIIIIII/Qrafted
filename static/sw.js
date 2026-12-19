'use strict';
// Qrafted service worker (phase 7).
// It keeps only the static shell (the page, its script, styles and icons) so the app opens fast and installs.
// It never stores API responses: questions, papers, names and notes always come fresh from the server.
const VERSION = '__SHELL_VERSION__';  // filled in by the server from the shell files' contents
const CACHE = 'pd-shell-' + VERSION;
const SHELL = ['/', '/app.js', '/cbt_admin.js', '/common.js', '/style.css', '/manifest.webmanifest',
  '/icons/icon-192.png', '/icons/icon-512.png', '/icons/maskable-512.png', '/icons/apple-touch-icon.png'];
const SHELL_PATHS = new Set(SHELL);
// The logo (/brand/logo.png) is not kept: each institute's admin can change it, so it always comes from the server.

self.addEventListener('install', (event) => {
  // each file on its own: a missing one (a deleted icon) must never stop a new version from installing
  event.waitUntil(caches.open(CACHE).then((c) => Promise.all(SHELL.map((u) => c.add(new Request(u, { cache: 'reload' })).catch(() => null))))
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith('pd-shell-') && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;  // fonts and KaTeX: the browser's own cache
  if (url.pathname.startsWith('/api/')) return;      // never cached: always the network
  if (req.mode === 'navigate') {
    if (url.pathname !== '/' && url.pathname !== '/index.html') return;  // print and owner pages: network only
    // the page itself: the network first (so a sign-in or deploy shows at once), the cached copy when offline
    event.respondWith(fetch(req).catch(() => caches.match('/')));
    return;
  }
  if (SHELL_PATHS.has(url.pathname)) {
    event.respondWith(caches.match(url.pathname).then((hit) => hit || fetch(req)));
  }
});

// Web push: reminders and exam notes (the server sends {title, body, link}).
self.addEventListener('push', (event) => {
  let msg = {};
  try { msg = event.data ? event.data.json() : {}; } catch (e) { msg = { title: event.data && event.data.text() }; }
  event.waitUntil(self.registration.showNotification(msg.title || 'Qrafted', {
    body: msg.body || '', icon: '/icons/icon-192.png', badge: '/icons/icon-192.png',
    tag: msg.tag || undefined, data: { link: msg.link || '#/' },
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const link = String((event.notification.data || {}).link || '#/');
  const target = new URL(link.startsWith('#') ? '/' + link : link, self.location.origin);
  if (target.origin !== self.location.origin) return;  // only ever open this app
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
    for (const c of list) {
      if (new URL(c.url).origin === target.origin) { c.focus(); return c.navigate(target.href); }
    }
    return self.clients.openWindow(target.href);
  }));
});
