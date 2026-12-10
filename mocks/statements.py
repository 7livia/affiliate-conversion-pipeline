"""Each network's monthly statement: the conversions it will pay for last
month, emailed from its billing address to our reports inbox.

Statements are built from the network's own data, so they mostly agree
with what the pipeline counted. Like real statements they don't always:
a few conversions the network approved in its portal are missing from the
statement (planted, about 1 in 60, chosen by a hash so it's repeatable).
"""

import asyncio
import csv
import hashlib
import io
import logging
import os
import smtplib
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

log = logging.getLogger("uvicorn.error")

NETWORKS = {
    "partnerhive": ("Partnerhive", "billing@partnerhive.example"),
    "referra": ("Referra", "billing@referra.example"),
    "clickwell": ("Clickwell", "billing@clickwell.example"),
}
RECIPIENT = "reports@our-affiliate.example"
OUR_PREFIX = "7f"            # our tracker's click IDs (see datagen/clickspace)
COLUMNS = ["Conversion ID", "Brand", "Date (UTC)", "Payout", "Currency"]


def ours(click_id) -> bool:
    """A conversion on another affiliate's click is paid to them, not us."""
    return not click_id or str(click_id).startswith(OUR_PREFIX)


def _lines_partnerhive(rows):
    # Revenue-share programmes have no fixed payout: 30% of the sale.
    return [(r["Conversion ID"], r["Advertiser"], r["_when"],
             r["Payout"] or f"{float(r['Sale Amount'] or 0) * 0.3:.2f}", r["Currency"])
            for r in rows if r["Status"] == "approved" and ours(r["Click ID"])]


def _lines_referra(rows):
    return [(r["ref"], r["merchant"], r["when"], r["commission"], r["currency"])
            for r in rows if r["status"] == "Confirmed" and ours(r["sub_id"])]


def _lines_clickwell(rows):
    return [(r["id"], r["advertiser"]["name"], r["_when"], r["payout"]["amount"],
             r["payout"]["currency"]) for r in rows
            if r["status"] == "approved" and ours(r["click_id"])]


LINES = {"partnerhive": _lines_partnerhive, "referra": _lines_referra,
         "clickwell": _lines_clickwell}


def month_bounds(month: date) -> tuple[datetime, datetime]:
    start = datetime(month.year, month.month, 1, tzinfo=timezone.utc)
    end = datetime(month.year + month.month // 12, month.month % 12 + 1, 1, tzinfo=timezone.utc)
    return start, end


def left_off(conversion_id: str) -> bool:  # noqa: D401
    """The planted discrepancies: approved, but not on the statement."""
    return int(hashlib.sha256(conversion_id.encode()).hexdigest(), 16) % 60 == 0


def statement_lines(network: str, rows, month: date) -> list[list]:
    start, end = month_bounds(month)
    lines = [[cid, brand, when.strftime("%Y-%m-%d %H:%M:%S"), str(payout), currency]
             for cid, brand, when, payout, currency in LINES[network](rows)
             if start <= when < end and not left_off(cid) and float(payout or 0) > 0]
    return sorted(lines, key=lambda line: line[2])


def build_statement(network: str, month: date, lines: list[list],
                    sent_at: datetime | None = None) -> EmailMessage:
    name, sender = NETWORKS[network]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    writer.writerows(lines)
    msg = EmailMessage()
    msg["From"] = f"{name} Billing <{sender}>"
    msg["To"] = RECIPIENT
    msg["Subject"] = f"{name} statement – {month:%B %Y}"
    msg["Date"] = format_datetime(sent_at or datetime.now(timezone.utc))
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[1])
    msg.set_content(f"Hello,\n\nAttached is your {name} statement for {month:%B %Y}: "
                    f"{len(lines)} approved conversions. Payment follows on the 15th.\n\n"
                    f"{name} Billing")
    msg.add_attachment(buffer.getvalue().encode(), maintype="text", subtype="csv",
                       filename=f"{network}-statement-{month:%Y-%m}.csv")
    return msg


def last_month(today: date) -> date:
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def _send(msg, host, port):
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        smtp.send_message(msg)


async def statement_loop(network: str, rows):
    """Email last month's statement at start-up (as if it arrived on the
    1st), then each new month's on the 1st. Needs STATEMENT_SMTP_HOST."""
    host = os.environ.get("STATEMENT_SMTP_HOST")
    if not host:
        return
    port = int(os.environ.get("STATEMENT_SMTP_PORT", "3025"))
    sent = None
    while True:
        month = last_month(datetime.now(timezone.utc).date())
        if month != sent:
            arrived = month_bounds(month)[1] + timedelta(hours=8)
            msg = build_statement(network, month, statement_lines(network, rows, month),
                                  sent_at=min(arrived, datetime.now(timezone.utc)))
            try:
                await asyncio.to_thread(_send, msg, host, port)
                log.info("Statement emailed: %s", msg["Subject"])
                sent = month
            except OSError as exc:
                log.info("Mail server not ready for the statement (%s); retrying", exc)
                await asyncio.sleep(10)
                continue
        await asyncio.sleep(3600)
