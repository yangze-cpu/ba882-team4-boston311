# views/neighborhood_map.py
#
# Neighborhood Map, for 311 leadership and department heads: where in the city do Pothole and
# Street Light Outage cases go overdue? Reads mart_neighborhood_performance (cases opened since
# data.MODEL_START) and the city's neighborhood outlines, whose names match the mart's
# `neighborhood` field, so no location matching happens here.
#
# Rules this page keeps (README "Design"):
#   - 311 target-date rule only. The 80% goal belongs to the CityScore rule and never appears here.
#   - "on time" / "overdue", never "late". The shaded measure is the overdue rate.
#   - Rates come from summed counts; "All services" pools cases.
#   - The two model services are the subject and keep their hues; anything else is grey context.

import math

import altair as alt
import pandas as pd
import streamlit as st

import data
import ui

MIN_ELIGIBLE = ui.MIN_ELIGIBLE    # fewer cases due and the rate is noise: grey and unranked
OTHER = "Other services"          # the third segment: opens the context picker
ALL = "All services"
COUNTS = ["cases_opened", "eligible_cases", "overdue_cases", "open_now", "open_past_target_now"]
NO_NEIGHBORHOOD = "No neighborhood recorded"

MAP_HEIGHT = 620
VALUE_COLUMN_DOMAIN = 1.25         # ranking x axis runs to 125%: the last fifth holds the value column
THIN = "#efeee9"                  # neighborhoods with too few cases to rate (lighter than any ramp)
# One hue, light to dark, anchored on the service's own color; grey for context views.
RAMPS = {
    "Pothole": ["#e3edfa", "#8db7ea", "#2a78d6", "#14457f"],
    "Street Light Outage": ["#fde8dc", "#f5a77f", "#eb6834", "#8e3510"],
}
GREY_RAMP = ["#dedcd6", "#b0aea7", "#86847e", "#5c5b57"]
# Names that read better with "the" in a sentence ("most often in the North End").
WITH_THE = {"North End", "South End", "West End", "Leather District", "South Boston Waterfront"}

# Label fitting. The map is drawn at MAP_HEIGHT and fits the card's width (about 565px on a
# laptop, about 590px stacked on a narrow window), so labels are sized for the smaller scale; a
# wider card only adds room.
LABEL_PLOT_WIDTH = 560
LABEL_FONT = 11
LABEL_CHAR_PX = 6.4               # average IBM Plex Sans glyph width at 11px, weight 500
LABEL_LINE_PX = 13
LABEL_OVERHANG_PX = 3             # a glyph may cross the outline sideways this much; the halo covers it


# --- data shaping ------------------------------------------------------------------------------
def service_rows(mart: pd.DataFrame, service: str) -> pd.DataFrame:
    return mart if service == ALL else mart[mart["service_name"] == service]


def citywide(rows: pd.DataFrame) -> dict:
    """The service's pooled numbers, every case counted once: thin neighborhoods, plain "Boston"
    and cases with no neighborhood included. Rate = overdue ÷ due, from summed counts."""
    due, overdue = rows["eligible_cases"].sum(), rows["overdue_cases"].sum()
    return {"due": due, "overdue": overdue, "rate": overdue / due if due else float("nan"),
            "open_past_target": rows["open_past_target_now"].sum(), "open_now": rows["open_now"].sum(),
            "opened": rows["cases_opened"].sum()}


def by_neighborhood(rows: pd.DataFrame, names: list[str]) -> pd.DataFrame:
    """One row per neighborhood: every outline on the map (zeros where the service has no cases)
    plus any mart neighborhood without an outline. Counts are summed before the rate is taken, so
    "All services" pools cases rather than averaging rates. `rate` is blank below MIN_ELIGIBLE."""
    grouped = (rows.assign(neighborhood=rows["neighborhood"].fillna(NO_NEIGHBORHOOD))
               .groupby("neighborhood")[COUNTS].sum())
    index = list(names) + [n for n in grouped.index if n not in set(names)]
    out = grouped.reindex(index, fill_value=0).rename_axis("neighborhood").reset_index()
    out["on_map"] = out["neighborhood"].isin(names)
    out["rated"] = out["eligible_cases"] >= MIN_ELIGIBLE
    out["rate"] = (out["overdue_cases"] / out["eligible_cases"]).where(out["rated"])
    return out


def ranked(table: pd.DataFrame) -> pd.DataFrame:
    """Rated neighborhoods on the map, most overdue first (ties alphabetical), with their place."""
    rows = table[table["on_map"] & table["rated"]].sort_values(["rate", "neighborhood"],
                                                               ascending=[False, True])
    return rows.assign(place=range(1, len(rows) + 1)).reset_index(drop=True)


# --- label points (page-local geometry; no shapely in the image) -------------------------------
def _project(lon: float, lat: float) -> tuple[float, float]:
    """Local equirectangular plane, which matches Mercator's aspect at Boston's latitude."""
    return lon * math.cos(math.radians(42.31)), lat


def _rings(feature: dict) -> list[list[list[tuple[float, float]]]]:
    """[[outer ring, hole, ...], ...] per polygon, in projected coordinates."""
    geometry = feature["geometry"]
    polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    return [[[_project(*point[:2]) for point in ring] for ring in polygon] for polygon in polygons]


def _inside(x: float, y: float, polygon) -> bool:
    hit = False
    for ring in polygon:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                hit = not hit
    return hit


def _edge_distance(x: float, y: float, polygon) -> float:
    best = float("inf")
    for ring in polygon:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            dx, dy = x2 - x1, y2 - y1
            t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
            best = min(best, math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)))
    return best


def _area(ring) -> float:
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]))) / 2


def _depths(polygon, steps: int = 28) -> list[tuple[float, float, float]]:
    """(depth, x, y) for grid points inside the polygon, deepest first; depth is the distance to
    the nearest edge. The first one is a coarse pole of inaccessibility (centroids fall outside
    concave shapes)."""
    xs, ys = [p[0] for p in polygon[0]], [p[1] for p in polygon[0]]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    points = []
    for i in range(1, steps):
        for j in range(1, steps):
            x, y = x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * j / steps
            if _inside(x, y, polygon):
                points.append((_edge_distance(x, y, polygon), x, y))
    return sorted(points, reverse=True)


def _fits(x: float, y: float, half_w: float, half_h: float, polygons) -> bool:
    """Whether a label box centered at (x, y) lies inside the neighborhood (any of its parts)."""
    edge = [(x + half_w * a / 4, y + half_h * b) for a in range(-4, 5) for b in (-1, 0, 1)]
    return all(any(_inside(ex, ey, poly) for poly in polygons) for ex, ey in edge)


@st.cache_data(show_spinner=False)
def label_points(features: tuple) -> list[dict]:
    """Where each neighborhood's name fits inside its own outline, without touching another label.
    The deepest spot that holds the name wins; names of two or more words may wrap to two lines.
    Names that fit neither way (the small downtown neighborhoods) get no label and keep their
    tooltip."""
    shapes = {f["properties"]["name"]: _rings(f) for f in features}
    all_points = [p for polygons in shapes.values() for polygon in polygons for p in polygon[0]]
    xs, ys = [p[0] for p in all_points], [p[1] for p in all_points]
    px = min(LABEL_PLOT_WIDTH / (max(xs) - min(xs)), MAP_HEIGHT / (max(ys) - min(ys)))  # px per unit

    candidates = []
    for name, polygons in shapes.items():
        polygon = max(polygons, key=lambda p: _area(p[0]))
        words = name.split()
        layouts = [[name]]
        if len(words) > 1:
            cut = min(range(1, len(words)), key=lambda k: abs(len(" ".join(words[:k])) - len(name) / 2))
            layouts.append([" ".join(words[:cut]), " ".join(words[cut:])])
        spots = _depths(polygon)
        found = None
        for lines in layouts:
            half_w = (max(len(line) for line in lines) * LABEL_CHAR_PX / 2 - LABEL_OVERHANG_PX) / px
            half_h = (len(lines) * LABEL_LINE_PX / 2 - 1) / px
            found = next(((x, y, half_w, half_h, lines) for _, x, y in spots
                          if _fits(x, y, half_w, half_h, polygons)), None)
            if found:
                break
        if found:
            candidates.append((_area(polygon[0]), name, *found))

    placed, boxes = [], []
    for _, name, x, y, half_w, half_h, lines in sorted(candidates, reverse=True):   # big ones first
        box = (x - half_w, x + half_w, y - half_h, y + half_h)
        if any(box[0] < b[1] and b[0] < box[1] and box[2] < b[3] and b[2] < box[3] for b in boxes):
            continue
        boxes.append(box)
        lon = x / math.cos(math.radians(42.31))
        placed.append({"name": name, "lon": lon, "lat": y, "label": "\n".join(lines)})
    return sorted(placed, key=lambda p: p["name"])


# --- words -------------------------------------------------------------------------------------
def place(name: str) -> str:
    return f"the {name}" if name in WITH_THE else name


def who(service: str) -> str:
    """The subject of a sentence: 'Potholes', 'Streetlight outages', 'Cases', 'Needle Pickup cases'."""
    if service == ALL:
        return "Cases"
    return ui.SHORT_NAMES.get(service, f"{service} cases")


def map_title(rank: pd.DataFrame, service: str) -> str:
    if rank.empty:
        # mid-sentence: 'potholes', 'cases', but a service's own name keeps its capitals
        subject = who(service).lower() if service in ui.SHORT_NAMES or service == ALL else who(service)
        return f"No neighborhood has {MIN_ELIGIBLE} or more {subject} due yet"
    top, bottom = rank.iloc[0], rank.iloc[-1]
    if len(rank) == 1:
        return (f"{who(service)} go overdue {top['rate']:.0%} of the time in {place(top['neighborhood'])}, "
                f"the only neighborhood with {MIN_ELIGIBLE}+ cases due")
    return (f"{who(service)} go overdue most often in {place(top['neighborhood'])} ({top['rate']:.0%}) "
            f"and least in {place(bottom['neighborhood'])} ({bottom['rate']:.0%})")


def ranking_title(rank: pd.DataFrame, city_rate: float) -> str:
    above = int((rank["rate"] > city_rate).sum())
    return f"{above} of {len(rank)} rated neighborhoods are above the citywide {city_rate:.0%}"


# --- charts ------------------------------------------------------------------------------------
def _features(features: list[dict], table: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    """The outlines with each neighborhood's numbers attached, split into (rated, too thin)."""
    numbers = table.set_index("neighborhood").to_dict("index")
    rated, thin = [], []
    for feature in features:
        name = feature["properties"]["name"]
        row = numbers[name]
        properties = {
            "name": name,
            "due": int(row["eligible_cases"]),
            "overdue": int(row["overdue_cases"]),
            "open_past_target": int(row["open_past_target_now"]),
            "opened": int(row["cases_opened"]),
            "rate_label": (f"{row['rate']:.1%}" if row["rated"]
                           else f"Not rated: fewer than {MIN_ELIGIBLE} cases due"),
        }
        if row["rated"]:
            rated.append({**feature, "properties": {**properties, "overdue_rate": float(row["rate"])}})
        else:
            thin.append({**feature, "properties": {**properties,
                                                   "status": f"Fewer than {MIN_ELIGIBLE} cases due"}})
    return rated, thin


def _domain(rates: pd.Series) -> list[float]:
    """The shaded range, widened to whole tens so the legend reads cleanly."""
    lo, hi = math.floor(rates.min() * 10) / 10, math.ceil(rates.max() * 10) / 10
    return [lo, hi if hi > lo else lo + 0.1]


def map_chart(features: list[dict], table: pd.DataFrame, service: str, labels: list[dict]) -> alt.LayerChart:
    """Every neighborhood outlined; rated ones shaded light to dark by overdue rate in the
    service's hue, thin ones grey. Names sit on top with a white halo; a dark outline follows the
    pointer."""
    rated, thin = _features(features, table)
    name = alt.Tooltip("properties.name:N", title="Neighborhood")
    due = alt.Tooltip("properties.due:Q", title="Cases due", format=",.0f")
    overdue = alt.Tooltip("properties.overdue:Q", title="Overdue cases", format=",.0f")
    past = alt.Tooltip("properties.open_past_target:Q", title="Open past target now", format=",.0f")
    outline = dict(stroke=ui.SURFACE, strokeWidth=1.2, strokeJoin="round")
    layers = []

    if thin:
        layers.append(alt.Chart(alt.Data(values=thin)).mark_geoshape(**outline).encode(
            color=alt.Color("properties.status:N", title=None,
                            scale=alt.Scale(range=[THIN]),
                            legend=alt.Legend(orient="bottom", symbolType="square", symbolSize=140,
                                              symbolStrokeColor=ui.BORDER, symbolStrokeWidth=1,
                                              labelColor=ui.MUTED, labelFontSize=11)),
            tooltip=[name, alt.Tooltip("properties.rate_label:N", title="Overdue rate"), due, overdue,
                     past]))
    if rated:
        rates = pd.Series([f["properties"]["overdue_rate"] for f in rated])
        layers.append(alt.Chart(alt.Data(values=rated)).mark_geoshape(**outline).encode(
            color=alt.Color("properties.overdue_rate:Q",
                            scale=alt.Scale(domain=_domain(rates), range=RAMPS.get(service, GREY_RAMP),
                                            interpolate="lab", clamp=True),
                            legend=alt.Legend(title="Overdue rate", format=".0%", orient="bottom",
                                              direction="horizontal", gradientLength=170,
                                              gradientThickness=10, tickCount=4, titleColor=ui.INK,
                                              titleFontSize=11, titleFontWeight=500, labelColor=ui.MUTED,
                                              labelFontSize=11)),
            tooltip=[name, alt.Tooltip("properties.overdue_rate:Q", title="Overdue rate", format=".1%"),
                     due, overdue, past]))

    # Names: a white halo under neutral ink, so they read on light and dark shades alike.
    words = alt.Chart(alt.Data(values=labels)).encode(
        longitude="lon:Q", latitude="lat:Q", text="label:N",
        tooltip=alt.Tooltip("name:N", title="Neighborhood"))
    text = dict(fontSize=LABEL_FONT, fontWeight=500, lineBreak="\n", lineHeight=LABEL_LINE_PX,
                align="center", baseline="middle")
    halo = words.mark_text(stroke=ui.SURFACE, strokeWidth=3, strokeOpacity=0.85, strokeJoin="round",
                           color=ui.INK, **text)
    ink = words.mark_text(color=ui.INK, **text)

    # Hover: a transparent copy of every outline on top takes the pointer and draws a dark edge.
    hover = alt.selection_point(name="hover", on="pointerover", clear="pointerout", fields=["name"],
                                empty=False)
    everything = [*rated, *thin]
    hover_layer = alt.Chart(alt.Data(values=everything)).transform_calculate(
        name="datum.properties.name").mark_geoshape(fill="transparent", strokeJoin="round").encode(
        stroke=alt.when(hover).then(alt.value(ui.INK)).otherwise(alt.value("transparent")),
        strokeWidth=alt.when(hover).then(alt.value(2.2)).otherwise(alt.value(0)),
        tooltip=[name, alt.Tooltip("properties.rate_label:N", title="Overdue rate"), due, overdue, past],
    ).add_params(hover)

    return (alt.layer(*layers, halo, ink, hover_layer)
            .resolve_scale(color="independent")
            .project(type="mercator"))


def ranking_chart(rank: pd.DataFrame, service: str, city_rate: float) -> alt.LayerChart:
    """Rated neighborhoods, most overdue first, in the service's own color (grey for context
    views), the citywide rate as a dashed reference, and each rate in neutral ink in a right-aligned
    column at the plot's right edge, clear of the bars and the line. The x domain runs past 100% so
    even a 100% bar stops about 50px short of that column on a laptop-width card."""
    rows = rank.assign(place_label=[f"{p} of {len(rank)}" for p in rank["place"]])
    order = list(rows["neighborhood"])
    x = alt.X("rate:Q", axis=None, scale=alt.Scale(domain=[0, VALUE_COLUMN_DOMAIN], nice=False))
    base = alt.Chart(rows).encode(
        y=alt.Y("neighborhood:N", title=None, sort=order,
                axis=alt.Axis(domain=False, ticks=False, labelPadding=8, labelLimit=170,
                              labelColor=ui.INK, labelFontSize=12)),
        x=x,
        tooltip=[alt.Tooltip("neighborhood:N", title="Neighborhood"),
                 alt.Tooltip("place_label:N", title="Rank"),
                 ui.tip_rate("rate", "Overdue rate"),
                 ui.tip_count("eligible_cases", "Cases due"),
                 ui.tip_count("overdue_cases", "Overdue cases"),
                 ui.tip_count("open_past_target_now", "Open past target now")],
    )
    bars = base.mark_bar(color=ui.service_color(service), cornerRadiusEnd=4,
                         height=alt.RelativeBandSize(0.66))
    values = base.mark_text(color=ui.INK, align="right", fontSize=11).encode(
        x=alt.value("width"), text=alt.Text("rate:Q", format=".0%"))
    reference = alt.Chart(pd.DataFrame({"rate": [city_rate], "label": [f"Citywide {city_rate:.0%}"]})).encode(
        x=x, tooltip=ui.tip_rate("rate", "Citywide overdue rate"))
    rule = reference.mark_rule(color=ui.GOAL, strokeDash=[4, 4], strokeWidth=1.5)
    rule_label = reference.mark_text(color=ui.GOAL, align="left", baseline="top", dx=5, dy=6,
                                     fontSize=11, fontWeight=500).encode(y=alt.value("height"),
                                                                         text="label:N")
    return alt.layer(bars, rule, rule_label, values).properties(height=alt.Step(23))


# --- page --------------------------------------------------------------------------------------
ui.page_header(
    "Neighborhood Map",
    "Where in the city do pothole and streetlight outage cases go overdue?",
    scope=f"Cases opened since {data.MODEL_START}",
)

mart = data.neighborhoods()
features = data.boundaries()
names = [f["properties"]["name"] for f in features]

with st.container(horizontal=True, gap="medium", vertical_alignment="bottom"):
    choice = st.segmented_control(
        "Service", [*data.MODEL_SERVICES, OTHER], default=data.MODEL_SERVICES[0], required=True,
        key="map_service",
        help="The two services the model scores. Other services and all services pooled are "
             "there for context, drawn in grey.")
    service = choice or data.MODEL_SERVICES[0]
    if choice == OTHER:
        others = sorted(s for s in mart["service_name"].dropna().unique() if s not in data.MODEL_SERVICES)
        service = st.selectbox("Context view (grey)", [ALL, *others], key="map_other", width=340)
if service == ALL:
    st.caption("All services mixes very different kinds of cases, and the mix differs by neighborhood, "
               "so a neighborhood can look worse just because it files more slow request types. "
               "Pick one service for a fair comparison.")

rows = service_rows(mart, service)
city = citywide(rows)
table = by_neighborhood(rows, names)
rank = ranked(table)
period = f"311 target-date rule · cases opened since {data.MODEL_START}"

# 1. Headline numbers for the chosen service.
header = (ui.service_card(service, period) if service in data.MODEL_SERVICES
          else ui.card(service, period + " · shown for context", key="map-context"))
with header, ui.flow("kpis", min_width=200):    # four across on a laptop, two by two when narrow
    enough = city["due"] >= MIN_ELIGIBLE       # the same floor as a neighborhood
    ui.kpi("Overdue rate, citywide", data.pct(city["rate"]) if enough else "n/a",
           note=(f"{data.num(city['overdue'])} of {data.num(city['due'])} cases due" if enough
                 else f"only {data.num(city['due'])} cases due, too few to rate"),
           help="Overdue cases ÷ cases due, summed over this service's cases opened since "
                f"{data.MODEL_START} that have a neighborhood on record, including neighborhoods too "
                "thin to rate and cases filed under plain \"Boston\". A case is due once its target "
                "close date has passed; it is overdue if it closed after the target or is still open.")
    for label, row in (("Most overdue neighborhood", rank.iloc[0] if len(rank) else None),
                       ("Least overdue neighborhood", rank.iloc[-1] if len(rank) > 1 else None)):
        ui.kpi(label, "n/a" if row is None else data.pct(row["rate"]),
               note=None if row is None else row["neighborhood"],
               help=f"Among neighborhoods with {MIN_ELIGIBLE} or more cases due.")
    ui.kpi("Open past target now", data.num(city["open_past_target"]),
           note=f"of {data.num(city['open_now'])} open",
           help=f"Still open and already past the target close date, among cases opened since "
                f"{data.MODEL_START} only. The Overview's backlog counts all history, so it is larger.")

# 2. The map, with the ranking beside it.
labels = label_points(tuple(features))
with ui.flow("map", min_width=380, weights=[4, 1]):
    with ui.card(map_title(rank, service),
                 f"Overdue rate by neighborhood · {period}. Grey: fewer than {MIN_ELIGIBLE} cases due, "
                 "not rated.", key="map"):
        ui.chart(map_chart(features, table, service, labels), id="map", height=MAP_HEIGHT,
                 alt_text=f"Map of Boston neighborhoods shaded by overdue rate for {service}")
    if rank.empty:
        with ui.card("Neighborhoods, most overdue first", period, key="ranking"):
            st.info(f"No neighborhood has {MIN_ELIGIBLE} or more cases due for {service} yet, so "
                    "none is ranked.")
    else:
        with ui.card(ranking_title(rank, city["rate"]),
                     f"Overdue rate, most overdue first · neighborhoods with {MIN_ELIGIBLE}+ cases due. "
                     f"Dashed line: the citywide rate, every {'' if service == ALL else service + ' '}case pooled.",
                     key="ranking"):
            ui.chart(ranking_chart(rank, service, city["rate"]), id="ranking", height=None,
                     alt_text=f"Neighborhoods ranked by overdue rate for {service}")

# 3. How to read this.
ui.definitions([
    ("Overdue rate", "overdue cases ÷ cases due, from summed counts, never an average of rates. A "
     "case is due once its target close date (311 target-date rule) has passed, and overdue if it "
     "closed after that date or is still open."),
    ("Grey neighborhoods", f"fewer than {MIN_ELIGIBLE} cases due for this service, too few for a "
     "steady rate, so they are not shaded or ranked. Hover for their counts."),
    ("Citywide", "the service's cases that have a neighborhood on record, pooled, including thin "
     "neighborhoods and cases filed under plain \"Boston\", which has no outline. Cases with no "
     "neighborhood on record are left out, so totals here can be slightly lower than on the "
     "Service Performance page."),
    ("Neighborhood", "the one recorded on the 311 case. The team's Looker Studio map assigns "
     "neighborhoods by the case's location instead, so counts can differ slightly."),
    ("All services", "pools every service, but services differ in speed and in where they are "
     "filed, so the per-service views are the fair comparison."),
    ("Time scope", f"everything here, the open-past-target counts included, covers cases opened "
     f"since {data.MODEL_START}. The Overview's backlog covers all history."),
])

# 4. The numbers behind the map and the ranking. Rates go in as percentage points for display.
shown = table.sort_values(["rate", "eligible_cases", "neighborhood"], ascending=[False, False, True],
                          na_position="last")
status = shown.apply(lambda r: "Not on the map" if not r["on_map"]
                     else ("Shaded" if r["rated"] else f"Grey: under {MIN_ELIGIBLE} due"), axis=1)
place_of = dict(zip(rank["neighborhood"], rank["place"]))
ui.show_data([
    (f"{service} by neighborhood ({period})", pd.DataFrame({
        "Neighborhood": shown["neighborhood"],
        "Rank": shown["neighborhood"].map(place_of),
        "Overdue rate": shown["rate"] * 100,
        "Cases due": shown["eligible_cases"],
        "Overdue cases": shown["overdue_cases"],
        "Open past target now": shown["open_past_target_now"],
        "Open now": shown["open_now"],
        "Cases opened": shown["cases_opened"],
        "On the map": status,
    }), {"Rank": ui.COUNT_COLUMN, "Overdue rate": ui.share_column(), "Cases due": ui.COUNT_COLUMN,
         "Overdue cases": ui.COUNT_COLUMN, "Open past target now": ui.COUNT_COLUMN,
         "Open now": ui.COUNT_COLUMN, "Cases opened": ui.COUNT_COLUMN}),
])

ui.footnote(
    "This page shows outcomes only: how often cases already due went overdue. The model's scores "
    "for open cases are on the Early Warning page."
)
