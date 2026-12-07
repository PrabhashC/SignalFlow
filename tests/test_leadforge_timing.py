import pandas as pd
import pytest

from gtm_engine.prioritization.data import CATEGORICAL, FEATURES, model_frame
from gtm_engine.prioritization.timing import actionable, require_mature


def test_terminal_boundaries_and_outcomes_do_not_enter_features():
    origin = pd.Timestamp("2024-01-01", tz="UTC")
    ids = ["won_at_cutoff", "lost_at_cutoff", "won_day_15", "won_day_90", "lost_later", "open"]
    frame = pd.DataFrame(
        {
            **{name: "input" if name in CATEGORICAL else 0 for name in FEATURES},
            "lead_id": ids,
            "lead_created_at": origin,
            "score_at": origin + pd.Timedelta(days=14),
        }
    )
    events = pd.DataFrame(
        {
            "lead_id": ids[:-1],
            "closed_at": origin + pd.to_timedelta([14, 14, 15, 90, 40], unit="D"),
            "outcome": ["closed_won", "closed_lost", "closed_won", "closed_won", "closed_lost"],
        }
    )
    eligible, pool = actionable(frame, events, 90)
    assert eligible.lead_id.tolist() == ids[2:]
    assert eligible.actionable_label.tolist() == [True, True, False, False]
    assert eligible.days_to_conversion.dropna().tolist() == [1, 76]
    assert pool == {"total": 6, "excluded_closed_won": 1, "excluded_closed_lost": 1}
    assert tuple(model_frame(eligible).columns) == FEATURES
    with pytest.raises(ValueError, match="outside observed label window"):
        actionable(frame, events.assign(closed_at=origin + pd.Timedelta(days=91)), 90)


def test_label_maturity_requires_strict_chronological_separation():
    origin = pd.Timestamp("2024-01-01", tz="UTC")
    train = pd.DataFrame({"lead_created_at": [origin]})
    following = pd.DataFrame({"score_at": [origin + pd.Timedelta(days=90)]})
    with pytest.raises(ValueError, match="not matured"):
        require_mature(train, following, 90)
    following["score_at"] += pd.Timedelta(days=1)
    assert require_mature(train, following, 90)["first_score"] == following.score_at[0].isoformat()
