"""The Neighborhood Map page, run headless against the fake marts in conftest.py.

Fixture numbers used below (mart_neighborhood_performance):
  Pothole       Dorchester 70 of 100 due, Roxbury 30 of 60, Back Bay 10 of 40, Longwood 3 of 4 (thin)
                -> citywide 113 of 204 = 55.4%; open past target 25+12+4+2 = 43 of 57 open
  Street Light  Dorchester 90 of 150, Roxbury 60 of 80 -> citywide 150 of 230 = 65.2%
  Sidewalk      Dorchester 45 of 50
  Needle Pickup Fenway 0 of 3: nothing to rate anywhere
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
PAGE = str(Path(__file__).resolve().parents[1] / "views" / "neighborhood_map.py")
TILES = ["Overdue rate, citywide", "Most overdue neighborhood", "Least overdue neighborhood",
         "Open past target now"]


def run_page(service: str | None = None, other: str | None = None) -> AppTest:
    """Run the page; pick a model service, or "Other services" plus a context view."""
    at = AppTest.from_file(PAGE, default_timeout=60).run()
    if service is not None:
        at.segmented_control(key="map_service").set_value(service).run()
    if other is not None:
        at.selectbox(key="map_other").set_value(other).run()
    assert not at.exception, at.exception
    assert not at.warning, at.warning
    return at


def tiles(at: AppTest) -> dict:
    return {m.label: (m.value, m.delta) for m in at.metric}


def charts(at: AppTest) -> dict:
    """{ui.chart id: (spec, element)}."""
    found = {}
    for element in at.get("vega_lite_chart"):
        spec = json.loads(element.proto.spec)
        found[spec["usermeta"]["id"]] = (spec, element)
    return found


def flat(spec: dict) -> list[dict]:
    if "layer" in spec:
        return [leaf for layer in spec["layer"] for leaf in flat(layer)]
    return [spec]


def _features(node) -> list[dict]:
    if isinstance(node, dict):
        if node.get("type") == "Feature":
            return [node]
        node = list(node.values())
    return [f for child in node for f in _features(child)] if isinstance(node, list) else []


def shape_layers(spec: dict) -> list[dict]:
    """The geoshape layers that paint fills (the hover overlay is transparent)."""
    return [layer for layer in flat(spec)
            if layer["mark"]["type"] == "geoshape" and layer["mark"].get("fill") != "transparent"]


def layer_features(spec: dict, layer: dict) -> list[dict]:
    """The features one layer draws, whether inline or in the spec's top-level datasets."""
    source = layer.get("data", {})
    if "values" in source:
        return _features(source["values"])
    return _features(spec.get("datasets", {}).get(source.get("name"), []))


def painted(at: AppTest) -> dict:
    """{neighborhood: overdue rate or None}, one entry per painted shape."""
    spec, _ = charts(at)["map"]
    out = {}
    for layer in shape_layers(spec):
        for feature in layer_features(spec, layer):
            out[feature["properties"]["name"]] = feature["properties"].get("overdue_rate")
    return out


def ranking(at: AppTest):
    """The ranking chart's rows in the order drawn, or None when the chart isn't on the page."""
    found = charts(at)
    if "ranking" not in found:
        return None
    spec, element = found["ranking"]
    frames = {d.name: pa.ipc.open_stream(d.data.data).read_pandas() for d in element.proto.datasets}
    bars = next(layer for layer in flat(spec) if layer["mark"]["type"] == "bar")
    name = bars.get("data", spec.get("data"))["name"]
    return frames[name]


def titles(at: AppTest) -> list[str]:
    return [header.value for header in at.subheader]


# --- controls -----------------------------------------------------------------------------------
def test_default_is_pothole_and_the_model_services_are_the_primary_control():
    at = run_page()
    control = at.segmented_control(key="map_service")
    assert control.value == "Pothole"
    assert list(control.options) == ["Pothole", "Street Light Outage", "Other services"]
    assert not at.selectbox                                   # context picker only on request
    assert at.title[0].value == "Neighborhood Map"


def test_switching_to_street_light_outage():
    at = run_page("Street Light Outage")
    shown = tiles(at)
    assert shown["Overdue rate, citywide"] == ("65.2%", "150 of 230 cases due")
    assert shown["Most overdue neighborhood"] == ("75.0%", "Roxbury")
    assert shown["Least overdue neighborhood"] == ("60.0%", "Dorchester")
    assert list(ranking(at)["neighborhood"]) == ["Roxbury", "Dorchester"]
    assert ("Streetlight outages go overdue most often in Roxbury (75%) and least in Dorchester (60%)"
            in titles(at))


# --- headline numbers ---------------------------------------------------------------------------
def test_headline_numbers_pool_every_case_of_the_service():
    shown = tiles(run_page())
    assert list(shown) == TILES
    assert shown["Overdue rate, citywide"] == ("55.4%", "113 of 204 cases due")   # Longwood included
    assert shown["Most overdue neighborhood"] == ("70.0%", "Dorchester")
    assert shown["Least overdue neighborhood"] == ("25.0%", "Back Bay")
    assert shown["Open past target now"] == ("43", "of 57 open")


def test_titles_state_the_takeaway():
    found = titles(run_page())
    assert "Potholes go overdue most often in Dorchester (70%) and least in Back Bay (25%)" in found
    assert "1 of 3 rated neighborhoods are above the citywide 55%" in found


def test_the_open_past_target_count_says_its_time_scope():
    metric = next(m for m in run_page().metric if m.label == "Open past target now")
    assert data.MODEL_START in metric.help and "all history" in metric.help


# --- the map ------------------------------------------------------------------------------------
def test_map_draws_all_25_neighborhoods_and_greys_the_thin_ones():
    shapes = painted(run_page())
    assert len(shapes) == 25 == len(data.boundaries())
    assert {name for name, rate in shapes.items() if rate is not None} == {"Dorchester", "Roxbury", "Back Bay"}
    assert shapes["Dorchester"] == pytest.approx(0.70)
    assert shapes["Longwood"] is None                         # 4 cases due: grey, unrated


def test_map_uses_the_services_own_hue_and_grey_for_thin_ones():
    spec, _ = charts(run_page())["map"]
    rated, thin = None, None
    for layer in shape_layers(spec):
        color = layer["encoding"]["color"]
        if color["type"] == "quantitative":
            rated = color
        else:
            thin = color
    assert data.SERVICE_COLORS["Pothole"] in rated["scale"]["range"]        # one hue, light to dark
    assert "scheme" not in rated["scale"]
    assert rated["legend"]["title"] == "Overdue rate"
    assert rated["legend"]["orient"] == thin["legend"]["orient"] == "bottom"   # below the shapes
    assert thin["scale"]["range"] == ["#efeee9"]
    assert all("tooltip" in layer["encoding"] for layer in flat(spec))

    spec, _ = charts(run_page("Street Light Outage"))["map"]
    ramp = next(l["encoding"]["color"] for l in shape_layers(spec)
                if l["encoding"]["color"]["type"] == "quantitative")["scale"]["range"]
    assert data.SERVICE_COLORS["Street Light Outage"] in ramp


def test_map_labels_skip_the_small_downtown_neighborhoods():
    spec, _ = charts(run_page())["map"]
    texts = [layer for layer in flat(spec) if layer["mark"]["type"] == "text"]
    assert texts and all(layer["mark"]["color"] == ui.INK for layer in texts)   # neutral ink
    assert any(layer["mark"].get("stroke") == ui.SURFACE for layer in texts)    # the halo
    names = {row["name"] for row in texts[0]["data"].get("values", [])} or {
        row["name"] for row in spec["datasets"][texts[0]["data"]["name"]]}
    assert {"Dorchester", "Roxbury", "East Boston"} <= names
    assert not names & {"Leather District", "Bay Village", "Chinatown"}


def test_map_has_a_hover_state():
    spec, _ = charts(run_page())["map"]
    params = spec.get("params", []) + [p for layer in flat(spec) for p in layer.get("params", [])]
    assert any(param["name"] == "hover" for param in params)
    overlay = next(layer for layer in flat(spec) if layer["mark"].get("fill") == "transparent")
    condition = overlay["encoding"]["stroke"]["condition"]
    condition = condition[0] if isinstance(condition, list) else condition
    assert condition["param"] == "hover"
    assert "tooltip" in overlay["encoding"]


# --- the ranking --------------------------------------------------------------------------------
def test_ranking_is_most_overdue_first_and_skips_unrated():
    at = run_page()
    rows = ranking(at)
    assert list(rows["neighborhood"]) == ["Dorchester", "Roxbury", "Back Bay"]
    spec, _ = charts(at)["ranking"]
    marks = {layer["mark"]["type"]: layer for layer in flat(spec)}
    assert marks["bar"]["mark"]["color"] == data.SERVICE_COLORS["Pothole"]
    assert marks["bar"]["mark"]["cornerRadiusEnd"] == 4
    assert marks["rule"]["mark"]["strokeDash"]                # citywide reference, dashed
    values = next(layer for layer in flat(spec) if layer["mark"]["type"] == "text"
                  and layer["encoding"].get("text", {}).get("field") == "rate")
    assert values["encoding"]["x"] == {"value": "width"}       # a fixed column at the right edge
    assert values["mark"]["align"] == "right"
    assert marks["bar"]["encoding"]["x"]["scale"]["domain"][1] >= 1.2   # a 100% bar stops short of it
    assert all(layer["mark"]["color"] != data.SERVICE_COLORS["Pothole"]
               for layer in flat(spec) if layer["mark"]["type"] == "text")
    assert all("tooltip" in layer["encoding"] for layer in flat(spec))


# --- context views ------------------------------------------------------------------------------
def test_all_services_pools_cases_and_is_grey():
    at = run_page("Other services")
    assert at.selectbox(key="map_other").value == "All services"
    assert painted(at)["Dorchester"] == pytest.approx(205 / 300)    # not the mean of 70%, 60%, 90%
    assert tiles(at)["Overdue rate, citywide"][0] == f"{(113 + 150 + 45 + 0) / (204 + 230 + 50 + 3):.1%}"
    spec, _ = charts(at)["ranking"]
    bar = next(layer for layer in flat(spec) if layer["mark"]["type"] == "bar")
    assert bar["mark"]["color"] == ui.OTHER
    spec, _ = charts(at)["map"]
    ramp = next(l["encoding"]["color"] for l in shape_layers(spec)
                if l["encoding"]["color"]["type"] == "quantitative")["scale"]["range"]
    assert not set(ramp) & set(data.SERVICE_COLORS.values())
    assert any("per-service" in c.value or "one service" in c.value for c in at.caption)


def test_a_service_with_nothing_to_rate_says_so():
    at = run_page("Other services", "Needle Pickup")
    assert ranking(at) is None
    assert "No neighborhood has 20 or more cases due for Needle Pickup" in at.info[0].value
    assert all(rate is None for rate in painted(at).values())
    assert len(painted(at)) == 25
    shown = tiles(at)
    assert shown["Overdue rate, citywide"][0] == "n/a"        # 3 cases due: too few to rate
    assert shown["Most overdue neighborhood"][0] == "n/a"
    assert "No neighborhood has 20 or more Needle Pickup cases due yet" in titles(at)


# --- words and scope ----------------------------------------------------------------------------
def _all_text(at: AppTest) -> list[str]:
    texts = ([t.value for t in at.title] + titles(at) + [c.value for c in at.caption]
             + [m.value for m in at.markdown] + [m.label for m in at.metric]
             + [m.help or "" for m in at.metric] + [m.delta or "" for m in at.metric]
             + [i.value for i in at.info])
    texts += [json.dumps(flat(spec)) for spec, _ in charts(at).values()]
    texts += [" ".join(map(str, frame.value.columns)) for frame in at.dataframe]
    return texts


@pytest.mark.parametrize("pick", [(None, None), ("Street Light Outage", None), ("Other services", None)])
def test_the_page_says_overdue_never_late_and_shows_no_goal(pick):
    at = run_page(*pick)
    for text in _all_text(at):
        assert not re.search(r"\blate\b", text, re.IGNORECASE), text
        assert not re.search(r"\bgoal\b|cityscore", text, re.IGNORECASE), text


def test_the_honest_notes_are_on_the_page():
    text = " ".join(_all_text(run_page()))
    assert "fewer than 20 cases due" in text
    assert "Looker Studio" in text and "recorded on the 311 case" in text
    assert "per-service views are the fair comparison" in text
    assert f"since {data.MODEL_START}" in text and "all history" in text


def test_no_model_output():
    at = run_page()
    assert not [m for m in at.metric if re.search(r"risk|score|predict", m.label, re.IGNORECASE)]
    assert any("on the Early Warning page" in c.value for c in at.caption)


def test_show_data_lists_every_neighborhood_most_overdue_first():
    at = run_page()
    assert [expander.label for expander in at.expander] == ["Show data"]
    table = at.dataframe[0].value
    assert list(table["Neighborhood"][:3]) == ["Dorchester", "Roxbury", "Back Bay"]
    assert table["Overdue rate"].iloc[0] == pytest.approx(70.0)        # percentage points
    assert len(table) == 25
    assert table.set_index("Neighborhood").loc["Longwood", "On the map"].startswith("Grey")


def test_cases_with_no_outline_count_citywide_but_are_not_drawn(monkeypatch):
    fake = data.load
    extra = pd.DataFrame([{"service_name": "Pothole", "neighborhood": "Boston", "cases_opened": 10,
                           "eligible_cases": 10, "overdue_cases": 10, "open_now": 1,
                           "open_past_target_now": 1, "overdue_rate": 1.0, "on_time_rate": 0.0}])
    monkeypatch.setattr(data, "load", lambda name: data._tidy(pd.concat([fake(name), extra]))
                        if name == "mart_neighborhood_performance" else fake(name))
    at = run_page()
    assert tiles(at)["Overdue rate, citywide"][0] == f"{123 / 214:.1%}"
    assert "Boston" not in painted(at)
    table = at.dataframe[0].value.set_index("Neighborhood")
    assert table.loc["Boston", "On the map"] == "Not on the map"
