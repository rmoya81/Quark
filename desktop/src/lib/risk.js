// What a step asking for permission will do, in words, and how risky it is: "read" (only
// looks), "change" (changes the project's files) or "danger" (deletes, publishes, runs as
// administrator, or reaches outside the project). A guide for the person deciding, not a
// guarantee: the sandbox and the permission rules are what actually limit a command.

const READ_ONLY = new Set([
  "ls", "dir", "cat", "head", "tail", "less", "more", "grep", "rg", "find", "fd", "pwd", "echo", "printf",
  "wc", "which", "whereis", "type", "uname", "whoami", "id", "date", "printenv", "df", "du", "free",
  "ps", "top", "file", "stat", "tree", "diff", "cmp", "sort", "uniq", "cut", "jq", "hostname", "uptime",
  "nproc", "lsb_release", "sw_vers", "true", "test",
]);
const GIT_READ = new Set(["status", "diff", "log", "show", "branch", "remote", "blame", "describe", "rev-parse", "ls-files", "grep", "shortlog", "tag"]);
const DANGER = [
  /(^|[\s;&|(])sudo\b/, /(^|[\s;&|(])rm\s+(-\w*[rf]|--recursive|--force)/, /\bgit\s+push\b/,
  /\bgit\s+reset\s+--hard\b/, /\bgit\s+clean\b/, /\bgit\s+(checkout|restore)\s+(--\s+)?\./, /\bmkfs\b/,
  /\bdd\s+if=/, /\b(curl|wget)\b[^|]*\|\s*(ba|z)?sh\b/, /\bchmod\s+-R\b/, /\bchown\b/,
  /\b(npm|pnpm|yarn|cargo|twine|gh)\s+publish\b/, /\bgh\s+(release|pr|issue|repo)\s+(create|delete|merge|close)/,
  />\s*~|>\s*\/(?!dev\/null)/, /\bshutdown\b|\breboot\b/, /\bkill(all)?\b/, /\bdocker\s+(rm|rmi|system\s+prune)/,
];

function shellRisk(command) {
  const text = String(command || "").trim();
  if (!text) return "change";
  if (DANGER.some((re) => re.test(text))) return "danger";
  // A command inside the command ($(…), `…`, <(…)) can do anything: never "only looks".
  if (/\$\(|`|[<>]\(/.test(text)) return "change";
  // Every part of a pipeline or list (or of the lines of a script) has to be a reading one for
  // the whole to only read.
  const parts = text.split(/\s*(?:&&|\|\||;|\||\n)\s*/).filter(Boolean);
  const reads = parts.every((part) => {
    if (/(^|[^>&\d])>/.test(part.replace(/\d*>\s*(&\d+|\/dev\/null)/g, ""))) return false; // writes a file
    const words = part.replace(/^\(+/, "").split(/\s+/);
    // Reading commands that can also run, delete or write: only when they don't here.
    if (words[0] === "find" && /\s-(exec|execdir|ok|okdir|delete|fprint0?|fprintf|fls)\b/.test(part)) return false;
    if ((words[0] === "sort" || words[0] === "tree") && /\s(-o|--output)\b/.test(part)) return false;
    if (words[0] === "date" && /\s(-s|--set)\b/.test(part)) return false;
    if (words[0] === "git") return GIT_READ.has(words[1]) && !/\s-(d|D|m|M)\b|--delete|--set-url|\badd\b|\bremove\b/.test(part);
    return READ_ONLY.has(words[0]);
  });
  return reads ? "read" : "change";
}

/** {level, key} for an approval: key is the i18n key of the sentence that says it in words. */
export function approvalRisk(block) {
  const q = block.question || "";
  if (q.startsWith("Run shell command") || q.startsWith("Let this command write")) {
    // The whole command: a script's later lines count as much as its first.
    const command = q.startsWith("Let this command write")
      ? String(block.detail || "").split("\n")[0]
      : String(block.detail || "").replace(/^\$\s*/, "");
    const level = q.startsWith("Let this command write") ? "danger" : shellRisk(command);
    return { level, key: `risk.shell.${level}` };
  }
  if (q.startsWith("Change this file")) return { level: "change", key: "risk.file" };
  if (q.startsWith("Spawn a side agent")) return { level: "change", key: "risk.agent" };
  if (q.startsWith("Call MCP tool")) return { level: "change", key: "risk.mcp" };
  if (q.startsWith("Install this language server")) return { level: "change", key: "risk.install" };
  return { level: "change", key: "risk.other" };
}

export { shellRisk };
