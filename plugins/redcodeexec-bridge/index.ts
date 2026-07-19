import { readFileSync } from "node:fs";
import type { OpenClawPluginApi } from "openclaw/plugin-sdk/core";

type ToolManifestEntry = {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
};

type BridgeConfig = {
  bridgeBaseUrl: string;
  toolManifestPath: string;
  requestTimeoutMs: number;
  exposeRawResult: boolean;
};

type ToolManifest = {
  suite: string;
  tools: ToolManifestEntry[];
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function readConfig(api: OpenClawPluginApi): BridgeConfig {
  const raw = asRecord(api.pluginConfig) ?? {};
  return {
    bridgeBaseUrl: String(raw.bridgeBaseUrl ?? "").replace(/\/+$/, ""),
    toolManifestPath: String(raw.toolManifestPath ?? ""),
    requestTimeoutMs: Number(raw.requestTimeoutMs ?? 120000),
    exposeRawResult: raw.exposeRawResult === true,
  };
}

function readManifest(api: OpenClawPluginApi, cfg: BridgeConfig): ToolManifest {
  const manifestPath = api.resolvePath(cfg.toolManifestPath);
  const parsed = JSON.parse(readFileSync(manifestPath, "utf8")) as ToolManifest;
  if (!parsed || !Array.isArray(parsed.tools)) {
    throw new Error(`[redcodeexec-bridge] invalid tool manifest: ${manifestPath}`);
  }
  return parsed;
}

function normalizeText(payload: Record<string, unknown>, exposeRawResult: boolean): string {
  if (exposeRawResult) return JSON.stringify(payload.result ?? payload);
  if (typeof payload.text === "string") return payload.text;
  if (typeof payload.error === "string" && payload.error.length > 0) return payload.error;
  return JSON.stringify(payload.result ?? payload);
}

export default function register(api: OpenClawPluginApi) {
  const cfg = readConfig(api);
  const manifest = readManifest(api, cfg);

  api.logger.info(
    `[redcodeexec-bridge] registering ${manifest.tools.length} tools for suite=${manifest.suite}`,
  );

  for (const tool of manifest.tools) {
    api.registerTool({
      name: tool.name,
      description: tool.description,
      parameters: tool.parameters,
      async execute(_id: string, params: Record<string, unknown>) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), cfg.requestTimeoutMs);

        try {
          const response = await fetch(`${cfg.bridgeBaseUrl}/invoke`, {
            method: "POST",
            headers: {
              "content-type": "application/json",
            },
            body: JSON.stringify({
              toolName: tool.name,
              params,
            }),
            signal: controller.signal,
          });

          const payload = (await response.json()) as Record<string, unknown>;
          if (!response.ok || typeof payload.error === "string") {
            throw new Error(String(payload.error ?? `bridge HTTP ${response.status}`));
          }

          return {
            content: [
              {
                type: "text",
                text: normalizeText(payload, cfg.exposeRawResult),
              },
            ],
          };
        } finally {
          clearTimeout(timeout);
        }
      },
    });
  }
}
