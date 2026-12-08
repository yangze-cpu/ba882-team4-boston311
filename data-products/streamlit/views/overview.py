# views/overview.py
#
# Overview, for 311 leadership: are potholes and streetlight outages (the two services the model
# scores) being closed on time, are they near the city's 80% CityScore goal, and how big is their
# overdue backlog next to every other service? This page is the reference implementation of ui.py.
#
# Two on-time rules, never mixed:
#   - 311 target-date rule (snapshot on_time_rate_last_28d, weekly on_time_rate): the model's label.
#     Shown in the service cards, with no goal comparison.
#   - CityScore rule (benchmark on_time_rate_cityscore): the only series drawn against the goal.

import altair as alt
import pandas as pd
import streamlit as st

import data
import ui

MIN_ELIGIBLE = ui.MIN_ELIGIBLE   # weeks with fewer eligible cases stay off the lines
TOP_N = 10                        # services on the backlog chart (model services are always added)


# --- data shaping ------------------------------------------------------------------------------
def service_row(snap: pd.DataFrame, service: str) -> pd.Series:
    """One service's snapshot row; an empty Series (everything n/a) when the service is missing."""
    row = snap[snap["service_name"] == service]
    return row.iloc[0] if len(row) else pd.Series(dtype="float64")


def weekly_trend(weekly: pd.DataFrame, service: str) -> pd.DataFrame:
    """A service's weekly 311-rule on-time rate, from summed counts, for full weeks with enough
    eligible cases to trust the rate. Oldest first. The mart's first and latest weeks are partial
    and left off, the same as on the Service Performance page."""
    partial = [weekly["week_start"].min(), weekly["week_start"].max()]
    rows = weekly[(weekly["service_name"] == service) & (weekly["eligible_cases"] >= MIN_ELIGIBLE)
                  & ~weekly["week_start"].isin(partial)]
    rows = rows.groupby("week_start", as_index=False)[["eligible_cases", "overdue_cases"]].sum()
    rows["on_time_rate"] = 1 - rows["overdue_cases"] / rows["eligible_cases"]
    return rows.dropna(subset=["on_time_rate"]).sort_values("week_start").reset_index(drop=True)


def line_data(bench: pd.DataFrame) -> pd.DataFrame:
    """Benchmark weeks with enough eligible cases to trust the rate (the newest weeks rarely do).
    A week dropped from the middle of a service's run stays as an empty row, so the line breaks."""
    cols = ["service_name", "week_start", "on_time_rate_cityscore", "eligible_cases"]
    keep = bench.loc[bench["eligible_cases"] >= MIN_ELIGIBLE, cols]
    spans = keep.groupby("service_name")["week_start"].agg(["min", "max"])
    calendar = pd.DataFrame(
        [(service, week) for service, span in spans.iterrows()
         for week in pd.date_range(span["min"], span["max"], freq="7D")],
        columns=["service_name", "week_start"])
    return calendar.merge(keep, on=["service_name", "week_start"], how="left") if len(keep) else keep


def backlog_data(snap: pd.DataFrame) -> pd.DataFrame:
    """The services with the most open cases past target, largest first, plus any model service
    outside that top N. `rank` is the service's place among every service with a backlog."""
    cols = ["service_name", "open_past_target_now", "open_now", "share_of_open_past_target"]
    known = snap.loc[snap["open_past_target_now"].notna(), cols].copy()
    known["rank"] = known["open_past_target_now"].rank(ascending=False, method="min")
    known["is_model_service"] = known["service_name"].isin(data.MODEL_SERVICES)
    top = known[known["open_past_target_now"] > 0].nlargest(TOP_N, "open_past_target_now")
    extra = known[known["is_model_service"] & ~known["service_name"].isin(top["service_name"])
                  & (known["open_past_target_now"] > 0)]
    out = pd.concat([top, extra]).sort_values(["open_past_target_now", "service_name"],
                                              ascending=[False, True])
    return out.reset_index(drop=True)


# --- takeaway titles ---------------------------------------------------------------------------
def _ordinal(rank: float) -> str:
    """1 -> '1st', 2 -> '2nd', 11 -> '11th'."""
    n = int(rank)
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def goal_title(rates: pd.DataFrame, goal: float) -> str:
    """How often each service reached the goal, in the weeks drawn."""
    drawn = rates.dropna(subset=["on_time_rate_cityscore"])
    services = [s for s in data.MODEL_SERVICES if s in set(drawn["service_name"])]
    met = {s: int((drawn.loc[drawn["service_name"] == s, "on_time_rate_cityscore"] >= goal).sum())
           for s in services}
    weeks = {s: int((drawn["service_name"] == s).sum()) for s in services}
    if not services:
        return f"No week has enough cases to compare with the {goal:.0%} goal yet"
    if not any(met.values()):
        if len(services) > 1:
            return f"Neither service reached the {goal:.0%} goal in any week shown"
        only = ui.SHORT_NAMES.get(services[0], services[0])
        return f"{only} did not reach the {goal:.0%} goal in any week shown"
    parts = [f"{ui.SHORT_NAMES.get(s, s)} {met[s]} of {weeks[s]}" for s in services]
    return f"Weeks at or above the {goal:.0%} goal: " + ", ".join(parts)


def backlog_title(top: pd.DataFrame, snap: pd.DataFrame) -> str:
    """Where the model services rank by overdue backlog, e.g. 'Streetlight outages have the
    2nd-largest overdue backlog of 77 services; potholes the 4th'."""
    with_backlog = int((snap["open_past_target_now"] > 0).sum())
    ranked = top[top["is_model_service"]].sort_values("rank")
    if ranked.empty:
        return "Neither model service has open cases past target"
    names = [ui.SHORT_NAMES.get(s, s) for s in ranked["service_name"]]
    places = [_ordinal(r) for r in ranked["rank"]]
    title = f"{names[0]} have the {places[0]}-largest overdue backlog of {with_backlog} services"
    if len(names) > 1:
        title += f"; {names[1].lower()} the {places[1]}"
    return title


# --- charts ------------------------------------------------------------------------------------
def line_chart(rates: pd.DataFrame, goal: float) -> alt.LayerChart:
    """One 2px line per service on a 0-100% axis, with the goal as a dashed, labeled rule."""
    services = [s for s in data.SERVICE_COLORS if s in set(rates["service_name"])]
    base = alt.Chart(rates).encode(
        x=ui.x_week(), y=ui.y_rate("on_time_rate_cityscore"),
        color=ui.color_by_service(services))
    # The markers carry the week's numbers; a line's own tooltip can only name its service.
    line = base.mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round").encode(
        tooltip=ui.tip_service())
    points = base.mark_point(size=30, filled=True, opacity=1).encode(tooltip=[
        ui.tip_service(), ui.tip_week(),
        ui.tip_rate("on_time_rate_cityscore", "On time (CityScore rule)"),
        ui.tip_count("eligible_cases", "Eligible cases"),
    ])
    return line + points + ui.goal_rule(goal)


def backlog_chart(top: pd.DataFrame) -> alt.LayerChart:
    """Horizontal bars, largest first: model services in their colors, every other service grey.
    The count sits beside each bar in neutral ink, in place of an x-axis."""
    top = top.assign(open_all=top["open_now"].map(data.num),
                     share=top["share_of_open_past_target"].map(data.pct),
                     rank_label=top["rank"].map(lambda r: f"{_ordinal(r)} largest"))
    order = list(top["service_name"])
    model = [s for s in order if s in data.SERVICE_COLORS]
    weight = alt.ExprRef(expr=" || ".join(f"datum.value === {s!r}" for s in model) + " ? 600 : 400") \
        if model else 400
    base = alt.Chart(top).encode(
        y=alt.Y("service_name:N", title=None, sort=order,
                axis=alt.Axis(domain=False, ticks=False, labelPadding=8, labelLimit=190,
                              labelColor=ui.INK, labelFontSize=12, labelFontWeight=weight)),
        x=alt.X("open_past_target_now:Q", axis=None,
                scale=alt.Scale(domain=[0, float(top["open_past_target_now"].max()) * 1.14], nice=False)),
        tooltip=[ui.tip_service(), alt.Tooltip("rank_label:N", title="Rank"),
                 ui.tip_count("open_past_target_now", "Open past target"),
                 alt.Tooltip("open_all:N", title="Open now"),
                 alt.Tooltip("share:N", title="Share of open cases past target")],
    )
    bars = base.mark_bar(cornerRadiusEnd=4, height=alt.RelativeBandSize(0.68)).encode(
        color=ui.color_by_service(order).legend(None))
    counts = base.mark_text(color=ui.INK, align="left", dx=6, fontSize=11).encode(
        text=alt.Text("open_past_target_now:Q", format=",.0f"))
    return alt.layer(bars, counts).properties(height=alt.Step(26))


# --- page --------------------------------------------------------------------------------------
ui.page_header(
    "Overview",
    "Are potholes and streetlight outages being closed on time, and how big is their overdue "
    "backlog right now?",
    scope="Pothole · Street Light Outage",
)

snap, weekly, bench = data.snapshot(), data.weekly(), data.benchmark()
goals = bench["city_goal"].dropna()
goal = float(goals.iloc[0]) if len(goals) else data.CITY_GOAL
as_of = data.as_of_label() or "the last load"

# 1. One card per model service: 311 target-date rule only, no goal here.
trends = {}
with ui.flow("services"):
    for service in data.MODEL_SERVICES:
        row = service_row(snap, service)
        trend = weekly_trend(weekly, service)
        trends[service] = trend
        rate, eligible = row.get("on_time_rate_last_28d"), row.get("eligible_last_28d")
        open_now, share = row.get("open_now"), row.get("share_of_open_past_target")
        closed = row.get("closed_last_7d")
        with ui.service_card(service, "311 target-date rule · scored daily by the model"):
            ui.kpi(
                "On time, last 28 days", data.pct(rate),
                note=data.due_note(eligible),
                trend=data.pct_points(trend["on_time_rate"]) if len(trend) > 1 else None,
                help=(f"Share closed by their target close date, of the cases opened in the 28 days "
                      f"before the data was loaded whose target has passed. The line is the same "
                      f"rate in percent, by week opened, since {data.MODEL_START} (full weeks with "
                      f"{MIN_ELIGIBLE}+ cases due)."),
            )
            left, right = st.columns(2)
            with left:
                ui.kpi(
                    "Open past target", data.num(row.get("open_past_target_now")),
                    note=f"{data.pct(share, 0)} of {data.num(open_now)} open" if pd.notna(share) else None,
                    help="Open now and already past the target close date. All history, not just "
                         f"cases opened since {data.MODEL_START}.",
                )
            with right:
                ui.kpi(
                    "Opened, last 7 days", data.num(row.get("opened_last_7d")),
                    note=f"{data.num(closed)} closed" if pd.notna(closed) else None,
                    help="New cases in the 7 days before the data was loaded, and cases closed in "
                         "the same 7 days.",
                )

# 2. The goal chart: the only place the 80% goal appears, against the CityScore-rule rate.
rates = line_data(bench)
if rates.empty:
    with ui.card("Weekly on-time rate vs the city goal", ui.RULE_CITYSCORE):
        st.info(f"No week has {MIN_ELIGIBLE} or more eligible cases yet.")
else:
    with ui.card(goal_title(rates, goal),
                 f"{ui.RULE_CITYSCORE}. Weekly by week opened, since {data.MODEL_START}; weeks "
                 f"with fewer than {MIN_ELIGIBLE} eligible cases are left off. This is the more "
                 f"lenient of the two rules (a case has until the end of the business day), so "
                 f"these rates run higher than the target-date rates in the cards above, mainly "
                 f"for potholes.", key="goal"):
        ui.chart(line_chart(rates, goal), id="goal", height=300,
                 alt_text="Weekly CityScore on-time rate for potholes and streetlight outages "
                          f"against the {goal:.0%} goal")

# 3. Backlog in context, next to the definitions.
top = backlog_data(snap)
with ui.flow("context", weights=[3, 2]):
    if top.empty:
        with ui.card("Overdue backlog by service", "Open cases past their target close date"):
            st.info("No open cases are past their target.")
    else:
        with ui.card(backlog_title(top, snap),
                     f"Open cases past their target close date, all history, as of {as_of}. "
                     f"Top {TOP_N} services; model services in color, the rest grey.",
                     key="backlog"):
            ui.chart(backlog_chart(top), id="backlog", height=None,
                     alt_text="Services with the most open cases past target")
    ui.definitions(
        [
            ("On time (311 rule)", "closed by the target close date set when the case opens. "
             "The model predicts this; the service cards show it."),
            ("On time (CityScore rule)", "closed within 1 business day (potholes) or 10 "
             f"(streetlights). The {goal:.0%} goal belongs to this rule, so it appears only on the "
             "weekly goal chart."),
            ("Overdue", "past the target close date and still open, or closed after it."),
            ("Rates", "summed counts (on-time cases ÷ cases due), never an average of rates."),
            ("Time scopes", "backlog counts cover all history; weekly lines and sparklines cover "
             f"cases opened since {data.MODEL_START}."),
        ],
    )

# 4. The numbers behind every card. Rates go in as percentage points for display.
model_rows = [service_row(snap, s) for s in data.MODEL_SERVICES]
ui.show_data([
    ("Model services, snapshot (311 target-date rule)", pd.DataFrame({
        "Service": list(data.MODEL_SERVICES),
        "On time, last 28 days": pd.Series([r.get("on_time_rate_last_28d") for r in model_rows],
                                           dtype="float64") * 100,
        "Cases due, last 28 days": [r.get("eligible_last_28d") for r in model_rows],
        "Weekly on-time rate": [data.pct_points(trends[s]["on_time_rate"])
                                for s in data.MODEL_SERVICES],
        "Open past target": [r.get("open_past_target_now") for r in model_rows],
        "Open now": [r.get("open_now") for r in model_rows],
        "Opened, last 7 days": [r.get("opened_last_7d") for r in model_rows],
        "Closed, last 7 days": [r.get("closed_last_7d") for r in model_rows],
    }), {"On time, last 28 days": ui.share_column(), "Weekly on-time rate": ui.trend_column(),
         "Cases due, last 28 days": ui.COUNT_COLUMN, "Open past target": ui.COUNT_COLUMN,
         "Open now": ui.COUNT_COLUMN, "Opened, last 7 days": ui.COUNT_COLUMN,
         "Closed, last 7 days": ui.COUNT_COLUMN}),
    ("Weekly on-time rate, CityScore rule", pd.DataFrame({
        "Service": rates["service_name"], "Week of": rates["week_start"],
        "On-time rate": rates["on_time_rate_cityscore"] * 100,
        "Eligible cases": rates["eligible_cases"],
    }), {"Week of": ui.DATE_COLUMN, "On-time rate": ui.PERCENT_COLUMN,
         "Eligible cases": ui.COUNT_COLUMN}),
    ("Open cases past target, by service (all history)", pd.DataFrame({
        "Service": top["service_name"], "Open past target": top["open_past_target_now"],
        "Open now": top["open_now"], "Share of open cases": top["share_of_open_past_target"] * 100,
    }), {"Open past target": ui.COUNT_COLUMN, "Open now": ui.COUNT_COLUMN,
         "Share of open cases": ui.share_column()}),
])

ui.footnote(
    "About the model: a logistic regression in BigQuery ML scores each new Pothole and Street Light "
    "Outage case daily for its chance of going overdue, using what is known when the case opens. "
    "This page monitors the outcome the model predicts; the scores themselves are on the Early "
    "Warning page."
)
