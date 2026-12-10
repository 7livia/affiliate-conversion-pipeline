"""One brand: how it's counted, its days and its conversions."""

from datetime import timedelta

import streamlit as st

from dashboard import ui
from dashboard import wording as w

st.title("Brands")
rules = ui.all_rules()
if not rules:
    st.info("No brands are set up yet.")
    st.stop()

names = sorted(ui.focus_brands(), key=lambda b: (w.vertical(rules[b].vertical), b))
if st.session_state.get("brand") not in names:
    st.session_state["brand"] = names[0]
pick, _ = st.columns([1, 2])
brand = pick.selectbox("Brand", names, key="brand",
                       format_func=lambda b: f"{b}  ·  {w.vertical(rules[b].vertical)}")
r = rules[brand]
st.header(brand, divider="gray")
st.caption(f"{w.vertical(r.vertical)} · collected from {w.network(r.source)} · "
           f"days counted in {w.city(r.timezone)} time")
ui.freshness_banner(only_network=r.source)

with st.expander(f"How we count {brand}", icon=":material/rule:"):
    st.markdown("\n".join(f"- {line}" for line in w.how_we_count(r)))

# Last month against the network's statement (brands that email their own
# reports have no network statement).
if r.source in ui.SOURCES and r.source != "email":
    month = (ui.now().date().replace(day=1) - timedelta(days=1)).replace(day=1)
    check = ui.load_statement_check(r.source, brand, month)
    if check is None:
        title = f"{month:%B} statement from {w.network(r.source)}: not received yet"
    else:
        diffs = check["differences"]
        missing = diffs[diffs["issue"].str.startswith("Counted by us")]
        extra = diffs[~diffs["issue"].str.startswith("Counted by us")]
        if diffs.empty:
            title = f"{month:%B} statement from {w.network(r.source)}: matches what we counted"
        else:
            parts = []
            if len(missing):
                parts.append(f"{len(missing)} missing")
            if len(extra):
                parts.append(f"{len(extra)} we don't count")
            title = f"{month:%B} statement from {w.network(r.source)}: {', '.join(parts)}"
    with st.expander(title, icon=":material/receipt_long:"):
        if check is None:
            st.caption("Networks email last month's statement on the 1st. It's read from "
                        "the reports inbox each morning.")
        else:
            pay = ", ".join(f"{amount:,.2f} {cur}" for cur, amount
                            in sorted(check["statement_payout"].items())) or "nothing"
            st.markdown(
                f"The statement (received {w.moment(check['received_at'])} UTC) lists "
                f"**{check['statement_count']}** conversions, paying {pay}. We counted "
                f"**{check['our_count']}**, worth **{w.money(check['our_revenue'])}**.")
            if check["compared_from"] > check["month_start"]:
                st.caption(f"Compared from {w.day(check['compared_from'])}: collection "
                           "started then. To compare the whole month, collect further "
                           "back on Run & recalculate.")
            if diffs.empty:
                st.success("Every conversion matches.", icon=":material/check_circle:")
            if len(missing):
                chase = missing["revenue_usd"].fillna(0).sum()
                one = len(missing) == 1
                st.warning(f"**{len(missing)} conversion{'' if one else 's'} we counted "
                           f"{'is' if one else 'are'}n't on the statement**, worth "
                           f"{w.money(chase)}. Ask {w.network(r.source)} to add "
                           f"{'it' if one else 'them'} before payment.",
                           icon=":material/priority_high:")
                st.dataframe(missing[["conversion_key", "revenue_usd"]].rename(columns={
                    "conversion_key": "Conversion", "revenue_usd": "Our revenue"}),
                    hide_index=True, width="content", column_config={"Our revenue":
                                                    st.column_config.NumberColumn(format="dollar")})
            if len(extra):
                reasons = (extra["detail"].str.replace("We don't count it: ", "", regex=False)
                           .str.replace(r"^\w+ \((\w+: )?(.*?)( of .*)?\)$", r"\2", regex=True)
                           .value_counts())
                lines = "\n".join(f"- {n} × {reason}" for reason, n in reasons.items())
                st.markdown(f"**{len(extra)} on the statement that our rules don't count.** "
                            f"{w.network(r.source)} paid them, so they may be clawed back "
                            f"later:\n{lines}")

_, start, end = ui.period_picker("brand", default="Last 7 days")
df = ui.load_brand(brand, start, end)
paid_types = {rule.then for rule in r.rules if rule.revenue}
st.subheader(ui.describe(start, end))
ui.metric_row(ui.counts(df), tiles=[t for t, k in (("leads", "lead"), ("sales", "sale"))
                                    if k in paid_types] + ["revenue", "reversed"])
if df.empty:
    st.info("No conversions for this brand in this period.")
    st.stop()

if (end - start).days >= 1:
    by_day = (df.pivot_table(index="local_date", columns="type", values="id",
                             aggfunc="count", fill_value=0)
              .reindex(columns=["lead", "sale", "reversed", "ignored"], fill_value=0))
    paid = df[df["type"].isin(["lead", "sale"])].groupby("local_date")["revenue_usd"].sum()
    by_day = by_day.join(paid.rename("Revenue")).fillna({"Revenue": 0.0})
    by_day = by_day.sort_index(ascending=False).reset_index()
    by_day["local_date"] = by_day["local_date"].map(w.day)
    by_day = by_day.rename(columns={"local_date": "Day", "lead": "Paid leads",
                                    "sale": "Paid sales", "reversed": "Reversed",
                                    "ignored": "Not counted"})
    # A brand that only pays for sales doesn't need an always-zero leads column.
    by_day = by_day[[c for c in by_day.columns
                     if c not in ("Paid leads", "Paid sales") or by_day[c].any()]]
    st.markdown("**Day by day**")
    st.dataframe(by_day, hide_index=True, width="stretch",
                 column_config={"Revenue": st.column_config.NumberColumn(format="dollar")})

st.markdown("**Conversions**")
show = st.segmented_control("Show", ["All", "Paid", "Reversed", "Not counted"],
                            default="All", key="brand_show", label_visibility="collapsed")
wanted = {"All": None, "Paid": ["lead", "sale"], "Reversed": ["reversed"],
          "Not counted": ["ignored"]}.get(show or "All")
shown = df if wanted is None else df[df["type"].isin(wanted)]
if shown.empty:
    st.caption("None in this period.")
    st.stop()
picked, table = ui.conversions_table(shown, r, key="brand_list")
left, right = st.columns([3, 1])
left.caption("Click a conversion to see its full story.")
with right:
    ui.csv_button(table, f"{brand.lower().replace(' ', '-')}-{start}-to-{end}", "brand_csv")
if picked:
    ui.show_conversion(picked)
