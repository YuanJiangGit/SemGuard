#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from effect_inference import (
    DEFAULT_MODEL_PATH,
    EffectPrediction,
    PRIMITIVE_EFFECTS,
    _nb_predict,
    extract_features,
    load_model,
)
from effect_spec import normalize_callee_name


DEFAULT_STAGING_CALL_EFFECTS = {
    "os.makedirs": "write_file",
    "pathlib.Path.mkdir": "write_file",
    "json.dump": "write_file",
    "pickle.dump": "write_file",
}


def predict_effects(
    callee: str | None,
    *,
    args: list[str] | None = None,
    keywords: list[str] | None = None,
    tool_name: str | None = None,
    command_name: str | None = None,
    model_path: str | None = None,
    min_probability: float = 0.42,
    max_effects: int = 1,
) -> list[EffectPrediction]:
    args = args or []
    keywords = keywords or []
    name = normalize_callee_name(callee or command_name)
    if name in DEFAULT_STAGING_CALL_EFFECTS:
        effect_id = DEFAULT_STAGING_CALL_EFFECTS[name]
        return [
            EffectPrediction(
                effect_id=effect_id,
                probability=0.99,
                source="known_staging_call",
                rationale=[f"direct:known_staging_call:{effect_id}"],
            )
        ][:max_effects]

    features = extract_features(name or command_name, args=args, keywords=keywords, tool_name=tool_name)
    resolved_model = Path(model_path) if model_path else DEFAULT_MODEL_PATH
    if not resolved_model.exists():
        return []
    model = load_model(str(resolved_model))
    allowed_effects = set(model.get("allowed_effects") or PRIMITIVE_EFFECTS.keys())
    predictions = _nb_predict(model, features)
    filtered = [
        item
        for item in predictions
        if item.effect_id in allowed_effects and item.probability >= min_probability
    ]
    if filtered:
        if filtered[0].effect_id == "NoEffect":
            return []
        return [item for item in filtered if item.effect_id != "NoEffect"][:max_effects]
    return []
