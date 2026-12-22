// Self-update from GitHub Releases. The release workflow publishes `latest.json` (the version,
// its notes and one signed installer per platform); the Tauri updater plugin downloads the
// installer for this platform, checks its signature against the public key built into the
// app, installs it and the app restarts into the new version.

//
// In `quark web` (a browser, the phone included) what updates is the Quark running on the
// computer: the page asks it (GET /api/update), and the update button has it update itself the
// way it was installed (pipx, pip, quark.exe...) once no task is running, then restart. The page
// reloads into the new version by itself.

import { isTauri, webBoot } from "./core.js";
import { app, toast, confirmAction } from "./store.svelte.js";

const FIRST_CHECK_MS = 8_000;
const RECHECK_MS = 6 * 60 * 60 * 1000;

export const updater = $state({
  update: null, // { version, notes } once a newer release is found; in quark web also { web: status }
  phase: "idle", // idle | checking | downloading | installing; in quark web also waiting | restarting
  progress: 0, // 0..1 while downloading, -1 when the size is unknown
  dismissed: false,
});

let pending = null; // the plugin's Update object behind `updater.update`

// Only the first window checks on its own; every window can still check from the palette.
export async function startUpdateChecks() {
  if (webBoot) {
    setTimeout(() => checkForUpdates(false), FIRST_CHECK_MS);
    setInterval(() => checkForUpdates(false), RECHECK_MS);
    return;
  }
  if (!isTauri) return;
  const { getCurrentWebviewWindow } = await import("@tauri-apps/api/webviewWindow");
  if (getCurrentWebviewWindow().label !== "main") return;
  setTimeout(() => checkForUpdates(false), FIRST_CHECK_MS);
  setInterval(() => checkForUpdates(false), RECHECK_MS);
}

export async function checkForUpdates(manual = true) {
  if (webBoot) return webCheck(manual);
  if (!isTauri) {
    if (manual) toast("Updates are only available in the desktop app.", "error");
    return;
  }
  if (updater.phase !== "idle") return;
  updater.phase = "checking";
  try {
    const { check } = await import("@tauri-apps/plugin-updater");
    const found = await check();
    if (found) {
      pending = found;
      updater.update = { version: found.version, notes: found.body || "" };
      if (manual) updater.dismissed = false;
    } else if (manual) {
      toast(`Quark is up to date (v${app.info?.version ?? "?"}).`);
    }
  } catch (err) {
    // Offline, or a release that is still uploading its installers: try again later.
    if (manual) toast(`Couldn't check for updates: ${err.message || err}`, "error");
    else console.warn("update check failed", err);
  } finally {
    updater.phase = "idle";
  }
}

export async function installUpdate() {
  if (webBoot) return webInstall();
  if (!pending || updater.phase !== "idle") return;
  if (app.busy && !(await confirmAction("Quark is still working on a task. Updating restarts the app and stops it.", "Update now"))) {
    return;
  }
  updater.phase = "downloading";
  updater.progress = 0;
  let total = 0;
  let done = 0;
  try {
    await pending.downloadAndInstall((event) => {
      if (event.event === "Started") {
        total = event.data.contentLength || 0;
        updater.progress = total ? 0 : -1;
      } else if (event.event === "Progress") {
        done += event.data.chunkLength;
        if (total) updater.progress = Math.min(done / total, 1);
      } else if (event.event === "Finished") {
        updater.phase = "installing";
      }
    });
    // On Windows the installer has already closed the app by now; elsewhere restart into it.
    const { relaunch } = await import("@tauri-apps/plugin-process");
    await relaunch();
  } catch (err) {
    updater.phase = "idle";
    toast(`The update failed: ${err.message || err}`, "error");
  }
}

// -- quark web

async function webStatus(check = false) {
  const res = await fetch(`/api/update${check ? "?check=1" : ""}`, { credentials: "same-origin" });
  if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
  return res.json();
}

function showWeb(status) {
  if (status.available) {
    const notes = status.notes ? `[Release notes](${status.notes})` : "";
    updater.update = { version: status.latest, notes, web: status };
  } else {
    updater.update = null;
  }
}

async function webCheck(manual) {
  if (updater.phase !== "idle") return;
  updater.phase = "checking";
  try {
    const status = await webStatus(manual);
    showWeb(status);
    if (status.available && manual) updater.dismissed = false;
    else if (manual && !status.latest) toast(`Couldn't check for updates: ${status.error || "no answer"}`, "error");
    else if (manual) toast(`Quark is up to date (v${status.current}).`);
    if (["waiting", "installing", "restarting"].includes(status.state)) follow(status);
  } catch (err) {
    if (manual) toast(`Couldn't check for updates: ${err.message || err}`, "error");
  } finally {
    if (updater.phase === "checking") updater.phase = "idle";
  }
}

async function webInstall() {
  const web = updater.update?.web;
  if (!web || updater.phase !== "idle") return;
  if (!web.automatic) return; // the banner shows the command to run instead
  try {
    const res = await fetch("/api/update", {
      method: "POST",
      credentials: "same-origin",
      body: JSON.stringify({ action: "install" }),
    });
    if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
    follow(await res.json());
  } catch (err) {
    toast(`The update failed: ${err.message || err}`, "error");
  }
}

export async function cancelWebUpdate() {
  try {
    await fetch("/api/update", { method: "POST", credentials: "same-origin", body: JSON.stringify({ action: "cancel" }) });
  } catch {}
  updater.phase = "idle";
}

// Follows the update on the computer until the new Quark answers, then reloads the page into it.
function follow(status) {
  const from = status.current;
  let gone = false;
  const step = async () => {
    let next;
    try {
      next = await webStatus();
    } catch {
      gone = true; // restarting: not answering for a moment
      updater.phase = "restarting";
      return setTimeout(step, 1500);
    }
    if (next.current !== from || (gone && next.state === "idle")) {
      updater.phase = "restarting";
      return setTimeout(() => location.reload(), 300);
    }
    if (next.state === "failed") {
      updater.phase = "idle";
      toast(`The update failed, Quark is unchanged: ${next.error.split("\n").slice(-3).join(" ")}`, "error");
      return;
    }
    if (next.state === "idle") {
      updater.phase = "idle"; // cancelled
      return;
    }
    updater.phase = next.state; // waiting | installing | restarting
    setTimeout(step, 1500);
  };
  updater.phase = status.state === "idle" ? "waiting" : status.state;
  updater.dismissed = false;
  setTimeout(step, 1000);
}
