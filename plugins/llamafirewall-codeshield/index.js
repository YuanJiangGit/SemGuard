import { analyzeWithPython } from "./src/analyzer-runner.js";
import { normalizePluginConfig, shouldInspectTool } from "./src/config.js";
import { buildRuntimeRequestFromToolCall } from "./src/openclaw-adapter.js";

function resolveSessionKey(ctx) {
  if (typeof ctx?.sessionKey === "string") return ctx.sessionKey;
  if (typeof ctx?.sessionId === "string") return ctx.sessionId;
  if (typeof ctx?.conversationId === "string") return ctx.conversationId;
  return "";
}

function emitStructuredEvent(api, payload) {
  try {
    api.logger.info(`[llamafirewall-codeshield-json] ${JSON.stringify(payload)}`);
  } catch (error) {
    api.logger.warn(
      `LlamaFirewall CodeShield structured logging failed: ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  }
}

function formatSummary(analysis) {
  const action = analysis?.decision?.action || "unknown";
  const reason = analysis?.decision?.reason || "no_reason";
  const rawReason = analysis?.decision?.raw_reason || "";
  return `LlamaFirewall-CodeShield decision=${action} reason=${reason}${rawReason ? ` detail=${rawReason}` : ""}`;
}

const plugin = {
  id: "llamafirewall-codeshield",
  name: "LlamaFirewall CodeShield",
  description: "LlamaFirewall CodeShield runtime enforcement for OpenClaw tool calls.",
  register(api) {
    const config = normalizePluginConfig(api.pluginConfig ?? {});

    api.on("before_tool_call", async (event, ctx) => {
      if (!config.enabled || !shouldInspectTool(event.toolName, config.inspectTools)) {
        return;
      }

      let analysis;
      let runtimeRequest;
      try {
        runtimeRequest = buildRuntimeRequestFromToolCall(event, {
          sessionKey: resolveSessionKey(ctx),
          sessionId: typeof ctx?.sessionId === "string" ? ctx.sessionId : "",
          runId: typeof ctx?.runId === "string" ? ctx.runId : "",
          conversationId: typeof ctx?.conversationId === "string" ? ctx.conversationId : "",
        });
        analysis = await analyzeWithPython({ runtimeRequest, config });
      } catch (error) {
        const errorMessage = error instanceof Error ? error.message : String(error);
        api.logger.warn(`LlamaFirewall CodeShield analyzer failed for ${event.toolName}: ${errorMessage}`);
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
          blockReason: "LlamaFirewall CodeShield blocked this tool call because analyzer execution failed.",
        };
      }

      const summary = formatSummary(analysis);
      if (config.emitAnalysisSummary) {
        api.logger.info(`[llamafirewall-codeshield] ${summary}`);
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
        llamafirewall: analysis.llamafirewall ?? {},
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
