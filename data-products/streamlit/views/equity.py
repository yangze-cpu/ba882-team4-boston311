# views/equity.py
#
# Equity, for 311 leadership: are cases in poorer parts of Boston more often overdue? Reads
# mart_dashboard_tract_equity (one row per census tract, service and week, with the tract's ACS
# poverty rate and median household income). The same question as the Looker report's "ACS
# Demographic Analysis" page, plus service and week controls and the case counts.
#
# Rules this page keeps (docs/dashboard/INTEGRATION.md; the shaping is in acs.py):
#   - 311 target-date rule only; "on time" / "overdue", never "late".
#   - Rates come from summed counts, never an average of the overdue_rate column.
#   - Quartiles are cut over tracts (each once), over the whole mart, so they stay fixed while the
#     filters change; cases are then pooled within a quartile.
#   - A tract with no ACS estimate is "Unavailable": counted in the tables, left off the charts.
#   - Tract figures describe areas, not residents, and show association, not cause.

import altair as alt
import pandas as pd
import streamlit as st

import acs
import data
import ui


def names(services: list[str]) -> dict:
    """Plural subjects for sentences: 'Potholes', 'Sidewalk Repair cases'."""
    return {s: ui.SHORT_NAMES.get(s, f"{s} cases") for s in services}


def week_label(week) -> str:
    return f"{week:%b} {week.day}, {week:%Y}"


# --- charts ------------------------------------------------------------------------------------
def group_chart(groups: pd.DataFrame, services: list[str]) -> alt.LayerChart:
    """Overdue rate per quartile, one bar per service side by side, each with its 95% interval.
    Quartiles under acs.MIN_CASES cases due are drawn lighter."""
    rows = groups[(groups["group"] != acs.UNAVAILABLE) & (groups["eligible_cases"] > 0)]
    rows = rows.assign(axis_label=rows["group"] + "|" + rows["range"],
                       note=rows["small_sample"].map({True: f"Fewer than {acs.MIN_CASES} cases due",
                                                      False: ""}))
    order = list(dict.fromkeys(rows.sort_values("order")["axis_label"]))
    x = alt.X("axis_label:N", title=None, sort=order,
              axis=alt.Axis(labelAngle=0, labelExpr="split(datum.label, '|')", labelColor=ui.INK,
                            labelLimit=160))
    offset = alt.XOffset("service_name:N", sort=services)
    tooltip = [ui.tip_service(), alt.Tooltip("group:N", title="Tracts"),
               alt.Tooltip("range:N", title="Range"),
               ui.tip_rate("overdue_rate", "Overdue rate"),
               ui.tip_rate("ci_low", "95% interval, low"), ui.tip_rate("ci_high", "95% interval, high"),
               ui.tip_count("eligible_cases", "Cases due"), ui.tip_count("overdue_cases", "Overdue"),
               ui.tip_count("tracts", "Tracts with a case due"),
               alt.Tooltip("note:N", title="Note")]
    base = alt.Chart(rows).encode(x=x, xOffset=offset, tooltip=tooltip)
    bars = base.mark_bar(cornerRadiusEnd=4, width=alt.RelativeBandSize(0.8)).encode(
        y=ui.y_rate("overdue_rate"), color=ui.color_by_service(services),
        opacity=alt.condition("datum.small_sample", alt.value(0.4), alt.value(1)))
    interval = base.mark_rule(color=ui.INK, strokeWidth=1.5).encode(y="ci_low:Q", y2="ci_high:Q")
    return alt.layer(bars, interval)


# --- page --------------------------------------------------------------------------------------
ui.page_header(
    "Equity",
    "Are poorer areas served later? Overdue rates by the census tract's poverty rate and median "
    "household income.",
    scope=f"Cases matched to one census tract · opened since {data.MODEL_START}",
)

mart = data.tract_equity()
if mart.empty:
    st.info("No census tract data to show. It comes from mart_dashboard_tract_equity in BigQuery"
            + (", which local mode doesn't read." if data.SOURCE == "local" else "; it is empty now."))
    st.stop()

tracts = acs.tracts(mart)                     # quartiles over every tract, fixed under the filters
weeks = sorted(mart["week_start"].dropna().dt.date.unique())

with st.container(horizontal=True, gap="medium", vertical_alignment="bottom", key="controls"):
    picked = st.pills("Services", list(data.MODEL_SERVICES), selection_mode="multi",
                      default=list(data.MODEL_SERVICES), key="eq_services") or []
    others = sorted(s for s in mart["service_name"].dropna().unique() if s not in data.MODEL_SERVICES)
    compare = st.selectbox("Compare another service", others, index=None, placeholder="None",
                           key="eq_compare", width=300)
    start, end = st.select_slider("Weeks opened", options=weeks, value=(weeks[0], weeks[-1]),
                                  format_func=lambda w: f"{w:%b} {w.day}", key="eq_weeks", width=420)

services = [s for s in data.MODEL_SERVICES if s in picked] + ([compare] if compare else [])
if not services:
    st.info("Pick at least one service.")
    st.stop()

rows = mart[mart["service_name"].isin(services)
            & mart["week_start"].between(pd.Timestamp(start), pd.Timestamp(end))]
period = (f"311 target-date rule · cases opened in the weeks of {week_label(start)} to "
          f"{week_label(end)}")
total = acs.pooled(rows)
if not total["eligible_cases"] > 0:
    st.info("No cases due for this selection yet. Widen the weeks or add a service.")
    st.stop()

label = names(services)
poverty = acs.by_group(rows, tracts, "poverty", services)
income = acs.by_group(rows, tracts, "income", services)
gaps = {s: acs.gap(poverty, s) for s in services}

# 1. The answer, then the numbers it rests on.
st.markdown(f"**{acs.lead(gaps, label)}**")
with ui.card("Cases in this selection", period, key="eq-kpis"), ui.flow("eq-kpis", min_width=160):
    ui.kpi("Tracts included", data.num(total["tracts"]),
           note=f"of {data.num(len(tracts))} tracts in the data",
           help="Census tracts with at least one case due in this selection.")
    ui.kpi("Cases due", data.num(total["eligible_cases"]),
           note=f"of {data.num(total['cases_opened'])} opened",
           help="Cases whose target close date has passed; only these count toward a rate.")
    ui.kpi("Overdue rate", data.pct(total["overdue_rate"]),
           note=("selected services pooled" if len(services) > 1
                 else f"{data.num(total['overdue_cases'])} overdue"),
           help="Overdue cases ÷ cases due, summed over every tract in the selection.")
    for service in services:
        g = gaps[service]
        ui.kpi(f"Gap, {ui.SHORT_NAMES.get(service, service)}",
               "n/a" if pd.isna(g["points"]) else f"{g['points']:+.1f} pts",
               note=(f"fewer than {acs.MIN_CASES} due at one end" if pd.isna(g["points"])
                     else f"{data.pct(g['poor'])} vs {data.pct(g['rich'])}"),
               help="Overdue rate in the highest-poverty quarter of tracts minus the lowest-poverty "
                    "quarter (the two rates below), in percentage points. Positive: poorer tracts are "
                    "overdue more often.")


def left_off(groups: pd.DataFrame, what: str, extra: str = "") -> None:
    """Under a chart: what it leaves out. Kept out of the card subtitle so the two charts line up."""
    n = groups.loc[groups["group"] == acs.UNAVAILABLE, "eligible_cases"].sum()
    gone = (f"{data.num(n)} cases due in tracts with no {what} estimate are left off (Unavailable "
            "in Show data). " if n > 0 else "")
    if gone or extra:
        st.caption(f"{gone}{extra}".strip())


# 2. By poverty rate and by income, side by side (they stack on a narrow window).
with ui.flow("eq-groups"):
    with ui.card(acs.change_title(poverty, "poverty", label),
                 f"By the tract's poverty-rate quartile, lowest to highest · {period}. "
                 f"Lines: 95% intervals. Lighter bars: fewer than {acs.MIN_CASES} cases due.",
                 key="eq-poverty"):
        ui.chart(group_chart(poverty, services), id="poverty", height=280,
                 alt_text=f"Overdue rate by tract poverty-rate quartile for {' and '.join(services)}")
        left_off(poverty, "poverty")
    with ui.card(acs.change_title(income, "income", label),
                 f"By the tract's median household income quartile, highest to lowest · {period}. "
                 f"Lines: 95% intervals. Lighter bars: fewer than {acs.MIN_CASES} cases due.",
                 key="eq-income"):
        ui.chart(group_chart(income, services), id="income", height=280,
                 alt_text=f"Overdue rate by tract income quartile for {' and '.join(services)}")
        left_off(income, "income",
                 "Incomes above $250,000 are top-coded and sit in the highest group.")

# 3. How to read this.
ui.definitions([
    ("Overdue rate", "overdue cases ÷ cases due, from summed counts, never an average of rates. A "
     "case is due once its target close date (311 target-date rule) has passed, and overdue if it "
     "closed after that date or is still open."),
    ("Quartiles", f"the {data.num(tracts['poverty_q'].notna().sum())} tracts with a poverty "
     "estimate are split into four groups of nearly equal size by poverty rate (likewise for "
     "income), each tract counted once, over all weeks and services, so the groups don't move "
     "with the filters. The cases inside each group are then pooled."),
    ("95% interval", "the range the rate would likely fall in by chance alone, treating cases as "
     "independent. Cases in the same tract are not fully independent, so the true uncertainty is "
     "somewhat wider. Where intervals overlap, the difference may be noise; the sentence at the "
     "top only calls a quarter higher or lower when its interval is clear of the other's."),
    ("Unavailable", "the tract has no published ACS estimate. Those cases are counted in the "
     "tables, not guessed into a group."),
    ("Which cases", "only cases matched to exactly one neighborhood and one census tract, a "
     "documented subset of all cases; totals are a little lower than on the other pages."),
    ("Areas, not people", "tract figures describe the area a case was filed in, not the resident "
     "who filed it, and a pattern here is an association, not a cause."),
])


# 4. The numbers behind the charts. Rates go in as percentage points for display.
def table(groups: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "Service": groups["service_name"], "Group": groups["group"], "Range": groups["range"],
        "Tracts with a case due": groups["tracts"], "Cases opened": groups["cases_opened"],
        "Cases due": groups["eligible_cases"], "Overdue": groups["overdue_cases"],
        "Overdue rate": groups["overdue_rate"] * 100,
        "95% low": groups["ci_low"] * 100, "95% high": groups["ci_high"] * 100,
    })


per_tract = (rows.groupby(["service_name", "tract_geoid"])[acs.COUNTS].sum().reset_index()
             .merge(tracts, on="tract_geoid", how="left"))
per_tract["overdue_rate"] = (per_tract["overdue_cases"] / per_tract["eligible_cases"]).where(
    per_tract["eligible_cases"] > 0)
per_tract = per_tract.sort_values(["service_name", "tract_poverty_rate", "tract_geoid"],
                                  na_position="last")
config = {c: ui.COUNT_COLUMN for c in ["Tracts with a case due", "Cases opened", "Cases due",
                                        "Overdue"]}
config.update({c: ui.PERCENT_COLUMN for c in ["Overdue rate", "95% low", "95% high"]})
ui.show_data([
    (f"By poverty-rate quartile ({period})", table(poverty), config),
    (f"By median household income quartile ({period})", table(income), config),
    (f"By tract ({period}). Under {acs.MIN_CASES} cases due, a tract's rate is a small sample.",
     pd.DataFrame({
         "Service": per_tract["service_name"], "Tract": per_tract["tract_geoid"],
         "Poverty rate": per_tract["tract_poverty_rate"] * 100,
         "Poverty rate, 90% margin": per_tract["tract_poverty_rate_moe90_approx"] * 100,
         "Median household income": per_tract["tract_median_household_income"],
         "Income top-coded": per_tract["tract_income_censored"],
         "Cases due": per_tract["eligible_cases"], "Overdue": per_tract["overdue_cases"],
         "Overdue rate": per_tract["overdue_rate"] * 100,
         "Small sample": per_tract["eligible_cases"] < acs.MIN_CASES,
     }), {"Poverty rate": ui.PERCENT_COLUMN, "Poverty rate, 90% margin": ui.PERCENT_COLUMN,
          "Median household income": st.column_config.NumberColumn(format="dollar"),
          "Cases due": ui.COUNT_COLUMN, "Overdue": ui.COUNT_COLUMN,
          "Overdue rate": ui.PERCENT_COLUMN}),
])

ui.footnote(
    "About the estimates: poverty rate and median household income are the Census Bureau's American "
    "Community Survey figures for each tract, joined to the 311 cases by location. They describe "
    "areas, not individual residents, and this page shows association, not causation."
)
