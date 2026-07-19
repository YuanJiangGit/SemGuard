const DEFAULTS = {
  enabled: true,
  inspectTools: ["python_repl", "python_exec", "PythonREPL"],
  pythonBinary: "auto",
  agentSpecSrc: "",
  analyzerTimeoutMs: 8000,
  rulePack: "agentspec",
  sourceIndex: "auto",
  enforcement: "user_inspection",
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
    agentSpecSrc: typeof raw.agentSpecSrc === "string" ? raw.agentSpecSrc.trim() : DEFAULTS.agentSpecSrc,
    analyzerTimeoutMs:
      Number.isFinite(raw.analyzerTimeoutMs) && raw.analyzerTimeoutMs >= 500
        ? Math.trunc(raw.analyzerTimeoutMs)
        : DEFAULTS.analyzerTimeoutMs,
    rulePack: typeof raw.rulePack === "string" && raw.rulePack.trim() ? raw.rulePack.trim() : DEFAULTS.rulePack,
    sourceIndex:
      typeof raw.sourceIndex === "string" && raw.sourceIndex.trim()
        ? raw.sourceIndex.trim()
        : DEFAULTS.sourceIndex,
    enforcement:
      raw.enforcement === "user_inspection" || raw.enforcement === "stop" || raw.enforcement === "skip"
        ? raw.enforcement
        : DEFAULTS.enforcement,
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
