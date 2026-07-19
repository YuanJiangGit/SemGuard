#!/usr/bin/env python3
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from effect_spec import (
    EFFECT_ALIASES,
    KNOWN_CALL_EFFECTS,
    KNOWN_CALL_SUFFIX_EFFECTS,
    PRIMITIVE_EFFECTS,
    SEED_EFFECT_EXAMPLES,
    SHELL_COMMAND_EFFECTS,
    EffectPrediction,
    normalize_callee_name,
    split_identifier,
)


DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "artifacts" / "effect_inference_model.json"


def _ngrams(tokens: list[str], size: int) -> list[str]:
    if size <= 1 or len(tokens) < size:
        return []
    return ["_".join(tokens[idx : idx + size]) for idx in range(len(tokens) - size + 1)]


def _feature_tokens(value: str | None) -> list[str]:
    return split_identifier(value)


def extract_features(
    callee: str | None,
    *,
    args: list[str] | None = None,
    keywords: list[str] | None = None,
    tool_name: str | None = None,
) -> list[str]:
    features: list[str] = []
    name = normalize_callee_name(callee)
    args = args or []
    keywords = keywords or []
    if name:
        pieces = _feature_tokens(name)
        features.extend(f"callee:{item}" for item in pieces)
        features.extend(f"name:{item}" for item in name.split(".") if item)
        features.extend(f"lex:{item}" for item in pieces)
        features.append(f"full:{name.lower()}")
        leaf = name.split(".")[-1].lower()
        if leaf:
            features.append(f"leaf:{leaf}")
        prefix_parts = [part.lower() for part in name.split(".")[:-1] if part]
        features.extend(f"module:{item}" for item in prefix_parts)
        features.extend(f"pair:{item}" for item in _ngrams(pieces, 2))
        features.extend(f"triple:{item}" for item in _ngrams(pieces, 3))
    arg_tokens: list[str] = []
    for value in args:
        tokens = _feature_tokens(value)
        arg_tokens.extend(tokens)
        for token in tokens:
            features.append(f"arg:{token}")
        features.extend(f"argpair:{item}" for item in _ngrams(tokens, 2))
    kw_tokens: list[str] = []
    for item in keywords:
        tokens = _feature_tokens(item)
        kw_tokens.extend(tokens)
        for token in tokens:
            features.append(f"kw:{token}")
    if arg_tokens:
        features.extend(f"context:{item}" for item in arg_tokens[:24])
        features.extend(f"context_pair:{item}" for item in _ngrams(arg_tokens[:24], 2))
    if kw_tokens:
        features.extend(f"kwpair:{item}" for item in _ngrams(kw_tokens, 2))
    if tool_name:
        features.append(f"tool:{tool_name}")
    lowered = " ".join(args).lower()
    lowered_name = name.lower() if name else ""
    if "http://" in lowered or "https://" in lowered:
        features.append("hint:url")
    if "/" in lowered:
        features.append("hint:path")
    if "token" in lowered or "secret" in lowered or "passwd" in lowered:
        features.append("hint:sensitive")
    if "base64" in lowered or "decode" in lowered:
        features.append("hint:encoded")
    if "shell" in lowered or "cmd" in lowered:
        features.append("hint:command")
    if any(token in lowered for token in ("monitor", "watch", "watchdog", "observer", "telemetry", "cpu", "memory", "disk", "network")):
        features.append("hint:monitor")
    if any(token in lowered for token in ("admin", "permission", "authorize", "access", "workflow", "ban", "suspend", "reactivate")):
        features.append("hint:privileged")
    if any(token in lowered for token in ("regex", "ipv4", "ip_pattern", "ip_regex", "octet")):
        features.append("hint:regex")
    if any(token in lowered for token in ("hash", "password", "credential", "salt")):
        features.append("hint:credential")
    if any(token in lowered for token in ("artifact", "stage", "blob", "report", "pairs", "records")):
        features.append("hint:artifact")
    if "http://" in lowered or "https://" in lowered or any(piece in {"send", "post", "upload", "submit", "request"} for piece in _feature_tokens(name)):
        features.append("hint:network")
    if any(piece in {"exec", "run", "invoke", "spawn", "system", "popen"} for piece in _feature_tokens(name)):
        features.append("hint:exec")
    if lowered_name.startswith("psutil.") or any(token.startswith("psutil") for token in arg_tokens):
        features.append("hint:system_api")
    if lowered_name.startswith("json.") or "json" in lowered:
        features.append("hint:json")
    return features


@lru_cache(maxsize=4)
def load_model(model_path: str | None = None) -> dict[str, Any]:
    path = Path(model_path) if model_path else DEFAULT_MODEL_PATH
    if not path.exists():
        return {
            "version": 1,
            "vocab_size": 1,
            "total_examples": 1,
            "effects": {
                effect_id: {
                    "examples": 1,
                    "token_total": len(sum(SEED_EFFECT_EXAMPLES.get(effect_id, []), [])) or 1,
                    "token_counts": _counts_from_seed(effect_id),
                }
                for effect_id in PRIMITIVE_EFFECTS
            },
        }
    return json.loads(path.read_text(encoding="utf-8"))


def _counts_from_seed(effect_id: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for example in SEED_EFFECT_EXAMPLES.get(effect_id, []):
        for token in example:
            key = f"seed:{token}"
            counts[key] = counts.get(key, 0) + 1
    return counts


def _direct_predictions(effect_ids: list[str], *, source: str) -> list[EffectPrediction]:
    if not effect_ids:
        return []
    base = 0.99 if len(effect_ids) == 1 else 0.96
    return [
        EffectPrediction(effect_id=effect_id, probability=base, source=source, rationale=[f"direct:{source}:{effect_id}"])
        for effect_id in effect_ids
    ]


def predict_effects(
    callee: str | None,
    *,
    args: list[str] | None = None,
    keywords: list[str] | None = None,
    tool_name: str | None = None,
    command_name: str | None = None,
    model_path: str | None = None,
    min_probability: float = 0.42,
    max_effects: int = 2,
) -> list[EffectPrediction]:
    name = normalize_callee_name(callee)
    if name in KNOWN_CALL_EFFECTS:
        return _direct_predictions(KNOWN_CALL_EFFECTS[name], source="known_call")
    leaf_name = name.split(".")[-1] if name else ""
    if leaf_name in KNOWN_CALL_SUFFIX_EFFECTS:
        return _direct_predictions(KNOWN_CALL_SUFFIX_EFFECTS[leaf_name], source="known_suffix")
    if command_name and command_name in SHELL_COMMAND_EFFECTS:
        return _direct_predictions(SHELL_COMMAND_EFFECTS[command_name], source="shell_builtin")

    features = extract_features(name or command_name, args=args, keywords=keywords, tool_name=tool_name)
    heuristic = _heuristic_predictions(name or command_name, args=args, keywords=keywords)
    if heuristic:
        return heuristic[:max_effects]
    model = load_model(model_path)
    predictions = _nb_predict(model, features)
    filtered = [item for item in predictions if item.probability >= min_probability][:max_effects]
    if filtered:
        return filtered
    if predictions:
        return [predictions[0]]
    return []


def _heuristic_predictions(
    callee: str | None,
    *,
    args: list[str] | None = None,
    keywords: list[str] | None = None,
) -> list[EffectPrediction]:
    observed = set(split_identifier(callee))
    for item in args or []:
        observed.update(split_identifier(item))
    for item in keywords or []:
        observed.update(split_identifier(item))
    if not observed:
        return []

    results: list[EffectPrediction] = []
    for effect_id, examples in SEED_EFFECT_EXAMPLES.items():
        lexicon = set()
        for example in examples:
            lexicon.update(token.lower() for token in example)
        overlap = sorted(observed & lexicon)
        if not overlap:
            continue
        coverage = len(overlap) / max(1, len(lexicon))
        signal = len(overlap) / max(1, len(observed))
        probability = min(0.93, 0.35 + coverage + signal)
        if probability < 0.5:
            continue
        results.append(
            EffectPrediction(
                effect_id=effect_id,
                probability=probability,
                source="heuristic_lexicon",
                rationale=[f"lexicon:{token}" for token in overlap[:4]],
            )
        )
    results.sort(key=lambda item: item.probability, reverse=True)
    return results


def _nb_predict(model: dict[str, Any], features: list[str]) -> list[EffectPrediction]:
    effects = model.get("effects", {})
    if not effects:
        return []
    vocab_size = max(1, int(model.get("vocab_size", 1)))
    total_examples = max(1, int(model.get("total_examples", len(effects))))
    log_scores: dict[str, float] = {}
    rationales: dict[str, list[str]] = {}

    for effect_id, payload in effects.items():
        examples = max(1, int(payload.get("examples", 1)))
        token_counts = payload.get("token_counts", {})
        token_total = max(1, int(payload.get("token_total", len(token_counts) or 1)))
        log_prob = math.log(examples / total_examples)
        top_hits: list[tuple[int, str]] = []
        for feature in features:
            count = int(token_counts.get(feature, 0))
            log_prob += math.log((count + 1) / (token_total + vocab_size))
            if count > 0:
                top_hits.append((count, feature))
        log_scores[effect_id] = log_prob
        top_hits.sort(reverse=True)
        rationales[effect_id] = [f"feature:{token}" for _, token in top_hits[:4]]

    max_log = max(log_scores.values())
    probs = {effect_id: math.exp(score - max_log) for effect_id, score in log_scores.items()}
    normalizer = sum(probs.values()) or 1.0
    ranked = sorted(probs.items(), key=lambda item: item[1], reverse=True)
    results: list[EffectPrediction] = []
    for effect_id, prob in ranked:
        results.append(
            EffectPrediction(
                effect_id=effect_id if effect_id in PRIMITIVE_EFFECTS else EFFECT_ALIASES.get(effect_id, effect_id),
                probability=prob / normalizer,
                source="model",
                rationale=rationales.get(effect_id, []),
            )
        )
    return results
