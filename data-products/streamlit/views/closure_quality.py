# views/closure_quality.py
#
# Closure Quality, for 311 leadership and department heads: when a pothole or streetlight case is
# closed, was the problem actually fixed? Gemini reads each closure comment (genai_closure_quality
# DAG, include/genai_closure.py) and sorts it into one category; this page sets the documented
# repair rate next to the reported on-time rate.
#
# Rules kept apart:
#   - "Reported on time": closed by the 311 target date, over all closed cases.
#   - Category shares ("documented repair", "handed off", ...): over closed cases WITH a comment,
#     the only ones Gemini can read. Cases without a comment are counted, never guessed.
#   - "Documented repair" counts only comments that describe a fix: a lower bound. The upper bound
#     adds "completed, no detail".
# Rates come from summed counts, never an average of weekly rates.

import altair as alt
import pandas as pd
import streamlit as st

import data
import ui

MIN_LABELED = ui.MIN_ELIGIBLE   # weeks with fewer labeled closures stay off the trend lines
EXAMPLE_ROWS = 200              # comments shown in the drill-down table

# Category order, label and color. Green for a documented repair (the one "good" outcome); the
# handoff is the finding, so it gets the one warm accent; everything else is neutral grey.
CATEGORIES = [
    ("repaired", "Repaired", ui.GOOD),
    ("referred_to_other_party", "Handed off to another party", "#d97a2b"),
    ("no_issue_found", "No issue found", "#8a8983"),
    ("duplicate", "Duplicate", "#b3b1ab"),
    ("completed_no_detail", "Completed, no detail", "#cfcdc7"),
    ("other", "Other", "#e4e2dc"),
]
CATEGORY_LABEL = {key: label for key, label, _ in CATEGORIES}
CATEGORY_DEFINITIONS = [
    ("Repaired", "the comment says the crew physically fixed it (filled, patched, replaced, installed)."),
    ("Handed off to another party", "a utility or contractor was notified or issued a violation "
     "(BWSC, National Grid, Eversource), or the location is private: the city closed its case, but "
     "the fix is someone else's."),
    ("No issue found", "the crew could not find a problem or could not locate it."),
    ("Duplicate", "another case covers the same problem."),
    ("Completed, no detail", "says completed or resolved without saying what was done."),
    ("Other", "anything else, including work deferred (\"will fill when cars are moved\")."),
]
COUNT_COLS = [key for key, _, _ in CATEGORIES]


# --- data shaping ------------------------------------------------------------------------------
def totals(weekly: pd.DataFrame, service: str) -> dict:
    """One service's closures since the model start, from summed counts."""
    rows = weekly[weekly["service_name"] == service]
    s = rows[["closed_cases", "closed_on_time", "labeled_cases", "repaired_on_time", "no_comment",
              "not_labeled_yet"] + COUNT_COLS].sum(min_count=1)
    closed, labeled = s.get("closed_cases"), s.get("labeled_cases")

    def share(n, d):
        return n / d if pd.notna(n) and pd.notna(d) and d > 0 else float("nan")

    return {
        "closed": closed, "labeled": labeled,
        "reported_on_time": share(s.get("closed_on_time"), closed),
        "repaired": share(s.get("repaired"), labeled),
        "repaired_upper": share(s.get("repaired", 0) + s.get("completed_no_detail", 0), labeled),
        "repaired_on_time": share(s.get("repaired_on_time"), labeled),
        "handed_off": share(s.get("referred_to_other_party"), labeled),
        "comment_share": share(labeled, closed),
        **{f"n_{key}": s.get(key) for key in COUNT_COLS},
    }


def mix(weekly: pd.DataFrame) -> pd.DataFrame:
    """Long frame: per model service and category, the count and share of labeled closures."""
    rows = []
    for service in data.MODEL_SERVICES:
        sums = weekly.loc[weekly["service_name"] == service, COUNT_COLS].sum()
        labeled = sums.sum()
        for order, (key, label, _) in enumerate(CATEGORIES):
            rows.append({"service_name": service, "category": label, "order": order,
                         "cases": sums[key], "share": sums[key] / labeled if labeled else float("nan")})
    return pd.DataFrame(rows)


def trend(weekly: pd.DataFrame, service: str) -> pd.DataFrame:
    """Weekly reported on-time rate and documented repair rate for one service, long format, for
    weeks with enough labeled closures. The latest week is partial and left off."""
    rows = weekly[weekly["service_name"] == service].copy()
    if rows.empty:
        return pd.DataFrame(columns=["close_week_start", "measure", "rate", "base"])
    rows = rows[rows["close_week_start"] < rows["close_week_start"].max()]
    rows = rows[rows["labeled_cases"] >= MIN_LABELED]
    reported = rows.assign(measure="Reported on time", rate=rows["closed_on_time"] / rows["closed_cases"],
                           base=rows["closed_cases"])
    repaired = rows.assign(measure="Documented repair", rate=rows["repaired"] / rows["labeled_cases"],
                           base=rows["labeled_cases"])
    cols = ["close_week_start", "measure", "rate", "base"]
    return pd.concat([reported[cols], repaired[cols]]).sort_values("close_week_start").reset_index(drop=True)


def examples(cases: pd.DataFrame, service: str, category: str | None) -> pd.DataFrame:
    """The latest labeled closures for one service (optionally one category), newest first."""
    rows = cases[(cases["service_name"] == service)
                 & cases["closure_category"].isin(CATEGORY_LABEL)]
    if category:
        rows = rows[rows["closure_category"] == category]
    return rows.sort_values("close_date", ascending=False).head(EXAMPLE_ROWS)


def headline(stats: dict, service: str) -> str:
    """The card's takeaway title for one service."""
    name = ui.SHORT_NAMES.get(service, service)
    if pd.isna(stats["repaired"]):
        return f"{name}: no labeled closures yet"
    if pd.notna(stats["handed_off"]) and stats["handed_off"] >= stats["repaired"]:
        return (f"{name}: {data.pct(stats['handed_off'], 0)} of closures were handed off, "
                f"{data.pct(stats['repaired'], 0)} document a repair")
    return f"{name}: {data.pct(stats['repaired'], 0)} of closures document a repair"


# --- charts ------------------------------------------------------------------------------------
def mix_chart(frame: pd.DataFrame) -> alt.LayerChart:
    """One 100% stacked bar per service, categories in a fixed order and color."""
    frame = frame.assign(share_label=frame["share"].map(lambda v: data.pct(v, 0)),
                         count_label=frame["cases"].map(data.num))
    color = alt.Color("category:N", title=None, sort=[label for _, label, _ in CATEGORIES],
                      scale=alt.Scale(domain=[label for _, label, _ in CATEGORIES],
                                      range=[c for _, _, c in CATEGORIES]),
                      legend=alt.Legend(orient="top", columns=3))
    base = alt.Chart(frame).encode(
        y=alt.Y("service_name:N", title=None, sort=list(data.MODEL_SERVICES),
                axis=alt.Axis(domain=False, ticks=False, labelColor=ui.INK, labelFontSize=12)),
        x=alt.X("share:Q", stack="normalize", title=None,
                axis=alt.Axis(format=".0%", tickCount=5, domain=False, ticks=False)),
        order=alt.Order("order:Q"),
        tooltip=[ui.tip_service(), alt.Tooltip("category:N", title="Closed as"),
                 alt.Tooltip("share_label:N", title="Share of closures with a comment"),
                 alt.Tooltip("count_label:N", title="Cases")],
    )
    bars = base.mark_bar(height=alt.RelativeBandSize(0.6)).encode(color=color)
    dark = [label for key, label, _ in CATEGORIES if key in ("repaired", "referred_to_other_party")]
    labels = base.mark_text(align="center", fontSize=11, fontWeight=500).encode(
        x=alt.X("share:Q", stack="normalize", bandPosition=0.5),
        text=alt.condition("datum.share >= 0.08", "share_label:N", alt.value("")),
        color=alt.condition(alt.FieldOneOfPredicate("category", dark), alt.value("#ffffff"),
                            alt.value(ui.INK)),
    )
    return alt.layer(bars, labels).properties(height=alt.Step(56))


def trend_chart(frame: pd.DataFrame, service: str) -> alt.LayerChart:
    """Two lines on a 0-100% axis: reported on time (the service's color) and documented repair
    (green). The gap between them is the point."""
    colors = alt.Scale(domain=["Reported on time", "Documented repair"],
                       range=[ui.service_color(service), ui.GOOD])
    base = alt.Chart(frame).encode(
        x=ui.x_week("close_week_start"), y=ui.y_rate("rate"),
        color=alt.Color("measure:N", title=None, scale=colors, legend=alt.Legend(orient="top")))
    line = base.mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round")
    points = base.mark_point(size=30, filled=True, opacity=1).encode(tooltip=[
        alt.Tooltip("measure:N", title="Measure"), ui.tip_week("close_week_start"),
        ui.tip_rate("rate", "Rate"), ui.tip_count("base", "Closed cases in the rate"),
    ])
    return line + points


# --- page --------------------------------------------------------------------------------------
ui.page_header(
    "Closure Quality",
    "When a pothole or streetlight case is closed, was the problem actually fixed? Gemini reads "
    "each crew's closure comment and sorts it into one category.",
    scope="Pothole · Street Light Outage · labeled by Gemini",
)

weekly, cases = data.closure_weekly(), data.closure_cases()

if weekly.empty:
    st.info("No closure labels to show. They come from the genai_closure_quality pipeline in "
            "BigQuery" + (", which local mode doesn't read." if data.SOURCE == "local" else
                          "; it runs after each weekly 311 load."))
    st.stop()

stats = {service: totals(weekly, service) for service in data.MODEL_SERVICES}

# 1. One card per service: the reported rate next to what the comments document.
with ui.flow("closure-services"):
    for service in data.MODEL_SERVICES:
        s = stats[service]
        with ui.service_card(service, f"Closed since {data.MODEL_START} · "
                                      f"{data.num(s['closed'])} cases, "
                                      f"{data.pct(s['comment_share'], 0)} with a comment",
                             title=headline(s, service)):
            left, right = st.columns(2)
            with left:
                ui.kpi("Reported on time", data.pct(s["reported_on_time"]),
                       note="closed by the 311 target date",
                       help="Share of all closed cases closed by their target close date: what the "
                            "on-time metric counts as success.")
            with right:
                ui.kpi("Documented repair", data.pct(s["repaired"]),
                       note=f"up to {data.pct(s['repaired_upper'], 0)} incl. 'completed, no detail'",
                       help="Share of closed cases with a comment whose comment describes a physical "
                            "fix. A lower bound: a crew may fix it and write little.")
            left, right = st.columns(2)
            with left:
                ui.kpi("Repaired and on time", data.pct(s["repaired_on_time"]),
                       note="of closures with a comment",
                       help="Closed by the target date AND the comment documents a repair.")
            with right:
                ui.kpi("Handed off", data.pct(s["handed_off"]),
                       note="utility, contractor or private owner",
                       help="Closed because the fix was passed to someone else (for example BWSC or "
                            "National Grid), not done by the city crew.")

# 2. How closures break down, both services side by side.
with ui.flow("closure-mix", weights=[3, 2]):
    with ui.card("How closed cases were closed",
                 f"Share of closed cases with a comment, since {data.MODEL_START}, by Gemini's "
                 "category", key="mix"):
        ui.chart(mix_chart(mix(weekly)), id="mix", height=None,
                 alt_text="How pothole and streetlight closures were closed, by category")
    ui.definitions(CATEGORY_DEFINITIONS, title="What each category means",
                   about="Rates use only closures with a comment, the only ones Gemini can read; "
                         "the share with a comment is on each service card.")

# 3. Week by week, one service at a time.
picked = st.segmented_control("Service", list(data.MODEL_SERVICES), default=data.MODEL_SERVICES[0],
                              key="trend-service", label_visibility="collapsed") or data.MODEL_SERVICES[0]
lines = trend(weekly, picked)
with ui.card(f"{ui.SHORT_NAMES.get(picked, picked)}: reported on time vs documented repair, by week",
             f"By week closed; weeks with fewer than {MIN_LABELED} closures with a comment are left "
             "off, and so is the latest (partial) week", key="trend"):
    if lines.empty:
        st.info(f"No week has {MIN_LABELED} or more labeled closures yet.")
    else:
        ui.chart(trend_chart(lines, picked), id="trend", height=280,
                 alt_text=f"Weekly reported on-time rate and documented repair rate for {picked}")

# 4. The comments themselves, so a reader can check Gemini's reading.
with ui.card("Read the comments behind the numbers",
             "Each closure comment with Gemini's category and its one-sentence reason", key="examples"):
    left, right = st.columns(2)
    with left:
        ex_service = st.selectbox("Service", list(data.MODEL_SERVICES), key="ex-service")
    with right:
        ex_label = st.selectbox("Category", ["All"] + [label for _, label, _ in CATEGORIES],
                                key="ex-category")
    key = next((k for k, label, _ in CATEGORIES if label == ex_label), None)
    rows = examples(cases, ex_service, key)
    st.dataframe(pd.DataFrame({
        "Closed": rows["close_date"].dt.tz_convert(data.TZ).dt.tz_localize(None),
        "Closure comment": rows["closure_comments"],
        "Gemini category": rows["closure_category"].map(CATEGORY_LABEL),
        "Gemini's reason": rows["genai_reason"],
        "City closure reason": rows["city_closure_reason"],
        "On time": rows["closed_on_time"],
        "Neighborhood": rows["neighborhood"],
    }), hide_index=True, placeholder="n/a", width="stretch",
        column_config={"Closed": ui.DATE_COLUMN,
                       "Closure comment": st.column_config.TextColumn(width="large"),
                       "Gemini's reason": st.column_config.TextColumn(width="large")})
    st.caption(f"Latest {EXAMPLE_ROWS} closures at most, newest first.")

# 5. The numbers behind every card.
ui.show_data([
    ("Closures by service (since " + data.MODEL_START + ")", pd.DataFrame({
        "Service": list(data.MODEL_SERVICES),
        "Closed": [stats[s]["closed"] for s in data.MODEL_SERVICES],
        "With a comment": [stats[s]["labeled"] for s in data.MODEL_SERVICES],
        "Reported on time": [stats[s]["reported_on_time"] * 100 for s in data.MODEL_SERVICES],
        "Documented repair": [stats[s]["repaired"] * 100 for s in data.MODEL_SERVICES],
        "Repair, upper bound": [stats[s]["repaired_upper"] * 100 for s in data.MODEL_SERVICES],
        "Repaired and on time": [stats[s]["repaired_on_time"] * 100 for s in data.MODEL_SERVICES],
        "Handed off": [stats[s]["handed_off"] * 100 for s in data.MODEL_SERVICES],
    }), {"Closed": ui.COUNT_COLUMN, "With a comment": ui.COUNT_COLUMN,
         **{c: ui.PERCENT_COLUMN for c in ["Reported on time", "Documented repair",
                                            "Repair, upper bound", "Repaired and on time",
                                            "Handed off"]}}),
    ("Weekly, by week closed", weekly.rename(columns={"close_week_start": "week_start"}), {}),
])

model = cases["genai_model"].dropna()
ui.footnote(
    "About the labels: a Gemini model on Vertex AI"
    + (f" ({model.iloc[0]})" if len(model) else "")
    + " reads each distinct closure comment once, with fixed categories and a one-sentence reason "
    "(structured output), in the genai_closure_quality pipeline after each weekly 311 load. They "
    "describe what the record documents, not what happened on the street; read the reasons before "
    "acting on a single case."
)
