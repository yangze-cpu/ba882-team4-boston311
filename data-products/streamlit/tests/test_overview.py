"""The Overview page, run headless against the fake marts in conftest.py.

Fixture numbers used below: Pothole 522 open past target (of 522 open), Street Light Outage 935
(of 1,101), Sidewalk Repair 2,044, Needle Pickup 0. All-services sums would be 3,501 past target
and 313 opened in 7 days; the page must never headline those.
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
PAGE = Path(__file__).resolve().parents[1] / "views" / "overview.py"
LABELS = ["On time, last 28 days", "Open past target", "Opened, last 7 days"]


def run_page() -> AppTest:
    at = AppTest.from_file(str(PAGE)).run()
    assert not at.exception, at.exception
    assert not at.warning, at.warning      # Streamlit shows its own deprecation notices as warnings
    return at


def cards(at: AppTest) -> dict:
    """{service: {label: metric}} for the two service cards, in page order (3 metrics each)."""
    metrics = list(at.metric)
    assert len(metrics) == 3 * len(data.MODEL_SERVICES)
    return {service: {m.label: m for m in metrics[3 * i:3 * i + 3]}
            for i, service in enumerate(data.MODEL_SERVICES)}


def datasets(element) -> dict:
    """The frames a chart element was sent, by dataset name (Streamlit ships them as Arrow)."""
    return {d.name: pa.ipc.open_stream(d.data.data).read_pandas() for d in element.proto.datasets}


def charts(at: AppTest) -> dict:
    """Each chart's Vega-Lite spec and the rows its main marks draw, keyed by the ui.chart id."""
    found = {}
    for element in at.get("vega_lite_chart"):
        spec = json.loads(element.proto.spec)
        found[spec["usermeta"]["id"]] = (spec, datasets(element)[spec["data"]["name"]], element)
    return found


def flat(spec: dict) -> list[dict]:
    """Every leaf layer of a (possibly nested) layered chart, with its own data and encoding."""
    if "layer" in spec:
        return [leaf for layer in spec["layer"] for leaf in flat(layer)]
    return [spec]


def layers(spec: dict) -> dict:
    """{mark type: leaf layer}."""
    return {layer["mark"]["type"]: layer for layer in flat(spec)}


def titles(at: AppTest) -> list[str]:
    return [header.value for header in at.subheader]


def change_mart(monkeypatch, mart: str, change) -> None:
    """Pass one fake mart through `change` before the page reads it."""
    fake = data.load
    monkeypatch.setattr(data, "load", lambda name: change(fake(name)) if name == mart else fake(name))


def set_eligible(bench: pd.DataFrame, service: str, week, cases: int) -> pd.DataFrame:
    bench.loc[(bench["service_name"] == service) & (bench["week_start"] == week), "eligible_cases"] = cases
    return bench


# --- header and structure ----------------------------------------------------------------------
def test_page_has_the_shared_header_and_both_charts():
    at = run_page()
    assert at.title[0].value == "Overview"
    chips = [m.value for m in at.markdown if "-badge[" in m.value]
    assert any(f"Data as of {data.as_of_label()}" in chip for chip in chips)
    assert any(data.source_label() in chip for chip in chips)
    assert set(charts(at)) == {"goal", "backlog"}
    assert titles(at)[:2] == list(data.MODEL_SERVICES)        # model services first, one card each


def test_local_mode_says_it_is_a_local_sample(monkeypatch):
    monkeypatch.setattr(data, "SOURCE", "local")
    chips = [m.value for m in run_page().markdown if "-badge[" in m.value]
    assert any("Data as of Nov 3, 2026, 3:00 PM ET" in chip for chip in chips)
    assert any("Local sample from the public 311 API" in chip for chip in chips)


def test_the_page_says_overdue_never_late():
    at = run_page()
    texts = ([t.value for t in at.title] + titles(at) + [c.value for c in at.caption]
             + [m.value for m in at.markdown] + [m.label for m in at.metric]
             + [m.help or "" for m in at.metric])
    for _, (spec, _, _) in charts(at).items():
        texts.append(json.dumps(flat(spec)))
    assert not [t for t in texts if re.search(r"\blate\b", t, re.IGNORECASE)]


# --- service cards (311 target-date rule) -------------------------------------------------------
def test_service_cards_show_each_services_own_numbers():
    shown = cards(run_page())
    assert all(list(metrics) == LABELS for metrics in shown.values())

    pothole, streetlight = shown["Pothole"], shown["Street Light Outage"]
    assert pothole["On time, last 28 days"].value == "34.1%"
    # the fixture loads Nov 3, 3:00 PM ET, so the 28-day window opens Oct 6
    assert pothole["On time, last 28 days"].delta == "of 311 cases due · opened since Oct 6"
    assert streetlight["On time, last 28 days"].value == "37.5%"
    assert pothole["Open past target"].value == "522"
    assert pothole["Open past target"].delta == "100% of 522 open"
    assert streetlight["Open past target"].value == "935"
    assert streetlight["Open past target"].delta == "85% of 1,101 open"
    assert pothole["Opened, last 7 days"].value == "57"
    assert pothole["Opened, last 7 days"].delta == "36 closed"
    assert streetlight["Opened, last 7 days"].value == "121"


def test_headline_numbers_are_model_services_not_all_services():
    values = [m.value for m in run_page().metric]
    assert "3,501" not in values and "313" not in values       # the old all-services sums


def test_311_rule_tiles_carry_no_goal_delta():
    for metrics in cards(run_page()).values():
        for metric in metrics.values():
            assert "pts" not in (metric.delta or "")
            assert not metric.proto.delta_description
            assert "goal" not in metric.label.lower() and "goal" not in (metric.help or "").lower()
            assert "goal" not in (metric.delta or "").lower()


def test_sparkline_is_the_weekly_311_rate_from_summed_counts():
    weekly = data.weekly()
    for service, metrics in cards(run_page()).items():
        partial = [weekly["week_start"].min(), weekly["week_start"].max()]
        rows = weekly[(weekly["service_name"] == service) & (weekly["eligible_cases"] >= 20)
                      & ~weekly["week_start"].isin(partial)]
        # in percent, so the sparkline's hover reads "36.4", not "0.3636"
        expected = [round(r * 100, 1) for r in 1 - rows["overdue_cases"] / rows["eligible_cases"]]
        assert list(metrics["On time, last 28 days"].proto.chart_data) == pytest.approx(expected)
        # six weeks in the fixture; the partial first and latest are left off, as on Service Performance
        assert len(expected) == 4


def test_goal_chart_says_why_its_rates_differ_from_the_cards():
    # two rules on one page: the chart's caption has to say which way they differ
    captions = " ".join(c.value for c in run_page().caption)
    assert "more lenient of the two rules" in captions
    assert "higher than the target-date rates in the cards above" in captions


def test_sparkline_skips_weeks_with_fewer_than_20_cases_due(monkeypatch):
    weeks = sorted(data.weekly()["week_start"].unique())

    def thin(weekly):
        weekly.loc[(weekly["service_name"] == "Pothole") & (weekly["week_start"] == weeks[1]),
                   ["eligible_cases", "overdue_cases"]] = [19, 10]
        return weekly
    change_mart(monkeypatch, "mart_service_performance_weekly", thin)
    trend = cards(run_page())["Pothole"]["On time, last 28 days"].proto.chart_data
    assert len(trend) == 3                                   # four full weeks, one too thin


def test_missing_service_row_shows_na(monkeypatch):
    change_mart(monkeypatch, "mart_service_snapshot", lambda snap: snap[snap["service_name"] != "Pothole"])

    shown = cards(run_page())
    assert [m.value for m in shown["Pothole"].values()] == ["n/a"] * 3
    assert not any(m.delta for m in shown["Pothole"].values())
    assert shown["Street Light Outage"]["On time, last 28 days"].value == "37.5%"


def test_missing_numbers_show_na_not_zero(monkeypatch):
    blank = ["on_time_rate_last_28d", "open_past_target_now", "opened_last_7d"]
    change_mart(monkeypatch, "mart_service_snapshot",
                lambda snap: snap.assign(**{column: float("nan") for column in blank}))

    at = run_page()
    assert [metric.value for metric in at.metric] == ["n/a"] * 6
    assert "backlog" not in charts(at)                       # a note instead of an empty chart
    assert "No open cases are past their target." in [note.value for note in at.info]


# --- the goal chart (CityScore rule) ------------------------------------------------------------
def test_the_goal_appears_only_on_the_cityscore_chart():
    found = charts(run_page())
    goal_spec, rows, _ = found["goal"]
    assert "on_time_rate_cityscore" in rows.columns
    assert "on_time_rate" not in rows.columns and "on_time_rate_311" not in rows.columns
    assert "rule" in layers(goal_spec)
    backlog_spec, _, _ = found["backlog"]
    assert "rule" not in layers(backlog_spec) and "goal" not in json.dumps(flat(backlog_spec))


def test_goal_title_states_the_takeaway(monkeypatch):
    assert "Neither service reached the 80% goal in any week shown" in titles(run_page())

    weeks = sorted(data.benchmark()["week_start"].unique())

    def one_good_week(bench):
        bench.loc[(bench["service_name"] == "Pothole") & (bench["week_start"] == weeks[1]),
                  "on_time_rate_cityscore"] = 0.85
        return bench
    change_mart(monkeypatch, "mart_benchmark_weekly", one_good_week)
    assert ("Weeks at or above the 80% goal: Potholes 1 of 6, Streetlight outages 0 of 5"
            in titles(run_page()))


def test_line_chart_leaves_out_weeks_with_too_few_eligible_cases():
    bench = data.benchmark()
    thin = bench[bench["eligible_cases"] < 20]
    assert len(thin) == 1                       # the fixture's latest Street Light Outage week

    at = run_page()
    _, rows, _ = charts(at)["goal"]
    assert len(rows) == len(bench) - len(thin) == 11
    assert (rows["eligible_cases"] >= 20).all()
    assert rows.merge(thin, on=["service_name", "week_start"]).empty
    assert rows["on_time_rate_cityscore"].notna().all()
    assert len(at.dataframe[1].value) == 11     # the CityScore table under "Show data" lists the same weeks


def test_the_cutoff_is_20_eligible_cases(monkeypatch):
    weeks = sorted(data.benchmark()["week_start"].unique())
    change_mart(monkeypatch, "mart_benchmark_weekly", lambda bench: set_eligible(
        set_eligible(bench, "Pothole", weeks[-1], 19), "Street Light Outage", weeks[-2], 20))

    _, rows, _ = charts(run_page())["goal"]
    last_week = rows.groupby("service_name")["week_start"].max()
    assert last_week["Pothole"] == weeks[-2]                 # 19 eligible: dropped
    assert last_week["Street Light Outage"] == weeks[-2]     # 20 eligible: kept
    assert rows["eligible_cases"].min() == 20


def test_thin_week_in_the_middle_is_a_gap_in_the_line(monkeypatch):
    weeks = sorted(data.benchmark()["week_start"].unique())
    change_mart(monkeypatch, "mart_benchmark_weekly",
                lambda bench: set_eligible(bench, "Pothole", weeks[2], 5))

    _, rows, _ = charts(run_page())["goal"]
    gap = rows[(rows["service_name"] == "Pothole") & (rows["week_start"] == weeks[2])]
    assert len(gap) == 1                                     # the week keeps its place on the axis
    assert gap["on_time_rate_cityscore"].isna().all()        # with no value: a break, not a zero
    assert rows["on_time_rate_cityscore"].notna().sum() == 10


def test_line_chart_follows_the_chart_rules():
    spec, _, _ = charts(run_page())["goal"]
    marks = layers(spec)
    assert set(marks) == {"line", "point", "rule", "text"}
    assert "resolve" not in spec                             # one shared y-axis, never two

    y = marks["line"]["encoding"]["y"]
    assert y["scale"]["domain"] == [0, 1] and y["axis"]["format"] == ".0%"
    assert marks["line"]["mark"]["strokeWidth"] == 2

    color = marks["line"]["encoding"]["color"]
    assert dict(zip(color["scale"]["domain"], color["scale"]["range"])) == data.SERVICE_COLORS
    assert color["legend"] is not None                       # two series: a legend

    assert marks["rule"]["mark"]["color"] == data.GOAL_COLOR and marks["rule"]["mark"]["strokeDash"]
    assert marks["rule"]["encoding"]["y"]["field"] == "goal"
    assert marks["text"]["mark"]["color"] == data.GOAL_COLOR  # the goal label is neutral ink
    assert all("tooltip" in layer["encoding"] for layer in flat(spec))
    formats = {tip["field"]: tip.get("format") for tip in marks["point"]["encoding"]["tooltip"]}
    assert formats["on_time_rate_cityscore"] == ".1%" and formats["week_start"] == "%b %-d, %Y"


def test_goal_rule_reads_the_goal_from_the_mart(monkeypatch):
    change_mart(monkeypatch, "mart_benchmark_weekly", lambda bench: bench.assign(city_goal=0.75))
    at = run_page()
    spec, _, element = charts(at)["goal"]
    assert "Neither service reached the 75% goal in any week shown" in titles(at)
    goal = next(frame for frame in datasets(element).values() if "goal" in frame.columns)
    assert goal.to_dict("records") == [{"goal": 0.75, "label": "Goal 75%"}]


def test_a_service_keeps_its_color_when_it_is_the_only_line(monkeypatch):
    change_mart(monkeypatch, "mart_benchmark_weekly",
                lambda bench: bench[bench["service_name"] == "Street Light Outage"])

    at = run_page()
    spec, _, _ = charts(at)["goal"]
    color = layers(spec)["line"]["encoding"]["color"]
    assert color["scale"]["range"] == [data.SERVICE_COLORS["Street Light Outage"]]
    assert color["legend"] is None                           # one series: the title names it
    # one service that never met the goal: the title has to say "did not", not "reached"
    assert "Streetlight outages did not reach the 80% goal in any week shown" in titles(at)


# --- backlog in context -------------------------------------------------------------------------
def test_backlog_bars_color_model_services_and_grey_the_rest():
    at = run_page()
    spec, rows, _ = charts(at)["backlog"]
    # Needle Pickup has nothing past target, so it gets no bar
    assert list(rows["service_name"]) == ["Sidewalk Repair", "Street Light Outage", "Pothole"]
    assert list(rows["open_past_target_now"]) == [2044, 935, 522]

    bar = layers(spec)["bar"]
    assert bar["mark"]["cornerRadiusEnd"] == 4
    color = bar["encoding"]["color"]
    assert dict(zip(color["scale"]["domain"], color["scale"]["range"])) == {
        "Sidewalk Repair": ui.OTHER, **data.SERVICE_COLORS}
    assert color["legend"] is None                           # the axis names each bar
    assert bar["encoding"]["y"]["sort"] == list(rows["service_name"])
    assert all("tooltip" in layer["encoding"] for layer in flat(spec))
    assert layers(spec)["text"]["mark"]["color"] == ui.INK   # counts never wear the series color
    assert ("Streetlight outages have the 2nd-largest overdue backlog of 3 services; potholes the 3rd"
            in titles(at))


def test_backlog_keeps_a_model_service_outside_the_top_ten(monkeypatch):
    more = pd.DataFrame({"service_name": [f"Service {n}" for n in range(1, 13)],
                         "open_past_target_now": [float(1000 + n) for n in range(1, 13)]})
    change_mart(monkeypatch, "mart_service_snapshot", lambda snap: pd.concat([snap, more]))

    at = run_page()
    _, rows, _ = charts(at)["backlog"]
    # top 10 (Sidewalk Repair, Service 12..4), then both model services at #14 and #15
    assert list(rows["service_name"]) == ["Sidewalk Repair", *[f"Service {n}" for n in range(12, 3, -1)],
                                          "Street Light Outage", "Pothole"]
    assert ("Streetlight outages have the 14th-largest overdue backlog of 15 services; potholes the 15th"
            in titles(at))


def test_show_data_has_the_tables_behind_every_card():
    at = run_page()
    assert [expander.label for expander in at.expander] == ["Show data"]
    snapshot, weekly, backlog = (frame.value for frame in at.dataframe)
    assert list(snapshot["Service"]) == list(data.MODEL_SERVICES)
    assert snapshot["On time, last 28 days"].round(2).tolist() == [34.06, 37.46]
    assert list(snapshot["Open past target"]) == [522, 935]
    assert list(weekly.columns) == ["Service", "Week of", "On-time rate", "Eligible cases"]
    assert weekly["On-time rate"].iloc[0] == 33.0            # percentage points, Pothole's first week
    assert list(backlog["Service"]) == ["Sidewalk Repair", "Street Light Outage", "Pothole"]
    assert list(backlog["Open past target"]) == [2044, 935, 522]


def test_the_page_shows_no_model_output_and_points_to_early_warning():
    at = run_page()
    texts = [c.value for c in at.caption] + [m.value for m in at.markdown] + titles(at)
    assert any("on the Early Warning page" in t for t in texts)
    assert not [m for m in at.metric if re.search(r"risk|score|predict", m.label, re.IGNORECASE)]
