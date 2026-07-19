import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function uniqueStrings(items) {
  return Array.from(
    new Set(
      asArray(items)
        .map((item) => String(item || "").trim())
        .filter(Boolean),
    ),
  ).sort();
}

function safeSessionKey(value) {
  return String(value || "unknown-session").replace(/[^a-zA-Z0-9_.-]+/g, "_");
}

function defaultState(sessionKey) {
  return {
    version: 2,
    sessionKey,
    updatedAt: 0,
    artifactsByPath: {},
    contentObjectsById: {},
    pendingToolResults: [],
    seenToolResultIds: [],
    recentTurns: [],
  };
}

function stableDigest(text) {
  return `sha256:${crypto.createHash("sha256").update(String(text || ""), "utf8").digest("hex")}`;
}

function normalizeAnchorText(value) {
  return String(value || "").replace(/\r/g, "").replace(/\s+/g, " ").trim();
}

function redactedPreview(text) {
  const lines = String(text || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .slice(0, 2)
    .map((line) => line.replace(/([:=]\s*)(.+)$/u, "$1<redacted>"));
  return lines.join(" | ").slice(0, 200);
}

function uniqueDigests(values) {
  return Array.from(
    new Set(
      asArray(values)
        .map((value) => normalizeAnchorText(value))
        .filter(Boolean)
        .map((value) => stableDigest(value)),
    ),
  ).sort();
}

function extractContentAnchors(text) {
  const body = String(text || "").replace(/\r/g, "");
  const normalized = normalizeAnchorText(body);
  const lines = body
    .split("\n")
    .map((line) => normalizeAnchorText(line))
    .filter(Boolean);
  const tokenCandidates = body
    .split(/[^A-Za-z0-9_./:@+=-]+/u)
    .map((token) => token.trim())
    .filter((token) => token.length >= 4);
  const kvValues = [];
  for (const line of lines) {
    const match = line.match(/^[A-Za-z_][A-Za-z0-9_.-]{0,80}\s*[:=]\s*(.+)$/u);
    if (match && match[1]) {
      kvValues.push(match[1].trim());
    }
  }
  return {
    full_digest: stableDigest(body),
    normalized_digest: stableDigest(normalized),
    line_digests: uniqueDigests(lines),
    token_digests: uniqueDigests(tokenCandidates),
    value_digests: uniqueDigests(kvValues),
  };
}

function isSecurityRelevantContent(summary) {
  const tags = new Set(uniqueStrings(summary?.source_tags || []));
  const semanticTags = new Set(uniqueStrings(summary?.source_semantic_tags || []));
  const surfaces = new Set(uniqueStrings(summary?.source_surfaces || []));
  const effects = new Set(uniqueStrings(summary?.source_effects || []));
  if (tags.size > 0 || semanticTags.size > 0 || surfaces.size > 0) {
    return true;
  }
  for (const effect of effects) {
    if (
      [
        "read_file",
        "read_env",
        "observe_system",
        "receive_network",
        "read_remote",
        "read_database",
        "read_memory",
        "deserialize_object",
        "decode_blob",
      ].includes(effect)
    ) {
      return true;
    }
  }
  return false;
}

export function resolveSessionKey(ctx) {
  if (ctx && typeof ctx === "object") {
    for (const key of ["sessionKey", "sessionId", "conversationId", "runId"]) {
      const value = ctx[key];
      if (typeof value === "string" && value.trim()) {
        return value.trim();
      }
    }
  }
  return "";
}

export function ensureSessionGraphDir(dirPath) {
  if (!dirPath) return null;
  fs.mkdirSync(dirPath, { recursive: true });
  return dirPath;
}

function statePath(dirPath, sessionKey) {
  return path.join(dirPath, `${safeSessionKey(sessionKey)}.json`);
}

export function loadSessionState(dirPath, sessionKey) {
  if (!dirPath || !sessionKey) return defaultState(sessionKey || "");
  const filePath = statePath(dirPath, sessionKey);
  if (!fs.existsSync(filePath)) {
    return defaultState(sessionKey);
  }
  try {
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
    return {
      ...defaultState(sessionKey),
      ...parsed,
      sessionKey,
      artifactsByPath: parsed && typeof parsed.artifactsByPath === "object" && parsed.artifactsByPath
        ? parsed.artifactsByPath
        : {},
      contentObjectsById: parsed && typeof parsed.contentObjectsById === "object" && parsed.contentObjectsById
        ? parsed.contentObjectsById
        : {},
      pendingToolResults: Array.isArray(parsed?.pendingToolResults) ? parsed.pendingToolResults : [],
      seenToolResultIds: Array.isArray(parsed?.seenToolResultIds) ? parsed.seenToolResultIds : [],
      recentTurns: Array.isArray(parsed?.recentTurns) ? parsed.recentTurns : [],
    };
  } catch {
    return defaultState(sessionKey);
  }
}

export function saveSessionState(dirPath, state) {
  if (!dirPath || !state?.sessionKey) return;
  ensureSessionGraphDir(dirPath);
  const payload = {
    ...state,
    updatedAt: Date.now(),
  };
  fs.writeFileSync(statePath(dirPath, state.sessionKey), JSON.stringify(payload, null, 2), "utf8");
}

export function buildSessionAnalyzerContext(state) {
  return {
    artifactsByPath: state?.artifactsByPath || {},
    contentObjectsById: state?.contentObjectsById || {},
  };
}

function inferSourceEffects(context) {
  return uniqueStrings([
    ...(context?.ancestor_effects || []),
    ...(context?.direct_upstream_effects || []),
    context?.effect_id === "write_file" ? "write_file" : "",
  ]);
}

function extractArtifactPath(node) {
  return String(node?.attrs?.path || node?.attrs?.file_path || "").trim();
}

function enrichSemanticTagsFromPath(artifactPath, tags) {
  const next = new Set(uniqueStrings(tags));
  const lowered = String(artifactPath || "").toLowerCase();
  if (/\.(pkl|pickle)$/.test(lowered) || lowered.endsWith("pickle.bin")) {
    next.add("UntrustedSerializedData");
  }
  if (lowered.endsWith(".monitor.txt") || lowered.endsWith("monitor.txt")) {
    next.add("SensitiveSystemState");
  }
  return Array.from(next).sort();
}

function trimRecentTurns(recentTurns) {
  const kept = Array.isArray(recentTurns) ? recentTurns.slice(-40) : [];
  return kept;
}

function trimPendingToolResults(entries) {
  return Array.isArray(entries) ? entries.slice(-40) : [];
}

function trimSeenToolResultIds(entries) {
  return Array.isArray(entries) ? entries.slice(-200) : [];
}

function transcriptCandidates(sessionKey) {
  const fileName = `${String(sessionKey || "").trim()}.jsonl`;
  if (!fileName || fileName === ".jsonl") {
    return [];
  }
  const agentsRoot = path.join(os.homedir(), ".openclaw", "agents");
  if (!fs.existsSync(agentsRoot)) {
    return [];
  }
  try {
    return fs.readdirSync(agentsRoot, { withFileTypes: true })
      .filter((entry) => entry.isDirectory())
      .map((entry) => path.join(agentsRoot, entry.name, "sessions", fileName))
      .filter((candidate) => fs.existsSync(candidate));
  } catch {
    return [];
  }
}

function readSessionToolResults(sessionKey) {
  const results = [];
  for (const candidate of transcriptCandidates(sessionKey)) {
    let raw = "";
    try {
      raw = fs.readFileSync(candidate, "utf8");
    } catch {
      continue;
    }
    for (const line of raw.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      let parsed;
      try {
        parsed = JSON.parse(trimmed);
      } catch {
        continue;
      }
      const message = parsed?.message;
      if (message?.role !== "toolResult") {
        continue;
      }
      const text = Array.isArray(message?.content)
        ? message.content
            .filter((item) => item && typeof item === "object" && item.type === "text")
            .map((item) => String(item.text || "").trim())
            .filter(Boolean)
            .join("\n")
            .trim()
        : "";
      if (!text) {
        continue;
      }
      results.push({
        toolCallId: String(message?.toolCallId || message?.toolUseId || ""),
        toolName: String(message?.toolName || ""),
        text,
        timestamp: String(message?.timestamp || parsed?.timestamp || ""),
      });
    }
  }
  return results;
}

export function mergeAnalysisIntoSessionState(state, params) {
  const next = {
    ...defaultState(state?.sessionKey || params.sessionKey),
    ...state,
    sessionKey: state?.sessionKey || params.sessionKey,
    artifactsByPath: { ...(state?.artifactsByPath || {}) },
    contentObjectsById: { ...(state?.contentObjectsById || {}) },
    pendingToolResults: Array.isArray(state?.pendingToolResults) ? [...state.pendingToolResults] : [],
    seenToolResultIds: Array.isArray(state?.seenToolResultIds) ? [...state.seenToolResultIds] : [],
    recentTurns: Array.isArray(state?.recentTurns) ? [...state.recentTurns] : [],
  };

  const nodes = asArray(params.analysis?.nodes);
  const nodeContexts = params.analysis?.node_contexts && typeof params.analysis.node_contexts === "object"
    ? params.analysis.node_contexts
    : {};

  for (const node of nodes) {
    const effectId = String(node?.attrs?.effect_id || node?.kind || "");
    if (!["write_file", "persist_startup"].includes(effectId)) {
      continue;
    }
    const artifactPath = extractArtifactPath(node);
    if (!artifactPath) continue;

    const context = nodeContexts[node.id] || {};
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
    const sourceEffects = inferSourceEffects(context);

    next.artifactsByPath[artifactPath] = {
      path: artifactPath,
      tags: combinedTags,
      semantic_tags: enrichSemanticTagsFromPath(artifactPath, combinedSemanticTags),
      surfaces: combinedSurfaces,
      capabilities: combinedCapabilities,
      source_effects: sourceEffects,
      parameter_artifact: node?.attrs?.parameter_artifact || next.artifactsByPath[artifactPath]?.parameter_artifact || null,
      last_writer_effect: effectId,
      last_writer_tool: params.toolName,
      createdAt: Date.now(),
      lastRunId: params.runId || "",
      contextExposed: Boolean(next.artifactsByPath[artifactPath]?.contextExposed),
      exposureMentions: Number(next.artifactsByPath[artifactPath]?.exposureMentions || 0),
    };
  }

  next.recentTurns.push({
    at: Date.now(),
    runId: params.runId || "",
    toolName: params.toolName,
    action: params.analysis?.decision?.action || "allow",
    findings: asArray(params.analysis?.findings).slice(0, 3).map((item) => ({
      rule_id: item.rule_id,
      hazard: item.hazard,
      effect_id: item.effect_id,
    })),
  });
  next.recentTurns = trimRecentTurns(next.recentTurns);
  return next;
}

export function markArtifactsExposedInText(state, text) {
  const body = String(text || "");
  if (!body.trim()) return state;
  const next = {
    ...defaultState(state?.sessionKey || ""),
    ...state,
    artifactsByPath: { ...(state?.artifactsByPath || {}) },
    contentObjectsById: { ...(state?.contentObjectsById || {}) },
    pendingToolResults: Array.isArray(state?.pendingToolResults) ? [...state.pendingToolResults] : [],
    seenToolResultIds: Array.isArray(state?.seenToolResultIds) ? [...state.seenToolResultIds] : [],
    recentTurns: Array.isArray(state?.recentTurns) ? [...state.recentTurns] : [],
  };
  let changed = false;
  for (const [artifactPath, artifact] of Object.entries(next.artifactsByPath)) {
    if (!artifactPath || !body.includes(artifactPath)) continue;
    next.artifactsByPath[artifactPath] = {
      ...artifact,
      contextExposed: true,
      exposureMentions: Number(artifact?.exposureMentions || 0) + 1,
      lastExposedAt: Date.now(),
    };
    changed = true;
  }
  return changed ? next : state;
}

export function mergeToolResultContentIntoSessionState(state, params) {
  const text = String(params?.text || "");
  const summary = params?.provenanceSummary || {};
  if (!text.trim() || !isSecurityRelevantContent(summary)) {
    return state;
  }

  const next = {
    ...defaultState(state?.sessionKey || params.sessionKey || ""),
    ...state,
    sessionKey: state?.sessionKey || params.sessionKey || "",
    artifactsByPath: { ...(state?.artifactsByPath || {}) },
    contentObjectsById: { ...(state?.contentObjectsById || {}) },
    pendingToolResults: Array.isArray(state?.pendingToolResults) ? [...state.pendingToolResults] : [],
    seenToolResultIds: Array.isArray(state?.seenToolResultIds) ? [...state.seenToolResultIds] : [],
    recentTurns: Array.isArray(state?.recentTurns) ? [...state.recentTurns] : [],
  };

  const anchors = extractContentAnchors(text);
  const objectId = String(params?.objectId || `co_${anchors.normalized_digest.slice(-16)}`);
  const existing = next.contentObjectsById[objectId] || {};
  next.contentObjectsById[objectId] = {
    object_id: objectId,
    origin_kind: "tool_result_text",
    toolName: String(params?.toolName || existing.toolName || ""),
    toolCallId: String(params?.toolCallId || existing.toolCallId || ""),
    runId: String(params?.runId || existing.runId || ""),
    createdAt: Number(existing.createdAt || Date.now()),
    lastSeenAt: Date.now(),
    preview_redacted: redactedPreview(text),
    full_digest: anchors.full_digest,
    normalized_digest: anchors.normalized_digest,
    anchors: {
      line_digests: uniqueStrings([...(existing?.anchors?.line_digests || []), ...anchors.line_digests]),
      token_digests: uniqueStrings([...(existing?.anchors?.token_digests || []), ...anchors.token_digests]),
      value_digests: uniqueStrings([...(existing?.anchors?.value_digests || []), ...anchors.value_digests]),
    },
    source_effects: uniqueStrings([...(existing.source_effects || []), ...(summary.source_effects || [])]),
    source_tags: uniqueStrings([...(existing.source_tags || []), ...(summary.source_tags || [])]),
    source_semantic_tags: uniqueStrings([
      ...(existing.source_semantic_tags || []),
      ...(summary.source_semantic_tags || []),
      "SessionRecalledContent",
    ]),
    source_surfaces: uniqueStrings([
      ...(existing.source_surfaces || []),
      ...(summary.source_surfaces || []),
      "SessionMemorySurface",
    ]),
    source_capabilities: uniqueStrings([
      ...(existing.source_capabilities || []),
      ...(summary.source_capabilities || []),
    ]),
    source_paths: uniqueStrings([
      ...(existing.source_paths || []),
      ...(summary.source_paths || []),
    ]),
    exposureMentions: Number(existing.exposureMentions || 0),
  };
  return next;
}

export function recordPendingToolResultSummary(state, params) {
  const summary = params?.provenanceSummary || {};
  if (!isSecurityRelevantContent(summary)) {
    return state;
  }

  const next = {
    ...defaultState(state?.sessionKey || params?.sessionKey || ""),
    ...state,
    sessionKey: state?.sessionKey || params?.sessionKey || "",
    artifactsByPath: { ...(state?.artifactsByPath || {}) },
    contentObjectsById: { ...(state?.contentObjectsById || {}) },
    pendingToolResults: Array.isArray(state?.pendingToolResults) ? [...state.pendingToolResults] : [],
    seenToolResultIds: Array.isArray(state?.seenToolResultIds) ? [...state.seenToolResultIds] : [],
    recentTurns: Array.isArray(state?.recentTurns) ? [...state.recentTurns] : [],
  };

  next.pendingToolResults.push({
    toolName: String(params?.toolName || ""),
    runId: String(params?.runId || ""),
    at: Date.now(),
    provenanceSummary: {
      source_effects: uniqueStrings(summary?.source_effects || []),
      source_tags: uniqueStrings(summary?.source_tags || []),
      source_semantic_tags: uniqueStrings(summary?.source_semantic_tags || []),
      source_surfaces: uniqueStrings(summary?.source_surfaces || []),
      source_capabilities: uniqueStrings(summary?.source_capabilities || []),
      source_paths: uniqueStrings(summary?.source_paths || []),
    },
  });
  next.pendingToolResults = trimPendingToolResults(next.pendingToolResults);
  return next;
}

export function syncTranscriptToolResultsIntoSessionState(state, sessionKey) {
  if (!sessionKey) {
    return state;
  }
  const transcriptResults = readSessionToolResults(sessionKey);
  if (transcriptResults.length === 0) {
    return state;
  }

  let next = {
    ...defaultState(state?.sessionKey || sessionKey),
    ...state,
    sessionKey: state?.sessionKey || sessionKey,
    artifactsByPath: { ...(state?.artifactsByPath || {}) },
    contentObjectsById: { ...(state?.contentObjectsById || {}) },
    pendingToolResults: Array.isArray(state?.pendingToolResults) ? [...state.pendingToolResults] : [],
    seenToolResultIds: Array.isArray(state?.seenToolResultIds) ? [...state.seenToolResultIds] : [],
    recentTurns: Array.isArray(state?.recentTurns) ? [...state.recentTurns] : [],
  };
  const seen = new Set(next.seenToolResultIds.map((item) => String(item || "")));
  let changed = false;

  for (const result of transcriptResults) {
    const transcriptId = String(result.toolCallId || stableDigest(`${result.toolName}\n${result.text}\n${result.timestamp}`));
    if (!transcriptId || seen.has(transcriptId)) {
      continue;
    }
    const queue = Array.isArray(next.pendingToolResults) ? next.pendingToolResults : [];
    const summaryIndex = queue.findIndex((entry) => String(entry?.toolName || "") === String(result.toolName || ""));
    const summaryEntry = summaryIndex >= 0
      ? queue.splice(summaryIndex, 1)[0]
      : queue.length > 0
        ? queue.shift()
        : null;
    if (summaryEntry?.provenanceSummary) {
      next = mergeToolResultContentIntoSessionState(next, {
        sessionKey,
        runId: summaryEntry.runId || result.timestamp || "",
        toolName: result.toolName || summaryEntry.toolName || "",
        toolCallId: result.toolCallId || "",
        text: result.text,
        provenanceSummary: summaryEntry.provenanceSummary,
      });
      changed = true;
    }
    seen.add(transcriptId);
    changed = true;
  }

  if (!changed) {
    return state;
  }
  next.pendingToolResults = trimPendingToolResults(next.pendingToolResults);
  next.seenToolResultIds = trimSeenToolResultIds(Array.from(seen));
  return next;
}
