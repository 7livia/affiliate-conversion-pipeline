"""Run a network now, or recalculate stored data with the current rules."""

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from dashboard import data, ui
from dashboard import wording as w
from pipeline.settings import MAX_MANUAL_DAYS

st.title("Run & recalculate")
st.caption("Everything here also happens on its own: each network is checked every "
           "10–20 minutes and the reports inbox is read every morning, and every check "
           "collects its last 7 days, so late changes like reversals are picked up. A network's very first collection takes 31 "
           "days. Use this page when you don't want to wait, or need to go further back.")

run_choices = ["all"] + ui.SOURCES + [ui.TRACKER]
recalc_choices = ["all"] + ui.SOURCES
label = lambda s: "All networks" if s == "all" else w.network(s)  # noqa: E731
busy = ui.busy_requests()

left, right = st.columns(2, gap="large")
with left.container(border=True):
    st.markdown("#### :material/play_circle: Collect from a network now")
    st.write("Collects straight away instead of waiting for the next scheduled check. "
             "Useful after a password was updated, a network was down, or to pull in "
             "older conversions that were never collected.")
    source = st.selectbox("Network", run_choices, format_func=label, key="run_source")
    CUSTOM = 0
    choice = st.segmented_control(
        "How far back", list(w.RANGES) + [CUSTOM], default=w.DEFAULT_DAYS,
        format_func=lambda d: "Since a date…" if d == CUSTOM else w.RANGES[d], key="run_days")
    choice = w.DEFAULT_DAYS if choice is None else choice
    today = date.today()
    if choice == CUSTOM:
        since = st.date_input("Collect everything since", value=today - timedelta(days=2),
                              min_value=today - timedelta(days=MAX_MANUAL_DAYS - 1),
                              max_value=today, format="DD/MM/YYYY", key="run_since",
                              help=f"Up to {MAX_MANUAL_DAYS} days back.")
        days = (today - since).days + 1
    else:
        days = choice
    first_day = today - timedelta(days=days - 1)
    st.caption(f"That's {days} day{'s' if days != 1 else ''}: "
               + (f"{w.day(first_day)} to today." if days > 1 else "today only."))
    if days > 31 and source != ui.TRACKER:
        st.caption(f"Networks give at most 31 days per report, so this is fetched in "
                   f"{-(-days // 31)} parts and takes a little longer.")
    if source == ui.TRACKER and days > 60:
        st.caption("The tracker keeps 60 days of clicks, so this collects 60.")
    if st.button("Collect now", type="primary", key="run_go", width="stretch",
                 disabled=(source, "run") in busy):
        targets = ui.SOURCES if source == "all" else [source]
        for s in targets:
            data.request_run(ui.writer(), s, "run", days=None if days == w.DEFAULT_DAYS else days)
        st.toast(f"Requested: {label(source)}, since {w.day(first_day)}. The worker starts "
                 f"within a few seconds.", icon=":material/schedule:")
        st.cache_data.clear()
        st.rerun()
    st.caption("Collections never overlap: if the network is already being checked, "
               "yours starts right after it. Collecting the same days again is safe: "
               "nothing is counted twice.")

with right.container(border=True):
    st.markdown("#### :material/calculate: Recalculate with current rules")
    st.write("Applies the brands' current rules to everything already collected. "
             "Use it after a rule change. No network is contacted, and anything "
             "that changes keeps a record of what it was before.")
    target = st.selectbox("Network", recalc_choices, format_func=label, key="reprocess_source")
    if st.button("Recalculate", key="reprocess_go", width="stretch",
                 disabled=(target, "reprocess") in busy):
        ui.request(target, "reprocess")
        st.rerun()
    st.caption("Safe to run any time: recalculating twice changes nothing.")


def recent_requests():
    if busy and not data.open_requests(ui.engine()):
        st.rerun()  # everything finished: refresh the whole page, buttons included
    df = data.requests(ui.engine())
    if df.empty:
        st.caption("No manual requests yet.")
        return
    table = pd.DataFrame({
        "Requested (UTC)": df["requested_at"].map(lambda t: w.moment(t.to_pydatetime())),
        "What": [w.request_what(s, a, None if pd.isna(d) else int(d))
                 for s, a, d in zip(df["source"], df["action"], df["days"])],
        "Result": [w.request_outcome(s, rs if isinstance(rs, str) else None,
                                     n if isinstance(n, str) else None,
                                     k if isinstance(k, str) else None)
                   for s, rs, n, k in zip(df["status"], df["run_status"], df["note"],
                                          df["error_kind"])],
        "By": df["requested_by"].map(lambda b: w.REQUESTERS.get(b, b)),
    })
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"Result": st.column_config.TextColumn(width="large")})


st.markdown("**Recent requests**")
# While something is waiting or running, refresh this list every few seconds.
st.fragment(run_every=3 if busy else None)(recent_requests)()
