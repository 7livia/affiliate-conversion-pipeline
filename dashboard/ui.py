"""Building blocks shared by the dashboard's pages: cached data, the
freshness banner, period picker, metric tiles, charts, and the
"one conversion, explained" card."""

import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from dashboard import data
from dashboard import wording as w
from pipeline.engine.rules import load_rules
from pipeline.settings import stale_after

RULES_DIR = os.environ.get("RULES_DIR", "rules")
VERTICAL_COLORS = {"Language apps": "#8b5cf6", "Meal kits": "#14b8a6", "Solar": "#f59e0b"}
OTHER_COLORS = ["#3b82f6", "#ec4899", "#64748b"]
PERIODS = ["Yesterday", "Today so far", "Last 7 days", "This month", "Custom"]
SOURCES = ["partnerhive", "referra", "clickwell", "email"]   # the conversion networks
TRACKER = "tracker"


# ---------- data, cached so pages stay fast ----------

@st.cache_resource
def engine():
    return data.get_engine()


@st.cache_data(ttl=60)
def all_rules() -> dict:
    """Brand name -> its rules (from the rules folder)."""
    try:
        return {brand: r for (_, brand), r in load_rules(RULES_DIR).items()}
    except Exception:
        return {}


@st.cache_data(ttl=60)
def load_conversions(start, end):
    verticals = {b: r.vertical for b, r in all_rules().items()}
    df = data.conversions(engine(), start, end, verticals)
    df["vertical"] = df["vertical"].map(w.vertical)
    return df


@st.cache_data(ttl=60)
def load_brand(brand, start, end):
    return data.brand_conversions(engine(), brand, start, end)


@st.cache_data(ttl=30)
def load_health():
    return data.source_health(engine())


@st.cache_data(ttl=300)
def load_statement_check(network, brand, month):
    return data.statement_check(engine(), network, brand, month)


@st.cache_data(ttl=60)
def load_inbox():
    return data.last_inbox_read(engine())


@st.cache_data(ttl=30)
def load_runs():
    return data.runs(engine())


def now():
    return datetime.now(timezone.utc)


def brands_by_network() -> dict[str, list[str]]:
    out = {}
    for brand, r in sorted(all_rules().items()):
        out.setdefault(r.source, []).append(brand)
    return out


# ---------- shared pieces ----------

def stale_networks(health):
    """Networks whose numbers may be behind: no good update for 3 check
    intervals (a day and a bit for the daily inbox), or 3 failed checks in a row."""
    out = []
    for s in health:
        if s["status"] is None:
            continue
        limit = stale_after(s["source"])
        if (s["last_ok"] is None or now() - s["last_ok"] > limit
                or s["failures_in_a_row"] >= 3):
            out.append(s)
    return out


def freshness_banner(only_network: str | None = None):
    """Tell the reader whether they can trust the numbers right now."""
    relevant = focus_networks() | {TRACKER}
    health = [s for s in load_health()
              if (only_network is None and s["source"] in relevant)
              or s["source"] == only_network]
    if all(s["status"] is None for s in health):
        st.info("No data has been collected yet. The first numbers appear a few "
                "minutes after the system starts.", icon=":material/hourglass_top:")
        return
    behind = stale_networks(health)
    by_network = brands_by_network()
    for s in behind:
        brands = [b for b in by_network.get(s["source"], []) if b in focus_brands()]
        affected = (" Click data and postbacks may be behind." if s["source"] == TRACKER
                    else f" Numbers for {w.joined(brands)} may be incomplete." if brands else "")
        when = (f"last updated {w.ago(s['last_ok'], now())}" if s["last_ok"]
                else "hasn't delivered any data yet")
        st.warning(f"**{w.network(s['source'])}** {when}.{affected}",
                   icon=":material/warning:")
    if behind:
        st.page_link("views/status.py", label="See why, or run it again",
                     icon=":material/arrow_forward:")
    if not behind:
        latest = max((s["last_ok"] for s in health if s["last_ok"]), default=None)
        st.markdown(f":green[:material/check_circle:] Up to date · last updated "
                    f"{w.ago(latest, now())}")


def period_picker(key: str, default: str = "Yesterday"):
    choice = st.segmented_control("Period", PERIODS, default=default,
                                  key=f"{key}_period", label_visibility="collapsed")
    choice = choice or default  # clicking the selected option again clears it
    today = date.today()
    if choice == "Yesterday":
        start = end = today - timedelta(days=1)
    elif choice == "Today so far":
        start = end = today
    elif choice == "Last 7 days":
        start, end = today - timedelta(days=6), today
    elif choice == "This month":
        start, end = today.replace(day=1), today
    else:
        picked = st.date_input("Dates", value=(today - timedelta(days=13), today),
                               key=f"{key}_dates", format="DD/MM/YYYY")
        start, end = (picked if isinstance(picked, tuple) and len(picked) == 2
                      else (picked, picked))
    return choice, start, end


def describe(start: date, end: date) -> str:
    if start == end:
        return w.day(start, with_year=start.year != date.today().year)
    return f"{w.day(start)} – {w.day(end, with_year=end.year != date.today().year)}"


def counts(df) -> dict:
    paid = df[df["type"].isin(["lead", "sale"])]
    return {"leads": int((df["type"] == "lead").sum()),
            "sales": int((df["type"] == "sale").sum()),
            "revenue": float(paid["revenue_usd"].sum()),
            "reversed": int((df["type"] == "reversed").sum())}


def metric_row(current: dict, previous: dict | None = None,
               tiles=("leads", "sales", "revenue", "reversed")):
    def delta(key, as_money=False):
        if previous is None:
            return None
        d = current[key] - previous[key]
        if d == 0:
            return "no change"
        sign = "+" if d > 0 else "-"
        return f"{sign}${abs(d):,.0f}" if as_money else f"{sign}{abs(d)}"

    def color(text, normal="normal"):
        return "off" if text in (None, "no change") else normal

    cols = iter(st.columns(4))
    if "leads" in tiles:
        d = delta("leads")
        next(cols).metric("Paid leads", current["leads"], d, delta_color=color(d))
    if "sales" in tiles:
        d = delta("sales")
        next(cols).metric("Paid sales", current["sales"], d, delta_color=color(d))
    d = delta("revenue", as_money=True)
    next(cols).metric("Revenue", w.money(current["revenue"]), d, delta_color=color(d))
    d = delta("reversed")
    next(cols).metric("Reversed", current["reversed"], d, delta_color=color(d, "inverse"),
                      help="Conversions that were paid, then rejected, refunded or cancelled.")


def colors_for(columns) -> list[str]:
    spare = iter(OTHER_COLORS * 3)
    return [VERTICAL_COLORS.get(c) or next(spare) for c in columns]


def trend_charts(df):
    paid = df[df["type"].isin(["lead", "sale"])]
    if paid.empty:
        return
    revenue = paid.pivot_table(index="local_date", columns="vertical",
                               values="revenue_usd", aggfunc="sum", fill_value=0)
    conversions = paid.pivot_table(index="local_date", columns="vertical",
                                   values="type", aggfunc="count", fill_value=0)
    for table in (revenue, conversions):
        table.index = pd.to_datetime(table.index)
    left, right = st.columns(2)
    with left:
        st.markdown("**Revenue per day**")
        st.bar_chart(revenue, color=colors_for(revenue.columns), x_label="",
                     y_label="USD", height=260)
    with right:
        st.markdown("**Paid leads and sales per day**")
        st.bar_chart(conversions, color=colors_for(conversions.columns), x_label="",
                     y_label="", height=260)


def csv_button(df: pd.DataFrame, name: str, key: str):
    st.download_button(":material/download: Download for Excel",
                       df.to_csv(index=False).encode("utf-8-sig"),
                       file_name=f"{name}.csv", mime="text/csv", key=key)


# ---------- one conversion, explained ----------

def show_conversion(conversion_id: int):
    detail = data.conversion_detail(engine(), conversion_id)
    c, raw = detail["conversion"], detail["raw_report"]
    rules = all_rules().get(c["brand"])
    tz = ZoneInfo(rules.timezone) if rules else timezone.utc
    when = data.utc(c["event_time"]).astimezone(tz)

    with st.container(border=True):
        st.subheader(f"{c['brand']} · {c['conversion_key']}")
        revenue = w.money(c["revenue_usd"]) if c["revenue_usd"] is not None else "—"
        if c["original_currency"] and c["original_currency"] != "USD" and c["revenue_usd"]:
            revenue += f"  ({w.money(c['original_amount'], c['original_currency'])})"
        cols = st.columns(3)
        cols[0].metric("Result", w.result(c["type"]))
        cols[1].metric("Revenue", revenue)
        cols[2].metric("Counted on", w.day(c["local_date"], with_year=True))

        st.info(w.explain(c["rule_applied"], c["type"], rules), icon=":material/lightbulb:")
        st.caption(f"Happened {w.moment(when)}, {w.city(str(tz))} time."
                   + (f" Click ID {c['click_id']}." if c["click_id"] else " No click ID."))

        left, right = st.columns(2)
        with left:
            st.markdown(f"**What {c['brand']} reported**")
            original = data.original_row(engine(), raw["id"], c["source"], c["brand"],
                                         c["conversion_key"])
            if original:
                shown = w.reported(original)
                st.dataframe(pd.DataFrame(shown, columns=["", "Value"]),
                             hide_index=True, width="stretch")
            st.caption(f"Collected from {w.network(c['source'])} on "
                       f"{w.moment(data.utc(raw['received_at']))} UTC.")
        with right:
            st.markdown("**What happened to it**")
            steps = []
            for h in c["history"] or []:
                amount = ("" if h.get("revenue_usd") in (None, "None")
                          else f", {w.money(h['revenue_usd'])}")
                until = datetime.fromisoformat(h["until"])
                steps.append(f"- **{w.result(h['type'])}**{amount}: "
                             f"{w.explain(h['rule_applied'], h['type'], rules)} "
                             f"*(until {w.moment(until)} UTC)*")
            steps.append(f"- **Now: {w.result(c['type'])}**"
                         + ("" if c["revenue_usd"] is None else f", {w.money(c['revenue_usd'])}"))
            st.markdown("\n".join(steps))
            if not c["history"]:
                st.caption("It hasn't changed since it was first collected.")

        st.markdown("**Click and tracker**")
        tracking = data.conversion_tracking(engine(), c["id"], c["click_id"])
        lines = []
        click = tracking["click"]
        if click:
            lines.append(f"- Clicked {w.moment(data.utc(click['clicked_at']).astimezone(tz))} "
                         f"from **{click['traffic_source']}** · {click['campaign']} · "
                         f"{click['device']}")
        elif c["click_id"] and rules and c["click_id"].startswith(rules.click_ids.ours_prefix):
            lines.append("- The tracker has no click with this ID. See *Tracking* for "
                         "conversions like this.")
        elif not c["click_id"]:
            lines.append("- No click ID was reported, so it can't be matched to a click.")
        lines += [f"- {w.postback_line(pb)}" for pb in tracking["postbacks"]]
        if c["type"] in ("lead", "sale") and not tracking["postbacks"] and click:
            lines.append("- The postback to the tracker will be sent within a minute.")
        st.markdown("\n".join(lines) if lines else "- Nothing to report to the tracker.")

        with st.expander("Technical details"):
            st.markdown(f"- Conversion ID: `{c['conversion_key']}`\n"
                        f"- Decision as recorded: `{c['rule_applied']}`\n"
                        f"- Raw report #{raw['id']}, from collection run #{raw['run_id']}\n"
                        f"- Time in UTC: {data.utc(c['event_time']):%Y-%m-%d %H:%M}")


def conversions_table(df: pd.DataFrame, rules, key: str):
    """A clickable list of conversions. Returns (id of the clicked one, table)."""
    tz = ZoneInfo(rules.timezone) if rules else timezone.utc
    table = pd.DataFrame({
        "When": df["event_time"].dt.tz_convert(tz).map(w.moment),
        "Result": df["type"].map(w.result),
        "Revenue": df["revenue_usd"],
        "Why": [w.explain(r, t, rules) for r, t in zip(df["rule_applied"], df["type"])],
        "Click ID": df["click_id"].fillna("—"),
        "ID": df["conversion_key"],
    })
    event = st.dataframe(
        table, hide_index=True, width="stretch", key=key,
        on_select="rerun", selection_mode="single-row",
        column_config={"Revenue": st.column_config.NumberColumn(format="dollar"),
                       "Why": st.column_config.TextColumn(width="large")})
    rows = event.selection.rows if event else []
    return (int(df.iloc[rows[0]]["id"]) if rows else None), table


# ---------- manual runs ----------

@st.cache_resource
def writer():
    """The dashboard's only writable connection, used solely to ask the
    worker for a run (see data.request_run)."""
    return data.get_engine(read_only=False)


def busy_requests() -> set[tuple[str, str]]:
    return data.open_requests(engine())


def request(source: str, action: str = "run"):
    if data.request_run(writer(), source, action):
        st.toast(f"{w.request_what(source, action)}: requested. The worker starts "
                 f"it within a few seconds.", icon=":material/schedule:")
    else:
        st.toast("That's already requested and will start shortly.",
                 icon=":material/info:")
    st.cache_data.clear()


# ---------- forecasts and alerts ----------

@st.cache_data(ttl=300)
def load_insights(today: date):
    """Conversions and daily totals with enough history for forecasting."""
    from pipeline import insights
    with engine().connect() as conn:
        conversions = insights.load_conversions(conn, today - timedelta(days=90), today)
    days = insights.daily(conversions, today - timedelta(days=90), today)
    return conversions, days


@st.cache_data(ttl=60)
def load_alerts(since: date):
    return data.alerts(engine(), since)


# ---------- who's looking: the Viewing filter ----------

ALL = "all"


def focus_options() -> list[str]:
    """'all', then each vertical ('v:solar'), then each brand ('b:Forkful')."""
    rules = all_rules()
    verticals = sorted({r.vertical for r in rules.values()}, key=w.vertical)
    out = [ALL]
    for v in verticals:
        out.append(f"v:{v}")
        out += [f"b:{b}" for b in sorted(b for b, r in rules.items() if r.vertical == v)]
    return out


def focus_label(option: str) -> str:
    if option == ALL:
        return "All brands"
    kind, name = option.split(":", 1)
    # An em space indents brands under their vertical (plain spaces collapse).
    return f"{w.vertical(name)} (all brands)" if kind == "v" else f"\u2003{name}"


def focus() -> str:
    value = st.session_state.get("focus", ALL)
    return value if value in focus_options() else ALL


def focus_brands() -> list[str]:
    """The brands the current viewer is looking at."""
    rules, value = all_rules(), focus()
    if value == ALL:
        return sorted(rules)
    kind, name = value.split(":", 1)
    if kind == "v":
        return sorted(b for b, r in rules.items() if r.vertical == name)
    return [name] if name in rules else sorted(rules)


def focus_caption():
    """A small reminder of what's being shown, on pages the filter affects."""
    if focus() != ALL:
        st.caption(f":material/filter_alt: Showing **{focus_label(focus()).strip()}**. "
                   f"Change it under *Viewing* in the sidebar.")


def focus_networks() -> set[str]:
    rules = all_rules()
    return {rules[b].source for b in focus_brands() if b in rules}
