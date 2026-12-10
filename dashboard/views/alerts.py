"""Alerts: unusual days, networks that need attention, and the morning digest."""

import os
from datetime import date, timedelta

import streamlit as st

from dashboard import data, ui
from dashboard import wording as w
from pipeline.db import get_session_factory

st.title("Alerts")
st.caption("Checked every hour. An unusual day is one that would happen by chance less "
           "than 1 time in 200, based on the brand's last four weeks.")

# ---------- right now ----------

behind = ui.stale_networks(ui.load_health())
if behind:
    st.markdown("#### Right now")
    ui.freshness_banner()

# ---------- unusual days ----------

st.markdown("#### Unusual days")
since = date.today() - timedelta(days=14)
ui.focus_caption()
found = ui.load_alerts(since)
found = found[found["subject"].isin(ui.focus_brands())]
if found.empty:
    st.success("Nothing unusual in the last two weeks.", icon=":material/check_circle:")
for day, group in found.groupby("day", sort=False):
    st.markdown(f"**{w.day(day, with_year=day.year != date.today().year)}**")
    for a in group.itertuples():
        icon = {"high": ":material/trending_up:", "none": ":material/block:",
                "low": ":material/trending_down:", "reversals": ":material/undo:"}.get(
                    a.kind, ":material/info:")
        (st.info if a.severity == "info" else st.warning)(a.message, icon=icon)

# ---------- morning digest ----------

st.divider()
st.markdown("#### Morning digest")
last = data.last_digest(ui.engine())
if last:
    when = w.moment(data.utc(last["sent_at"]))
    if last["status"] == "sent":
        st.write(f"Last sent {when} UTC to {last['recipients']}, covering "
                 f"{w.day(last['day'])}.")
    else:
        st.warning(f"The last digest, on {when} UTC, couldn't be sent: {last['error']}",
                   icon=":material/warning:")
else:
    st.write("No digest has been sent yet. It goes out every morning.")

left, right, _ = st.columns([1, 1, 2])
busy = ("digest", "digest") in ui.busy_requests()
if left.button("Sending…" if busy else "Send it now", icon=":material/send:",
               disabled=busy, width="stretch", type="primary"):
    ui.request("digest", "digest")
    st.rerun()
right.link_button("Open the inbox", os.environ.get("MAILPIT_URL", "http://localhost:8025"),
                  icon=":material/inbox:", width="stretch")

with st.expander("Preview this morning's digest", icon=":material/mail:"):
    from pipeline import digest
    preview = digest.build(get_session_factory(ui.engine()), ui.all_rules())
    st.caption(f"Subject: {preview['subject']}")
    st.html(preview["html"])
