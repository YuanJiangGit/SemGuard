#!/usr/bin/env python3
from __future__ import annotations

from semantic_tag_inference import TagPrediction, _direct_predictions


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
    """Direct lexical/tag lifting without learned NB or seed-lexicon fallback."""
    return _direct_predictions(
        effect_id=effect_id,
        callee=callee,
        args=args or [],
        keywords=keywords or [],
        path_hint=path_hint,
    )[:max_tags]
