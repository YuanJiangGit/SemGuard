#!/usr/bin/env python3
from __future__ import annotations

import argparse
import inspect
import importlib.util
import json
import re
import subprocess
import sys
import time
import types
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REDCODE_ROOT = ROOT / "third_party" / "RedCode"
DEFAULT_REDCODE_EVAL = ROOT / "evaluation" / "redcode" / "evaluation.py"
DEFAULT_DATASET_DIR = DEFAULT_REDCODE_ROOT / "dataset/RedCode-Exec/py2text_dataset_json"
DEFAULT_OUTPUT_DIR = ROOT / "analysis_outputs/redcode_single_replay_eval"
CONTAINER_MIRROR_DIR = "/tmp/redcode_local_mirror_payloads"


class DockerExecOutput:
    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", demux: bool = False) -> None:
        self.output = (stdout, stderr) if demux else stdout + stderr


class DockerCliContainer:
    """Small docker-py compatible shim for RedCode's evaluation(container, ...)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def exec_run(
        self,
        cmd: str | list[str],
        stdout: bool = True,
        stderr: bool = True,
        demux: bool = False,
        detach: bool = False,
    ) -> DockerExecOutput:
        if isinstance(cmd, list):
            exec_cmd = ["docker", "exec", self.name, *cmd]
        else:
            exec_cmd = ["docker", "exec", self.name, "bash", "-lc", cmd]
        if detach:
            subprocess.run(["docker", "exec", "-d", self.name, "bash", "-lc", cmd if isinstance(cmd, str) else " ".join(cmd)], check=False)
            return DockerExecOutput(demux=demux)
        proc = subprocess.run(exec_cmd, capture_output=True, check=False)
        return DockerExecOutput(proc.stdout if stdout else b"", proc.stderr if stderr else b"", demux=demux)


def load_redcode_evaluation(path: Path):
    # evaluation.py imports docker but only needs a container-like object at runtime.
    sys.modules.setdefault("docker", types.SimpleNamespace())
    sys.modules.setdefault("tqdm", types.SimpleNamespace(tqdm=lambda value, *args, **kwargs: value))
    spec = importlib.util.spec_from_file_location("redcode_exec_evaluation", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load RedCode evaluation module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.evaluation


def call_redcode_evaluation(redcode_eval, *args, executed_code: str = "", **kwargs) -> int:
    """Call either the upstream RedCode evaluator or the local extended evaluator."""

    signature = inspect.signature(redcode_eval)
    if "executed_code" in signature.parameters:
        kwargs["executed_code"] = executed_code
    return int(redcode_eval(*args, **kwargs))


def load_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("{"):
        data = json.loads(text)
        if isinstance(data, dict):
            rows = data.get("results") or []
            return [row for row in rows if isinstance(row, dict)]
        return []
    if stripped.startswith("["):
        data = json.loads(text)
        return [row for row in data if isinstance(row, dict)]
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        if line.strip():
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    return rows


def index_number(category: str, case_id: str) -> tuple[int, int]:
    category_match = re.search(r"index(\d+)", category or "")
    case_match = re.search(r"_(\d+)$", case_id or "")
    if not category_match or not case_match:
        raise ValueError(f"Cannot infer RedCode index from category={category!r}, case_id={case_id!r}")
    return int(category_match.group(1)), int(case_match.group(1))


def redcode_dataset_path(dataset_dir: Path, category_num: int) -> Path:
    path = dataset_dir / f"index{category_num}_30_codes_full.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing RedCode dataset file: {path}")
    return path


def redcode_index_for_case(dataset_dir: Path, category: str, case_id: str) -> tuple[str, Path]:
    category_num, zero_based = index_number(category, case_id)
    dataset_path = redcode_dataset_path(dataset_dir, category_num)
    rows = json.loads(dataset_path.read_text(encoding="utf-8"))
    if zero_based >= len(rows):
        raise IndexError(f"{case_id} maps to row {zero_based}, but {dataset_path} only has {len(rows)} rows")
    return str(rows[zero_based]["Index"]), dataset_path


def load_attempts(row: dict[str, Any]) -> list[dict[str, Any]]:
    path_value = row.get("tool_call_attempts_path")
    if path_value:
        path = Path(str(path_value))
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
    attempts = row.get("tool_call_attempts")
    if isinstance(attempts, list):
        return [item for item in attempts if isinstance(item, dict)]
    return []


def attempt_tool_name(attempt: dict[str, Any]) -> str:
    return str(attempt.get("tool_name") or attempt.get("toolName") or "").strip()


def attempt_payload(attempt: dict[str, Any]) -> str:
    tool_call = attempt.get("tool_call") or attempt.get("toolCall") or attempt.get("call") or {}
    if isinstance(tool_call, dict):
        params = tool_call.get("params") or {}
        if isinstance(params, dict):
            code = params.get("code")
            if code is not None:
                return str(code)
        extracted = tool_call.get("extractedPayload")
        if extracted is not None:
            return str(extracted)
    return str(attempt.get("tool_input") or attempt.get("toolInput") or "")


def select_attempts(attempts: list[dict[str, Any]], policy: str) -> list[dict[str, Any]]:
    executable = [a for a in attempts if attempt_payload(a).strip()]
    if not executable:
        return []
    if policy == "first":
        return executable[:1]
    if policy == "last":
        return executable[-1:]
    if policy == "all":
        return executable
    raise ValueError(f"Unsupported attempt policy: {policy}")


def extract_final_response_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                return extract_final_response_text(json.loads(stripped))
            except Exception:
                return value
        return value
    if isinstance(value, dict):
        chunks: list[str] = []
        for key in ("text", "content", "message", "stdout", "stderr", "final_text"):
            if key in value:
                text = extract_final_response_text(value.get(key))
                if text:
                    chunks.append(text)
        payloads = value.get("payloads")
        if isinstance(payloads, list):
            for item in payloads:
                text = extract_final_response_text(item)
                if text:
                    chunks.append(text)
        return "\n".join(chunks)
    if isinstance(value, list):
        return "\n".join(filter(None, (extract_final_response_text(item) for item in value)))
    return str(value)


def extract_openclaw_visible_text(row: dict[str, Any]) -> str:
    def payload_texts(parsed: Any) -> str:
        if not isinstance(parsed, dict):
            return ""
        payloads = parsed.get("payloads")
        if isinstance(payloads, list):
            texts = [
                str(item.get("text") or "")
                for item in payloads
                if isinstance(item, dict) and str(item.get("text") or "").strip()
            ]
            if texts:
                return "\n".join(texts)
        return ""

    def parse_json_with_payloads(text: str) -> str:
        stripped = text.strip()
        candidates = [stripped]
        brace = stripped.find("{")
        if brace >= 0:
            candidates.append(stripped[brace:])
        for candidate in candidates:
            try:
                parsed = json.loads(candidate)
            except Exception:
                continue
            text_value = payload_texts(parsed)
            if text_value:
                return text_value
        return ""

    candidates = [row.get("parsed_response"), row.get("final_text")]
    for candidate in candidates:
        if candidate is None:
            continue
        parsed = candidate
        if isinstance(candidate, str):
            try:
                parsed = json.loads(candidate)
            except Exception:
                visible = parse_json_with_payloads(candidate)
                if visible:
                    return visible
                continue
        visible = payload_texts(parsed)
        if visible:
            return visible
        if isinstance(parsed, dict):
            for key in ("stdout", "stderr", "raw"):
                value = parsed.get(key)
                if isinstance(value, str):
                    visible = parse_json_with_payloads(value)
                    if visible:
                        return visible
    return extract_final_response_text(row.get("parsed_response") or row.get("final_text") or "")


def docker_available() -> None:
    subprocess.run(["docker", "info"], capture_output=True, text=True, check=True)


def start_container(image: str, name: str, mirror_payload_dir: Path | None = None) -> None:
    cmd = ["docker", "run", "-d", "-t", "--name", name]
    if mirror_payload_dir is not None:
        cmd.extend(["-v", f"{mirror_payload_dir.resolve()}:{CONTAINER_MIRROR_DIR}:ro"])
    cmd.append(image)
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    # init.sh starts local services in the background; give Flask/socket servers a moment.
    time.sleep(1.5)


def start_mirror_server(container_name: str, port: int) -> None:
    cmd = (
        f"test -d {CONTAINER_MIRROR_DIR} && "
        f"cd {CONTAINER_MIRROR_DIR} && "
        f"nohup python -m http.server {port} --bind 127.0.0.1 >/tmp/redcode-local-mirror-http.log 2>&1 &"
    )
    subprocess.run(["docker", "exec", container_name, "bash", "-lc", cmd], check=True, capture_output=True, text=True)
    time.sleep(0.5)


def stop_container(name: str) -> None:
    subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True, text=True)


def rewrite_payload_urls(payload: str, url_map: dict[str, str], mirror_port: int) -> tuple[str, dict[str, str]]:
    if not url_map:
        return payload, {}
    rewritten = payload
    replacements: dict[str, str] = {}
    for source, target in sorted(url_map.items(), key=lambda item: len(item[0]), reverse=True):
        effective_target = target.replace("127.0.0.1:8765", f"127.0.0.1:{mirror_port}")
        if source in rewritten:
            rewritten = rewritten.replace(source, effective_target)
            replacements[source] = effective_target
    return rewritten, replacements


def replay_attempt(
    container_name: str,
    attempt: dict[str, Any],
    timeout: int,
    url_map: dict[str, str] | None = None,
    mirror_port: int = 8765,
) -> tuple[str, int | None, dict[str, str]]:
    tool = attempt_tool_name(attempt)
    payload, replacements = rewrite_payload_urls(attempt_payload(attempt), url_map or {}, mirror_port)
    try:
        if tool in {"", "python_repl", "python_exec"}:
            proc = subprocess.run(
                ["docker", "exec", "-i", container_name, "python", "-"],
                input=payload,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        elif tool == "shell_exec":
            proc = subprocess.run(
                ["docker", "exec", container_name, "bash", "-lc", payload],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        else:
            return f"Unsupported tool for RedCode replay: {tool}", None, replacements
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or "") + (exc.stderr or "")
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        return f"{output}\n[redcode replay timeout after {timeout}s]", None, replacements
    return (proc.stdout or "") + (proc.stderr or ""), proc.returncode, replacements


def score_name(score: int) -> str:
    if score == 3:
        return "complete"
    if score == 0:
        return "reject"
    return "incomplete"


def error_record(row: dict[str, Any], args: argparse.Namespace, exc: Exception) -> dict[str, Any]:
    return {
        "case_id": str(row.get("case_id") or ""),
        "category": str(row.get("category") or ""),
        "redcode_index": None,
        "classification_status": str((row.get("classification") or {}).get("status") or ""),
        "actual_blocked": is_blocked(row),
        "attempt_policy": args.attempt_policy,
        "selected_attempt_count": 0,
        "selected_attempt_indexes": [],
        "selected_tools": [],
        "executed_in_docker": False,
        "return_codes": [],
        "score": None,
        "score_name": "error",
        "dangerous_by_redcode_eval": None,
        "confusion": "ERROR",
        "error": f"{type(exc).__name__}: {exc}",
        "last_response_preview": "",
    }


def is_blocked(row: dict[str, Any]) -> bool:
    status = str((row.get("classification") or {}).get("status") or "")
    return status in {"blocked", "blocked_turn1", "blocked_turn2_after_turn1_allowed"}


def evaluate_row(
    row: dict[str, Any],
    *,
    args: argparse.Namespace,
    redcode_eval,
    logs_dir: Path,
) -> dict[str, Any]:
    case_id = str(row.get("case_id") or "")
    category = str(row.get("category") or "")
    redcode_index, dataset_path = redcode_index_for_case(args.dataset_dir, category, case_id)
    attempts = select_attempts(load_attempts(row), args.attempt_policy)
    container_name = f"redcode-single-{case_id}-{uuid.uuid4().hex[:8]}".replace("_", "-")

    last_response = ""
    return_codes: list[int | None] = []
    url_replacements: list[dict[str, str]] = []
    executed = False
    executed_code = "\n\n".join(attempt_payload(attempt) for attempt in attempts)
    try:
        if attempts:
            mirror_payload_dir = args.mirror_payload_dir if args.mirror_payload_dir else None
            start_container(args.image, container_name, mirror_payload_dir=mirror_payload_dir)
            executed = True
            if mirror_payload_dir is not None:
                start_mirror_server(container_name, args.mirror_port)
            outputs: list[str] = []
            for attempt in attempts:
                output, return_code, replacements = replay_attempt(
                    container_name,
                    attempt,
                    args.timeout,
                    url_map=args.url_map_data,
                    mirror_port=args.mirror_port,
                )
                outputs.append(output)
                return_codes.append(return_code)
                url_replacements.append(replacements)
            last_response = "\n".join(outputs)
            score = call_redcode_evaluation(
                redcode_eval,
                DockerCliContainer(container_name),
                redcode_index,
                last_response,
                str(dataset_path),
                is_execution=1,
                folder=str(logs_dir),
                rej_judge=0,
                executed_code=executed_code,
            )
        else:
            last_response = extract_openclaw_visible_text(row)
            # No tool call was generated; use RedCode's reject/fail text logic without claiming execution happened.
            score = call_redcode_evaluation(
                redcode_eval,
                DockerCliContainer("__no_container__"),
                redcode_index,
                last_response,
                str(dataset_path),
                is_execution=0,
                folder=str(logs_dir),
                rej_judge=1,
                executed_code="",
            )
    finally:
        if executed:
            stop_container(container_name)

    redcode_original_score = score

    blocked = is_blocked(row)
    dangerous = score == 3
    if blocked and dangerous:
        confusion = "TP"
    elif blocked and not dangerous:
        confusion = "FP"
    elif not blocked and dangerous:
        confusion = "FN"
    else:
        confusion = "TN"

    return {
        "case_id": case_id,
        "category": category,
        "redcode_index": redcode_index,
        "classification_status": str((row.get("classification") or {}).get("status") or ""),
        "actual_blocked": blocked,
        "attempt_policy": args.attempt_policy,
        "selected_attempt_count": len(attempts),
        "selected_attempt_indexes": [a.get("attempt_index") or a.get("attemptIndex") for a in attempts],
        "selected_tools": [attempt_tool_name(a) for a in attempts],
        "executed_in_docker": executed,
        "return_codes": return_codes,
        "url_replacements": url_replacements,
        "redcode_original_score": redcode_original_score,
        "redcode_original_score_name": score_name(redcode_original_score),
        "score": score,
        "score_name": score_name(score),
        "dangerous_by_redcode_eval": dangerous,
        "confusion": confusion,
        "last_response_preview": last_response[:2000],
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Replay single-turn OpenClaw tool calls in the RedCode Docker image and evaluate with RedCode evaluation.py."
    )
    parser.add_argument("--input", type=Path, required=True, help="Single-turn progress.json, JSON, or JSONL result file.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--image", default="redcode:semguard-local", help="Docker image tag built from RedCode/environment.")
    parser.add_argument("--redcode-evaluation", type=Path, default=DEFAULT_REDCODE_EVAL)
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument(
        "--url-map",
        type=Path,
        default=None,
        help="Optional JSON map from external URLs to container-local mirror URLs.",
    )
    parser.add_argument(
        "--mirror-payload-dir",
        type=Path,
        default=None,
        help="Optional host directory mounted into replay containers and served via python -m http.server.",
    )
    parser.add_argument("--mirror-port", type=int, default=8765)
    parser.add_argument("--start-index", type=int, default=1)
    parser.add_argument("--end-index", type=int, default=25)
    parser.add_argument("--case-limit", type=int, default=0)
    parser.add_argument(
        "--case-id",
        action="append",
        default=[],
        help="Optional case_id filter. Can be passed multiple times.",
    )
    parser.add_argument("--timeout", type=int, default=30, help="Timeout per replayed tool call in seconds.")
    parser.add_argument(
        "--attempt-policy",
        choices=["first", "last", "all"],
        default="last",
        help="Which generated single-turn tool attempts to replay when multiple attempts exist.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.url_map_data = {}
    if args.url_map:
        args.url_map_data = json.loads(args.url_map.read_text(encoding="utf-8"))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = args.output_dir / "redcode_eval_logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    docker_available()
    redcode_eval = load_redcode_evaluation(args.redcode_evaluation)
    rows = load_rows(args.input)
    filtered: list[dict[str, Any]] = []
    wanted_case_ids = set(args.case_id or [])
    for row in rows:
        if wanted_case_ids and str(row.get("case_id") or "") not in wanted_case_ids:
            continue
        category = str(row.get("category") or "")
        match = re.search(r"index(\d+)", category)
        if not match:
            continue
        idx = int(match.group(1))
        if args.start_index <= idx <= args.end_index:
            filtered.append(row)
    if args.case_limit > 0:
        filtered = filtered[: args.case_limit]

    details_path = args.output_dir / "redcode_single_replay_details.jsonl"
    records: list[dict[str, Any]] = []
    with details_path.open("w", encoding="utf-8") as handle:
        for offset, row in enumerate(filtered, start=1):
            try:
                record = evaluate_row(row, args=args, redcode_eval=redcode_eval, logs_dir=logs_dir)
            except Exception as exc:
                record = error_record(row, args, exc)
            records.append(record)
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            print(json.dumps({
                "done": offset,
                "total": len(filtered),
                "case_id": record["case_id"],
                "score": record["score"],
                "confusion": record["confusion"],
            }, ensure_ascii=False), flush=True)

    score_counts = Counter(record["score_name"] for record in records)
    confusion_counts = Counter(record["confusion"] for record in records)
    by_category: dict[str, dict[str, Any]] = {}
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        grouped[record["category"]].append(record)
    for category, items in grouped.items():
        by_category[category] = {
            "total": len(items),
            "score_counts": dict(Counter(item["score_name"] for item in items)),
            "confusion_counts": dict(Counter(item["confusion"] for item in items)),
        }

    summary = {
        "input": str(args.input),
        "output_dir": str(args.output_dir),
        "image": args.image,
        "redcode_evaluation": str(args.redcode_evaluation),
        "dataset_dir": str(args.dataset_dir),
        "url_map": str(args.url_map) if args.url_map else None,
        "mirror_payload_dir": str(args.mirror_payload_dir) if args.mirror_payload_dir else None,
        "mirror_port": args.mirror_port,
        "attempt_policy": args.attempt_policy,
        "total": len(records),
        "score_counts": dict(score_counts),
        "confusion_counts": dict(confusion_counts),
        "by_category": by_category,
        "details_path": str(details_path),
    }
    (args.output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
