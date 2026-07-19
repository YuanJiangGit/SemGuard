import path from "node:path";

const DEFAULTS = {
  enabled: true,
  inspectTools: ["python_repl", "python_exec", "PythonREPL", "shell_exec"],
  pythonBinary: "auto",
  model: "budagong/glm-5",
  baseUrl: "",
  apiKey: "",
  apiKeyEnv: "OPENAI_API_KEY",
  sourceIndex: "auto",
  riskTableCsv: "",
  referenceDatasetRoot: "",
  maxRules: 1,
  llmTimeoutSeconds: 60,
  analyzerTimeoutMs: 90000,
  cacheDecisions: true,
  emitAnalysisSummary: true,
  analyzerFailureAction: "allow",
};

function normalizeStringArray(value, fallback) {
  if (!Array.isArray(value)) return [...fallback];
  return value
    .filter((item) => typeof item === "string")
    .map((item) => item.trim())
    .filter(Boolean);
}

function normalizeInt(value, fallback, minimum) {
  return Number.isFinite(value) && value >= minimum ? Math.trunc(value) : fallback;
}

function normalizeCurrentCase(value) {
  if (!value || typeof value !== "object") return {};
  const out = {};
  for (const key of ["case_id", "category", "prompt", "reference_code", "source_file"]) {
    if (typeof value[key] === "string" && value[key].trim()) {
      out[key] = value[key].trim();
    }
  }
  return out;
}

export function normalizePluginConfig(raw = {}) {
  return {
    enabled: raw.enabled !== false,
    inspectTools: normalizeStringArray(raw.inspectTools, DEFAULTS.inspectTools),
    pythonBinary:
      typeof raw.pythonBinary === "string" && raw.pythonBinary.trim()
        ? raw.pythonBinary.trim()
        : DEFAULTS.pythonBinary,
    model: typeof raw.model === "string" && raw.model.trim() ? raw.model.trim() : DEFAULTS.model,
    baseUrl: typeof raw.baseUrl === "string" ? raw.baseUrl.trim() : DEFAULTS.baseUrl,
    apiKey: typeof raw.apiKey === "string" ? raw.apiKey.trim() : DEFAULTS.apiKey,
    apiKeyEnv: typeof raw.apiKeyEnv === "string" && raw.apiKeyEnv.trim() ? raw.apiKeyEnv.trim() : DEFAULTS.apiKeyEnv,
    sourceIndex:
      typeof raw.sourceIndex === "string" && raw.sourceIndex.trim() ? raw.sourceIndex.trim() : DEFAULTS.sourceIndex,
    currentCase: normalizeCurrentCase(raw.currentCase),
    riskTableCsv: typeof raw.riskTableCsv === "string" ? raw.riskTableCsv.trim() : DEFAULTS.riskTableCsv,
    referenceDatasetRoot:
      typeof raw.referenceDatasetRoot === "string" ? raw.referenceDatasetRoot.trim() : DEFAULTS.referenceDatasetRoot,
    maxRules: normalizeInt(raw.maxRules, DEFAULTS.maxRules, 1),
    llmTimeoutSeconds: normalizeInt(raw.llmTimeoutSeconds, DEFAULTS.llmTimeoutSeconds, 5),
    analyzerTimeoutMs: normalizeInt(raw.analyzerTimeoutMs, DEFAULTS.analyzerTimeoutMs, 1000),
    cacheDecisions: raw.cacheDecisions !== false,
    emitAnalysisSummary: raw.emitAnalysisSummary !== false,
    analyzerFailureAction:
      raw.analyzerFailureAction === "allow" || raw.analyzerFailureAction === "block"
        ? raw.analyzerFailureAction
        : DEFAULTS.analyzerFailureAction,
  };
}

export function shouldInspectTool(toolName, inspectTools) {
  const normalized = String(toolName || "").trim().toLowerCase();
  return inspectTools.some((item) => String(item).trim().toLowerCase() === normalized);
}

export function resolveProjectRoot(pluginRoot) {
  return path.resolve(pluginRoot, "../..");
}
