// The service worker of `quark web` as an installed app (PWA). It keeps one thing: the page to
// show when the computer can't be reached, instead of the browser's error. Everything else goes
// to the network as usual: the app is a remote control, it has nothing to show offline, and an
// old copy of the interface must never talk to a newer Quark. It also shows the Web Push notices
// (a task finished, Quark needs your OK) and opens the conversation when one is tapped.
const CACHE = "quark-v3"; // v2: the offline page in the device's language; v3: tool names in notices
const KEEP = ["/offline.html", "/offline.js", "/icons/icon-192.png"];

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
  // A file downloaded from the conversation's folder (GET /api/file) goes straight to the
  // browser, never through the worker (nothing to keep offline, and it may be large).
  if (url.pathname === "/api/file") return;
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() => caches.match("/offline.html")));
  } else if (KEEP.includes(url.pathname)) {
    event.respondWith(fetch(request).catch(() => caches.match(url.pathname)));
  }
});

// Safari (iPhone, iPad, Mac): every push has to show a notice (see the push handler).
const SAFARI = /AppleWebKit/.test(self.navigator.userAgent) && !/Chrome|Chromium|Edg|Android/.test(self.navigator.userAgent);

// A notice of `quark web` names its kind: written here in the browser's language.
const NOTICES = {
  en: {
    approval: ["Quark needs your OK", "A step is waiting for your permission."],
    done: ["Quark finished", "The task is done."],
    error: ["Quark stopped", "The task ended with an error."],
  },
  es: {
    approval: ["Quark necesita tu permiso", "Un paso espera tu permiso."],
    done: ["Quark ha terminado", "La tarea está hecha."],
    error: ["Quark se ha parado", "La tarea terminó con un error."],
  },
  ca: {
    approval: ["Quark necessita el teu permís", "Un pas espera el teu permís."],
    done: ["Quark ha acabat", "La tasca està feta."],
    error: ["Quark s'ha aturat", "La tasca ha acabat amb un error."],
  },
};

// Tool ids in "where" ("run_shell: git status"), as the page names them.
const TOOLS = {
  "en": {
    "run_shell": "Run a command",
    "edit_file": "Edit a file",
    "write_file": "Write a file",
    "delete_file": "Delete a file",
    "delete_directory": "Delete a folder",
    "web_fetch": "Read a web page",
    "run_mcp_code": "Run MCP code"
  },
  "es": {
    "run_shell": "Ejecutar comando",
    "edit_file": "Editar archivo",
    "write_file": "Escribir archivo",
    "delete_file": "Borrar archivo",
    "delete_directory": "Borrar carpeta",
    "web_fetch": "Leer página web",
    "run_mcp_code": "Ejecutar código MCP"
  },
  "ca": {
    "run_shell": "Executar ordre",
    "edit_file": "Editar fitxer",
    "write_file": "Escriure fitxer",
    "delete_file": "Esborrar fitxer",
    "delete_directory": "Esborrar carpeta",
    "web_fetch": "Llegir pàgina web",
    "run_mcp_code": "Executar codi MCP"
  }
};

function localized(notice) {
  const lang = (self.navigator.languages || [self.navigator.language])
    .map((tag) => String(tag || "").toLowerCase().split("-")[0])
    .find((code) => NOTICES[code]);
  const words = lang && NOTICES[lang][notice.kind];
  if (!words) return notice;
  const names = TOOLS[lang];
  const where = String(notice.where || "").replace(/\b(run_shell|edit_file|write_file|delete_file|delete_directory|web_fetch|run_mcp_code)\b/g, (id) => names[id] || id);
  return { ...notice, title: words[0], body: where ? `${words[1]} (${where})` : words[1] };
}

self.addEventListener("push", (event) => {
  let notice = {};
  try {
    notice = event.data ? event.data.json() : {};
  } catch {
    notice = { body: event.data ? event.data.text() : "" };
  }
  notice = localized(notice);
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
      if (!notice.always && pages.some((page) => page.visibilityState === "visible")) {
        if (!SAFARI) return;
        // Safari takes a push that shows nothing as a silent one, and after a few of those it
        // drops the subscription (and the notices with it): shown without a sound, then closed.
        const tag = options.tag || "quark-on-screen";
        await self.registration.showNotification(notice.title || "Quark", { ...options, tag, silent: true, renotify: false, requireInteraction: false });
        (await self.registration.getNotifications({ tag })).forEach((shown) => shown.close());
        return;
      }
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
