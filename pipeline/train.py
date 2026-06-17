"""
Vote-prediction model — v1 training script.

Reads data/MVP_vote_data.csv and saves three artifacts to data/:
  model.pkl            — sklearn pipeline (OneHotEncoder + StandardScaler + HGB)
  member_features.json — {icpsr: {nom_dim1, nom_dim2, age, gender}}
  model_meta.json      — version, feature list, label classes, fallback defaults

Run from project root:
    python pipeline/train_v1.py
"""

from __future__ import annotations

import json
import pickle
from pathlib import Path

import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import classification_report
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import LabelEncoder, OneHotEncoder, StandardScaler

VERSION = "v1"

CATEGORICAL_FEATURES = [
    "policy_area", "member_party", "sponsor_party",
    "member_gender", "sponsor_gender",
]
NUMERIC_FEATURES = [
    "word_count", "member_age", "member_nom_dim1",
    "member_nom_dim2", "sponsor_age",
]
TARGET = "vote"
GROUP_COL = "bill_id"
ICPSR_COL = "member_icpsr"


def run(data_dir: Path = None) -> None:
    data_dir = data_dir or Path(__file__).parent.parent / "data"
    csv_path = data_dir / "MVP_vote_data.csv"

    print("Loading data...")
    df = pd.read_csv(csv_path)

    # Independents caucus with Democrats — match training convention
    df.loc[df["member_party"] == "I", "member_party"] = "D"
    df.loc[df["sponsor_party"] == "I", "sponsor_party"] = "D"

    feature_cols = CATEGORICAL_FEATURES + NUMERIC_FEATURES
    df = df.dropna(subset=[TARGET, GROUP_COL] + feature_cols).copy()
    print(f"  {len(df):,} rows after dropping nulls")

    label_encoder = LabelEncoder()
    y = label_encoder.fit_transform(df[TARGET])
    label_classes: list[str] = label_encoder.classes_.tolist()
    yea_class_index = int(label_classes.index("yea"))
    print(f"  Label encoding: {dict(zip(label_classes, range(len(label_classes))))}")

    X = df[feature_cols]
    groups = df[GROUP_COL]
    splitter = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=42)
    train_idx, test_idx = next(splitter.split(X, y, groups))

    X_train, X_test = X.iloc[train_idx], X.iloc[test_idx]
    y_train, y_test = y[train_idx], y[test_idx]
    print(f"  Train: {len(X_train):,} rows  |  Test: {len(X_test):,} rows")

    preprocessor = ColumnTransformer(
        transformers=[
            ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL_FEATURES),
            ("num", StandardScaler(), NUMERIC_FEATURES),
        ]
    )
    model = Pipeline([
        ("prep", preprocessor),
        ("clf", HistGradientBoostingClassifier(
            max_iter=300,
            learning_rate=0.05,
            max_leaf_nodes=15,
            min_samples_leaf=30,
            l2_regularization=1.0,
            random_state=42,
        )),
    ])

    print("Training...")
    model.fit(X_train, y_train)

    y_pred = model.predict(X_test)
    print("\nEvaluation:")
    print(classification_report(y_test, y_pred, target_names=label_classes))

    # ── Extract per-member features (last row per member for recency) ──────────
    member_df = (
        df.sort_values(GROUP_COL)
        .groupby(ICPSR_COL, sort=False)
        .last()
        .reset_index()
    )
    member_features: dict[str, dict] = {}
    for _, row in member_df.iterrows():
        raw_icpsr = row[ICPSR_COL]
        if pd.isna(raw_icpsr):
            continue
        icpsr_key = str(int(raw_icpsr))
        member_features[icpsr_key] = {
            "nom_dim1": float(row["member_nom_dim1"]) if pd.notna(row["member_nom_dim1"]) else 0.0,
            "nom_dim2": float(row["member_nom_dim2"]) if pd.notna(row["member_nom_dim2"]) else 0.0,
            "age":      float(row["member_age"])      if pd.notna(row["member_age"])      else None,
            "gender":   str(row["member_gender"])     if pd.notna(row["member_gender"])   else None,
        }

    # ── Compute fallback defaults from training data ──────────────────────────
    fallbacks = {
        "sponsor_age":    float(df["sponsor_age"].median()),
        "sponsor_gender": str(df["sponsor_gender"].mode()[0]),
        "nom_dim1":       0.0,
        "nom_dim2":       0.0,
        "member_age":     float(df["member_age"].median()),
        "policy_area":    str(df["policy_area"].mode()[0]),
        "sponsor_party":  str(df["sponsor_party"].mode()[0]),
        "member_party":   "D",
        "member_gender":  str(df["member_gender"].mode()[0]),
        "word_count":     float(df["word_count"].median()),
    }

    model_meta = {
        "version":         VERSION,
        "features":        {"categorical": CATEGORICAL_FEATURES, "numeric": NUMERIC_FEATURES},
        "label_classes":   label_classes,
        "yea_class_index": yea_class_index,
        "fallbacks":       fallbacks,
    }

    # ── Save ──────────────────────────────────────────────────────────────────
    with open(data_dir / "model.pkl", "wb") as f:
        pickle.dump(model, f)
    (data_dir / "member_features.json").write_text(json.dumps(member_features, indent=2))
    (data_dir / "model_meta.json").write_text(json.dumps(model_meta, indent=2))

    print(f"\nSaved model.pkl, member_features.json, model_meta.json -> {data_dir}")
    print(f"Members extracted: {len(member_features)}")


if __name__ == "__main__":
    run()
