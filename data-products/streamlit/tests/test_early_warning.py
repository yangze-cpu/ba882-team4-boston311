"""The Early Warning page, run headless against the fake model views in conftest.py.

Fixture numbers used below (clock fixed at conftest.NOW): 10 open streetlight cases scored Nov 23,
6 flagged (SL-101..SL-106, SL-106 exactly at 0.50), 3 of those reach their target within 3 days
(SL-104 already a day past it). Latest successful run: AUC 0.655 vs baseline 0.607, precision 69%,
recall 67%, 591 validation cases. Live check: flagged 8 of 11 went overdue (73%), not flagged 6 of
9 (67%), 14 of 20 overall (70%).
"""

import json
import re
from pathlib import Path

import pandas as pd
import pyarrow as pa
from streamlit.testing.v1 import AppTest

import conftest
import data
import ui

PAGE = Path(__file__).resolve().parents[1] / "views" / "early_warning.py"
HEADLINE = ["Open cases scored", "Flagged (50%+)", "Flagged, due in 3 days"]
TRUST = ["AUC", "Precision", "Recall", "Live check, flagged", "Live check, not flagged"]


def run_page() -> AppTest:
    at = AppTest.from_file(str(PAGE), default_timeout=30).run()
    assert not at.exception, at.exception
    assert not at.warning, at.warning
    return at


def metrics(at: AppTest) -> dict:
    return {m.label: m for m in at.metric}


def charts(at: AppTest) -> dict:
    found = {}
    for element in at.get("vega_lite_chart"):
        spec = json.loads(element.proto.spec)
        frames = {d.name: pa.ipc.open_stream(d.data.data).read_pandas() for d in element.proto.datasets}
        found[spec["usermeta"]["id"]] = (spec, frames)
    return found


def flat(spec: dict) -> list[dict]:
    if "layer" in spec:
        return [leaf for layer in spec["layer"] for leaf in flat(layer)]
    return [spec]


def layer_rows(spec: dict, frames: dict, mark: str) -> pd.DataFrame:
    leaf = next(layer for layer in flat(spec) if layer["mark"]["type"] == mark)
    return frames[(leaf.get("data") or spec["data"])["name"]]


def titles(at: AppTest) -> list[str]:
    return [h.value for h in at.subheader]


def all_text(at: AppTest) -> list[str]:
    texts = ([t.value for t in at.title] + titles(at) + [c.value for c in at.caption]
             + [m.value for m in at.markdown] + [i.value for i in at.info]
             + [m.label for m in at.metric] + [m.help or "" for m in at.metric]
             + [m.delta or "" for m in at.metric])
    return texts + [json.dumps(flat(spec)) for spec, _ in charts(at).values()]


def with_scores(monkeypatch, change) -> None:
    fake = data.load
    monkeypatch.setattr(data, "load", lambda name: data._typed(change(conftest.FRAMES[name]()), name)
                        if name == "v_at_risk_cases" else fake(name))


def with_closed(monkeypatch, case_ids: list[str]) -> None:
    """Mark these scored cases as closed since they were scored."""
    fake = data.load
    closed = data._typed(pd.DataFrame({"case_id": case_ids}), "closed_scored_cases")
    monkeypatch.setattr(data, "load", lambda name: closed if name == "closed_scored_cases" else fake(name))


# --- headline -----------------------------------------------------------------------------------
def test_header_and_headline_numbers():
    at = run_page()
    assert at.title[0].value == "Early Warning"
    chips = [m.value for m in at.markdown if "-badge[" in m.value]
    assert any("Open cases scored Nov 23, 2026" in chip for chip in chips)
    shown = metrics(at)
    assert list(shown)[:3] == HEADLINE
    assert shown["Open cases scored"].value == "10"
    assert shown["Flagged (50%+)"].value == "6"                 # 0.50 exactly counts as flagged
    assert shown["Flagged (50%+)"].delta == "60% of scored"
    assert shown["Flagged, due in 3 days"].value == "3"
    assert shown["Flagged, due in 3 days"].delta == "incl. 1 already past target"
    assert "6 of 10 open cases are flagged as likely to go overdue" in titles(at)


def test_scored_cases_that_have_closed_are_left_out(monkeypatch):
    # the model team's view keeps a case until its target passes, even after it closes early;
    # a closed case can't go overdue, so it must not be counted or queued as an open case
    with_closed(monkeypatch, ["SL-101", "SL-109"])                 # one flagged (0.88), one not (0.31)
    at = run_page()
    shown = metrics(at)
    assert shown["Open cases scored"].value == "8"
    assert shown["Flagged (50%+)"].value == "5"
    assert "5 of 8 open cases are flagged as likely to go overdue" in titles(at)
    assert not [t for t in all_text(at) if "SL-101" in t]
    queue = at.dataframe[0].value
    assert "SL-101" not in set(queue.astype(str).values.ravel())
    assert "left out" in shown["Open cases scored"].help


def test_queue_lists_flagged_cases_most_at_risk_first():
    at = run_page()
    queue = at.dataframe[0].value
    assert list(queue["Case"]) == ["SL-101", "SL-102", "SL-103", "SL-104", "SL-105", "SL-106"]
    assert queue["Risk"].round(6).tolist() == [88.0, 81.0, 74.0, 66.0, 58.0, 50.0]
    assert queue["Days to target"].round(1).tolist() == [1.5, 10.0, 0.5, -1.0, 12.0, 6.0]
    assert list(queue.columns) == ["Case", "Service", "Neighborhood", "Team", "Opened",
                                   "Target date", "Days to target", "Risk"]
    assert "The queue: 6 flagged cases, most at risk first" in titles(at)


# --- trust --------------------------------------------------------------------------------------
def test_trust_numbers_come_from_the_latest_successful_run_and_summed_live_counts():
    at = run_page()
    shown = metrics(at)
    assert list(shown)[3:] == TRUST
    assert shown["AUC"].value == "0.655" and shown["AUC"].delta == "baseline 0.607"
    assert shown["Precision"].value == "69%" and shown["Recall"].value == "67%"
    assert shown["Live check, flagged"].value == "73%"
    assert shown["Live check, flagged"].delta == "8 of 11 went overdue"
    assert shown["Live check, not flagged"].value == "67%"
    assert shown["Live check, not flagged"].delta == "6 of 9 went overdue"
    assert "A modest edge: flagged cases went overdue 73% of the time, the rest 67%" in titles(at)
    captions = " ".join(c.value for c in at.caption)
    assert "run_20261123" in captions and "591 cases" in captions      # not the failed newer run
    assert "Most cases go overdue either way (70% of the 20 judged so far)" in captions
    assert "only modestly better than its baseline" in captions


def test_trust_card_sits_right_after_the_headline():
    order = titles(run_page())
    assert order.index("A modest edge: flagged cases went overdue 73% of the time, the rest 67%") == 1


# --- services present or absent -------------------------------------------------------------------
def test_an_absent_service_is_explained():
    at = run_page()
    note = " ".join(c.value for c in at.caption)
    assert "No potholes in the queue today" in note and "about a day after it opens" in note
    spec, frames = charts(at)["neighborhoods"]
    color = next(l for l in flat(spec) if l["mark"]["type"] == "bar")["encoding"]["color"]
    assert color["scale"]["range"] == [data.SERVICE_COLORS["Street Light Outage"]]
    assert color["legend"] is None                                  # one series: no legend


def test_both_services_present(monkeypatch):
    with_scores(monkeypatch, lambda frame: pd.concat([frame, conftest.pothole_scores()]))
    at = run_page()
    shown = metrics(at)
    assert shown["Open cases scored"].value == "12"
    assert shown["Open cases scored"].delta == "Potholes 2 · Streetlight outages 10"
    assert shown["Flagged (50%+)"].value == "7"
    assert shown["Flagged, due in 3 days"].value == "4"
    assert not [c for c in at.caption if "in the queue today" in c.value]
    assert at.dataframe[0].value["Case"].tolist()[:2] == ["SL-101", "SL-102"]
    assert "PH-201" in at.dataframe[0].value["Case"].tolist()

    spec, frames = charts(at)["neighborhoods"]
    bar = next(l for l in flat(spec) if l["mark"]["type"] == "bar")
    assert dict(zip(bar["encoding"]["color"]["scale"]["domain"], bar["encoding"]["color"]["scale"]["range"])) \
        == data.SERVICE_COLORS
    assert bar["encoding"]["color"]["legend"] is not None          # two series: a legend
    _, hist_frames = charts(at)["scores"]
    hist = next(f for f in hist_frames.values() if "cases" in f.columns)
    assert set(hist["service_name"]) == set(data.MODEL_SERVICES)
    assert hist["cases"].sum() == 12


def test_streetlights_absent_potholes_present(monkeypatch):
    with_scores(monkeypatch, lambda frame: conftest.pothole_scores())
    at = run_page()
    note = " ".join(c.value for c in at.caption)
    assert "No streetlight outages in the queue today" in note
    assert metrics(at)["Open cases scored"].value == "2"


def test_nothing_scored_in_bigquery_mode(monkeypatch):
    with_scores(monkeypatch, lambda frame: frame.iloc[0:0])
    at = run_page()
    assert "No open case is waiting on an outcome" in titles(at)
    assert metrics(at)["AUC"].value == "0.655"                      # trust card still shows


# --- charts -------------------------------------------------------------------------------------
def test_neighborhood_ranking():
    at = run_page()
    spec, frames = charts(at)["neighborhoods"]
    rows = layer_rows(spec, frames, "bar")
    assert rows["neighborhood"].tolist() == ["North End", "Dorchester", "Back Bay"]
    assert rows["flagged"].tolist() == [3, 2, 1]
    assert "North End has the most flagged cases: 3 of its 3 open scored cases" in titles(at)
    bar = next(l for l in flat(spec) if l["mark"]["type"] == "bar")
    assert bar["mark"]["cornerRadiusEnd"] == 4
    assert next(l for l in flat(spec) if l["mark"]["type"] == "text")["mark"]["color"] == ui.INK
    assert all("tooltip" in l["encoding"] for l in flat(spec))


def test_score_histogram_marks_the_cut():
    spec, frames = charts(run_page())["scores"]
    rows = layer_rows(spec, frames, "bar")
    assert rows["cases"].sum() == 10
    assert rows.loc[rows["flagged"], "cases"].sum() == 6
    rule = next(l for l in flat(spec) if l["mark"]["type"] == "rule")
    assert rule["mark"]["strokeDash"] and rule["mark"]["color"] == ui.GOAL
    assert layer_rows(spec, frames, "rule")["x"].tolist() == [0.5]
    assert all("tooltip" in l["encoding"] for l in flat(spec))
    assert "resolve" not in spec                                    # one y-axis


# --- rules ----------------------------------------------------------------------------------------
def test_no_goal_and_never_late():
    texts = all_text(run_page())
    assert not [t for t in texts if re.search(r"\bgoal\b|cityscore", t, re.IGNORECASE)]
    assert not [t for t in texts if "80%" in t]
    assert not [t for t in texts if re.search(r"\blate\b", t, re.IGNORECASE)]


def test_definitions_and_show_data():
    at = run_page()
    defs = next(m.value for m in at.markdown if "**Flagged**" in m.value)
    for term in ("Score", "Flagged", "What it predicts", "When scoring runs", "A missing service"):
        assert f"**{term}**" in defs
    assert "daily, after the data load" in defs and "311 target-date rule" in defs
    assert [e.label for e in at.expander] == ["Show data"]
    assert len(at.dataframe[1].value) == 10                         # every open scored case


def test_local_mode_shows_an_honest_empty_state(monkeypatch):
    monkeypatch.setattr(data, "SOURCE", "local")
    fake = data.load
    monkeypatch.setattr(data, "load", lambda name: data._read(name) if name in data.MODEL_VIEWS else fake(name))
    at = run_page()
    assert "No model scores to show" in titles(at)
    assert any("live only in BigQuery" in i.value for i in at.info)
    assert not at.metric and not at.dataframe and not charts(at)   # no fake numbers
    assert any("**Flagged**" in m.value for m in at.markdown)       # definitions still there
