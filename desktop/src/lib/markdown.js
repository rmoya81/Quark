import { Marked } from "marked";
import DOMPurify from "dompurify";
import { t } from "./i18n.svelte.js";
import { toast } from "./store.svelte.js";
import { copyText } from "./clipboard.js";
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import c from "highlight.js/lib/languages/c";
import cpp from "highlight.js/lib/languages/cpp";
import csharp from "highlight.js/lib/languages/csharp";
import css from "highlight.js/lib/languages/css";
import diff from "highlight.js/lib/languages/diff";
import go from "highlight.js/lib/languages/go";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import kotlin from "highlight.js/lib/languages/kotlin";
import markdown from "highlight.js/lib/languages/markdown";
import php from "highlight.js/lib/languages/php";
import powershell from "highlight.js/lib/languages/powershell";
import python from "highlight.js/lib/languages/python";
import ruby from "highlight.js/lib/languages/ruby";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import swift from "highlight.js/lib/languages/swift";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
import ini from "highlight.js/lib/languages/ini";
import dockerfile from "highlight.js/lib/languages/dockerfile";

const languages = {
  bash, c, cpp, csharp, css, diff, go, java, javascript, json, kotlin, markdown, php,
  powershell, python, ruby, rust, sql, swift, typescript, xml, yaml, ini, dockerfile,
};
for (const [name, lang] of Object.entries(languages)) hljs.registerLanguage(name, lang);
const aliases = {
  sh: "bash", shell: "bash", zsh: "bash", console: "bash", js: "javascript", jsx: "javascript",
  ts: "typescript", tsx: "typescript", py: "python", rb: "ruby", rs: "rust", yml: "yaml",
  html: "xml", svelte: "xml", vue: "xml", toml: "ini", ps1: "powershell", cs: "csharp",
  "c++": "cpp", kt: "kotlin", md: "markdown", patch: "diff",
};

// Shell gets no colours: highlight.js only knows a few of its words, and a command half in
// colour reads worse than one in plain text.
const PLAIN = new Set(["bash", "sh", "shell", "zsh", "console", "shellsession", "powershell", "ps1", "bat", "cmd"]);

export function highlight(code, lang) {
  const name = aliases[lang] || lang;
  if (PLAIN.has(String(lang || "").toLowerCase()) || PLAIN.has(String(name || "").toLowerCase())) return escapeHtml(code);
  try {
    if (name && hljs.getLanguage(name)) return hljs.highlight(code, { language: name }).value;
  } catch {
    /* fall through */
  }
  return escapeHtml(code);
}

export function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
}

const marked = new Marked({
  gfm: true,
  breaks: false,
  renderer: {
    // Images from the web are never loaded (the page's CSP blocks them too): fetching one would
    // send its address, and anything the model put in it, to that server. They show as a link.
    image({ href, text }) {
      const url = href || "";
      if (/^data:image\//i.test(url)) return `<img src="${escapeHtml(url)}" alt="${escapeHtml(text || "")}">`;
      const label = escapeHtml(text || url);
      return /^https?:/i.test(url) ? `<a href="${escapeHtml(url)}" class="image-link">🖼 ${label}</a>` : label;
    },
    code({ text, lang }) {
      const language = (lang || "").trim().split(/\s+/)[0].toLowerCase();
      const label = language ? `<span class="code-lang">${escapeHtml(language)}</span>` : "";
      return (
        `<div class="code-block"><div class="code-head">${label}` +
        `<button class="code-copy" data-copy type="button">${t("common.copy")}</button></div>` +
        `<pre tabindex="0"><code class="hljs">${highlight(text, language)}</code></pre></div>`
      );
    },
  },
});

// The same for <img> written as raw HTML in an answer: only pictures carried in the text itself.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "IMG" && !/^data:image\//i.test(node.getAttribute("src") || "")) {
    node.removeAttribute("src");
    node.removeAttribute("srcset");
  }
});

export function renderMarkdown(text) {
  const html = marked.parse(text || "", { async: false });
  return DOMPurify.sanitize(html, { ADD_ATTR: ["data-copy", "target"] });
}

// One delegated handler for every rendered message: copy buttons and external links.
export function markdownClicks(node) {
  async function onClick(event) {
    const copy = event.target.closest("[data-copy]");
    if (copy) {
      const code = copy.closest(".code-block")?.querySelector("code")?.innerText ?? "";
      if (!(await copyText(code))) return toast(t("common.cantCopy"), "error");
      copy.textContent = t("common.copiedShort");
      setTimeout(() => (copy.textContent = t("common.copy")), 1200);
      return;
    }
    const link = event.target.closest("a[href]");
    if (link) {
      event.preventDefault();
      await openExternal(link.getAttribute("href"));
    }
  }
  node.addEventListener("click", onClick);
  return { destroy: () => node.removeEventListener("click", onClick) };
}

export async function openExternal(url) {
  if (!/^(https?:|mailto:)/i.test(url)) return;
  if ("__TAURI_INTERNALS__" in window) {
    const { openUrl } = await import("@tauri-apps/plugin-opener");
    await openUrl(url);
  } else {
    window.open(url, "_blank", "noopener");
  }
}
