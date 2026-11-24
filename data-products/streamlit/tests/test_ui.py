"""The shared layer: chart theme, color rules, goal helpers, CSS, and the app shell."""

import re
from pathlib import Path

import altair as alt
import pandas as pd
from streamlit.testing.v1 import AppTest

import data
import ui

APP = str(Path(__file__).resolve().parents[1] / "app.py")


def test_chart_theme_is_registered_and_uses_the_deck_fonts():
    assert alt.theme.active == "ba882"
    config = alt.Chart(pd.DataFrame({"x": [1]})).mark_point().encode(x="x:Q").to_dict()["config"]
    assert config["font"].startswith("IBM Plex Sans")
    assert config["title"]["font"].startswith("Space Grotesk")
    assert config["line"]["strokeWidth"] == 2 and config["bar"]["cornerRadiusEnd"] == 4


def test_model_services_keep_their_colors_and_everything_else_is_grey():
    assert ui.service_color("Pothole") == "#2a78d6"
    assert ui.service_color("Street Light Outage") == "#eb6834"
    assert ui.service_color("Sidewalk Repair") == ui.OTHER == data.OTHER_COLOR

    color = ui.color_by_service(["Pothole", "Sidewalk Repair"]).to_dict()
    assert color["scale"]["range"] == ["#2a78d6", ui.OTHER]
    assert color["legend"] is not None                              # two series: a legend
    assert ui.color_by_service(["Pothole"]).to_dict()["legend"] is None


def test_goal_delta_is_points_vs_goal_and_empty_when_unknown():
    assert ui.goal_delta(0.47, 0.80) == {"delta": "-33.0 pts", "delta_description": "vs 80% goal"}
    assert ui.goal_delta(float("nan"), 0.80) == {}
    assert ui.goal_delta(0.5, None) == {}


def test_goal_rule_is_dashed_neutral_and_labeled():
    spec = ui.goal_rule(0.8).to_dict()
    rule, text = spec["layer"]
    assert rule["mark"]["color"] == data.GOAL_COLOR and rule["mark"]["strokeDash"]
    assert text["mark"]["color"] == data.GOAL_COLOR
    assert [d for d in spec["datasets"].values()][0] == [{"goal": 0.8, "label": "Goal 80%"}]


def test_css_targets_testids_and_keys_never_hashed_classes():
    assert "st-emotion" not in ui.CSS and not re.search(r"\.e[0-9a-z]{6,}\b", ui.CSS)
    assert '[data-testid="stMetricValue"]' in ui.CSS


def test_app_shell_runs_with_sidebar_and_freshness():
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception, at.exception
    sidebar = [c.value for c in at.sidebar.caption]
    assert any(f"Data as of {data.as_of_label()}" in c and data.source_label() in c for c in sidebar)
    assert at.title[0].value == "Overview"                            # the default page ran
