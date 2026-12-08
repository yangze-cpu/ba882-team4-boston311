# views/service_performance.py
#
# Service Performance, for department heads: for one model service (Pothole or Street Light
# Outage), how are volume, on-time rate (311 target-date rule) and time to close moving week by
# week, and how does it compare with other services?
#
# - The service card and the all-services table read the snapshot mart (all history).
# - The three weekly charts read the weekly mart (cases opened since May 1, 2026).
# - Only the 311 target-date rule appears here, so there is no goal line and no "pts vs goal"
#   delta: the 80% goal belongs to the CityScore rule, which the Overview charts.

import altair as alt
import pandas as pd
import streamlit as st

import data
import ui

MIN_ELIGIBLE = ui.MIN_ELIGIBLE      # a week needs this many cases due before its rate is drawn
HALF_BAR = pd.Timedelta(days=3)     # a bar covers 6 of its week's 7 days; the 7th is the gap
EDGE = pd.Timedelta(days=4)         # room on the x-axis for the first and last bars
RECENT = 4                          # takeaways compare the latest RECENT full weeks with the RECENT before
COUNTS = ["cases_opened", "cases_closed", "eligible_cases", "overdue_cases"]


# --- data shaping ------------------------------------------------------------------------------
def name(service: str) -> str:
    """'Potholes', 'Streetlight outages', or the service's own name."""
    return ui.SHORT_NAMES.get(service, service)


def service_row(snap: pd.DataFrame, service: str) -> pd.Series:
    """One service's snapshot row; an empty Series (everything n/a) when the service is missing."""
    row = snap[snap["service_name"] == service]
    return row.iloc[0] if len(row) else pd.Series(dtype="float64")


def calendar(weekly: pd.DataFrame) -> pd.DatetimeIndex:
    """Every week in the weekly mart, so all services and all three charts share one x-axis."""
    if weekly.empty:
        return pd.DatetimeIndex([])
    return pd.date_range(weekly["week_start"].min(), weekly["week_start"].max(), freq="7D")


def weeks_for(weekly: pd.DataFrame, services: list[str]) -> pd.DataFrame:
    """The services on the mart's full weekly calendar, oldest first. Counts are summed; the
    on-time rate is 1 - overdue / cases due from those sums, and only for weeks with at least
    MIN_ELIGIBLE cases due. A week with no row stays as an empty row, so lines break there.
    `partial` flags the mart's first and latest weeks, which don't cover seven days of cases."""
    weeks = calendar(weekly)
    frames = []
    for service in services:
        rows = weekly[weekly["service_name"] == service]
        summed = rows.groupby("week_start")[COUNTS].sum(min_count=1)
        median = rows.groupby("week_start")["median_days_to_close"].median()
        one = summed.join(median).reindex(weeks).rename_axis("week_start").reset_index()
        frames.append(one.assign(service_name=service))
    cols = ["service_name", "week_start", *COUNTS, "median_days_to_close"]
    out = pd.concat(frames, ignore_index=True)[cols] if frames else pd.DataFrame(columns=cols)
    trusted = out["eligible_cases"] >= MIN_ELIGIBLE
    out["on_time_rate"] = (1 - out["overdue_cases"] / out["eligible_cases"]).where(trusted)
    out["partial"] = out["week_start"].isin([weeks.min(), weeks.max()]) if len(weeks) else False
    out["week_note"] = out["partial"].map({True: "Partial week", False: "Full week"})
    out["bar_from"] = out["week_start"] - HALF_BAR
    out["bar_to"] = out["week_start"] + HALF_BAR
    return out


def full_weeks(weeks: pd.DataFrame, service: str) -> pd.DataFrame:
    """One service's full weeks (not the partial first and latest), oldest first."""
    return weeks[(weeks["service_name"] == service) & ~weeks["partial"]].sort_values("week_start")


def summed_rate(rows: pd.DataFrame) -> float:
    """On-time rate from summed counts over trusted weeks; NaN when there are none."""
    rows = rows[rows["eligible_cases"] >= MIN_ELIGIBLE]
    due = rows["eligible_cases"].sum()
    return float("nan") if due == 0 else 1 - rows["overdue_cases"].sum() / due


# --- takeaway titles ---------------------------------------------------------------------------
def _direction(now: float, before: float, fmt: str) -> str:
    """The trend word, judged on the two numbers as printed, so it never contradicts them."""
    if format(now, fmt) == format(before, fmt):
        return "about level with"
    return "up from" if now > before else "down from"


def _span(rows: pd.DataFrame) -> str:
    """' (Nov 2 to Nov 29)', the dates a title's weeks cover (weeks run Monday to Sunday). The
    snapshot tile above the chart covers a different window, so both carry their dates. When a
    thin week was skipped the weeks aren't back to back, and only the end date is given."""
    first, last = rows["week_start"].min(), rows["week_start"].max()
    end = last + pd.Timedelta(days=6)
    if (last - first).days != 7 * (len(rows) - 1):
        return f" (to {end:%b} {end.day})"
    return f" ({first:%b} {first.day} to {end:%b} {end.day})"


def rate_title(weeks: pd.DataFrame, service: str) -> str:
    """'Potholes: 31% on time in the latest 4 full weeks (Nov 2 to Nov 29), down from 33% in the
    4 before'."""
    trusted = full_weeks(weeks, service).dropna(subset=["on_time_rate"])
    if trusted.empty:
        return f"{name(service)}: no week has {MIN_ELIGIBLE} or more cases due yet"
    recent, before = trusted.tail(RECENT), trusted.iloc[:-RECENT].tail(RECENT)
    now = summed_rate(recent)
    title = (f"{name(service)}: {now:.0%} on time in the latest {len(recent)} full weeks"
             f"{_span(recent)}")
    if len(before):
        then = summed_rate(before)
        title += f", {_direction(now, then, ".0%")} {then:.0%} in the {len(before)} before"
    return title


def volume_title(weeks: pd.DataFrame, service: str) -> str:
    """'Potholes: 80 opened a week in the latest 4 full weeks (Nov 2 to Nov 29), down from 107
    in the 4 before'."""
    rows = full_weeks(weeks, service)
    rows = rows.assign(cases_opened=rows["cases_opened"].fillna(0))
    if rows["cases_opened"].sum() == 0:
        return f"{name(service)}: no cases opened in a full week since {data.MODEL_START}"
    recent, before = rows.tail(RECENT), rows.iloc[:-RECENT].tail(RECENT)
    now = recent["cases_opened"].mean()
    title = (f"{name(service)}: {now:,.0f} opened a week in the latest {len(recent)} full weeks"
             f"{_span(recent)}")
    if len(before):
        then = before["cases_opened"].mean()
        title += f", {_direction(now, then, ",.0f")} {then:,.0f} in the {len(before)} before"
    return title


def median_title(weeks: pd.DataFrame, service: str) -> str:
    """'Potholes: a typical week's median time to close is 1.9 days (0.9 to 3.2)': the middle of
    the full weeks' medians, so one slow week doesn't set the headline."""
    medians = full_weeks(weeks, service)["median_days_to_close"].dropna()
    if medians.empty:
        return f"{name(service)}: no closed cases in a full week yet"
    typical, lo, hi = medians.median(), medians.min(), medians.max()
    title = f"{name(service)}: a typical week's median time to close is {typical:,.1f} days"
    if len(medians) > 1 and round(lo, 1) != round(hi, 1):
        title += f" ({lo:,.1f} to {hi:,.1f})"
    return title


# --- charts ------------------------------------------------------------------------------------
def x_axis(weeks: pd.DataFrame, field: str = "week_start") -> alt.X:
    """ui.x_week with one fixed span on all three charts (domainMin/domainMax, because an explicit
    domain conflicts with the bars' x2 in Vega-Lite)."""
    first, last = (alt.DateTime(year=d.year, month=d.month, date=d.day)
                   for d in (weeks["week_start"].min() - EDGE, weeks["week_start"].max() + EDGE))
    return ui.x_week(field).scale(domainMin=first, domainMax=last, padding=0)


def _lines(rows: pd.DataFrame, weeks: pd.DataFrame, y: alt.Y, services: list[str],
           tooltip: list) -> alt.LayerChart:
    """2px lines with small markers, one per service; a missing week breaks its line. Hovering
    near a week enlarges its marker; the markers carry the tooltip."""
    base = alt.Chart(rows).encode(x=x_axis(weeks), y=y, color=ui.color_by_service(services))
    hover = alt.selection_point(name="hover", on="pointerover", clear="pointerout", nearest=True,
                                fields=["week_start", "service_name"], empty=False)
    line = base.mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round").encode(
        tooltip=ui.tip_service())
    points = base.mark_point(filled=True, opacity=1).encode(
        size=alt.condition(hover, alt.value(90), alt.value(30)),
        tooltip=[ui.tip_service(), ui.tip_week(), *tooltip])
    return line + points.add_params(hover)


def rate_chart(weeks: pd.DataFrame, services: list[str]) -> alt.LayerChart:
    """The weekly 311-rule on-time rate on a 0-100% axis. No goal: that is the CityScore rule's."""
    return _lines(weeks, weeks, ui.y_rate("on_time_rate"), services, [
        ui.tip_rate("on_time_rate", "On time (311 rule)"),
        ui.tip_count("eligible_cases", "Cases due"),
        ui.tip_count("overdue_cases", "Overdue"),
    ])


def median_chart(weeks: pd.DataFrame, services: list[str]) -> alt.LayerChart:
    return _lines(weeks, weeks, ui.y_count("median_days_to_close", ",.1~f"), services, [
        alt.Tooltip("median_days_to_close:Q", title="Median days to close", format=",.1f"),
        ui.tip_count("cases_closed", "Cases closed so far"),
    ])


def volume_chart(weeks: pd.DataFrame, services: list[str]) -> alt.LayerChart:
    """Bars for the selected service, one per week and as wide as it, rounded at the top; the
    partial first and latest weeks are lighter. A compared service is a 2px line on the same
    axis. Unstacked on purpose: stacked, a rounded bar loses its x2 and is drawn zero wide."""
    focus, others = services[0], services[1:]
    color = ui.color_by_service(services)
    tooltip = [ui.tip_service(), ui.tip_week(), ui.tip_count("cases_opened", "Cases opened"),
               alt.Tooltip("week_note:N", title="Coverage")]
    bars = alt.Chart(weeks[weeks["service_name"] == focus]).mark_bar(
        orient="vertical", cornerRadiusEnd=4).encode(
        x=x_axis(weeks, "bar_from"), x2="bar_to:T",
        y=ui.y_count("cases_opened", tickMinStep=1).stack(None),
        color=color,
        opacity=alt.condition("datum.partial", alt.value(0.4), alt.value(1)),
        tooltip=tooltip,
    )
    if not others:
        return alt.layer(bars)
    rest = weeks[weeks["service_name"].isin(others)]
    return alt.layer(bars, _lines(rest, weeks, ui.y_count("cases_opened", tickMinStep=1),
                                  services, [ui.tip_count("cases_opened", "Cases opened"),
                                             alt.Tooltip("week_note:N", title="Coverage")]))


def sparse_note(weeks: pd.DataFrame, service: str | None, field: str, what: str) -> str:
    """' Short Term Rental has cases opened in only 1 week.' when a compared service has fewer
    than RECENT weeks to draw on a chart; '' otherwise."""
    if not service:
        return ""
    n = int(_drawn(weeks.loc[weeks["service_name"] == service, field], field).sum())
    if n == 0:
        return f" {service} has no {what}."
    return f" {service} has {what} in only {n} week{'s' if n > 1 else ''}." if n < RECENT else ""


def _drawn(values: pd.Series, field: str) -> pd.Series:
    """Which weeks put a mark on a chart. A 0% rate or a 0-day median is a real value; only a
    count of zero cases opened is nothing to draw."""
    return values.fillna(0).ne(0) if field == "cases_opened" else values.notna()


def has(weeks: pd.DataFrame, field: str) -> bool:
    """Whether a chart would draw anything."""
    return bool(_drawn(weeks[field], field).any())


# --- table -------------------------------------------------------------------------------------
def all_services(snap: pd.DataFrame) -> pd.DataFrame:
    """Every snapshot service: the model services pinned on top, then the rest by open cases past
    target, largest first. Rates in percentage points for the progress bars."""
    model = snap[snap["service_name"].isin(data.MODEL_SERVICES)].copy()
    model["_order"] = model["service_name"].map(data.MODEL_SERVICES.index)
    rest = snap[~snap["service_name"].isin(data.MODEL_SERVICES)].sort_values(
        ["open_past_target_now", "service_name"], ascending=[False, True], na_position="last")
    ranked = pd.concat([model.sort_values("_order"), rest])
    return pd.DataFrame({
        "Service": ranked["service_name"],
        "Model service": ranked["service_name"].isin(data.MODEL_SERVICES),
        "On time, last 28 days": ranked["on_time_rate_last_28d"] * 100,
        "Cases due, last 28 days": ranked["eligible_last_28d"],
        "Opened, last 28 days": ranked["opened_last_28d"],
        "Open past target": ranked["open_past_target_now"],
        "Share of open past target": ranked["share_of_open_past_target"] * 100,
    }).reset_index(drop=True)


def highlight_model_rows(table: pd.DataFrame):
    """Bold the model services' rows on a faint tint, so they're easy to find."""
    def style(row):
        on = row["Model service"]
        return ["font-weight: 600; background-color: #f2f6fc" if on else "" for _ in row]
    return table.style.apply(style, axis=1)


# --- page --------------------------------------------------------------------------------------
weekly, snap = data.weekly(), data.snapshot()
as_of = data.as_of_label() or "the last load"

focus = st.session_state.get("service") or data.MODEL_SERVICES[0]
compare = st.session_state.get("compare")
compare = None if compare == focus else compare
ui.page_header(
    "Service Performance",
    "For one service: how are volume, on-time rate and time to close moving week by week, and "
    "how does it compare with other services?",
    scope=focus + (f" vs {compare}" if compare else ""),
)

with st.container(horizontal=True, gap="medium", key="controls"):
    focus = st.segmented_control("Service", list(data.MODEL_SERVICES), default=data.MODEL_SERVICES[0],
                                 required=True, key="service") or data.MODEL_SERVICES[0]
    others = [s for s in data.MODEL_SERVICES if s != focus] + sorted(
        s for s in weekly["service_name"].unique() if s not in data.MODEL_SERVICES)
    if st.session_state.get("compare") == focus:          # it just became the selected service
        st.session_state["compare"] = None
    compare = st.selectbox("Compare another service", others, index=None, placeholder="None",
                           key="compare", width=340)

services = [focus] + ([compare] if compare else [])
weeks = weeks_for(weekly, services)
mine = weeks[weeks["service_name"] == focus]

# 1. The selected service's snapshot (all history), with weekly sparklines (since May 1).
row = service_row(snap, focus)
rate, due = row.get("on_time_rate_last_28d"), row.get("eligible_last_28d")
share, open_now = row.get("share_of_open_past_target"), row.get("open_now")
opened_7d = row.get("opened_last_7d")
rate_trend = data.pct_points(mine.loc[~mine["partial"], "on_time_rate"].dropna())
volume_trend = list(mine.loc[~mine["partial"], "cases_opened"].dropna())
with ui.service_card(focus, f"As of {as_of} · open past target covers all history · sparklines "
                            f"are full weeks since {data.MODEL_START}"):
    tiles = st.columns(3)
    with tiles[0]:
        ui.kpi("On time, last 28 days", data.pct(rate),
               note=data.due_note(due),
               trend=rate_trend if len(rate_trend) > 1 else None,
               help=("311 target-date rule: share closed by their target close date, of the cases "
                     "opened in the 28 days before the data was loaded whose target has passed. "
                     "The line is the same rate in percent, by full week opened since "
                     f"{data.MODEL_START} (weeks with {MIN_ELIGIBLE}+ cases due). The chart below "
                     "covers full calendar weeks, so its headline can differ from this number."))
    with tiles[1]:
        ui.kpi("Open past target", data.num(row.get("open_past_target_now")),
               note=f"{data.pct(share, 0)} of {data.num(open_now)} open" if pd.notna(share) else None,
               help="Open now and already past the target close date. All history, not just cases "
                    f"opened since {data.MODEL_START}.")
    with tiles[2]:
        ui.kpi("Opened, last 28 days", data.num(row.get("opened_last_28d")),
               note=f"{data.num(opened_7d)} in the last 7 days" if pd.notna(opened_7d) else None,
               trend=volume_trend if len(volume_trend) > 1 else None,
               help="New cases in the 28 days before the data was loaded. The line is cases opened "
                    f"per full week since {data.MODEL_START}.")

period = f"by week opened, since {data.MODEL_START}"
first = mine.loc[mine["cases_opened"].fillna(0) > 0, "week_start"].min()
starts_late = (f" This data has no {focus} cases before the week of {first:%b} {first.day}."
               if pd.notna(first) and first > weeks["week_start"].min() else "")
compared = f" Grey line: {compare}." if compare and compare not in data.MODEL_SERVICES else ""
weekly_ok = not weeks.empty

# 2. The outcome: on-time rate, 311 target-date rule. No goal line on this rule.
with ui.card(rate_title(weeks, focus) if weekly_ok else "Weekly on-time rate",
             f"{ui.RULE_311} · {period}. Weeks with fewer than {MIN_ELIGIBLE} cases due are left "
             f"off.{starts_late}{compared}"
             f"{sparse_note(weeks, compare, 'on_time_rate', f'week with {MIN_ELIGIBLE}+ cases due')}",
             key="on-time"):
    if weekly_ok and has(weeks, "on_time_rate"):
        ui.chart(rate_chart(weeks, services), id="on-time", height=280,
                 alt_text=f"Weekly on-time rate (311 rule) for {' and '.join(services)}")
    else:
        st.info(f"No week has {MIN_ELIGIBLE} or more cases due yet.")

# 3. Volume and time to close, side by side (they stack on a narrow window).
with ui.flow("weekly"):
    with ui.card(volume_title(weeks, focus) if weekly_ok else "Cases opened per week",
                 f"Cases opened {period}. The first and latest weeks are partial (lighter "
                 f"bars).{compared}{sparse_note(weeks, compare, 'cases_opened', 'cases opened')}",
                 key="volume"):
        if weekly_ok and has(weeks, "cases_opened"):
            ui.chart(volume_chart(weeks, services), id="volume", height=240,
                     alt_text=f"Cases opened per week for {' and '.join(services)}")
        else:
            st.info(f"No cases opened since {data.MODEL_START}.")
    with ui.card(median_title(weeks, focus) if weekly_ok else "Median days to close per week",
                 f"Closed cases only, {period}. Recent weeks will slow as their open cases "
                 f"close.{compared}"
                 f"{sparse_note(weeks, compare, 'median_days_to_close', 'closed cases')}",
                 key="median"):
        if weekly_ok and has(weeks, "median_days_to_close"):
            ui.chart(median_chart(weeks, services), id="median", height=240,
                     alt_text=f"Median days to close per week for {' and '.join(services)}")
        else:
            st.info("No closed cases yet.")

# 4. Every service in context, then the definitions.
table = all_services(snap)
with ui.card(f"All {len(table)} services, model services first",
             f"Snapshot as of {as_of}: 28-day windows and open cases (all history), "
             "311 target-date rule. The rest are sorted by open cases past target.",
             key="all-services"):
    st.dataframe(
        highlight_model_rows(table), hide_index=True, placeholder="n/a", width="stretch",
        height=420,
        column_order=["Service", "On time, last 28 days", "Opened, last 28 days",
                      "Open past target", "Share of open past target"],
        column_config={
            "Service": st.column_config.TextColumn(pinned=True, width="medium"),
            "On time, last 28 days": ui.share_column("On time, 28 days"),
            "Opened, last 28 days": st.column_config.NumberColumn("Opened, 28 days",
                                                                  format="localized"),
            "Open past target": ui.COUNT_COLUMN,
            "Share of open past target": ui.share_column("Share past target"),
        },
    )
ui.definitions([
    ("On time (311 rule)", "closed by the target close date set when the case opens. The "
     "model predicts this. The 80% city goal uses the CityScore rule instead, so it is on the "
     "Overview, not here."),
    ("Overdue", "past the target close date and still open, or closed after it."),
    ("Rates", "summed counts (on-time cases ÷ cases due), never an average of rates. A week "
     f"needs {MIN_ELIGIBLE} or more cases due before its rate is drawn."),
    ("Time scopes", "open-case counts cover all history; the 28-day figures cover cases opened "
     "in the last 28 days; the weekly charts and sparklines cover cases opened since "
     f"{data.MODEL_START}."),
    ("Partial weeks", "the first and latest weeks don't cover seven days of cases, so their "
     "volume dips; takeaways use full weeks only."),
    ("Median days to close", "closed cases only. Recent weeks look faster than they will end "
     "up, because their slowest cases are still open."),
])

# 5. The numbers behind every card. Rates go in as percentage points for display.
shown = weeks.assign(on_time_rate=weeks["on_time_rate"] * 100)
ui.show_data([
    (f"{focus}, snapshot (all history, 311 target-date rule)", pd.DataFrame({
        "Service": [focus],
        "On time, last 28 days": pd.Series([rate], dtype="float64") * 100,
        "Cases due, last 28 days": [due],
        "Open past target": [row.get("open_past_target_now")],
        "Open now": [open_now],
        "Opened, last 28 days": [row.get("opened_last_28d")],
        "Opened, last 7 days": [opened_7d],
        "Closed, last 7 days": [row.get("closed_last_7d")],
    }), {"On time, last 28 days": ui.share_column(), "Cases due, last 28 days": ui.COUNT_COLUMN,
         "Open past target": ui.COUNT_COLUMN, "Open now": ui.COUNT_COLUMN,
         "Opened, last 28 days": ui.COUNT_COLUMN, "Opened, last 7 days": ui.COUNT_COLUMN,
         "Closed, last 7 days": ui.COUNT_COLUMN}),
    (f"By week opened, since {data.MODEL_START}", pd.DataFrame({
        "Service": shown["service_name"], "Week of": shown["week_start"],
        "Coverage": shown["week_note"],
        "Cases opened": shown["cases_opened"], "Cases due": shown["eligible_cases"],
        "Overdue": shown["overdue_cases"], "On-time rate": shown["on_time_rate"],
        "Cases closed": shown["cases_closed"],
        "Median days to close": shown["median_days_to_close"],
    }), {"Week of": ui.DATE_COLUMN, "Cases opened": ui.COUNT_COLUMN, "Cases due": ui.COUNT_COLUMN,
         "Overdue": ui.COUNT_COLUMN, "On-time rate": ui.PERCENT_COLUMN,
         "Cases closed": ui.COUNT_COLUMN,
         "Median days to close": st.column_config.NumberColumn(format="%.1f")}),
])

ui.footnote(
    "About the model: it scores each new Pothole and Street Light Outage case daily for its chance "
    "of going overdue. This page monitors the outcome the model predicts; the scores themselves are "
    "on the Early Warning page."
)
