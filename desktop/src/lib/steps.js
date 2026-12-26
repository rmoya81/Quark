// Which finished steps may fold into the one grey line of Steps.svelte. Only steps that look
// and change nothing: reading, listing, searching, and a command the approval card would call
// "only looks" (risk.js). A command that changes or deletes things, an MCP call (it can do
// anything elsewhere), memory changes and plugin tools stay as cards, like edits and errors.
import { shellRisk } from "./risk.js";

const LOOKING = new Set([
  "read_file", "list_dir", "search_files", "find_definition", "find_references",
  "web_search", "web_fetch", "load_skill", "request_tools", "goal",
]);

export function foldable(block) {
  if (block?.type !== "tool" || block.running || block.error || block.approval || block.output == null) return false;
  if (block.name === "run_shell") return shellRisk(block.arguments?.command) === "read";
  return LOOKING.has(block.name);
}
