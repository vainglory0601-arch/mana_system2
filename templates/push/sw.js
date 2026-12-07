/* Loan Portal service worker: phone notifications only. It has no fetch handler on purpose:
   pages load straight from the network as before (no offline cache, nothing stale). */
'use strict';
var APPLE = /iPhone|iPad|iPod|Macintosh/.test(self.navigator.userAgent) && !/Chrome|Chromium|CriOS|Android|Edg\//.test(self.navigator.userAgent);

self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener('push', function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (x) { d = { t: 'Loan Portal', b: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
    var visible = list.some(function (c) { return c.visibilityState === 'visible'; });
    /* a call while a page of the site is on screen: the page's own call banner rings instead.
       Safari wants every push shown, so iPhones always get the notification. */
    if (d.c && visible && !APPLE) return;
    var opts = {
      body: d.b || '',
      icon: d.i || '{{ icon }}',
      badge: d.bd || undefined,
      tag: d.g || undefined,
      renotify: !!d.g,
      timestamp: d.ts || Date.now(),
      data: { u: d.u || '/' },
      requireInteraction: !!d.c,
      vibrate: d.c ? [400, 200, 400, 200, 400, 200, 400] : [120, 60, 120]
    };
    return self.registration.showNotification(d.t || 'Loan Portal', opts);
  }));
});

self.addEventListener('notificationclick', function (e) {
  e.notification.close();
  var url = new URL((e.notification.data && e.notification.data.u) || '/', self.location.origin).href;
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
    var i, c;
    for (i = 0; i < list.length; i++) {
      if (list[i].url === url && 'focus' in list[i]) return list[i].focus();
    }
    for (i = 0; i < list.length; i++) {
      c = list[i];
      if ('navigate' in c && c.url.indexOf(self.location.origin) === 0) {
        return c.focus().then(function (w) { return (w || c).navigate(url); }).catch(function () { return self.clients.openWindow(url); });
      }
    }
    return self.clients.openWindow(url);
  }));
});
