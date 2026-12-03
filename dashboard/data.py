"""Read-only queries for the dashboard. Kept apart from the Streamlit page
so they can be tested on their own."""

import gzip
import os
from dataclasses import asdict
from datetime import date, datetime, timezone

import pandas as pd
from sqlalchemy import create_engine, func, or_, select

from pipeline.adapters import clickwell, kestrel_email, partnerhive, referra
from pipeline.db import Conversion, RawReport, Run
from pipeline.engine.rules import load_rules

SOURCE_ORDER = ["partnerhive", "referra", "clickwell", "email"]
PARSERS = {
    "partnerhive": partnerhive.parse,
    "referra": referra.parse,
    "clickwell": clickwell.parse,
    "email": kestrel_email.parse,
}
OK_STATUSES = ("succeeded", "unchanged", "reprocessed")


def get_engine(url: str | None = None):
    url = url or os.environ["DATABASE_URL"]
    if url.startswith("postgresql"):
        # The dashboard only ever reads. Making every transaction read-only
        # means a bug here can never change the data.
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
                       Run.error_kind, Run.error)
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
                "failures_in_a_row": failures_in_a_row,
            })
    return summaries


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
