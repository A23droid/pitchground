"""Explicit, versioned engineering policy; this is not a learned calibration."""
import json
import os
from pathlib import Path


def weighted(values, weights):
    available = [(values[key], weight) for key, weight in weights.items() if values.get(key) is not None]
    total = sum(weight for _, weight in available)
    return round(sum(value * weight for value, weight in available) / total, 3) if total else None


def fluency_score(wpm, pause_ratio, filler_rate, policy):
    return weighted({
        "pace": min(1, wpm / policy["pace_reference_wpm"]),
        "continuity": 1 - pause_ratio,
        "fillers": max(0, 1 - filler_rate / policy["filler_reference_per_100_words"]) if filler_rate is not None else None,
    }, policy["fluency_weights"])


def load_policy() -> dict:
    path=Path(os.getenv("SCORING_POLICY_PATH", str(Path(__file__).with_name("scoring_policy.json"))))
    policy=json.loads(path.read_text(encoding="utf-8"))
    for name in ("pace_reference_wpm","filler_reference_per_100_words","energy_variability_reference"):
        if not isinstance(policy.get(name),(int,float)) or policy[name]<=0:
            raise ValueError(f"Invalid scoring policy: {name}")
    for name in ("fluency_weights","presence_weights"):
        weights=policy.get(name,{})
        if not weights or any(not isinstance(w,(int,float)) or w<0 for w in weights.values()) or abs(sum(weights.values())-1)>1e-6:
            raise ValueError(f"Invalid scoring policy weights: {name}")
    return policy
