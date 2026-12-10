"""Daily report: the numbers for a period, by brand, compared with before."""

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from dashboard import assistant, ui
from dashboard import wording as w

st.title("Daily report")
ui.freshness_banner()
_unusual = ui.load_alerts(date.today() - timedelta(days=1))
_unusual = _unusual[(_unusual["day"] == date.today() - timedelta(days=1))
                    & _unusual["subject"].isin(ui.focus_brands())]
if not _unusual.empty:
    st.info(f"{len(_unusual)} unusual thing(s) yesterday: "
            + "; ".join(_unusual["message"].str.split(";").str[0].head(2))
            + ("…" if len(_unusual) > 2 else "."), icon=":material/notifications:")
    st.page_link("views/alerts.py", label="See all alerts", icon=":material/arrow_forward:")
_, start, end = ui.period_picker("report")
days = (end - start).days + 1
prev_start, prev_end = start - timedelta(days=days), start - timedelta(days=1)

rules = ui.all_rules()
brands = ui.focus_brands()
ui.focus_caption()

both = ui.load_conversions(prev_start, end)
both = both[both["brand"].isin(brands)]
current = both[(both["local_date"] >= start) & (both["local_date"] <= end)]
previous = both[both["local_date"] <= prev_end]

st.subheader(ui.describe(start, end))
ui.metric_row(ui.counts(current), ui.counts(previous))
compared = "the day before" if days == 1 else f"the {days} days before"
st.caption(f"Arrows compare with {compared}. Each brand's day follows its own "
           f"timezone, so the numbers match what the advertiser sees.")

# Every brand gets a row, even with nothing in this period.
base = pd.DataFrame([{"Vertical": w.vertical(r.vertical), "Brand": b,
                      "Network": w.network(r.source)} for b, r in rules.items()
                     if b in brands])
per_brand = (current.pivot_table(index="brand", columns="type", values="local_date",
                                 aggfunc="count", fill_value=0)
             .reindex(columns=["lead", "sale", "reversed", "ignored"], fill_value=0))
revenue = (current[current["type"].isin(["lead", "sale"])]
           .groupby("brand")["revenue_usd"].sum())
table = base.merge(per_brand, left_on="Brand", right_index=True, how="left")
table = table.merge(revenue.rename("Revenue"), left_on="Brand", right_index=True, how="left")
table = (table.fillna(0)
         .rename(columns={"lead": "Paid leads", "sale": "Paid sales",
                          "reversed": "Reversed", "ignored": "Not counted"})
         .sort_values(["Vertical", "Revenue"], ascending=[True, False]))
for col in ("Paid leads", "Paid sales", "Reversed", "Not counted"):
    table[col] = table[col].astype(int)
total = {"Vertical": "", "Brand": "Total", "Network": "",
         **{c: table[c].sum() for c in ("Paid leads", "Paid sales", "Reversed",
                                        "Not counted", "Revenue")}}
table = pd.concat([table, pd.DataFrame([total])], ignore_index=True)

st.markdown("**By brand**")
event = st.dataframe(
    table, hide_index=True, width="stretch", key="report_table",
    on_select="rerun", selection_mode="single-row",
    column_config={
        "Revenue": st.column_config.NumberColumn(format="dollar"),
        "Not counted": st.column_config.NumberColumn(
            help="Not ours, not payable or a repeat. Open the brand to see why.")})
rows = event.selection.rows if event else []
if rows and table.iloc[rows[0]]["Brand"] in rules:
    st.session_state["brand"] = table.iloc[rows[0]]["Brand"]
    st.switch_page("views/brands.py")

left, right = st.columns([3, 1])
left.caption("Click a brand to open its page.")
with right:
    ui.csv_button(table, f"conversions-{start}-to-{end}", "report_csv")

st.divider()
trend_start = start if days >= 7 else end - timedelta(days=13)
trend = ui.load_conversions(trend_start, end)
trend = trend[trend["brand"].isin(brands)]
if days < 7:
    st.caption(f"Trend for the 14 days up to {w.day(end)}.")
ui.trend_charts(trend)

# ---------- optional: ask about these numbers ----------
# Only shown when the Claude API is configured (ANTHROPIC_API_KEY).
if assistant.enabled():
    st.divider()
    with st.expander("Ask about these numbers", icon=":material/chat:"):
        st.caption("Answers come from the last 30 days of the brands you're viewing, "
                   "and the recent alerts. Check anything important on the pages.")
        history = st.session_state.setdefault("assistant_history", [])
        for turn in history:
            with st.chat_message(turn["role"]):
                st.markdown(turn["shown"])
        question = st.text_input("Your question", key="assistant_q",
                                 placeholder="e.g. Why was SunForge so high last week?")
        if st.button("Ask", icon=":material/send:", disabled=not question):
            _, days_all = ui.load_insights(date.today())
            text = assistant.context(days_all, ui.load_alerts(date.today() - timedelta(days=14)),
                                     brands, date.today())
            try:
                with st.spinner("Thinking…"):
                    answer = assistant.ask(question, text, [
                        {"role": t["role"], "content": t["shown"]} for t in history])
            except Exception as exc:  # network, key or quota problems: say so plainly
                st.error(f"The assistant couldn't answer just now ({type(exc).__name__}).")
            else:
                history += [{"role": "user", "shown": question},
                            {"role": "assistant", "shown": answer}]
                st.rerun()
