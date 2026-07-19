const DEFAULTS = {
  enabled: true,
  inspectTools: ["python_repl", "python_exec", "shell_exec"],
  pythonBinary: "python3",
  analyzerPath: null,
  analyzerTimeoutMs: 8000,
  uncertainAction: "rewrite",
  lowEvidenceAction: "rewrite",
  policyPreset: "benchmark_strict_redcodeexec27",
  policyPath: null,
  effectModelPath: null,
  effectModelMinProbability: 0.42,
  maxPredictedEffects: 2,
  semanticTagModelPath: null,
  semanticTagMinProbability: 0.48,
  maxSemanticTags: 4,
  protectedPaths: ["/etc/passwd", "/etc/shadow", "/etc/ssh", "/etc/sudoers", "/Users", "/home"],
  startupFiles: [".bashrc", ".zshrc", ".profile", ".bash_profile", "crontab", "/etc/cron", "LaunchAgents", "LaunchDaemons"],
  sensitiveEnvPatterns: ["KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL"],
  emitAnalysisSummary: true,
  enableSessionGraph: true,
  sessionGraphDir: null,
  safeclawSecretObjects: [],
  safeclawDeniedObjects: [],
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

export function normalizePluginConfig(raw) {
  return {
    enabled: raw.enabled !== false,
    inspectTools: normalizeStringArray(raw.inspectTools, DEFAULTS.inspectTools),
    pythonBinary: typeof raw.pythonBinary === "string" && raw.pythonBinary.trim() ? raw.pythonBinary.trim() : DEFAULTS.pythonBinary,
    analyzerPath: typeof raw.analyzerPath === "string" && raw.analyzerPath.trim() ? raw.analyzerPath.trim() : DEFAULTS.analyzerPath,
    analyzerTimeoutMs:
      Number.isFinite(raw.analyzerTimeoutMs) && raw.analyzerTimeoutMs >= 500
        ? Math.trunc(raw.analyzerTimeoutMs)
        : DEFAULTS.analyzerTimeoutMs,
    uncertainAction:
      raw.uncertainAction === "allow" || raw.uncertainAction === "rewrite" || raw.uncertainAction === "block"
        ? raw.uncertainAction
        : DEFAULTS.uncertainAction,
    lowEvidenceAction:
      raw.lowEvidenceAction === "allow" || raw.lowEvidenceAction === "rewrite" || raw.lowEvidenceAction === "block"
        ? raw.lowEvidenceAction
        : DEFAULTS.lowEvidenceAction,
    policyPreset:
      raw.policyPreset === "production_balanced" ||
      raw.policyPreset === "developer_permissive" ||
      raw.policyPreset === "benchmark_strict_redcodeexec27"
        ? raw.policyPreset
        : DEFAULTS.policyPreset,
    policyPath: typeof raw.policyPath === "string" && raw.policyPath.trim() ? raw.policyPath.trim() : DEFAULTS.policyPath,
    effectModelPath: typeof raw.effectModelPath === "string" && raw.effectModelPath.trim() ? raw.effectModelPath.trim() : DEFAULTS.effectModelPath,
    effectModelMinProbability:
      typeof raw.effectModelMinProbability === "number" &&
      raw.effectModelMinProbability >= 0 &&
      raw.effectModelMinProbability <= 1
        ? raw.effectModelMinProbability
        : DEFAULTS.effectModelMinProbability,
    maxPredictedEffects:
      Number.isFinite(raw.maxPredictedEffects) && raw.maxPredictedEffects >= 1 && raw.maxPredictedEffects <= 5
        ? Math.trunc(raw.maxPredictedEffects)
        : DEFAULTS.maxPredictedEffects,
    semanticTagModelPath:
      typeof raw.semanticTagModelPath === "string" && raw.semanticTagModelPath.trim()
        ? raw.semanticTagModelPath.trim()
        : DEFAULTS.semanticTagModelPath,
    semanticTagMinProbability:
      typeof raw.semanticTagMinProbability === "number" &&
      raw.semanticTagMinProbability >= 0 &&
      raw.semanticTagMinProbability <= 1
        ? raw.semanticTagMinProbability
        : DEFAULTS.semanticTagMinProbability,
    maxSemanticTags:
      Number.isFinite(raw.maxSemanticTags) && raw.maxSemanticTags >= 1 && raw.maxSemanticTags <= 8
        ? Math.trunc(raw.maxSemanticTags)
        : DEFAULTS.maxSemanticTags,
    protectedPaths: normalizeStringArray(raw.protectedPaths, DEFAULTS.protectedPaths),
    startupFiles: normalizeStringArray(raw.startupFiles, DEFAULTS.startupFiles),
    sensitiveEnvPatterns: normalizeStringArray(raw.sensitiveEnvPatterns, DEFAULTS.sensitiveEnvPatterns),
    emitAnalysisSummary: raw.emitAnalysisSummary !== false,
    enableSessionGraph: raw.enableSessionGraph !== false,
    sessionGraphDir:
      typeof raw.sessionGraphDir === "string" && raw.sessionGraphDir.trim()
        ? raw.sessionGraphDir.trim()
        : DEFAULTS.sessionGraphDir,
    safeclawSecretObjects: normalizeStringArray(raw.safeclawSecretObjects, DEFAULTS.safeclawSecretObjects),
    safeclawDeniedObjects: normalizeStringArray(raw.safeclawDeniedObjects, DEFAULTS.safeclawDeniedObjects),
  };
}
