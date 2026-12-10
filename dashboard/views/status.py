"""System status: is each network being collected, and if not, what to do."""

from email.utils import parseaddr

import pandas as pd
import streamlit as st

from dashboard import ui
from dashboard import wording as w
from pipeline.settings import schedule_text

st.title("System status")
st.caption("Whether each network is being collected. If a network is behind, "
           "the numbers for its brands may be incomplete until it catches up.")

by_network = ui.brands_by_network()
health = ui.load_health()
busy = ui.busy_requests()
show = {"success": st.success, "warning": st.warning, "error": st.error, "info": st.info}
icons = {"success": ":material/check_circle:", "warning": ":material/warning:",
         "error": ":material/error:", "info": ":material/hourglass_top:"}

for col, s in zip(st.columns(len(health)), health):
    level, headline, detail = w.status(s)
    with col.container(border=True):
        st.markdown(f"**{w.network(s['source'])}**")
        show[level](headline, icon=icons[level])
        if detail:
            st.write(detail)
        span = ("the last 3 days of clicks" if s["source"] == ui.TRACKER
                else "the last 2 weeks of email" if s["source"] == "email"
                else "the last 7 days")
        st.caption(f"Last good update: {w.ago(s['last_ok'], ui.now())}  \n"
                   f"{schedule_text(s['source'])}, collecting {span}"
                   + ("  \nChecking now…" if s["running"] else ""))
        brands = by_network.get(s["source"], [])
        if brands:
            st.caption("Brands: " + w.joined(brands))
        if s.get("note"):
            st.warning(s["note"] + " Add a rules file for it, then recalculate.",
                       icon=":material/rule:")
        waiting = (s["source"], "run") in busy
        if st.button("Run requested…" if waiting else "Run now",
                     key=f"run_{s['source']}", disabled=waiting, width="stretch",
                     type="primary" if level in ("warning", "error") else "secondary",
                     icon=":material/play_arrow:"):
            ui.request(s["source"])
            st.rerun()

# ---------- the reports inbox ----------

inbox = ui.load_inbox()
if inbox:
    st.markdown("**Reports inbox: what was read**")
    reports = [e for e in inbox["emails"] if e["outcome"].startswith("Used:")]
    others = len(inbox["emails"]) - len(reports)
    st.caption(f"The last {len(inbox['emails'])} emails in the inbox, newest first. A report is "
               "recognised by its sender and its subject, which is the same every day "
               "except the date; everything else is left alone. "
               f"{len(reports)} were used as reports, {others} weren't.")

    order = inbox["emails"]
    st.dataframe(pd.DataFrame({
        "Sent (UTC)": [w.moment(e["sent"]) if e["sent"] else "" for e in order],
        "From": [parseaddr(e["from"])[1] or e["from"] for e in order],
        "Subject": [e["subject"] for e in order],
        "Data in": [e.get("format", "") for e in order],
        "What happened": [e["outcome"] for e in order],
    }), hide_index=True, width="stretch",
        column_config={"From": st.column_config.TextColumn(width="medium"),
                       "Subject": st.column_config.TextColumn(width="medium"),
                       "Data in": st.column_config.TextColumn(width="small"),
                       "What happened": st.column_config.TextColumn(width="medium")})

st.markdown("**Recent checks**")
runs = ui.load_runs()
if runs.empty:
    st.caption("No checks yet.")
    st.stop()
table = pd.DataFrame({
    "When (UTC)": runs["started_at"].map(lambda t: w.moment(t.to_pydatetime())),
    "Network": runs["source"].map(w.network),
    "Result": runs["status"].map(lambda s: w.RUN_WORDS.get(s, s)),
    "Tries": runs["attempts"].fillna(0).astype(int),
    "Conversions read": runs["rows_received"].map(
        lambda n: "—" if pd.isna(n) else int(n)).astype(str),
    "Took (s)": runs["seconds"],
    "Problem": [w.problem(k, e) if s == "failed" else ""
                for s, k, e in zip(runs["status"], runs["error_kind"], runs["error"])],
})
st.dataframe(table, hide_index=True, width="stretch",
             column_config={"Problem": st.column_config.TextColumn(width="large")})
st.caption("“No changes” means the network sent exactly the same data as the "
           "previous check, so there was nothing new to save.")
with st.expander("Technical details"):
    st.dataframe(runs[["id", "started_at", "source", "status", "attempts",
                       "error_kind", "error"]].fillna(""),
                 hide_index=True, width="stretch")
