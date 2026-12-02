"""Turns Kestrel Energy's emailed reports into SourceRows.

Handles the realities of reports sent by people:
- usually a CSV attachment, sometimes an HTML table in the email body
- subject lines in several formats, sometimes without a year
- corrected resends, which replace the earlier report for that day
"""

import base64
import csv
import io
import json
import re
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from pipeline.errors import PermanentError
from pipeline.models import SourceRow

SOURCE = "email"
BRAND = "Kestrel Energy"
SENDER = "reports@kestrel-energy.example"
TZ = ZoneInfo("America/Chicago")
REQUIRED = ["Appointment ID", "Appointment Time", "Click Ref", "Outcome"]
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


class AdapterError(PermanentError):
    pass


class _TableParser(HTMLParser):
    """Collects the cell text of every row of the first <table>."""

    def __init__(self):
        super().__init__()
        self.rows, self._row, self._cell, self._depth = [], None, None, 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
        elif tag == "tr" and self._depth == 1:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag == "table":
            self._depth -= 1

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def report_date_from_subject(subject: str, sent: datetime) -> date:
    """Find the report date in subjects like 'Daily Report 24/11',
    'Daily report – Nov 24' or 'Kestrel appointments 2026-11-24'.
    When the subject has no year, pick the most recent date on or before
    the day the email was sent (so a 31/12 report sent on 1 January
    belongs to the previous year)."""
    if m := re.search(r"(\d{4})-(\d{2})-(\d{2})", subject):
        return date(int(m[1]), int(m[2]), int(m[3]))
    if m := re.search(r"\b(\d{1,2})/(\d{1,2})\b", subject):
        day, month = int(m[1]), int(m[2])
    elif m := re.search(r"\b([A-Za-z]{3})[a-z]*\.? (\d{1,2})\b", subject):
        month = MONTHS.get(m[1].lower())
        day = int(m[2])
        if month is None:
            raise AdapterError(f"No report date in subject {subject!r}")
    else:
        raise AdapterError(f"No report date in subject {subject!r}")
    sent_day = sent.astimezone(TZ).date()
    candidate = date(sent_day.year, month, day)
    return candidate if candidate <= sent_day else date(sent_day.year - 1, month, day)


def _table_from_message(msg) -> list[dict]:
    for part in msg.iter_attachments():
        if (part.get_filename() or "").lower().endswith(".csv"):
            text = part.get_content()
            if isinstance(text, bytes):
                text = text.decode("utf-8-sig")
            return list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))

    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        parser = _TableParser()
        parser.feed(html.get_content())
        if len(parser.rows) >= 1:
            header, *body = parser.rows
            return [dict(zip(header, cells)) for cells in body]

    raise AdapterError(f"No CSV attachment or HTML table in {msg['Subject']!r}")


def parse(content: bytes) -> list[SourceRow]:
    try:
        doc = json.loads(content)
        raw_messages = doc["messages"]
    except (ValueError, KeyError) as exc:
        raise AdapterError(f"Unexpected mailbox pull shape: {exc}") from exc

    # Pick one report per day: a CORRECTED one wins, then the latest sent.
    best = {}
    for item in raw_messages:
        msg = BytesParser(policy=policy.default).parsebytes(base64.b64decode(item["raw"]))
        if parseaddr(msg["From"])[1].lower() != SENDER:
            continue
        subject = str(msg["Subject"] or "")
        sent = parsedate_to_datetime(msg["Date"])
        report_day = report_date_from_subject(subject, sent)
        rank = ("corrected" in subject.lower(), sent, item["uid"])
        if report_day not in best or rank > best[report_day][0]:
            best[report_day] = (rank, msg)

    rows = []
    for report_day, (_, msg) in sorted(best.items()):
        table = _table_from_message(msg)
        if table:
            missing = [c for c in REQUIRED if c not in table[0]]
            if missing:
                raise AdapterError(f"Report {report_day} is missing columns {missing}")
        for r in table:
            local = datetime.strptime(r["Appointment Time"].strip(), "%Y-%m-%d %H:%M")
            rows.append(SourceRow(
                source=SOURCE,
                conversion_id=r["Appointment ID"].strip(),
                event_time=local.replace(tzinfo=TZ),
                brand=BRAND,
                event="Appointment",
                click_id=r["Click Ref"].strip() or None,
                status=r["Outcome"].strip().lower(),
                payout=None,
                currency=None,
                sale_amount=None,
                extra={
                    "report_date": report_day.isoformat(),
                    "message_id": str(msg["Message-ID"] or ""),
                    "system_kw": (r.get("System Size (kW)") or "").strip(),
                },
            ))
    return rows
