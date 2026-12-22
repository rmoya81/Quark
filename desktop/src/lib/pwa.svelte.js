// `quark web` as an installed app (PWA): the "Install" button (when the browser offers it) and Web
// Push notices for this browser (quark/webpush.py on the server, desktop/web/sw.js here).
import { webBoot } from "./core.js";
import { toast } from "./store.svelte.js";

export const pwa = $state({
  canInstall: false, // the browser offered to install it (beforeinstallprompt)
  push: false, // the server can send Web Push and this browser can take it
  subscribed: false,
  busy: false,
});

let offer = null;

const supported = () =>
  typeof window !== "undefined" && !!webBoot && "serviceWorker" in navigator && "PushManager" in window && window.isSecureContext;

if (typeof window !== "undefined" && webBoot) {
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault(); // shown from our own button instead of the browser's banner
    offer = event;
    pwa.canInstall = true;
  });
  window.addEventListener("appinstalled", () => {
    offer = null;
    pwa.canInstall = false;
  });
  if (supported()) checkPush();
}

export async function install() {
  if (!offer) return;
  const shown = offer;
  offer = null;
  pwa.canInstall = false;
  await shown.prompt();
}

async function checkPush() {
  try {
    const registration = await navigator.serviceWorker.ready;
    const current = await registration.pushManager.getSubscription();
    const query = current ? `?endpoint=${encodeURIComponent(current.endpoint)}` : "";
    const res = await fetch(`/api/push${query}`, { credentials: "same-origin" });
    if (!res.ok) return;
    const info = await res.json();
    pwa.push = info.available;
    pwa.key = info.key;
    pwa.subscribed = !!(current && info.subscribed && Notification.permission === "granted");
  } catch {
    pwa.push = false;
  }
}

function keyBytes(text) {
  const raw = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

async function call(path, body) {
  const res = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
}

/** Turns this browser's notices on (asking for the permission) or off. */
export async function togglePush() {
  if (pwa.busy || !pwa.push) return;
  pwa.busy = true;
  try {
    const registration = await navigator.serviceWorker.ready;
    let current = await registration.pushManager.getSubscription();
    if (pwa.subscribed) {
      if (current) {
        await call("/api/push/unsubscribe", { endpoint: current.endpoint }).catch(() => {});
        await current.unsubscribe();
      }
      pwa.subscribed = false;
      toast("Notices are off on this device.");
      return;
    }
    const permission = await Notification.requestPermission();
    if (permission !== "granted") {
      toast("Notices are blocked for this site: allow them in the browser's site settings.", "error");
      return;
    }
    if (current && pwa.key) {
      // Made with another key (the computer's changed): subscribe again.
      const made = current.options?.applicationServerKey;
      const same = made && btoa(String.fromCharCode(...new Uint8Array(made))) === btoa(String.fromCharCode(...keyBytes(pwa.key)));
      if (!same) {
        await current.unsubscribe();
        current = null;
      }
    }
    current ||= await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(pwa.key) });
    await call("/api/push/subscribe", { subscription: current.toJSON() });
    pwa.subscribed = true;
    toast("Notices are on: this device hears when a task finishes or needs your OK, if it isn't on screen.");
  } catch (err) {
    toast(`Couldn't turn notices on: ${err.message}`, "error");
  } finally {
    pwa.busy = false;
  }
}
