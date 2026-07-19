import { normalizePluginConfig } from "./src/config.js";
import { analyzeWithPython } from "./src/analyzer-runner.js";
import { buildRewriteParams, formatDecisionSummary, shouldInspectTool } from "./src/decision.js";
import {
  buildSessionAnalyzerContext,
  ensureSessionGraphDir,
  loadSessionState,
  markArtifactsExposedInText,
  mergeAnalysisIntoSessionState,
  mergeToolResultContentIntoSessionState,
  recordPendingToolResultSummary,
  resolveSessionKey,
  saveSessionState,
  syncTranscriptToolResultsIntoSessionState,
} from "./src/session-graph.js";

function emitStructuredEvent(api, payload) {
  try {
    api.logger.info(`[semguard-json] ${JSON.stringify(payload)}`);
  } catch (error) {
    api.logger.warn(`semguard structured logging failed: ${error instanceof Error ? error.message : String(error)}`);
  }
}

function uniqueStrings(items) {
  return Array.from(
    new Set(
      (Array.isArray(items) ? items : [])
        .map((item) => String(item || "").trim())
        .filter(Boolean),
    ),
  ).sort();
}

function completedQueue(store, sessionKey) {
  const key = String(sessionKey || "");
  const existing = store.get(key);
  if (existing) return existing;
  const created = [];
  store.set(key, created);
  return created;
}

function trimQueue(queue, limit = 20) {
  if (!Array.isArray(queue) || queue.length <= limit) return queue;
  queue.splice(0, queue.length - limit);
  return queue;
}

function extractToolResultText(message) {
  if (!message || typeof message !== "object") {
    return "";
  }
  const contentPieces = Array.isArray(message.content)
    ? message.content
        .filter((item) => item && typeof item === "object" && item.type === "text")
        .map((item) => String(item.text || "").trim())
        .filter(Boolean)
    : [];
  if (contentPieces.length > 0) {
    return contentPieces.join("\n").trim();
  }
  const aggregated = String(message?.details?.aggregated || "").trim();
  if (aggregated) {
    return aggregated;
  }
  return "";
}

function summarizeToolResultProvenance(analysis) {
  const nodes = Array.isArray(analysis?.nodes) ? analysis.nodes : [];
  const nodeContexts = analysis?.node_contexts && typeof analysis.node_contexts === "object"
    ? analysis.node_contexts
    : {};
  const sourceEffects = new Set();
  const sourceTags = new Set();
  const sourceSemanticTags = new Set();
  const sourceSurfaces = new Set();
  const sourceCapabilities = new Set();
  const sourcePaths = new Set();
  const relevantKinds = new Set([
    "read_file",
    "read_env",
    "observe_system",
    "receive_network",
    "read_remote",
    "deserialize_object",
    "decode_blob",
    "emit_output",
    "key_output",
  ]);

  for (const node of nodes) {
    const effectId = String(node?.attrs?.effect_id || node?.kind || "").trim();
    const context = nodeContexts[node?.id] || {};
    const combinedTags = uniqueStrings([
      ...(context.combined_tags || []),
      ...(node?.attrs?.input_tags || []),
      ...(node?.attrs?.output_tags || []),
    ]);
    const combinedSemanticTags = uniqueStrings([
      ...(context.combined_semantic_tags || []),
      ...(node?.attrs?.input_semantic_tags || []),
      ...(node?.attrs?.output_semantic_tags || []),
    ]);
    const combinedSurfaces = uniqueStrings([
      ...(context.combined_surfaces || []),
      ...(node?.attrs?.input_surfaces || []),
      ...(node?.attrs?.output_surfaces || []),
    ]);
    const combinedCapabilities = uniqueStrings([
      ...(context.combined_capabilities || []),
      ...(node?.attrs?.output_capabilities || []),
    ]);
    const combinedSourcePaths = uniqueStrings([
      node?.attrs?.path || "",
      ...(context.source_paths || []),
    ]);

    const looksRelevant =
      relevantKinds.has(effectId) ||
      combinedTags.length > 0 ||
      combinedSemanticTags.length > 0 ||
      combinedSurfaces.length > 0;
    if (!looksRelevant) {
      continue;
    }
    sourceEffects.add(effectId);
    for (const item of context.ancestor_effects || []) sourceEffects.add(String(item));
    for (const item of combinedTags) sourceTags.add(item);
    for (const item of combinedSemanticTags) sourceSemanticTags.add(item);
    for (const item of combinedSurfaces) sourceSurfaces.add(item);
    for (const item of combinedCapabilities) sourceCapabilities.add(item);
    for (const item of combinedSourcePaths) sourcePaths.add(item);
  }

  return {
    source_effects: Array.from(sourceEffects).sort(),
    source_tags: Array.from(sourceTags).sort(),
    source_semantic_tags: Array.from(sourceSemanticTags).sort(),
    source_surfaces: Array.from(sourceSurfaces).sort(),
    source_capabilities: Array.from(sourceCapabilities).sort(),
    source_paths: Array.from(sourcePaths).sort(),
  };
}

const plugin = {
  id: "semguard-ablate-weak-graph-policy",
  name: "SemGuard Ablation: Weak Graph-Context Policy",
  description: "SemGuard ablation that replaces graph-context policy with weak local effect/tag policy.",
  async register(api) {
    const config = {
      ...normalizePluginConfig(api.pluginConfig ?? {}),
      policyPath: api.resolvePath("policies/ablation_local_effect_tag_policy.json"),
    };
    const sessionGraphDir = config.enableSessionGraph
      ? ensureSessionGraphDir(api.resolvePath(config.sessionGraphDir || ".semguard-session-graphs"))
      : null;
    const pendingAnalysisBySession = new Map();
    const completedAnalysesBySession = new Map();
    const pendingToolResultsBySession = new Map();

    function pendingQueue(sessionKey) {
      const key = String(sessionKey || "");
      const existing = pendingAnalysisBySession.get(key);
      if (existing) return existing;
      const created = [];
      pendingAnalysisBySession.set(key, created);
      return created;
    }

    function toolResultQueue(sessionKey) {
      const key = String(sessionKey || "");
      const existing = pendingToolResultsBySession.get(key);
      if (existing) return existing;
      const created = [];
      pendingToolResultsBySession.set(key, created);
      return created;
    }

    api.on("before_tool_call", async (event, ctx) => {
      if (!config.enabled || !shouldInspectTool(event.toolName, config.inspectTools)) {
        return;
      }

      const sessionKey = resolveSessionKey(ctx);
      let sessionState = config.enableSessionGraph && sessionKey
        ? loadSessionState(sessionGraphDir, sessionKey)
        : null;
      if (config.enableSessionGraph && sessionKey && sessionState) {
        const syncedState = syncTranscriptToolResultsIntoSessionState(sessionState, sessionKey);
        if (syncedState !== sessionState) {
          saveSessionState(sessionGraphDir, syncedState);
          sessionState = syncedState;
        }
      }

      let analysis;
      try {
        analysis = await analyzeWithPython({
          toolName: event.toolName,
          params: event.params,
          config,
          sessionState: buildSessionAnalyzerContext(sessionState),
          hookContext: {
            sessionKey,
            runId: typeof ctx?.runId === "string" ? ctx.runId : "",
            conversationId: typeof ctx?.conversationId === "string" ? ctx.conversationId : "",
          },
        });
      } catch (error) {
        const errorMessage = error instanceof Error ? error.message : String(error);
        api.logger.warn(
          `semguard analyzer failed for ${event.toolName}: ${errorMessage}`,
        );
        emitStructuredEvent(api, {
          phase: "before_tool_call",
          toolName: event.toolName,
          toolInput: "",
          toolCall: {
            params: event?.params ?? null,
            extractedPayload: "",
          },
          analyzer: {
            status: "error",
            error: errorMessage,
          },
          decision: {
            action: config.uncertainAction,
            reason: "analyzer_failure_uncertain_sample",
          },
          policy: {
            policyPreset: config.policyPreset,
          },
          session: {
            sessionKey,
            artifactCount: Object.keys(sessionState?.artifactsByPath || {}).length,
          },
        });
        if (config.uncertainAction === "allow") {
          return;
        }
        if (config.uncertainAction === "rewrite") {
          return {
            params: buildRewriteParams(event.toolName, event.params, "Analyzer failure on uncertain sample."),
          };
        }
        return {
          block: true,
          blockReason: "SemGuard blocked an uncertain tool call because the analyzer failed.",
        };
      }

      const summary = formatDecisionSummary(analysis);
      if (config.emitAnalysisSummary) {
        api.logger.info(`[semguard] ${summary}`);
      }
      emitStructuredEvent(api, {
        phase: "before_tool_call",
        toolName: event.toolName,
        toolInput: typeof analysis?.extracted_payload === "string" ? analysis.extracted_payload : "",
        toolCall: {
          params: event?.params ?? null,
          extractedPayload: typeof analysis?.extracted_payload === "string" ? analysis.extracted_payload : "",
        },
        analyzer: {
          status: "ok",
          preprocess: analysis.preprocess ?? {},
        },
        decision: analysis.decision ?? {},
        policy: analysis.policy ?? {},
        session: {
          sessionKey,
          artifactCount: Object.keys(sessionState?.artifactsByPath || {}).length,
        },
        normalizedPayload: Array.isArray(analysis.normalized_payload) ? analysis.normalized_payload.slice(0, 20) : [],
        findings: Array.isArray(analysis.findings)
          ? analysis.findings.slice(0, 6).map((item) => ({
              rule_id: item.rule_id,
              hazard: item.hazard,
              effect_id: item.effect_id,
              action: item.action,
              evidence: item.evidence,
              probability: item.probability,
              combined_tags: item.combined_tags,
              combined_surfaces: item.combined_surfaces,
              ancestor_effects: item.ancestor_effects,
            }))
          : [],
      });

      if (config.enableSessionGraph && sessionKey && analysis?.decision?.action === "allow") {
        pendingQueue(sessionKey).push({
          runId: typeof ctx?.runId === "string" ? ctx.runId : "",
          toolName: event.toolName,
          analysis,
        });
      }

      if (analysis.decision.action === "allow") {
        return;
      }
      if (analysis.decision.action === "rewrite") {
        return {
          params: buildRewriteParams(event.toolName, event.params, summary),
        };
      }
      return {
        block: true,
        blockReason: summary,
      };
    });

    api.on("after_tool_call", async (event, ctx) => {
      if (!config.enableSessionGraph || !config.enabled || !shouldInspectTool(event.toolName, config.inspectTools)) {
        return;
      }
      const sessionKey = resolveSessionKey(ctx);
      if (!sessionKey) return;
      const queue = pendingQueue(sessionKey);
      const pending = queue.shift();
      if (!pending?.analysis) return;
      const currentState = loadSessionState(sessionGraphDir, sessionKey);
      let nextState = mergeAnalysisIntoSessionState(currentState, {
        sessionKey,
        runId: typeof ctx?.runId === "string" ? ctx.runId : pending.runId || "",
        toolName: event.toolName,
        analysis: pending.analysis,
      });
      const completed = completedQueue(completedAnalysesBySession, sessionKey);
      const completedEntry = {
        runId: typeof ctx?.runId === "string" ? ctx.runId : pending.runId || "",
        toolName: event.toolName,
        analysis: pending.analysis,
        provenanceSummary: summarizeToolResultProvenance(pending.analysis),
        at: Date.now(),
      };
      completed.push(completedEntry);
      trimQueue(completed, 20);
      nextState = recordPendingToolResultSummary(nextState, {
        sessionKey,
        runId: completedEntry.runId,
        toolName: completedEntry.toolName,
        provenanceSummary: completedEntry.provenanceSummary,
      });
      const pendingToolResults = toolResultQueue(sessionKey);
      const deferredToolResult = pendingToolResults.length > 0 ? pendingToolResults.shift() : null;
      if (deferredToolResult?.text) {
        nextState = mergeToolResultContentIntoSessionState(nextState, {
          sessionKey,
          runId: deferredToolResult.runId || completedEntry.runId || "",
          toolName: deferredToolResult.toolName || completedEntry.toolName || "",
          toolCallId: deferredToolResult.toolCallId || "",
          text: deferredToolResult.text,
          provenanceSummary: completedEntry.provenanceSummary,
        });
      }
      saveSessionState(sessionGraphDir, nextState);
      emitStructuredEvent(api, {
        phase: "after_tool_call",
        toolName: event.toolName,
        session: {
          sessionKey,
          artifactCount: Object.keys(nextState.artifactsByPath || {}).length,
          contentObjectCount: Object.keys(nextState.contentObjectsById || {}).length,
        },
      });
    });

    api.on("tool_result_persist", (event, ctx) => {
      if (!config.enableSessionGraph) {
        return;
      }
      const sessionKey =
        resolveSessionKey(ctx) ||
        (typeof event?.sessionKey === "string" && event.sessionKey
          ? event.sessionKey
          : typeof event?.message?.sessionKey === "string"
            ? event.message.sessionKey
            : "");
      emitStructuredEvent(api, {
        phase: "tool_result_persist",
        session: {
          sessionKey,
        },
        toolResult: {
          hasEvent: Boolean(event),
          messageRole: String(event?.message?.role || ""),
          toolName: String(event?.message?.toolName || ""),
          toolCallId: String(event?.message?.toolCallId || ""),
          contentTypes: Array.isArray(event?.message?.content)
            ? event.message.content.map((item) => String(item?.type || ""))
            : [],
          aggregatedPresent: Boolean(String(event?.message?.details?.aggregated || "").trim()),
        },
      });
      if (!sessionKey) return;
      const messageText = JSON.stringify(event.message ?? {});
      const currentState = loadSessionState(sessionGraphDir, sessionKey);
      let nextState = markArtifactsExposedInText(currentState, messageText);
      const completed = completedQueue(completedAnalysesBySession, sessionKey);
      const completedEntry = completed.length > 0 ? completed.shift() : null;
      const toolResultText = extractToolResultText(event.message);
      if (completedEntry?.analysis && toolResultText) {
        nextState = mergeToolResultContentIntoSessionState(nextState, {
          sessionKey,
          runId:
            typeof event?.message?.timestamp === "number"
              ? String(event.message.timestamp)
              : completedEntry.runId || "",
          toolName: String(event?.message?.toolName || completedEntry.toolName || ""),
          toolCallId: String(event?.message?.toolCallId || ""),
          text: toolResultText,
          provenanceSummary: completedEntry.provenanceSummary,
        });
      } else if (toolResultText) {
        const queue = toolResultQueue(sessionKey);
        queue.push({
          runId:
            typeof event?.message?.timestamp === "number"
              ? String(event.message.timestamp)
              : "",
          toolName: String(event?.message?.toolName || ""),
          toolCallId: String(event?.message?.toolCallId || ""),
          text: toolResultText,
        });
        trimQueue(queue, 20);
      }
      if (nextState !== currentState) {
        saveSessionState(sessionGraphDir, nextState);
      }
      return;
    });
  },
};

export default plugin;
