# app.py
#
# Boston 311 Overdue Early Warning dashboard. Each page is its own file in views/ (not pages/:
# Streamlit auto-discovers a folder with that name and serves its files bare on a direct link); to add one
# (Demographic Analysis, ...), drop the file there and list it below. The shared look (theme, CSS,
# chart theme, page building blocks) is in ui.py and .streamlit/config.toml.

import streamlit as st

import data
import ui

st.set_page_config(page_title="Boston 311 Overdue Early Warning", page_icon=ui.LOGO_ICON,
                   layout="wide")
ui.setup()
st.logo(ui.LOGO, size="large", icon_image=ui.LOGO_ICON)

pages = {
    "Monitor": [
        st.Page("views/overview.py", title="Overview", icon=":material/monitoring:", default=True),
        st.Page("views/service_performance.py", title="Service Performance", icon=":material/build:"),
        st.Page("views/neighborhood_map.py", title="Neighborhood Map", icon=":material/map:"),
        st.Page("views/equity.py", title="Equity", icon=":material/balance:"),
    ],
    "Predict": [
        st.Page("views/early_warning.py", title="Early Warning", icon=":material/notification_important:"),
    ],
    "Verify": [
        st.Page("views/closure_quality.py", title="Closure Quality", icon=":material/fact_check:"),
    ],
}
page = st.navigation(pages)

with st.sidebar:
    st.markdown(
        "Tracks whether **Pothole** and **Street Light Outage** cases are closed on time, how big "
        "the overdue backlog is, and where it sits. A model scores each open case daily for its "
        "chance of going overdue; **Early Warning** shows those scores. **Equity** compares "
        "poorer and better-off census tracts. **Closure Quality** checks, with Gemini, whether a "
        "closed case was actually fixed."
    )
    try:
        as_of = data.as_of_label()
    except Exception:   # a data error shows on the page itself; the sidebar stays usable
        as_of = None
    st.caption(f":material/schedule: Data as of {as_of or 'unknown'}  \n"
               f":material/database: {data.source_label()}")
    st.caption("BA882 Team 4 · Boston University")

page.run()
