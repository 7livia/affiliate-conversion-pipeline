"""Database tables and connection setup."""

import os
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    text,
    JSON,
    Date,
    DateTime,
    ForeignKey,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)


class Base(DeclarativeBase):
    pass


class Run(Base):
    """One collection attempt from one source."""

    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50), index=True)
    # running | succeeded | unchanged | failed
    status: Mapped[str] = mapped_column(String(20), default="running")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rows_received: Mapped[int | None]
    # How many tries the collection took (retries after temporary errors)
    attempts: Mapped[int | None]
    # temporary | permanent | unexpected (a bug in our own code)
    error_kind: Mapped[str | None] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(Text)
    # Anything worth knowing about a run that worked, e.g. brands it reported
    # that have no rules file yet (so their conversions weren't counted).
    note: Mapped[str | None] = mapped_column(Text)

    raw_reports: Mapped[list["RawReport"]] = relationship(back_populates="run")


class Click(Base):
    """A click our sites sent to an advertiser, as recorded by the tracker."""

    __tablename__ = "clicks"

    click_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    brand: Mapped[str] = mapped_column(String(100), index=True)
    clicked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    traffic_source: Mapped[str] = mapped_column(String(20))      # Google | Bing
    gclid: Mapped[str | None] = mapped_column(String(200))
    msclkid: Mapped[str | None] = mapped_column(String(200))
    campaign: Mapped[str | None] = mapped_column(String(200))
    landing_page: Mapped[str | None] = mapped_column(String(200))
    device: Mapped[str | None] = mapped_column(String(20))


class Postback(Base):
    """Telling the tracker that a click converted (or that it was reversed)."""

    __tablename__ = "postbacks"
    __table_args__ = (UniqueConstraint("conversion_id", "event", name="uq_postback"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    conversion_id: Mapped[int] = mapped_column(ForeignKey("conversions.id"), index=True)
    event: Mapped[str] = mapped_column(String(20))               # lead | sale | reversal
    payout_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # pending -> sent | failed; skipped when there's nothing to send
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    response: Mapped[str | None] = mapped_column(String(50))     # ok | duplicate | ...
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Alert(Base):
    """Something an account manager should know about: an unusual day for a
    brand, or a network that has stopped updating."""

    __tablename__ = "alerts"
    __table_args__ = (UniqueConstraint("kind", "subject", "day", name="uq_alert"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))        # none | low | high | reversals | network
    subject: Mapped[str] = mapped_column(String(100))    # a brand, or a network
    day: Mapped[date] = mapped_column(Date, index=True)
    severity: Mapped[str] = mapped_column(String(20))    # info | warning | critical
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class StatementLine(Base):
    """One conversion on a network's monthly statement: what the network
    says it will pay. A newer statement for the same month replaces the
    older one's lines."""

    __tablename__ = "statement_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    network: Mapped[str] = mapped_column(String(50), index=True)
    month: Mapped[date] = mapped_column(Date, index=True)       # first day of the month
    brand: Mapped[str] = mapped_column(String(100), index=True)
    conversion_key: Mapped[str] = mapped_column(String(100))
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payout: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Digest(Base):
    """A morning digest email: what was sent, to whom, and whether it went."""

    __tablename__ = "digests"

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date)              # the day it reports on
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    recipients: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))      # sent | failed
    error: Mapped[str | None] = mapped_column(Text)


class AppState(Base):
    """Small facts the worker remembers between restarts, such as which
    version of the rules files has been applied."""

    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RunRequest(Base):
    """A request, usually from the dashboard, to run or recalculate a source
    now instead of waiting for its schedule. The worker picks these up."""

    __tablename__ = "run_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50))       # a source, or "all"
    action: Mapped[str] = mapped_column(String(20))       # run | reprocess | digest
    # How many days back to collect (run only). Empty: the usual 7.
    days: Mapped[int | None]
    # pending -> queued -> started -> done | failed; or merged (a duplicate)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    requested_by: Mapped[str] = mapped_column(String(100), default="dashboard")
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    note: Mapped[str | None] = mapped_column(Text)


class RawReport(Base):
    """An untouched export, API response or email, exactly as received."""

    __tablename__ = "raw_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    source: Mapped[str] = mapped_column(String(50), index=True)
    # SHA-256 fingerprint, used to skip storing identical pulls.
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    # e.g. text/csv, application/json, message/rfc822
    content_type: Mapped[str] = mapped_column(String(50))
    # gzip-compressed bytes of the original content
    content: Mapped[bytes] = mapped_column(LargeBinary)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    run: Mapped[Run] = relationship(back_populates="raw_reports")


class Conversion(Base):
    """A clean, standardized conversion produced by the rules engine."""

    __tablename__ = "conversions"
    __table_args__ = (
        # The same conversion from the same source is stored once, which
        # makes re-processing safe (idempotent).
        UniqueConstraint("source", "brand", "conversion_key", name="uq_conversion"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50))
    brand: Mapped[str] = mapped_column(String(100), index=True)
    # Stable ID for this conversion, built by the adapter
    # (usually the network's own conversion ID).
    conversion_key: Mapped[str] = mapped_column(String(200))
    click_id: Mapped[str | None] = mapped_column(String(100))
    # lead | sale | reversed | ignored
    type: Mapped[str] = mapped_column(String(20), index=True)
    rule_applied: Mapped[str] = mapped_column(Text)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The date in the brand's own timezone
    local_date: Mapped[date] = mapped_column(Date, index=True)
    revenue_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    original_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    original_currency: Mapped[str | None] = mapped_column(String(3))
    # Value used to spot duplicates (e.g. a hashed phone number)
    dedupe_key: Mapped[str | None] = mapped_column(String(200), index=True)
    raw_report_id: Mapped[int] = mapped_column(ForeignKey("raw_reports.id"))
    # Earlier versions of this conversion (e.g. before a reversal)
    history: Mapped[list] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


def get_engine():
    return create_engine(os.environ["DATABASE_URL"])


def get_session_factory(engine):
    return sessionmaker(bind=engine)


# Columns added after a table first existed. create_all() never changes an
# existing table, so these are added here, safely and only if missing.
# (A larger project would use Alembic for this.)
ADDED_COLUMNS = [
    ("conversions", "dedupe_key", "VARCHAR(200)"),
    ("runs", "attempts", "INTEGER"),
    ("runs", "error_kind", "VARCHAR(20)"),
    ("runs", "note", "TEXT"),
    ("run_requests", "days", "INTEGER"),
]


def init_db(engine):
    """Create any tables that don't exist yet, then add any newer columns."""
    Base.metadata.create_all(engine)
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        for table, column, sql_type in ADDED_COLUMNS:
            conn.execute(text(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {sql_type}"))
