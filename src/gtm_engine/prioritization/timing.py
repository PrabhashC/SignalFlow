"""Compare actionable LeadForge queues across scoring days and capacities."""

import json
from pathlib import Path

import joblib
import pandas as pd

from gtm_engine.prioritization.data import (
    FEATURES,
    FORBIDDEN,
    digest_json,
    load_snapshots,
    model_frame,
)
from gtm_engine.prioritization.evaluate import (
    baseline,
    comparison,
    precision,
    ranks,
    train_pipeline,
)
from gtm_engine.prioritization.timing_data import file_hash, generate_world


def actionable(frame: pd.DataFrame, events: pd.DataFrame, label_window: int):
    if (
        events.lead_id.duplicated().any()
        or not events.lead_id.isin(frame.lead_id).all()
        or not events.outcome.isin(["closed_won", "closed_lost"]).all()
    ):
        raise ValueError("Invalid terminal event identities or outcomes")
    outcomes = events.set_index("lead_id")
    closed = frame.lead_id.map(pd.to_datetime(outcomes.closed_at, utc=True, errors="raise"))
    horizon = frame.lead_created_at + pd.Timedelta(days=label_window)
    if (
        closed.notna().sum() != len(events)
        or (closed.notna() & ~closed.between(frame.lead_created_at, horizon)).any()
    ):
        raise ValueError("Terminal event outside observed label window")
    outcome = frame.lead_id.map(outcomes.outcome)
    excluded = closed.le(frame.score_at)
    positives = outcome.eq("closed_won") & closed.gt(frame.score_at) & closed.le(horizon)
    eligible = frame.loc[~excluded].copy()
    eligible["actionable_label"] = positives.loc[~excluded]
    eligible["days_to_conversion"] = (closed - frame.score_at).dt.days.where(positives)
    return eligible, {
        "total": len(frame),
        "excluded_closed_won": int((excluded & outcome.eq("closed_won")).sum()),
        "excluded_closed_lost": int((excluded & outcome.eq("closed_lost")).sum()),
    }


def calendar_subset(frame, origin, window):
    days = (frame.lead_created_at - origin).dt.days
    return frame.loc[days.between(*window)]


def require_mature(previous, following, label_window):
    mature = previous.lead_created_at.max() + pd.Timedelta(days=label_window)
    first_score = following.score_at.min()
    if pd.isna(mature) or pd.isna(first_score) or mature >= first_score:
        raise ValueError("Labels have not matured before the next scoring period")
    return {"last_label_maturity": mature.isoformat(), "first_score": first_score.isoformat()}


def measure(frame, model_scores, rules_scores, fraction, baseline_config):
    _, model = ranks(frame, model_scores, fraction)
    _, rules = ranks(frame, rules_scores, fraction)
    labels = frame.actionable_label
    result = comparison(frame, labels, model, rules, baseline_config)
    result["capacity"] = fraction
    for name, selected in (("model", model), ("rules", rules)):
        times = frame.loc[selected, "days_to_conversion"].dropna()
        result[f"{name}_days_from_score_to_conversion"] = {
            "n": len(times),
            "median": float(times.median()) if len(times) else None,
            "mean": float(times.mean()) if len(times) else None,
        }
    return result


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")


def run(output: Path, protocol_path: Path, baseline_path: Path) -> dict:
    protocol = json.loads(protocol_path.read_text())
    baseline_config = json.loads(baseline_path.read_text())
    if file_hash(baseline_path) != protocol["baseline_protocol_sha256"]:
        raise ValueError("Rules benchmark differs from the frozen baseline protocol")
    if set(FEATURES) & (FORBIDDEN | {"actionable_label", "days_to_conversion", "outcome"}):
        raise ValueError("Forbidden scoring feature")
    output.mkdir(parents=True, exist_ok=False)
    development = output / "development"
    dev_manifest = generate_world(development, protocol, "development")
    origin = pd.Timestamp(dev_manifest["origin"])
    events = pd.read_parquet(development / "terminal_events.parquet")
    label_window = protocol["label_window_days"]
    primary_capacity = protocol["primary_capacity"]
    models, validation, last_validation = {}, {}, {}
    for day in protocol["scoring_days"]:
        frame, _ = load_snapshots(development, day)
        train_source = calendar_subset(frame, origin, protocol["train_creation_days"])
        valid_source = calendar_subset(frame, origin, protocol["validation_creation_days"])
        train, _ = actionable(
            train_source, events[events.lead_id.isin(train_source.lead_id)], label_window
        )
        valid, _ = actionable(
            valid_source, events[events.lead_id.isin(valid_source.lead_id)], label_window
        )
        maturity = require_mature(train_source, valid_source, label_window)
        candidates = []
        for c_value in baseline_config["candidate_C"]:
            model = train_pipeline(c_value)
            model.fit(model_frame(train), train.actionable_label)
            _, selected = ranks(
                valid, model.predict_proba(model_frame(valid))[:, 1], primary_capacity
            )
            candidates.append((precision(valid.actionable_label, selected), -c_value, model))
        score, negative_c, models[day] = max(candidates, key=lambda item: item[:2])
        model_file = output / f"day-{day}-model.joblib"
        joblib.dump(models[day], model_file)
        validation[day] = {
            "C": -negative_c,
            "model_precision": score,
            "model_sha256": file_hash(model_file),
            "train_eligible": len(train),
            "validation_eligible": len(valid),
            "train_to_validation": maturity,
        }
        last_validation[day] = valid_source
    primary_day = max(validation, key=lambda day: (validation[day]["model_precision"], -day))
    freeze = {
        "protocol": protocol,
        "feature_allowlist": list(FEATURES),
        "development_bundle": dev_manifest,
        "validation": validation,
        "primary_day": primary_day,
    }
    write_json(output / "freeze.json", freeze)

    # Generate the independent test simulation only after persisting the validation decision.
    holdout = output / "holdout"
    test_manifest = generate_world(holdout, protocol, "holdout")
    events = pd.read_parquet(holdout / "terminal_events.parquet")
    results = {}
    for day, model in models.items():
        source, checks = load_snapshots(holdout, day)
        if set(source.account_id) & set(last_validation[day].account_id):
            raise ValueError("Account identities overlap development and holdout")
        maturity = require_mature(last_validation[day], source, label_window)
        frame, pool = actionable(source, events, label_window)
        model_scores = model.predict_proba(model_frame(frame))[:, 1]
        rules_scores = baseline(frame, baseline_config)
        results[day] = {
            "pool": pool,
            "eligible": len(frame),
            "eligible_accounts": int(frame.account_id.nunique()),
            "eligible_cohorts": frame.groupby("cohort").size().to_dict(),
            "eligible_conversion_rate": float(frame.actionable_label.mean()),
            "cutoff_checks": checks,
            "validation_to_holdout": maturity,
            "capacities": [
                measure(frame, model_scores, rules_scores, fraction, baseline_config)
                for fraction in protocol["capacities"]
            ],
        }
    report = {
        "experiment": protocol["version"],
        "freeze_digest": digest_json(freeze),
        "holdout_bundle": test_manifest,
        "primary_day_selected_on_validation": primary_day,
        "reference_day": protocol["reference_day"],
        "primary_capacity": primary_capacity,
        "results": results,
    }
    write_json(output / "report.json", report)
    return report
