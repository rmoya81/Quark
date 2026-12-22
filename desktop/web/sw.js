// The service worker of `quark web` as an installed app (PWA). It keeps one thing: the page to
// show when the computer can't be reached, instead of the browser's error. Everything else goes
// to the network as usual: the app is a remote control, it has nothing to show offline, and an
// old copy of the interface must never talk to a newer Quark. It also shows the Web Push notices
// (a task finished, Quark needs your OK) and opens the conversation when one is tapped.
const CACHE = "quark-v1";
const KEEP = ["/offline.html", "/icons/icon-192.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(KEEP)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((n) => n !== CACHE).map((n) => caches.delete(n))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match("/offline.html")));
  } else if (KEEP.includes(url.pathname)) {
    event.respondWith(fetch(request).catch(() => caches.match(url.pathname)));
  }
});

self.addEventListener("push", (event) => {
  let notice = {};
  try {
    notice = event.data ? event.data.json() : {};
  } catch {
    notice = { body: event.data ? event.data.text() : "" };
  }
  const options = {
    body: notice.body || "",
    tag: notice.tag || undefined,
    renotify: Boolean(notice.tag),
    requireInteraction: Boolean(notice.urgent),
    icon: "/icons/icon-192.png",
    badge: "/icons/badge-96.png",
    data: { url: notice.url || "/" },
  };
  event.waitUntil(
    (async () => {
      // On screen already (a page of this app is visible): no notice, the page shows it.
      const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      if (!notice.always && pages.some((page) => page.visibilityState === "visible")) return;
      await self.registration.showNotification(notice.title || "Quark", options);
    })(),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(event.notification.data?.url || "/", self.location.origin);
  event.waitUntil(
    (async () => {
      const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const page of pages) {
        if (new URL(page.url).origin !== target.origin) continue;
        // A notice about a given conversation reopens the page on it (the link Quark signed).
        const shown = target.search && "navigate" in page ? await page.navigate(target.href).catch(() => page) : page;
        await (shown || page).focus();
        return;
      }
      await self.clients.openWindow(target.href);
    })(),
  );
});
