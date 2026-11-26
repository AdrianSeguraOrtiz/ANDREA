"""Catalog explanations keep dataset issues separate from run configuration."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipIf(shutil.which("node") is None, "Node.js is not installed")
class CatalogJavaScriptTests(unittest.TestCase):
    def test_catalog_reasons_and_declared_conditional_input_documentation(self):
        script = r"""
const fs = require("fs"), path = require("path"), vm = require("vm");
const assert = require("assert/strict");
const cache = new Map();
async function load(filename) {
  filename = path.resolve(filename);
  if (cache.has(filename)) return cache.get(filename);
  const module = new vm.SourceTextModule(fs.readFileSync(filename, "utf8"), {identifier: filename});
  cache.set(filename, module);
  await module.link((name, parent) => load(path.resolve(path.dirname(parent.identifier), name)));
  return module;
}
(async () => {
  const module = await load(process.argv[1]);
  await module.evaluate();
  const {toolIssuePayload, toolSpecInfoPayload} = module.namespace;
  const tool = {
    tool_id: "method", name: "Method",
    conditional_required_extras: [{input: "groups", execution: "mode", op: "eq",
      value: "group_emulated", message: "Groups are required for grouped execution."}],
  };
  const warning = {severity: "warn", code: "catalog_warning", message: "Optional TF list is absent."};
  const entry = {tool_id: "method", issues: [warning, warning]};
  const warned = toolIssuePayload(tool, entry, "warning");
  assert.deepEqual(warned.sections, [{title: "Warnings", open: true, items: [warning.message]}]);
  assert.equal(warned.chips.find(item => item.label === "warnings").value, "1");
  assert(!warned.chips.some(item => item.label === "conditional"));
  assert(!warned.description.includes("configuration"));
  const block = {severity: "block", code: "compatibility", message: "Only bulk expression is supported."};
  const blocked = toolIssuePayload(tool, {...entry, issues: [block, warning]}, "blocked");
  assert.deepEqual(blocked.sections.map(item => item.items), [[block.message], [warning.message]]);
  const modes = await load(path.resolve(path.dirname(process.argv[1]), "../runs/execution_modes.js"));
  await modes.evaluate();
  const available = modes.namespace.executionModeAvailability;
  assert.equal(available({mode: "series_aggregated", providedExtras: new Set()}).available, false);
  assert.equal(available({mode: "series_aggregated", providedExtras: new Set(["groups"])}).available, false);
  assert.equal(available({mode: "series_aggregated", providedExtras: new Set(["column_descriptors"])}).available, true);
  assert.equal(available({mode: "group_aggregated", providedExtras: new Set(["column_descriptors"])}).available, false);
  assert.equal(modes.namespace.executionModeLabel("series_aggregated"), "Series aggregated");
  const declaredInputs = toolSpecInfoPayload(tool).sections.find(item => item.title === "Execution and Inputs");
  assert.equal(declaredInputs.conditions.length, 1);
  assert(JSON.stringify(declaredInputs.conditions).includes("Groups are required"));
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        env = {
            key: value for key, value in os.environ.items()
            if key not in {"NODE_CHANNEL_FD", "NODE_CHANNEL_SERIALIZATION_MODE"}
        }
        result = subprocess.run(
            [
                shutil.which("node") or "node", "--experimental-vm-modules", "-e", script,
                str(ROOT / "andrea/gui/infer_network/static/app/catalog/model.js"),
            ],
            text=True, capture_output=True, timeout=30, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
