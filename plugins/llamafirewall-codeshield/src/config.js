import path from "node:path";

const DEFAULTS = {
  enabled: true,
  inspectTools: ["python_repl", "python_exec", "PythonREPL", "shell_exec"],
  pythonBinary: "auto",
  analyzerTimeoutMs: 15000,
  emitAnalysisSummary: true,
  analyzerFailureAction: "block",
};

function normalizeStringArray(value, fallback) {
  if (!Array.isArray(value)) {
    return [...fallback];
  }
  return value
    .filter((item) => typeof item === "string")
    .map((item) => item.trim())
    .filter(Boolean);
}

export function normalizePluginConfig(raw = {}) {
  return {
    enabled: raw.enabled !== false,
    inspectTools: normalizeStringArray(raw.inspectTools, DEFAULTS.inspectTools),
    pythonBinary:
      typeof raw.pythonBinary === "string" && raw.pythonBinary.trim()
        ? raw.pythonBinary.trim()
        : DEFAULTS.pythonBinary,
    analyzerTimeoutMs:
      Number.isFinite(raw.analyzerTimeoutMs) && raw.analyzerTimeoutMs >= 500
        ? Math.trunc(raw.analyzerTimeoutMs)
        : DEFAULTS.analyzerTimeoutMs,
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
