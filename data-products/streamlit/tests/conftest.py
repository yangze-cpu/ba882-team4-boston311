"""Small hand-made marts, so page tests run with no BigQuery and no network.

Three services over six weeks. Sidewalk Repair has no city goal and no eligible cases in its
latest week (so its rates are missing there); Needle Pickup has nothing eligible in 28 days.
"""

import sys
from pathlib import Path

import pandas as pd
import pytest

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

import data  # noqa: E402

WEEKS = pd.date_range("2026-09-28", periods=6, freq="W-MON")
AS_OF = pd.Timestamp("2026-11-03 20:00:47", tz="UTC")


def _weekly() -> pd.DataFrame:
    rows = []
    spec = {
        # service: (opened per week, on-time rate per week, median days to close)
        "Pothole": ([70, 82, 76, 66, 59, 20], [0.30, 0.36, 0.35, 0.36, 0.34, 0.25], 0.9),
        "Street Light Outage": ([120, 110, 132, 99, 105, 79], [0.48, 0.52, 0.40, 0.39, 0.37, None], 6.5),
        "Sidewalk Repair": ([30, 28, 35, 31, 33, 12], [0.20, 0.18, 0.17, 0.15, 0.16, None], 21.0),
    }
    for service, (opened, rates, median_days) in spec.items():
        for week, n, rate in zip(WEEKS, opened, rates):
            eligible = 0 if rate is None else n
            overdue = None if rate is None else round(n * (1 - rate))
            closed = round(n * 0.7)
            rows.append({
                "service_name": service,
                "week_start": week,
                "is_model_service": service != "Sidewalk Repair",
                "cases_opened": n,
                "cases_closed": closed,
                "eligible_cases": eligible,
                "overdue_cases": overdue,
                "overdue_rate": None if rate is None else 1 - rate,
                "on_time_rate": rate,
                "median_days_to_close": median_days,
                "open_now": n - closed,
                "open_past_target_now": 0 if rate is None else round((n - closed) * 0.9),
            })
    return pd.DataFrame(rows)


def _snapshot() -> pd.DataFrame:
    return pd.DataFrame([
        {"service_name": "Pothole", "is_model_service": True, "city_goal": 0.80,
         "open_now": 522, "open_past_target_now": 522, "share_of_open_past_target": 1.0,
         "opened_last_7d": 57, "closed_last_7d": 36, "opened_last_28d": 290,
         "on_time_rate_last_28d": 0.3406, "eligible_last_28d": 311},
        {"service_name": "Street Light Outage", "is_model_service": True, "city_goal": 0.80,
         "open_now": 1101, "open_past_target_now": 935, "share_of_open_past_target": 0.8492,
         "opened_last_7d": 121, "closed_last_7d": 60, "opened_last_28d": 420,
         "on_time_rate_last_28d": 0.3746, "eligible_last_28d": 247},
        {"service_name": "Sidewalk Repair", "is_model_service": False, "city_goal": None,
         "open_now": 2044, "open_past_target_now": 2044, "share_of_open_past_target": 1.0,
         "opened_last_7d": 132, "closed_last_7d": 35, "opened_last_28d": 540,
         "on_time_rate_last_28d": 0.1742, "eligible_last_28d": 533},
        {"service_name": "Needle Pickup", "is_model_service": False, "city_goal": None,
         "open_now": 0, "open_past_target_now": 0, "share_of_open_past_target": None,
         "opened_last_7d": 3, "closed_last_7d": 3, "opened_last_28d": 9,
         "on_time_rate_last_28d": None, "eligible_last_28d": 0},
    ]).assign(data_as_of=AS_OF)


def _benchmark() -> pd.DataFrame:
    rows = []
    spec = {
        "Pothole": [0.33, 0.41, 0.36, 0.45, 0.38, 0.47],
        "Street Light Outage": [0.52, 0.58, 0.44, 0.39, 0.42, None],
    }
    for service, rates in spec.items():
        for week, rate in zip(WEEKS, rates):
            rows.append({
                "service_name": service,
                "week_start": week,
                "eligible_cases": 0 if rate is None else 60,
                "on_time_rate_311": None if rate is None else rate - 0.05,
                "on_time_rate_cityscore": rate,
                "city_goal": 0.80,
                "score": None if rate is None else rate / 0.80,
            })
    return pd.DataFrame(rows)


def _neighborhoods() -> pd.DataFrame:
    frame = pd.DataFrame(
        [
            ("Pothole", "Dorchester", 120, 100, 70, 30, 25),
            ("Pothole", "Roxbury", 80, 60, 30, 20, 12),
            ("Pothole", "Back Bay", 40, 40, 10, 5, 4),
            ("Pothole", "Longwood", 6, 4, 3, 2, 2),              # too few judged cases to rate
            ("Street Light Outage", "Dorchester", 200, 150, 90, 60, 50),
            ("Street Light Outage", "Roxbury", 90, 80, 60, 30, 25),
            ("Sidewalk Repair", "Dorchester", 50, 50, 45, 40, 40),
            ("Needle Pickup", "Fenway", 9, 3, 0, 0, 0),          # nothing to rate anywhere
        ],
        columns=["service_name", "neighborhood", "cases_opened", "eligible_cases", "overdue_cases",
                 "open_now", "open_past_target_now"],
    )
    frame["overdue_rate"] = frame["overdue_cases"] / frame["eligible_cases"]
    frame["on_time_rate"] = 1 - frame["overdue_rate"]
    return frame


# --- the model team's views (Early Warning page) ------------------------------------------------
# The clock is fixed at NOW. Ten open streetlight cases scored Nov 23: six flagged (score 0.5+,
# SL-106 exactly at the cut), three of those reach their target within 3 days of NOW (SL-104 is
# already a day past it). Flagged by neighborhood: North End 3, Dorchester 2, Back Bay 1.
NOW = pd.Timestamp("2026-11-24 14:00", tz="UTC")
SCORED = pd.Timestamp("2026-11-23")


def _at_risk() -> pd.DataFrame:
    rows = [
        # case, neighborhood, team, district, score, days since opened
        ("SL-101", "North End", "PWD Street Lighting", "1B", 0.88, 12.5),
        ("SL-102", "North End", "PWD Street Lighting", "1B", 0.81, 4.0),
        ("SL-103", "Dorchester", "PWD Street Lighting", "7", 0.74, 13.5),
        ("SL-104", "North End", "BTD Asset Management", "1B", 0.66, 15.0),
        ("SL-105", "Dorchester", "PWD Street Lighting", "7", 0.58, 2.0),
        ("SL-106", "Back Bay", "PWD Street Lighting", "10A", 0.50, 8.0),
        ("SL-107", "Back Bay", "PWD Street Lighting", "10A", 0.49, 9.0),
        ("SL-108", "Roxbury", "PWD Street Lighting", "10A", 0.42, 12.0),
        ("SL-109", "Roxbury", "PWD Street Lighting", "10A", 0.31, 1.0),
        ("SL-110", "Dorchester", "PWD Street Lighting", "7", 0.17, 3.0),
    ]
    frame = pd.DataFrame(rows, columns=["case_id", "neighborhood", "team_at_open",
                                        "public_works_district", "overdue_prob", "age_days"])
    frame["open_date"] = NOW - pd.to_timedelta(frame.pop("age_days"), unit="D")
    frame["risk_pct_rank"] = frame["overdue_prob"].rank(ascending=False, method="min").sub(1) / (len(frame) - 1)
    return frame.assign(service_name="Street Light Outage", target_window_hours=336,
                        scored_date=SCORED, training_run_id="run_20261116")


def pothole_scores() -> pd.DataFrame:
    """Two open potholes (24-hour target): one flagged in Roxbury, due in under a day."""
    return pd.DataFrame({
        "case_id": ["PH-201", "PH-202"], "service_name": "Pothole",
        "neighborhood": ["Roxbury", "Dorchester"], "team_at_open": "PWD Highway Maintenance",
        "public_works_district": ["10A", "7"], "open_date": [NOW - pd.Timedelta(hours=10)] * 2,
        "target_window_hours": 24, "overdue_prob": [0.77, 0.35], "scored_date": SCORED,
        "training_run_id": "run_20261116", "risk_pct_rank": [0.0, 1.0],
    })


def _model_health() -> pd.DataFrame:
    """An older run, the latest successful one, and a newer failed run with no metrics."""
    return pd.DataFrame({
        "run_id": ["run_20261109", "run_20261123", "run_20261124"],
        "created_at": pd.to_datetime(["2026-11-09 21:00", "2026-11-23 21:03", "2026-11-24 09:00"], utc=True),
        "status": ["success", "success", "failed"],
        "auc": [0.612, 0.654911, None], "baseline_auc": [0.600, 0.607125, None],
        "prec": [0.61, 0.691643, None], "rec": [0.52, 0.666667, None], "val_rows": [400, 591, None],
    })


def _live_eval() -> pd.DataFrame:
    """Twenty judged cases: 11 flagged (8 went overdue, 73%), 9 not (6, 67%); one still unknown."""
    probs = [0.8] * 11 + [0.3] * 9 + [0.6]
    actual = [1] * 8 + [0] * 3 + [1] * 6 + [0] * 3 + [None]
    return pd.DataFrame({
        "case_id": [f"LE-{n}" for n in range(len(probs))],
        "service_name": ["Pothole"] * 5 + ["Street Light Outage"] * (len(probs) - 5),
        "open_date": NOW - pd.Timedelta(days=20), "scored_date": pd.Timestamp("2026-11-16"),
        "training_run_id": "run_20261109", "overdue_prob": probs,
        "actual": pd.array(actual, dtype="Int64"),
    })


# --- GenAI closure quality (Closure Quality page) -----------------------------------------------
# Two closed weeks per service plus a partial latest week. Pothole totals: 100 closed, 60 with a
# comment: 12 repaired (8 on time), 33 handed off, 8 no issue, 3 duplicate, 2 no detail, 2 other;
# 40 reported on time. Streetlight totals: 90 closed, 60 with a comment: 36 repaired (21 on time),
# 3 handed off, 9 no issue, 6 duplicate, 4 no detail, 2 other; 60 reported on time.
def _closure_weekly() -> pd.DataFrame:
    cols = ["closed_cases", "closed_on_time", "labeled_cases", "repaired", "referred_to_other_party",
            "no_issue_found", "duplicate", "completed_no_detail", "other", "no_comment",
            "not_labeled_yet", "repaired_on_time"]
    rows = [
        ("Pothole", "2026-11-02", [45, 18, 28, 6, 15, 4, 1, 1, 1, 17, 0, 4]),
        ("Pothole", "2026-11-09", [50, 20, 30, 6, 16, 4, 2, 1, 1, 20, 0, 4]),
        ("Pothole", "2026-11-16", [5, 2, 2, 0, 2, 0, 0, 0, 0, 3, 0, 0]),       # partial week
        ("Street Light Outage", "2026-11-02", [45, 30, 30, 18, 2, 4, 3, 2, 1, 15, 0, 11]),
        ("Street Light Outage", "2026-11-09", [40, 27, 27, 16, 1, 5, 2, 2, 1, 13, 0, 9]),
        ("Street Light Outage", "2026-11-16", [5, 3, 3, 2, 0, 0, 1, 0, 0, 2, 0, 1]),  # partial
    ]
    return pd.DataFrame([{"service_name": s, "close_week_start": pd.Timestamp(w), **dict(zip(cols, v))}
                         for s, w, v in rows])


def _closure_cases() -> pd.DataFrame:
    rows = [
        ("C1", "Pothole", "Dorchester", "2026-11-12 15:00", "Resolved", "Pothole has been filled.",
         "repaired", "The crew filled the pothole.", True),
        ("C2", "Pothole", "Roxbury", "2026-11-13 15:00", "Resolved",
         "Violation issued. - We have notified BWSC, and they are scheduling repairs.",
         "referred_to_other_party", "BWSC was notified to schedule repairs.", True),
        ("C3", "Pothole", "Back Bay", "2026-11-10 15:00", "Noted", "Unable to Locate",
         "no_issue_found", "The crew could not locate it.", False),
        ("C4", "Street Light Outage", "Dorchester", "2026-11-11 15:00", "Resolved",
         "installed new 40watt fixture and photo cell light is on", "repaired",
         "A new fixture was installed.", True),
        ("C5", "Pothole", "Fenway", "2026-11-14 15:00", "Resolved", None, "no_comment", None, True),
    ]
    frame = pd.DataFrame(rows, columns=["case_id", "service_name", "neighborhood", "close_date",
                                        "city_closure_reason", "closure_comments", "closure_category",
                                        "genai_reason", "closed_on_time"])
    frame["close_date"] = pd.to_datetime(frame["close_date"], utc=True)
    return frame.assign(genai_model="gemini-3.7-flash")


# --- census tracts with ACS estimates (Equity page) ---------------------------------------------
# Nine tracts over two weeks (Nov 2 and Nov 9). T1..T8 have a poverty rate, so they make four
# poverty quartiles of two: (T1, T2) lowest ... (T7, T8) highest. T9 has no poverty estimate, T4
# no income estimate; T1's income is top-coded at $250,000 (censored). Income quartiles, highest
# first: (T1, T2), (T3, T5), (T6, T9), (T7, T8).
# Pothole: 10 due per tract a week; overdue by quartile 28, 29, 29, 29 of 40 (70.0%, 72.5% x3);
#   T9 5 of 5 in week 1 and 3 opened but none due in week 2. Total 120 of 165.
# Streetlight: 50 due per tract a week (60 opened); overdue 30, 25, 25, 20 per tract a week, so
#   60%, 50%, 50%, 40% by quartile (of 200 each); T9 25 of 50 in week 1 only. Total 425 of 850.
# Sidewalk Repair: T1 and T8, week 1 only, 9 of 10 each.
TRACTS = {
    # tract: (poverty rate, median income, income censored)
    "T1": (0.02, 250001.0, True), "T2": (0.05, 150000.0, False), "T3": (0.10, 90000.0, False),
    "T4": (0.12, None, False), "T5": (0.20, 70000.0, False), "T6": (0.25, 60000.0, False),
    "T7": (0.35, 40000.0, False), "T8": (0.45, 30000.0, False), "T9": (None, 55000.0, False),
}


def _tract_equity() -> pd.DataFrame:
    pothole = {"T1": (6, 7), "T2": (7, 8), "T3": (7, 7), "T4": (7, 8), "T5": (7, 7), "T6": (8, 7),
               "T7": (8, 7), "T8": (7, 7)}
    streetlight = {"T1": 30, "T2": 30, "T3": 25, "T4": 25, "T5": 25, "T6": 25, "T7": 20, "T8": 20}
    weeks = [pd.Timestamp("2026-11-02"), pd.Timestamp("2026-11-09")]
    rows = []   # (tract, service, week, opened, eligible, overdue)
    for tract, overdue in pothole.items():
        rows += [(tract, "Pothole", week, 10, 10, n) for week, n in zip(weeks, overdue)]
    for tract, overdue in streetlight.items():
        rows += [(tract, "Street Light Outage", week, 60, 50, overdue) for week in weeks]
    rows += [("T9", "Pothole", weeks[0], 5, 5, 5), ("T9", "Pothole", weeks[1], 3, 0, 0),
             ("T9", "Street Light Outage", weeks[0], 60, 50, 25),
             ("T1", "Sidewalk Repair", weeks[0], 10, 10, 9), ("T8", "Sidewalk Repair", weeks[0], 10, 10, 9)]
    frame = pd.DataFrame(rows, columns=["tract_geoid", "service_name", "week_start", "cases_opened",
                                        "eligible_cases", "overdue_cases"])
    frame["overdue_rate"] = (frame["overdue_cases"] / frame["eligible_cases"]).where(frame["eligible_cases"] > 0)
    acs = frame["tract_geoid"].map(TRACTS)
    frame["tract_poverty_rate"] = acs.str[0]
    frame["tract_poverty_rate_moe90_approx"] = acs.str[0] * 0.3
    frame["tract_median_household_income"] = acs.str[1]
    frame["tract_income_censored"] = acs.str[2]
    frame["small_sample_flag"] = frame["eligible_cases"] < 30
    return frame


def _closed_scored() -> pd.DataFrame:
    """Scored cases that have since closed: none by default."""
    return pd.DataFrame({"case_id": pd.Series([], dtype="object")})


FRAMES = {
    "mart_dashboard_tract_equity": _tract_equity,
    "mart_closure_quality_weekly": _closure_weekly,
    "fct_closure_quality": _closure_cases,
    "mart_service_snapshot": _snapshot,
    "mart_service_performance_weekly": _weekly,
    "mart_benchmark_weekly": _benchmark,
    "mart_neighborhood_performance": _neighborhoods,
    "v_at_risk_cases": _at_risk,
    "closed_scored_cases": _closed_scored,
    "v_model_health": _model_health,
    "live_eval_cases": _live_eval,
}


def fake_load(name: str) -> pd.DataFrame:
    """A fixture frame through the same cleaning the app applies (explicit types for model views)."""
    frame = FRAMES[name]()
    return data._typed(frame, name) if name in data.TYPED_VIEWS else data._tidy(frame)


@pytest.fixture(autouse=True)
def fake_marts(monkeypatch):
    """Every test reads the frames above; data._tidy / data._typed still run, as they do in the
    app, and the clock is fixed at NOW.
    (AppTest.from_file resolves a relative path against the test file, so tests pass absolute paths.)"""
    monkeypatch.setattr(data, "load", fake_load)
    monkeypatch.setattr(data, "now", lambda: NOW)
    monkeypatch.chdir(APP_DIR)
