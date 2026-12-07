import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gtm_engine.diagnostics import operational_diagnostics
from gtm_engine.models import (
    ActionOutbox,
    AuditEntry,
    Contact,
    CRMHandoff,
    CRMMapping,
    MockReceipt,
    MockRecord,
    Organization,
    Ruleset,
    SourceEvent,
    WorkflowRun,
)
from gtm_engine.operations import OperationError, execute_operator_request, inspect_reconciliation
from gtm_engine.prioritization import feedback, handoffs, recommendations, workbench
from gtm_engine.prioritization.demo import SOURCE, current_run, submit_snapshot
from gtm_engine.prioritization.profile import ProfileNotFound, profile
from gtm_engine.records import catalog, records
from gtm_engine.rulesets import RuleVersionConflict
from gtm_engine.schemas import Contract, LeadEvent, ReconcileRequest, RetryRequest
from gtm_engine.workflow import EventConflict, ingest


def authorize(request: Request, x_api_key: Annotated[str | None, Header()] = None):
    expected = request.app.state.settings.dev_api_key.get_secret_value()
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="API key required")


router = APIRouter(prefix="/v1", dependencies=[Depends(authorize)])


@router.post("/events/lead-received", status_code=202)
def receive_lead(
    request: Request, event: LeadEvent, idempotency_key: Annotated[str | None, Header()] = None
):
    if event.source in {SOURCE, handoffs.SOURCE}:
        raise HTTPException(status_code=422, detail="Use the dedicated LeadForge endpoint")
    if event.demo_failure != "none" and request.app.state.settings.app_env != "demo":
        raise HTTPException(status_code=403, detail="Fault scenarios require local demo mode")
    # The authoritative namespace is (source, external_event_id).
    if idempotency_key is not None and idempotency_key != event.external_event_id:
        raise HTTPException(status_code=422, detail="Idempotency-Key must equal external_event_id")
    with Session(request.app.state.engine) as session, session.begin():
        try:
            event_id, accepted = ingest(session, event, request.app.state.rules)
        except RuleVersionConflict:
            raise HTTPException(
                status_code=409, detail="Rules version changed; use a new version"
            ) from None
        except EventConflict:
            raise HTTPException(
                status_code=409, detail="Event key reused with changed payload"
            ) from None
    return JSONResponse(
        status_code=202 if accepted else 200,
        content={
            "event_id": str(event_id),
            "workflow_id": str(event_id),
            "status": "accepted" if accepted else "duplicate",
            "trace_url": f"/v1/events/{event_id}/trace",
        },
    )


class RankedSubmission(Contract):
    run_id: str
    lead_id: str
    scenario: Literal["standard", "retry", "ambiguous"] = "standard"


def frozen_demo(request: Request):
    if request.app.state.settings.app_env != "demo":
        raise HTTPException(status_code=403, detail="LeadForge requires local demo mode")
    try:
        return current_run()
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(status_code=404, detail="Frozen LeadForge run unavailable") from None


@router.get("/leadforge")
def leadforge_queue(request: Request, cohort: str | None = None):
    artifact = frozen_demo(request)
    return {
        "run_id": artifact["run_id"],
        "report": artifact["report"],
        "items": [row for row in artifact["snapshots"] if row["cohort"] == cohort],
    }


@router.get("/leadforge/profile")
def leadforge_profile(
    request: Request,
    dataset: Annotated[str, Query(max_length=80)],
    lead_id: Annotated[str, Query(min_length=1, max_length=120)],
    day: Annotated[int, Query(ge=1, le=90)],
):
    if request.app.state.settings.app_env != "demo":
        raise HTTPException(status_code=403, detail="LeadForge requires local demo mode")
    try:
        return profile(dataset, lead_id, day)
    except (ProfileNotFound, FileNotFoundError):
        raise HTTPException(status_code=404, detail="Lead profile unavailable") from None
    except (OSError, ValueError, KeyError):
        raise HTTPException(status_code=503, detail="Lead source or model is unavailable") from None


def require_workbench_demo(request: Request):
    if request.app.state.settings.app_env != "demo":
        raise HTTPException(status_code=403, detail="Workbench requires local demo mode")


@router.get("/leadforge/workbench/cohorts", dependencies=[Depends(require_workbench_demo)])
def workbench_cohorts():
    _, months = workbench.catalog()
    return {"cohorts": sorted(months.unique())}


@router.get("/leadforge/workbench/queue", dependencies=[Depends(require_workbench_demo)])
def workbench_queue(cohort: str, day: Literal["14", "30"] = "30", budget: workbench.Budget = "20%"):
    return workbench.queue(cohort, 14 if day == "14" else 30, budget)


@router.get("/leadforge/workbench/replay", dependencies=[Depends(require_workbench_demo)])
def workbench_replay(cohort: str, lead_id: str, budget: workbench.Budget = "20%"):
    try:
        return workbench.replay(cohort, lead_id, budget)
    except LookupError:
        raise HTTPException(status_code=404, detail="Lead unavailable in this cohort") from None


@router.get("/leadforge/workbench/decisions", dependencies=[Depends(require_workbench_demo)])
def workbench_history(request: Request, cohort: str):
    fingerprint, _ = workbench.catalog()
    with Session(request.app.state.engine) as session:
        return workbench.history(session, workbench.scope_key(fingerprint, cohort))


@router.post("/leadforge/workbench/decisions", dependencies=[Depends(require_workbench_demo)])
def workbench_record(request: Request, decision: workbench.ReviewRequest):
    try:
        with Session(request.app.state.engine) as session, session.begin():
            return workbench.record(session, decision)
    except workbench.ReviewConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.get("/leadforge/recommendations", dependencies=[Depends(require_workbench_demo)])
def recommendation_history(request: Request, review_id: Annotated[int, Query(gt=0)]):
    try:
        with Session(request.app.state.engine) as session:
            return recommendations.history(session, review_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Review not found") from None


@router.post("/leadforge/recommendations", dependencies=[Depends(require_workbench_demo)])
def recommendation_create(request: Request, proposal: recommendations.ProposalRequest):
    try:
        with Session(request.app.state.engine) as session, session.begin():
            return recommendations.create(session, proposal)
    except LookupError:
        raise HTTPException(status_code=404, detail="Review not found") from None
    except recommendations.RecommendationConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.post(
    "/leadforge/recommendations/{proposal_id}/dispositions",
    dependencies=[Depends(require_workbench_demo)],
)
def recommendation_dispose(
    request: Request, proposal_id: int, decision: recommendations.DispositionRequest
):
    try:
        with Session(request.app.state.engine) as session, session.begin():
            return recommendations.dispose(session, proposal_id, decision)
    except LookupError:
        raise HTTPException(status_code=404, detail="Proposal not found") from None
    except recommendations.RecommendationConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.get("/leadforge/handoffs", dependencies=[Depends(require_workbench_demo)])
def handoff_list(request: Request, offset: Annotated[int, Query(ge=0)] = 0):
    with Session(request.app.state.engine) as session:
        rows = session.scalars(
            select(CRMHandoff).order_by(CRMHandoff.proposal_id.desc()).offset(offset).limit(26)
        ).all()
        return {
            "items": [handoffs.describe(session, row) for row in rows[:25]],
            "has_more": len(rows) > 25,
        }


@router.get("/leadforge/handoffs/{proposal_id}", dependencies=[Depends(require_workbench_demo)])
def handoff_status(request: Request, proposal_id: int):
    with Session(request.app.state.engine) as session:
        row = session.get(CRMHandoff, proposal_id)
        return {"handoff": handoffs.describe(session, row) if row else None}


@router.post("/leadforge/handoffs/{proposal_id}", dependencies=[Depends(require_workbench_demo)])
def handoff_dispatch(request: Request, proposal_id: int, body: handoffs.DispatchRequest):
    try:
        with Session(request.app.state.engine) as session, session.begin():
            return handoffs.dispatch(session, proposal_id, body, request.app.state.rules)
    except LookupError:
        raise HTTPException(status_code=404, detail="Proposal not found") from None
    except recommendations.RecommendationConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except RuleVersionConflict:
        raise HTTPException(status_code=409, detail="Routing rules version conflict") from None


@router.post(
    "/leadforge/handoffs/{proposal_id}/complete", dependencies=[Depends(require_workbench_demo)]
)
def handoff_complete(request: Request, proposal_id: int, body: handoffs.CompleteRequest):
    try:
        with Session(request.app.state.engine) as session, session.begin():
            return handoffs.mark_complete(session, proposal_id, body)
    except LookupError:
        raise HTTPException(status_code=404, detail="Handoff not found") from None
    except recommendations.RecommendationConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.get("/leadforge/evaluation", dependencies=[Depends(require_workbench_demo)])
def workflow_evaluation(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 7):
    end = datetime.now(UTC)
    with Session(request.app.state.engine) as session:
        return feedback.evaluate(session, end - timedelta(days=days), end)


@router.get("/leadforge/feedback/{proposal_id}", dependencies=[Depends(require_workbench_demo)])
def feedback_trail(request: Request, proposal_id: int):
    try:
        with Session(request.app.state.engine) as session:
            return feedback.trail(session, proposal_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Proposal not found") from None


@router.post("/leadforge/feedback/{proposal_id}", dependencies=[Depends(require_workbench_demo)])
def feedback_record(request: Request, proposal_id: int, body: feedback.FeedbackRequest):
    try:
        with Session(request.app.state.engine) as session, session.begin():
            return feedback.record(session, proposal_id, body)
    except LookupError:
        raise HTTPException(status_code=404, detail="Handoff not found") from None
    except feedback.FeedbackConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.get("/leadforge/paired-report")
def leadforge_paired_report(request: Request, run: Annotated[int, Query(ge=1, le=8)] = 1):
    if request.app.state.settings.app_env != "demo":
        raise HTTPException(status_code=403, detail="LeadForge requires local demo mode")
    root = Path("artifacts/leadforge-paired")
    try:
        run_dir = root / f"run-{run:02d}"
        row = json.loads((run_dir / "reporting-row.json").read_text())
        report = json.loads((run_dir / "report.json").read_text())
        summary_file = root / "summary.json"
        summary = json.loads(summary_file.read_text()) if summary_file.is_file() else None
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Saved paired report is unavailable") from None
    except (OSError, ValueError):
        raise HTTPException(status_code=500, detail="Saved paired report is unreadable") from None
    response = {"row": row, "report": report}
    if summary is not None:
        response["summary"] = summary
    return response


@router.post("/leadforge/submit", status_code=202)
def leadforge_submit(request: Request, submission: RankedSubmission):
    artifact = frozen_demo(request)
    if artifact["run_id"] != submission.run_id:
        raise HTTPException(status_code=409, detail="Refresh the frozen queue")
    snapshot = next(
        (row for row in artifact["snapshots"] if row["lead_id"] == submission.lead_id), None
    )
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Lead snapshot not found")
    if not snapshot["model_selected"]:
        raise HTTPException(status_code=422, detail="Lead is outside model review capacity")
    with Session(request.app.state.engine) as session, session.begin():
        try:
            event_id, accepted = submit_snapshot(
                session, request.app.state.rules, artifact, snapshot, submission.scenario
            )
        except (EventConflict, RuleVersionConflict):
            raise HTTPException(status_code=409, detail="Workflow input conflict") from None
    return JSONResponse(
        status_code=202 if accepted else 200,
        content={
            "event_id": str(event_id),
            "status": "accepted" if accepted else "duplicate",
            "trace_url": f"/v1/events/{event_id}/trace",
        },
    )


@router.get("/events/{event_id}/trace")
def event_trace(request: Request, event_id: UUID):
    with Session(request.app.state.engine) as session:
        run = session.get(WorkflowRun, event_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Event not found")
        actions = session.scalars(
            select(ActionOutbox)
            .where(ActionOutbox.workflow_id == event_id)
            .order_by(ActionOutbox.position)
        ).all()
        entries = session.scalars(
            select(AuditEntry).where(AuditEntry.workflow_id == event_id).order_by(AuditEntry.id)
        ).all()
        return {
            "event_id": run.id,
            "workflow_id": run.id,
            "evidence": "synthetic_demo",
            "status": run.status,
            "decision": run.decision,
            "reasons": run.reasons,
            "rules_version": run.rules_version,
            "rules_digest": run.rules_digest,
            "owner": run.owner,
            "error_code": run.error_code,
            "generation": run.generation,
            "actions": [
                {
                    "kind": action.kind,
                    "status": action.status,
                    "action_id": action.id,
                    "attempts": action.attempts,
                    "attempts_in_cycle": action.attempts_in_cycle,
                    "next_attempt_at": action.next_attempt_at,
                    "external_id": action.external_id,
                    "error_code": action.error_code,
                }
                for action in actions
            ],
            "steps": [
                {
                    "sequence": entry.id,
                    "step": entry.step,
                    "at": entry.occurred_at,
                    "detail": entry.detail,
                }
                for entry in entries
            ],
        }


@router.get("/metrics")
def metrics(request: Request):
    with Session(request.app.state.engine) as session:

        def count(model):
            return session.scalar(select(func.count()).select_from(model))

        workflow_states = dict(
            session.execute(
                select(WorkflowRun.status, func.count()).group_by(WorkflowRun.status)
            ).all()
        )
        action_states = dict(
            session.execute(
                select(ActionOutbox.status, func.count()).group_by(ActionOutbox.status)
            ).all()
        )
        latency = session.scalar(
            select(
                func.avg(
                    func.extract(
                        "epoch",
                        WorkflowRun.finished_at - SourceEvent.received_at,
                    )
                )
            )
            .join(SourceEvent, SourceEvent.id == WorkflowRun.id)
            .where(WorkflowRun.status == "completed")
        )
        return {
            "evidence": "synthetic_demo",
            "events": count(SourceEvent),
            "duplicate_submissions": session.scalar(
                select(func.coalesce(func.sum(SourceEvent.duplicate_count), 0))
            ),
            "organizations": count(Organization),
            "contacts": count(Contact),
            "actions": count(ActionOutbox),
            "mock_records": count(MockRecord),
            "mock_receipts": count(MockReceipt),
            "workflows_by_status": workflow_states,
            "actions_by_status": action_states,
            "action_attempts": session.scalar(
                select(func.coalesce(func.sum(ActionOutbox.attempts), 0))
            ),
            "mean_completed_latency_seconds": float(latency) if latency is not None else None,
        }


@router.get("/events/{event_id}/reconciliation")
def reconciliation_report(request: Request, event_id: UUID):
    with Session(request.app.state.engine) as session:
        try:
            return inspect_reconciliation(session, event_id)
        except OperationError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.code) from None


@router.post("/events/{event_id}/retry")
def retry_event(
    request: Request,
    event_id: UUID,
    body: RetryRequest,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
):
    return operator_action(request, event_id, body, idempotency_key, "retry")


@router.post("/events/{event_id}/reconcile")
def reconcile_event(
    request: Request,
    event_id: UUID,
    body: ReconcileRequest,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
):
    return operator_action(request, event_id, body, idempotency_key, "reconcile")


def operator_action(request, event_id, body, key, operation):
    if request.app.state.settings.app_env != "demo":
        raise HTTPException(status_code=403, detail="Operator mutations require local demo mode")
    with Session(request.app.state.engine) as session, session.begin():
        try:
            return execute_operator_request(session, event_id, key, operation, body)
        except OperationError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.code) from None


@router.get("/rulesets")
def rulesets(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    with Session(request.app.state.engine) as session:
        rows = session.scalars(
            select(Ruleset)
            .order_by(Ruleset.registered_at, Ruleset.digest)
            .offset(offset)
            .limit(limit)
        ).all()
        return {
            "active_version": request.app.state.rules.version,
            "active_digest": request.app.state.rules.digest,
            "items": [
                {"version": row.version, "digest": row.digest, "registered_at": row.registered_at}
                for row in rows
            ],
        }


@router.get("/workflows")
def workflows(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    with Session(request.app.state.engine) as session:
        rows = session.execute(
            select(WorkflowRun, SourceEvent.received_at)
            .join(SourceEvent, SourceEvent.id == WorkflowRun.id)
            .order_by(SourceEvent.received_at.desc(), WorkflowRun.id)
            .offset(offset)
            .limit(limit)
        ).all()
        return {
            "evidence": "synthetic_demo",
            "items": [
                {
                    "event_id": run.id,
                    "status": run.status,
                    "decision": run.decision,
                    "generation": run.generation,
                    "received_at": received,
                    "rules_version": run.rules_version,
                }
                for run, received in rows
            ],
        }


@router.get("/events/{event_id}/lineage")
def lineage(request: Request, event_id: UUID):
    with Session(request.app.state.engine) as session:
        event, run = session.get(SourceEvent, event_id), session.get(WorkflowRun, event_id)
        if not event or not run:
            raise HTTPException(status_code=404, detail="Event not found")
        org = session.get(Organization, run.organization_id) if run.organization_id else None
        contact = session.get(Contact, run.contact_id) if run.contact_id else None
        return {
            "event_id": event.id,
            "evidence": "synthetic_submitted_identity",
            "source": event.source,
            "event_type": event.event_type,
            "received_at": event.received_at,
            "submitted_at": event.raw_payload.get("submitted_at"),
            "organization_id": run.organization_id,
            "contact_id": run.contact_id,
            "organization_first_seen_event_id": org.source_event_id if org else None,
            "contact_first_seen_event_id": contact.source_event_id if contact else None,
            "rules_version": run.rules_version,
            "rules_digest": run.rules_digest,
            "external_entities": [
                {
                    "entity_kind": mapping.entity_kind,
                    "internal_id": mapping.internal_id,
                    "external_id": mapping.external_id,
                    "verified_at": mapping.verified_at,
                }
                for mapping in session.scalars(
                    select(CRMMapping).where(
                        CRMMapping.entity_key.in_(
                            [
                                f"organization:{run.organization_id}",
                                f"contact:{run.contact_id}",
                                f"followup:{run.id}",
                            ]
                        )
                    )
                )
            ],
        }


@router.get("/diagnostics")
def diagnostics(request: Request, window_seconds: Annotated[int, Query(ge=60, le=86400)] = 3600):
    with Session(request.app.state.engine) as session:
        result = operational_diagnostics(session, request.app.state.rules, window_seconds)
        result["environment"] = request.app.state.settings.app_env
        result["scenario_controls_enabled"] = request.app.state.settings.app_env == "demo"
        return result


@router.get("/catalog")
def record_catalog():
    return catalog()


@router.get("/records/{resource}")
def browse_records(
    request: Request,
    resource: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
    event_id: UUID | None = None,
):
    with Session(request.app.state.engine) as session:
        return records(session, resource, limit, offset, event_id)
