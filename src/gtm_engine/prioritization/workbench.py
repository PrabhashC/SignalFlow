"""Frozen capacity views and independent, durable operator decisions."""

from functools import lru_cache
from math import ceil
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gtm_engine.models import ReviewDecision
from gtm_engine.prioritization.data import digest_json
from gtm_engine.prioritization.profile import TIMING, load_dataset, profile, timing_scores
from gtm_engine.schemas import Contract, Text

Day = Literal[14, 30]
Budget = Literal["10%", "20%", "30%", "equal"]
FRACTIONS = {"10%": 0.10, "20%": 0.20, "30%": 0.30}
ACTOR = "local-demo-operator"


class ReviewConflict(ValueError):
    pass


class ReviewRequest(Contract):
    request_id: UUID
    lead_id: Text
    cohort: Text
    day: Day
    budget: Budget
    method: Literal["model", "rules"]
    action: Literal["select", "defer", "override"]
    reason: Text
    snapshot_id: Text
    replaces_id: int | None = None


@lru_cache(maxsize=1)
def catalog():
    data = load_dataset(TIMING)
    leads = data.tables["leads"]
    return data.fingerprint, leads.set_index("lead_id").lead_created_at.dt.strftime("%Y-%m")


def monthly_slots(count: int, other_count: int, budget: Budget) -> int:
    if budget == "equal":
        return min(ceil(count * 0.20), ceil(other_count * 0.20))
    return ceil(count * FRACTIONS[budget])


def scope_key(fingerprint, cohort):
    return digest_json([fingerprint, cohort])


def queue(cohort: str, day: Day, budget: Budget) -> dict:
    fingerprint, months = catalog()
    members = months.index[months.eq(cohort)]
    ranks, _, model_version, _ = timing_scores(day)
    opposite, *_ = timing_scores(30 if day == 14 else 14)
    scores = ranks.loc[ranks.index.intersection(members)]
    slots = monthly_slots(len(scores), int(opposite.index.isin(members).sum()), budget)
    rows = scores.reset_index(names="lead_id").to_dict(orient="records")
    for row in rows:
        for method in ("model", "rules"):
            row[f"{method}_selected"] = row[f"{method}_rank"] <= slots
    return {
        "dataset": TIMING,
        "scope": scope_key(fingerprint, cohort),
        "policy": {
            "cohort": cohort,
            "day": day,
            "budget": budget,
            "slots": slots,
            "model_version": model_version,
            "rules_version": "fit-engagement-v1",
            "tie_break": "source row ascending",
        },
        "eligible": len(rows),
        "model_selected": sum(row["model_selected"] for row in rows),
        "rules_selected": sum(row["rules_selected"] for row in rows),
        "overlap": sum(row["model_selected"] and row["rules_selected"] for row in rows),
        "items": rows,
    }


def replay(cohort: str, lead_id: str, budget: Budget) -> dict:
    _, months = catalog()
    if months.get(lead_id) != cohort:
        raise LookupError("Lead is outside the requested cohort")
    before, after = (profile(TIMING, lead_id, day) for day in (14, 30))

    def ranking(day):
        result = queue(cohort, day, budget)
        row = next((entry for entry in result["items"] if entry["lead_id"] == lead_id), None)
        return {"eligible": row is not None, "policy": result["policy"], "ranking": row}

    evidence = {}
    for name, items in after["engagement"].items():
        known = {item["reference"] for item in before["engagement"][name]}
        evidence[name] = [item for item in items if item["reference"] not in known]
    for entity in ("account", "contact"):
        newer = after.get(entity)
        if newer and newer != before.get(entity):
            evidence[entity] = [newer]
    return {
        "lead_id": lead_id,
        "day14": {**ranking(14), "snapshot_id": before["snapshot_id"]},
        "day30": {**ranking(30), "snapshot_id": after["snapshot_id"]},
        "additional_evidence": evidence,
    }


def decision_rows(session: Session, scope: str) -> list[ReviewDecision]:
    return list(
        session.scalars(
            select(ReviewDecision).where(ReviewDecision.scope == scope).order_by(ReviewDecision.id)
        )
    )


def active_decisions(rows: list[ReviewDecision]) -> dict[int, ReviewDecision]:
    active = {}
    for row in rows:
        if row.replaces_id is not None:
            active.pop(row.replaces_id, None)
        if row.action != "defer":
            active[row.id] = row
    return active


def describe(row: ReviewDecision) -> dict:
    return {
        key: getattr(row, key)
        for key in (
            "id",
            "actor",
            "lead_id",
            "action",
            "reason",
            "snapshot_id",
            "policy",
            "replaces_id",
            "created_at",
        )
    }


def history(session: Session, scope: str) -> dict:
    rows = decision_rows(session, scope)
    return {
        "active": [describe(row) for row in active_decisions(rows).values()],
        "history": [describe(row) for row in reversed(rows)],
    }


def lock_scope(session: Session, scope: str) -> None:
    signed_key = int.from_bytes(bytes.fromhex(scope[:16]), byteorder="big", signed=True)
    session.execute(select(func.pg_advisory_xact_lock(signed_key)))


def record(session: Session, request: ReviewRequest) -> dict:
    view = queue(request.cohort, request.day, request.budget)
    if not any(item["lead_id"] == request.lead_id for item in view["items"]):
        raise ReviewConflict("Lead is ineligible for the requested cohort and cutoff")
    snapshot = profile(TIMING, request.lead_id, request.day)
    if (
        snapshot.get("snapshot_id") != request.snapshot_id
        or snapshot["score"]["status"] != "Scored"
    ):
        raise ReviewConflict("Refresh the lead snapshot before recording a decision")
    scope = view["scope"]
    session.execute(
        select(func.pg_advisory_xact_lock(62008, func.hashtext(str(request.request_id))))
    )
    lock_scope(session, scope)
    existing = session.scalar(
        select(ReviewDecision).where(ReviewDecision.request_id == request.request_id)
    )
    digest = digest_json(request.model_dump(mode="json"))
    if existing:
        if existing.request_digest != digest:
            raise ReviewConflict("Request ID already used for a different decision")
        return describe(existing)

    active = active_decisions(decision_rows(session, scope))
    policy = view["policy"]
    if any(
        (row.policy["day"], row.policy["budget"]) != (policy["day"], policy["budget"])
        for row in active.values()
    ):
        raise ReviewConflict("Defer active selections before switching the cohort cutoff or budget")
    replaced = active.get(request.replaces_id)
    current = next((row for row in active.values() if row.lead_id == request.lead_id), None)
    if request.action == "select":
        if current or request.replaces_id is not None or len(active) >= policy["slots"]:
            raise ReviewConflict("Selection conflicts or the cohort has no open slots")
    elif request.action == "override":
        if not replaced or current:
            raise ReviewConflict("Override requires an active decision for a different lead")
    elif replaced is not current or (request.replaces_id is not None and replaced is None):
        raise ReviewConflict("Deferral must reference the current active selection when present")
    row = ReviewDecision(
        request_id=request.request_id,
        request_digest=digest,
        scope=scope,
        actor=ACTOR,
        lead_id=request.lead_id,
        action=request.action,
        reason=request.reason,
        snapshot_id=request.snapshot_id,
        policy={**policy, "method": request.method},
        replaces_id=request.replaces_id,
    )
    session.add(row)
    session.flush()
    return describe(row)
