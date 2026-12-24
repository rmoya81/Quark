// `quark web` as an installed app (PWA): the "Install" button (when the browser offers it) and Web
// Push notices for this browser (quark/webpush.py on the server, desktop/web/sw.js here).
import { webBoot } from "./core.js";
import { toast } from "./store.svelte.js";
import { t } from "./i18n.svelte.js";

// iPhone and iPad (an iPad says it's a Mac, but has a touch screen): Safari never offers to install
// (no beforeinstallprompt), and gives Web Push only to the app added to the Home Screen.
const apple =
  typeof navigator !== "undefined" &&
  (/iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1));
const standalone =
  typeof window !== "undefined" &&
  (navigator.standalone === true || !!window.matchMedia?.("(display-mode: standalone)").matches);
// This device turned notices on once: iOS can drop the subscription without telling the page
// (it has no pushsubscriptionchange), so the page makes it again while the permission stands.
const WANTED = "quarkPushWanted";

export const pwa = $state({
  canInstall: false, // the browser offered to install it (beforeinstallprompt)
  appleHint: Boolean(apple && !standalone && webBoot), // Safari on iPhone/iPad: say how to add it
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

/** On iPhone and iPad: how to add it to the Home Screen (Safari has no install prompt). */
export function appleInstallHint() {
  toast(t("pwa.appleInstall"), "info", { label: t("common.close"), run: () => {} });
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
    if (!pwa.subscribed && pwa.push && Notification.permission === "granted" && wanted()) {
      // Turned on here before and still allowed, but the subscription is gone (iOS drops it
      // silently): made again, no question asked (the permission is already given).
      await subscribe(registration, current).catch(() => {});
    }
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

function wanted(value) {
  try {
    if (value === undefined) return localStorage.getItem(WANTED) === "1";
    if (value) localStorage.setItem(WANTED, "1");
    else localStorage.removeItem(WANTED);
  } catch {
    // no storage (private mode): it just isn't remembered
  }
  return false;
}

async function subscribe(registration, current) {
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
  wanted(true);
}

/** Turns this browser's notices on (asking for the permission) or off. */
export async function togglePush() {
  if (pwa.busy || !pwa.push) return;
  // Asked first, while the tap still counts as the user's: Safari refuses to ask otherwise.
  const asking = pwa.subscribed ? null : Notification.requestPermission();
  pwa.busy = true;
  try {
    const registration = await navigator.serviceWorker.ready;
    const current = await registration.pushManager.getSubscription();
    if (pwa.subscribed) {
      if (current) {
        await call("/api/push/unsubscribe", { endpoint: current.endpoint }).catch(() => {});
        await current.unsubscribe();
      }
      pwa.subscribed = false;
      wanted(false);
      toast(t("pwa.off"));
      return;
    }
    if ((await asking) !== "granted") {
      toast(t("pwa.blocked"), "error");
      return;
    }
    await subscribe(registration, current);
    toast(t("pwa.on"));
  } catch (err) {
    toast(t("pwa.failed", { error: err.message }), "error");
  } finally {
    pwa.busy = false;
  }
}
