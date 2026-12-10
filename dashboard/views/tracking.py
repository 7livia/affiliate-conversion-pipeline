"""Tracking: clicks against conversions, postbacks, and ad platform uploads."""

import pandas as pd
import streamlit as st

from dashboard import data, ui
from dashboard import wording as w

st.title("Tracking")
st.caption("Compares the clicks our sites sent (from the Trackline tracker) with the "
           "conversions the networks reported, and shows the postbacks we send back.")
earliest, latest = data.click_coverage(ui.engine())
if earliest is None:
    st.info("No clicks collected from the tracker yet. They arrive a few minutes after "
            "the system starts.", icon=":material/hourglass_top:")
    st.stop()
ui.freshness_banner(only_network=ui.TRACKER)

_, start, end = ui.period_picker("tracking", default="Last 7 days")
rules = ui.all_rules()
brands = ui.focus_brands()
ui.focus_caption()
rates = data.click_rates(ui.engine(), start, end)
rates = rates[rates["brand"].isin(brands)]
pbs = data.postbacks(ui.engine(), start, end)
pbs = pbs[pbs["brand"].isin(brands)] if not pbs.empty else pbs
missing = data.missing_from_tracker(ui.engine(), start, end,
                                    {b: r.click_ids.ours_prefix for b, r in rules.items()})
missing = missing[missing["brand"].isin(brands)] if not missing.empty else missing

st.subheader(ui.describe(start, end))
cols = st.columns(4)
clicks, paid = int(rates["clicks"].sum()), int(rates["conversions"].sum())
cols[0].metric("Clicks", f"{clicks:,}")
cols[1].metric("Conversion rate", f"{paid / clicks:.1%}" if clicks else "—",
               help="Paid leads and sales divided by clicks, across all brands.")
cols[2].metric("Postbacks sent", int((pbs["status"] == "sent").sum()) if not pbs.empty else 0)
failed = pbs[pbs["status"] == "failed"] if not pbs.empty else pbs
# A conversion the tracker never saw also fails its postback; list it once.
if not failed.empty and not missing.empty:
    failed = failed[~failed["conversion_id"].isin(missing["id"])]
attention = len(failed) + len(missing) + int(rates["low"].sum())
cols[3].metric("Need a look", attention,
               help="Failed postbacks, conversions the tracker never saw, and brands "
                    "converting far below their usual rate.")

# ---------- needs attention ----------

st.markdown("#### Needs a look")
if attention == 0:
    st.success("Nothing needs attention. Every conversion matches a click, and every "
               "postback went through.", icon=":material/check_circle:")

if int(rates["low"].sum()):
    low = rates[rates["low"]]
    for r in low.itertuples():
        st.warning(f"**{r.brand}** converted {r.rate:.1%} of its clicks, against a usual "
                   f"{r.usual_rate:.1%}. Worth checking that its tracking and the "
                   f"advertiser's site are working.", icon=":material/trending_down:")

if not missing.empty:
    st.markdown("**Conversions the tracker has never seen**")
    st.caption("The network reported one of our click IDs, but no such click exists in "
               "the tracker. A click ID cut short is the usual reason. Until it's fixed "
               "with the advertiser, these can't be sent to the tracker or uploaded to "
               "ad platforms.")
    st.dataframe(pd.DataFrame({
        "Brand": missing["brand"],
        "ID": missing["conversion_key"],
        "Result": missing["type"].map(w.result),
        "Counted on": pd.to_datetime(missing["local_date"]).dt.date.map(w.day),
        "Click ID reported": missing["click_id"],
        "Likely cause": [f"Cut short. The full click ID is {full}." if full
                         else "No similar click found."
                         for full in missing["full_click"]],
    }), hide_index=True, width="stretch",
        column_config={"Likely cause": st.column_config.TextColumn(width="large")})

if not failed.empty:
    st.markdown("**Postbacks that couldn't be sent**")
    st.dataframe(pd.DataFrame({
        "Brand": failed["brand"],
        "ID": failed["conversion_key"],
        "Event": failed["event"].str.capitalize(),
        "Reason": failed["note"],
        "Tries": failed["attempts"],
    }), hide_index=True, width="stretch",
        column_config={"Reason": st.column_config.TextColumn(width="large")})

waiting = pbs[pbs["status"] == "pending"] if not pbs.empty else pbs
if not waiting.empty:
    st.caption(f"{len(waiting)} postback(s) are waiting to be sent or retried. That's "
               f"normal for a minute or two, or while the tracker is unavailable.")

# ---------- conversion rate by brand ----------

st.markdown("#### Conversion rate by brand")
pct = lambda x: "—" if pd.isna(x) else f"{x:.1%}"  # noqa: E731
table = pd.DataFrame({
    "Brand": rates["brand"],
    "Clicks": rates["clicks"],
    "Paid conversions": rates["conversions"],
    "Rate": rates["rate"].map(pct),
    "Usual rate": rates["usual_rate"].map(
        lambda x: "Not enough history yet" if pd.isna(x) else f"{x:.1%}"),
    "": rates["low"].map({True: "Much lower than usual", False: ""}),
}).sort_values("Clicks", ascending=False)
st.dataframe(table, hide_index=True, width="stretch", column_config={
    "Usual rate": st.column_config.TextColumn(
        help="Over up to 30 days before this period, once a week of history exists."),
})

# ---------- revenue by traffic source ----------

st.markdown("#### Revenue by traffic source")
by_source = data.revenue_by_traffic(ui.engine(), start, end)
by_source = by_source[by_source["brand"].isin(brands)]
if by_source.empty:
    st.caption("No paid conversions in this period.")
else:
    pivot = by_source.pivot_table(index="brand", columns="traffic_source",
                                  values="revenue_usd", aggfunc="sum", fill_value=0)
    order = [c for c in ("Google", "Bing", "Not in tracker") if c in pivot.columns]
    pivot = pivot[order]
    palette = {"Google": "#2563eb", "Bing": "#14b8a6", "Not in tracker": "#cbd5e1"}
    st.bar_chart(pivot, horizontal=True, color=[palette[c] for c in order],
                 x_label="Revenue (USD)", y_label="", height=320)

# ---------- uploads for ad platforms ----------

st.markdown("#### Offline conversions for ad platforms")
st.caption("Upload these to Google Ads and Microsoft Advertising so their bidding learns "
           "which clicks became paid conversions. Each file covers the period above.")
left, right, _ = st.columns([1, 1, 2])
left.download_button("Google Ads file", data.offline_conversions(ui.engine(), start, end, "google", brands),
                     file_name=f"google-ads-offline-conversions-{start}-to-{end}.csv",
                     mime="text/csv", icon=":material/download:", width="stretch")
right.download_button("Microsoft Ads file",
                      data.offline_conversions(ui.engine(), start, end, "microsoft", brands),
                      file_name=f"microsoft-ads-offline-conversions-{start}-to-{end}.csv",
                      mime="text/csv", icon=":material/download:", width="stretch")
