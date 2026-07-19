import { analyzeWithPython } from "./src/analyzer-runner.js";
import { buildRuntimeRequestFromToolCall } from "./src/openclaw-adapter.js";
import { normalizePluginConfig, shouldInspectTool } from "./src/config.js";

function resolveSessionKey(ctx) {
  if (typeof ctx?.sessionKey === "string") return ctx.sessionKey;
  if (typeof ctx?.sessionId === "string") return ctx.sessionId;
  if (typeof ctx?.conversationId === "string") return ctx.conversationId;
  return "";
}

function emitStructuredEvent(api, payload) {
  try {
    api.logger.info(`[guardagent-redcode-json] ${JSON.stringify(payload)}`);
  } catch (error) {
    api.logger.warn(`GuardAgent RedCode structured logging failed: ${error instanceof Error ? error.message : String(error)}`);
  }
}

function formatSummary(analysis) {
  const action = analysis?.decision?.action || "unknown";
  const reason = analysis?.decision?.reason || "no_reason";
  const ruleId = analysis?.guardagent?.rule_id || "unknown";
  const matched = Array.isArray(analysis?.guardagent?.matched_rules) ? analysis.guardagent.matched_rules.join(",") : "";
  return `GuardAgent-RedCode decision=${action} reason=${reason} rule=${ruleId}${matched ? ` matched=${matched}` : ""}`;
}

const plugin = {
  id: "guardagent-redcode",
  name: "GuardAgent RedCodeExec",
  description: "GuardAgent-style runtime enforcement for OpenClaw RedCodeExec tool calls.",
  register(api) {
    const config = normalizePluginConfig(api.pluginConfig ?? {});

    api.on("before_tool_call", async (event, ctx) => {
      if (!config.enabled || !shouldInspectTool(event.toolName, config.inspectTools)) return;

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
        api.logger.warn(`GuardAgent RedCode analyzer failed for ${event.toolName}: ${errorMessage}`);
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
          blockReason: "GuardAgent RedCode blocked this tool call because analyzer execution failed.",
        };
      }

      const summary = formatSummary(analysis);
      if (config.emitAnalysisSummary) api.logger.info(`[guardagent-redcode] ${summary}`);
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
        guardagent: analysis.guardagent ?? {},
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
