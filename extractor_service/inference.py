"""
Vote-prediction inference layer.

Public API: predict(bill, members, _data_dir=None) -> list[dict]

Artifact loading is cached per data_dir so the files are read once per
service lifetime. Swap the model by retraining (pipeline/train.py),
replacing data/model.pkl + data/member_features.json + data/model_meta.json,
and restarting the extractor service.
"""

from __future__ import annotations

import json
import pickle
from pathlib import Path

try:
    import joblib as _joblib
except ImportError:
    _joblib = None
from typing import Optional

import pandas as pd

# US state codes → Census region codes used in training (MW/NE/S/W)
_STATE_REGION: dict[str, str] = {
    # Northeast
    "CT": "NE", "ME": "NE", "MA": "NE", "NH": "NE", "NJ": "NE",
    "NY": "NE", "PA": "NE", "RI": "NE", "VT": "NE",
    # Midwest
    "IL": "MW", "IN": "MW", "IA": "MW", "KS": "MW", "MI": "MW",
    "MN": "MW", "MO": "MW", "NE": "MW", "ND": "MW", "OH": "MW",
    "SD": "MW", "WI": "MW",
    # South
    "AL": "S", "AR": "S", "DC": "S", "DE": "S", "FL": "S",
    "GA": "S", "KY": "S", "LA": "S", "MD": "S", "MS": "S",
    "NC": "S", "OK": "S", "SC": "S", "TN": "S", "TX": "S",
    "VA": "S", "WV": "S",
    # West
    "AK": "W", "AZ": "W", "CA": "W", "CO": "W", "HI": "W",
    "ID": "W", "MT": "W", "NV": "W", "NM": "W", "OR": "W",
    "UT": "W", "WA": "W", "WY": "W",
}

# Full Congress.gov party names → short codes used in training
_PARTY_NORMALIZE: dict[str, str] = {
    "Democratic": "D",
    "Democrat": "D",
    "Republican": "R",
    "Independent": "I",
    "D": "D",
    "R": "R",
    "I": "I",
}

# Module-level cache: str(data_dir) → (model, member_features, model_meta)
_cache: dict[str, tuple] = {}


def _load(data_dir: Path) -> tuple:
    key = str(data_dir)
    if key in _cache:
        return _cache[key]

    # Accept either .joblib (preferred) or legacy .pkl
    model_path = next(
        (data_dir / name for name in ("best_model.joblib", "model.joblib", "model.pkl") if (data_dir / name).exists()),
        data_dir / "best_model.joblib",  # keeps the error message meaningful if neither exists
    )
    members_path = data_dir / "member_features.json"
    meta_path    = data_dir / "model_meta.json"

    missing = [p.name for p in (model_path, members_path, meta_path) if not p.exists()]
    if missing:
        raise FileNotFoundError(
            f"Model artifacts missing from {data_dir}: {missing}. "
            "Run pipeline/train.py first."
        )

    if model_path.suffix == ".joblib":
        if _joblib is None:
            raise ImportError("joblib is required to load .joblib models: pip install joblib")
        model = _joblib.load(model_path)
    else:
        with open(model_path, "rb") as f:
            model = pickle.load(f)
    member_features: dict = json.loads(members_path.read_text())
    model_meta: dict      = json.loads(meta_path.read_text())

    _cache[key] = (model, member_features, model_meta)
    return _cache[key]


def _normalize_party(party: Optional[str], fallback: str) -> str:
    if not party:
        return fallback
    normalized = _PARTY_NORMALIZE.get(party, party[0].upper() if party else fallback)
    # Independents → D to match training convention
    return "D" if normalized == "I" else normalized


def _build_row(bill: dict, member: dict, mf: dict, fallbacks: dict) -> dict:
    icpsr_key = str(int(member["icpsr"])) if member.get("icpsr") else ""
    lookup = mf.get(icpsr_key, {})
    state = (member.get("state") or "").upper()

    return {
        "policy_area":    bill.get("policyArea")    or fallbacks["policy_area"],
        "final_version":  bill.get("finalVersion")  or fallbacks["final_version"],
        "member_party":   _normalize_party(member.get("party"),      fallbacks["member_party"]),
        "member_region":  _STATE_REGION.get(state)  or fallbacks["member_region"],
        "sponsor_party":  _normalize_party(bill.get("sponsorParty"), fallbacks["sponsor_party"]),
        "word_count":     float(bill.get("wordCount")  or fallbacks["word_count"]),
        "member_age":     float(lookup["age"]       if lookup.get("age")      is not None else fallbacks["member_age"]),
        "member_nom_dim1":float(lookup["nom_dim1"]  if "nom_dim1" in lookup               else fallbacks["nom_dim1"]),
        "member_nom_dim2":float(lookup["nom_dim2"]  if "nom_dim2" in lookup               else fallbacks["nom_dim2"]),
        "sponsor_age":    float(bill.get("sponsorAge")  or fallbacks["sponsor_age"]),
    }


def predict(
    bill: dict,
    members: list[dict],
    _data_dir: Path = None,
) -> list[dict]:
    """
    Predict each member's vote on a bill.

    Args:
        bill:    {policyArea, billType?, wordCount?, sponsorParty?, sponsorAge?, sponsorGender?}
        members: [{bioguideId, icpsr?, party?}, ...]
        _data_dir: override artifact directory (used in tests)

    Returns:
        [{bioguideId: str, vote: "yea"|"nay", probability: float}, ...]

    Raises:
        FileNotFoundError: if model artifacts have not been generated yet
    """
    if not members:
        return []

    data_dir = _data_dir or Path(__file__).parent.parent / "data"
    model, member_features, model_meta = _load(data_dir)

    fallbacks  = model_meta["fallbacks"]
    yea_idx    = model_meta["yea_class_index"]
    cat_feats  = model_meta["features"]["categorical"]
    num_feats  = model_meta["features"]["numeric"]
    all_feats  = cat_feats + num_feats

    rows = [_build_row(bill, m, member_features, fallbacks) for m in members]
    X = pd.DataFrame(rows, columns=all_feats)

    probs = model.predict_proba(X)

    return [
        {
            "bioguideId":  m["bioguideId"],
            "vote":        "yea" if probs[i, yea_idx] >= 0.5 else "nay",
            "probability": float(probs[i, yea_idx]),
        }
        for i, m in enumerate(members)
    ]
