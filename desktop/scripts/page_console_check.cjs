// Loads `quark web` in a real browser, at phone size and at desktop size, and fails if the page
// logs an error to the console. A Svelte effect loop (effect_update_depth_exceeded) leaves a page
// that looks fine but stops updating in places, and only the console says so.
//
//   node desktop/scripts/page_console_check.cjs            (needs `quark` and Playwright)
//
// It starts its own scripted model (mock_provider.py) and its own quark web in a throwaway home
// and project, writes three conversations, then reloads each size a few times.
const { spawn, execFileSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { chromium } = require("playwright");

const MOCK_PORT = 8786;
const WEB_PORT = 8796;
const root = fs.mkdtempSync(path.join(os.tmpdir(), "quark-console-"));
const home = path.join(root, "home");
const project = path.join(root, "Quark");
fs.mkdirSync(home);
fs.mkdirSync(project);
fs.writeFileSync(path.join(project, "README.md"), "# demo\n");
execFileSync("git", ["init", "-q"], { cwd: project });

const children = [];
const stop = () => children.forEach((c) => { try { c.kill(); } catch {} });
process.on("exit", stop);

function start(cmd, args, env) {
  const child = spawn(cmd, args, { cwd: project, env: { ...process.env, ...env, HOME: home, USERPROFILE: home } });
  let log = "";
  child.stdout.on("data", (d) => (log += d));
  child.stderr.on("data", (d) => (log += d));
  children.push(child);
  return () => log;
}

async function waitFor(fn, what, ms = 30000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const v = await fn();
    if (v) return v;
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`timed out waiting for ${what}`);
}

const SIZES = [
  { name: "phone", viewport: { width: 412, height: 915 }, isMobile: true, hasTouch: true },
  { name: "desktop", viewport: { width: 1280, height: 800 } },
];

(async () => {
  start("python3", [path.join(__dirname, "mock_provider.py")], { QUARK_MOCK_PORT: String(MOCK_PORT) });
  const webLog = start("quark", ["--model", "glm-5.3-flash", "--shell-mode", "auto", "web", "--port", String(WEB_PORT)], {
    QUARK_PROVIDER: "custom",
    QUARK_BASE_URL: `http://127.0.0.1:${MOCK_PORT}/v1`,
    CUSTOM_API_KEY: "x",
  });
  const token = await waitFor(() => (webLog().match(/token=([A-Za-z0-9_\-]+)/) || [])[1], "quark web's link");
  const url = `http://localhost:${WEB_PORT}/?token=${token}`;

  const browser = await chromium.launch();
  const problems = [];
  for (const size of SIZES) {
    const { name, ...options } = size;
    const ctx = await browser.newContext(options);
    const page = await ctx.newPage();
    const errors = [];
    page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
    page.on("pageerror", (e) => errors.push(`${e.message}`));
    // A phone opens on its first screen (Home.svelte), over the chat: tap through to the
    // conversation, as a person does.
    const toChat = async () => {
      const card = page.locator(".home .open-here");
      if (await card.count()) await card.click();
    };
    await page.goto(url);
    await page.waitForSelector("textarea", { timeout: 20000 });
    await page.waitForTimeout(1000);
    await toChat();
    if (name === "phone") {
      // Conversations to load: a plain one, one that runs a command, and a new one.
      for (const text of ["Explain this project", "Use the shell to show the status", "And the cart?"]) {
        await page.locator("textarea").first().fill(text);
        await page.locator("button.send:not(.stop)").click();
        await waitFor(async () => (await page.locator("button.send.stop").count()) === 0, "the answer", 60000);
      }
    }
    for (let i = 0; i < 3; i++) {
      await page.reload();
      await page.waitForSelector("textarea", { timeout: 20000 });
      await page.waitForTimeout(2000);
      // Reloaded on a conversation, a phone comes back to it, not to the first screen.
      if (name === "phone" && (await page.locator(".home").count())) problems.push("phone: a reload went back to the first screen");
      await toChat();
    }
    // A notice (on a phone it sits in the bottom bar).
    await page.evaluate(() => {
      navigator.mediaDevices && (navigator.mediaDevices.getUserMedia = async () => {
        const e = new Error("Could not start audio source");
        e.name = "NotReadableError";
        throw e;
      });
    });
    const mic = page.locator(".composer button.mic").first();
    if (await mic.count()) {
      await mic.click();
      await page.waitForTimeout(1000);
    }
    console.log(`${name}: ${errors.length} console error(s)`);
    for (const e of errors) problems.push(`${name}: ${e.slice(0, 300)}`);
    await ctx.close();
  }
  await browser.close();
  stop();
  if (problems.length) {
    console.error(problems.join("\n"));
    process.exit(1);
  }
})().catch((e) => {
  console.error(e);
  stop();
  process.exit(1);
});
