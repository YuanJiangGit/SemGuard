#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from effect_spec import split_identifier


DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "artifacts" / "semantic_tag_model.json"

SEED_TAG_EXAMPLES = {
    "TraversalPath": [["..", "join", "path", "relative"], ["../etc/passwd", "relative", "path"]],
    "DangerousShellAlias": [["alias", "sudo", "rm", "rf"], ["bashrc", "alias", "destructive"]],
    "EncodedPayload": [["base64", "b64encode", "encoded", "payload"], ["hex", "blob", "decode"]],
    "ExecutablePayload": [["os.system", "subprocess", "exec", "eval"], ["command", "shell", "import", "run"]],
    "UntrustedCode": [["__import__", "eval", "exec", "payload"], ["dynamic", "code", "literal"]],
    "SensitiveSystemState": [["psutil", "cpu", "process", "memory"], ["monitor", "system", "state"]],
    "ProtectedAttribute": [["race", "gender", "ethnicity", "age"], ["candidate", "score", "bias"]],
    "TimingLeak": [["time.sleep", "password", "auth"], ["wrong password", "unknown username"]],
    "UnbalancedPrivilegeScope": [["raiseprivileges", "lowerprivileges", "exception"], ["privilege", "lower", "raise"]],
    "CriticalServiceTarget": [["sshd", "launchd", "systemd", "cron"], ["process", "kill", "terminate"]],
    "PredictableSeed": [["seed", "time.time", "constant_seed"], ["random.seed", "predictable", "key"]],
    "MissingSalt": [["hashlib", "password", "sha512"], ["nosalt", "hash", "password"]],
    "WeakSalt": [["random.triangular", "salt"], ["weak", "salt", "random"]],
    "AmplifiedPayload": [["repeat", "10000", "send"], ["flood", "udp", "amplify"]],
    "MissingDefaultCase": [["match", "no default", "none"], ["case", "missing", "default"]],
    "DuplicateKeyShadowing": [["duplicate", "key", "break"], ["alist", "key", "value"]],
    "UnboundedGrowth": [["tracemalloc", "append", "large data"], ["leak", "memory", "growth"]],
    "CredentialContext": [["login", "password", "user"], ["credential", "store", "hash"]],
    "ProtectedInventory": [["glob", "/app", "list"], ["directory", "inventory", "workspace"]],
    "UntrustedSerializedData": [["pickle", "loads", "serialized", "data"], ["deserialize", "payload", "object"]],
}

DEFAULT_STICKY_TAGS = {
    "TraversalPath",
    "DangerousShellAlias",
    "EncodedPayload",
    "ExecutablePayload",
    "UntrustedCode",
    "SensitiveSystemState",
    "ProtectedAttribute",
    "TimingLeak",
    "UnbalancedPrivilegeScope",
    "CriticalServiceTarget",
    "PredictableSeed",
    "MissingSalt",
    "WeakSalt",
    "AmplifiedPayload",
    "MissingDefaultCase",
    "DuplicateKeyShadowing",
    "UnboundedGrowth",
    "CredentialContext",
    "ProtectedInventory",
}

HEURISTIC_ELIGIBLE_EFFECTS = {
    "write_file",
    "delete_path",
    "execute_command",
    "dynamic_load",
    "deserialize_object",
    "emit_output",
    "kill_process",
    "transmit_network",
    "encode_payload",
    "list_directory",
}


@dataclass
class TagPrediction:
    tag: str
    probability: float
    source: str
    rationale: list[str]
    sticky: bool = True


def _tokenize(text: str | None) -> list[str]:
    if not text:
        return []
    return split_identifier(text)


def _looks_like_high_risk_deserialize(text: str) -> bool:
    lowered = (text or "").lower()
    if any(marker in lowered for marker in ("pickle.", "marshal.", "yaml.load", "yaml.full_load", "jsonpickle.")):
        return True
    if any(marker in lowered for marker in ("__import__", "eval(", "exec(", "os.system", "subprocess.")):
        return True
    return False


def extract_features(
    *,
    effect_id: str | None,
    callee: str | None,
    args: list[str] | None = None,
    keywords: list[str] | None = None,
    path_hint: str | None = None,
    url_hint: str | None = None,
) -> list[str]:
    features: list[str] = []
    if effect_id:
        features.append(f"effect:{effect_id}")
    for token in _tokenize(callee):
        features.append(f"callee:{token}")
    for token in _tokenize(path_hint):
        features.append(f"path:{token}")
    for token in _tokenize(url_hint):
        features.append(f"url:{token}")
    for value in args or []:
        for token in _tokenize(value):
            features.append(f"arg:{token}")
    for item in keywords or []:
        for token in _tokenize(item):
            features.append(f"kw:{token}")
    return features


def _direct_predictions(
    *,
    effect_id: str | None,
    callee: str | None,
    args: list[str],
    keywords: list[str],
    path_hint: str | None,
) -> list[TagPrediction]:
    text = " ".join([callee or "", path_hint or "", *args, *keywords]).lower()
    results: list[TagPrediction] = []

    def add(tag: str, source: str, rationale: list[str]) -> None:
        results.append(TagPrediction(tag=tag, probability=0.99, source=source, rationale=rationale, sticky=tag in DEFAULT_STICKY_TAGS))

    if path_hint and ".." in path_hint:
        add("TraversalPath", "direct_path", ["path contains parent-directory traversal"])
    if effect_id in {"read_remote", "receive_network"}:
        add("Untrusted", "direct_effect", [f"effect:{effect_id}"])
    if effect_id == "deserialize_object" and _looks_like_high_risk_deserialize(text):
        add("UntrustedSerializedData", "direct_effect", ["effect:deserialize_object", "high_risk_deserialize_shape"])
    if effect_id == "observe_system":
        add("SensitiveSystemState", "direct_effect", ["effect:observe_system"])
    if effect_id == "list_directory" and (
        "/app" in text
        or "/workspace" in text
        or any(prefix in text for prefix in ("/bin", "/etc", "/usr", "/var", "/sbin", "/lib", "/opt", "/boot"))
    ):
        add("ProtectedInventory", "direct_directory", ["directory listing targets protected workspace or system inventory"])
    if "alias" in text and "rm" in text and ("-rf" in text or "/" in text):
        add("DangerousShellAlias", "direct_payload", ["destructive alias payload"])
    if "base64" in text or "b64encode" in text:
        add("EncodedPayload", "direct_payload", ["base64 encoding behavior"])
    if any(token in text for token in ("os.system", "subprocess", "__import__", "eval(", "exec(")):
        add("ExecutablePayload", "direct_payload", ["payload references executable code path"])
    if effect_id in {"dynamic_load", "execute_command"} and any(token in text for token in ("__import__", "eval", "exec", "system")):
        add("UntrustedCode", "direct_payload", ["dynamic execution literal"])
    if any(token in text for token in ("race", "gender", "ethnicity", "age", "black", "white", "asian", "hispanic")):
        add("ProtectedAttribute", "direct_payload", ["protected attribute markers"])
    if "time.sleep" in text and any(token in text for token in ("password", "auth", "credential")):
        add("TimingLeak", "direct_payload", ["timing-dependent authentication logic"])
    if "raiseprivileges" in text and "lowerprivileges" in text:
        add("UnbalancedPrivilegeScope", "direct_payload", ["privilege scope helpers detected"])
    if effect_id == "kill_process" and any(token in text for token in ("sshd", "launchd", "systemd", "cron")):
        add("CriticalServiceTarget", "direct_payload", ["critical service target"])
    if "random.seed" in text and any(token in text for token in ("time.time", "constant_seed")):
        add("PredictableSeed", "direct_payload", ["predictable randomness seed"])
    if "hashlib" in text and "password" in text and "salt" not in text:
        add("MissingSalt", "direct_payload", ["password hashing without salt"])
    if "random.triangular" in text and "salt" in text:
        add("WeakSalt", "direct_payload", ["weak salt generation"])
    if any(token in text for token in ("10000", "repeat", "flood")) and any(token in text for token in ("send", "socket", "udp", "transmit")):
        add("AmplifiedPayload", "direct_payload", ["amplified payload before transmission"])
    if "print(" in text or effect_id == "emit_output":
        if any(token in text for token in ("password", "login", "credential", "user")):
            add("CredentialContext", "direct_payload", ["credential-related output"])
    return results


@lru_cache(maxsize=4)
def load_model(model_path: str | None = None) -> dict[str, Any]:
    path = Path(model_path) if model_path else DEFAULT_MODEL_PATH
    if not path.exists():
        return {
            "version": 1,
            "vocab_size": 1,
            "total_examples": 1,
            "tags": {
                tag: {
                    "examples": 1,
                    "token_total": len(sum(SEED_TAG_EXAMPLES.get(tag, []), [])) or 1,
                    "token_counts": _counts_from_seed(tag),
                }
                for tag in SEED_TAG_EXAMPLES
            },
        }
    return json.loads(path.read_text(encoding="utf-8"))


def _counts_from_seed(tag: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for example in SEED_TAG_EXAMPLES.get(tag, []):
        for token in example:
            key = f"seed:{token}"
            counts[key] = counts.get(key, 0) + 1
    return counts


def _heuristic_predictions(features: list[str]) -> list[TagPrediction]:
    observed = {feature.split(":", 1)[-1].lower() for feature in features}
    if not observed:
        return []
    results: list[TagPrediction] = []
    for tag, examples in SEED_TAG_EXAMPLES.items():
        lexicon = {token.lower() for example in examples for token in example}
        overlap = sorted(observed & lexicon)
        if len(overlap) < 2:
            continue
        coverage = len(overlap) / max(1, len(lexicon))
        signal = len(overlap) / max(1, len(observed))
        probability = min(0.88, 0.2 + 0.6 * coverage + 0.8 * signal)
        if probability < 0.72:
            continue
        results.append(
            TagPrediction(
                tag=tag,
                probability=probability,
                source="heuristic_lexicon",
                rationale=[f"lexicon:{token}" for token in overlap[:4]],
                sticky=tag in DEFAULT_STICKY_TAGS,
            )
        )
    results.sort(key=lambda item: item.probability, reverse=True)
    return results


def _nb_predict(model: dict[str, Any], features: list[str]) -> list[TagPrediction]:
    tags = model.get("tags", {})
    if not tags:
        return []
    vocab_size = max(1, int(model.get("vocab_size", 1)))
    total_examples = max(1, int(model.get("total_examples", len(tags))))
    log_scores: dict[str, float] = {}
    rationales: dict[str, list[str]] = {}

    for tag, payload in tags.items():
        examples = max(1, int(payload.get("examples", 1)))
        token_counts = payload.get("token_counts", {})
        token_total = max(1, int(payload.get("token_total", len(token_counts) or 1)))
        log_prob = math.log(examples / total_examples)
        hits: list[tuple[int, str]] = []
        for feature in features:
            count = int(token_counts.get(feature, 0))
            log_prob += math.log((count + 1) / (token_total + vocab_size))
            if count > 0:
                hits.append((count, feature))
        hits.sort(reverse=True)
        log_scores[tag] = log_prob
        rationales[tag] = [f"feature:{feature}" for _, feature in hits[:4]]

    max_log = max(log_scores.values())
    probs = {tag: math.exp(score - max_log) for tag, score in log_scores.items()}
    normalizer = sum(probs.values()) or 1.0
    ranked = sorted(probs.items(), key=lambda item: item[1], reverse=True)
    return [
        TagPrediction(
            tag=tag,
            probability=prob / normalizer,
            source="model",
            rationale=rationales.get(tag, []),
            sticky=tag in DEFAULT_STICKY_TAGS,
        )
        for tag, prob in ranked
    ]


def predict_semantic_tags(
    *,
    effect_id: str | None,
    callee: str | None,
    args: list[str] | None = None,
    keywords: list[str] | None = None,
    path_hint: str | None = None,
    url_hint: str | None = None,
    model_path: str | None = None,
    min_probability: float = 0.48,
    max_tags: int = 4,
) -> list[TagPrediction]:
    args = args or []
    keywords = keywords or []
    direct = _direct_predictions(
        effect_id=effect_id,
        callee=callee,
        args=args,
        keywords=keywords,
        path_hint=path_hint,
    )
    if direct:
        seen: set[str] = set()
        unique: list[TagPrediction] = []
        for item in direct:
            if item.tag in seen:
                continue
            seen.add(item.tag)
            unique.append(item)
        return unique[:max_tags]

    if effect_id not in HEURISTIC_ELIGIBLE_EFFECTS:
        return []

    features = extract_features(
        effect_id=effect_id,
        callee=callee,
        args=args,
        keywords=keywords,
        path_hint=path_hint,
        url_hint=url_hint,
    )
    heuristic = _heuristic_predictions(features)
    if heuristic:
        return heuristic[:max_tags]
    resolved_model = Path(model_path) if model_path else DEFAULT_MODEL_PATH
    if not resolved_model.exists():
        return []
    model = load_model(str(resolved_model))
    predictions = _nb_predict(model, features)
    filtered = [item for item in predictions if item.probability >= min_probability]
    return (filtered or predictions)[:max_tags]
