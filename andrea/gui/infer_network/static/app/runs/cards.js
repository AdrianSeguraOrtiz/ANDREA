import { $ } from "../core/dom.js";
import { state } from "../core/state.js";
import { conditionalRuleMatches, deepEqualJson, readParamsFromHost, renderParamsHost, resolvedDefaultParams, setParamFieldError } from "/static-common/app/params/schema_form.js?v=20260617d";
import { executionModeAvailability, executionModeLabel } from "./execution_modes.js";
import {
  customToolRunId,
  validateCustomToolRunIdentity,
} from "../catalog/external_tools.js";

let getToolByIdFn = null;
let listAvailableToolsFn = null;
let listProvidedExtraKeysFn = null;
let defaultGroupModeForToolFn = null;
let openParamsModalFn = null;
let onRunsChangedFn = null;
let onRunRemovedFn = null;

export function initRunCards({
  getToolById,
  listAvailableTools,
  listProvidedExtraKeys,
  defaultGroupModeForTool,
  openParamsModal,
  onRunsChanged,
  onRunRemoved,
}) {
  getToolByIdFn = getToolById;
  listAvailableToolsFn = listAvailableTools;
  listProvidedExtraKeysFn = listProvidedExtraKeys;
  defaultGroupModeForToolFn = defaultGroupModeForTool;
  openParamsModalFn = openParamsModal;
  onRunsChangedFn = onRunsChanged;
  onRunRemovedFn = onRunRemoved;
}

function notifyRunsChanged() {
  if (typeof onRunsChangedFn === "function") {
    onRunsChangedFn();
  }
}

function toolExecutionCapabilities(tool) {
  return Array.isArray(tool?.execution_capabilities)
    ? tool.execution_capabilities.map((item) => String(item || "").trim()).filter(Boolean)
    : [];
}

function toolThreading(tool) {
  const threading = tool?.spec?.runtime_resources?.threading;
  if (
    !threading ||
    typeof threading.supported !== "boolean" ||
    !Number.isInteger(threading.default_threads) ||
    threading.default_threads < 1 ||
    (
      threading.max_threads !== null &&
      (
        !Number.isInteger(threading.max_threads) ||
        threading.max_threads < threading.default_threads
      )
    ) ||
    (!threading.supported && (threading.default_threads !== 1 || threading.max_threads !== 1)) ||
    typeof threading.upstream_mapping !== "string" ||
    !threading.upstream_mapping ||
    threading.upstream_mapping !== threading.upstream_mapping.trim()
  ) {
    throw new Error("Tool runtime threading metadata is invalid.");
  }
  return threading;
}

function parseCpuAffinity(rawValue) {
  const raw = String(rawValue || "");
  if (!raw) {
    return null;
  }
  const tokens = raw.split(",");
  const cpus = tokens.map((token) => {
    if (!/^\d+$/.test(token)) {
      throw new Error("CPU affinity must use canonical comma-separated indices, e.g. 0,1,2,3.");
    }
    return Number(token);
  });
  if (cpus.some((cpu, index) => !Number.isSafeInteger(cpu) || cpu < 0 || (index > 0 && cpu <= cpus[index - 1]))) {
    throw new Error("CPU affinity indices must be unique and strictly increasing.");
  }
  return cpus;
}

function readRuntimeResources(card, tool) {
  const threading = toolThreading(tool);
  const rawThreads = String(card.querySelector(".runtime-threads")?.value || "");
  const rawRamGb = String(card.querySelector(".runtime-ram-gb")?.value || "");
  const rawCpuset = String(card.querySelector(".runtime-cpuset")?.value || "");
  const rawTimeout = String(card.querySelector(".runtime-timeout")?.value || "");
  const resources = {};
  let threads = null;
  if (rawThreads) {
    threads = Number(rawThreads);
    if (
      !Number.isInteger(threads) ||
      threads < 1 ||
      (threading.max_threads !== null && threads > threading.max_threads)
    ) {
      const upperBound = threading.max_threads === null
        ? "the run resource budget"
        : String(threading.max_threads);
      throw new Error(`Threads must be an integer from 1 to ${upperBound}.`);
    }
    if (!threading.supported && threads !== 1) {
      throw new Error("This tool is single-threaded and only accepts threads=1.");
    }
    resources.threads = threads;
  }
  if (rawRamGb) {
    const ramGb = Number(rawRamGb);
    if (!Number.isFinite(ramGb) || ramGb <= 0) {
      throw new Error("RAM must be a finite number greater than zero GiB.");
    }
    resources.ram_gb = ramGb;
  }
  const cpuset = parseCpuAffinity(rawCpuset);
  if (cpuset !== null) {
    if (threads === null) {
      throw new Error("Threads must be set explicitly when CPU affinity is provided.");
    }
    if (cpuset.length < threads) {
      throw new Error("CPU affinity must contain at least as many CPUs as threads.");
    }
    resources.cpuset_cpus = cpuset;
  }
  if (rawTimeout) {
    const timeoutSeconds = Number(rawTimeout);
    if (!Number.isFinite(timeoutSeconds) || timeoutSeconds <= 0) {
      throw new Error("Timeout must be a finite number greater than zero seconds.");
    }
    resources.timeout_seconds = timeoutSeconds;
  }
  return resources;
}

function fixedCustomExecutionMode(tool) {
  if (tool?.tool_origin !== "custom") {
    return null;
  }
  const executionMode = tool?.spec?.execution_mode;
  if (
    typeof executionMode !== "string" ||
    !executionMode ||
    executionMode !== executionMode.trim()
  ) {
    throw new Error("Custom tool execution_mode metadata is invalid.");
  }
  return executionMode;
}

function fixedCustomRunId(tool) {
  if (tool?.tool_origin !== "custom") {
    return null;
  }
  return customToolRunId(tool);
}

function currentDatasetOrganism() {
  const taxonomicGroup = String(document.getElementById("taxonomic-group")?.value || "").trim();
  const taxonRaw = String(document.getElementById("organism-ncbi-taxon-id")?.value || "").trim();
  const parsedTaxon = taxonRaw ? Number.parseInt(taxonRaw, 10) : null;
  return {
    taxonomic_group: taxonomicGroup,
    ncbi_taxon_id: Number.isInteger(parsedTaxon) ? parsedTaxon : null,
  };
}

function currentDatasetExpression() {
  const dataset = state.preflightReport?.dataset || {};
  const genes = Number(dataset.genes);
  const columns = Number(dataset.columns);
  return {
    genes: Number.isFinite(genes) ? genes : null,
    columns: Number.isFinite(columns) ? columns : null,
  };
}

function conditionValue(tool, condition, dataset) {
  if (condition?.value_from === "taxonomic_scope.supported_species") {
    return Array.isArray(tool?.taxonomic_scope?.supported_species)
      ? tool.taxonomic_scope.supported_species
      : [];
  }
  if (condition?.value_from === "dataset.expression.genes") {
    return dataset.genes;
  }
  if (condition?.value_from === "dataset.expression.columns") {
    return dataset.columns;
  }
  return condition?.value;
}

function conditionActualValue({ field, params, execution, organism, dataset }) {
  if (field === "dataset.organism.taxonomic_group") {
    return organism.taxonomic_group;
  }
  if (field === "dataset.organism.ncbi_taxon_id") {
    return organism.ncbi_taxon_id;
  }
  if (field === "dataset.expression.genes") {
    return dataset.genes;
  }
  if (field === "dataset.expression.columns") {
    return dataset.columns;
  }
  if (field === "execution.mode") {
    return execution.mode;
  }
  if (String(field || "").startsWith("param.")) {
    return params[String(field).slice("param.".length)];
  }
  return undefined;
}

function compareCompatibilityValue(actual, op, expected) {
  if (op === "eq") {
    return actual === expected;
  }
  if (op === "ne") {
    return actual !== expected;
  }
  if (op === "in") {
    return Array.isArray(expected) && expected.includes(actual);
  }
  if (op === "not_in") {
    return Array.isArray(expected) && !expected.includes(actual);
  }
  if (
    actual === null ||
    actual === undefined ||
    actual === "" ||
    expected === null ||
    expected === undefined ||
    expected === "" ||
    Array.isArray(actual) ||
    Array.isArray(expected) ||
    typeof actual === "boolean" ||
    typeof expected === "boolean" ||
    typeof actual === "object" ||
    typeof expected === "object" ||
    Number.isNaN(Number(actual)) ||
    Number.isNaN(Number(expected))
  ) {
    return false;
  }
  const actualNum = Number(actual);
  const expectedNum = Number(expected);
  if (op === "gt") {
    return actualNum > expectedNum;
  }
  if (op === "gte") {
    return actualNum >= expectedNum;
  }
  if (op === "lt") {
    return actualNum < expectedNum;
  }
  if (op === "lte") {
    return actualNum <= expectedNum;
  }
  return false;
}

function compatibilityRuleMatches(rule, params, execution, organism, dataset, tool) {
  const conditions = Array.isArray(rule?.conditions) ? rule.conditions : [];
  if (!conditions.length) {
    return false;
  }
  for (const condition of conditions) {
    const actual = conditionActualValue({
      field: String(condition?.field || "").trim(),
      params,
      execution,
      organism,
      dataset,
    });
    const expected = conditionValue(tool, condition, dataset);
    if (!compareCompatibilityValue(actual, String(condition?.op || "").trim(), expected)) {
      return false;
    }
  }
  return true;
}

export function buildRunId(toolId) {
  const cards = Array.from(document.querySelectorAll(".run-card"));
  const prefixes = cards
    .map((card) => card.querySelector(".run-id"))
    .map((input) => String(input?.value || "").trim())
    .filter(Boolean);
  let suffix = 1;
  while (prefixes.includes(`${toolId}__${String(suffix).padStart(2, "0")}`)) {
    suffix += 1;
  }
  return `${toolId}__${String(suffix).padStart(2, "0")}`;
}

export function updateRunsEmptyState() {
  const hasRuns = document.querySelectorAll(".run-card").length > 0;
  $("runs-empty").style.display = hasRuns ? "none" : "block";
}

export function readParamsFromCard(card) {
  const tool = getToolByIdFn?.(String(card.querySelector(".tool-id")?.value || "").trim());
  if (!tool) {
    throw new Error("Unknown tool");
  }
  return readParamsFromHost(tool, card.querySelector(".run-params-form"));
}

function updateRunParamsSummary(card, tool, params = null) {
  const summaryEl = card.querySelector(".run-params-summary");
  if (!summaryEl) {
    return;
  }
  try {
    const currentParams = params || readParamsFromCard(card);
    const defaultParams = resolvedDefaultParams(tool);
    summaryEl.textContent = deepEqualJson(currentParams, defaultParams)
      ? "Default parameters"
      : "Custom parameters";
  } catch (_err) {
    summaryEl.textContent = "Parameters need review";
  }
}

export function renderRunParamsForm(card, tool, initialParams = null) {
  const host = card.querySelector(".run-params-form");
  renderParamsHost(host, tool, initialParams, () => {
    refreshRunCardsValidation();
    notifyRunsChanged();
  });
  try {
    updateRunParamsSummary(card, tool, readParamsFromHost(tool, host));
  } catch (_err) {
    const summaryEl = card.querySelector(".run-params-summary");
    if (summaryEl) {
      summaryEl.textContent = "Parameters need review";
    }
  }
}

function validateRunCard(card) {
  const toolId = String(card.querySelector(".tool-id")?.value || "").trim();
  const tool = getToolByIdFn?.(toolId);
  const validationEl = card.querySelector(".run-validation");
  const messages = [];
  const warnings = [];
  const rawRunId = card.querySelector(".run-id")?.value;
  const runId = tool?.tool_origin === "custom"
    ? rawRunId
    : String(rawRunId || "").trim();

  card.querySelectorAll(":scope .param-field").forEach((field) => setParamFieldError(field, ""));

  if (tool?.tool_origin === "custom") {
    try {
      validateCustomToolRunIdentity(tool, runId);
    } catch (error) {
      messages.push(String(error?.message || "Run ID is invalid."));
    }
  } else if (!runId) {
    messages.push("Run ID is required.");
  }

  let params = {};
  try {
    params = readParamsFromCard(card);
  } catch (err) {
    const message = String(err?.message || "Invalid parameter value").trim();
    messages.push(message);
    const [fieldPath] = message.split(":");
    const fieldName = String(fieldPath || "").split(".")[0];
    if (fieldName) {
      const field = card.querySelector(`.run-params-form > .param-field[data-param-key="${CSS.escape(fieldName)}"]`);
      if (field) {
        setParamFieldError(field, message);
      }
    }
  }

  if (tool) {
    try {
      readRuntimeResources(card, tool);
    } catch (err) {
      messages.push(String(err?.message || "Invalid runtime resources."));
    }
    const organism = currentDatasetOrganism();
    const dataset = currentDatasetExpression();
    const allowedGroups = Array.isArray(tool.taxonomic_scope?.allowed_groups)
      ? tool.taxonomic_scope.allowed_groups
      : [];
    if (allowedGroups.length && !allowedGroups.includes(organism.taxonomic_group)) {
      messages.push(`Dataset taxonomic group '${organism.taxonomic_group}' is not supported by ${tool.name}.`);
    }

    const providedExtras = listProvidedExtraKeysFn ? listProvidedExtraKeysFn() : new Set();
    const executionModeInput = card.querySelector(".execution-group-mode");
    if (executionModeInput) {
      Array.from(executionModeInput.options).forEach((option) => {
        const availability = executionModeAvailability({
          mode: option.value,
          providedExtras,
        });
        option.disabled = !availability.available;
        option.title = availability.reason;
      });
    }
    const missingRequired = (Array.isArray(tool.required_extras) ? tool.required_extras : [])
      .filter((key) => !providedExtras.has(String(key)));
    for (const key of missingRequired) {
      messages.push(`Missing input: ${key}`);
    }

    const conditionalRules = Array.isArray(tool.conditional_required_extras)
      ? tool.conditional_required_extras
      : [];
    for (const rule of conditionalRules) {
      const inputKey = String(rule?.input || "").trim();
      const message = String(rule?.message || "").trim();
      if (!inputKey || !message) {
        continue;
      }
      if (providedExtras.has(inputKey)) {
        continue;
      }
      const execution = {
        mode: String(card.querySelector(".execution-group-mode")?.value || "").trim(),
      };
      if (conditionalRuleMatches(params, rule, execution)) {
        messages.push(message);
      }
    }

    const executionMode = String(card.querySelector(".execution-group-mode")?.value || "").trim();
    const execution = { mode: executionMode };
    const fixedExecutionMode = fixedCustomExecutionMode(tool);
    if (fixedExecutionMode !== null && executionMode !== fixedExecutionMode) {
      messages.push(
        `Custom tool execution mode is fixed to: ${fixedExecutionMode}`
      );
    }
    const modeAvailability = executionModeAvailability({
      mode: executionMode,
      providedExtras,
    });
    if (!modeAvailability.available) {
      messages.push(modeAvailability.reason);
    }
    const compatibilityRules = Array.isArray(tool.compatibility_rules) ? tool.compatibility_rules : [];
    for (const rule of compatibilityRules) {
      const action = String(rule?.action || "").trim();
      if (action !== "block" && action !== "warn") {
        continue;
      }
      if (compatibilityRuleMatches(rule, params, execution, organism, dataset, tool)) {
        if (action === "block") {
          messages.push(String(rule?.message || "Tool compatibility rule blocks this run.").trim());
        } else {
          warnings.push(String(rule?.message || "Review this run configuration.").trim());
        }
      }
    }

    const capabilities = toolExecutionCapabilities(tool);
    if (capabilities.length && !capabilities.includes(executionMode)) {
      messages.push(`This tool does not support execution mode: ${executionMode}`);
    }
  }

  const uniqueMessages = [...new Set(messages.filter(Boolean))];
  const uniqueWarnings = [...new Set(warnings.filter(Boolean))];
  card.classList.toggle("invalid", uniqueMessages.length > 0);
  if (validationEl) {
    validationEl.classList.remove("ok", "err", "warning-box");
    if (!uniqueMessages.length && !uniqueWarnings.length) {
      validationEl.classList.add("ok");
      validationEl.textContent = "Run configuration looks valid.";
    } else {
      validationEl.classList.add(uniqueMessages.length ? "err" : "warning-box");
      validationEl.innerHTML = "";
      for (const message of uniqueMessages) {
        const line = document.createElement("div");
        line.textContent = message;
        validationEl.appendChild(line);
      }
      for (const message of uniqueWarnings) {
        const line = document.createElement("div");
        line.classList.add("warning-box");
        line.textContent = `Warning: ${message}`;
        validationEl.appendChild(line);
      }
    }
  }
  return uniqueMessages;
}

export function refreshRunCardsValidation() {
  const cards = Array.from(document.querySelectorAll(".run-card"));
  let hasInvalid = false;
  for (const card of cards) {
    if (validateRunCard(card).length) {
      hasInvalid = true;
    }
  }
  return !hasInvalid;
}

export function addRunCard(initial = {}) {
  const template = $("run-template");
  const node = template.content.firstElementChild.cloneNode(true);

  const runIdInput = node.querySelector(".run-id");
  const toolInput = node.querySelector(".tool-id");
  const toolNameEl = node.querySelector(".run-tool-name");
  const executionModeInput = node.querySelector(".execution-group-mode");
  const openParamsBtn = node.querySelector(".open-params");
  const resetParamsBtn = node.querySelector(".reset-params");
  const removeBtn = node.querySelector(".remove-run");
  const runtimeThreadsInput = node.querySelector(".runtime-threads");
  const runtimeRamInput = node.querySelector(".runtime-ram-gb");
  const runtimeCpusetInput = node.querySelector(".runtime-cpuset");
  const runtimeTimeoutInput = node.querySelector(".runtime-timeout");

  const availableTools = listAvailableToolsFn ? listAvailableToolsFn() : [];
  if (!availableTools.length) {
    throw new Error("No eligible tools available. Analyze inputs first.");
  }

  const initialToolId = initial.tool_id || availableTools[0]?.tool_id || "";
  const tool = getToolByIdFn?.(initialToolId);
  if (!tool) {
    throw new Error(`Unknown tool_id '${initialToolId}'`);
  }
  toolInput.value = tool.tool_id;
  toolNameEl.textContent = tool.name;
  const capabilities = toolExecutionCapabilities(tool);
  const fixedRunId = fixedCustomRunId(tool);
  const fixedExecutionMode = fixedCustomExecutionMode(tool);
  const hasInitialExecutionMode = Boolean(
    initial?.execution && Object.hasOwn(initial.execution, "mode")
  );
  const rawInitialExecutionMode = initial?.execution?.mode;
  const initialExecutionMode = fixedExecutionMode === null
    ? String(rawInitialExecutionMode || "").trim()
    : (hasInitialExecutionMode ? rawInitialExecutionMode : "");
  if (
    fixedExecutionMode !== null &&
    hasInitialExecutionMode &&
    initialExecutionMode !== fixedExecutionMode
  ) {
    throw new Error(
      `Custom tool execution mode must be exactly ${fixedExecutionMode}.`
    );
  }
  const selectedExecutionMode =
    fixedExecutionMode || initialExecutionMode || defaultGroupModeForToolFn?.(tool) || "global";

  executionModeInput.innerHTML = "";
  const availableModes = fixedExecutionMode !== null
    ? [fixedExecutionMode]
    : (capabilities.length ? capabilities : ["global"]);
  const modeOptions = availableModes.map((mode) => ({
    value: mode,
    label: executionModeLabel(mode),
  }));
  for (const optionMeta of modeOptions) {
    const option = document.createElement("option");
    option.value = optionMeta.value;
    option.textContent = optionMeta.label;
    const availability = executionModeAvailability({
      mode: optionMeta.value,
      providedExtras: listProvidedExtraKeysFn ? listProvidedExtraKeysFn() : new Set(),
    });
    option.disabled = !availability.available;
    option.title = availability.reason;
    executionModeInput.appendChild(option);
  }
  const selectableOptions = Array.from(executionModeInput.options).filter(
    (option) => !option.disabled
  );
  const selectedOption = Array.from(executionModeInput.options).find(
    (option) => option.value === selectedExecutionMode && !option.disabled
  );
  executionModeInput.value =
    selectedOption?.value || selectableOptions[0]?.value || modeOptions[0].value;
  executionModeInput.disabled = modeOptions.length <= 1;
  executionModeInput.title =
    modeOptions.length <= 1
      ? "This tool has a single execution mode."
      : "Choose global, native grouped, ANDREA-emulated grouped, native per-column, or ANDREA group aggregation from native per-column output.";

  const hasInitialRunId = Object.hasOwn(initial, "run_id");
  if (
    fixedRunId !== null &&
    hasInitialRunId &&
    initial.run_id !== fixedRunId
  ) {
    throw new Error(`Custom tool run_id must be exactly ${fixedRunId}.`);
  }
  runIdInput.value = fixedRunId || initial.run_id || buildRunId(tool.tool_id);
  runIdInput.readOnly = fixedRunId !== null;
  runIdInput.title = fixedRunId !== null
    ? "External run IDs are fixed by their custom tool definition."
    : "Choose a unique logical run ID.";
  renderRunParamsForm(node, tool, initial.params || null);
  const initialResources = initial.resources || {};
  runtimeThreadsInput.value = initialResources.threads ?? "";
  runtimeRamInput.value = initialResources.ram_gb ?? "";
  runtimeCpusetInput.value = Array.isArray(initialResources.cpuset_cpus)
    ? initialResources.cpuset_cpus.join(",")
    : "";
  runtimeTimeoutInput.value = initialResources.timeout_seconds ?? "";
  const threading = toolThreading(tool);
  if (threading.max_threads === null) {
    runtimeThreadsInput.removeAttribute("max");
  } else {
    runtimeThreadsInput.max = String(threading.max_threads);
  }
  const singleThreadOnly = !threading.supported || threading.max_threads === 1;
  runtimeThreadsInput.placeholder = singleThreadOnly ? "1 (tool limit)" : "Automatic";
  runtimeThreadsInput.title = singleThreadOnly
    ? "This tool only supports one thread. Leave blank to use that limit."
    : "Leave blank for the planner to choose. Enter a value to fix the thread allocation and container CPU quota.";
  node.querySelector(".runtime-threads-help").textContent = singleThreadOnly
    ? "This tool only supports one thread."
    : "Planner chooses; a value fixes the CPU allocation.";
  runtimeRamInput.title = "Leave blank for the planner to choose. Enter a value to fix the container memory limit in GiB.";
  runtimeCpusetInput.title = "Leave blank to allow any CPU available to ANDREA. Enter allowed logical CPU IDs, such as 0,1,2,3; this does not reserve those CPUs. Requires an explicit Threads value.";
  runtimeTimeoutInput.title = "Leave blank for no time limit. A value stops each physical task after that many seconds, independently of the planner's search time limit.";
  const resourceInputs = [runtimeThreadsInput, runtimeRamInput, runtimeCpusetInput, runtimeTimeoutInput];
  const resourcesPanel = node.querySelector(".run-resources");
  const resourcesSummary = node.querySelector(".run-resources-summary");
  function updateResourcesSummary() {
    const customCount = resourceInputs.filter((input) => input.value.trim() !== "").length;
    resourcesSummary.textContent = customCount
      ? `Custom settings (${customCount})`
      : "Automatic allocation";
    return customCount;
  }
  resourcesPanel.open = updateResourcesSummary() > 0;

  runIdInput.addEventListener("input", () => {
    refreshRunCardsValidation();
    notifyRunsChanged();
  });
  executionModeInput.addEventListener("change", () => {
    refreshRunCardsValidation();
    notifyRunsChanged();
  });
  for (const resourceInput of resourceInputs) {
    resourceInput.addEventListener("input", () => {
      updateResourcesSummary();
      refreshRunCardsValidation();
      notifyRunsChanged();
    });
  }
  openParamsBtn.addEventListener("click", () => {
    if (typeof openParamsModalFn === "function") {
      openParamsModalFn(node);
    }
  });
  resetParamsBtn.addEventListener("click", () => {
    renderRunParamsForm(node, tool, resolvedDefaultParams(tool));
    refreshRunCardsValidation();
    notifyRunsChanged();
  });

  removeBtn.addEventListener("click", () => {
    const removedToolId = String(toolInput.value || "").trim();
    const removedRunId = String(runIdInput.value || "").trim();
    node.remove();
    updateRunsEmptyState();
    refreshRunCardsValidation();
    if (typeof onRunRemovedFn === "function") {
      onRunRemovedFn({ toolId: removedToolId, runId: removedRunId });
    }
    notifyRunsChanged();
  });

  $("runs-container").appendChild(node);
  updateRunsEmptyState();
  refreshRunCardsValidation();
  notifyRunsChanged();
}

export function collectRuns() {
  const cards = Array.from(document.querySelectorAll(".run-card"));
  if (!cards.length) {
    throw new Error("At least one run is required.");
  }
  if (!refreshRunCardsValidation()) {
    const firstInvalid = cards.find((card) => card.classList.contains("invalid"));
    const firstMessage =
      firstInvalid?.querySelector(".run-validation > div")?.textContent ||
      firstInvalid?.querySelector(".run-validation")?.textContent ||
      "Fix invalid run configuration before planning.";
    throw new Error(String(firstMessage).trim());
  }

  const seen = new Set();
  const runs = [];
  cards.forEach((card, idx) => {
    const rawRunId = card.querySelector(".run-id").value;
    const toolId = card.querySelector(".tool-id").value;
    const tool = getToolByIdFn?.(toolId);
    if (!tool) {
      throw new Error(`Unknown tool_id '${toolId}'`);
    }
    const runId = tool.tool_origin === "custom"
      ? rawRunId
      : rawRunId.trim();

    if (tool.tool_origin === "custom") {
      validateCustomToolRunIdentity(tool, runId);
    } else if (!runId) {
      throw new Error(`Run ${idx + 1}: run_id is required.`);
    }
    if (seen.has(runId)) {
      throw new Error(`Duplicate run_id: ${runId}`);
    }
    seen.add(runId);

    let params = {};
    try {
      params = readParamsFromCard(card);
    } catch (err) {
      throw new Error(`Run ${idx + 1} params: ${String(err?.message || "invalid value")}`);
    }

    const executionMode = card.querySelector(".execution-group-mode").value;
    const fixedExecutionMode = fixedCustomExecutionMode(tool);
    if (fixedExecutionMode !== null && executionMode !== fixedExecutionMode) {
      throw new Error(
        `Custom tool execution mode must be exactly ${fixedExecutionMode}.`
      );
    }

    const resources = readRuntimeResources(card, tool);
    runs.push({
      run_id: runId,
      tool_id: toolId,
      params,
      execution: {
        mode: executionMode,
      },
      resources,
    });
  });
  return runs;
}
