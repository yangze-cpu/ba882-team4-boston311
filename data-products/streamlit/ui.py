"""The shared look: design tokens, the Altair chart theme, and the building blocks every page uses.

Pages read data through `data` and draw through `ui`:

    import data, ui
    ui.page_header("Overview", "Are potholes and streetlight outages closed on time?")
    with ui.card("Potholes: 33% closed on time", "311 target-date rule · last 28 days"):
        ui.chart(my_chart, id="pothole-rate")

Rules the helpers encode (README "Design" has the reasons):
- "on time" / "overdue" only; never "late".
- Pothole and Street Light Outage are the subject and keep their colors everywhere; every other
  service is OTHER (grey).
- The 80% goal belongs only to the CityScore-rule rate. `goal_rule` and `goal_delta` are for that
  series alone; the 311 target-date rate never gets a goal line or a "pts vs goal" delta.
- One y-axis per chart, 2px lines, bars with 4px rounded ends, labels in neutral ink, a tooltip on
  every mark, a legend only with two or more series.

All CSS lives in `CSS` below and targets data-testid attributes (plus the documented st-key-<key>
class Streamlit gives a keyed container); config.toml does the rest.
"""

from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

import data

# ---------------------------------------------------------------------------------------------
# Design tokens
# ---------------------------------------------------------------------------------------------
INK = "#1f1f1d"           # body text, value labels on charts
MUTED = "#6b6a64"         # secondary text, axis labels
GRID = "#ecebe7"          # recessive gridlines
BORDER = "#e2e1dc"        # card and widget borders (matches config.toml)
PAGE = "#f4f4f1"          # page background (config.toml)
SURFACE = "#ffffff"       # cards
OTHER = data.OTHER_COLOR  # any service that isn't a model service
GOAL = data.GOAL_COLOR    # the goal line: neutral, dashed, labeled
GOOD = "#16855b"          # status only (met / on track)
BAD = "#c8363f"           # status only (missed / overdue)

FONT_BODY = "IBM Plex Sans, -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif"
FONT_HEADING = "Space Grotesk, -apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif"

MODEL_SERVICES = data.MODEL_SERVICES
SHORT_NAMES = {"Pothole": "Potholes", "Street Light Outage": "Streetlight outages"}
MIN_ELIGIBLE = 20         # a week needs this many eligible cases before its rate is drawn
CHART_HEIGHT = 300

RULE_311 = "311 target-date rule: on time if closed by the case's target close date"
RULE_CITYSCORE = ("CityScore rule: on time if closed within 1 business day (potholes) "
                  "or 10 business days (streetlight outages)")


# ---------------------------------------------------------------------------------------------
# Chart theme (Altair). Registered on import; ui.chart() renders with it.
# ---------------------------------------------------------------------------------------------
@alt.theme.register("ba882", enable=True)
def _theme() -> alt.theme.ThemeConfig:
    return {
        "config": {
            "font": FONT_BODY,
            "background": "transparent",
            "padding": {"left": 2, "right": 6, "top": 6, "bottom": 2},
            "view": {"stroke": None},
            "axis": {
                "labelColor": MUTED, "labelFontSize": 11, "labelFont": FONT_BODY, "labelPadding": 6,
                "titleColor": MUTED, "titleFontSize": 11, "titleFontWeight": 500,
                "gridColor": GRID, "gridWidth": 1, "domainColor": BORDER, "tickColor": BORDER,
            },
            "axisX": {"grid": False, "ticks": False, "domain": True},
            "axisY": {"domain": False, "ticks": False},
            "legend": {
                "labelColor": INK, "labelFontSize": 12, "labelFont": FONT_BODY, "symbolType": "circle",
                "symbolSize": 90, "symbolStrokeWidth": 0, "columnPadding": 18, "padding": 0,
                "offset": 12,
            },
            "title": {"font": FONT_HEADING, "fontSize": 14, "fontWeight": 600, "color": INK,
                      "anchor": "start"},
            "line": {"strokeWidth": 2, "strokeCap": "round", "strokeJoin": "round"},
            "bar": {"cornerRadiusEnd": 4},
            "point": {"filled": True, "size": 30},
            "text": {"color": INK, "fontSize": 11, "font": FONT_BODY},
            "rule": {"color": GOAL},
            "range": {"category": [data.SERVICE_COLORS[s] for s in MODEL_SERVICES] + [OTHER]},
        }
    }


# ---------------------------------------------------------------------------------------------
# CSS: the few things config.toml can't do. One place. Selectors are data-testid attributes plus
# the documented st-key-<key> class of a keyed container (ui.card keys every card "card-...").
# ---------------------------------------------------------------------------------------------
def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


CSS = f"""
[data-testid="stMainBlockContainer"] {{ max-width: 1320px; padding-left: 2.75rem; padding-right: 2.75rem; }}

/* ui.flow(): a row of cards that wraps to one per line when each would be narrower than its
   minimum (Streamlit columns only stack on phones). */
[data-testid="stHorizontalBlock"][class*="st-key-flow-"] > * {{ flex: 1 1 var(--flow-basis, 380px); min-width: 0; }}

/* Cards (ui.card): white on the soft page, hairline border from config, a whisper of shadow. */
[data-testid="stVerticalBlock"][class*="st-key-card-"] {{
  background: {SURFACE};
  box-shadow: 0 1px 2px rgba(31, 31, 29, 0.05);
  padding: 1.1rem 1.25rem 1.15rem;
}}
[data-testid="stMain"] [data-testid="stExpander"] details {{ background: {SURFACE}; }}

/* Card titles (st.subheader) sit tight on their subtitle. */
[class*="st-key-card-"] [data-testid="stHeading"] h3 {{ padding: 0 0 0.05rem; line-height: 1.3; }}

/* Page header: the question under the title. */
.st-key-page-header [data-testid="stMarkdownContainer"] p {{
  font-size: 1.06rem; color: {MUTED}; margin-bottom: 0.1rem;
}}
.st-key-page-header h1 {{ padding-bottom: 0.2rem; letter-spacing: -0.015em; }}

/* Metrics: quiet labels; values in the heading face. */
[data-testid="stMetricLabel"] p {{ color: {MUTED}; font-weight: 500; }}
[data-testid="stMetricValue"] {{ font-family: {FONT_HEADING}; letter-spacing: -0.01em; }}

/* Sparklines and Streamlit-drawn charts paint the page color behind them; inside a card that
   shows as a grey box. */
[class*="st-key-card-"] [data-testid="stMetricChart"] svg {{ background-color: transparent !important; }}

/* Sidebar: nav icons sit on the text's center line with the Plex metrics. */
[data-testid="stSidebarNavLink"] [data-testid="stIconMaterial"] {{ transform: translateY(2px); }}

/* Sidebar blurb. */
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p {{ font-size: 0.86rem; line-height: 1.5; }}
""" + "".join(
    # ui.service_card(): a dot in the service's color before the title; sparklines in its color.
    f'.st-key-card-svc-{_slug(service)} [data-testid="stHeading"] h3::before {{ content: "";'
    f' display: inline-block; width: 0.62rem; height: 0.62rem; border-radius: 50%;'
    f' background: {color}; margin-right: 0.55rem; vertical-align: 0.08em; }}\n'
    f'.st-key-card-svc-{_slug(service)} [data-testid="stMetricChart"] path[stroke^="#"] {{'
    f' stroke: {color}; stroke-width: 2px; }}\n'
    for service, color in data.SERVICE_COLORS.items()
)


def setup() -> None:
    """Inject the shared CSS. app.py calls it once per run; pages don't need to."""
    st.html(f"<style>{CSS}</style>")


LOGO = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="212" height="40" viewBox="0 0 212 40">'
    '<rect x="2" y="4" width="32" height="32" rx="9" fill="#1f1f1d"/>'
    '<circle cx="18" cy="20" r="9" fill="none" stroke="#ffffff" stroke-width="2.4"/>'
    '<path d="M18 14.5V20l3.6 2.4" fill="none" stroke="#ffffff" stroke-width="2.4" '
    'stroke-linecap="round" stroke-linejoin="round"/>'
    '<circle cx="29" cy="9" r="4.2" fill="#eb6834" stroke="#ffffff" stroke-width="1.6"/>'
    '<text x="44" y="16" font-family="Space Grotesk, Helvetica Neue, Helvetica, Arial, sans-serif" '
    'font-size="17" font-weight="700" fill="#1f1f1d">Boston 311</text>'
    '<text x="44" y="35" font-family="Space Grotesk, Helvetica Neue, Helvetica, Arial, sans-serif" '
    'font-size="13.5" font-weight="500" fill="#6b6a64">Overdue Early Warning</text>'
    "</svg>"
)
LOGO_ICON = LOGO.split("<text")[0].replace('width="212"', 'width="40"').replace(
    'viewBox="0 0 212 40"', 'viewBox="0 0 40 40"') + "</svg>"


# ---------------------------------------------------------------------------------------------
# Page structure
# ---------------------------------------------------------------------------------------------
def page_header(title: str, question: str, *, scope: str | None = None) -> None:
    """Title, the question the page answers, and chips: data as of, source, scope."""
    with st.container(key="page-header", gap="small"):
        st.title(title, anchor=False)
        st.markdown(question)
        with st.container(horizontal=True, gap="small"):
            as_of = data.as_of_label()
            st.badge(f"Data as of {as_of}" if as_of else "Data as of: unknown",
                     icon=":material/schedule:", color="gray")
            st.badge(data.source_label(), icon=":material/database:", color="gray")
            if scope:
                st.badge(scope, icon=":material/filter_alt:", color="gray")
    st.space("small")


def card(title: str | None = None, subtitle: str | None = None, *, key: str | None = None):
    """A white bordered card with a takeaway title and a one-line rule/period subtitle.
    Use as a context manager; the header is already inside it. The container's key is
    "card-<key>" (or "card-<title slug>"); give a key when two cards could share a title."""
    key = f"card-{key or _slug(title or subtitle or 'untitled')[:48]}"
    box = st.container(border=True, key=key)
    with box:
        if title:
            st.subheader(title, anchor=False)
        if subtitle:
            st.caption(subtitle)
    return box


def service_card(service: str, subtitle: str | None = None, *, title: str | None = None):
    """A card about one model service: its title carries a dot in the service's color."""
    return card(title or service, subtitle, key=f"svc-{_slug(service)}")


def flow(key: str, *, min_width: int = 380, weights: list[float] | None = None):
    """A horizontal row of cards that wraps: each child grows by its weight (equal by default) but
    never shrinks below `min_width` px, so cards sit side by side on a laptop and stack on a narrow
    window (st.columns only stacks on phones).
        with ui.flow("context", weights=[3, 2]):
            with ui.card("Backlog ..."): ...
            ui.definitions([...])"""
    rules = []
    if min_width != 380:
        rules.append(f".st-key-flow-{key} > * {{ --flow-basis: {min_width}px; }}")
    for i, weight in enumerate(weights or [], start=1):
        rules.append(f".st-key-flow-{key} > :nth-child({i}) {{ flex-grow: {weight}; }}")
    if rules:
        st.html(f"<style>{' '.join(rules)}</style>")
    return st.container(horizontal=True, wrap=True, gap="medium", key=f"flow-{key}")


def kpi(label: str, value: str, *, note: str | None = None, help: str | None = None,
        trend: list | None = None, trend_type: str = "line", border: bool = False):
    """A metric whose secondary line is neutral supporting text (never a red/green change).
    `trend` draws a sparkline. For a goal comparison use goal_delta() (CityScore rule only)."""
    return st.metric(label, value, delta=note, delta_color="off", delta_arrow="off", help=help,
                     chart_data=trend or None, chart_type=trend_type, border=border)


def goal_delta(rate: float, goal: float) -> dict:
    """st.metric kwargs for 'points vs goal'. CityScore-rule rates only, never the 311 rule:
    st.metric("…", data.pct(rate), **ui.goal_delta(rate, goal))."""
    if pd.isna(rate) or pd.isna(goal):
        return {}
    return {"delta": f"{(rate - goal) * 100:+.1f} pts", "delta_description": f"vs {goal:.0%} goal"}


def definitions(items: list[tuple[str, str]], *, title: str = "How to read this",
                about: str | None = None) -> None:
    """The definitions card: one bold term and one sentence per item, plus an optional About."""
    with card(title, key="definitions"):
        st.markdown("\n".join(f"- **{term}**: {text}" for term, text in items))
        if about:
            st.caption(about)


def footnote(text: str) -> None:
    st.caption(text)


def show_data(tables: list[tuple[str, pd.DataFrame, dict]]) -> None:
    """A 'Show data' expander with one captioned table per chart: (caption, frame, column_config)."""
    with st.expander("Show data", icon=":material/table:"):
        for caption, frame, config in tables:
            st.caption(caption)
            st.dataframe(frame, hide_index=True, placeholder="n/a", column_config=config,
                         width="stretch")


# ---------------------------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------------------------
def chart(spec, *, id: str, height: int | None = CHART_HEIGHT, alt_text: str | None = None):
    """Render an Altair chart with the shared theme, full width. `id` lands in the spec's usermeta
    so tests can find the chart without depending on its (data-driven) title. height=None keeps
    the chart's own height (for example alt.Step for bar charts)."""
    spec = spec.properties(usermeta={"id": id})
    if height is not None:
        spec = spec.properties(height=height)
    return st.altair_chart(spec, theme=None, width="stretch", alt=alt_text)


def service_color(service: str) -> str:
    """A model service's fixed color; any other service is grey."""
    return data.SERVICE_COLORS.get(service, OTHER)


def color_by_service(services: list[str], field: str = "service_name") -> alt.Color:
    """Color = entity. Fixed colors for the model services, grey for the rest; legend only for
    two or more series."""
    legend = alt.Legend(title=None, orient="top") if len(services) > 1 else None
    return alt.Color(f"{field}:N", legend=legend,
                     scale=alt.Scale(domain=list(services), range=[service_color(s) for s in services]))


def x_week(field: str = "week_start", **axis) -> alt.X:
    """Weekly time axis: month ticks, no gridlines."""
    return alt.X(f"{field}:T", title=None,
                 axis=alt.Axis(format="%b %-d", grid=False, tickCount="month", **axis))


def y_rate(field: str, **axis) -> alt.Y:
    """A 0-100% axis with recessive gridlines and no axis line."""
    return alt.Y(f"{field}:Q", title=None, scale=alt.Scale(domain=[0, 1]),
                 axis=alt.Axis(format=".0%", tickCount=5, domain=False, ticks=False, **axis))


def y_count(field: str, format: str = ",.0f", **axis) -> alt.Y:
    return alt.Y(f"{field}:Q", title=None,
                 axis=alt.Axis(format=format, tickCount=5, domain=False, ticks=False, **axis))


def goal_rule(goal: float, label: str | None = None) -> alt.LayerChart:
    """The CityScore goal: dashed neutral rule, labeled at the right edge. CityScore series only."""
    label = label or f"Goal {goal:.0%}"
    target = alt.Chart(pd.DataFrame({"goal": [goal], "label": [label]})).encode(
        y=alt.Y("goal:Q", title=None), tooltip=alt.Tooltip("goal:Q", title="City goal", format=".0%"))
    rule = target.mark_rule(color=GOAL, strokeDash=[4, 4], strokeWidth=1.5)
    text = target.mark_text(color=GOAL, align="right", baseline="bottom", dy=-5, fontSize=11,
                            fontWeight=500)
    return rule + text.encode(x=alt.value("width"), text="label:N")


def tip_service(field: str = "service_name") -> alt.Tooltip:
    return alt.Tooltip(f"{field}:N", title="Service")


def tip_week(field: str = "week_start") -> alt.Tooltip:
    return alt.Tooltip(f"{field}:T", title="Week of", format="%b %-d, %Y")


def tip_rate(field: str, title: str) -> alt.Tooltip:
    return alt.Tooltip(f"{field}:Q", title=title, format=".1%")


def tip_count(field: str, title: str) -> alt.Tooltip:
    return alt.Tooltip(f"{field}:Q", title=title, format=",.0f")


# Table columns for "Show data": rates go in as percentage points (x100).
COUNT_COLUMN = st.column_config.NumberColumn(format="localized")
PERCENT_COLUMN = st.column_config.NumberColumn(format="%.1f%%")
DATE_COLUMN = st.column_config.DateColumn(format="MMM D, YYYY")


def share_column(label: str | None = None) -> st.column_config.ProgressColumn:
    """A 0-100% bar in a table cell (pass the rate x100)."""
    # Neutral bar: in a table of many services, a colored bar would read as one service's color.
    return st.column_config.ProgressColumn(label, format="%.0f%%", min_value=0, max_value=100, color="gray")


def trend_column(label: str | None = None) -> st.column_config.LineChartColumn:
    """A 0-100 sparkline in a table cell (pass a list of percentages per row)."""
    return st.column_config.LineChartColumn(label, y_min=0, y_max=100)
