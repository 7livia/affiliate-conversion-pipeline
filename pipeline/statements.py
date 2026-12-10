"""Monthly statements: what each network says it will pay for last month.

Each network emails a statement to the reports inbox on the 1st: a CSV of
every conversion it approved. This reads them (by sender and subject, like
the brands' reports), keeps the lines, and lets the dashboard compare them
with what we counted, so differences can be chased before payment day.
"""

import base64
import csv
import io
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime

from sqlalchemy import delete

from pipeline.collectors import email_imap
from pipeline.db import Run, StatementLine
from pipeline.errors import PermanentError, SourceError
from pipeline.retry import RetriesExhausted, with_retries

log = logging.getLogger(__name__)

# Where each network's statements come from. Real addresses go in the
# environment, e.g. STATEMENT_SENDER_PARTNERHIVE=accounts@partnerhive.com.
NETWORKS = {"partnerhive": "billing@partnerhive.example",
            "referra": "billing@referra.example",
            "clickwell": "billing@clickwell.example"}
SUBJECT = re.compile(r"^\s*(?:(?:re|fw|fwd):\s*)*(\w+) statement\s*[–—-]\s*([A-Za-z]+ \d{4})\s*$",
                     re.IGNORECASE)
LOOKBACK_DAYS = 45


def senders() -> dict[str, str]:
    """address -> network."""
    return {os.environ.get(f"STATEMENT_SENDER_{n.upper()}", addr).lower(): n
            for n, addr in NETWORKS.items()}


def parse(content: bytes) -> list[dict]:
    """The newest statement per (network, month), as line dicts."""
    by_sender = senders()
    newest = {}
    for item in json.loads(content)["messages"]:
        msg = BytesParser(policy=policy.default).parsebytes(base64.b64decode(item["raw"]))
        network = by_sender.get(parseaddr(msg["From"])[1].lower())
        m = SUBJECT.match(str(msg["Subject"] or ""))
        if network is None or m is None:
            continue
        month = datetime.strptime(m[2].title(), "%B %Y").date()
        sent = parsedate_to_datetime(msg["Date"])
        if (network, month) not in newest or sent > newest[(network, month)][0]:
            newest[(network, month)] = (sent, msg)

    lines = []
    for (network, month), (sent, msg) in newest.items():
        attachment = next((p for p in msg.iter_attachments()
                           if (p.get_filename() or "").lower().endswith(".csv")), None)
        if attachment is None:
            raise PermanentError(f"{network} statement for {month:%B %Y} has no CSV attached")
        text = attachment.get_content()
        text = text.decode("utf-8-sig") if isinstance(text, bytes) else text
        for row in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
            try:
                lines.append({
                    "network": network, "month": month, "brand": row["Brand"].strip(),
                    "conversion_key": row["Conversion ID"].strip(),
                    "event_time": datetime.strptime(row["Date (UTC)"].strip(),
                                                    "%Y-%m-%d %H:%M:%S")
                    .replace(tzinfo=timezone.utc),
                    "payout": Decimal(row["Payout"].strip()),
                    "currency": row["Currency"].strip().upper(),
                    "received_at": sent.astimezone(timezone.utc)})
            except (KeyError, ValueError, InvalidOperation) as exc:
                raise PermanentError(f"{network} statement {month:%B %Y}: bad row {row}") from exc
    return lines


def save(session, lines: list[dict]) -> int:
    """Replace the stored lines of every statement present in `lines`."""
    for network, month in {(x["network"], x["month"]) for x in lines}:
        session.execute(delete(StatementLine).where(StatementLine.network == network,
                                                    StatementLine.month == month))
    session.add_all(StatementLine(**x) for x in lines)
    return len(lines)


def fetch() -> bytes:
    return email_imap.collect(
        host=os.environ["IMAP_HOST"], port=int(os.environ.get("IMAP_PORT", "143")),
        username=os.environ["IMAP_USERNAME"], password=os.environ["IMAP_PASSWORD"],
        sender=tuple(senders()), lookback_days=LOOKBACK_DAYS,
        use_ssl=os.environ.get("IMAP_SSL", "false").lower() == "true")


def statements_once(session_factory, fetch=fetch, sleep=None):
    """Read the inbox for statements and store them. Recorded as a run of
    the source "statements", like any collection."""
    with session_factory() as session:
        run = Run(source="statements", status="running")
        session.add(run)
        session.commit()
        run_id = run.id
    try:
        content, attempts = with_retries(fetch, attempts=3, base_delay=15,
                                         label="[statements]",
                                         **({"sleep": sleep} if sleep else {}))
        lines = parse(content)
        with session_factory() as session:
            saved = save(session, lines)
            run = session.get(Run, run_id)
            run.status, run.rows_received, run.attempts = "succeeded", saved, attempts
            run.finished_at = datetime.now(timezone.utc)
            session.commit()
        log.info("[statements] %d statement line(s) saved", saved)
    except Exception as exc:  # recorded as a failed run, like any source
        log.exception("[statements] failed: %s", exc)
        with session_factory() as session:
            run = session.get(Run, run_id)
            run.status = "failed"
            run.error_kind = ("temporary" if isinstance(exc, RetriesExhausted)
                              else "permanent" if isinstance(exc, SourceError) else "unexpected")
            run.error = str(exc)[:2000]
            run.finished_at = datetime.now(timezone.utc)
            session.commit()
    return run_id


def last_month(today: date) -> date:
    first = today.replace(day=1)
    return (first.replace(year=first.year - 1, month=12) if first.month == 1
            else first.replace(month=first.month - 1))
