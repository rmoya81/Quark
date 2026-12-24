"""Runs `quark web` on this Mac (mock model) behind HTTPS and drives the iOS Simulator's Safari
with safaridriver: pairing, a chat with an approval, what the browser supports, sound unlocked
from a tap, and Safari's own recordings decoded by Quark. Writes out/report.json + screenshots.
Only for the iphone-safari-simulador branch's workflow."""

from __future__ import annotations

import base64
import datetime
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)
WORK = Path("/tmp/qk")
HOME = WORK / "home"
REPORT: dict = {}


def log(*a):
    print(*a, flush=True)


def sh(*cmd, check=True, **kw):
    log("$", " ".join(map(str, cmd)))
    return subprocess.run(cmd, check=check, text=True, capture_output=True, **kw)


def make_cert():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "quark.test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("quark.test")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    (WORK / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (WORK / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def tls_front(listen=8443, target=8790):
    """A stand-in for `tailscale serve`: HTTPS in front of quark web, with X-Forwarded-Proto."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(WORK / "c.pem", WORK / "k.pem")

    def pipe(a, b):
        try:
            while d := a.recv(65536):
                b.sendall(d)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def handle(c):
        try:
            t = ctx.wrap_socket(c, server_side=True)
            buf = b""
            while b"\r\n" not in buf:
                d = t.recv(65536)
                if not d:
                    return
                buf += d
        except Exception:
            return c.close()
        u = socket.create_connection(("127.0.0.1", target))
        line, rest = buf.split(b"\r\n", 1)
        u.sendall(line + b"\r\nX-Forwarded-Proto: https\r\n" + rest)
        threading.Thread(target=pipe, args=(u, t), daemon=True).start()
        pipe(t, u)

    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", listen))
    s.listen(64)

    def serve():
        while True:
            c, _ = s.accept()
            threading.Thread(target=handle, args=(c,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()


def start_quark():
    (HOME / ".quark").mkdir(parents=True, exist_ok=True)
    (HOME / ".quark" / "config.json").write_text(json.dumps({"web_url": "https://quark.test:8443/"}))
    ws = WORK / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "README.md").write_text("# demo\n")
    subprocess.run(["git", "init", "-q"], cwd=ws)
    env = {**os.environ, "HOME": str(HOME), "QUARK_PROVIDER": "custom", "QUARK_BASE_URL": "http://127.0.0.1:8766/v1", "CUSTOM_API_KEY": "x"}
    subprocess.Popen([sys.executable, str(ROOT / "desktop/scripts/mock_provider.py")], stdout=open(OUT / "mock.log", "w"), stderr=subprocess.STDOUT)
    subprocess.Popen(
        ["quark", "--workspace", str(ws), "--model", "mock", "--shell-mode", "ask", "web", "--port", "8790", "--allow-host", "quark.test"],
        env=env, stdout=open(OUT / "web.log", "w"), stderr=subprocess.STDOUT,
    )
    time.sleep(5)


def pair_link() -> str:
    env = {**os.environ, "HOME": str(HOME)}
    return sh("quark", "web", "--port", "8790", "--pair", env=env).stdout.split()[0]


def pick_simulator() -> str:
    data = json.loads(sh("xcrun", "simctl", "list", "devices", "available", "-j").stdout)["devices"]

    def version(runtime):
        m = re.search(r"iOS-(\d+)-(\d+)", runtime)
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)

    best = None
    for runtime, devices in data.items():
        if "iOS" not in runtime:
            continue
        for d in devices:
            if d["name"].startswith("iPhone") and (best is None or version(runtime) > best[0]):
                best = (version(runtime), d)
    REPORT["simulator"] = {"ios": ".".join(map(str, best[0])), "device": best[1]["name"]}
    return best[1]["udid"]


def step(name):
    def wrap(fn):
        def run(*a):
            log(f"\n=== {name}")
            try:
                REPORT[name] = fn(*a) or "ok"
            except Exception as exc:
                REPORT[name] = {"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-1500:]}
            log(json.dumps(REPORT[name], indent=1)[:3000])
        return run
    return wrap


def tap(driver, element):
    """A finger tap (W3C touch pointer); safaridriver's plain click on the iOS Simulator can
    turn into a text selection instead of a click."""
    from selenium.webdriver.common.actions.action_builder import ActionBuilder
    from selenium.webdriver.common.actions.pointer_input import PointerInput
    from selenium.webdriver.common.actions import interaction

    try:
        finger = PointerInput(interaction.POINTER_TOUCH, "finger")
        actions = ActionBuilder(driver, mouse=finger)
        actions.pointer_action.move_to(element).pointer_down().pause(0.05).pointer_up()
        actions.perform()
        return "touch"
    except Exception as exc:
        log("touch tap failed:", exc)
        element.click()
        return "click"


def js_click(driver, element):
    driver.execute_script("arguments[0].click()", element)


def type_into(driver, element, text):
    """Sets a field's text the way typing would (an input event), for Svelte's binding."""
    driver.execute_script(
        "const e = arguments[0]; e.focus(); e.value = arguments[1];"
        "e.dispatchEvent(new Event('input', { bubbles: true }));", element, text)


def shot(driver, udid, name):
    try:
        driver.save_screenshot(str(OUT / f"{name}.png"))
    except Exception:
        sh("xcrun", "simctl", "io", udid, "screenshot", str(OUT / f"{name}.png"), check=False)


PROBE = """
const done = arguments[arguments.length - 1];
(async () => {
  const types = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm", "audio/mp4;codecs=mp4a.40.2"];
  const reg = await navigator.serviceWorker?.getRegistration();
  return {
    ua: navigator.userAgent, standalone: navigator.standalone, secure: isSecureContext,
    serviceWorker: "serviceWorker" in navigator, swRegistered: !!reg, pushManager: "PushManager" in window,
    notification: typeof Notification, mediaRecorder: typeof MediaRecorder,
    recorderTypes: typeof MediaRecorder === "undefined" ? [] : types.filter((t) => MediaRecorder.isTypeSupported(t)),
    getUserMedia: !!navigator.mediaDevices?.getUserMedia, speechSynthesis: "speechSynthesis" in window,
    audioContext: typeof (window.AudioContext || window.webkitAudioContext),
    installButton: [...document.querySelectorAll("button")].filter((b) => /Install/.test(b.getAttribute("aria-label") || "")).length,
    fieldFonts: [...document.querySelectorAll("textarea,input")].map((e) => getComputedStyle(e).fontSize),
    safeArea: getComputedStyle(document.documentElement).getPropertyValue("--sat") || null,
    viewport: [innerWidth, innerHeight, devicePixelRatio],
  };
})().then(done, (e) => done({ error: String(e) }));
"""

# A button whose tap makes one AudioContext at once and another after a wait, and plays a short
# silence: what Talk now does in the tap, against what it did before (after awaiting the mic).
UNLOCK_SETUP = """
const b = document.createElement("button");
b.id = "unlock-test"; b.textContent = "unlock test";
b.style = "position:fixed;top:120px;left:20px;z-index:9999;padding:20px;font-size:20px";
window.__unlock = null;
b.onclick = () => {
  const now = new AudioContext();
  const player = new Audio("data:audio/wav;base64,UklGRnQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YVAAAACAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgA==");
  const played = player.play().then(() => "played", (e) => e.name);
  setTimeout(async () => {
    const later = new AudioContext();
    const second = new Audio("data:audio/wav;base64,UklGRnQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YVAAAACAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgA==");
    const laterPlay = await second.play().then(() => "played", (e) => e.name);
    player.src = second.src;
    const reused = await player.play().then(() => "played", (e) => e.name);
    window.__unlock = { inTap: now.state, afterWait: later.state, inTapPlay: await played, laterNewPlayer: laterPlay, laterSamePlayer: reused };
  }, 1500);
};
document.body.appendChild(b);
"""

RECORD_SETUP = """
const slice = arguments[0];
window.__rec = null;
let b = document.getElementById("rec-test");
if (!b) {
  b = document.createElement("button");
  b.id = "rec-test"; b.textContent = "record test";
  b.style = "position:fixed;top:220px;left:20px;z-index:9999;padding:20px;font-size:20px";
  document.body.appendChild(b);
}
b.onclick = () => { const ctx = new AudioContext(); window.__recPromise = record(ctx, slice).then((r) => (window.__rec = r), (e) => (window.__rec = { error: String(e) })); };
async function record(ctx, slice) {
  const osc = ctx.createOscillator();
  osc.frequency.value = 440;
  const dest = ctx.createMediaStreamDestination();
  osc.connect(dest); osc.start();
  const types = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm"];
  const type = types.find((t) => MediaRecorder.isTypeSupported(t)) || "";
  const rec = new MediaRecorder(dest.stream, type ? { mimeType: type } : undefined);
  const chunks = [];
  rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  const stopped = new Promise((r) => (rec.onstop = r));
  slice ? rec.start(250) : rec.start();
  await new Promise((r) => setTimeout(r, 2000));
  rec.stop(); await stopped; osc.stop();
  const blob = new Blob(chunks, { type: rec.mimeType || type });
  const data = await new Promise((r) => { const f = new FileReader(); f.onload = () => r(String(f.result).split(",")[1]); f.readAsDataURL(blob); });
  return { type: blob.type, chunks: chunks.length, bytes: blob.size, data, contextState: ctx.state };
}
"""


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    make_cert()
    tls_front()
    start_quark()
    udid = pick_simulator()
    sh("xcrun", "simctl", "boot", udid, check=False)
    sh("xcrun", "simctl", "bootstatus", udid, "-b")
    sh("xcrun", "simctl", "keychain", udid, "add-root-cert", str(WORK / "c.pem"), check=False)
    for key in ("RemoteAutomationEnabled", "WebKitRemoteAutomationEnabled", "AllowRemoteAutomation"):
        sh("xcrun", "simctl", "spawn", udid, "defaults", "write", "com.apple.mobilesafari", key, "-bool", "YES", check=False)
    # Safari opened once beforehand: a cold simulator can take longer than safaridriver waits.
    sh("xcrun", "simctl", "launch", udid, "com.apple.mobilesafari", check=False)
    time.sleep(20)
    sh("xcrun", "simctl", "terminate", udid, "com.apple.mobilesafari", check=False)
    driver_proc = subprocess.Popen(["safaridriver", "-p", "4444"], stdout=open(OUT / "safaridriver.log", "w"), stderr=subprocess.STDOUT)
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", 4444), timeout=1).close()
            break
        except OSError:
            time.sleep(1)

    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.safari.options import Options

    options = Options()
    options.set_capability("platformName", "iOS")
    options.set_capability("safari:useSimulator", True)
    options.set_capability("safari:deviceUDID", udid)
    driver = None
    for attempt in range(6):
        try:
            driver = webdriver.Remote("http://127.0.0.1:4444", options=options)
            break
        except Exception as exc:
            log("session failed:", exc)
            time.sleep(20)
    if driver is None:
        REPORT["session"] = "safaridriver couldn't start a session on the simulator"
        return
    driver.set_script_timeout(60)

    @step("pairing")
    def pairing():
        link = pair_link()
        driver.get(link)
        for _ in range(60):  # a cold runner takes a while to start the first core
            if driver.find_elements(By.CSS_SELECTOR, "textarea"):
                break
            time.sleep(1)
        shot(driver, udid, "1-paired")
        return {"url": driver.current_url, "composer": len(driver.find_elements(By.CSS_SELECTOR, "textarea"))}

    @step("supports")
    def supports():
        return driver.execute_async_script(PROBE)

    @step("approval")
    def approval():
        box = driver.find_element(By.CSS_SELECTOR, "textarea")
        type_into(driver, box, "run shell please")
        js_click(driver, driver.find_element(By.CSS_SELECTOR, "button.send:not(.stop)"))
        time.sleep(6)
        shot(driver, udid, "2-approval")
        find = "return [...document.querySelectorAll('button')].find((b) => ['Allow', 'Permitir'].includes(b.textContent.trim())) || null"
        allow = None
        for _ in range(30):
            allow = driver.execute_script(find)
            if allow:
                break
            time.sleep(1)
        if not allow:
            return {"error": "no Allow button", "text": driver.find_element(By.TAG_NAME, "main").text[-500:]}
        shot(driver, udid, "2-approval")
        time.sleep(1.5)  # the card ignores taps in its first moments
        js_click(driver, allow)
        how = "js"
        time.sleep(6)
        shot(driver, udid, "3-answered")
        text = driver.find_element(By.TAG_NAME, "main").text
        return {"answered": "Want me to go deeper" in text, "ran_git_status": "git status" in text, "tap": how}

    @step("sound_unlock")
    def sound_unlock():
        outside = driver.execute_script("const c = new AudioContext(); const s = c.state; c.close(); return s")
        driver.execute_script(UNLOCK_SETUP)
        how = tap(driver, driver.find_element(By.ID, "unlock-test"))
        time.sleep(5)
        return {"context_made_outside_a_tap": outside, "tap": how, "in_a_tap": driver.execute_script("return window.__unlock")}

    @step("install_hint")
    def install_hint():
        js_click(driver, driver.find_element(By.CSS_SELECTOR, "header button.icon-btn"))
        time.sleep(1.5)
        buttons = [b for b in driver.find_elements(By.TAG_NAME, "button") if (b.get_attribute("aria-label") or "").startswith("Install")]
        if not buttons:
            shot(driver, udid, "4-sidebar")
            return {"error": "no Install button in the sidebar"}
        js_click(driver, buttons[0])
        time.sleep(1)
        shot(driver, udid, "4-install-hint")
        return {"toast": driver.find_element(By.CSS_SELECTOR, ".toast").text}

    @step("recordings")
    def recordings():
        from quark.voice import decode_audio

        found = {}
        for slice_ in (False, True):
            driver.execute_script(RECORD_SETUP, slice_)
            tap(driver, driver.find_element(By.ID, "rec-test"))
            got = None
            for _ in range(20):
                time.sleep(1)
                got = driver.execute_script("return window.__rec")
                if got:
                    break
            if not got or "error" in got:
                found["sliced" if slice_ else "whole"] = got or {"error": "the tap didn't start it"}
                continue
            if got["bytes"] < 1000:
                found["sliced" if slice_ else "whole"] = {k: v for k, v in got.items() if k != "data"}
                continue
            if "error" in got:
                found["sliced" if slice_ else "whole"] = got
                continue
            suffix = ".m4a" if "mp4" in got["type"] else ".webm"
            path = OUT / f"safari-{'sliced' if slice_ else 'whole'}{suffix}"
            path.write_bytes(base64.b64decode(got["data"]))
            samples = decode_audio(path)
            found["sliced" if slice_ else "whole"] = {
                "type": got["type"], "chunks": got["chunks"], "bytes": got["bytes"], "context": got["contextState"],
                "decoded_seconds": round(len(samples) / 16000, 2), "peak": round(float(abs(samples).max()) if len(samples) else 0, 3),
            }
        return found

    @step("signed_out_page")
    def signed_out_page():
        driver.delete_all_cookies()
        driver.get("https://quark.test:8443/")
        time.sleep(4)
        shot(driver, udid, "5-signed-out")
        type_into(driver, driver.find_element(By.ID, "pl"), pair_link())
        js_click(driver, driver.find_element(By.CSS_SELECTOR, "#pf button"))
        time.sleep(6)
        shot(driver, udid, "6-pasted")
        return {"url": driver.current_url, "composer": len(driver.find_elements(By.CSS_SELECTOR, "textarea"))}

    for test in (pairing, supports, approval, sound_unlock, install_hint, recordings, signed_out_page):
        test()
    driver.quit()
    driver_proc.terminate()


if __name__ == "__main__":
    try:
        main()
    finally:
        (OUT / "report.json").write_text(json.dumps(REPORT, indent=2))
        log(json.dumps(REPORT, indent=2)[:8000])
