import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

CATEGORICAL = (
    "industry",
    "region",
    "employee_band",
    "estimated_revenue_band",
    "process_maturity_band",
    "role_function",
    "seniority",
    "buyer_role",
    "lead_source",
)
NUMERIC = (
    "touches_30",
    "inbound_touches_30",
    "sessions_30",
    "pricing_views_30",
    "demo_views_30",
    "activities_30",
    "days_since_last_touch_30",
)
FEATURES = CATEGORICAL + NUMERIC
FORBIDDEN = {
    "converted_within_90_days",
    "conversion_timestamp",
    "total_touches_all",
    "current_stage",
    "is_sql",
    "closed_at",
    "close_outcome",
    "lead_id",
    "account_id",
    "contact_id",
}


def digest_json(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def verify_bundle(root: Path, pin: dict) -> None:
    if set(FEATURES) & FORBIDDEN:
        raise ValueError("Forbidden model feature")
    if pin["snapshot_day"] != 30 or pin["label_window_days"] != 90:
        raise ValueError("Wrong scoring/label horizon")
    for name, expected in pin["file_hashes"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError("Unsafe bundle path")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Bundle file hash mismatch: {name}")


def load_snapshots(root: Path, snapshot_day: int = 30) -> tuple[pd.DataFrame, dict]:
    leads = pd.read_parquet(root / "tables/leads.parquet")
    accounts = pd.read_parquet(root / "tables/accounts.parquet").rename(
        columns={"created_at": "account_created_at"}
    )
    contacts = pd.read_parquet(root / "tables/contacts.parquet").rename(
        columns={"created_at": "contact_created_at", "account_id": "contact_account_id"}
    )
    for frame, key in ((leads, "lead_id"), (accounts, "account_id"), (contacts, "contact_id")):
        if frame[key].isna().any() or frame[key].duplicated().any():
            raise ValueError("Missing/duplicate entity identity")
    frame = leads.merge(accounts, how="left", on="account_id", validate="many_to_one")
    frame = frame.merge(contacts, how="left", on="contact_id", validate="many_to_one")
    frame["source_row"] = np.arange(len(frame))
    frame["lead_created_at"] = pd.to_datetime(frame.lead_created_at, utc=True)
    frame["score_at"] = frame.lead_created_at + pd.Timedelta(days=snapshot_day)
    identity_ok = frame.account_id.eq(frame.contact_account_id) & frame.company_name.notna()
    for timestamp, columns in (
        ("account_created_at", ["company_name", *CATEGORICAL[:5]]),
        ("contact_created_at", ["job_title", *CATEGORICAL[5:8]]),
    ):
        available = pd.to_datetime(frame[timestamp], utc=True) <= frame.score_at
        identity_ok &= available
        for column in columns:
            frame.loc[~available, column] = None
    frame["identity_consistent"] = identity_ok.fillna(False)
    anchors = frame.set_index("lead_id")["score_at"]
    starts = frame.set_index("lead_id")["lead_created_at"]
    checks = {
        "snapshot_day": snapshot_day,
        "feature_allowlist": list(FEATURES),
        "events_excluded": {},
        "identity_issues": int((~frame.identity_consistent).sum()),
    }
    for name, timestamp in (
        ("touches", "touch_timestamp"),
        ("sessions", "session_timestamp"),
        ("sales_activities", "activity_timestamp"),
    ):
        events = pd.read_parquet(root / "tables" / f"{name}.parquet")
        if not events.lead_id.isin(frame.lead_id).all():
            raise ValueError("Event references an unknown lead")
        times = pd.to_datetime(events[timestamp], utc=True)
        allowed = times.between(events.lead_id.map(starts), events.lead_id.map(anchors))
        checks["events_excluded"][name] = int((~allowed).sum())
        events = events.loc[allowed].copy()
        events[timestamp] = times.loc[allowed]
        counts = events.groupby("lead_id").size()
        target = {
            "touches": "touches_30",
            "sessions": "sessions_30",
            "sales_activities": "activities_30",
        }[name]
        frame[target] = frame.lead_id.map(counts).fillna(0).astype(float)
        if name == "touches":
            inbound = events.loc[events.touch_direction.eq("inbound")].groupby("lead_id").size()
            frame["inbound_touches_30"] = frame.lead_id.map(inbound).fillna(0).astype(float)
            latest = events.groupby("lead_id")[timestamp].max()
            frame["days_since_last_touch_30"] = (
                frame.score_at - frame.lead_id.map(latest)
            ).dt.total_seconds() / 86400
        if name == "sessions":
            for source, column in (
                ("pricing_page_views", "pricing_views_30"),
                ("demo_page_views", "demo_views_30"),
            ):
                sums = events.groupby("lead_id")[source].sum(min_count=1)
                frame[column] = frame.lead_id.map(sums)
                frame.loc[frame.sessions_30.eq(0), column] = 0
    frame["cohort"] = frame.lead_created_at.dt.strftime("%Y-%m")
    return frame, checks


def chronological_split(frame: pd.DataFrame, protocol: dict) -> dict[str, pd.DataFrame]:
    origin = frame.lead_created_at.min().normalize()
    day = (frame.lead_created_at - origin).dt.days
    splits = {}
    for name, key in (
        ("train", "train_creation_days"),
        ("validation", "validation_creation_days"),
        ("test", "test_creation_days"),
    ):
        low, high = protocol[key]
        splits[name] = frame.loc[day.between(low, high)].copy()
        if splits[name].empty:
            raise ValueError(f"Chronology cannot produce a nonempty {name} cohort")
    if (
        splits["train"].lead_created_at.max() + pd.Timedelta(days=90)
        >= splits["validation"].score_at.min()
    ):
        raise ValueError("Training labels have not matured before validation scoring")
    if (
        splits["validation"].lead_created_at.max() + pd.Timedelta(days=90)
        >= splits["test"].score_at.min()
    ):
        raise ValueError("Validation labels have not matured before held-out scoring")
    return splits


def model_frame(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame[list(FEATURES)].copy()
    for column in CATEGORICAL:
        result[column] = result[column].astype(object).where(result[column].notna(), "__missing__")
    for column in NUMERIC:
        result[column] = pd.to_numeric(result[column], errors="raise").astype(float)
    return result
