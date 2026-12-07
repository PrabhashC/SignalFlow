"""Generate a versioned timing bundle with one terminal event per closed lead."""

import inspect
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from gtm_engine.prioritization.data import CATEGORICAL, digest_json

TABLE_COLUMNS = {
    "leads": ["lead_id", "account_id", "contact_id", "lead_created_at", "lead_source"],
    "accounts": ["account_id", "company_name", "created_at", *CATEGORICAL[:5]],
    "contacts": ["contact_id", "account_id", "job_title", "created_at", *CATEGORICAL[5:8]],
    "touches": ["lead_id", "touch_timestamp", "touch_direction"],
    "sessions": ["lead_id", "session_timestamp", "pricing_page_views", "demo_page_views"],
    "sales_activities": ["lead_id", "activity_timestamp"],
}


def file_hash(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def generate_world(root: Path, protocol: dict, world: str) -> dict:
    from leadforge.api import Generator
    from leadforge.simulation import population
    from leadforge.simulation.state import LeadSimState

    if f"leadforge=={version('leadforge')}" != protocol["generator"]:
        raise ValueError("Unexpected LeadForge version")
    original = population._generate_leads
    converted, churned = LeadSimState.mark_converted, LeadSimState.mark_churned
    for method in (original, converted, churned):
        checksum = sha256(inspect.getsource(method).encode()).hexdigest()
        if checksum != protocol["upstream_source_sha256"][method.__name__]:
            raise ValueError(f"Unexpected upstream source for {method.__name__}")
    settings = protocol[world]
    first, last = settings["first_acquisition_day"], settings["last_acquisition_day"]
    source = inspect.getsource(original).replace(
        "rng.randint(0, 29)", f"rng.randint({first}, {last})"
    )
    scope = dict(vars(population))
    exec(
        compile("from __future__ import annotations\n" + source, "<calendar patch>", "exec"), scope
    )
    terminal = {}

    def record(method, outcome):
        def transition(state, day):
            if state.lead_id in terminal:
                raise ValueError("Lead has multiple terminal transitions")
            method(state, day)
            terminal[state.lead_id] = (day, outcome)

        return transition

    with (
        patch.object(population, "_generate_leads", scope["_generate_leads"]),
        patch.object(LeadSimState, "mark_converted", record(converted, "closed_won")),
        patch.object(LeadSimState, "mark_churned", record(churned, "closed_lost")),
    ):
        bundle = Generator.from_recipe(
            protocol["recipe"],
            seed=settings["seed"],
            difficulty=protocol["difficulty"],
            n_accounts=settings["accounts"],
            n_contacts=settings["contacts"],
            n_leads=settings["leads"],
            horizon_days=protocol["horizon_days"],
            label_window_days=protocol["label_window_days"],
            snapshot_day=30,
        ).generate()
    population_result, simulation = bundle.population, bundle.simulation_result
    origin = pd.Timestamp(population._WORLD_BASE_DATE, tz="UTC")
    frames = {}
    for name, columns in TABLE_COLUMNS.items():
        owner = population_result if name in {"accounts", "contacts"} else simulation
        frames[name] = pd.DataFrame([asdict(row) for row in getattr(owner, name)])[columns]
        for key in ("lead_id", "account_id", "contact_id"):
            if key in frames[name]:
                frames[name][key] = world + ":" + frames[name][key]
    events = verify_terminal_events(simulation, terminal, world, protocol["label_window_days"])
    (root / "tables").mkdir(parents=True)
    for name, frame in frames.items():
        frame.to_parquet(root / "tables" / f"{name}.parquet", index=False)
    events.to_parquet(root / "terminal_events.parquet", index=False)
    return {
        "origin": origin.isoformat(),
        "protocol_digest": digest_json(protocol),
        "patched_calendar_sha256": sha256(source.encode()).hexdigest(),
        "files": {
            str(file.relative_to(root)): file_hash(file) for file in sorted(root.rglob("*.parquet"))
        },
        "terminal_counts": events.outcome.value_counts().to_dict(),
    }


def verify_terminal_events(simulation, terminal: dict, world: str, label_window: int):
    records = []
    for lead in simulation.leads:
        day, outcome = terminal.get(lead.lead_id, (None, None))
        expected = (
            lead.current_stage if lead.current_stage in {"closed_lost", "closed_won"} else None
        )
        if expected != outcome or (day is not None and not 0 <= day <= label_window):
            raise ValueError("Terminal event disagrees with simulated lead state")
        won = outcome == "closed_won"
        if lead.converted_within_90_days != won:
            raise ValueError("Conversion label disagrees with the terminal event")
        closed_at = pd.to_datetime(lead.lead_created_at, utc=True) + pd.Timedelta(days=day or 0)
        if won and pd.to_datetime(lead.conversion_timestamp, utc=True) != closed_at:
            raise ValueError("Conversion timestamp disagrees with the terminal event")
        if outcome:
            records.append((world + ":" + lead.lead_id, closed_at, outcome))
    if len(records) != len(terminal):
        raise ValueError("Terminal events contain unknown leads")
    events = pd.DataFrame(records, columns=["lead_id", "closed_at", "outcome"])
    by_lead = events.set_index("lead_id")
    for opportunity in simulation.opportunities:
        if opportunity.close_outcome:
            event = by_lead.loc[world + ":" + opportunity.lead_id]
            if event.outcome != opportunity.close_outcome or event.closed_at != pd.to_datetime(
                opportunity.closed_at, utc=True
            ):
                raise ValueError("Opportunity closure disagrees with the terminal event")
    return events
