from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from gtm_engine.domain.rules import RuleConfig
from gtm_engine.models import ActionOutbox, AuditEntry, SourceEvent, WorkerState, WorkflowRun


def operational_diagnostics(session: Session, rules: RuleConfig, window_seconds: int) -> dict:
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=window_seconds)

    def count(model, *conditions):
        return session.scalar(select(func.count()).select_from(model).where(*conditions))

    recent = count(
        WorkflowRun, WorkflowRun.status == "completed", WorkflowRun.finished_at >= cutoff
    )
    backlog = count(SourceEvent, SourceEvent.status == "pending")
    oldest = session.scalar(
        select(func.min(SourceEvent.received_at)).where(SourceEvent.status == "pending")
    )
    action_backlog = count(ActionOutbox, ActionOutbox.status.in_(["pending", "retry"]))
    rows = session.scalars(
        select(WorkerState).order_by(WorkerState.seen_at.desc()).limit(100)
    ).all()
    live = [row for row in rows if row.seen_at >= now - timedelta(seconds=15)]
    latency = session.execute(
        select(
            func.percentile_cont(0.5).within_group(
                func.extract("epoch", WorkflowRun.finished_at - SourceEvent.received_at)
            ),
            func.percentile_cont(0.95).within_group(
                func.extract("epoch", WorkflowRun.finished_at - SourceEvent.received_at)
            ),
        )
        .join(SourceEvent, SourceEvent.id == WorkflowRun.id)
        .where(WorkflowRun.status == "completed", WorkflowRun.finished_at >= cutoff)
    ).one()
    duplicates = session.scalar(select(func.coalesce(func.sum(SourceEvent.duplicate_count), 0)))
    return {
        "evidence": "synthetic_demo",
        "measured_at": now,
        "window_seconds": window_seconds,
        "api": "responding",
        "database": "responding",
        "crm_adapter": "mock",
        "ai_adapter": "unused_mock",
        "rules_version": rules.version,
        "rules_digest": rules.digest,
        "workers": {
            "status": "observed_active" if live else "not_observed_recently",
            "freshness_seconds": 15,
            "recent_count": len(live),
            "last_seen_at": rows[0].seen_at if rows else None,
            "recent_error_count": sum(row.error_code is not None for row in live),
        },
        "backlog": {
            "inbox": backlog,
            "actions": action_backlog,
            "oldest_inbox_age_seconds": (now - oldest).total_seconds() if oldest else None,
            "due_actions": count(
                ActionOutbox,
                ActionOutbox.status.in_(["pending", "retry"]),
                ActionOutbox.next_attempt_at <= now,
            ),
        },
        "completed_in_window": recent,
        "completed_per_second_in_window": recent / window_seconds,
        "completed_latency_seconds": {"p50": latency[0], "p95": latency[1]},
        "duplicate_submissions_prevented_since_m2": duplicates,
        "action_retries_in_window": count(
            AuditEntry, AuditEntry.step == "action_retry", AuditEntry.occurred_at >= cutoff
        ),
        "terminal_failures": count(WorkflowRun, WorkflowRun.status == "failed"),
        "needs_review": count(WorkflowRun, WorkflowRun.status == "needs_review"),
        "provider_cost_usd": "0 (local mock; excludes compute, storage and engineering labor)",
    }
