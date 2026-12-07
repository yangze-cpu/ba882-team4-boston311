"""The Equity page and its shaping (acs.py), against the fake tract mart in conftest.py.

Fixture: tracts T1..T8 make poverty quartiles (T1, T2) ... (T7, T8); T9 has no poverty estimate,
T4 no income estimate, T1's income is top-coded. Income quartiles, highest first: (T1, T2),
(T3, T5), (T6, T9), (T7, T8).
  Pothole       28, 29, 29, 29 overdue of 40 due per poverty quartile; T9 5 of 5. 120 of 165.
  Streetlight   120, 100, 100, 80 of 200 per poverty quartile; T9 25 of 50. 425 of 850.
  Sidewalk      T1 and T8, 9 of 10 each, week of Nov 2 only.
"""

import datetime
import json
import re
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest
from streamlit.testing.v1 import AppTest

import acs
import conftest
import data
import ui

PAGE = str(Path(__file__).resolve().parents[1] / "views" / "equity.py")
BOTH = list(data.MODEL_SERVICES)
NAMES = {"Pothole": "Potholes", "Street Light Outage": "Streetlight outages"}


def mart() -> pd.DataFrame:
    return conftest.fake_load("mart_dashboard_tract_equity")


def run_page(services: list[str] | None = None, compare: str | None = None,
             weeks: tuple | None = None) -> AppTest:
    at = AppTest.from_file(PAGE, default_timeout=30).run()
    if services is not None:
        at.pills(key="eq_services").set_value(services).run()
    if compare is not None:
        at.selectbox(key="eq_compare").set_value(compare).run()
    if weeks is not None:
        at.select_slider(key="eq_weeks").set_range(*weeks).run()
    assert not at.exception, at.exception
    assert not at.warning, at.warning
    return at


def tiles(at: AppTest) -> dict:
    return {m.label: (m.value, m.delta) for m in at.metric}


def charts(at: AppTest) -> dict:
    found = {}
    for element in at.get("vega_lite_chart"):
        spec = json.loads(element.proto.spec)
        frames = {d.name: pa.ipc.open_stream(d.data.data).read_pandas() for d in element.proto.datasets}
        found[spec["usermeta"]["id"]] = (spec, frames)
    return found


def bars(at: AppTest, chart_id: str) -> pd.DataFrame:
    spec, frames = charts(at)[chart_id]
    return frames[spec["data"]["name"]]


def lead_text(at: AppTest) -> str:
    return next(m.value for m in at.markdown if m.value.startswith("**"))


# --- shaping (acs.py) ----------------------------------------------------------------------------
def test_ntile_matches_sql_ntile():
    values = pd.Series([0.3, 0.1, None, 0.2, 0.2, 0.5], index=list("abcdef"), dtype="float64")
    # five known values: the first quartile takes the extra; the tie at 0.2 splits by index
    assert acs.ntile(values).to_dict() == pytest.approx(
        {"a": 3.0, "b": 1.0, "c": float("nan"), "d": 1.0, "e": 2.0, "f": 4.0}, nan_ok=True)


def test_quartiles_are_cut_over_tracts_and_missing_estimates_stay_out():
    est = acs.tracts(mart()).set_index("tract_geoid")
    assert est["poverty_q"].dropna().to_dict() == {"T1": 1, "T2": 1, "T3": 2, "T4": 2, "T5": 3,
                                                   "T6": 3, "T7": 4, "T8": 4}
    assert pd.isna(est.loc["T9", "poverty_q"]) and pd.isna(est.loc["T4", "income_q"])
    assert est.loc["T1", "income_q"] == 4 and bool(est.loc["T1", "tract_income_censored"])
    assert est.loc["T9", "income_q"] == 2


def test_wilson_interval():
    assert acs.wilson(5, 10) == pytest.approx((0.2366, 0.7634), abs=1e-4)
    assert acs.wilson(10, 10) == pytest.approx((0.7225, 1.0), abs=1e-4)
    assert all(pd.isna(v) for v in acs.wilson(0, 0))


def test_pooled_rate_sums_counts_and_is_missing_when_nothing_is_due():
    rows = pd.DataFrame({"tract_geoid": ["A", "A", "B"], "cases_opened": [1, 9, 4],
                         "eligible_cases": [1, 9, 0], "overdue_cases": [1, 0, 0]})
    stats = acs.pooled(rows)
    assert stats["overdue_rate"] == pytest.approx(0.1)          # 1 of 10, not the 50% average
    assert stats["tracts"] == 1 and stats["cases_opened"] == 14
    empty = acs.pooled(rows[rows["tract_geoid"] == "B"])
    assert pd.isna(empty["overdue_rate"]) and empty["tracts"] == 0 and pd.isna(empty["ci_low"])


def test_poverty_groups_pool_cases_and_keep_unavailable_apart():
    frame = mart()
    groups = acs.by_group(frame, acs.tracts(frame), "poverty", BOTH)
    pothole = groups[groups["service_name"] == "Pothole"]
    assert list(pothole["group"]) == ["Lowest poverty", "Lower-middle", "Upper-middle",
                                      "Highest poverty", "Unavailable"]
    assert list(pothole["eligible_cases"]) == [40, 40, 40, 40, 5]
    assert list(pothole["overdue_cases"]) == [28, 29, 29, 29, 5]
    assert list(pothole["small_sample"]) == [False, False, False, False, True]
    assert list(pothole["range"]) == ["2%–5%", "10%–12%", "20%–25%", "35%–45%", "no estimate"]
    light = groups[groups["service_name"] == "Street Light Outage"]
    assert list(light["overdue_rate"].round(4)) == [0.6, 0.5, 0.5, 0.4, 0.5]


def test_income_groups_put_the_top_coded_tract_in_the_highest_group():
    frame = mart()
    groups = acs.by_group(frame, acs.tracts(frame), "income", ["Pothole"])
    assert list(groups["group"]) == ["Highest income", "Upper-middle", "Lower-middle",
                                     "Lowest income", "Unavailable"]
    assert groups["range"].iloc[0] == "$150k–$250k+"
    assert list(groups["eligible_cases"]) == [40, 40, 25, 40, 20]      # T6 + T9 = 20 + 5
    assert list(groups["overdue_cases"]) == [28, 28, 20, 29, 15]       # Unavailable is T4


def test_gap_and_verdict():
    frame = mart()
    groups = acs.by_group(frame, acs.tracts(frame), "poverty", [*BOTH, "Sidewalk Repair"])
    pothole, light = acs.gap(groups, "Pothole"), acs.gap(groups, "Street Light Outage")
    assert pothole["points"] == pytest.approx(2.5) and pothole["verdict"] == "unclear"
    assert light["points"] == pytest.approx(-20.0) and light["verdict"] == "lower"
    sidewalk = acs.gap(groups, "Sidewalk Repair")                  # 10 due at each end: too few
    assert pd.isna(sidewalk["points"]) and sidewalk["verdict"] is None    # no gap quoted


def test_lead_sentence():
    similar = {"rich": 0.70, "poor": 0.725, "points": 2.5, "verdict": "unclear"}
    higher = {"rich": 0.40, "poor": 0.60, "points": 20.0, "verdict": "higher"}
    lower = {"rich": 0.60, "poor": 0.40, "points": -20.0, "verdict": "lower"}
    thin = {"rich": 0.9, "poor": 0.9, "points": float("nan"), "verdict": None}
    assert acs.lead({"Pothole": similar}, NAMES) == (
        "No clear sign of it. Potholes go overdue 72.5% of the time in the highest-poverty quarter "
        "of tracts and 70.0% in the lowest (no clear difference). The gap is within the 95% "
        "intervals on the chart below.")
    text = acs.lead({"Pothole": similar, "Street Light Outage": higher}, NAMES)
    assert text.startswith("Yes, for streetlight outages. ")
    assert "streetlight outages, 60.0% vs 40.0% (higher in the poorest tracts)" in text
    assert "within the 95% intervals" not in text
    # a plain "No" only when every compared service is clearly lower in the poorest tracts
    assert acs.lead({"Street Light Outage": lower}, NAMES).startswith("No. Streetlight outages go")
    mixed = acs.lead({"Pothole": similar, "Street Light Outage": lower}, NAMES)
    assert mixed.startswith("No clear sign of it. ") and "within the 95% intervals" not in mixed
    assert acs.lead({"Pothole": thin}, NAMES).startswith("Too few cases due")
    assert acs.lead({"Pothole": similar, "Sidewalk Repair": thin},
                    {**NAMES, "Sidewalk Repair": "Sidewalk Repair cases"}).endswith(
        "Too few cases due to compare Sidewalk Repair cases.")


# --- the page ------------------------------------------------------------------------------------
def test_header_controls_and_lead():
    at = run_page()
    assert at.title[0].value == "Equity"
    chips = [m.value for m in at.markdown if "-badge[" in m.value]
    assert any(f"Data as of {data.as_of_label()}" in chip for chip in chips)
    assert at.pills(key="eq_services").value == BOTH
    assert at.selectbox(key="eq_compare").options == ["Sidewalk Repair"]
    assert at.select_slider(key="eq_weeks").value == (datetime.date(2026, 11, 2),
                                                      datetime.date(2026, 11, 9))
    assert lead_text(at).startswith("**No clear sign of it. Potholes go overdue 72.5% of the time")
    assert "streetlight outages, 40.0% vs 60.0% (lower in the poorest tracts)" in lead_text(at)


def test_kpis_from_summed_counts():
    assert tiles(run_page()) == {
        "Tracts included": ("9", "of 9 tracts in the data"),
        "Cases due": ("1,015", "of 1,188 opened"),
        "Overdue rate": ("53.7%", "selected services pooled"),          # 545 of 1,015
        "Gap, Potholes": ("+2.5 pts", "72.5% vs 70.0%"),
        "Gap, Streetlight outages": ("-20.0 pts", "40.0% vs 60.0%"),
    }


def test_charts_show_quartiles_with_intervals_and_counts():
    at = run_page()
    poverty = bars(at, "poverty")
    assert "Unavailable" not in set(poverty["group"])
    pothole = poverty[poverty["service_name"] == "Pothole"].sort_values("order")
    assert list(pothole["eligible_cases"]) == [40, 40, 40, 40]
    assert list(pothole["overdue_rate"].round(4)) == [0.7, 0.725, 0.725, 0.725]
    assert (pothole["ci_low"] < pothole["overdue_rate"]).all()
    assert (pothole["ci_high"] > pothole["overdue_rate"]).all()
    spec, _ = charts(at)["poverty"]
    bar, rule = spec["layer"]
    assert bar["mark"]["type"] == "bar" and bar["mark"]["cornerRadiusEnd"] == 4
    assert bar["encoding"]["y"]["scale"]["domain"] == [0, 1]
    assert bar["encoding"]["color"]["scale"]["range"] == [data.SERVICE_COLORS[s] for s in BOTH]
    assert bar["encoding"]["color"]["legend"] is not None                 # two series
    assert {t["field"] for t in bar["encoding"]["tooltip"]} >= {"eligible_cases", "ci_low", "ci_high"}
    assert rule["mark"]["type"] == "rule" and rule["encoding"]["y2"]["field"] == "ci_high"
    income = bars(at, "income")
    assert list(income[income["service_name"] == "Pothole"].sort_values("order")["group"]) == [
        "Highest income", "Upper-middle", "Lower-middle", "Lowest income"]


def test_card_titles_and_left_off_counts():
    at = run_page()
    titles = [h.value for h in at.subheader]
    assert ("Overdue rate from the lowest- to the highest-poverty tracts: potholes +2.5 pts, "
            "streetlight outages -20.0 pts") in titles
    captions = " ".join(c.value for c in at.caption)
    assert "55 cases due in tracts with no poverty estimate are left off" in captions   # 5 + 50
    assert "120 cases due in tracts with no income estimate are left off" in captions   # T4: 20 + 100


def test_one_service_drops_the_legend_and_the_other_gap():
    at = run_page(services=["Street Light Outage"])
    assert set(bars(at, "poverty")["service_name"]) == {"Street Light Outage"}
    assert "Gap, Potholes" not in tiles(at)
    assert tiles(at)["Overdue rate"] == ("50.0%", "425 overdue")
    spec, _ = charts(at)["poverty"]
    assert spec["layer"][0]["encoding"]["color"]["legend"] is None


def test_compared_service_is_grey_and_flagged_too_thin():
    at = run_page(compare="Sidewalk Repair")
    spec, _ = charts(at)["poverty"]
    assert spec["layer"][0]["encoding"]["color"]["scale"]["range"][-1] == ui.OTHER
    sidewalk = bars(at, "poverty").query("service_name == 'Sidewalk Repair'")
    assert list(sidewalk["group"]) == ["Lowest poverty", "Highest poverty"]   # empty groups not drawn
    assert sidewalk["small_sample"].all()
    assert lead_text(at).endswith("Too few cases due to compare Sidewalk Repair cases.**")


def test_a_wide_gap_on_few_cases_is_not_called_a_difference():
    # 18 of 30 (60%) vs 24 of 30 (80%): 20 points apart, but the two 95% intervals overlap
    groups = pd.DataFrame([
        {"service_name": "Pothole", "quartile": q, "eligible_cases": 30, "overdue_cases": k,
         "overdue_rate": k / 30, **dict(zip(("ci_low", "ci_high"), acs.wilson(k, 30)))}
        for q, k in [(1, 18), (4, 24)]])
    g = acs.gap(groups, "Pothole")
    assert g["points"] == pytest.approx(20.0) and g["verdict"] == "unclear"
    assert acs.lead({"Pothole": g}, NAMES).startswith("No clear sign of it. ")
    # 26 of 30 vs 30 of 30: the intervals still overlap, so no "higher" either
    groups.loc[:, ["overdue_cases"]] = [26, 30]
    groups["overdue_rate"] = groups["overdue_cases"] / 30
    groups[["ci_low", "ci_high"]] = [acs.wilson(k, 30) for k in (26, 30)]
    assert acs.gap(groups, "Pothole")["verdict"] == "unclear"


def test_quartiles_come_from_the_whole_table_not_the_selection():
    # Sidewalk Repair only has T1 and T8. Cut over the whole table they are the lowest- and
    # highest-poverty quartiles; recut over this selection alone T8 would land in the second.
    at = run_page(services=[], compare="Sidewalk Repair")
    sidewalk = bars(at, "poverty").query("service_name == 'Sidewalk Repair'")
    assert list(sidewalk["group"]) == ["Lowest poverty", "Highest poverty"]
    assert tiles(at)["Gap, Sidewalk Repair"] == ("n/a", "fewer than 30 due at one end")
    assert any("Sidewalk Repair cases n/a" in h.value for h in at.subheader)


def test_week_filter_keeps_quartiles_fixed():
    at = run_page(weeks=(datetime.date(2026, 11, 9), datetime.date(2026, 11, 9)))
    pothole = bars(at, "poverty").query("service_name == 'Pothole'").sort_values("order")
    assert list(pothole["eligible_cases"]) == [20, 20, 20, 20]
    assert list(pothole["overdue_cases"]) == [15, 15, 14, 14]
    assert tiles(at)["Tracts included"] == ("8", "of 9 tracts in the data")   # T9: nothing due


def test_no_service_or_nothing_due_shows_a_message():
    at = run_page(services=[])
    assert any("Pick at least one service" in i.value for i in at.info) and not at.metric
    at = run_page(services=[], compare="Sidewalk Repair",
                  weeks=(datetime.date(2026, 11, 9), datetime.date(2026, 11, 9)))
    assert any("No cases due" in i.value for i in at.info) and not at.metric


def test_empty_mart_and_local_mode(monkeypatch):
    fake = data.load
    monkeypatch.setattr(data, "load", lambda name: data.empty_view(name)
                        if name in data.ACS_VIEWS else fake(name))
    at = run_page()
    assert any("mart_dashboard_tract_equity" in i.value for i in at.info) and not at.metric
    monkeypatch.setattr(data, "SOURCE", "local")
    frame = data._read("mart_dashboard_tract_equity")
    assert frame.empty and list(frame.columns) == list(data.ACS_VIEWS["mart_dashboard_tract_equity"])


def test_show_data_has_unavailable_rows_and_never_says_late():
    at = run_page()
    poverty = at.dataframe[0].value
    assert list(poverty["Group"]).count("Unavailable") == 2
    assert at.dataframe[2].value["Tract"].nunique() == 9
    texts = ([c.value for c in at.caption] + [h.value for h in at.subheader]
             + [m.value for m in at.markdown] + [m.label for m in at.metric]
             + [m.help or "" for m in at.metric])
    assert not [t for t in texts if re.search(r"\blate\b", t, re.IGNORECASE)]
