import { mount } from "svelte";
import "./app.css";
import "./mobile.css";
import App from "./App.svelte";

export default mount(App, { target: document.getElementById("app") });

// Served by `quark web`: the service worker makes it an installable app (PWA) and shows the
// "can't reach the computer" page and the push notices (desktop/web/sw.js). Needs HTTPS (such as
// `tailscale serve`) or localhost.
if (window.__QUARK_WEB__ && "serviceWorker" in navigator && window.isSecureContext) {
  addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}
