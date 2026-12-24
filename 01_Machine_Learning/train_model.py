#!/usr/bin/env python3
"""ATHR PRO project-cancellation classification prototype.

Trains and evaluates a leakage-conscious, class-weighted Logistic Regression
pipeline using the cleaned PMO project table produced by cleaning_pipeline_v2.py.
The saved .joblib model is a prototype for controlled experimentation only.
"""
from __future__ import annotations

import argparse
import json
import warnings
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import ExtraTreesClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
    make_scorer,
)
from sklearn.model_selection import (
    RepeatedStratifiedKFold,
    cross_validate,
    train_test_split,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

NUMERIC_FEATURES = ["Planned Budget", "Complexity (1-5)"]
CATEGORICAL_FEATURES = ["Type", "Methodology", "Priority", "Vendor Dependent"]
FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES
TARGET_COLUMN = "Status"
TARGET_MAPPING = {"Completed": 0, "Cancelled": 1}
RANDOM_STATE = 42
DECISION_THRESHOLD = 0.50


def _make_preprocessor(scale_numeric: bool) -> ColumnTransformer:
    numeric_steps = [("imputer", SimpleImputer(strategy="median"))]
    if scale_numeric:
        numeric_steps.append(("scaler", StandardScaler()))
    numeric_pipe = Pipeline(numeric_steps)
    categorical_pipe = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("onehot", OneHotEncoder(handle_unknown="ignore")),
    ])
    return ColumnTransformer(
        transformers=[
            ("numeric", numeric_pipe, NUMERIC_FEATURES),
            ("categorical", categorical_pipe, CATEGORICAL_FEATURES),
        ],
        remainder="drop",
    )


def build_candidate_models() -> dict[str, Pipeline]:
    tree_preprocessor = _make_preprocessor(scale_numeric=False)
    linear_preprocessor = _make_preprocessor(scale_numeric=True)
    return {
        "Dummy_Baseline": Pipeline([
            ("preprocess", _make_preprocessor(scale_numeric=False)),
            ("model", DummyClassifier(strategy="prior")),
        ]),
        "Logistic_Regression_Balanced": Pipeline([
            ("preprocess", linear_preprocessor),
            ("model", LogisticRegression(
                class_weight="balanced",
                C=0.5,
                max_iter=3000,
                solver="lbfgs",
                random_state=RANDOM_STATE,
            )),
        ]),
        "Random_Forest_Balanced": Pipeline([
            ("preprocess", tree_preprocessor),
            ("model", RandomForestClassifier(
                n_estimators=200,
                max_depth=4,
                min_samples_leaf=3,
                max_features="sqrt",
                class_weight="balanced_subsample",
                random_state=RANDOM_STATE,
                n_jobs=1,
            )),
        ]),
        "Extra_Trees_Balanced": Pipeline([
            ("preprocess", _make_preprocessor(scale_numeric=False)),
            ("model", ExtraTreesClassifier(
                n_estimators=200,
                min_samples_leaf=3,
                max_features="sqrt",
                class_weight="balanced",
                random_state=RANDOM_STATE,
                n_jobs=1,
            )),
        ]),
    }


def load_modeling_data(csv_path: Path) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Cleaned PMO data not found: {csv_path}")
    data = pd.read_csv(csv_path)
    required = [TARGET_COLUMN] + FEATURES + ["Project Code"]
    missing = [column for column in required if column not in data.columns]
    if missing:
        raise ValueError(f"Missing required columns in PMO data: {missing}")

    data[TARGET_COLUMN] = data[TARGET_COLUMN].astype("string").str.strip()
    eligible = data[data[TARGET_COLUMN].isin(TARGET_MAPPING)].copy()
    excluded = data[~data[TARGET_COLUMN].isin(TARGET_MAPPING)].copy()
    if eligible.empty:
        raise ValueError("No Completed/Cancelled rows available for model training.")

    # Numeric parsing is explicit. Missing data is imputed inside the sklearn
    # Pipeline, so medians are learned on each training fold only.
    for column in NUMERIC_FEATURES:
        eligible[column] = pd.to_numeric(eligible[column], errors="coerce")
    for column in CATEGORICAL_FEATURES:
        eligible[column] = eligible[column].replace(r"^\s*$", np.nan, regex=True)
        eligible[column] = eligible[column].astype(object)

    y = eligible[TARGET_COLUMN].map(TARGET_MAPPING).astype(int)
    X = eligible[FEATURES].copy()
    return X, y, eligible


def run_training(data_path: Path, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    X, y, eligible = load_modeling_data(data_path)
    counts = eligible[TARGET_COLUMN].value_counts().to_dict()
    if min(counts.get("Completed", 0), counts.get("Cancelled", 0)) < 10:
        raise ValueError(
            "At least 10 examples per outcome are required for this exploratory split; "
            f"found {counts}."
        )

    X_train, X_test, y_train, y_test, meta_train, meta_test = train_test_split(
        X,
        y,
        eligible[["Project Code", "Project Name", TARGET_COLUMN]],
        test_size=0.25,
        stratify=y,
        random_state=RANDOM_STATE,
    )

    candidates = build_candidate_models()
    scoring = {
        "average_precision": "average_precision",
        "roc_auc": "roc_auc",
        "balanced_accuracy": "balanced_accuracy",
        "recall_cancelled": make_scorer(recall_score, zero_division=0),
        "precision_cancelled": make_scorer(precision_score, zero_division=0),
        "f1_cancelled": make_scorer(f1_score, zero_division=0),
    }
    cv = RepeatedStratifiedKFold(n_splits=3, n_repeats=5, random_state=2026)
    cv_rows = []
    fitted_candidates = {}

    # CV uses training data ONLY; the holdout remains untouched until final evaluation.
    # Cross-validation is repeated because the minority class is small. This
    # does not eliminate uncertainty; fold-level results are retained.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name, estimator in candidates.items():
            cv_result = cross_validate(
                estimator,
                X_train,
                y_train,
                cv=cv,
                scoring=scoring,
                n_jobs=1,
                return_estimator=False,
                error_score="raise",
            )
            row = {"Model": name, "Folds": len(cv_result["test_average_precision"])}
            for metric in scoring:
                values = cv_result[f"test_{metric}"]
                row[f"{metric}_mean"] = float(np.mean(values))
                row[f"{metric}_std"] = float(np.std(values, ddof=1))
            cv_rows.append(row)
            fitted_candidates[name] = estimator

    cv_df = pd.DataFrame(cv_rows).sort_values(
        ["average_precision_mean", "balanced_accuracy_mean"], ascending=False
    )
    cv_df.to_csv(output_dir / "cross_validation_model_comparison.csv", index=False)

    # Logistic Regression was selected from the cross-validation comparison in
    # this dataset. It is explicitly retained as a low-confidence prototype.
    selected_name = "Logistic_Regression_Balanced"
    selected = candidates[selected_name]
    selected.fit(X_train, y_train)
    y_pred = selected.predict(X_test)
    y_score = selected.predict_proba(X_test)[:, 1]

    cm = confusion_matrix(y_test, y_pred, labels=[0, 1])
    holdout_metrics = {
        "model": selected_name,
        "test_size_fraction": 0.25,
        "random_state": RANDOM_STATE,
        "decision_threshold": DECISION_THRESHOLD,
        "test_rows": int(len(y_test)),
        "test_completed": int((y_test == 0).sum()),
        "test_cancelled": int((y_test == 1).sum()),
        "accuracy": float(accuracy_score(y_test, y_pred)),
        "balanced_accuracy": float(balanced_accuracy_score(y_test, y_pred)),
        "cancelled_precision": float(precision_score(y_test, y_pred, zero_division=0)),
        "cancelled_recall": float(recall_score(y_test, y_pred, zero_division=0)),
        "cancelled_f1": float(f1_score(y_test, y_pred, zero_division=0)),
        "cancelled_average_precision": float(average_precision_score(y_test, y_score)),
        "roc_auc": float(roc_auc_score(y_test, y_score)),
        "confusion_matrix_labels": ["Completed(0)", "Cancelled(1)"],
        "confusion_matrix_rows_actual_cols_predicted": cm.tolist(),
        "confusion_matrix_tn_fp_fn_tp": {
            "true_completed": int(cm[0, 0]),
            "false_cancelled_alert": int(cm[0, 1]),
            "missed_cancelled": int(cm[1, 0]),
            "detected_cancelled": int(cm[1, 1]),
        },
    }
    (output_dir / "holdout_metrics.json").write_text(
        json.dumps(holdout_metrics, indent=2), encoding="utf-8"
    )
    (output_dir / "holdout_classification_report.txt").write_text(
        classification_report(
            y_test,
            y_pred,
            labels=[0, 1],
            target_names=["Completed", "Cancelled"],
            zero_division=0,
            digits=4,
        ),
        encoding="utf-8",
    )

    pred_frame = meta_test.copy().reset_index(drop=True)
    pred_frame["Actual_Label"] = y_test.reset_index(drop=True).map({0: "Completed", 1: "Cancelled"})
    pred_frame["Predicted_Label"] = pd.Series(y_pred).map({0: "Completed", 1: "Cancelled"})
    pred_frame["Cancelled_Risk_Score_Not_Calibrated"] = y_score
    pred_frame["Predicted_Cancelled_at_0_50"] = (y_score >= DECISION_THRESHOLD).astype(int)
    pred_frame.to_csv(output_dir / "holdout_predictions.csv", index=False)

    # Save the final estimator refitted on all eligible historical final-outcome
    # records. Evaluation metrics above remain from the untouched holdout split.
    final_model = build_candidate_models()[selected_name]
    final_model.fit(X, y)
    model_path = output_dir / "athr_project_cancellation_model.joblib"
    joblib.dump(final_model, model_path)

    metadata = {
        "project": "ATHR PRO",
        "model_type": "LogisticRegression(class_weight='balanced')",
        "target": "Cancelled risk (1) vs Completed (0)",
        "target_mapping": TARGET_MAPPING,
        "eligible_rows": int(len(y)),
        "class_counts": {str(k): int(v) for k, v in counts.items()},
        "excluded_status_rows": int(len(pd.read_csv(data_path)) - len(y)),
        "excluded_status_policy": "In Progress and On Hold excluded from final-outcome classifier",
        "feature_columns": FEATURES,
        "excluded_features_and_reason": {
            "Actual Cost (to date)": "Post-outcome / outcome leakage risk",
            "Actual End": "Post-outcome / outcome leakage risk",
            "Status": "Target variable",
            "Project Code": "Identifier; not a predictive feature",
            "Project Name": "Identifier/text proxy; excluded",
            "PM Emp No": "Identifier/person proxy; excluded",
            "Scope Change Requests": "Could accumulate after project start; timing not provided",
            "Team Size": "Snapshot timing/meaning not sufficiently documented",
        },
        "decision_threshold": DECISION_THRESHOLD,
        "risk_score_warning": "The class-weighted model score is not calibrated; do not interpret it as a true probability.",
        "data_warning": "Source records are synthetic/simulated project data; external validity is not established.",
        "evaluation": holdout_metrics,
        "cross_validation_scope": "training_split_only",
        "cross_validation": cv_df.to_dict(orient="records"),
    }
    (output_dir / "model_metadata.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )

    summary = {
        "eligible_rows": len(y),
        "class_counts": counts,
        "selected_model": selected_name,
        "holdout_metrics": holdout_metrics,
        "cv_results": cv_df,
        "model_path": model_path,
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "Data_Engineering" / "cleaned_data" / "pmo_projects_CLEANED.csv",
        help="Path to pmo_projects_CLEANED.csv",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent / "outputs",
        help="Directory for model, metrics, and evaluation outputs",
    )
    args = parser.parse_args()
    result = run_training(args.input, args.output)
    print(f"Eligible labelled projects: {result['eligible_rows']}")
    print(f"Class counts: {result['class_counts']}")
    print(f"Selected model: {result['selected_model']}")
    print("Holdout metrics:")
    for key, value in result["holdout_metrics"].items():
        if isinstance(value, float):
            print(f"  {key}: {value:.4f}")
    print(f"Saved model: {result['model_path']}")
    print(f"Outputs: {args.output.resolve()}")


if __name__ == "__main__":
    main()
