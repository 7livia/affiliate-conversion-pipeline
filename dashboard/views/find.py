"""Find a conversion by click ID or conversion ID, and explain it."""

import pandas as pd
import streamlit as st

from dashboard import data, ui
from dashboard import wording as w

st.title("Find a conversion")
text = st.text_input("Click ID or conversion ID", key="find_text",
                     placeholder="Paste a click ID like 7f3a91… or an ID like RF-30825")
if not text.strip():
    st.caption("Part of an ID works too. Useful when an advertiser asks about a "
               "specific customer, or a number doesn't match theirs.")
    st.stop()

def coverage_note():
    """What period we hold for each network, so a miss can be explained."""
    cov = data.coverage(ui.engine())
    if cov.empty:
        return
    lines = [f"- **{w.network(r.source)}:** {w.day(r.first, with_year=True)} to "
             f"{w.day(r.last, with_year=True)}" for r in cov.itertuples()]
    st.markdown("Conversions collected so far:\n" + "\n".join(lines))


results = data.search(ui.engine(), text)
if results.empty:
    st.info(f"Nothing matches “{text.strip()}”.", icon=":material/search_off:")
    st.markdown("A few reasons that can happen:\n"
                "- **It's older than what's been collected.** Each check collects the "
                "last 7 days, and a network's first collection took 31. Older conversions "
                "can be collected on *Run & recalculate*, up to 90 days back.\n"
                "- **It's very recent.** It appears after the network's next check.\n"
                "- **The ID is from a different system,** such as the advertiser's own "
                "order number. Try the click ID instead.")
    coverage_note()
    st.page_link("views/runs.py", label="Collect further back",
                 icon=":material/history:")
    st.stop()
if len(results) == 1:
    ui.show_conversion(int(results.iloc[0]["id"]))
    st.stop()

with st.expander("Not seeing one you expected?", icon=":material/help:"):
    st.write("Only conversions that have been collected can be found. Each check "
             "collects the last 7 days; older ones can be collected on Run & recalculate.")
    coverage_note()

more = " (showing the latest 200)" if len(results) == 200 else ""
st.write(f"{len(results)} matches{more}. Click one to see its full story.")
table = pd.DataFrame({
    "Brand": results["brand"],
    "Result": results["type"].map(w.result),
    "Counted on": pd.to_datetime(results["local_date"]).dt.date.map(w.day),
    "Revenue": results["revenue_usd"],
    "Click ID": results["click_id"].fillna("—"),
    "ID": results["conversion_key"],
})
event = st.dataframe(table, hide_index=True, width="stretch", key="find_list",
                     on_select="rerun", selection_mode="single-row",
                     column_config={"Revenue": st.column_config.NumberColumn(format="dollar")})
rows = event.selection.rows if event else []
if rows:
    ui.show_conversion(int(results.iloc[rows[0]]["id"]))
