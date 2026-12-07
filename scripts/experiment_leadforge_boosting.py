"""Exploratory boosted-tree comparison on the frozen LeadForge run-1 populations."""

from pathlib import Path

import joblib
from evaluate_leadforge_paired import (
    M4_PROTOCOL,
    M5,
    M5_PROTOCOL,
    input_paths,
    original_labels,
    read_json,
    require,
    world_data,
)
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.pipeline import Pipeline

from gtm_engine.prioritization.data import digest_json, load_snapshots, model_frame
from gtm_engine.prioritization.evaluate import (
    baseline,
    comparison,
    precision,
    ranks,
    train_pipeline,
)
from gtm_engine.prioritization.timing import actionable, calendar_subset, require_mature, write_json
from gtm_engine.prioritization.timing_data import file_hash

PAIRED = Path("artifacts/leadforge-paired/run-01")
OUTPUT = Path("artifacts/leadforge-paired/run-01-boosting.json")
GRID = [(leaves, iterations) for leaves in (7, 15) for iterations in (75, 150)]


def tune(train, train_y, valid, valid_y, fraction):
    candidates = []
    for leaves, iterations in GRID:
        tree = Pipeline(
            [
                ("preprocess", train_pipeline(1).named_steps["preprocess"]),
                (
                    "model",
                    HistGradientBoostingClassifier(
                        max_leaf_nodes=leaves,
                        max_iter=iterations,
                        learning_rate=0.05,
                        min_samples_leaf=30,
                        l2_regularization=1,
                        early_stopping=False,
                        random_state=42,
                    ),
                ),
            ]
        )
        tree.fit(model_frame(train), train_y)
        _, chosen = ranks(valid, tree.predict_proba(model_frame(valid))[:, 1], fraction)
        candidates.append((precision(valid_y, chosen), leaves, iterations, tree))
    return max(candidates, key=lambda item: (item[0], -item[1], -item[2])), [
        {"validation_precision": score, "max_leaf_nodes": leaves, "max_iter": iterations}
        for score, leaves, iterations, _ in candidates
    ]


def evaluate(frame, labels, scores, fraction, config, frozen, monthly=None):
    selected = {}
    for name, values in scores.items():
        order, mask = ranks(frame, values, fraction)
        selected[name] = mask if monthly is None else order <= frame.cohort.map(monthly).to_numpy()
    control = comparison(frame, labels, selected["logistic"], selected["rules"], config)
    require(
        all(control[key] == frozen[key] for key in control if key in frozen),
        "Frozen logistic and rules comparison did not reproduce",
    )
    return {
        "logistic_vs_rules": control,
        "boosted_vs_logistic": comparison(
            frame, labels, selected["boosted"], selected["logistic"], config
        ),
        "boosted_vs_rules": comparison(
            frame, labels, selected["boosted"], selected["rules"], config
        ),
    }


def main():
    config, protocol = read_json(M4_PROTOCOL), read_json(M5_PROTOCOL)
    freeze, timing = read_json(M5 / "freeze.json"), read_json(M5 / "report.json")
    paired = read_json(PAIRED / "report.json")
    require(
        freeze["protocol"] == protocol and digest_json(freeze) == timing["freeze_digest"],
        "Run 1 protocol mismatch",
    )
    require(
        file_hash(M4_PROTOCOL) == protocol["baseline_protocol_sha256"], "Rules protocol mismatch"
    )
    _, files = input_paths(M5, M5_PROTOCOL)
    origin, development_events = world_data(
        M5, "development", freeze["development_bundle"], protocol, files
    )
    _, holdout_events = world_data(M5, "holdout", timing["holdout_bundle"], protocol, files)
    fraction, horizon = protocol["primary_capacity"], protocol["label_window_days"]
    report = {
        "run": 1,
        "seeds": [protocol[world]["seed"] for world in ("development", "holdout")],
        "source_report_sha256": file_hash(PAIRED / "report.json"),
        "caveat": "Exploratory comparison on a previously inspected simulated holdout.",
        "comparisons": {},
    }
    for day, benchmark in [(14, "M5"), (30, "M5"), (30, "M4")]:
        development, _ = load_snapshots(M5 / "development", day)
        holdout, checks = load_snapshots(M5 / "holdout", day)
        require(checks == timing["results"][str(day)]["cutoff_checks"], "Holdout cutoff mismatch")
        require(not set(development.account_id) & set(holdout.account_id), "Account overlap")
        train, valid = [
            calendar_subset(development, origin, protocol[f"{split}_creation_days"])
            for split in ("train", "validation")
        ]
        train_maturity = require_mature(train, valid, horizon)
        holdout_maturity = require_mature(valid, holdout, horizon)
        if benchmark == "M5":
            train, valid = [
                actionable(
                    frame,
                    development_events[development_events.lead_id.isin(frame.lead_id)],
                    horizon,
                )[0]
                for frame in (train, valid)
            ]
            train_y, valid_y = train.actionable_label, valid.actionable_label
            model_path = M5 / f"day-{day}-model.joblib"
            reference = freeze["validation"][str(day)]
            require(
                file_hash(model_path) == reference["model_sha256"],
                "Frozen logistic digest mismatch",
            )
            logistic = joblib.load(model_path)
            published = paired["milestone_5"][str(day)]
            expected = next(
                row for row in published["frozen"]["capacities"] if row["capacity"] == fraction
            )
        else:
            train_y = original_labels(train, development_events, horizon)
            valid_y = original_labels(valid, development_events, horizon)
            published = paired["milestone_4_shared_population_rerun"]
            logistic = train_pipeline(published["selected_C"]).fit(model_frame(train), train_y)
            expected = published["comparison"]
        _, valid_mask = ranks(valid, logistic.predict_proba(model_frame(valid))[:, 1], fraction)
        logistic_validation = precision(valid_y, valid_mask)
        expected_validation = (
            reference["model_precision"] if benchmark == "M5" else published["validation_precision"]
        )
        require(logistic_validation == expected_validation, "Frozen validation precision mismatch")
        (score, leaves, iterations, tree), trials = tune(train, train_y, valid, valid_y, fraction)
        if benchmark == "M5":
            holdout, _ = actionable(holdout, holdout_events, horizon)
            labels = holdout.actionable_label
        else:
            labels = original_labels(holdout, holdout_events, horizon)
        scores = {
            "boosted": tree.predict_proba(model_frame(holdout))[:, 1],
            "logistic": logistic.predict_proba(model_frame(holdout))[:, 1],
            "rules": baseline(holdout, config),
        }
        comparisons = {
            "monthly_20_percent": evaluate(holdout, labels, scores, fraction, config, expected)
        }
        if benchmark == "M5":
            comparisons["equal_monthly_slots"] = evaluate(
                holdout,
                labels,
                scores,
                fraction,
                config,
                published["equal_monthly_slots"],
                paired["equal_monthly_slots"],
            )
        report["comparisons"][f"{benchmark}_day_{day}"] = {
            "selected_parameters": {"max_leaf_nodes": leaves, "max_iter": iterations},
            "boosted_validation_precision": score,
            "logistic_validation_precision": logistic_validation,
            "validation_trials": trials,
            "train_to_validation": train_maturity,
            "validation_to_holdout": holdout_maturity,
            **comparisons,
        }
    write_json(OUTPUT, report)


if __name__ == "__main__":
    main()
