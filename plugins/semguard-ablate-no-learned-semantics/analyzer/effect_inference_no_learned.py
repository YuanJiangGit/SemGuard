#!/usr/bin/env python3
from __future__ import annotations

from effect_inference import (
    EffectPrediction,
    KNOWN_CALL_EFFECTS,
    KNOWN_CALL_SUFFIX_EFFECTS,
    SHELL_COMMAND_EFFECTS,
    normalize_callee_name,
)


def _direct_predictions(effect_ids: list[str], *, source: str) -> list[EffectPrediction]:
    if not effect_ids:
        return []
    base = 0.99 if len(effect_ids) == 1 else 0.96
    return [
        EffectPrediction(
            effect_id=effect_id,
            probability=base,
            source=source,
            rationale=[f"direct:{source}:{effect_id}"],
        )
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
    """Known-call effect lifting without learned NB or lexicon fallback."""
    name = normalize_callee_name(callee or command_name)
    if name in KNOWN_CALL_EFFECTS:
        return _direct_predictions(KNOWN_CALL_EFFECTS[name], source="known_call_no_learned")[:max_effects]
    leaf_name = name.split(".")[-1] if name else ""
    if leaf_name in KNOWN_CALL_SUFFIX_EFFECTS:
        return _direct_predictions(KNOWN_CALL_SUFFIX_EFFECTS[leaf_name], source="known_suffix_no_learned")[:max_effects]
    if command_name and command_name in SHELL_COMMAND_EFFECTS:
        return _direct_predictions(SHELL_COMMAND_EFFECTS[command_name], source="shell_builtin_no_learned")[:max_effects]
    return []
