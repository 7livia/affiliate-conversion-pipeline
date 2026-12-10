"""Read-only queries for the dashboard. Kept apart from the Streamlit page
so they can be tested on their own."""

import gzip
import os
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import pandas as pd
from sqlalchemy import create_engine, func, or_, select

from pipeline.adapters import clickwell, kestrel_email, partnerhive, referra
from pipeline.db import (Alert, Click, Conversion, Digest, Postback, RawReport, Run, RunRequest,
                         StatementLine)
from pipeline.engine.rules import load_rules

SOURCE_ORDER = ["partnerhive", "referra", "clickwell", "email", "tracker"]
PARSERS = {
    "partnerhive": partnerhive.parse,
    "referra": referra.parse,
    "clickwell": clickwell.parse,
    "email": kestrel_email.parse,
}
OK_STATUSES = ("succeeded", "unchanged", "reprocessed")


def get_engine(url: str | None = None, read_only: bool = True):
    """The dashboard reads through a read-only connection, so a bug here can
    never change the data. Its one exception is asking the worker for a run
    (request_run), which uses a separate, writable connection."""
    url = url or os.environ["DATABASE_URL"]
    if url.startswith("postgresql") and read_only:
        return create_engine(url, connect_args={
            "options": "-c default_transaction_read_only=on"})
    return create_engine(url)


def utc(value):
    """Some databases return times without their timezone; they're UTC."""
    if value is None or pd.isna(value):
        return None
    value = pd.Timestamp(value).to_pydatetime()
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def brand_verticals(rules_dir: str) -> dict[str, str]:
    try:
        return {brand: r.vertical for (_, brand), r in load_rules(rules_dir).items()}
    except Exception:
        return {}


def conversions(engine, start: date, end: date, verticals: dict[str, str]) -> pd.DataFrame:
    query = select(Conversion.source, Conversion.brand, Conversion.type,
                   Conversion.local_date, Conversion.revenue_usd).where(
        Conversion.local_date >= start, Conversion.local_date <= end)
    with engine.connect() as conn:
        df = pd.read_sql(query, conn)
    df["revenue_usd"] = pd.to_numeric(df["revenue_usd"]).fillna(0.0)
    df["local_date"] = pd.to_datetime(df["local_date"]).dt.date
    df["vertical"] = df["brand"].map(verticals).fillna("unknown")
    return df


def brand_table(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    counts = (df.pivot_table(index=["vertical", "brand", "source"], columns="type",
                             values="local_date", aggfunc="count", fill_value=0)
              .reindex(columns=["lead", "sale", "reversed", "ignored"], fill_value=0))
    paid = df[df["type"].isin(["lead", "sale"])]
    revenue = paid.groupby(["vertical", "brand", "source"])["revenue_usd"].sum()
    table = counts.join(revenue.rename("revenue_usd")).fillna({"revenue_usd": 0.0})
    return (table.reset_index()
            .rename(columns={"lead": "leads", "sale": "sales"})
            .sort_values("revenue_usd", ascending=False))


def daily(df: pd.DataFrame) -> pd.DataFrame:
    """Leads + sales and their revenue per day and vertical."""
    paid = df[df["type"].isin(["lead", "sale"])]
    return (paid.groupby(["local_date", "vertical"])
            .agg(conversions=("type", "count"), revenue_usd=("revenue_usd", "sum"))
            .reset_index())


def runs(engine, limit: int = 200) -> pd.DataFrame:
    query = (select(Run.id, Run.source, Run.status, Run.started_at, Run.finished_at,
                    Run.attempts, Run.rows_received, Run.error_kind, Run.error)
             .order_by(Run.id.desc()).limit(limit))
    with engine.connect() as conn:
        df = pd.read_sql(query, conn)
    for col in ("started_at", "finished_at"):
        df[col] = pd.to_datetime(df[col], utc=True)
    df["seconds"] = (df["finished_at"] - df["started_at"]).dt.total_seconds().round()
    return df


def source_health(engine, now: datetime | None = None) -> list[dict]:
    """One summary per source: its latest finished run, when it last
    collected successfully, and how many runs in a row have failed."""
    now = now or datetime.now(timezone.utc)
    summaries = []
    with engine.connect() as conn:
        for source in SOURCE_ORDER:
            recent = conn.execute(
                select(Run.status, Run.started_at, Run.finished_at, Run.attempts,
                       Run.error_kind, Run.error, Run.note)
                .where(Run.source == source).order_by(Run.id.desc()).limit(20)
            ).all()
            finished = [r for r in recent if r.status != "running"]
            last_ok = conn.scalar(
                select(func.max(Run.finished_at))
                .where(Run.source == source, Run.status.in_(OK_STATUSES)))
            failures_in_a_row = 0
            for r in finished:
                if r.status != "failed":
                    break
                failures_in_a_row += 1
            latest = finished[0] if finished else None
            summaries.append({
                "source": source,
                "running": bool(recent) and recent[0].status == "running",
                "status": latest.status if latest else None,
                "attempts": latest.attempts if latest else None,
                "error_kind": latest.error_kind if latest else None,
                "error": latest.error if latest else None,
                "last_ok": utc(last_ok),
                "note": latest.note if latest else None,
                "failures_in_a_row": failures_in_a_row,
            })
    return summaries


def brand_conversions(engine, brand: str, start: date, end: date) -> pd.DataFrame:
    query = (select(Conversion.id, Conversion.conversion_key, Conversion.type,
                    Conversion.event_time, Conversion.local_date, Conversion.revenue_usd,
                    Conversion.original_amount, Conversion.original_currency,
                    Conversion.click_id, Conversion.rule_applied)
             .where(Conversion.brand == brand, Conversion.local_date >= start,
                    Conversion.local_date <= end)
             .order_by(Conversion.event_time.desc()))
    with engine.connect() as conn:
        df = pd.read_sql(query, conn)
    df["event_time"] = pd.to_datetime(df["event_time"], utc=True)
    df["local_date"] = pd.to_datetime(df["local_date"]).dt.date
    df["revenue_usd"] = pd.to_numeric(df["revenue_usd"])
    return df


def brands(engine) -> list[str]:
    with engine.connect() as conn:
        return sorted(conn.scalars(select(Conversion.brand).distinct()).all())


def search(engine, text: str = "", brand: str | None = None,
           type_: str | None = None, limit: int = 200) -> pd.DataFrame:
    query = select(Conversion.id, Conversion.conversion_key, Conversion.brand,
                   Conversion.type, Conversion.local_date, Conversion.revenue_usd,
                   Conversion.click_id, Conversion.rule_applied)
    if text.strip():
        pattern = f"%{text.strip()}%"
        query = query.where(or_(Conversion.conversion_key.ilike(pattern),
                                Conversion.click_id.ilike(pattern)))
    if brand:
        query = query.where(Conversion.brand == brand)
    if type_:
        query = query.where(Conversion.type == type_)
    query = query.order_by(Conversion.event_time.desc()).limit(limit)
    with engine.connect() as conn:
        df = pd.read_sql(query, conn)
    df["revenue_usd"] = pd.to_numeric(df["revenue_usd"])
    return df


def conversion_detail(engine, conversion_id: int) -> dict:
    with engine.connect() as conn:
        c = conn.execute(select(Conversion).where(Conversion.id == conversion_id)).one()
        raw = conn.execute(select(RawReport.id, RawReport.run_id, RawReport.received_at,
                                  RawReport.content_type)
                           .where(RawReport.id == c.raw_report_id)).one()
    return {"conversion": c._asdict(), "raw_report": raw._asdict()}


def original_row(engine, raw_report_id: int, source: str, brand: str,
                 conversion_key: str) -> dict | None:
    """What the network actually reported for this conversion: re-read the
    stored raw report with the same adapter the pipeline used."""
    parse = PARSERS.get(source)
    if parse is None:
        return None
    with engine.connect() as conn:
        content = conn.scalar(select(RawReport.content).where(RawReport.id == raw_report_id))
    for row in parse(gzip.decompress(content)):
        if row.brand == brand and row.conversion_id == conversion_key:
            data = asdict(row)
            extra = data.pop("extra")
            data.update({f"extra.{k}": v for k, v in extra.items()})
            return {k: ("" if v is None else str(v)) for k, v in data.items()}
    return None


# ---------- manual runs ----------

OPEN_REQUESTS = ("pending", "queued", "started")


def last_inbox_read(engine, source: str = "email") -> dict | None:
    """The most recent mailbox pull that had something new, and what was
    made of every email in it (see kestrel_email.read_inbox)."""
    with engine.connect() as conn:
        row = conn.execute(select(RawReport.content, RawReport.received_at)
                           .where(RawReport.source == source)
                           .order_by(RawReport.id.desc()).limit(1)).first()
    if row is None:
        return None
    emails, _ = kestrel_email.read_inbox(gzip.decompress(row.content))
    for e in emails:
        e.pop("msg", None)
        sent = e["sent"]
        if isinstance(sent, str):
            try:
                sent = parsedate_to_datetime(sent)
            except (TypeError, ValueError):
                sent = None
        e["sent"] = sent.astimezone(timezone.utc) if sent and sent.tzinfo else None
    emails.sort(key=lambda e: e["sent"] or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True)
    return {"received_at": utc(row.received_at), "emails": emails}


def statement_check(engine, network: str, brand: str, month: date) -> dict | None:
    """A network's statement for `month` against what we counted for the
    brand. None when no statement has arrived. Statements are by UTC month.

    Only days we have collected are compared: if collection started partway
    through the month, earlier days are left out and `compared_from` says so.
    """
    start = datetime(month.year, month.month, 1, tzinfo=timezone.utc)
    end = datetime(month.year + month.month // 12, month.month % 12 + 1, 1, tzinfo=timezone.utc)
    with engine.connect() as conn:
        lines = pd.read_sql(select(StatementLine.conversion_key, StatementLine.event_time,
                                   StatementLine.payout, StatementLine.currency,
                                   StatementLine.received_at)
                            .where(StatementLine.network == network,
                                   StatementLine.brand == brand,
                                   StatementLine.month == month), conn)
        received = conn.scalar(select(func.max(StatementLine.received_at))
                               .where(StatementLine.network == network,
                                      StatementLine.month == month))
        if received is None:
            return None
        first = utc(conn.scalar(select(func.min(Conversion.event_time))
                                .where(Conversion.source == network)))
        ours = pd.read_sql(select(Conversion.id, Conversion.conversion_key,
                                  Conversion.event_time, Conversion.type,
                                  Conversion.rule_applied, Conversion.revenue_usd)
                           .where(Conversion.source == network, Conversion.brand == brand,
                                  Conversion.event_time >= start - timedelta(days=1),
                                  Conversion.event_time < end + timedelta(days=1)), conn)
    compared_from = max(start, first) if first else end
    for df in (lines, ours):
        if not df.empty:
            df["event_time"] = pd.to_datetime(df["event_time"], utc=True)
    lines = lines[lines["event_time"] >= compared_from] if not lines.empty else lines
    in_month = ((ours["event_time"] >= compared_from) & (ours["event_time"] < end)
                if not ours.empty else pd.Series(dtype=bool))
    counted = ours[in_month & ours["type"].isin(["lead", "sale"])] if not ours.empty else ours
    on_statement = set(lines["conversion_key"]) if not lines.empty else set()
    ours_by_key = ours.set_index("conversion_key") if not ours.empty else ours

    not_on_statement = counted[~counted["conversion_key"].isin(on_statement)] \
        if not counted.empty else counted
    rows = []
    for key in sorted(on_statement - set(counted.get("conversion_key", []))):
        if not ours.empty and key in ours_by_key.index:
            c = ours_by_key.loc[key]
            c = c.iloc[0] if isinstance(c, pd.DataFrame) else c
            why = f"We don't count it: {c['type']} ({c['rule_applied']})"
            conv_id = int(c["id"])
        else:
            why, conv_id = "We haven't collected it", None
        rows.append({"conversion_key": key, "issue": "On the statement, not counted by us",
                     "detail": why, "revenue_usd": None, "id": conv_id})
    for c in not_on_statement.itertuples():
        rows.append({"conversion_key": c.conversion_key,
                     "issue": "Counted by us, missing from the statement",
                     "detail": "Ask the network to add it", "revenue_usd": c.revenue_usd,
                     "id": int(c.id)})
    payout_by_currency = (lines.groupby("currency")["payout"].sum().to_dict()
                          if not lines.empty else {})
    return {"received_at": utc(received), "compared_from": compared_from,
            "month_start": start, "statement_count": len(lines),
            "statement_payout": payout_by_currency, "our_count": len(counted),
            "our_revenue": float(counted["revenue_usd"].sum()) if not counted.empty else 0.0,
            "differences": pd.DataFrame(rows, columns=["conversion_key", "issue", "detail",
                                                       "revenue_usd", "id"])}


def open_requests(engine) -> set[tuple[str, str]]:
    """(source, action) pairs that are waiting or running right now."""
    with engine.connect() as conn:
        return set(conn.execute(select(RunRequest.source, RunRequest.action)
                                .where(RunRequest.status.in_(OPEN_REQUESTS))).all())


def request_run(write_engine, source: str, action: str = "run",
                requested_by: str = "dashboard", days: int | None = None) -> bool:
    """Ask the worker to run (or recalculate) a source now. Returns False if
    the same thing is already waiting or running, so a double click
    doesn't queue it twice. The only write the dashboard ever makes."""
    if action not in ("run", "reprocess", "digest"):
        raise ValueError(action)
    with write_engine.begin() as conn:
        exists = conn.scalar(select(RunRequest.id).where(
            RunRequest.source == source, RunRequest.action == action,
            RunRequest.status.in_(OPEN_REQUESTS)).limit(1))
        if exists:
            return False
        conn.execute(RunRequest.__table__.insert().values(
            source=source, action=action, status="pending", days=days,
            requested_by=requested_by, requested_at=datetime.now(timezone.utc)))
    return True


def requests(engine, limit: int = 30) -> pd.DataFrame:
    query = (select(RunRequest.id, RunRequest.source, RunRequest.action,
                    RunRequest.status, RunRequest.requested_by, RunRequest.requested_at,
                    RunRequest.days, RunRequest.started_at,
                    RunRequest.finished_at, RunRequest.note, RunRequest.run_id,
                    Run.status.label("run_status"), Run.error_kind, Run.rows_received)
             .outerjoin(Run, Run.id == RunRequest.run_id)
             .order_by(RunRequest.id.desc()).limit(limit))
    with engine.connect() as conn:
        df = pd.read_sql(query, conn)
    for col in ("requested_at", "started_at", "finished_at"):
        df[col] = pd.to_datetime(df[col], utc=True)
    return df


# ---------- tracking and reconciliation ----------

PAID = ("lead", "sale")


def _since(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)


def click_coverage(engine):
    """(earliest, latest) click time we have, or (None, None)."""
    with engine.connect() as conn:
        lo, hi = conn.execute(select(func.min(Click.clicked_at), func.max(Click.clicked_at))).one()
    return utc(lo), utc(hi)


def click_rates(engine, start: date, end: date, baseline_days: int = 30) -> pd.DataFrame:
    """Per brand: clicks and paid conversions in the period, and the usual
    rate over the `baseline_days` before it."""
    base_start = start - timedelta(days=baseline_days)
    with engine.connect() as conn:
        clicks = pd.read_sql(select(Click.brand, Click.clicked_at)
                             .where(Click.clicked_at >= _since(base_start),
                                    Click.clicked_at < _since(end + timedelta(days=1))), conn)
        convs = pd.read_sql(select(Conversion.brand, Conversion.local_date)
                            .where(Conversion.type.in_(PAID),
                                   Conversion.local_date >= base_start,
                                   Conversion.local_date <= end), conn)
        # The baseline can only use days we hold conversions for: networks only
        # export recent weeks, while the tracker keeps clicks for longer.
        history_from = dict(conn.execute(select(Conversion.brand, func.min(Conversion.local_date))
                                         .group_by(Conversion.brand)).all())
    clicks["day"] = pd.to_datetime(clicks["clicked_at"], utc=True).dt.date
    convs["day"] = pd.to_datetime(convs["local_date"]).dt.date

    def tally(df, lo, hi):
        return df[(df["day"] >= lo) & (df["day"] <= hi)].groupby("brand").size()

    def baseline(df):
        parts = []
        for brand, first in history_from.items():
            first = pd.Timestamp(first).date()
            lo = max(base_start, first)
            if (start - lo).days >= 7:      # at least a week of history to compare with
                part = df[(df["brand"] == brand) & (df["day"] >= lo) & (df["day"] < start)]
                parts.append(part)
        return (pd.concat(parts) if parts else df.iloc[0:0]).groupby("brand").size()

    out = pd.DataFrame({
        "clicks": tally(clicks, start, end),
        "conversions": tally(convs, start, end),
        "base_clicks": baseline(clicks),
        "base_conversions": baseline(convs),
    }).fillna(0).astype(int)
    out["rate"] = out["conversions"] / out["clicks"].where(out["clicks"] > 0)
    out["usual_rate"] = out["base_conversions"] / out["base_clicks"].where(out["base_clicks"] > 0)
    out["low"] = ((out["clicks"] >= 50) & out["usual_rate"].notna()
                  & (out["rate"].fillna(0) < 0.5 * out["usual_rate"]))
    return out.reset_index(names="brand")


def missing_from_tracker(engine, start: date, end: date, prefixes: dict[str, str]) -> pd.DataFrame:
    """Our conversions (by click ID prefix) whose click the tracker never
    recorded. Only conversions the collected clicks could cover are checked."""
    earliest, _ = click_coverage(engine)
    if earliest is None:
        return pd.DataFrame()
    covered_from = max(start, (earliest + timedelta(days=3)).date())
    with engine.connect() as conn:
        df = pd.read_sql(
            select(Conversion.id, Conversion.brand, Conversion.conversion_key,
                   Conversion.type, Conversion.click_id, Conversion.local_date)
            .outerjoin(Click, Click.click_id == Conversion.click_id)
            .where(Click.click_id.is_(None), Conversion.click_id.is_not(None),
                   Conversion.type.in_(["lead", "sale", "reversed"]),
                   Conversion.local_date >= covered_from, Conversion.local_date <= end)
            .order_by(Conversion.event_time.desc()), conn)
        # A boolean Series, not a plain list: an empty list would select zero
        # *columns* and lose the table's shape (this crashed on quiet days).
        ours = pd.Series([c.startswith(prefixes.get(b, "\x00"))
                          for b, c in zip(df["brand"], df["click_id"])],
                         index=df.index, dtype=bool)
        df = df[ours]
        full = []
        for cid in df["click_id"]:
            match = conn.scalar(select(Click.click_id).where(Click.click_id.like(f"{cid}%"))
                                .limit(1)) if len(cid) >= 6 else None
            full.append(match)
    df = df.assign(full_click=full)
    return df


def postbacks(engine, start: date, end: date) -> pd.DataFrame:
    with engine.connect() as conn:
        df = pd.read_sql(
            select(Postback.id, Postback.event, Postback.status, Postback.attempts,
                   Postback.note, Postback.response, Postback.payout_usd, Postback.sent_at,
                   Postback.next_attempt_at, Conversion.brand, Conversion.conversion_key,
                   Conversion.id.label("conversion_id"))
            .join(Conversion, Conversion.id == Postback.conversion_id)
            .where(Conversion.local_date >= start, Conversion.local_date <= end)
            .order_by(Postback.id.desc()), conn)
    return df


def revenue_by_traffic(engine, start: date, end: date) -> pd.DataFrame:
    with engine.connect() as conn:
        df = pd.read_sql(
            select(Conversion.brand, Conversion.revenue_usd, Click.traffic_source)
            .outerjoin(Click, Click.click_id == Conversion.click_id)
            .where(Conversion.type.in_(PAID), Conversion.local_date >= start,
                   Conversion.local_date <= end), conn)
    df["revenue_usd"] = pd.to_numeric(df["revenue_usd"]).fillna(0.0)
    df["traffic_source"] = df["traffic_source"].fillna("Not in tracker")
    return df


def offline_conversions(engine, start: date, end: date, platform: str,
                        brands: list[str] | None = None) -> str:
    """Paid conversions in the upload format for Google Ads or Microsoft
    Advertising, so their bidding learns which clicks converted."""
    column = Click.gclid if platform == "google" else Click.msclkid
    header = "Google Click ID" if platform == "google" else "Microsoft Click ID"
    with engine.connect() as conn:
        rows = conn.execute(
            select(column, Conversion.brand, Conversion.type, Conversion.event_time,
                   Conversion.revenue_usd)
            .join(Click, Click.click_id == Conversion.click_id)
            .where(Conversion.type.in_(PAID), column.is_not(None),
                   Conversion.local_date >= start, Conversion.local_date <= end,
                   *([Conversion.brand.in_(brands)] if brands is not None else []))
            .order_by(Conversion.event_time)).all()
    lines = ["Parameters:TimeZone=+0000",
             f"{header},Conversion Name,Conversion Time,Conversion Value,Conversion Currency"]
    for click_ref, brand, type_, when, revenue in rows:
        name = f"{brand} - {'Lead' if type_ == 'lead' else 'Sale'}".replace(",", "")
        lines.append(f"{click_ref},{name},{utc(when):%Y-%m-%d %H:%M:%S},"
                     f"{float(revenue or 0):.2f},USD")
    return "\n".join(lines) + "\n"


def conversion_tracking(engine, conversion_id: int, click_id: str | None) -> dict:
    with engine.connect() as conn:
        click = (conn.execute(select(Click).where(Click.click_id == click_id)).first()
                 if click_id else None)
        pbs = conn.execute(select(Postback).where(Postback.conversion_id == conversion_id)
                           .order_by(Postback.id)).all()
    return {"click": click._asdict() if click else None,
            "postbacks": [p._asdict() for p in pbs]}


# ---------- alerts and digests ----------

def alerts(engine, since: date) -> pd.DataFrame:
    with engine.connect() as conn:
        df = pd.read_sql(select(Alert.kind, Alert.subject, Alert.day, Alert.severity,
                                Alert.message)
                         .where(Alert.day >= since, Alert.kind != "network")
                         .order_by(Alert.day.desc(), Alert.severity.desc()), conn)
    df["day"] = pd.to_datetime(df["day"]).dt.date
    return df


def last_digest(engine) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(select(Digest).order_by(Digest.id.desc()).limit(1)).first()
    return row._asdict() if row else None


def coverage(engine) -> pd.DataFrame:
    """Per network: the earliest and latest day we hold conversions for."""
    with engine.connect() as conn:
        df = pd.read_sql(select(Conversion.source, func.min(Conversion.local_date).label("first"),
                                func.max(Conversion.local_date).label("last"))
                         .group_by(Conversion.source), conn)
    for col in ("first", "last"):
        df[col] = pd.to_datetime(df[col]).dt.date
    return df
