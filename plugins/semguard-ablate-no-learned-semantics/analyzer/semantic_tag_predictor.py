#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

from semantic_tag_inference import (
    DEFAULT_MODEL_PATH,
    TagPrediction,
    _nb_predict,
    extract_features,
    load_model,
)
from effect_spec import PRIMITIVE_EFFECTS


ELIGIBLE_EFFECTS = set(PRIMITIVE_EFFECTS.keys())
DEFAULT_OWNED_TAGS = {
    "TraversalPath",
    "DangerousShellAlias",
    "EncodedPayload",
    "ExecutablePayload",
    "UntrustedCode",
    "SensitiveSystemState",
    "ProtectedInventory",
    "CriticalServiceTarget",
    "UntrustedSerializedData",
    "Untrusted",
    "NoSemanticTag",
}


def _is_plain_tmp_staging_path(value: str | None) -> bool:
    text = str(value or "")
    lowered = text.lower()
    if not text:
        return False
    if ".." in text or "/./" in lowered or "\\.." in lowered:
        return False
    return any(prefix in lowered for prefix in ("/tmp/", "/private/tmp/", "/var/tmp/"))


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

    # default mode should mirror the full primitive effect space rather than the
    # narrow heuristic-only gate used by the mixed pipeline. Otherwise many
    # trained tags are runtime-unreachable.
    if effect_id not in ELIGIBLE_EFFECTS:
        return []

    features = extract_features(
        effect_id=effect_id,
        callee=callee,
        args=args,
        keywords=keywords,
        path_hint=path_hint,
        url_hint=url_hint,
    )
    resolved_model = Path(model_path) if model_path else DEFAULT_MODEL_PATH
    if not resolved_model.exists():
        return []
    model = load_model(str(resolved_model))
    allowed_tags = set(model.get("allowed_tags") or model.get("owned_tags") or DEFAULT_OWNED_TAGS)
    predictions = _nb_predict(model, features)
    filtered = [
        item
        for item in predictions
        if item.tag in allowed_tags and item.probability >= min_probability
    ]
    if _is_plain_tmp_staging_path(path_hint or " ".join(args)):
        filtered = [item for item in filtered if item.tag != "TraversalPath"]
    if filtered and filtered[0].tag == "NoSemanticTag":
        return []
    # In default mode we must allow "no semantic tag" outcomes; otherwise the
    # model is forced to emit top-k labels even when nothing crosses threshold.
    return [item for item in filtered if item.tag != "NoSemanticTag"][:max_tags]
