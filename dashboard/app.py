"""Conversion pipeline dashboard (read-only).

  Overview          conversions and revenue by day, vertical and brand
  Source health     is each network being collected, and if not, why
  Conversion lookup find one conversion and see why it was classified
                    the way it was, and what the network actually said
"""

import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from dashboard import data  # noqa: E402

RULES_DIR = os.environ.get("RULES_DIR", "rules")
TYPE_HELP = ("**lead / sale**: paid conversions. **reversed**: was paid, then "
             "rejected, refunded or cancelled. **ignored**: not ours or not "
             "payable; the reason is in Conversion lookup.")

st.set_page_config(page_title="Conversion Pipeline", layout="wide")


@st.cache_resource
def engine():
    return data.get_engine()


@st.cache_data(ttl=60)
def load_conversions(start, end):
    return data.conversions(engine(), start, end, data.brand_verticals(RULES_DIR))


@st.cache_data(ttl=30)
def load_runs():
    return data.runs(engine())


@st.cache_data(ttl=30)
def load_health():
    return data.source_health(engine())


def ago(moment: datetime | None) -> str:
    if moment is None:
        return "never"
    minutes = int((datetime.now(timezone.utc) - moment).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 90:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // 1440} days ago"


def money(value) -> str:
    return f"${value:,.2f}"


# ---------- sidebar ----------

st.sidebar.title("Conversion Pipeline")
# A sidebar menu rather than tabs: tabs jump back to the first one whenever
# a widget inside them reruns the page, which made searching awkward.
page = st.sidebar.radio("View", ["Overview", "Source health", "Conversion lookup"])

if page == "Overview":
    today = date.today()
    picked = st.sidebar.date_input("Dates (each brand's own day)",
                                   value=(today - timedelta(days=13), today),
                                   max_value=today + timedelta(days=1))
    start, end = picked if isinstance(picked, tuple) and len(picked) == 2 else (picked, picked)
    all_conversions = load_conversions(start, end)
    verticals = (sorted(all_conversions["vertical"].unique())
                 if not all_conversions.empty else [])
    chosen = st.sidebar.multiselect("Verticals", verticals, default=verticals)
    df = all_conversions[all_conversions["vertical"].isin(chosen)]

if st.sidebar.button("Refresh data", width="stretch"):
    st.cache_data.clear()
    st.rerun()
st.sidebar.caption(f"Loaded {datetime.now():%H:%M:%S}. Data refreshes every minute.")

# ---------- overview ----------

if page == "Overview":
    if df.empty:
        st.info("No conversions in this range yet. The worker collects from "
                "every source within a few minutes of starting.")
    else:
        paid = df[df["type"].isin(["lead", "sale"])]
        cols = st.columns(4)
        cols[0].metric("Leads", int((df["type"] == "lead").sum()))
        cols[1].metric("Sales", int((df["type"] == "sale").sum()))
        cols[2].metric("Revenue (USD)", money(paid["revenue_usd"].sum()))
        cols[3].metric("Reversed", int((df["type"] == "reversed").sum()))

        per_day = data.daily(df)
        left, right = st.columns(2)
        with left:
            st.subheader("Revenue per day")
            st.bar_chart(per_day, x="local_date", y="revenue_usd", color="vertical",
                         x_label="", y_label="USD")
        with right:
            st.subheader("Paid conversions per day")
            st.bar_chart(per_day, x="local_date", y="conversions", color="vertical",
                         x_label="", y_label="leads + sales")

        st.subheader("By brand")
        st.dataframe(
            data.brand_table(df), hide_index=True, width="stretch",
            column_config={"revenue_usd": st.column_config.NumberColumn(
                "revenue (USD)", format="dollar")})
        st.caption(TYPE_HELP + " Non-USD revenue uses the fixed demo rates "
                   "in rules/_fx.yaml.")

# ---------- source health ----------

elif page == "Source health":
    summaries = load_health()
    cols = st.columns(len(summaries))
    for col, s in zip(cols, summaries):
        with col.container(border=True):
            st.markdown(f"**{s['source']}**")
            if s["status"] is None:
                st.info("No runs yet")
            elif s["failures_in_a_row"] >= 3:
                st.error(f"{s['failures_in_a_row']} failed runs in a row")
            elif s["status"] == "failed":
                st.warning("Last run failed")
            else:
                st.success(f"Last run {s['status']}")
            st.caption(f"Last good collection: {ago(s['last_ok'])}")
            if s["running"]:
                st.caption("Collecting now…")
            if s["attempts"] and s["attempts"] > 1:
                st.caption(f"Last run needed {s['attempts']} attempts")
            if s["status"] == "failed" and s["error"]:
                st.caption(f"{s['error_kind']} error: {s['error'][:160]}")

    st.subheader("Recent runs")
    runs = load_runs()
    if runs.empty:
        st.info("No runs yet.")
    else:
        shown = runs[["started_at", "source", "status", "attempts", "rows_received",
                      "seconds", "error_kind", "error"]].copy()
        shown[["error_kind", "error"]] = shown[["error_kind", "error"]].fillna("")
        st.dataframe(
            shown,
            hide_index=True, width="stretch",
            column_config={"started_at": st.column_config.DatetimeColumn(
                "started (UTC)", format="YYYY-MM-DD HH:mm:ss")})
        st.caption("**unchanged**: the network returned exactly the same data as "
                   "last time, so nothing was stored. **temporary** errors were "
                   "retried; **permanent** ones (bad login, layout change) were not.")

# ---------- conversion lookup ----------

else:
    eng = engine()
    c1, c2, c3 = st.columns([2, 1, 1])
    text = c1.text_input("Conversion ID or click ID", placeholder="e.g. RF-30825 or 7f3a")
    brand = c2.selectbox("Brand", ["All"] + data.brands(eng))
    type_ = c3.selectbox("Type", ["All", "lead", "sale", "reversed", "ignored"])
    results = data.search(eng, text, None if brand == "All" else brand,
                          None if type_ == "All" else type_)

    if results.empty:
        st.info("No matching conversions.")
    else:
        st.dataframe(
            results.drop(columns=["id"]), hide_index=True, width="stretch",
            column_config={"revenue_usd": st.column_config.NumberColumn(
                "revenue (USD)", format="dollar")})
        st.caption(f"Showing the {len(results)} most recent matches.")

        labels = {f"{r.conversion_key} · {r.brand} · {r.type}": int(r.id)
                  for r in results.itertuples()}
        picked_label = st.selectbox("Explain a conversion", list(labels))
        detail = data.conversion_detail(eng, labels[picked_label])
        c, raw = detail["conversion"], detail["raw_report"]

        st.subheader(f"{c['conversion_key']} · {c['brand']}")
        m = st.columns(3)
        m[0].metric("Type", c["type"])
        m[1].metric("Revenue (USD)",
                    "—" if c["revenue_usd"] is None else money(float(c["revenue_usd"])))
        m[2].metric("Brand's date", str(c["local_date"]))

        st.markdown("**Why**")
        st.code(c["rule_applied"], language=None)
        when = data.utc(c["event_time"])
        st.caption(f"Happened at {when:%Y-%m-%d %H:%M} UTC, which is "
                   f"{c['local_date']} in the brand's own timezone.")

        left, right = st.columns(2)
        with left:
            st.markdown("**What the network reported**")
            original = data.original_row(eng, raw["id"], c["source"], c["brand"],
                                         c["conversion_key"])
            if original:
                st.dataframe(pd.DataFrame(original.items(), columns=["field", "value"]),
                             hide_index=True, width="stretch")
            st.caption(f"From raw report #{raw['id']} (run #{raw['run_id']}), "
                       f"received {data.utc(raw['received_at']):%Y-%m-%d %H:%M} UTC.")
        with right:
            st.markdown("**History**")
            if c["history"]:
                st.dataframe(pd.DataFrame(c["history"]), hide_index=True,
                             width="stretch")
                st.caption("Earlier versions of this conversion, oldest first. "
                           "'until' is when each one was replaced.")
            else:
                st.caption("Unchanged since it was first collected.")
