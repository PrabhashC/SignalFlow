"""Reproduce the eight preselected paired LeadForge runs."""

import argparse
import json
import math
from pathlib import Path
from statistics import median

import joblib
import pandas as pd

from gtm_engine.prioritization.data import FEATURES, digest_json, load_snapshots, model_frame
from gtm_engine.prioritization.demo import current_run
from gtm_engine.prioritization.evaluate import (
    baseline,
    comparison,
    precision,
    ranks,
    train_pipeline,
)
from gtm_engine.prioritization.timing import actionable, calendar_subset, require_mature, write_json
from gtm_engine.prioritization.timing import run as run_timing
from gtm_engine.prioritization.timing_data import TABLE_COLUMNS, file_hash

M5 = Path("artifacts/leadforge-timing/v1")
M4 = Path("artifacts/leadforge")
M4_PROTOCOL = Path("config/leadforge_protocol.json")
M5_PROTOCOL = Path("config/leadforge_timing_protocol.json")
PAIRED = Path("artifacts/leadforge-paired")
SEED_PLAN = Path("config/leadforge_paired_seeds.json")
M4_PIN = Path("config/leadforge_bundle_pin.json")


def read_json(path):
    return json.loads(path.read_text())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def input_paths(m5, timing_path):
    latest = M4 / "latest.json"
    require(latest.is_file(), f"Required saved artifact missing: {latest}")
    root = M4 / read_json(latest)["run_id"]
    relative_files = [f"tables/{table}.parquet" for table in TABLE_COLUMNS]
    relative_files.append("terminal_events.parquet")
    paths = [
        M4_PROTOCOL,
        timing_path,
        M4_PIN,
        root / "freeze.json",
        root / "report.json",
        root / "artifact.json",
        m5 / "freeze.json",
        m5 / "report.json",
        m5 / "day-14-model.joblib",
        m5 / "day-30-model.joblib",
        *(m5 / world / file for world in ("development", "holdout") for file in relative_files),
    ]
    missing = [str(path) for path in paths if not path.is_file()]
    require(not missing, "Required saved artifacts missing: " + ", ".join(missing))
    return root, relative_files


def world_data(m5, world, manifest, protocol, expected_files):
    root = m5 / world
    require(
        set(manifest["files"]) == set(expected_files)
        and all(file_hash(root / name) == value for name, value in manifest["files"].items()),
        f"{world} files do not match the frozen fingerprints",
    )
    require(manifest["protocol_digest"] == digest_json(protocol), f"{world} protocol mismatch")
    origin = pd.Timestamp(manifest["origin"])
    config = protocol[world]
    for table in ("accounts", "contacts", "leads"):
        rows = pd.read_parquet(root / "tables" / f"{table}.parquet")
        require(len(rows) == config[table], f"{world} {table} count differs from frozen protocol")
    starts = pd.to_datetime(rows.lead_created_at, utc=True)
    days = (starts - origin).dt.days
    require(
        (days.min(), days.max())
        == (config["first_acquisition_day"], config["last_acquisition_day"]),
        f"{world} acquisition boundaries differ from frozen protocol",
    )
    events = pd.read_parquet(root / "terminal_events.parquet")
    require(
        events.outcome.value_counts().to_dict() == manifest["terminal_counts"],
        f"{world} terminal counts differ from frozen manifest",
    )
    return origin, events


def months(frame, fraction):
    return {
        month: math.ceil(count * fraction) for month, count in frame.cohort.value_counts().items()
    }


def with_lead_time(result, frame, model, rules):
    for name, selected in (("model", model), ("rules", rules)):
        times = frame.loc[selected, "days_to_conversion"].dropna()
        result[f"{name}_days_from_score_to_conversion"] = {
            "n": len(times),
            "median": float(times.median()) if len(times) else None,
            "mean": float(times.mean()) if len(times) else None,
        }
    return result


def compare_frozen(m5, day, dev, holdout, events, baseline_config, protocol, freeze, report, equal):
    frozen = freeze["validation"][str(day)]
    model_file = m5 / f"day-{day}-model.joblib"
    require(
        file_hash(model_file) == frozen["model_sha256"],
        f"Day {day} fitted model fingerprint mismatch",
    )
    model = joblib.load(model_file)
    frame, pool = actionable(holdout, events, protocol["label_window_days"])
    published = report["results"][str(day)]
    validation = require_mature(dev["validation"], holdout, protocol["label_window_days"])
    require(
        validation == published["validation_to_holdout"]
        and pool == published["pool"]
        and len(frame) == published["eligible"]
        and frame.account_id.nunique() == published["eligible_accounts"]
        and frame.groupby("cohort").size().to_dict() == published["eligible_cohorts"]
        and float(frame.actionable_label.mean()) == published["eligible_conversion_rate"],
        f"Day {day} holdout disagrees with Milestone 5",
    )
    scores = model.predict_proba(model_frame(frame))[:, 1], baseline(frame, baseline_config)
    for expected in published["capacities"]:
        fraction = expected["capacity"]
        _, model_mask = ranks(frame, scores[0], fraction)
        _, rules_mask = ranks(frame, scores[1], fraction)
        recovered = comparison(
            frame, frame.actionable_label, model_mask, rules_mask, baseline_config
        )
        recovered["capacity"] = fraction
        require(
            with_lead_time(recovered, frame, model_mask, rules_mask) == expected,
            f"Day {day} {fraction:.0%} rankings do not reproduce the frozen report",
        )
    model_rank, _ = ranks(frame, scores[0], protocol["primary_capacity"])
    rules_rank, _ = ranks(frame, scores[1], protocol["primary_capacity"])
    limits = frame.cohort.map(equal).to_numpy()
    selected_model, selected_rules = model_rank <= limits, rules_rank <= limits
    for selected in (selected_model, selected_rules):
        counts = frame.loc[selected].groupby("cohort").size().reindex(equal, fill_value=0)
        require(counts.to_dict() == equal, f"Day {day} fixed monthly slots are inconsistent")
    result = comparison(
        frame, frame.actionable_label, selected_model, selected_rules, baseline_config
    )
    return with_lead_time(result, frame, selected_model, selected_rules)


def original_labels(frame, events, horizon):
    terminal = events.set_index("lead_id")
    won = frame.lead_id.map(terminal.outcome).eq("closed_won")
    when = pd.to_datetime(frame.lead_id.map(terminal.closed_at), utc=True)
    return (
        won
        & when.between(frame.lead_created_at, frame.lead_created_at + pd.Timedelta(days=horizon))
    ).to_numpy()


def rerun_m4(train, valid, holdout, dev_events, test_events, protocol):
    horizon = protocol["label_window_days"]
    budget = protocol["capacity_fraction"]
    train_y = original_labels(train, dev_events, horizon)
    valid_y = original_labels(valid, dev_events, horizon)
    trials = []
    for value in protocol["candidate_C"]:
        model = train_pipeline(value)
        model.fit(model_frame(train), train_y)
        _, selected = ranks(valid, model.predict_proba(model_frame(valid))[:, 1], budget)
        trials.append((precision(valid_y, selected), -value, model))
    score, negative_c, model = max(trials, key=lambda trial: trial[:2])
    _, model_selected = ranks(holdout, model.predict_proba(model_frame(holdout))[:, 1], budget)
    _, rules_selected = ranks(holdout, baseline(holdout, protocol), budget)
    outcome = original_labels(holdout, test_events, horizon)
    return {
        "selected_C": -negative_c,
        "validation_precision": score,
        "train_positive_labels": int(train_y.sum()),
        "validation_positive_labels": int(valid_y.sum()),
        "comparison": comparison(holdout, outcome, model_selected, rules_selected, protocol),
        "monthly_slots": months(holdout, budget),
    }


def compact(result):
    return {
        "slots_per_queue": result["model_K"],
        **{
            key: result[key]
            for key in (
                "model_positive_labels_captured",
                "rules_positive_labels_captured",
                "model_precision_at_K",
                "rules_precision_at_K",
                "captured_difference",
                "precision_difference",
                "precision_difference_95pct_account_cluster_interval",
                "observed_result",
            )
        },
    }


def run(run_number, seeds, m5, timing_path):
    root, expected_files = input_paths(m5, timing_path)
    original = read_json(root / "report.json")
    original_freeze = read_json(root / "freeze.json")
    baseline_config = read_json(M4_PROTOCOL)
    timing = read_json(timing_path)
    freeze, report = read_json(m5 / "freeze.json"), read_json(m5 / "report.json")
    historical = current_run()
    require(
        original == historical["report"]
        and original_freeze == historical["freeze"]
        and original_freeze["protocol"] == baseline_config
        and file_hash(M4_PROTOCOL) == read_json(M4_PIN)["protocol_sha256"]
        and historical["freeze"]["bundle_digest"] == read_json(M4_PIN)["bundle_digest"],
        "Historical Milestone 4 report or protocol differs from the frozen artifact",
    )
    require(
        freeze["protocol"] == timing
        and digest_json(freeze) == report["freeze_digest"]
        and file_hash(M4_PROTOCOL) == timing["baseline_protocol_sha256"]
        and list(FEATURES)
        == freeze["feature_allowlist"]
        == original_freeze["model"]["feature_allowlist"]
        and report["primary_capacity"]
        == timing["primary_capacity"]
        == baseline_config["capacity_fraction"]
        and freeze["primary_day"] == report["primary_day_selected_on_validation"],
        "Milestone 5 freeze, baseline or feature allowlist mismatch",
    )
    dev_manifest, test_manifest = freeze["development_bundle"], report["holdout_bundle"]
    origin, dev_events = world_data(m5, "development", dev_manifest, timing, expected_files)
    test_origin, test_events = world_data(m5, "holdout", test_manifest, timing, expected_files)
    require(origin == test_origin, "Saved populations use different calendar origins")
    horizon = timing["label_window_days"]
    require(
        (timing["development"]["seed"], timing["holdout"]["seed"]) == tuple(seeds)
        and timing["scoring_days"] == [14, 30]
        and baseline_config["snapshot_day"] == 30
        and baseline_config["label_window_days"] == horizon == 90,
        "Unexpected preselected seeds, score cutoffs or outcome window",
    )
    holdouts, dev, eligible, checks, cohorts = {}, {}, {}, {}, {}
    for day in timing["scoring_days"]:
        development, _ = load_snapshots(m5 / "development", day)
        holdout, cutoff_checks = load_snapshots(m5 / "holdout", day)
        require(
            cutoff_checks == report["results"][str(day)]["cutoff_checks"],
            "Feature cutoff differs from freeze",
        )
        require(
            not set(development.account_id) & set(holdout.account_id),
            "Development/holdout account overlap",
        )
        actionable(development, dev_events, horizon)  # Validate the entire terminal ledger.
        dev[day] = {
            split: calendar_subset(development, origin, timing[f"{split}_creation_days"])
            for split in ("train", "validation")
        }
        validation = freeze["validation"][str(day)]
        require(
            require_mature(dev[day]["train"], dev[day]["validation"], horizon)
            == validation["train_to_validation"],
            f"Day {day} development label maturity mismatch",
        )
        cohorts[day] = {}
        for split, frame in dev[day].items():
            offsets = (frame.lead_created_at - origin).dt.days
            require(
                [offsets.min(), offsets.max()] == timing[f"{split}_creation_days"],
                f"{split} boundaries do not match the frozen cohort calendar",
            )
            subset, _ = actionable(
                frame, dev_events[dev_events.lead_id.isin(frame.lead_id)], horizon
            )
            require(
                len(subset) == validation[f"{split}_eligible"],
                "Frozen development eligible count mismatch",
            )
            cohorts[day][split] = {
                "leads": len(frame),
                "first_created": frame.lead_created_at.min().isoformat(),
                "last_created": frame.lead_created_at.max().isoformat(),
                "lead_identity_digest": digest_json(frame.lead_id.tolist()),
            }
        holdouts[day], checks[day] = holdout, cutoff_checks
        eligible[day], _ = actionable(holdout, test_events, horizon)
    for split in ("train", "validation"):
        require(cohorts[14][split] == cohorts[30][split], f"{split} cohorts differ by cutoff")
    require(
        holdouts[14].lead_id.equals(holdouts[30].lead_id),
        "Underlying holdout row identities or order changed between cutoff snapshots",
    )
    removed = set(eligible[14].lead_id) - set(eligible[30].lead_id)
    require(
        set(eligible[30].lead_id) <= set(eligible[14].lead_id), "Day 30 eligible set is not nested"
    )
    between = test_events.merge(
        holdouts[14][["lead_id", "score_at"]], on="lead_id", validate="one_to_one"
    )
    changed = between.loc[
        between.closed_at.gt(between.score_at)
        & between.closed_at.le(between.score_at + pd.Timedelta(days=16))
    ]
    require(set(changed.lead_id) == removed, "Day-14 to day-30 eligibility does not reconcile")
    won = int(changed.outcome.eq("closed_won").sum())
    lost = int(changed.outcome.eq("closed_lost").sum())
    require(len(eligible[14]) - won - lost == len(eligible[30]), "Closure counts do not reconcile")
    scheduled = {day: months(frame, timing["primary_capacity"]) for day, frame in eligible.items()}
    equal = {
        month: min(scheduled[14].get(month, 0), scheduled[30].get(month, 0))
        for month in sorted(scheduled[14].keys() | scheduled[30].keys())
    }
    timing_results = {}
    for day in timing["scoring_days"]:
        fixed = compare_frozen(
            m5,
            day,
            dev[day],
            holdouts[day],
            test_events,
            baseline_config,
            timing,
            freeze,
            report,
            equal,
        )
        timing_results[str(day)] = {
            "frozen": report["results"][str(day)],
            "equal_monthly_slots": fixed,
        }
    rerun = rerun_m4(
        dev[30]["train"],
        dev[30]["validation"],
        holdouts[30],
        dev_events,
        test_events,
        baseline_config,
    )
    row = {
        "run": run_number,
        "development_seed": seeds[0],
        "holdout_seed": seeds[1],
        "validation_selected_day": freeze["primary_day"],
        "eligibility": {
            "milestone_4_day_30": len(holdouts[30]),
            "milestone_5_day_14": len(eligible[14]),
            "closed_won_between_cutoffs": won,
            "closed_lost_between_cutoffs": lost,
            "milestone_5_day_30": len(eligible[30]),
        },
        "milestone_4_day_30_at_20_percent": compact(rerun["comparison"]),
        "milestone_5": {
            day: {
                "at_20_percent": compact(
                    next(c for c in result["frozen"]["capacities"] if c["capacity"] == 0.2)
                ),
                "at_equal_monthly_slots": compact(result["equal_monthly_slots"]),
            }
            for day, result in timing_results.items()
        },
    }
    day_30_pool = timing_results["30"]["frozen"]["pool"]
    m4_total = rerun["comparison"]["positive_labels"]
    m5_total = int(eligible[30].actionable_label.sum())
    require(
        m4_total == m5_total + day_30_pool["excluded_closed_won"],
        "The day-30 label difference does not reconcile to wins by scoring time",
    )
    evidence = {
        "day_30_outcome_reconciliation": {
            "milestone_4_total_positives": m4_total,
            "wins_by_scoring_excluded_by_milestone_5": day_30_pool["excluded_closed_won"],
            "milestone_5_future_positives": m5_total,
        },
        "source_files": {
            str(path): file_hash(path)
            for path in (
                M4_PROTOCOL,
                timing_path,
                root / "report.json",
                root / "freeze.json",
                m5 / "report.json",
                m5 / "freeze.json",
            )
        },
        "development_bundle": dev_manifest,
        "holdout_bundle": test_manifest,
        "holdout_cohorts": holdouts[30].groupby("cohort").size().to_dict(),
        "holdout_lead_identity_digest": digest_json(holdouts[30].lead_id.tolist()),
        "development_cohorts": cohorts,
        "feature_cutoffs": checks,
        "day_30_train_to_validation": require_mature(
            dev[30]["train"], dev[30]["validation"], horizon
        ),
        "day_30_validation_to_holdout": require_mature(
            dev[30]["validation"], holdouts[30], horizon
        ),
        "day_30_protocols": {
            "milestone_4": (
                "All snapshot leads. A win by day 90, including wins at or before scoring, "
                "is positive."
            ),
            "milestone_5": (
                "Only leads still open at scoring. A win strictly after scoring through day 90 "
                "is positive."
            ),
        },
        "interpretation": (
            "Simulated policy comparisons and observed lead time. "
            "Causal impact requires a prospective pilot."
        ),
        "historical_milestone_4_seed_42": original,
        "milestone_4_shared_population_rerun": rerun,
        "milestone_5": timing_results,
        "milestone_5_monthly_slots_at_20_percent": scheduled,
        "equal_monthly_slots": equal,
    }
    return evidence, row


def build_run(run_number, seeds, output):
    if run_number == 1:
        timing_path, m5 = M5_PROTOCOL, M5
    else:
        output.mkdir(parents=True, exist_ok=True)
        timing_path, m5 = output / "timing-protocol.json", output / "timing"
        protocol = read_json(M5_PROTOCOL)
        protocol["development"]["seed"], protocol["holdout"]["seed"] = seeds
        if timing_path.exists():
            require(
                read_json(timing_path) == protocol,
                "Existing timing protocol differs from seed plan",
            )
        else:
            write_json(timing_path, protocol)
        if not m5.exists():
            run_timing(m5, timing_path, M4_PROTOCOL)
    evidence, row = run(run_number, seeds, m5, timing_path)
    output.mkdir(parents=True, exist_ok=True)
    for name, data in (("report.json", evidence), ("reporting-row.json", row)):
        path = output / name
        if path.exists():
            # Run 1 is preserved with its original evidence format.
            require(
                digest_json(read_json(path)) == digest_json(data), f"Saved result differs: {path}"
            )
        else:
            write_json(path, data)


def summarize(output, schedule):
    rows = []
    for run_number, seeds in schedule.items():
        row = read_json(output / f"run-{int(run_number):02d}" / "reporting-row.json")
        require(
            row["run"] == int(run_number)
            and [row["development_seed"], row["holdout_seed"]] == seeds,
            f"Run {run_number} does not match the preselected schedule",
        )
        rows.append(row)
    comparisons = {
        "M4 day 30 · 20%": [row["milestone_4_day_30_at_20_percent"] for row in rows],
        **{
            f"M5 day {day} · {budget}": [row["milestone_5"][day][key] for row in rows]
            for day in ("14", "30")
            for budget, key in (("20%", "at_20_percent"), ("equal slots", "at_equal_monthly_slots"))
        },
    }
    summaries = {}
    for label, results in comparisons.items():
        gaps = [item["precision_difference"] for item in results]
        captures = [item["captured_difference"] for item in results]
        summaries[label] = {
            "model_precision_gap_median": median(gaps),
            "model_precision_gap_range": [min(gaps), max(gaps)],
            "model_captured_difference_median": median(captures),
            "model_captured_difference_range": [min(captures), max(captures)],
            **{
                outcome: sum(item["observed_result"] == outcome for item in results)
                for outcome in ("wins", "ties", "loses")
            },
        }
    fixed_slot_timing = {}
    for method in ("model", "rules"):
        changes = [
            row["milestone_5"]["30"]["at_equal_monthly_slots"][f"{method}_positive_labels_captured"]
            - row["milestone_5"]["14"]["at_equal_monthly_slots"][
                f"{method}_positive_labels_captured"
            ]
            for row in rows
        ]
        fixed_slot_timing[method] = {
            "day_30_minus_day_14_captured_median": median(changes),
            "day_30_minus_day_14_captured_range": [min(changes), max(changes)],
            "day_30_more": sum(value > 0 for value in changes),
            "tie": changes.count(0),
            "day_14_more": sum(value < 0 for value in changes),
        }
    write_json(
        output / "summary.json",
        {
            "seed_plan_sha256": file_hash(SEED_PLAN),
            "runs": rows,
            "comparisons": summaries,
            "equal_slot_timing": fixed_slot_timing,
            "historical_reference": read_json(output / "run-01" / "report.json")[
                "historical_milestone_4_seed_42"
            ]["overall"],
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--all", action="store_true")
    mode.add_argument("--run", type=int, choices=range(1, 9), default=1)
    args = parser.parse_args()
    schedule = read_json(SEED_PLAN)["runs"]
    require(
        list(schedule) == [str(n) for n in range(1, 9)], "Expected eight preselected seed pairs"
    )
    seeds = [seed for pair in schedule.values() for seed in pair]
    require(len(seeds) == len(set(seeds)) == 16 and 42 not in seeds, "Seed plan is not independent")
    if args.all:
        output = args.output or PAIRED
        for label, pair in schedule.items():
            number = int(label)
            print(f"Verifying run {number} (seeds {pair[0]}/{pair[1]})", flush=True)
            build_run(number, pair, output / f"run-{number:02d}")
            print(f"Saved and verified run {number}", flush=True)
        summarize(output, schedule)
    else:
        build_run(args.run, schedule[str(args.run)], args.output or PAIRED / f"run-{args.run:02d}")
