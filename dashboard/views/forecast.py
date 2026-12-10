"""Forecast: where the month is heading, and how much pending revenue may
still be reversed."""

from datetime import date

import altair as alt
import pandas as pd
import streamlit as st

from dashboard import ui
from dashboard import wording as w
from pipeline import insights

st.title("Forecast")
today = date.today()
conversions, days = ui.load_insights(today)
if days.empty:
    st.info("No conversions yet. Forecasts appear once there's some history.",
            icon=":material/hourglass_top:")
    st.stop()

rules = ui.all_rules()
brands = ui.focus_brands()
days = days[days["brand"].isin(brands)]
conversions = conversions[conversions["brand"].isin(brands)]
table, total = insights.month_forecast(days, today)
outlook = insights.reversal_outlook(conversions, today)
month_name = f"{today:%B}"

# ---------- headline ----------

ui.focus_caption()
st.subheader(f"{month_name} so far, and where it's heading")
cols = st.columns(4)
cols[0].metric(f"{month_name} so far", w.money_short(total["so_far"]),
               help=f"Paid revenue from the 1st up to yesterday: {w.money(total['so_far'])}.")
if "expected" in total:
    cols[1].metric("Likely month-end", w.money_short(total["expected"]),
                   help=f"{w.money(total['expected'])}")
    cols[2].metric("Likely range",
                   f"{w.money_short(total['low'], whole=True)}–"
                   f"{w.money_short(total['high'], whole=True)}",
                   help="Eight times out of ten, the month should end inside this range: "
                        f"{w.money(total['low'])} to {w.money(total['high'])}.")
else:
    cols[1].metric("Likely month-end", "—")
    cols[2].metric("Likely range", "—")
expected_loss = float(outlook["expected_loss"].fillna(0).sum()) if not outlook.empty else 0.0
cols[3].metric("Expected to be reversed", w.money_short(expected_loss),
               help="Of revenue that's still young enough to be rejected, refunded or "
                    "cancelled, how much usually is. See below.")

paths = insights.month_paths_by_brand(days, today, table)
forecast_of = table.set_index("brand") if not table.empty else pd.DataFrame()


def brand_chart(brand_paths: pd.DataFrame):
    """One brand's month: actual so far (solid), likely path (dashed) and
    its likely range (shaded). Each brand has its own scale, so a small
    brand's month is as readable as a big one's."""
    x = alt.X("day:T", title=None, axis=alt.Axis(format="%-d", tickCount=6))
    y = alt.Y("actual:Q", title=None, axis=alt.Axis(format="$~s", tickCount=4))
    tip = [alt.Tooltip("day:T", title="Day", format="%a %-d %b")]
    layers = []
    if "expected" in brand_paths and brand_paths["expected"].notna().any():
        ahead = brand_paths.dropna(subset=["expected"])
        layers.append(alt.Chart(ahead).mark_area(opacity=0.15, color="#2563eb")
                      .encode(x=x, y=alt.Y("low:Q", title=None), y2="high:Q"))
        layers.append(alt.Chart(ahead).mark_line(strokeDash=[5, 4], color="#2563eb")
                      .encode(x=x, y=alt.Y("expected:Q", title=None),
                              tooltip=tip + [
                                  alt.Tooltip("expected:Q", format="$,.0f", title="Likely"),
                                  alt.Tooltip("low:Q", format="$,.0f", title="Low"),
                                  alt.Tooltip("high:Q", format="$,.0f", title="High")]))
    actual = brand_paths.dropna(subset=["actual"])
    layers.append(alt.Chart(actual).mark_line(strokeWidth=3, color="#1e3a8a",
                                              point=len(actual) == 1)
                  .encode(x=x, y=y, tooltip=tip + [
                      alt.Tooltip("actual:Q", format="$,.0f", title="So far")]))
    return alt.layer(*layers).properties(height=170)


if not paths.empty:
    st.markdown("#### Each brand's month")
    st.caption("Solid: revenue so far. Dashed: the likely path to month-end, inside the "
               "shaded likely range. Each chart has its own scale.")
    by_vertical: dict[str, list[str]] = {}
    for b in brands:
        if b in rules:
            by_vertical.setdefault(w.vertical(rules[b].vertical), []).append(b)
    for vertical, members in sorted(by_vertical.items()):
        if len(by_vertical) > 1:
            st.markdown(f"**{vertical}**")
        cols = st.columns(3)
        for i, b in enumerate(sorted(members)):
            with cols[i % 3].container(border=True):
                has = b in forecast_of.index and pd.notna(forecast_of.loc[b, "expected"])
                line = (f"likely {w.money_short(forecast_of.loc[b, 'expected'])}"
                        if has else "no forecast yet")
                st.markdown(f"**{b}** · <span style='color:#6b7280'>{line}</span>",
                            unsafe_allow_html=True)
                mine = paths[paths["brand"] == b]
                if mine.empty or not has:
                    st.caption("Not enough history for a forecast yet. See the table below.")
                else:
                    st.altair_chart(brand_chart(mine), use_container_width=True)

# ---------- by brand ----------

st.markdown("#### By brand")
# Every brand gets a row, with the reason when it has no forecast yet.
base = pd.DataFrame([{"brand": b, "vertical": w.vertical(r.vertical)}
                     for b, r in rules.items() if b in brands])
merged = base.merge(table, on="brand", how="left")


def why_not(row):
    if pd.isna(row["history_days"]):
        return "No conversions collected yet"
    if pd.isna(row["expected"]):
        return f"{int(row['history_days'])} of {insights.MIN_HISTORY_DAYS} days of history so far"
    return f"{w.money(row['low'])} – {w.money(row['high'])}"


merged = merged.sort_values(["vertical", "expected"], ascending=[True, False],
                            na_position="last")
dash = lambda v: "—" if pd.isna(v) else w.money(v)  # noqa: E731
by_brand = pd.DataFrame({
    "Vertical": merged["vertical"],
    "Brand": merged["brand"],
    "So far": merged["so_far"].fillna(0.0).map(w.money),
    "Likely month-end": merged["expected"].map(dash),
    "Likely range": merged.apply(why_not, axis=1),
    "A typical day lately": merged["per_day"].map(dash),
})
right = {c: st.column_config.TextColumn(c) for c in
         ("So far", "Likely month-end", "A typical day lately")}
st.dataframe(by_brand, hide_index=True, width="stretch", column_config={
    **right,
    "Likely range": st.column_config.TextColumn(
        help="Eight times out of ten the month should end inside this range. A brand "
             f"needs {insights.MIN_HISTORY_DAYS} days of history before it gets a forecast."),
    "A typical day lately": st.column_config.TextColumn(
        help="Average daily revenue over the last four weeks."),
})
if (by_brand["Likely month-end"] == "—").any():
    st.caption("Brands without a forecast aren't in the month-end total yet. A brand needs "
               f"{insights.MIN_HISTORY_DAYS} days of history: collecting the last 31 days on "
               "Run & recalculate gets there sooner. If a brand has no conversions at all, "
               "check System status for its network.")

# ---------- reversals ----------

st.markdown("#### Pending revenue that may still be reversed")
st.caption("Advertisers can reject, refund or cancel a conversion for a while after it "
           "happens. Each brand's history says how often that happens and how long it "
           "usually takes.")
if outlook.empty:
    st.caption("No paid conversions yet.")
else:
    risk = pd.DataFrame({
        "Vertical": outlook["brand"].map(lambda b: w.vertical(rules[b].vertical)),
        "Brand": outlook["brand"],
        "Still at risk": outlook["at_risk"],
        "Conversions": outlook["at_risk_count"],
        "Reversal window": [f"{d} days" if measured else f"{d} days (standard)"
                            for d, measured in zip(outlook["window_days"],
                                                   outlook["window_measured"])],
        "Usually reversed": outlook["reversal_rate"].map(
            lambda r: "Not enough history yet" if pd.isna(r) else f"{r:.0%}"),
        "Expected to be reversed": outlook["expected_loss"],
        "Expected to keep": outlook["at_risk"] - outlook["expected_loss"].fillna(0),
    }).sort_values(["Vertical", "Still at risk"], ascending=[True, False])
    st.dataframe(risk, hide_index=True, width="stretch", column_config={
        "Still at risk": st.column_config.NumberColumn(
            format="dollar", help="Paid revenue still inside the brand's reversal window."),
        "Expected to be reversed": st.column_config.NumberColumn(format="dollar"),
        "Expected to keep": st.column_config.NumberColumn(format="dollar"),
        "Reversal window": st.column_config.TextColumn(
            help="How long after a conversion reversals still happen for this brand: 9 in "
                 "10 happen within it. Until a brand has enough reversals to measure, a "
                 "standard two weeks is used."),
    })

with st.expander("How these are calculated", icon=":material/info:"):
    st.markdown(
        "- **Likely month-end:** the revenue so far, plus every remaining day replayed "
        "from a random day of the brand's last four weeks. That's done 4,000 times; the "
        "middle result is the forecast, and 8 in 10 results fall inside the range.\n"
        "- A brand needs **two weeks of history** before it gets a forecast.\n"
        "- **Expected to be reversed:** revenue still inside a brand's reversal window, "
        "multiplied by how often its older conversions ended up reversed.\n"
        "- These are estimates from recent patterns. A launch, a promotion or a tracking "
        "problem will move the real number away from them.")
