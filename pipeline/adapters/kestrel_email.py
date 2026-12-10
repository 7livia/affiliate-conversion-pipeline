"""Turns Kestrel Energy's emailed reports into SourceRows.

The reports inbox gets all kinds of mail. A report is recognised by two
things that never change: the sender address, and the subject, which is
always "Kestrel Energy daily report – <date>" (with "CORRECTED:" in front
of a resend). Anything else is left alone, including other mail from the
same address.

The content is whatever the person sent that day:
- an Excel attachment (usual), with a title row above the header
- a CSV attachment
- the report typed into the email, one "Field: value" block per appointment
- an HTML table in the email
A corrected resend replaces the earlier report for that day.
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


REPORT_SUBJECT = re.compile(
    r"^\s*(?:(?:re|fw|fwd):\s*)*(corrected:\s*)?kestrel energy daily report\s*[–—-]\s*"
    r"(\d{1,2})/(\d{1,2})/(\d{4})\s*$", re.IGNORECASE)


def report_subject(subject: str) -> tuple[date, bool] | None:
    """(report date, is it a correction) when the subject is a daily
    report's, else None."""
    m = REPORT_SUBJECT.match(subject or "")
    if not m:
        return None
    try:
        return date(int(m[4]), int(m[3]), int(m[2])), bool(m[1])
    except ValueError:  # e.g. 31/02
        return None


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


def _cell(value) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "" if value is None else str(value).strip()


def _rows_from_xlsx(data: bytes) -> list[dict]:
    """The first sheet, with the header found wherever it starts (offices
    like a title row or two above it)."""
    from openpyxl import load_workbook  # only needed for Excel reports
    sheet = load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets[0]
    rows = [[_cell(v) for v in row] for row in sheet.iter_rows(values_only=True)]
    for i, row in enumerate(rows):
        if "Appointment ID" in row:
            header = row
            return [dict(zip(header, r)) for r in rows[i + 1:] if any(r)]
    raise AdapterError("No 'Appointment ID' header in the Excel report")


def _rows_from_text(text: str) -> list[dict]:
    """Blocks of 'Field: value' lines, one block per appointment."""
    rows = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        fields = {}
        for line in block.splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip() in REQUIRED + ["System Size (kW)"]:
                fields[key.strip()] = value.strip()
        if "Appointment ID" in fields:
            rows.append(fields)
    return rows


def read_report(msg) -> tuple[str, list[dict]]:
    """(format in words, rows) from one report email."""
    for part in msg.iter_attachments():
        name = (part.get_filename() or "").lower()
        if name.endswith((".xlsx", ".xlsm")):
            return "Excel attachment", _rows_from_xlsx(part.get_content())
        if name.endswith(".csv"):
            text = part.get_content()
            if isinstance(text, bytes):
                text = text.decode("utf-8-sig")
            return "CSV attachment", list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))

    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        parser = _TableParser()
        parser.feed(html.get_content())
        if len(parser.rows) >= 1:
            header, *body = parser.rows
            return "Table in the email", [dict(zip(header, cells)) for cells in body]

    plain = msg.get_body(preferencelist=("plain",))
    if plain is not None:
        text = plain.get_content()
        rows = _rows_from_text(text)
        if rows or "no appointments" in text.lower():
            return "Typed in the email", rows

    raise AdapterError(f"No report data in {msg['Subject']!r}: no Excel or CSV "
                       "attachment, table, or appointments typed in the email")


def read_inbox(content: bytes) -> tuple[list[dict], dict]:
    """Every email in a mailbox pull, with what was made of it, and the
    one report chosen per day. Used by parse() and by the dashboard's
    view of the inbox."""
    try:
        doc = json.loads(content)
        raw_messages = doc["messages"]
    except (ValueError, KeyError) as exc:
        raise AdapterError(f"Unexpected mailbox pull shape: {exc}") from exc

    emails = [{"from": e.get("from", ""), "subject": e.get("subject", ""),
               "sent": e.get("date"), "outcome": "Left alone: other sender"}
              for e in doc.get("skipped", [])]
    best = {}   # report day -> (rank, email)
    for item in raw_messages:
        msg = BytesParser(policy=policy.default).parsebytes(base64.b64decode(item["raw"]))
        subject = str(msg["Subject"] or "")
        sent = parsedate_to_datetime(msg["Date"])
        email = {"from": str(msg["From"] or ""), "subject": subject, "sent": sent,
                 "msg": msg}
        emails.append(email)
        if parseaddr(msg["From"])[1].lower() != SENDER:
            email["outcome"] = "Left alone: other sender"
            continue
        found = report_subject(subject)
        if found is None:
            email["outcome"] = "Left alone: not a report subject"
            continue
        report_day, is_corrected = found
        email["report_day"] = report_day
        rank = (is_corrected, sent, item["uid"])
        if report_day not in best or rank > best[report_day][0]:
            if report_day in best:
                best[report_day][1]["outcome"] = "Replaced by a later report"
            best[report_day] = (rank, email)
        else:
            email["outcome"] = "Replaced by a later report"
    for report_day, (_, email) in best.items():
        email["format"], email["rows"] = read_report(email["msg"])
        n = len(email["rows"])
        email["outcome"] = (f"Used: {report_day:%a} {report_day.day} {report_day:%b}, "
                            f"{n} appointment{'' if n == 1 else 's'}")
    return emails, {day: email for day, (_, email) in best.items()}


def parse(content: bytes) -> list[SourceRow]:
    _, reports = read_inbox(content)
    rows = []
    for report_day, email in sorted(reports.items()):
        table, msg = email["rows"], email["msg"]
        if table:
            missing = [c for c in REQUIRED if c not in table[0]]
            if missing:
                raise AdapterError(f"Report {report_day} is missing columns {missing}")
        for r in table:
            try:
                local = datetime.strptime(r["Appointment Time"].strip(), "%Y-%m-%d %H:%M")
            except ValueError as exc:
                raise AdapterError(f"Report {report_day}: unreadable time "
                                   f"{r['Appointment Time']!r}") from exc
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
