"""The Service Performance page, run headless against the fake marts in conftest.py.

Fixture numbers used below (snapshot): Pothole 34.06% on time of 311 due, 522 open past target of
522 open, 290 opened in 28 days; Street Light Outage 37.46% of 247, 935 of 1,101, 420 opened.
Weekly: six weeks from Sep 28 2026; the first and last are the partial ends. Sidewalk Repair has
nothing due in its latest week.
"""

import json
import re
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pytest
from streamlit.testing.v1 import AppTest

import data
import ui

# from_file resolves a relative path against this file, not the working directory
PAGE = str(Path(__file__).resolve().parents[1] / "views" / "service_performance.py")
LABELS = ["On time, last 28 days", "Open past target", "Opened, last 28 days"]
CHARTS = {"on-time": "on_time_rate", "volume": "cases_opened", "median": "median_days_to_close"}
WEEKS = pd.date_range("2026-09-28", periods=6, freq="W-MON")


def run_page(service: str | None = None, compare: str | None = None) -> AppTest:
    at = AppTest.from_file(PAGE, default_timeout=30).run()
    if service is not None:
        at.segmented_control(key="service").set_value(service).run()
    if compare is not None:
        at.selectbox(key="compare").set_value(compare).run()
    assert not at.exception, at.exception
    assert not at.warning, at.warning      # Streamlit shows its own deprecation notices as warnings
    return at


def tiles(at: AppTest) -> dict:
    return {m.label: m for m in at.metric}


def datasets(element) -> dict:
    return {d.name: pa.ipc.open_stream(d.data.data).read_pandas() for d in element.proto.datasets}


def flat(spec: dict, data_: dict | None = None) -> list[dict]:
    """Every leaf layer of a (possibly nested) layered chart, each carrying the data it inherits."""
    data_ = spec.get("data", data_)
    if "layer" in spec:
        return [leaf for layer in spec["layer"] for leaf in flat(layer, data_)]
    return [{**spec, "data": data_}]


def charts(at: AppTest) -> dict:
    """{ui.chart id: (spec, {dataset name: frame})}."""
    found = {}
    for element in at.get("vega_lite_chart"):
        spec = json.loads(element.proto.spec)
        found[spec["usermeta"]["id"]] = (spec, datasets(element))
    return found


def rows_of(spec: dict, frames: dict, mark: str) -> pd.DataFrame:
    """The rows one mark type draws (a leaf's own data, else the chart's)."""
    leaf = next(layer for layer in flat(spec) if layer["mark"]["type"] == mark)
    return frames[leaf["data"]["name"]]


def titles(at: AppTest) -> list[str]:
    return [header.value for header in at.subheader]


def change_mart(monkeypatch, mart: str, change) -> None:
    fake = data.load
    monkeypatch.setattr(data, "load", lambda name: change(fake(name)) if name == mart else fake(name))


# --- header and controls -----------------------------------------------------------------------
def test_shared_header_and_default_service():
    at = run_page()
    assert at.title[0].value == "Service Performance"
    chips = [m.value for m in at.markdown if "-badge[" in m.value]
    assert any(f"Data as of {data.as_of_label()}" in chip for chip in chips)
    assert any(data.source_label() in chip for chip in chips)
    assert any("Pothole" in chip for chip in chips)
    picker = at.segmented_control(key="service")
    assert picker.label == "Service"
    assert picker.options == list(data.MODEL_SERVICES)        # the two model services only
    assert picker.value == "Pothole"
    assert titles(at)[0] == "Pothole"                          # the service card


def test_compare_picker_offers_every_other_service():
    at = run_page()
    compare = at.selectbox(key="compare")
    assert compare.label == "Compare another service"
    assert compare.value is None
    assert compare.options == ["Street Light Outage", "Sidewalk Repair"]   # other model service first
    assert run_page("Street Light Outage").selectbox(key="compare").options == [
        "Pothole", "Sidewalk Repair"]


def test_switching_service_changes_the_card_and_charts():
    at = run_page("Street Light Outage")
    assert titles(at)[0] == "Street Light Outage"
    shown = tiles(at)
    assert shown["On time, last 28 days"].value == "37.5%"
    assert shown["Open past target"].value == "935"
    assert shown["Opened, last 28 days"].value == "420"
    for spec, frames in charts(at).values():
        drawn = rows_of(spec, frames, "bar" if spec["usermeta"]["id"] == "volume" else "line")
        assert set(drawn["service_name"]) == {"Street Light Outage"}


# --- tiles (snapshot, 311 target-date rule) ------------------------------------------------------
def test_pothole_tiles():
    shown = tiles(run_page())
    assert list(shown) == LABELS
    assert shown["On time, last 28 days"].value == "34.1%"
    # the fixture loads Nov 3, 3:00 PM ET, so the 28-day window opens Oct 6
    assert shown["On time, last 28 days"].delta == "of 311 cases due · opened since Oct 6"
    assert shown["Open past target"].value == "522"
    assert shown["Open past target"].delta == "100% of 522 open"
    assert shown["Opened, last 28 days"].value == "290"
    assert shown["Opened, last 28 days"].delta == "57 in the last 7 days"


def test_311_rule_tiles_carry_no_goal_delta():
    for service in data.MODEL_SERVICES:
        for metric in run_page(service).metric:
            assert "pts" not in (metric.delta or "")
            assert not metric.proto.delta_description
            assert "goal" not in metric.label.lower() and "goal" not in (metric.help or "").lower()


def test_sparklines_are_full_weeks_from_summed_counts():
    weekly = data.weekly()
    shown = tiles(run_page())
    rows = weekly[(weekly["service_name"] == "Pothole") & weekly["week_start"].isin(WEEKS[1:-1])]
    # in percent, so the sparkline's hover reads "36.4", not "0.3636"
    rate = [round(r * 100, 1) for r in 1 - rows["overdue_cases"] / rows["eligible_cases"]]
    assert list(shown["On time, last 28 days"].proto.chart_data) == pytest.approx(rate)
    assert list(shown["Opened, last 28 days"].proto.chart_data) == [82, 76, 66, 59]


def test_service_without_snapshot_row_shows_na(monkeypatch):
    change_mart(monkeypatch, "mart_service_snapshot",
                lambda snap: snap[snap["service_name"] != "Pothole"])
    at = run_page()
    assert [m.value for m in at.metric] == ["n/a"] * 3
    assert set(charts(at)) == set(CHARTS)                    # the weekly charts don't need it


# --- weekly charts -------------------------------------------------------------------------------
def test_three_charts_each_with_one_y_axis_and_no_goal():
    found = charts(run_page())
    assert set(found) == set(CHARTS)
    for chart_id, measure in CHARTS.items():
        spec, _ = found[chart_id]
        assert "resolve" not in spec                         # never a second y scale
        for layer in flat(spec):
            assert layer["encoding"]["y"]["field"] == measure
            assert layer["mark"]["type"] in ("bar", "line", "point")   # no rule, no goal label
            assert "tooltip" in layer["encoding"]
        assert "goal" not in json.dumps(spec).lower()


def test_on_time_chart_is_the_311_rate_from_summed_counts():
    spec, frames = charts(run_page())["on-time"]
    rows = rows_of(spec, frames, "line").set_index("week_start")
    weekly = data.weekly()
    pothole = weekly[weekly["service_name"] == "Pothole"].set_index("week_start")
    expected = 1 - pothole["overdue_cases"] / pothole["eligible_cases"]
    assert list(rows.index) == list(WEEKS)
    assert rows["on_time_rate"].tolist() == pytest.approx(expected.tolist())
    assert "on_time_rate_cityscore" not in rows.columns
    line = next(layer for layer in flat(spec) if layer["mark"]["type"] == "line")
    assert line["mark"]["strokeWidth"] == 2
    assert line["encoding"]["y"]["scale"]["domain"] == [0, 1]
    assert line["encoding"]["color"]["legend"] is None       # one series: no legend
    assert line["encoding"]["color"]["scale"]["range"] == [data.SERVICE_COLORS["Pothole"]]


def test_week_below_min_eligible_is_a_gap_not_a_zero(monkeypatch):
    def thin(weekly):
        weekly.loc[(weekly["service_name"] == "Pothole") & (weekly["week_start"] == WEEKS[2]),
                   ["eligible_cases", "overdue_cases"]] = [ui.MIN_ELIGIBLE - 1, 5]
        return weekly
    change_mart(monkeypatch, "mart_service_performance_weekly", thin)
    spec, frames = charts(run_page())["on-time"]
    rows = rows_of(spec, frames, "line").set_index("week_start")
    assert len(rows) == 6                                    # the week keeps its place
    assert pd.isna(rows.loc[WEEKS[2], "on_time_rate"])
    assert rows["on_time_rate"].notna().sum() == 5
    assert "impute" not in json.dumps(spec)


def test_week_with_no_row_is_a_gap_too(monkeypatch):
    change_mart(monkeypatch, "mart_service_performance_weekly",
                lambda df: df[(df["service_name"] != "Pothole") | (df["week_start"] != WEEKS[2])])
    for spec, frames in charts(run_page()).values():
        mark = "bar" if spec["usermeta"]["id"] == "volume" else "line"
        rows = rows_of(spec, frames, mark).set_index("week_start")
        assert len(rows) == 6
        assert rows.loc[WEEKS[2], ["cases_opened", "on_time_rate", "median_days_to_close"]].isna().all()


def test_volume_bars_follow_the_house_style_and_flag_partial_weeks():
    spec, frames = charts(run_page())["volume"]
    bar = next(layer for layer in flat(spec) if layer["mark"]["type"] == "bar")
    assert bar["mark"]["cornerRadiusEnd"] == 4
    # week-wide bars (x to x2) must stay unstacked, or Vega-Lite draws them zero pixels wide
    assert (bar["encoding"]["x"]["field"], bar["encoding"]["x2"]["field"]) == ("bar_from", "bar_to")
    assert bar["encoding"]["y"]["stack"] is None
    rows = rows_of(spec, frames, "bar")
    assert rows["cases_opened"].tolist() == [70, 82, 76, 66, 59, 20]
    assert rows["partial"].tolist() == [True, False, False, False, False, True]
    assert "opacity" in bar["encoding"]


def test_median_chart_rows():
    spec, frames = charts(run_page("Street Light Outage"))["median"]
    rows = rows_of(spec, frames, "line")
    assert rows["median_days_to_close"].tolist() == [6.5] * 6
    tips = [t["field"] for t in next(layer for layer in flat(spec)
                                     if layer["mark"]["type"] == "point")["encoding"]["tooltip"]]
    assert "median_days_to_close" in tips and "cases_closed" in tips


def test_all_charts_share_one_x_span():
    spans = set()
    for spec, _ in charts(run_page()).values():
        for layer in flat(spec):
            if "scale" in layer["encoding"]["x"]:
                spans.add(json.dumps(layer["encoding"]["x"]["scale"], sort_keys=True))
    assert len(spans) == 1
    assert json.loads(spans.pop()) == {
        "domainMin": {"year": 2026, "month": 9, "date": 24},
        "domainMax": {"year": 2026, "month": 11, "date": 6},
        "padding": 0,
    }


def test_compared_service_is_grey_context_with_a_legend():
    at = run_page(compare="Sidewalk Repair")
    for spec, frames in charts(at).values():
        colors = [layer["encoding"]["color"] for layer in flat(spec)]
        for color in colors:
            assert dict(zip(color["scale"]["domain"], color["scale"]["range"])) == {
                "Pothole": data.SERVICE_COLORS["Pothole"], "Sidewalk Repair": ui.OTHER}
            assert color["legend"] is not None                # two series: a legend
    spec, frames = charts(at)["on-time"]
    assert set(rows_of(spec, frames, "line")["service_name"]) == {"Pothole", "Sidewalk Repair"}
    spec, frames = charts(at)["volume"]
    assert set(rows_of(spec, frames, "bar")["service_name"]) == {"Pothole"}
    assert set(rows_of(spec, frames, "line")["service_name"]) == {"Sidewalk Repair"}
    assert tiles(at)["Open past target"].value == "522"       # the card stays on the selection


def test_takeaway_titles_are_computed_from_the_data():
    shown = titles(run_page())
    # full weeks Oct 5..Oct 26: the latest 4 are all of them, so no "before" comparison
    # and the title names the dates those weeks cover (Mon Oct 5 to Sun Nov 1)
    assert "Potholes: 36% on time in the latest 4 full weeks (Oct 5 to Nov 1)" in shown
    assert "Potholes: 71 opened a week in the latest 4 full weeks (Oct 5 to Nov 1)" in shown
    assert "Potholes: a typical week's median time to close is 0.9 days" in shown


def test_the_page_says_overdue_never_late_and_shows_no_model_output():
    at = run_page()
    texts = ([t.value for t in at.title] + titles(at) + [c.value for c in at.caption]
             + [m.value for m in at.markdown] + [m.label for m in at.metric]
             + [m.help or "" for m in at.metric])
    texts += [json.dumps(spec) for spec, _ in charts(at).values()]
    assert not [t for t in texts if re.search(r"\blate\b", t, re.IGNORECASE)]
    assert not [m for m in at.metric if re.search(r"risk|score|predict", m.label, re.IGNORECASE)]
    captions = " ".join(c.value for c in at.caption)
    assert "partial" in captions and "Closed cases only" in captions
    assert f"fewer than {ui.MIN_ELIGIBLE} cases due" in captions


# --- the all-services table ----------------------------------------------------------------------
@pytest.mark.parametrize("service", [None, "Street Light Outage"])
def test_all_services_table(service):
    at = run_page(service)
    table = at.dataframe[0].value
    # model services pinned first, the rest by open cases past target
    assert table["Service"].tolist() == ["Pothole", "Street Light Outage", "Sidewalk Repair",
                                         "Needle Pickup"]
    assert table["Model service"].tolist() == [True, True, False, False]
    by_service = table.set_index("Service")
    assert by_service.loc["Pothole", "On time, last 28 days"] == pytest.approx(34.06)
    assert by_service.loc["Street Light Outage", "Share of open past target"] == pytest.approx(84.92)
    assert by_service.loc["Sidewalk Repair", "Open past target"] == 2044
    # nothing due and nothing open: the rates stay missing, never 0
    assert by_service.loc["Needle Pickup", ["On time, last 28 days",
                                            "Share of open past target"]].isna().all()
    assert "All 4 services, model services first" in titles(at)


def test_table_shows_rates_as_progress_bars():
    frame = run_page().dataframe[0].proto
    config = json.loads(frame.columns)
    assert frame.placeholder == "n/a"
    assert config["On time, last 28 days"]["type_config"]["type"] == "progress"
    assert config["Share of open past target"]["type_config"]["type"] == "progress"
    assert config["Open past target"]["type_config"]["format"] == "localized"


def test_definitions_and_show_data():
    at = run_page()
    assert "How to read this" in titles(at)
    assert [e.label for e in at.expander] == ["Show data"]
    snapshot, weekly = (frame.value for frame in at.dataframe[1:])
    assert snapshot["On time, last 28 days"].round(2).tolist() == [34.06]
    assert len(weekly) == 6
    assert weekly["On-time rate"].iloc[0] == pytest.approx(30.0)   # percentage points


# --- review fixes -------------------------------------------------------------------------------
def _pothole_weeks(monkeypatch, late_before: int, late_recent: int, opened_recent: int = 1000) -> None:
    """Ten Pothole weeks (partial ends, 4 full 'before', 4 full 'recent'), 1,000 cases due a week."""
    weeks = pd.date_range("2026-08-31", periods=10, freq="W-MON")
    late = [late_before] * 5 + [late_recent] * 5
    opened = [1000] * 5 + [opened_recent] * 5

    def swap(weekly: pd.DataFrame) -> pd.DataFrame:
        rows = pd.DataFrame({
            "service_name": "Pothole", "week_start": weeks, "is_model_service": True,
            "cases_opened": opened, "cases_closed": 900, "eligible_cases": 1000, "overdue_cases": late,
            "overdue_rate": [n / 1000 for n in late], "on_time_rate": [1 - n / 1000 for n in late],
            "median_days_to_close": 1.0, "open_now": 100, "open_past_target_now": 90,
        })
        return pd.concat([weekly[weekly["service_name"] != "Pothole"], data._tidy(rows)], ignore_index=True)
    change_mart(monkeypatch, "mart_service_performance_weekly", swap)


def test_trend_word_never_contradicts_the_printed_numbers(monkeypatch):
    # 33.4% now vs 32.6% before: both print as 33%, so the title must not say "up from"
    _pothole_weeks(monkeypatch, late_before=674, late_recent=666)
    shown = titles(run_page())
    assert "Potholes: 33% on time in the latest 4 full weeks (Oct 5 to Nov 1), about level with 33% in the 4 before" in shown


def test_trend_word_follows_a_real_change(monkeypatch):
    _pothole_weeks(monkeypatch, late_before=700, late_recent=600, opened_recent=800)
    shown = titles(run_page())
    assert "Potholes: 40% on time in the latest 4 full weeks (Oct 5 to Nov 1), up from 30% in the 4 before" in shown
    assert "Potholes: 800 opened a week in the latest 4 full weeks (Oct 5 to Nov 1), down from 1,000 in the 4 before" in shown


def test_title_gives_only_an_end_date_when_a_thin_week_is_skipped(monkeypatch):
    # full weeks Sep 7..Oct 26; with Oct 12 too thin to trust, the latest 4 trusted weeks are not
    # back to back, so a start date would make them read as five weeks
    _pothole_weeks(monkeypatch, late_before=700, late_recent=600)

    def thin(weekly: pd.DataFrame) -> pd.DataFrame:
        weekly.loc[(weekly["service_name"] == "Pothole")
                   & (weekly["week_start"] == pd.Timestamp("2026-10-12")), "eligible_cases"] = 5
        return weekly
    change_mart(monkeypatch, "mart_service_performance_weekly", thin)
    shown = titles(run_page())
    assert any("on time in the latest 4 full weeks (to Nov 1)," in t for t in shown)
    # volume counts every full week, thin or not, so its four weeks are still back to back
    assert any("opened a week in the latest 4 full weeks (Oct 5 to Nov 1)," in t for t in shown)


def test_a_zero_percent_week_is_data_not_a_gap(monkeypatch):
    # every case overdue: the rate is a real 0%, so the chart is drawn rather than replaced by a note
    _pothole_weeks(monkeypatch, late_before=1000, late_recent=1000)
    at = run_page()
    spec, frames = charts(at)["on-time"]
    rates = rows_of(spec, frames, "line")
    assert (rates.loc[rates["service_name"] == "Pothole", "on_time_rate"].dropna() == 0).all()
    assert "Potholes: 0% on time in the latest 4 full weeks (Oct 5 to Nov 1), about level with 0% in the 4 before" in titles(at)
