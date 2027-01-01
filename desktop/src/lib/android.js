// Inside Quark for Android (android/), the app shows this same interface from `quark web` and
// adds `window.quarkAndroid`, only for the paired computer's page (androidx.webkit's
// WebMessageListener). Through it the page opens the app's own settings and tells the app it's
// ready for what was shared into Quark from another app ("Share" → Quark).

export const android = (typeof window !== "undefined" && window.quarkAndroid) || null;

export function tellAndroid(type, data = {}) {
  android?.postMessage(JSON.stringify({ type, ...data }));
}

// What another app shared: {text, files: [{name, type, data (base64)}]}. The app dispatches it
// as a `quark-share` event once the page said it's ready; the composer takes it (Composer.svelte).
export function onShared(handler) {
  if (typeof window === "undefined") return () => {};
  const listener = (e) => {
    const { text = "", files = [] } = e.detail || {};
    const decoded = files.map((f) => {
      const bytes = Uint8Array.from(atob(f.data), (c) => c.charCodeAt(0));
      return new File([bytes], f.name || "shared", { type: f.type || "application/octet-stream" });
    });
    handler(text, decoded);
  };
  window.addEventListener("quark-share", listener);
  return () => window.removeEventListener("quark-share", listener);
}

// Allowing a step can ask for the phone's fingerprint, face or PIN first (the app's setting
// "Confirm approvals with fingerprint"). Resolves true when allowed, or when the setting is off.
let asked = 0;
const waiting = new Map();
if (android) {
  android.addEventListener("message", (e) => {
    let msg;
    try {
      msg = JSON.parse(e.data);
    } catch {
      return;
    }
    if (msg.type === "confirmed" && waiting.has(msg.id)) {
      waiting.get(msg.id)(msg.ok === true);
      waiting.delete(msg.id);
    }
    if (msg.type === "download-started" && downloads.has(msg.id)) {
      downloads.get(msg.id)(true);
      downloads.delete(msg.id);
    }
  });
}

export function confirmOnPhone() {
  if (!android) return Promise.resolve(true);
  const id = ++asked;
  return new Promise((resolve) => {
    waiting.set(id, resolve);
    tellAndroid("confirm", { id });
  });
}

// The Open and Download buttons on a file Quark wrote (Downloads.svelte): the app fetches it and
// saves it in Downloads, or hands it to the phone's app for that kind of file (Downloads.kt).
// Resolves false when the app didn't take it within a few seconds: an older app doesn't know
// the message, so the page can say to update it.
const downloads = new Map();
export function fileToPhone(action, url, name) {
  if (!android) return Promise.resolve(false);
  const id = ++asked;
  return new Promise((resolve) => {
    downloads.set(id, resolve);
    tellAndroid(action === "open" ? "open-file" : "download", { id, url, name });
    setTimeout(() => {
      if (downloads.delete(id)) resolve(false);
    }, 3000);
  });
}
