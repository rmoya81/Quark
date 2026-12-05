// Self-update from GitHub Releases. The release workflow publishes `latest.json` (the version,
// its notes and one signed installer per platform); the Tauri updater plugin downloads the
// installer for this platform, checks its signature against the public key built into the
// app, installs it and the app restarts into the new version.

import { isTauri } from "./core.js";
import { app, toast, confirmAction } from "./store.svelte.js";

const FIRST_CHECK_MS = 8_000;
const RECHECK_MS = 6 * 60 * 60 * 1000;

export const updater = $state({
  update: null, // { version, notes } once a newer release is found
  phase: "idle", // idle | checking | downloading | installing
  progress: 0, // 0..1 while downloading, -1 when the size is unknown
  dismissed: false,
});

let pending = null; // the plugin's Update object behind `updater.update`

// Only the first window checks on its own; every window can still check from the palette.
export async function startUpdateChecks() {
  if (!isTauri) return;
  const { getCurrentWebviewWindow } = await import("@tauri-apps/api/webviewWindow");
  if (getCurrentWebviewWindow().label !== "main") return;
  setTimeout(() => checkForUpdates(false), FIRST_CHECK_MS);
  setInterval(() => checkForUpdates(false), RECHECK_MS);
}

export async function checkForUpdates(manual = true) {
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
