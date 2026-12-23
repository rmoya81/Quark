// node --test test/unit/ : what a project you open can and can't change.
"use strict";

const test = require("node:test");
const assert = require("node:assert");
const pkg = require("../../package.json");

test("the command and its options come only from the user's own settings", () => {
  // In a cloned repository's .vscode/settings.json, "quark.path" could run any program and
  // "quark.args" could turn approvals off (--shell-mode auto) or send the code elsewhere.
  const props = pkg.contributes.configuration.properties;
  assert.strictEqual(props["quark.path"].scope, "machine");
  assert.strictEqual(props["quark.args"].scope, "machine");
});

test("the extension stays off in a folder VS Code doesn't trust", () => {
  assert.strictEqual(pkg.capabilities.untrustedWorkspaces.supported, false);
});
