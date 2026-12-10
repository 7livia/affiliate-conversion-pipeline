"""Conversion reports: the dashboard's entry point and navigation.

Each page lives in dashboard/views/. Shared pieces are in dashboard/ui.py,
and every word the dashboard shows comes from dashboard/wording.py.
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st  # noqa: E402

HERE = Path(__file__).parent

st.set_page_config(page_title="Conversion reports", page_icon=str(HERE / "assets/icon.svg"),
                   layout="wide")
st.logo(str(HERE / "assets/logo.svg"), size="large", icon_image=str(HERE / "assets/icon.svg"))

pages = {
    "Reports": [
        st.Page("views/report.py", title="Daily report", icon=":material/today:",
                default=True),
        st.Page("views/brands.py", title="Brands", icon=":material/storefront:"),
        st.Page("views/forecast.py", title="Forecast", icon=":material/insights:"),
        st.Page("views/alerts.py", title="Alerts", icon=":material/notifications:"),
    ],
    "Investigate": [
        st.Page("views/find.py", title="Find a conversion", icon=":material/search:"),
        st.Page("views/tracking.py", title="Tracking", icon=":material/ads_click:"),
    ],
    "Operations": [
        st.Page("views/status.py", title="System status", icon=":material/monitor_heart:"),
        st.Page("views/runs.py", title="Run & recalculate", icon=":material/play_circle:"),
    ],
}
page = st.navigation(pages)

with st.sidebar:
    # Account managers usually look after one vertical or a few brands: they
    # pick it once here, and every report follows it.
    from dashboard import ui
    st.selectbox("Viewing", ui.focus_options(), format_func=ui.focus_label, key="focus",
                 help="Show the reports for all brands, one vertical, or one brand. "
                      "Remembered as you move between pages.")
    if st.button("Refresh numbers", icon=":material/refresh:", width="stretch"):
        st.cache_data.clear()
        st.rerun()
    st.caption(f"Numbers as of {datetime.now():%H:%M}.")

page.run()
