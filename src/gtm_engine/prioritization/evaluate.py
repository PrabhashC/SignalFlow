import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from gtm_engine.prioritization.data import (
    CATEGORICAL,
    FEATURES,
    NUMERIC,
    chronological_split,
    digest_json,
    load_snapshots,
    model_frame,
    verify_bundle,
)


def baseline(frame: pd.DataFrame, protocol: dict) -> np.ndarray:
    weights = protocol["baseline_weights"]
    scores = np.zeros(len(frame))
    for column, values, points in (
        ("employee_band", "target_employee_bands", "employee_fit_points"),
        ("industry", "target_industries", "industry_fit_points"),
        ("seniority", "seniority_values", "seniority_points"),
        ("buyer_role", "buyer_role_values", "buyer_role_points"),
    ):
        scores += frame[column].isin(weights[values]).astype(float).to_numpy() * weights[points]
    scores += (
        frame.touches_30.fillna(0).clip(upper=10).to_numpy()
        / weights["touches_capped_at_10_divided_by"]
    )
    scores += (
        frame.sessions_30.fillna(0).clip(upper=5).to_numpy()
        / weights["sessions_capped_at_5_divided_by"]
    )
    scores += (
        frame.demo_views_30.fillna(0).clip(upper=2).to_numpy()
        * weights["demo_views_capped_at_2_points_each"]
    )
    scores += (
        frame.pricing_views_30.fillna(0).clip(upper=4).to_numpy()
        / weights["pricing_views_capped_at_4_divided_by"]
    )
    return scores


def ranks(
    frame: pd.DataFrame, scores: np.ndarray, fraction: float
) -> tuple[np.ndarray, np.ndarray]:
    ranked = np.zeros(len(frame), dtype=int)
    selected = np.zeros(len(frame), dtype=bool)
    for cohort in sorted(frame.cohort.unique()):
        positions = np.flatnonzero(frame.cohort.to_numpy() == cohort)
        order = positions[np.lexsort((frame.source_row.to_numpy()[positions], -scores[positions]))]
        ranked[order] = np.arange(1, len(order) + 1)
        selected[order[: math.ceil(fraction * len(order))]] = True
    return ranked, selected


def precision(labels, selected):
    return float(np.asarray(labels)[selected].mean()) if selected.any() else None


def comparison(frame, labels, model_selected, rules_selected, protocol):
    y = np.asarray(labels, dtype=int)
    accounts, inverse = np.unique(frame.account_id.astype(str), return_inverse=True)
    random = np.random.default_rng(protocol["bootstrap_seed"])
    differences = []
    for _ in range(protocol["bootstrap_replicates"]):
        counts = random.multinomial(len(accounts), np.full(len(accounts), 1 / len(accounts)))
        weight = counts[inverse]
        denominators = [weight[mask].sum() for mask in (model_selected, rules_selected)]
        if min(denominators) == 0:
            continue
        differences.append(
            float(
                (weight[model_selected] * y[model_selected]).sum() / denominators[0]
                - (weight[rules_selected] * y[rules_selected]).sum() / denominators[1]
            )
        )
    model_precision, rules_precision = precision(y, model_selected), precision(y, rules_selected)
    delta = model_precision - rules_precision
    return {
        "eligible": len(frame),
        "accounts": len(accounts),
        "positive_labels": int(y.sum()),
        "model_K": int(model_selected.sum()),
        "rules_K": int(rules_selected.sum()),
        "model_precision_at_K": model_precision,
        "rules_precision_at_K": rules_precision,
        "model_positive_labels_captured": int(y[model_selected].sum()),
        "rules_positive_labels_captured": int(y[rules_selected].sum()),
        "captured_difference": int(y[model_selected].sum() - y[rules_selected].sum()),
        "precision_difference": delta,
        "precision_difference_95pct_account_cluster_interval": np.quantile(
            differences, [0.025, 0.975]
        ).tolist(),
        "observed_result": "wins" if delta > 0 else ("loses" if delta < 0 else "ties"),
        "uncertainty_method": (
            "paired account-cluster bootstrap, conditional on frozen queues; no model refit"
        ),
    }


def train_pipeline(C: float):
    numeric = Pipeline(
        [
            (
                "impute",
                SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
            ),
            ("scale", StandardScaler()),
        ]
    )
    preprocessing = ColumnTransformer(
        [
            ("numeric", numeric, list(NUMERIC)),
            (
                "categorical",
                OneHotEncoder(handle_unknown="ignore", sparse_output=False),
                list(CATEGORICAL),
            ),
        ]
    )
    return Pipeline(
        [
            ("preprocess", preprocessing),
            ("model", LogisticRegression(C=C, solver="liblinear", random_state=42, max_iter=1000)),
        ]
    )


def _labels(root, ids):
    labels = pd.read_parquet(
        root / "labels.parquet",
        columns=["lead_id", "converted_within_90_days"],
        filters=[("lead_id", "in", ids.tolist())],
    ).set_index("lead_id")
    if labels.index.duplicated().any() or not ids.isin(labels.index).all():
        raise ValueError("Labels do not match unique snapshot identities")
    return labels.loc[ids, "converted_within_90_days"].astype(int).to_numpy()


def run(root: Path, output: Path) -> dict:
    protocol = json.loads(Path("config/leadforge_protocol.json").read_text())
    pin = json.loads(Path("config/leadforge_bundle_pin.json").read_text())
    verify_bundle(root, pin)
    if (
        pin["protocol_sha256"]
        != hashlib.sha256(Path("config/leadforge_protocol.json").read_bytes()).hexdigest()
    ):
        raise ValueError("Protocol changed after bundle generation")
    capacity = protocol["capacity_fraction"]
    frame, cutoff_checks = load_snapshots(root)
    split = chronological_split(frame, protocol)
    train, validation, test = (split[key] for key in ("train", "validation", "test"))
    train_y, validation_y = _labels(root, train.lead_id), _labels(root, validation.lead_id)
    candidates = []
    for C in protocol["candidate_C"]:
        pipeline = train_pipeline(C)
        pipeline.fit(model_frame(train), train_y)
        _, chosen = ranks(
            validation, pipeline.predict_proba(model_frame(validation))[:, 1], capacity
        )
        candidates.append((precision(validation_y, chosen), -C, pipeline))
    validation_precision, negative_C, fitted = max(candidates, key=lambda item: item[:2])
    transformed = fitted.named_steps["preprocess"].transform(model_frame(test))
    names = fitted.named_steps["preprocess"].get_feature_names_out().tolist()
    coefficients = fitted.named_steps["model"].coef_[0]
    model_score = fitted.predict_proba(model_frame(test))[:, 1]
    rules_score = baseline(test, protocol)
    model_rank, model_selected = ranks(test, model_score, capacity)
    rules_rank, rules_selected = ranks(test, rules_score, capacity)
    model = {
        "algorithm": "logistic_regression",
        "C": -negative_C,
        "feature_allowlist": list(FEATURES),
        "transformed_feature_names": names,
        "coefficients": coefficients.tolist(),
        "intercept": fitted.named_steps["model"].intercept_.tolist(),
        "numeric_imputer": fitted.named_steps["preprocess"]
        .named_transformers_["numeric"]
        .named_steps["impute"]
        .statistics_.tolist(),
        "numeric_mean": fitted.named_steps["preprocess"]
        .named_transformers_["numeric"]
        .named_steps["scale"]
        .mean_.tolist(),
        "numeric_scale": fitted.named_steps["preprocess"]
        .named_transformers_["numeric"]
        .named_steps["scale"]
        .scale_.tolist(),
        "categorical_levels": [
            category.tolist()
            for category in fitted.named_steps["preprocess"]
            .named_transformers_["categorical"]
            .categories_
        ],
        "validation_precision_at_K": validation_precision,
        "refit_after_validation": False,
    }
    freeze = {
        "bundle_digest": pin["bundle_digest"],
        "protocol": protocol,
        "model": model,
        "model_version": digest_json(model),
        "cutoff_checks": cutoff_checks,
    }
    run_id = digest_json(freeze)
    destination = output / run_id
    if destination.exists():
        raise ValueError(
            "Frozen run already exists; reuse it rather than overwriting holdout results"
        )
    destination.mkdir(parents=True)
    # Persist ranking policy and fitted model BEFORE reading any holdout labels.
    (destination / "freeze.json").write_text(
        json.dumps(freeze, indent=2, sort_keys=True, allow_nan=False)
    )
    (destination / "model.json").write_text(
        json.dumps(model, indent=2, sort_keys=True, allow_nan=False)
    )
    test_y = _labels(root, test.lead_id)
    overall = comparison(test, test_y, model_selected, rules_selected, protocol)
    cohorts = []
    for cohort in sorted(test.cohort.unique()):
        mask = (test.cohort == cohort).to_numpy()
        cohorts.append(
            {
                "cohort": cohort,
                **comparison(
                    test.loc[mask],
                    test_y[mask],
                    model_selected[mask],
                    rules_selected[mask],
                    protocol,
                ),
            }
        )
    overlaps = {
        name: len(set(test.account_id) & set(part.account_id))
        for name, part in (("train", train), ("validation", validation))
    }
    unseen = ~test.account_id.isin(set(train.account_id) | set(validation.account_id)).to_numpy()
    sensitivity = None
    if unseen.any():
        _, model_unseen = ranks(test.loc[unseen], model_score[unseen], capacity)
        _, rules_unseen = ranks(test.loc[unseen], rules_score[unseen], capacity)
        sensitivity = comparison(
            test.loc[unseen], test_y[unseen], model_unseen, rules_unseen, protocol
        )
    report = {
        "run_id": run_id,
        "bundle_digest": pin["bundle_digest"],
        "model_version": freeze["model_version"],
        "evidence": "simulated ranking and workflow evidence; no real conversion lift",
        "task": protocol["task_claim"],
        "status_at_day30_available": False,
        "eligibility_note": (
            "Cannot reliably exclude already-closed leads; ranks the 90-day label, "
            "not future-only conversion after day 30"
        ),
        "overall": overall,
        "cohorts": cohorts,
        "account_overlap_test_with": overlaps,
        "unseen_account_sensitivity": sensitivity,
        "split_counts": {key: len(value) for key, value in split.items()},
        "embargoed_rows": len(frame) - sum(len(value) for value in split.values()),
        "train_labels_mature_at": (train.lead_created_at.max() + pd.Timedelta(days=90)).isoformat(),
        "validation_first_score_at": validation.score_at.min().isoformat(),
        "validation_labels_mature_at": (
            validation.lead_created_at.max() + pd.Timedelta(days=90)
        ).isoformat(),
        "test_first_score_at": test.score_at.min().isoformat(),
        "cutoff_checks": cutoff_checks,
        "limitations": [
            "one derived seed/tier",
            "no prospective pilot",
            "shared accounts across dates; clustered interval and "
            "unseen-account sensitivity reported",
            "conditional sampling interval excludes training/generator uncertainty",
            "score is not a calibrated conversion probability",
        ],
    }
    snapshots = []
    for position, (_, row) in enumerate(test.iterrows()):
        raw_features = {name: (None if pd.isna(row[name]) else row[name]) for name in FEATURES}
        contribution = transformed[position] * coefficients
        evidence = [
            {"feature": names[index], "log_odds_contribution": float(contribution[index])}
            for index in np.argsort(-np.abs(contribution))[:5]
        ]
        snapshots.append(
            {
                "lead_id": row.lead_id,
                "account_id": row.account_id,
                "contact_id": row.contact_id,
                "source_row": int(row.source_row),
                "cohort": row.cohort,
                "score_at": row.score_at.isoformat(),
                "created_at": row.lead_created_at.isoformat(),
                "model_score": float(model_score[position]),
                "rules_score": float(rules_score[position]),
                "model_rank": int(model_rank[position]),
                "rules_rank": int(rules_rank[position]),
                "model_selected": bool(model_selected[position]),
                "rules_selected": bool(rules_selected[position]),
                "features": raw_features,
                "missing_fields": [key for key, value in raw_features.items() if value is None],
                "account": {
                    "company_name": None if pd.isna(row.company_name) else row.company_name
                },
                "contact": {"job_title": None if pd.isna(row.job_title) else row.job_title},
                "identity_consistent": bool(row.identity_consistent),
                "score_evidence": evidence,
            }
        )
    artifact = {"run_id": run_id, "freeze": freeze, "report": report, "snapshots": snapshots}
    artifact["artifact_digest"] = digest_json(artifact)
    (destination / "artifact.json").write_text(
        json.dumps(artifact, indent=2, sort_keys=True, allow_nan=False)
    )
    (destination / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    )
    (output / "latest.json").write_text(json.dumps({"run_id": run_id}))
    return report
