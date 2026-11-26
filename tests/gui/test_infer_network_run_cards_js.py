from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipIf(shutil.which("node") is None, "Node.js unavailable")
class RunCardsJavaScriptTests(unittest.TestCase):
    def test_parameter_warnings_update_without_blocking_run_collection(self):
        code = r"""
const fs = require("fs"), path = require("path"), vm = require("vm");
const assert = require("assert/strict");
const cache = new Map();
async function load(filename) {
  filename = path.resolve(filename);
  if (cache.has(filename)) return cache.get(filename);
  const module = new vm.SourceTextModule(fs.readFileSync(filename, "utf8"), {identifier: filename});
  cache.set(filename, module);
  await module.link((name, parent) => {
    const clean = name.split("?")[0];
    return load(clean.startsWith("/static-common/")
      ? path.join(process.argv[2], clean.slice("/static-common/".length))
      : path.resolve(path.dirname(parent.identifier), clean));
  });
  return module;
}
function element() {
  const classes = new Set();
  return {
    children: [], content: "",
    classList: {
      add: (...names) => names.forEach(name => classes.add(name)),
      remove: (...names) => names.forEach(name => classes.delete(name)),
      contains: name => classes.has(name),
      toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name),
    },
    set textContent(value) { this.children = []; this.content = value; },
    get textContent() { return this.content + this.children.map(child => child.textContent).join("\n"); },
    set innerHTML(value) { this.children = []; this.content = value; },
    appendChild(child) { this.children.push(child); },
  };
}
(async () => {
  global.CSS = {escape: value => value};
  const input = {value: "10"};
  const fieldError = element();
  const field = Object.assign(element(), {querySelector: selector =>
    selector === ":scope .param-input" ? input : fieldError});
  const form = {querySelector: () => field};
  const validation = element();
  const mode = {value: "global", options: []};
  const nodes = {
    ".tool-id": {value: "example"}, ".run-id": {value: "example__01"},
    ".run-params-form": form, ".run-validation": validation,
    ".execution-group-mode": mode,
  };
  const card = Object.assign(element(), {
    querySelector: selector => selector.startsWith(".run-params-form > .param-field") ? field
      : selector === ".run-validation > div" ? validation.children[0] : nodes[selector] || null,
    querySelectorAll: () => [field],
  });
  global.document = {
    getElementById: id => ({value: id === "taxonomic-group" ? "animal" : "9606"}),
    querySelectorAll: () => [card], createElement: element,
  };
  const module = await load(process.argv[1]);
  await module.evaluate();
  const api = module.namespace;
  const state = cache.get(path.resolve(path.dirname(process.argv[1]), "../core/state.js")).namespace.state;
  state.preflightReport = {dataset: {genes: 8, columns: 20}};
  const warning = {action: "warn", conditions: [
    {field: "param.iterations", op: "lt", value: 50},
  ], message: "A short chain does not establish convergence."};
  const tool = {
    tool_id: "example", name: "Example", taxonomic_scope: {allowed_groups: ["animal"]},
    params_schema: {iterations: {type: "int", default: 10, min: 1}},
    compatibility_rules: [warning, warning, {action: "block", conditions: [
      {field: "param.iterations", op: "lt", value: 5},
    ], message: "At least five iterations are required."}],
    spec: {runtime_resources: {threading: {
      supported: false, default_threads: 1, max_threads: 1, upstream_mapping: "serial",
    }}},
    execution_capabilities: ["global"], required_extras: [],
  };
  const catalogBefore = JSON.stringify(tool);
  api.initRunCards({getToolById: () => tool, listProvidedExtraKeys: () => new Set()});

  assert.equal(api.refreshRunCardsValidation(), true);
  assert.equal(card.classList.contains("invalid"), false);
  assert.equal(validation.classList.contains("warning-box"), true);
  assert.equal(validation.children.length, 1, "Repeated warnings are deduplicated");
  assert.match(validation.textContent, /Warning: A short chain/);
  assert.equal(api.collectRuns()[0].params.iterations, 10, "Warnings permit planning and execution");

  input.value = "50";
  assert.equal(api.refreshRunCardsValidation(), true);
  assert.equal(validation.classList.contains("warning-box"), false);
  assert.equal(validation.classList.contains("ok"), true);
  assert.equal(validation.textContent, "Run configuration looks valid.");

  input.value = "2";
  assert.equal(api.refreshRunCardsValidation(), false);
  assert.equal(card.classList.contains("invalid"), true);
  assert.equal(validation.classList.contains("err"), true);
  assert.equal(validation.children.length, 2, "Warnings and errors remain independently visible");
  assert.match(validation.children[0].textContent, /At least five/);
  assert.match(validation.children[1].textContent, /Warning: A short chain/);
  assert.throws(() => api.collectRuns(), /At least five/);

  input.value = "not an integer";
  assert.equal(api.refreshRunCardsValidation(), false);
  assert.match(validation.textContent, /expected integer/);
  assert.throws(() => api.collectRuns(), /expected integer/);

  input.value = "50";
  tool.compatibility_rules.push({action: "warn", conditions: [
    {field: "param.iterations", op: "gte", value: 50},
    {field: "dataset.expression.columns", op: "lt", value: 30},
  ], message: "This configuration needs review for a small dataset."});
  assert.equal(api.refreshRunCardsValidation(), true);
  assert.match(validation.textContent, /small dataset/);
  state.preflightReport.dataset.columns = 30;
  assert.equal(api.refreshRunCardsValidation(), true);
  assert.equal(validation.classList.contains("ok"), true);
  tool.compatibility_rules.pop();
  assert.equal(JSON.stringify(tool), catalogBefore, "Run validation never mutates catalog metadata");
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        env = {
            key: value for key, value in os.environ.items()
            if key not in {"NODE_CHANNEL_FD", "NODE_CHANNEL_SERIALIZATION_MODE"}
        }
        result = subprocess.run(
            [
                "node", "--experimental-vm-modules", "-e", code,
                str(ROOT / "andrea/gui/infer_network/static/app/runs/cards.js"),
                str(ROOT / "andrea/gui/common/static"),
            ],
            text=True, capture_output=True, timeout=30, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
