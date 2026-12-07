"""Point-in-time profiles for the two LeadForge bundles used in the demo."""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from gtm_engine.prioritization.data import FEATURES, digest_json, load_snapshots, model_frame
from gtm_engine.prioritization.demo import current_run
from gtm_engine.prioritization.evaluate import baseline, ranks
from gtm_engine.prioritization.timing import actionable
from gtm_engine.prioritization.timing_data import file_hash

DAY30 = "leadforge-day30-v1"
TIMING = "leadforge-timing-v1-run-01"
CUTOFFS = {DAY30: (30,), TIMING: (14, 30)}
TABLES = {
    "leads": ("lead_created_at", ("lead_id", "account_id", "contact_id", "lead_source")),
    "accounts": (
        "created_at",
        (
            "account_id",
            "company_name",
            "industry",
            "region",
            "employee_band",
            "estimated_revenue_band",
            "process_maturity_band",
        ),
    ),
    "contacts": (
        "created_at",
        (
            "contact_id",
            "account_id",
            "job_title",
            "role_function",
            "seniority",
            "buyer_role",
            "email_domain_type",
        ),
    ),
    "touches": ("touch_timestamp", ("touch_id", "touch_type", "touch_channel", "touch_direction")),
    "sessions": (
        "session_timestamp",
        (
            "session_id",
            "page_views",
            "pricing_page_views",
            "demo_page_views",
            "session_duration_seconds",
        ),
    ),
    "sales_activities": ("activity_timestamp", ("activity_id", "activity_type")),
}


class ProfileNotFound(LookupError):
    pass


@dataclass(frozen=True)
class Dataset:
    root: Path
    fingerprint: str
    hashes: dict
    tables: dict
    frozen: dict


@lru_cache(maxsize=2)
def load_dataset(version: str) -> Dataset:
    if version == DAY30:
        root = Path("data/leadforge/derived-v1-intermediate-365d")
        manifest = json.loads(Path("config/leadforge_bundle_pin.json").read_text())
        frozen = current_run()
        fingerprint = manifest["bundle_digest"]
        if frozen["freeze"]["bundle_digest"] != fingerprint:
            raise ValueError("Published scores and source bundle differ")
        hashes = manifest["file_hashes"]
    else:
        root = Path("artifacts/leadforge-timing/v1/holdout")
        freeze = json.loads((root.parent / "freeze.json").read_text())
        report = json.loads((root.parent / "report.json").read_text())
        if digest_json(freeze) != report["freeze_digest"]:
            raise ValueError("Timing freeze and report differ")
        manifest = report["holdout_bundle"]
        hashes = manifest["files"]
        fingerprint = digest_json(manifest)
        frozen = freeze
        ledger = "terminal_events.parquet"
        if file_hash(root / ledger) != hashes[ledger]:
            raise ValueError("Terminal event fingerprint mismatch")
    tables = {}
    for table in TABLES:
        path = f"tables/{table}.parquet"
        if file_hash(root / path) != hashes[path]:
            raise ValueError("Source fingerprint mismatch")
        frame = pd.read_parquet(root / path)
        timestamp, fields = TABLES[table]
        columns = dict.fromkeys(
            (
                timestamp,
                *fields,
                *(("lead_id",) if table in ("touches", "sessions", "sales_activities") else ()),
            )
        )
        tables[table] = frame[[column for column in columns if column in frame]].copy()
        tables[table][timestamp] = pd.to_datetime(frame[timestamp], utc=True)
    return Dataset(root, fingerprint, hashes, tables, frozen)


def values(row, fields):
    return {field: None if pd.isna(row.get(field)) else row[field] for field in fields}


def evidence(dataset, table, row):
    timestamp, fields = TABLES[table]
    path = f"tables/{table}.parquet"
    when = row[timestamp].isoformat()
    sha = dataset.hashes[path]
    return {
        "reference": f"{sha}:{row.name}",
        "source": path,
        "source_row": int(row.name),
        "source_at": when,
        "available_at": when,
        "fields": values(row, fields),
    }


def entity(dataset, table, key, identity, cutoff, issues):
    frame = dataset.tables[table]
    candidates = frame.loc[frame[key].eq(identity) & frame[TABLES[table][0]].le(cutoff)]
    if len(candidates) != 1:
        issues.append(f"{table}: {'ambiguous link' if len(candidates) else 'unavailable link'}")
        return None
    return evidence(dataset, table, candidates.iloc[0])


@lru_cache(maxsize=2)
def timing_scores(day):
    dataset = load_dataset(TIMING)
    for path, expected in dataset.hashes.items():
        if file_hash(dataset.root / path) != expected:
            raise ValueError("Timing bundle fingerprint mismatch")
    frame, _ = load_snapshots(dataset.root, day)
    events = pd.read_parquet(dataset.root / "terminal_events.parquet")
    protocol = dataset.frozen["protocol"]
    open_leads, _ = actionable(frame, events, protocol["label_window_days"])
    path = dataset.root.parent / f"day-{day}-model.joblib"
    version = dataset.frozen["validation"][str(day)]["model_sha256"]
    if file_hash(path) != version:
        raise ValueError("Timing model fingerprint mismatch")
    model = joblib.load(path)
    config_path = Path("config/leadforge_protocol.json")
    if file_hash(config_path) != protocol["baseline_protocol_sha256"]:
        raise ValueError("Rules fingerprint mismatch")
    config = json.loads(config_path.read_text())
    inputs = model_frame(open_leads)
    model_scores = model.predict_proba(inputs)[:, 1]
    rules_scores = baseline(open_leads, config)
    model_rank, _ = ranks(open_leads, model_scores, protocol["primary_capacity"])
    rules_rank, _ = ranks(open_leads, rules_scores, protocol["primary_capacity"])
    scores = pd.DataFrame(
        {
            "model_score": model_scores,
            "rules_score": rules_scores,
            "model_rank": model_rank,
            "rules_rank": rules_rank,
        },
        index=open_leads.lead_id,
    )
    features = open_leads.set_index("lead_id")[list(FEATURES)]
    return scores, features, version, model


def score_at(version, dataset, lead_id, day):
    if version == DAY30:
        snapshot = next(
            (row for row in dataset.frozen["snapshots"] if row["lead_id"] == lead_id), None
        )
        if snapshot is None:
            return {"status": "No score in the published holdout queue"}
        return {
            "status": "Scored",
            "model_version": dataset.frozen["freeze"]["model_version"],
            "rules_version": dataset.frozen["freeze"]["protocol"]["baseline_version"],
            "ranking_snapshot": digest_json(snapshot),
            **{
                key: snapshot[key]
                for key in (
                    "model_score",
                    "rules_score",
                    "model_rank",
                    "rules_rank",
                    "features",
                    "score_evidence",
                )
            },
        }
    scores, features, model_version, model = timing_scores(day)
    if lead_id not in scores.index:
        return {"status": "Ineligible at cutoff"}
    score = scores.loc[lead_id]
    preprocess = model.named_steps["preprocess"]
    contributions = (
        preprocess.transform(model_frame(features.loc[[lead_id]]))[0]
        * model.named_steps["model"].coef_[0]
    )
    names = preprocess.get_feature_names_out()
    return {
        "score_evidence": [
            {"feature": names[i], "log_odds_contribution": float(contributions[i])}
            for i in np.argsort(-np.abs(contributions))[:5]
        ],
        "status": "Scored",
        "model_version": model_version,
        "rules_version": "fit-engagement-v1",
        "model_score": float(score.model_score),
        "rules_score": float(score.rules_score),
        "model_rank": int(score.model_rank),
        "rules_rank": int(score.rules_rank),
        "features": values(features.loc[lead_id], FEATURES),
    }


def profile(version: str, lead_id: str, day: int) -> dict:
    if day not in CUTOFFS.get(version, ()):
        raise ProfileNotFound("Dataset version or cutoff unavailable")
    dataset = load_dataset(version)
    leads = dataset.tables["leads"]
    matches = leads.loc[leads.lead_id.eq(lead_id)]
    if matches.empty:
        raise ProfileNotFound("Lead not found")
    if len(matches) != 1:
        return {
            "dataset_version": version,
            "lead_id": lead_id,
            "review": ["Ambiguous lead identity"],
        }
    lead = matches.iloc[0]
    start = lead.lead_created_at
    if pd.isna(start):
        return {
            "dataset_version": version,
            "lead_id": lead_id,
            "review": ["Lead timestamp missing"],
        }
    cutoff = start + pd.Timedelta(days=day)
    issues = []
    account = entity(dataset, "accounts", "account_id", lead.account_id, cutoff, issues)
    contact = entity(dataset, "contacts", "contact_id", lead.contact_id, cutoff, issues)
    if contact and contact["fields"]["account_id"] != lead.account_id:
        issues.append("contacts: account mismatch")
        contact = None
    timeline = {}
    for name in ("touches", "sessions", "sales_activities"):
        frame = dataset.tables[name]
        timestamp = TABLES[name][0]
        records = frame.loc[frame.lead_id.eq(lead_id) & frame[timestamp].between(start, cutoff)]
        timeline[name] = [
            evidence(dataset, name, row)
            for _, row in records.sort_values(timestamp, kind="stable").iterrows()
        ]
    score = (
        {"status": "Identity review required"}
        if issues
        else score_at(version, dataset, lead_id, day)
    )
    missing = ["account.verified_domain", "contact.name", "contact.email"]
    for label, item in (("account", account), ("contact", contact)):
        if item is None:
            missing.append(label)
        else:
            missing.extend(
                f"{label}.{key}" for key, value in item["fields"].items() if value is None
            )
    missing.extend(key for key, value in score.get("features", {}).items() if value is None)
    snapshot = {
        "dataset_version": version,
        "dataset_fingerprint": dataset.fingerprint,
        "lead_id": lead_id,
        "cutoff_day": day,
        "cutoff_at": cutoff.isoformat(),
        "availability_basis": "Source timestamp used as availability time in this simulation.",
        "lead": evidence(dataset, "leads", lead),
        "account": account,
        "contact": contact,
        "engagement": timeline,
        "review": issues,
        "missing_fields": missing,
        "score": score,
    }
    return {**snapshot, "snapshot_id": digest_json(snapshot)}
