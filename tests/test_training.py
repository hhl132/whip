import json
import pickle
from pathlib import Path

import pandas as pd
import pytest


@pytest.fixture
def sample_csv(tmp_path):
    """Minimal CSV with all required columns — 3 members × 10 bills."""
    rows = []
    for bill_id in range(10):
        for icpsr in [1001, 1002, 1003]:
            rows.append({
                "bill_id": bill_id,
                "member_icpsr": icpsr,
                "member_party": "D" if icpsr == 1001 else "R",
                "sponsor_party": "D",
                "member_gender": "M",
                "sponsor_gender": "F",
                "policy_area": "Health",
                "word_count": 500,
                "member_age": 55.0,
                "member_nom_dim1": -0.3,
                "member_nom_dim2": 0.1,
                "sponsor_age": 60.0,
                "vote": "yea" if icpsr == 1001 else "nay",
            })
    path = tmp_path / "MVP_vote_data.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    return tmp_path


def test_run_saves_model_pkl(sample_csv):
    from train_v1 import run
    run(data_dir=sample_csv)
    assert (sample_csv / "model.pkl").exists()


def test_run_saves_member_features(sample_csv):
    from train_v1 import run
    run(data_dir=sample_csv)
    data = json.loads((sample_csv / "member_features.json").read_text())
    assert "1001" in data
    entry = data["1001"]
    assert set(entry.keys()) == {"nom_dim1", "nom_dim2", "age", "gender"}


def test_run_saves_model_meta(sample_csv):
    from train_v1 import run
    run(data_dir=sample_csv)
    meta = json.loads((sample_csv / "model_meta.json").read_text())
    assert meta["version"] == "v1"
    assert "yea" in meta["label_classes"]
    assert "yea_class_index" in meta
    assert "fallbacks" in meta
    required_fallbacks = {
        "sponsor_age", "sponsor_gender", "nom_dim1", "nom_dim2",
        "member_age", "policy_area", "sponsor_party", "member_party",
        "member_gender", "word_count",
    }
    assert required_fallbacks.issubset(meta["fallbacks"].keys())


def test_model_can_predict(sample_csv):
    import pickle
    import pandas as pd
    from train_v1 import run, CATEGORICAL_FEATURES, NUMERIC_FEATURES
    run(data_dir=sample_csv)
    with open(sample_csv / "model.pkl", "rb") as f:
        model = pickle.load(f)
    row = pd.DataFrame([{
        "policy_area": "Health", "member_party": "D", "sponsor_party": "D",
        "member_gender": "M", "sponsor_gender": "F",
        "word_count": 500.0, "member_age": 55.0,
        "member_nom_dim1": -0.3, "member_nom_dim2": 0.1, "sponsor_age": 60.0,
    }], columns=CATEGORICAL_FEATURES + NUMERIC_FEATURES)
    proba = model.predict_proba(row)
    assert proba.shape == (1, 2)
    assert 0.0 <= proba[0, 0] <= 1.0
