"""Produce one explicitly derived, calendar-extended public LeadForge bundle."""

import hashlib
import inspect
import json
from importlib.metadata import distribution
from pathlib import Path

import pandas as pd


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    import leadforge.simulation.population as population
    from leadforge.api import Generator

    protocol = json.loads(Path("config/leadforge_protocol.json").read_text())
    package = distribution("leadforge")
    if package.version != "1.0.0":
        raise ValueError("This derivation is pinned to LeadForge 1.0.0")
    root = Path("data/leadforge/derived-v1-intermediate-365d")
    if root.exists():
        raise SystemExit("Bundle already exists; verify/reuse it instead of overwriting")
    pin_path = Path("config/leadforge_bundle_pin.json")
    pinned = json.loads(pin_path.read_text())
    if sha(Path("config/leadforge_protocol.json")) != pinned["protocol_sha256"]:
        raise ValueError("Protocol does not match the pinned bundle")
    original = population._generate_leads
    source = inspect.getsource(original)
    if source.count("rng.randint(0, 29)") != 1:
        raise ValueError("Pinned generator function no longer matches the approved patch")
    patched = source.replace("rng.randint(0, 29)", "rng.randint(0, 364)")
    if (
        hashlib.sha256(source.encode()).hexdigest() != pinned["original_function_sha256"]
        or hashlib.sha256(patched.encode()).hexdigest() != pinned["patched_function_sha256"]
    ):
        raise ValueError("Generator patch does not match the pinned bundle")
    scope = dict(vars(population))
    exec(
        compile(
            "from __future__ import annotations\n" + patched,
            "<approved-calendar-only-patch>",
            "exec",
        ),
        scope,
    )
    population._generate_leads = scope["_generate_leads"]
    try:
        bundle = Generator.from_recipe(
            protocol["recipe"],
            seed=protocol["seed"],
            exposure_mode="student_public",
            snapshot_day=30,
            label_window_days=90,
        ).generate(n_leads=protocol["leads"], difficulty="intermediate")
    finally:
        population._generate_leads = original
    # Keep original output separately for reproducibility; never use it as UI context.
    raw = Path("data/leadforge/derived-generator-raw")
    bundle.save(str(raw), generation_timestamp="2026-12-07T00:00:00+00:00")
    root.mkdir(parents=True)
    (root / "tables").mkdir()
    keep = {
        "accounts": [
            "account_id",
            "company_name",
            "industry",
            "region",
            "employee_band",
            "estimated_revenue_band",
            "process_maturity_band",
            "created_at",
        ],
        "contacts": [
            "contact_id",
            "account_id",
            "job_title",
            "role_function",
            "seniority",
            "buyer_role",
            "email_domain_type",
            "created_at",
        ],
        "leads": [
            "lead_id",
            "contact_id",
            "account_id",
            "lead_created_at",
            "lead_source",
            "first_touch_channel",
        ],
        "touches": [
            "touch_id",
            "lead_id",
            "touch_timestamp",
            "touch_type",
            "touch_channel",
            "touch_direction",
        ],
        "sessions": [
            "session_id",
            "lead_id",
            "session_timestamp",
            "page_views",
            "pricing_page_views",
            "demo_page_views",
            "session_duration_seconds",
        ],
        "sales_activities": ["activity_id", "lead_id", "activity_timestamp", "activity_type"],
    }
    leads = pd.read_parquet(raw / "tables/leads.parquet")
    anchors = pd.Series(
        pd.to_datetime(leads.lead_created_at, utc=True).array + pd.Timedelta(days=30),
        index=leads.lead_id,
    )
    removed = {}
    for name, columns in keep.items():
        frame = pd.read_parquet(raw / "tables" / f"{name}.parquet")[columns]
        time_column = {
            "touches": "touch_timestamp",
            "sessions": "session_timestamp",
            "sales_activities": "activity_timestamp",
        }.get(name)
        if time_column:
            times = pd.to_datetime(frame[time_column], utc=True)
            eligible = times <= frame.lead_id.map(anchors)
            removed[name] = int((~eligible).sum())
            frame = frame.loc[eligible]
        frame.to_parquet(root / "tables" / f"{name}.parquet", index=False)
    tasks = raw / "tasks/converted_within_90_days"
    labels = pd.concat(
        [
            pd.read_parquet(
                tasks / f"{split}.parquet", columns=["lead_id", "converted_within_90_days"]
            )
            for split in ("train", "valid", "test")
        ],
        ignore_index=True,
    )
    labels.to_parquet(root / "labels.parquet", index=False)
    license_entry = next((file for file in package.files or () if file.name == "LICENSE"), None)
    if license_entry is None:
        raise ValueError("Pinned LeadForge distribution is missing its license")
    (root / "LICENSE").write_bytes(package.locate_file(license_entry).read_bytes())
    files = {
        str(path.relative_to(root)): sha(path) for path in sorted(root.rglob("*")) if path.is_file()
    }
    if files != pinned["file_hashes"] or removed != pinned["post_cutoff_events_removed"]:
        raise ValueError("Regenerated data does not match the committed bundle pin")
    (root / "manifest.json").write_bytes(pin_path.read_bytes())
    print(
        json.dumps(
            {
                "bundle_id": pinned["bundle_id"],
                "digest": pinned["bundle_digest"],
                "leads": len(leads),
                "post_cutoff_events_removed": removed,
            }
        )
    )


if __name__ == "__main__":
    main()
