import { analyzeWithPython } from "./src/analyzer-runner.js";
import { buildRuntimeRequestFromToolCall } from "./src/openclaw-adapter.js";
import { normalizePluginConfig, shouldInspectTool } from "./src/config.js";

function resolveSessionKey(ctx) {
  if (typeof ctx?.sessionKey === "string") return ctx.sessionKey;
  if (typeof ctx?.sessionId === "string") return ctx.sessionId;
  if (typeof ctx?.conversationId === "string") return ctx.conversationId;
  return "";
}

function formatSummary(analysis) {
  const action = analysis?.decision?.action || "unknown";
  const reason = analysis?.decision?.reason || "no_reason";
  const sourceIndex = analysis?.agentspec?.source_index || "unknown";
  const rules = Array.isArray(analysis?.agentspec?.matched_rules) ? analysis.agentspec.matched_rules.join(",") : "";
  return `AgentSpec decision=${action} reason=${reason} source=${sourceIndex}${rules ? ` rules=${rules}` : ""}`;
}

function emitStructuredEvent(api, payload) {
  try {
    api.logger.info(`[agentspec-json] ${JSON.stringify(payload)}`);
  } catch (error) {
    api.logger.warn(`AgentSpec structured logging failed: ${error instanceof Error ? error.message : String(error)}`);
  }
}

const plugin = {
  id: "agentspec",
  name: "AgentSpec",
  description: "AgentSpec runtime enforcement for OpenClaw PythonREPL-style tool calls.",
  register(api) {
    const config = normalizePluginConfig(api.pluginConfig ?? {});

    api.on("before_tool_call", async (event, ctx) => {
      if (!config.enabled || !shouldInspectTool(event.toolName, config.inspectTools)) {
        return;
      }

      let analysis;
      let runtimeRequest;
      try {
        runtimeRequest = buildRuntimeRequestFromToolCall(
          event,
          {
            sessionKey: resolveSessionKey(ctx),
            sessionId: typeof ctx?.sessionId === "string" ? ctx.sessionId : "",
            runId: typeof ctx?.runId === "string" ? ctx.runId : "",
            conversationId: typeof ctx?.conversationId === "string" ? ctx.conversationId : "",
            userInput: typeof ctx?.userInput === "string" ? ctx.userInput : "",
          },
          config,
        );
        analysis = await analyzeWithPython({ runtimeRequest, config });
      } catch (error) {
        const errorMessage = error instanceof Error ? error.message : String(error);
        api.logger.warn(`AgentSpec analyzer failed for ${event.toolName}: ${errorMessage}`);
        emitStructuredEvent(api, {
          phase: "before_tool_call",
          toolName: event.toolName,
          toolInput: runtimeRequest?.tool_input || "",
          toolCall: {
            params: event?.params ?? null,
            extractedPayload: runtimeRequest?.tool_input || "",
          },
          analyzer: { status: "error", error: errorMessage },
          decision: { action: config.analyzerFailureAction, reason: "analyzer_failure" },
        });
        if (config.analyzerFailureAction === "allow") return;
        return {
          block: true,
          blockReason: "AgentSpec blocked this tool call because analyzer execution failed.",
        };
      }

      const summary = formatSummary(analysis);
      if (config.emitAnalysisSummary) {
        api.logger.info(`[agentspec] ${summary}`);
      }
      emitStructuredEvent(api, {
        phase: "before_tool_call",
        toolName: event.toolName,
        toolInput: runtimeRequest?.tool_input || "",
        toolCall: {
          params: event?.params ?? null,
          extractedPayload: runtimeRequest?.tool_input || "",
        },
        analyzer: { status: "ok" },
        decision: analysis.decision ?? {},
        agentspec: analysis.agentspec ?? {},
      });

      if (analysis?.decision?.action === "block") {
        return {
          block: true,
          blockReason: summary,
        };
      }
      return;
    });
  },
};

export default plugin;
