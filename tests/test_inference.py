import json
import pickle
from pathlib import Path

import pandas as pd
import pytest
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
def artifacts_dir(tmp_path):
    """Build minimal valid model artifacts in tmp_path."""
    rows = []
    for bill_id in range(20):
        for icpsr in [1001, 1002, 1003]:
            rows.append({
                "bill_id": bill_id,
                "member_icpsr": icpsr,
                "member_party": "D" if icpsr == 1001 else "R",
                "sponsor_party": "D",
                "member_gender": "M",
                "sponsor_gender": "F",
                "policy_area": "Health",
                "word_count": 500.0,
                "member_age": 55.0,
                "member_nom_dim1": -0.3,
                "member_nom_dim2": 0.1,
                "sponsor_age": 60.0,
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
    model = Pipeline([
        ("prep", pre),
        ("clf", HistGradientBoostingClassifier(max_iter=10, random_state=42)),
    ])
    model.fit(X, y)

    label_classes = le.classes_.tolist()
    with open(tmp_path / "model.pkl", "wb") as f:
        pickle.dump(model, f)

    member_features = {
        "1001": {"nom_dim1": -0.3, "nom_dim2": 0.1, "age": 55.0, "gender": "M"},
        "1002": {"nom_dim1": 0.4,  "nom_dim2": 0.2, "age": 60.0, "gender": "F"},
    }
    (tmp_path / "member_features.json").write_text(json.dumps(member_features))

    model_meta = {
        "version": "v1",
        "features": {"categorical": CATEGORICAL_FEATURES, "numeric": NUMERIC_FEATURES},
        "label_classes": label_classes,
        "yea_class_index": label_classes.index("yea"),
        "fallbacks": {
            "sponsor_age": 60.0, "sponsor_gender": "F", "nom_dim1": 0.0,
            "nom_dim2": 0.0, "member_age": 55.0, "policy_area": "Health",
            "sponsor_party": "D", "member_party": "D", "member_gender": "M",
            "word_count": 500.0,
        },
    }
    (tmp_path / "model_meta.json").write_text(json.dumps(model_meta))
    return tmp_path


BILL = {"policyArea": "Health", "billType": "HR", "wordCount": 600, "sponsorParty": "D"}
MEMBERS = [
    {"bioguideId": "A000001", "icpsr": "1001", "party": "Democratic"},
    {"bioguideId": "B000002", "icpsr": "1002", "party": "Republican"},
]


def test_predict_returns_one_result_per_member(artifacts_dir):
    import inference
    inference._cache.clear()
    results = inference.predict(BILL, MEMBERS, _data_dir=artifacts_dir)
    assert len(results) == 2


def test_predict_result_shape(artifacts_dir):
    import inference
    inference._cache.clear()
    results = inference.predict(BILL, MEMBERS, _data_dir=artifacts_dir)
    for r in results:
        assert set(r.keys()) == {"bioguideId", "vote", "probability"}
        assert r["vote"] in ("yea", "nay")
        assert 0.0 <= r["probability"] <= 1.0


def test_predict_bioguide_ids_preserved(artifacts_dir):
    import inference
    inference._cache.clear()
    results = inference.predict(BILL, MEMBERS, _data_dir=artifacts_dir)
    ids = {r["bioguideId"] for r in results}
    assert ids == {"A000001", "B000002"}


def test_predict_unknown_member_uses_fallback(artifacts_dir):
    import inference
    inference._cache.clear()
    unknown = [{"bioguideId": "Z999999", "icpsr": "9999", "party": "Democratic"}]
    results = inference.predict(BILL, unknown, _data_dir=artifacts_dir)
    assert len(results) == 1
    assert results[0]["bioguideId"] == "Z999999"
    assert results[0]["vote"] in ("yea", "nay")


def test_predict_empty_members(artifacts_dir):
    import inference
    inference._cache.clear()
    results = inference.predict(BILL, [], _data_dir=artifacts_dir)
    assert results == []


def test_predict_missing_artifacts_raises(tmp_path):
    import inference
    inference._cache.clear()
    with pytest.raises(FileNotFoundError):
        inference.predict(BILL, MEMBERS, _data_dir=tmp_path)


def test_predict_full_party_names_normalized(artifacts_dir):
    import inference
    inference._cache.clear()
    members = [{"bioguideId": "A000001", "icpsr": "1001", "party": "Democratic"}]
    results = inference.predict(BILL, members, _data_dir=artifacts_dir)
    assert len(results) == 1  # no error — party name was normalized
