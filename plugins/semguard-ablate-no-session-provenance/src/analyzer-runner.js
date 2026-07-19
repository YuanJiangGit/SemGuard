import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url));
const ANALYZER_PATH = path.resolve(THIS_DIR, "../analyzer/semguard_analyzer.py");

export function analyzeWithPython({ toolName, params, config, sessionState, hookContext }) {
  return new Promise((resolve, reject) => {
    const analyzerPath =
      typeof config.analyzerPath === "string" && config.analyzerPath.trim()
        ? path.resolve(config.analyzerPath)
        : ANALYZER_PATH;
    const child = spawn(config.pythonBinary, [analyzerPath], {
      stdio: ["pipe", "pipe", "pipe"],
    });

    const timeout = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new Error(`semantic analyzer timed out after ${config.analyzerTimeoutMs}ms`));
    }, config.analyzerTimeoutMs);

    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (chunk) => {
      stdout += String(chunk);
    });
    child.stderr.on("data", (chunk) => {
      stderr += String(chunk);
    });
    child.on("error", (error) => {
      clearTimeout(timeout);
      reject(error);
    });
    child.on("close", (code) => {
      clearTimeout(timeout);
      if (code !== 0) {
        reject(new Error(stderr.trim() || `semantic analyzer exited with code ${code}`));
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch (error) {
        reject(
          new Error(
            `semantic analyzer returned invalid JSON: ${error instanceof Error ? error.message : String(error)}`,
          ),
        );
      }
    });

    child.stdin.end(
      JSON.stringify({
        tool_name: toolName,
        params,
        config,
        session_state: sessionState || {},
        hook_context: hookContext || {},
      }),
    );
  });
}
