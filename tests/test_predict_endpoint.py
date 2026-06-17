import json
import pickle
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import LabelEncoder, OneHotEncoder, StandardScaler

CATEGORICAL_FEATURES = [
    "policy_area", "member_party", "sponsor_party",
    "member_gender", "sponsor_gender",
]
NUMERIC_FEATURES = [
    "word_count", "member_age", "member_nom_dim1",
    "member_nom_dim2", "sponsor_age",
]


@pytest.fixture
def client_with_artifacts(tmp_path, monkeypatch):
    """TestClient with real (tiny) artifacts wired in via monkeypatch."""
    import inference

    rows = []
    for bill_id in range(20):
        for icpsr in [1001, 1002]:
            rows.append({
                "member_party": "D" if icpsr == 1001 else "R",
                "sponsor_party": "D", "member_gender": "M", "sponsor_gender": "F",
                "policy_area": "Health", "word_count": 500.0, "member_age": 55.0,
                "member_nom_dim1": -0.3, "member_nom_dim2": 0.1, "sponsor_age": 60.0,
                "vote": "yea" if icpsr == 1001 else "nay",
            })
    df = pd.DataFrame(rows)
    le = LabelEncoder()
    y = le.fit_transform(df["vote"])
    X = df[CATEGORICAL_FEATURES + NUMERIC_FEATURES]
    pre = ColumnTransformer([
        ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL_FEATURES),
        ("num", StandardScaler(), NUMERIC_FEATURES),
    ])
    model = Pipeline([("prep", pre), ("clf", HistGradientBoostingClassifier(max_iter=10, random_state=42))])
    model.fit(X, y)

    label_classes = le.classes_.tolist()
    with open(tmp_path / "model.pkl", "wb") as f:
        pickle.dump(model, f)
    (tmp_path / "member_features.json").write_text(json.dumps({"1001": {"nom_dim1": -0.3, "nom_dim2": 0.1, "age": 55.0, "gender": "M"}}))
    (tmp_path / "model_meta.json").write_text(json.dumps({
        "version": "v1",
        "features": {"categorical": CATEGORICAL_FEATURES, "numeric": NUMERIC_FEATURES},
        "label_classes": label_classes,
        "yea_class_index": label_classes.index("yea"),
        "fallbacks": {"sponsor_age": 60.0, "sponsor_gender": "F", "nom_dim1": 0.0, "nom_dim2": 0.0,
                      "member_age": 55.0, "policy_area": "Health", "sponsor_party": "D",
                      "member_party": "D", "member_gender": "M", "word_count": 500.0},
    }))

    # Patch the inference cache so our test artifacts are used
    inference._cache.clear()
    monkeypatch.setattr(inference, "_cache", {})

    import server
    client = TestClient(server.app)

    # Override the data_dir inside the endpoint by patching predict directly
    original_predict = inference.predict
    def patched_predict(bill, members, _data_dir=None):
        return original_predict(bill, members, _data_dir=tmp_path)
    monkeypatch.setattr(inference, "predict", patched_predict)

    return client


PAYLOAD = {
    "bill": {"policyArea": "Health", "billType": "HR", "wordCount": 600, "sponsorParty": "D"},
    "members": [
        {"bioguideId": "A000001", "icpsr": "1001", "party": "Democratic"},
        {"bioguideId": "B000002", "icpsr": "9999", "party": "Republican"},
    ],
}


def test_predict_returns_200(client_with_artifacts):
    resp = client_with_artifacts.post("/predict", json=PAYLOAD)
    assert resp.status_code == 200


def test_predict_response_shape(client_with_artifacts):
    resp = client_with_artifacts.post("/predict", json=PAYLOAD)
    data = resp.json()
    assert "predictions" in data
    assert len(data["predictions"]) == 2
    for p in data["predictions"]:
        assert set(p.keys()) == {"bioguideId", "vote", "probability"}
        assert p["vote"] in ("yea", "nay")


def test_predict_empty_members_returns_empty(client_with_artifacts):
    payload = {"bill": {"policyArea": "Health"}, "members": []}
    resp = client_with_artifacts.post("/predict", json=payload)
    assert resp.status_code == 200
    assert resp.json()["predictions"] == []


def test_predict_missing_artifacts_returns_503(tmp_path, monkeypatch):
    import inference
    inference._cache.clear()
    import server
    client = TestClient(server.app)
    original_predict = inference.predict
    def patched_predict(bill, members, _data_dir=None):
        return original_predict(bill, members, _data_dir=tmp_path)
    monkeypatch.setattr(inference, "predict", patched_predict)
    resp = client.post("/predict", json=PAYLOAD)
    assert resp.status_code == 503
