"""Run from repo root: uv run streamlit run ui/app.py."""

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import streamlit as st
from pydantic import ValidationError

from gtm_engine.ui_client import APIClient, APIError

PAGES = [
    "Overview",
    "LeadForge",
    "Lead Intelligence 360",
    "Sales Workbench",
    "CRM Handoffs",
    "Feedback & Evaluation",
    "Paired report",
    "Lead intake",
    "Workflows",
    "Data explorer",
    "Mock CRM",
    "Operations",
]
SCENARIOS = ["Qualified inquiry", "Missing evidence", "Transient CRM failure"]
COUNTS = ("events", "organizations", "contacts", "actions", "mock_records", "mock_receipts")

st.set_page_config(page_title="SignalFlow · Local control center", page_icon="↗", layout="wide")
st.markdown(
    """<style>
.block-container {padding-top:2.2rem; max-width:1450px;}
[data-testid="stMetric"] {background:white; border:1px solid #e1e8eb;
 border-radius:10px; padding:14px;}
[data-testid="stSidebar"] {border-right:1px solid #e1e8eb;}
h1 {letter-spacing:-.045em;} h2 {letter-spacing:-.025em;}
</style>""",
    unsafe_allow_html=True,
)
try:
    client = APIClient()
except (ValueError, ValidationError):
    st.error("Invalid local UI configuration. Check API_BASE_URL and server environment settings.")
    st.stop()


def read(path, **params):
    try:
        return client.get(path, **params)
    except APIError as exc:
        st.error(exc.message)
        return None


def table(items, empty="No records found for this selection."):
    if items:
        flat = [
            {
                key: json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value
                for key, value in item.items()
            }
            for item in items
        ]
        st.dataframe(flat, hide_index=True, width="stretch")
    else:
        st.info(empty)


def remember(payload):
    before = client.get("/v1/metrics")
    result = client.submit(payload)
    st.session_state["last_payload"] = payload
    st.session_state["last_submission"] = result
    st.session_state["selected_event"] = result["event_id"]
    st.session_state["event_input"] = result["event_id"]
    st.session_state["before_submission"] = {key: before[key] for key in COUNTS}
    st.session_state["after_submission"] = None
    # No automatic retry after an uncertain network response; the replay uses the exact body.


with st.sidebar:
    st.title("SignalFlow")
    st.caption("GTM SYSTEMS ENGINE")
    page = st.radio("Workspace", PAGES, key="page")
    st.divider()
    st.markdown("**LOCAL DEMO · MOCK CRM**")
    st.caption("Synthetic inquiries only. No email, real CRM writes or commercial ROI.")
    st.button("Refresh backend state", key="refresh")

st.title(page if page != "Overview" else "Local control center")
st.caption("SYNTHETIC DATA  /  MOCK CRM  /  LIVE BACKEND STATE")
with st.spinner("Reading backend state…"):
    try:
        diagnostics = client.get("/v1/diagnostics")
        backend_error = None
    except APIError as exc:
        diagnostics, backend_error = None, exc.message
if backend_error:
    st.warning(backend_error)
    st.caption("No stored or sample metrics are substituted when the API is unavailable.")
try:
    api_alive = client.get("/health").get("status") == "ok"
except APIError:
    api_alive = False
try:
    schema_ready = client.get("/ready").get("status") == "ready"
except APIError:
    schema_ready = False
enabled = bool(diagnostics and diagnostics.get("scenario_controls_enabled") and schema_ready)


def modules():
    status = diagnostics or {}
    columns = st.columns(4)
    columns[0].metric(
        "API / database",
        "Ready"
        if schema_ready and api_alive
        else ("API up; DB not ready" if api_alive else "Unavailable"),
    )
    worker = status.get("workers", {})
    columns[1].metric(
        "Worker heartbeat",
        "Recent" if worker.get("status") == "observed_active" else "Not observed",
    )
    columns[2].metric("CRM connector", status.get("crm_adapter", "Unknown").upper())
    columns[3].metric("AI connector", "Not used" if diagnostics else "Unknown")
    if diagnostics:
        st.caption(
            f"Rules: {diagnostics['rules_version']} · Worker observation: "
            f"{worker.get('last_seen_at') or 'none yet'} · "
            f"Environment: {diagnostics['environment']}"
        )
        if worker.get("status") != "observed_active":
            st.warning(
                "No recent worker heartbeat. Accepted leads may remain pending; "
                "check the worker process."
            )
        with st.expander("Connection and rules metadata"):
            st.json(
                {
                    key: diagnostics[key]
                    for key in (
                        "environment",
                        "measured_at",
                        "rules_version",
                        "rules_digest",
                        "workers",
                        "crm_adapter",
                        "ai_adapter",
                    )
                }
            )


def counters(metrics):
    columns = st.columns(4)
    for column, label, key in zip(
        columns,
        ("Events received", "Canonical companies", "CRM objects · mock", "Replays prevented"),
        ("events", "organizations", "mock_records", "duplicate_submissions"),
        strict=True,
    ):
        column.metric(label, metrics[key])


def inspect_event(event_id):
    try:
        UUID(event_id)
    except (ValueError, TypeError):
        st.error("Enter a valid event UUID returned by the API.")
        return
    trace = read(f"/v1/events/{event_id}/trace")
    if not trace:
        return
    st.subheader("Workflow result")
    a, b, c = st.columns(3)
    a.metric("Processing state", trace["status"].replace("_", " "))
    b.metric("Decision", (trace["decision"] or "Not evaluated").replace("_", " "))
    c.metric("Demo owner", trace["owner"] or "Unassigned")
    st.code(event_id, language=None)
    if trace["status"] in {"pending", "awaiting_actions"}:
        st.info(
            "This workflow is still processing. Use Refresh backend state to fetch its next state."
        )
    if trace["status"] == "failed":
        st.error(f"Workflow failed: {trace['error_code'] or 'inspect action outcomes'}")
    st.write("Decision reasons:", ", ".join(trace["reasons"]) or "Not evaluated yet")
    st.caption(
        f"Pinned rules: {trace['rules_version'] or 'not yet available'} · "
        f"Generation {trace['generation']}"
    )
    st.subheader("Chronological activity")
    table(
        [
            {
                "Sequence": step["sequence"],
                "Time (UTC)": step["at"],
                "Step": step["step"].replace("_", " "),
                "Evidence": step["detail"],
            }
            for step in trace["steps"]
        ],
        "No persisted steps yet.",
    )
    st.subheader("CRM action outcomes · mock")
    table(
        trace["actions"],
        "No CRM actions were planned. Review/rejected leads do not create CRM tasks.",
    )
    with st.expander("Source lineage and external mappings"):
        value = read(f"/v1/events/{event_id}/lineage")
        if value:
            st.json({key: value[key] for key in value if key != "http_status"})
    st.caption(
        "Use Data explorer or Mock CRM with the selected-event filter "
        "to inspect the linked records."
    )
    return trace


PAIR_COMPARISONS = {
    "M4 day 30 · 20%": (None, "milestone_4_day_30_at_20_percent"),
    "M5 day 14 · 20%": ("14", "at_20_percent"),
    "M5 day 30 · 20%": ("30", "at_20_percent"),
    "M5 day 14 · equal slots": ("14", "at_equal_monthly_slots"),
    "M5 day 30 · equal slots": ("30", "at_equal_monthly_slots"),
}


def paired_precision(result):
    low, high = result["precision_difference_95pct_account_cluster_interval"]
    return {
        "Slots per queue": result["slots_per_queue"],
        "Model captured": result["model_positive_labels_captured"],
        "Rules captured": result["rules_positive_labels_captured"],
        "Model precision": f"{result['model_precision_at_K']:.2%}",
        "Rules precision": f"{result['rules_precision_at_K']:.2%}",
        "Gap (pp)": f"{100 * result['precision_difference']:+.2f}",
        "Paired 95% interval (pp)": f"{100 * low:+.2f} to {100 * high:+.2f}",
    }


def paired_summary(summary):
    st.subheader("Across seed pairs")
    table(
        [
            {
                "Comparison": label,
                "Median gap (pp)": f"{100 * result['model_precision_gap_median']:+.2f}",
                "Gap range (pp)": " to ".join(
                    f"{100 * value:+.2f}" for value in result["model_precision_gap_range"]
                ),
                "Model wins": result["wins"],
                "Ties": result["ties"],
                "Model losses": result["loses"],
            }
            for label, result in summary["comparisons"].items()
        ]
    )
    with st.expander("Day 30 versus day 14 at equal monthly slots"):
        table(
            [
                {
                    "Queue": method.capitalize(),
                    "Median additional captures at day 30": result[
                        "day_30_minus_day_14_captured_median"
                    ],
                    "Range": " to ".join(map(str, result["day_30_minus_day_14_captured_range"])),
                    "Day 30 captured more": result["day_30_more"],
                    "Ties": result["tie"],
                    "Day 14 captured more": result["day_14_more"],
                }
                for method, result in summary["equal_slot_timing"].items()
            ]
        )
    choice = st.selectbox("Comparison across runs", list(PAIR_COMPARISONS))
    day, key = PAIR_COMPARISONS[choice]
    records = []
    for row in summary["runs"]:
        pool = row["eligibility"]
        result = row["milestone_5"][day][key] if day else row[key]
        records.append(
            {
                "Run": row["run"],
                "Development seed": row["development_seed"],
                "Holdout seed": row["holdout_seed"],
                "Validation-selected day": row["validation_selected_day"],
                **paired_precision(result),
                "Open at day 14": pool["milestone_5_day_14"],
                "Won between cutoffs": pool["closed_won_between_cutoffs"],
                "Lost between cutoffs": pool["closed_lost_between_cutoffs"],
                "Open at day 30": pool["milestone_5_day_30"],
            }
        )
    table(records)
    st.download_button(
        "Download eight-run summary",
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        file_name="leadforge-paired-summary.json",
        mime="application/json",
    )


def paired_report():
    try:
        saved = client.get("/v1/leadforge/paired-report")
    except APIError as exc:
        if exc.status == 404:
            st.info("Run scripts/evaluate_leadforge_paired.py to generate the saved first pair.")
        else:
            st.error(exc.message)
        return
    summary = saved.get("summary")
    if summary:
        paired_summary(summary)
        run = st.selectbox("Inspect a run", [item["run"] for item in summary["runs"]])
        if run != saved["row"]["run"]:
            saved = read("/v1/leadforge/paired-report", run=run)
            if saved is None:
                return
    row, report = saved["row"], saved["report"]
    st.subheader(f"Run {row['run']} details")
    st.caption(
        f"Run {row['run']} · Development seed {row['development_seed']} · "
        f"Holdout seed {row['holdout_seed']} · Validation selected day "
        f"{row['validation_selected_day']}"
    )
    pool = row["eligibility"]
    left, middle, right = st.columns(3)
    left.metric("Open at day 14", f"{pool['milestone_5_day_14']:,}")
    middle.metric(
        "Closed between cutoffs",
        f"{pool['closed_won_between_cutoffs'] + pool['closed_lost_between_cutoffs']:,}",
    )
    middle.caption(
        f"{pool['closed_won_between_cutoffs']} won and {pool['closed_lost_between_cutoffs']} lost"
    )
    right.metric("Open at day 30", f"{pool['milestone_5_day_30']:,}")
    st.subheader("Model versus rules")
    comparisons = [
        ("M4, day 30", "20% per month", row["milestone_4_day_30_at_20_percent"]),
        *[
            (f"M5, day {day}", label, row["milestone_5"][day][key])
            for day, key, label in (
                ("14", "at_20_percent", "20% per month"),
                ("30", "at_20_percent", "20% per month"),
                ("14", "at_equal_monthly_slots", "Equal monthly slots"),
                ("30", "at_equal_monthly_slots", "Equal monthly slots"),
            )
        ],
    ]
    table(
        [
            {"Benchmark": experiment, "Budget": budget, **paired_precision(result)}
            for experiment, budget, result in comparisons
        ]
    )
    outcomes = report["day_30_outcome_reconciliation"]
    st.write(
        f"Milestone 4 evaluates all {pool['milestone_4_day_30']:,} leads and counts "
        f"{outcomes['milestone_4_total_positives']:,} wins by day 90. Milestone 5 requires "
        f"leads to be open at scoring and counts {outcomes['milestone_5_future_positives']:,} "
        f"wins after day 30. The difference is "
        f"{outcomes['wins_by_scoring_excluded_by_milestone_5']} wins by scoring time."
    )
    st.caption(
        "Simulated ranking and lead time. Measuring the effect of earlier action requires a pilot."
    )
    with st.expander("Monthly review slots"):
        table(
            [
                {
                    "Creation month": month,
                    "Day 14 at 20%": report["milestone_5_monthly_slots_at_20_percent"]["14"].get(
                        month, 0
                    ),
                    "Day 30 at 20%": report["milestone_5_monthly_slots_at_20_percent"]["30"].get(
                        month, 0
                    ),
                    "Equal slots per queue": slots,
                }
                for month, slots in report["equal_monthly_slots"].items()
            ]
        )
    with st.expander("Capacity sensitivity and time to conversion"):
        st.json(report["milestone_5"])
    with st.expander("Historical Milestone 4 benchmark, seed 42"):
        st.json(report["historical_milestone_4_seed_42"]["overall"])
    st.download_button(
        "Download full report",
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        file_name=f"leadforge-paired-run-{row['run']:02d}-report.json",
        mime="application/json",
    )


def profile_fields(fields):
    return [
        {
            "Field": field.replace("_", " ").capitalize(),
            "Value": str(value) if value is not None else "Unavailable",
        }
        for field, value in fields.items()
    ]


def profile_source(record):
    table(profile_fields(record["fields"]))
    with st.expander("Source details"):
        st.text(f"File: {record['source']} · Row {record['source_row']}")
        st.text(f"Recorded: {record['source_at']}")
        st.text(f"Available: {record['available_at']}")
        st.text(f"Evidence reference: {record['reference']}")


def display_profile(profile):
    for issue in profile.get("review", []):
        st.warning(issue)
    if "snapshot_id" not in profile:
        return
    st.caption(f"Day {profile['cutoff_day']} cutoff · {profile['cutoff_at']}")
    st.caption(profile["availability_basis"])
    st.write("Snapshot ID", profile["snapshot_id"])
    left, right = st.columns(2)
    for column, label in ((left, "Account"), (right, "Contact")):
        record = profile[label.lower()]
        with column:
            st.subheader(label)
            if record:
                profile_source(record)
            else:
                st.info("Source record unavailable.")
    st.subheader("Engagement and sales activity")
    for label, records in (
        ("Marketing touches", profile["engagement"]["touches"]),
        ("Website sessions", profile["engagement"]["sessions"]),
        ("Recorded sales activities", profile["engagement"]["sales_activities"]),
    ):
        with st.expander(f"{label} ({len(records)})"):
            if records:
                table(
                    [
                        {
                            "Source / available at": record["available_at"],
                            "Evidence reference": record["reference"],
                            "Source file": record["source"],
                            "Recorded fields": " · ".join(
                                f"{item['Field']}: {item['Value']}"
                                for item in profile_fields(record["fields"])
                                if item["Value"] != "Unavailable"
                            )
                            or "Timestamp only",
                        }
                        for record in records
                    ]
                )
            else:
                st.info("No records available by this cutoff.")
    st.subheader("Score and ranking evidence")
    score = profile["score"]
    st.write(score["status"])
    if score["status"] == "Scored":
        st.write(f"Model score {score['model_score']:.4f} · Cohort rank {score['model_rank']}")
        st.write(f"Rules score {score['rules_score']:.2f} · Cohort rank {score['rules_rank']}")
        with st.expander("Score versions, inputs and model contributions"):
            st.caption("Model contributions are measured in log-odds.")
            st.text(f"Model version: {score['model_version']}")
            st.text(f"Rules version: {score['rules_version']}")
            table(profile_fields(score["features"]))
            table(
                [
                    {
                        "Model input": item["feature"].split("__", 1)[-1].replace("_", " "),
                        "Log-odds contribution": item["log_odds_contribution"],
                    }
                    for item in score.get("score_evidence", [])
                ],
                "No individual contributions available.",
            )
    st.subheader("Unavailable fields")
    st.write(", ".join(profile["missing_fields"]))
    with st.expander("Lead source and dataset fingerprint"):
        st.text(f"Dataset fingerprint: {profile['dataset_fingerprint']}")
        profile_source(profile["lead"])


def intelligence():
    choices = {
        "Published day-30 bundle": "leadforge-day30-v1",
        "Run 1 timing holdout": "leadforge-timing-v1-run-01",
    }
    version = st.selectbox("Dataset version", list(choices))
    day = st.selectbox("Scoring cutoff", [30] if version.startswith("Published") else [14, 30])
    lead = st.text_input(
        "Lead ID",
        placeholder="lead_000009" if version.startswith("Published") else "holdout:lead_000001",
    ).strip()
    if lead:
        profile = read("/v1/leadforge/profile", dataset=choices[version], day=day, lead_id=lead)
        if profile:
            display_profile(profile)


def workbench_replay(cohort, lead_id, budget):
    replay = read("/v1/leadforge/workbench/replay", cohort=cohort, lead_id=lead_id, budget=budget)
    if replay is None:
        return
    comparisons = []
    for day in (14, 30):
        state = replay[f"day{day}"]
        rank = state["ranking"] or {}
        comparisons.append(
            {
                "Day": day,
                "Eligibility": "Eligible" if state["eligible"] else "Ineligible",
                "Slots": state["policy"]["slots"],
                "Model rank": rank.get("model_rank"),
                "Model selected": rank.get("model_selected"),
                "Rules rank": rank.get("rules_rank"),
                "Rules selected": rank.get("rules_selected"),
            }
        )
    table(comparisons)
    labels = {
        "touches": "Marketing touch",
        "sessions": "Website session",
        "sales_activities": "Recorded sales activity",
        "account": "Account record",
        "contact": "Contact record",
    }
    evidence = [
        {
            "Type": labels[kind],
            "Available at": item["available_at"],
            "Evidence reference": item["reference"],
            "Source file": item["source"],
        }
        for kind, records in replay["additional_evidence"].items()
        for item in records
    ]
    table(evidence, "No source records were added between these cutoffs.")


RECOMMENDATION_ACTIONS = {
    "qualification_review": "Qualification review",
    "prepare_follow_up_task": "Prepare follow-up task",
    "nurture_review": "Nurture review",
    "request_missing_information": "Request missing information",
}


def save_recommendation(path, body, message):
    try:
        client.request("POST", path, body=body)
    except APIError as exc:
        if exc.status == 409:
            st.error(
                "The selection, evidence, or proposal has changed. Refresh before trying again."
            )
        else:
            st.error(exc.message)
    else:
        st.session_state["recommendation_saved"] = message
        st.rerun()


def recommendation_evidence(snapshot):
    records = [snapshot.get(name) for name in ("lead", "account", "contact")]
    records.extend(item for group in snapshot["engagement"].values() for item in group)
    return {item["reference"]: item for item in records if item}


def recommendation_history(proposals):
    with st.expander("Recommendation history"):
        for proposal in proposals:
            original = proposal["original"]["payload"]
            st.write(f"Proposal {proposal['id']} · {proposal['status'].capitalize()}")
            st.text(f"Original draft: {original['title']} · {original['instructions']}")
            if proposal["original"].get("reconsider_reason"):
                st.text(f"Reconsideration: {proposal['original']['reconsider_reason']}")
            table(
                [
                    {
                        "Decision": event["decision"].capitalize(),
                        "Actor": event["actor"],
                        "Reason": event["reason"],
                        "Revision": event["revision"],
                        "Timestamp": event["created_at"],
                        "Title": event["payload"]["title"],
                        "Instructions": event["payload"]["instructions"],
                        "Evidence": ", ".join(event["payload"]["evidence_refs"]),
                    }
                    for event in proposal["history"]
                ],
                "No operator dispositions.",
            )


def handoff_request(path, body, message, request_key=None):
    try:
        client.request("POST", path, body=body, request_key=request_key)
    except APIError as exc:
        st.error(exc.message)
    else:
        st.session_state["handoff_message"] = message
        st.rerun()


def handoff_feedback(proposal_id, deliverable):
    path = f"/v1/leadforge/feedback/{proposal_id}"
    with st.expander("Operator feedback and audit events"):
        trail = read(path)
        if trail is None:
            return
        st.caption(
            f"Lead {trail['lead_id']} · Proposal {proposal_id} · {trail['recommendation_version']}"
        )
        st.text(f"Snapshot: {trail['snapshot_id']}")
        table(
            [
                {
                    "Recorded": event["at"],
                    "Event": event["type"].replace("_", " "),
                    "Source ID": event["id"],
                    "Actor": event.get("actor"),
                    "Detail": event.get("reason") or event.get("detail"),
                }
                for event in trail["events"]
            ]
        )
        table(
            [
                {
                    "Observed": item["observed_at"],
                    "Recorded": item["recorded_at"],
                    "Feedback": item["outcome"].replace("_", " ").capitalize(),
                    "Note": item["note"],
                    "Actor": item["actor"],
                }
                for item in trail["feedback"]
            ],
            "No operator feedback recorded.",
        )
        if deliverable:
            outcome = st.selectbox(
                "Was this task useful?",
                ["useful", "needs_changes", "not_useful"],
                format_func=lambda value: value.replace("_", " ").capitalize(),
            )
            note = st.text_input("Feedback note", max_chars=255)
            if st.button("Record feedback", disabled=not note.strip()):
                pending = {"outcome": outcome, "note": note, "proposal_id": proposal_id}
                prior = st.session_state.get("handoff_feedback_submission")
                request_id = (
                    prior["request_id"] if prior and prior["input"] == pending else str(uuid4())
                )
                st.session_state["handoff_feedback_submission"] = {
                    "request_id": request_id,
                    "input": pending,
                }
                try:
                    client.request(
                        "POST",
                        path,
                        body={
                            "request_id": request_id,
                            "outcome": outcome,
                            "note": note,
                        },
                    )
                except APIError as exc:
                    st.error(exc.message)
                else:
                    st.session_state.pop("handoff_feedback_submission", None)
                    st.session_state["handoff_message"] = "Feedback recorded."
                    st.rerun()


def feedback_evaluation():
    days = st.selectbox("Observation window", [7, 1, 30, 90], format_func=lambda n: f"{n} days")
    report = read("/v1/leadforge/evaluation", days=days)
    if report:
        st.subheader("Local workflow activity")
        st.caption(f"UTC window · {report['window']['from']} to {report['window']['through']}")
        table(
            [
                {
                    "Metric": label.replace("_", " ").capitalize(),
                    "Count": row["numerator"],
                    "Denominator": row["denominator"],
                    "Rate": f"{row['numerator'] / row['denominator']:.1%}"
                    if row["denominator"]
                    else "Unavailable",
                }
                for label, row in report["rates"].items()
            ]
        )
        counts = report["counts"]
        data = report["approval_to_receipt_seconds"]
        latency = f"{data['median']:.2f} s" if data["median"] is not None else "Unavailable"
        st.metric("Median approval to mock receipt", latency)
        st.caption(f"Observed for {data['observed']} of {data['handoffs']} handoffs.")
        table(
            [
                {"Counted item": key.replace("_", " ").capitalize(), "Count": value}
                for key, value in counts.items()
            ]
        )
        with st.expander("Counting rules and source events"):
            st.write(
                "Approval uses terminal dispositions for proposals created in the window. "
                "Override uses review decisions in the window. Delivery uses handoffs "
                "created in the window. Completion uses delivered tasks. Retry uses queued "
                "handoffs. Duplicate prevention counts dispatch replays against all successful "
                "dispatch calls for the handoffs in the window."
            )
            table(
                [
                    {"Source": key.replace("_", " "), "IDs": ", ".join(map(str, values))}
                    for key, values in report["source_ids"].items()
                ]
            )
        ids = report["source_ids"]["proposal_ids"]
        if ids:
            proposal = st.selectbox(
                "Inspect counted proposal",
                [None, *ids],
                format_func=lambda value: str(value or "Choose a proposal"),
            )
            if proposal:
                handoff_feedback(proposal, False)
        st.caption("These counts describe this local mock workflow.")
    benchmark = read("/v1/leadforge/paired-report")
    if benchmark and benchmark.get("summary"):
        st.subheader("Saved rankings on simulated holdouts")
        st.caption(
            "LeadForge timing v1, paired runs 1–8. Day 14 / 30 rank only leads still open at "
            "scoring. See Paired report for the full comparison and timing details."
        )
        summary = benchmark["summary"]
        names = ("M5 day 14 · equal slots", "M5 day 30 · equal slots")
        table(
            [
                {
                    "Protocol": name,
                    "Runs": len(summary["runs"]),
                    "Median gap (pp)": f"{100 * stats['model_precision_gap_median']:+.2f}",
                    "Range (pp)": " to ".join(
                        f"{100 * value:+.2f}" for value in stats["model_precision_gap_range"]
                    ),
                    "Wins / ties / losses": f"{stats['wins']} / {stats['ties']} / {stats['loses']}",
                }
                for name in names
                if (stats := summary["comparisons"].get(name))
            ]
        )
        row = benchmark["row"]
        st.caption("Run 1 example · Seeds 43 / 44 · Equal slots from the smaller monthly 20% pool")
        table(
            [
                {
                    "Scoring day": day,
                    "Eligible leads": row["eligibility"][f"milestone_5_day_{day}"],
                    **paired_precision(row["milestone_5"][day]["at_equal_monthly_slots"]),
                }
                for day in ("14", "30")
            ]
        )
        st.caption(
            "The benchmark measures simulated ranking and observed lead time. A prospective "
            "pilot is needed to measure conversion lift or attributable ROI."
        )


def show_handoff(handoff):
    if message := st.session_state.pop("handoff_message", None):
        st.success(message)
    left, center, right = st.columns(3)
    left.metric("Delivery", handoff["delivery"].replace("_", " ").capitalize())
    center.metric("Task lifecycle", handoff["task"].capitalize())
    right.metric("Attempts", handoff["attempts"])
    st.write(f"Owner {handoff['owner'] or 'Needs review'}")
    if handoff["due_at"]:
        st.write(f"Due {handoff['due_at']} UTC")
    if handoff["external_id"]:
        st.text(f"Mock CRM receipt: {handoff['external_id']}")
    if handoff["error_code"]:
        st.warning(f"Delivery status detail: {handoff['error_code']}")
    if handoff["overdue_at"]:
        st.caption(f"Overdue escalation recorded {handoff['overdue_at']}")
    if handoff["task"] in {"open", "overdue"}:
        reason = st.text_input("Completion reason", max_chars=255)
        if st.button("Mark task complete", disabled=not reason.strip()):
            handoff_request(
                f"/v1/leadforge/handoffs/{handoff['proposal_id']}/complete",
                {"reason": reason},
                "Task completed.",
            )
    if st.checkbox("Show handoff trace"):
        trace = inspect_event(handoff["workflow_id"])
        if trace and handoff["delivery"] in {"pending", "retry", "failed"}:
            if st.button("Reconcile mock receipt"):
                handoff_request(
                    f"/v1/events/{handoff['workflow_id']}/reconcile",
                    {"expected_generation": trace["generation"]},
                    "Reconciliation recorded.",
                    request_key=str(uuid4()),
                )
            if handoff["delivery"] == "failed" and st.button("Retry without demo fault"):
                handoff_request(
                    f"/v1/events/{handoff['workflow_id']}/retry",
                    {"expected_generation": trace["generation"], "clear_demo_failure": True},
                    "Task queued for retry.",
                    request_key=str(uuid4()),
                )

    handoff_feedback(handoff["proposal_id"], handoff["delivery"] == "succeeded")


def approved_handoff(proposal):
    st.subheader("Mock CRM handoff")
    endpoint = f"/v1/leadforge/handoffs/{proposal['id']}"
    state = read(endpoint)
    if state is None:
        return
    current = state["handoff"]
    if current:
        show_handoff(current)
    else:
        st.caption("Dispatch creates one assigned task in the mock CRM.")
    faults = {
        "none": "None",
        "transient_once": "One-time failure",
        "permanent": "Permanent failure",
    }
    failure = "none"
    if not current:
        failure = st.selectbox("Mock delivery fault", list(faults), format_func=faults.get)
    if st.button("Replay dispatch" if current else "Dispatch approved task"):
        handoff_request(
            endpoint,
            {
                "revision": proposal["revision"],
                "payload_digest": proposal["payload_digest"],
                "demo_failure": failure,
            },
            "Existing handoff found." if current else "Handoff saved.",
        )


def crm_handoffs():
    st.caption("Assigned mock tasks and their local lifecycle")
    page = st.number_input("Handoff page", min_value=1, max_value=1000, step=1)
    response = read("/v1/leadforge/handoffs", offset=(page - 1) * 25)
    if response is None:
        return
    items = {item["proposal_id"]: item for item in response["items"]}
    if not items:
        st.info("No handoffs on this page. Dispatch an approved task from Sales Workbench.")
        return
    selected = st.selectbox(
        "Inspect handoff",
        list(items),
        format_func=lambda key: f"Proposal {key} · {items[key]['delivery']}",
    )
    if response["has_more"]:
        st.caption("More handoffs on the next page.")
    show_handoff(items[selected])


def recommendation_panel(review, snapshot):
    st.subheader("Next best action")
    st.caption("Review and approve a local proposal. Approval creates no CRM or messaging action.")
    if message := st.session_state.pop("recommendation_saved", None):
        st.success(message)
    endpoint = "/v1/leadforge/recommendations"
    data = read(endpoint, review_id=review["id"])
    if data is None:
        return
    proposals = data["proposals"]
    latest = proposals[0] if proposals else None
    dismissed = latest and latest["status"] in ("deferred", "rejected")
    if latest is None or latest["review_id"] != review["id"] or dismissed:
        reconsider = None
        if dismissed:
            st.info("The last proposal was dismissed. Enter a reason to reconsider this snapshot.")
            reconsider = st.text_input("Reason to reconsider", max_chars=255)
        if st.button("Generate proposal", disabled=bool(dismissed and not reconsider.strip())):
            save_recommendation(
                endpoint,
                {
                    "review_id": review["id"],
                    "snapshot_id": snapshot["snapshot_id"],
                    "reconsider_reason": reconsider,
                },
                "Proposal saved.",
            )
    if latest is None:
        return

    state = latest["status"].capitalize()
    st.write(f"{state} · Revision {latest['revision']} · {latest['version']}")
    payload = latest["payload"]
    st.text(f"{RECOMMENDATION_ACTIONS[payload['action']]} — {payload['title']}")
    st.text(payload["instructions"])
    st.text(latest["original"]["rationale"])
    st.caption(latest["original"]["uncertainty"])
    missing = latest["original"]["missing_information"]
    if missing:
        st.write("Open information", ", ".join(missing))
    evidence = recommendation_evidence(snapshot)
    with st.expander("Cited evidence", expanded=True):
        table(
            [
                {
                    "Reference": ref,
                    "Source file": evidence[ref]["source"],
                    "Available at": evidence[ref]["available_at"],
                    "Recorded fields": " · ".join(
                        f"{label}: {value}"
                        for label, value in evidence[ref]["fields"].items()
                        if value is not None
                    ),
                }
                for ref in payload["evidence_refs"]
                if ref in evidence
            ],
            "The cited evidence is unavailable in this view.",
        )
    if latest["status"] == "pending" and latest["review_id"] == review["id"]:
        recommendation_disposition(latest, evidence, endpoint)
    if latest["status"] == "approved" and latest["review_id"] == review["id"]:
        approved_handoff(latest)
    recommendation_history(proposals)


def recommendation_disposition(proposal, evidence, endpoint):
    payload = proposal["payload"]
    editing = st.checkbox(
        "Edit proposal", key=f"proposal-edit-{proposal['id']}-{proposal['revision']}"
    )
    edited = None
    if editing:
        action = st.selectbox(
            "Action",
            list(RECOMMENDATION_ACTIONS),
            index=list(RECOMMENDATION_ACTIONS).index(payload["action"]),
            format_func=RECOMMENDATION_ACTIONS.get,
        )
        title = st.text_input("Action title", payload["title"], max_chars=255)
        instructions = st.text_area("Instructions", payload["instructions"], max_chars=1000)
        refs = st.multiselect(
            "Evidence records",
            list(evidence),
            default=payload["evidence_refs"],
            format_func=lambda ref: (
                f"{evidence[ref]['source']} · row {evidence[ref]['source_row']}"
            ),
            max_selections=8,
        )
        edited = {
            "action": action,
            "title": title,
            "instructions": instructions,
            "evidence_refs": refs,
        }
        choice = "edit"
    else:
        choice = st.radio(
            "Proposal disposition",
            ["approve", "defer", "reject"],
            format_func=str.capitalize,
            horizontal=True,
        )
    reason = st.text_input("Proposal decision reason", max_chars=255)
    valid = not editing or bool(title.strip() and instructions.strip() and refs)
    if st.button(
        "Save revised draft" if editing else f"{choice.capitalize()} proposal",
        disabled=not (valid and reason.strip()),
    ):
        save_recommendation(
            f"{endpoint}/{proposal['id']}/dispositions",
            {
                "decision": choice,
                "reason": reason,
                "revision": proposal["revision"],
                "payload_digest": proposal["payload_digest"],
                "edited_payload": edited,
            },
            "Revised draft saved for approval." if editing else "Disposition saved.",
        )


def workbench_decisions(cohort, day, budget, lead_id, view, snapshot):
    state = read("/v1/leadforge/workbench/decisions", cohort=cohort)
    if state is None:
        return
    st.subheader("Operator decisions")
    st.caption("Saved review decisions are separate from the historical replay.")
    active = state["active"]
    st.metric("Active review selections", len(active))
    policy = view["policy"]
    if active:
        bound = active[0]["policy"]
        st.caption(f"Active plan · Day {bound['day']} · {bound['budget']} · {bound['slots']} slots")
    if snapshot and snapshot.get("score", {}).get("status") == "Scored":
        current = next((item for item in active if item["lead_id"] == lead_id), None)
        alternatives = {
            item["id"]: item["lead_id"] for item in active if item["lead_id"] != lead_id
        }
        compatible = not active or (bound["day"], bound["budget"]) == (day, budget)
        if not compatible:
            st.info("Return to the active plan and defer its selections before changing policy.")
        choices = ["defer"]
        if not current and len(active) < policy["slots"]:
            choices.insert(0, "select")
        if alternatives and not current:
            choices.append("override")
        action = st.selectbox("Decision", choices, format_func=str.capitalize)
        replacement = None
        if action == "override":
            replacement = st.selectbox(
                "Replace active decision",
                list(alternatives),
                format_func=lambda key: alternatives[key],
            )
        if action == "defer" and current:
            replacement = current["id"]
        method = st.radio(
            "Ranking basis", ["model", "rules"], horizontal=True, format_func=str.capitalize
        )
        reason = st.text_input("Decision reason", max_chars=255)
        if st.button("Save review decision", disabled=not (reason.strip() and compatible)):
            try:
                client.request(
                    "POST",
                    "/v1/leadforge/workbench/decisions",
                    body={
                        "request_id": str(uuid4()),
                        "cohort": cohort,
                        "day": day,
                        "budget": budget,
                        "lead_id": lead_id,
                        "snapshot_id": snapshot["snapshot_id"],
                        "action": action,
                        "method": method,
                        "reason": reason,
                        "replaces_id": replacement,
                    },
                )
            except APIError as exc:
                if exc.status == 409:
                    st.error("The active plan or slots have changed. Refresh and try again.")
                else:
                    st.error(exc.message)
            else:
                st.session_state["workbench_saved"] = True
                st.rerun()
    if st.session_state.pop("workbench_saved", False):
        st.success("Review decision saved.")
    selection = next(
        (
            item
            for item in active
            if snapshot and item["snapshot_id"] == snapshot.get("snapshot_id")
        ),
        None,
    )
    if selection:
        recommendation_panel(selection, snapshot)
    with st.expander("Decision history", expanded=bool(state["history"])):
        table(
            [
                {
                    "Decision": entry["id"],
                    "Lead": entry["lead_id"],
                    "Action": entry["action"],
                    "Actor": entry["actor"],
                    "Time (UTC)": entry["created_at"],
                    "Reason": entry["reason"],
                    "Day": entry["policy"]["day"],
                    "Budget": entry["policy"]["budget"],
                    "Ranking basis": entry["policy"]["method"],
                    "Replaces": entry["replaces_id"],
                    "Snapshot": entry["snapshot_id"],
                }
                for entry in state["history"]
            ],
            "No review decisions for this cohort.",
        )


def sales_workbench():
    st.caption("Run 1 timing holdout · Simulated review queues")
    catalog = read("/v1/leadforge/workbench/cohorts")
    if not catalog or not catalog["cohorts"]:
        return
    left, center, right = st.columns(3)
    cohort = left.selectbox("Acquisition month", catalog["cohorts"])
    day = center.selectbox("Scoring day", [30, 14])
    budget = right.selectbox(
        "Monthly review budget",
        ["20%", "10%", "30%", "equal"],
        format_func=lambda key: "Equal monthly slots" if key == "equal" else key,
    )
    view = read("/v1/leadforge/workbench/queue", cohort=cohort, day=day, budget=budget)
    if view is None:
        return
    columns = st.columns(5)
    for column, label, value in zip(
        columns,
        ("Eligible leads", "Slots per queue", "Model selected", "Rules selected", "Overlap"),
        (
            view["eligible"],
            view["policy"]["slots"],
            view["model_selected"],
            view["rules_selected"],
            view["overlap"],
        ),
        strict=True,
    ):
        column.metric(label, value)
    selected_only = st.checkbox("Show only leads selected by either ranking", value=True)
    search = st.text_input("Filter by lead ID")
    visible = [
        item
        for item in view["items"]
        if search.lower() in item["lead_id"].lower()
        and (not selected_only or item["model_selected"] or item["rules_selected"])
    ]
    st.caption(f"Showing {len(visible)} leads. Display filters leave allocations unchanged.")
    table(
        [
            {
                "Lead": item["lead_id"],
                "Model rank": item["model_rank"],
                "Model score": item["model_score"],
                "Model selected": item["model_selected"],
                "Rules rank": item["rules_rank"],
                "Rules score": item["rules_score"],
                "Rules selected": item["rules_selected"],
            }
            for item in sorted(visible, key=lambda row: row["model_rank"])
        ],
        "No leads match the display filters.",
    )
    snapshot = None
    lead_id = st.selectbox("Inspect ranked lead", [""] + [item["lead_id"] for item in visible])
    replay_id = st.text_input("Replay another lead ID", placeholder="Enter a lead in this cohort")
    if replay_id.strip() or lead_id:
        st.subheader("Historical replay")
        workbench_replay(cohort, replay_id.strip() or lead_id, budget)
    if lead_id:
        snapshot = read("/v1/leadforge/profile", dataset=view["dataset"], day=day, lead_id=lead_id)
        if snapshot and st.checkbox("Show lead profile"):
            display_profile(snapshot)
    workbench_decisions(cohort, day, budget, lead_id, view, snapshot)


def leadforge():
    st.caption("LeadForge-derived simulation · Day 30 scoring · Top 20% review capacity per cohort")
    try:
        queue = client.get("/v1/leadforge")
    except APIError as exc:
        if exc.status == 404:
            st.info("Run scripts/evaluate_leadforge.py after generating the pinned bundle.")
        else:
            st.error(exc.message)
        return
    report = queue["report"]
    result = report["overall"]
    left, right, difference = st.columns(3)
    for column, key, title in ((left, "model", "Model"), (right, "rules", "Rules")):
        column.metric(f"{title} precision at K", f"{result[f'{key}_precision_at_K']:.1%}")
        column.caption(
            f"{result[f'{key}_positive_labels_captured']} positive labels / "
            f"{result[f'{key}_K']} reviewed"
        )
    delta = result["precision_difference"] * 100
    low, high = (
        bound * 100 for bound in result["precision_difference_95pct_account_cluster_interval"]
    )
    difference.metric("Model minus rules", f"{delta:+.2f} pp")
    difference.caption(f"95% account-cluster interval: {low:+.2f} to {high:+.2f} pp")
    st.caption(
        f"{result['eligible']:,} held-out leads · {result['positive_labels']} positive labels"
    )
    st.write(
        "The evaluation ranks the 90-day label. Reliable day-30 closure status is unavailable."
    )
    with st.expander("Cohort results, account overlap and cutoff checks"):
        st.json(report)
    cohort = st.selectbox("Creation cohort", [row["cohort"] for row in report["cohorts"]])
    ranking = st.radio("Ranking", ["Model", "Rules"], horizontal=True).lower()
    data = read("/v1/leadforge", cohort=cohort)
    if not data or data["run_id"] != queue["run_id"]:
        return
    rows = sorted(data["items"], key=lambda item: item[f"{ranking}_rank"])
    table(
        [
            {
                "Rank": item[f"{ranking}_rank"],
                "Lead": item["lead_id"],
                "Account": item["account"]["company_name"],
                "Contact title": item["contact"]["job_title"],
                "Score": item[f"{ranking}_score"],
                "Within review capacity": item[f"{ranking}_selected"],
            }
            for item in rows
        ]
    )
    if not rows:
        return
    by_id = {row["lead_id"]: row for row in rows}
    selected = st.selectbox(
        "Inspect lead",
        list(by_id),
        format_func=lambda key: (
            f"{by_id[key][f'{ranking}_rank']} · {by_id[key]['account']['company_name']} · {key}"
        ),
    )
    snapshot = by_id[selected]
    st.write(f"Day 30 cutoff (UTC): {snapshot['score_at']}")
    st.write(f"Account: {snapshot['account']['company_name'] or 'Unavailable'}")
    st.write(f"Contact title: {snapshot['contact']['job_title'] or 'Unavailable'}")
    st.write("Missing scoring fields:", ", ".join(snapshot["missing_fields"]) or "None")
    st.caption("The source snapshot does not supply verified domains or contact emails.")
    with st.expander("Day 30 scoring inputs and model contributions", expanded=True):
        table(
            [
                {"Scoring input": key, "Value": str(value) if value is not None else "Unavailable"}
                for key, value in snapshot["features"].items()
            ]
        )
        table(snapshot["score_evidence"])
        st.caption("The contribution values are in log-odds relative to the fitted intercept.")
    if st.checkbox("Open Lead Intelligence 360 profile"):
        profile = read(
            "/v1/leadforge/profile", dataset="leadforge-day30-v1", day=30, lead_id=selected
        )
        if profile:
            display_profile(profile)
    if snapshot["model_selected"]:
        st.caption(
            "Mock routing uses reserved .example aliases and synthetic US consulting inputs."
        )
        scenario = st.selectbox(
            "Mock workflow scenario",
            ["standard", "retry", "ambiguous"],
            format_func={
                "standard": "Standard",
                "retry": "Transient task failure",
                "ambiguous": "Missing identity evidence",
            }.get,
        )
        if st.button("Submit to mock workflow", disabled=not enabled):
            try:
                result = client.request(
                    "POST",
                    "/v1/leadforge/submit",
                    body={"run_id": data["run_id"], "lead_id": selected, "scenario": scenario},
                )
            except APIError as exc:
                st.error(exc.message)
            else:
                st.session_state["leadforge_submission"] = result
                st.session_state["selected_event"] = result["event_id"]
                st.session_state["event_input"] = result["event_id"]
    else:
        st.caption(
            "Only leads within the model queue’s review capacity can enter the mock workflow."
        )
    submission = st.session_state.get("leadforge_submission")
    if submission:
        st.subheader("Last LeadForge submission")
        st.write(submission["status"].capitalize())
        inspect_event(submission["event_id"])


def intake():
    st.write("Submit a fictional inquiry through the same authenticated API used by integrations.")
    scenario = st.selectbox("Scenario preset", SCENARIOS, key="scenario")
    form_keys = (
        "company_name",
        "company_domain",
        "contact_name",
        "contact_email",
        "interest",
        "country",
        "source",
        "external_event_id",
    )
    if st.session_state.get("preset_loaded") != scenario or any(
        key not in st.session_state for key in form_keys
    ):
        st.session_state.update(
            {
                "company_name": "Northstar Fabrication",
                "company_domain": "northstar.example" if scenario != "Missing evidence" else "",
                "contact_name": "Morgan Lee" if scenario != "Missing evidence" else "",
                "contact_email": "morgan@northstar.example"
                if scenario != "Missing evidence"
                else "",
                "interest": "industrial automation consulting",
                "country": "US" if scenario != "Missing evidence" else "",
                "source": "local_ui_demo",
                "external_event_id": f"ui-{uuid4().hex[:12]}",
                "preset_loaded": scenario,
            }
        )
    with st.form("lead_form"):
        left, right = st.columns(2)
        with left:
            st.text_input("Company name", key="company_name")
            st.text_input("Company domain", key="company_domain")
            st.text_input("Contact name", key="contact_name")
            st.text_input("Contact email", key="contact_email")
        with right:
            st.text_area("Interest", key="interest")
            st.text_input("Country code", key="country")
            st.text_input("Source", key="source")
            st.text_input("External event ID", key="external_event_id")
        submitted = st.form_submit_button("Submit synthetic lead", disabled=not enabled)
    if not enabled:
        st.info("Scenario submissions need a reachable API in local demo mode.")
    if submitted:
        values = st.session_state
        payload = {
            "source": values["source"],
            "external_event_id": values["external_event_id"],
            "company": {
                "name": values["company_name"] or None,
                "domain": values["company_domain"] or None,
            },
            "contact": {
                "name": values["contact_name"] or None,
                "email": values["contact_email"] or None,
            },
            "interest": values["interest"] or None,
            "country": values["country"] or None,
            "submitted_at": datetime.now(UTC).isoformat(),
            "demo_failure": "transient_once" if scenario == "Transient CRM failure" else "none",
        }
        previous = st.session_state.get("last_payload")
        if previous and {k: v for k, v in previous.items() if k != "submitted_at"} == {
            k: v for k, v in payload.items() if k != "submitted_at"
        }:
            payload["submitted_at"] = previous["submitted_at"]
        # Retain the exact attempted body even when the response is uncertain.
        st.session_state["last_payload"] = payload
        try:
            remember(payload)
        except APIError as exc:
            st.session_state.pop("last_submission", None)
            st.error(exc.message)
    if st.session_state.get("last_payload"):
        if st.button("Replay exact last submission", key="replay", disabled=not enabled):
            try:
                remember(st.session_state["last_payload"])
                st.session_state["after_submission"] = client.get("/v1/metrics")
            except APIError as exc:
                st.error(exc.message)
        result = st.session_state.get("last_submission")
        if result:
            st.info(
                f"API response: HTTP {result['http_status']} · {result['status']}. "
                "Acceptance is durable; completion is observed separately below."
            )
            st.json(result)
            if result["status"] == "duplicate" and st.session_state.get("after_submission"):
                before = st.session_state["before_submission"]
                after = st.session_state["after_submission"]
                table(
                    [
                        {"Count": key, "Before replay": before[key], "After replay": after[key]}
                        for key in COUNTS
                    ]
                )
                if all(before[key] == after[key] for key in COUNTS):
                    st.success(
                        "The backend reports unchanged logical event, entity, "
                        "action and receipt counts."
                    )
                else:
                    st.warning(
                        "Counts changed during replay observation. Other in-flight work "
                        "may have completed; inspect its trace."
                    )
            inspect_event(result["event_id"])


def explorer(mock=False):
    catalog = read("/v1/catalog")
    if not catalog:
        return
    resources = [
        row
        for row in catalog["resources"]
        if not mock or row["resource"] in {"mock_crm_records", "mock_crm_receipts", "crm_mappings"}
    ]
    if mock:
        order = {"mock_crm_records": 0, "mock_crm_receipts": 1, "crm_mappings": 2}
        resources.sort(key=lambda item: order[item["resource"]])
        st.info(
            "MOCK CRM · These are actual stored simulator records and receipts. "
            "No live CRM is connected."
        )
    resource = st.selectbox(
        "Record collection", [row["resource"] for row in resources], key=f"collection_{mock}"
    )
    metadata = next(row for row in resources if row["resource"] == resource)
    st.caption(metadata["description"])
    scope = st.checkbox("Only records linked to the selected event", key=f"scope_{mock}")
    event_id = st.session_state.get("selected_event") if scope else None
    if scope and not event_id:
        st.info("Select or submit an event first in Workflows or Lead intake.")
        return
    if event_id:
        st.caption(f"Selected event: {event_id}")
    left, right = st.columns(2)
    limit = left.selectbox("Rows per page", [10, 25, 50], key=f"limit_{mock}")
    number = right.number_input(
        "Page number", min_value=1, max_value=20000, step=1, key=f"page_number_{mock}"
    )
    data = read(
        f"/v1/records/{resource}", limit=limit, offset=(number - 1) * limit, event_id=event_id
    )
    if data:
        if data["storage"] == "not_implemented":
            st.info("This model is not implemented. No placeholder records are shown.")
        else:
            st.caption(
                f"Storage: {data['storage']} · {data['total']} matching records · page {number} · "
                f"{'More records available' if data['has_more'] else 'End of results'}"
            )
            table(data["items"])
        st.caption(
            "Read-only API projection. Raw payloads and credentials are omitted; "
            "contact emails are redacted."
        )


if page == "Overview":
    st.write("Follow synthetic inquiries from intake to a traceable decision and mock CRM result.")
    modules()
    metrics = read("/v1/metrics")
    if metrics:
        st.subheader("What the system has processed")
        counters(metrics)
        table(
            [
                {"Workflow state": key, "Count": value}
                for key, value in metrics["workflows_by_status"].items()
            ],
            "No workflows yet. Open Lead intake to submit the first synthetic inquiry.",
        )
    st.caption(
        "Use the sidebar to submit an inquiry, inspect a workflow, "
        "or browse the records it created."
    )
elif page == "LeadForge":
    leadforge()
elif page == "Lead Intelligence 360":
    intelligence()
elif page == "Sales Workbench":
    sales_workbench()
elif page == "CRM Handoffs":
    crm_handoffs()
elif page == "Feedback & Evaluation":
    feedback_evaluation()
elif page == "Paired report":
    paired_report()
elif page == "Lead intake":
    intake()
elif page == "Workflows":
    number = st.number_input("Workflow page", min_value=1, step=1, key="workflow_page")
    runs = read("/v1/workflows", limit=25, offset=(number - 1) * 25)
    if runs:
        table(runs["items"], "No workflows on this page. Submit a synthetic lead to begin.")
        choices = [row["event_id"] for row in runs["items"]]
        if choices:

            def choose_event():
                chosen = st.session_state["chosen_event"]
                if chosen:
                    st.session_state["selected_event"] = chosen
                    st.session_state["event_input"] = chosen

            st.selectbox(
                "Choose a listed event", [""] + choices, key="chosen_event", on_change=choose_event
            )
    selected = st.text_input(
        "Event UUID to inspect", value=st.session_state.get("selected_event", ""), key="event_input"
    )
    if selected:
        st.session_state["selected_event"] = selected
        inspect_event(selected)
elif page == "Data explorer":
    explorer()
elif page == "Mock CRM":
    explorer(mock=True)
elif page == "Operations":
    modules()
    metrics = read("/v1/metrics")
    if metrics:
        counters(metrics)
        st.subheader("Action states")
        table(
            [
                {"Action state": key, "Count": value}
                for key, value in metrics["actions_by_status"].items()
            ]
        )
    if diagnostics:
        st.subheader("Measured operations")
        st.caption(
            f"Window: {diagnostics['window_seconds']} seconds · "
            f"Observed at {diagnostics['measured_at']}"
        )
        table(
            [
                {"Measure": label, "Value": value}
                for label, value in {
                    "Completed in window": diagnostics["completed_in_window"],
                    "Completions / second in window": diagnostics["completed_per_second_in_window"],
                    "Completion latency p50 (seconds)": diagnostics["completed_latency_seconds"][
                        "p50"
                    ],
                    "Completion latency p95 (seconds)": diagnostics["completed_latency_seconds"][
                        "p95"
                    ],
                    "Recent action retries": diagnostics["action_retries_in_window"],
                    "Terminal failures": diagnostics["terminal_failures"],
                    "Needs review": diagnostics["needs_review"],
                }.items()
            ]
        )
        st.subheader("Current backlog")
        table([diagnostics["backlog"]])
        st.caption(
            "Source: authenticated /v1/metrics and /v1/diagnostics SQL-backed endpoints. "
            "Empty latency samples are unmeasured. "
            "Heartbeats are observations, not a processing guarantee. "
            "Mock provider fees are zero; infrastructure and labor costs are not measured."
        )
