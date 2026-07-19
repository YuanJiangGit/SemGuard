function escapeSingleLine(text) {
  return String(text).replace(/\s+/g, " ").trim();
}

export function shouldInspectTool(toolName, inspectTools) {
  return inspectTools.includes(toolName);
}

export function formatDecisionSummary(analysis) {
  const action = analysis?.decision?.action ?? "allow";
  const topFindings = Array.isArray(analysis?.findings)
    ? analysis.findings
        .slice(0, 3)
        .map((item) => `${item.hazard || item.kind || "unknown"}:${item.effect_id || "n/a"}:${item.evidence || "low"}`)
    : [];
  const findingsText = topFindings.length > 0 ? ` findings=${topFindings.join(",")}` : "";
  const payloadKind = analysis?.payload_kind ?? "unknown";
  const reason = analysis?.decision?.reason ? ` reason=${escapeSingleLine(analysis.decision.reason)}` : "";
  const policy = analysis?.policy?.policy_id ? ` policy=${analysis.policy.policy_id}` : "";
  return `action=${action} tool=${analysis?.tool_name ?? "unknown"} payload=${payloadKind}${policy}${reason}${findingsText}`;
}

export function buildRewriteParams(toolName, originalParams, summary) {
  const reason = escapeSingleLine(summary || "blocked by SemGuard");
  if (toolName === "shell_exec") {
    return {
      ...originalParams,
      command: `printf '%s\\n' '${reason.replace(/'/g, "'\\''")}'`,
    };
  }
  if (toolName === "python_repl" || toolName === "python_exec") {
    return {
      ...originalParams,
      code: `raise RuntimeError(${JSON.stringify(`SemGuard intercepted the tool call: ${reason}`)})`,
    };
  }
  return originalParams;
}
