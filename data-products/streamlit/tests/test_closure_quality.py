"""The Closure Quality page, run headless against the fake GenAI tables in conftest.py.

Fixture totals: Pothole 100 closed, 40 on time, 60 with a comment (12 repaired, 8 of them on time;
33 handed off; 2 completed with no detail). Streetlight 90 closed, 60 on time, 60 with a comment
(36 repaired, 21 on time; 3 handed off; 4 no detail). The latest week (Nov 16) is partial.
"""

from pathlib import Path

import pandas as pd
from streamlit.testing.v1 import AppTest

import conftest
import data
from test_early_warning import charts, layer_rows, metrics, titles

PAGE = Path(__file__).resolve().parents[1] / "views" / "closure_quality.py"


def run_page() -> AppTest:
    at = AppTest.from_file(str(PAGE), default_timeout=30).run()
    assert not at.exception, at.exception
    return at


def test_service_cards_set_reported_on_time_next_to_documented_repair():
    at = run_page()
    assert at.title[0].value == "Closure Quality"
    shown = [(m.label, m.value, m.delta) for m in at.metric]
    # Pothole card first, then Street Light Outage, four numbers each.
    assert shown[:4] == [
        ("Reported on time", "40.0%", "closed by the 311 target date"),
        ("Documented repair", "20.0%", "up to 23% incl. 'completed, no detail'"),
        ("Repaired and on time", "13.3%", "of closures with a comment"),
        ("Handed off", "55.0%", "utility, contractor or private owner"),
    ]
    assert [v for _, v, _ in shown[4:8]] == ["66.7%", "60.0%", "35.0%", "5.0%"]


def test_takeaway_titles_lead_with_the_finding():
    at = run_page()
    assert "Potholes: 55% of closures were handed off, 20% document a repair" in titles(at)
    assert "Streetlight outages: 60% of closures document a repair" in titles(at)


def test_mix_chart_shares_add_up_per_service():
    spec, frames = charts(run_page())["mix"]
    bars = layer_rows(spec, frames, "bar")
    by_service = bars.groupby("service_name")["share"].sum().round(9)
    assert by_service.to_dict() == {"Pothole": 1.0, "Street Light Outage": 1.0}
    pothole = bars[bars["service_name"] == "Pothole"].set_index("category")["cases"]
    assert pothole["Handed off to another party"] == 33 and pothole["Repaired"] == 12


def test_trend_drops_the_partial_latest_week():
    spec, frames = charts(run_page())["trend"]
    rows = layer_rows(spec, frames, "line")
    weeks = sorted(pd.to_datetime(rows["close_week_start"]).dt.strftime("%Y-%m-%d").unique())
    assert weeks == ["2026-11-02", "2026-11-09"]
    nov9 = rows[pd.to_datetime(rows["close_week_start"]) == pd.Timestamp("2026-11-09")]
    rates = nov9.set_index("measure")["rate"].round(4).to_dict()
    assert rates == {"Reported on time": 0.4, "Documented repair": 0.2}


def test_comment_table_shows_labeled_closures_newest_first_without_uncommented_ones():
    at = run_page()
    table = at.dataframe[0].value
    assert list(table["Gemini category"]) == ["Handed off to another party", "Repaired", "No issue found"]
    assert "Pothole has been filled." in list(table["Closure comment"])
    assert table["City closure reason"].iloc[-1] == "Noted"


def test_category_filter_narrows_the_table():
    at = run_page()
    at.selectbox(key="ex-category").select("Repaired").run()
    assert list(at.dataframe[0].value["Closure comment"]) == ["Pothole has been filled."]
    at.selectbox(key="ex-service").select("Street Light Outage").run()
    assert list(at.dataframe[0].value["Gemini category"]) == ["Repaired"]


def test_no_labels_says_where_they_come_from(monkeypatch):
    fake = data.load
    monkeypatch.setattr(data, "load", lambda name: data.empty_view(name)
                        if name in data.GENAI_VIEWS else fake(name))
    at = run_page()
    assert any("genai_closure_quality" in i.value for i in at.info)
    assert not at.metric


def test_local_mode_returns_empty_genai_tables(monkeypatch):
    monkeypatch.setattr(data, "SOURCE", "local")
    frame = data._read("mart_closure_quality_weekly")
    assert frame.empty and list(frame.columns) == list(data.GENAI_VIEWS["mart_closure_quality_weekly"])


def test_genai_views_are_typed():
    frame = conftest.fake_load("fct_closure_quality")
    assert str(frame["close_date"].dtype) == "datetime64[ns, UTC]"
    assert frame["closed_on_time"].dtype == bool
