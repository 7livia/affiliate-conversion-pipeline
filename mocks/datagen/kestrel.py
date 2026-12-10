"""Kestrel Energy: a small solar installer with no portal.

Every morning someone there emails yesterday's appointments to our reports
inbox: always the same subject except the date, usually as an Excel file,
sometimes a CSV, sometimes typed into the email. Reports are deterministic
per day, so a resend of the same day has the same content.
"""

import csv
import io
import random
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from html import escape
from zoneinfo import ZoneInfo

from mocks.datagen import clickspace

TZ = ZoneInfo("America/Chicago")
SENDER = "reports@kestrel-energy.example"
RECIPIENT = "reports@affiliates.local"
COLUMNS = ["Appointment ID", "Appointment Time", "Click Ref", "Outcome",
           "System Size (kW)"]

OUR_CLICK_PREFIX = "7f"
OTHER_PREFIXES = ["3a", "5c", "9e"]


def appointments_for(day: date) -> list[dict]:
    """The installer's appointments on one day (Chicago time)."""
    rng = random.Random(f"kestrel-{day.isoformat()}")
    rows = []
    for i in range(rng.randint(3, 6)):
        when = datetime.combine(day, time(8, 0), tzinfo=TZ) + timedelta(
            minutes=rng.randrange(0, 10 * 60, 15))
        roll = rng.random()
        if roll < 0.07:
            click = ""
        elif roll < 0.85:
            click = clickspace.pick("Kestrel Energy", when, rng)  # a real tracker click
        else:
            click = rng.choice(OTHER_PREFIXES) + "".join(rng.choices("0123456789abcdef", k=14))
        outcome = rng.choices(["Kept", "No-show", "Rescheduled"], [70, 20, 10])[0]
        rows.append({
            "Appointment ID": f"KE-{day:%y%m%d}-{i + 1:02d}",
            "Appointment Time": when.strftime("%Y-%m-%d %H:%M"),
            "Click Ref": click,
            "Outcome": outcome,
            "System Size (kW)": str(rng.choice([4, 6, 8, 10])),
        })
    return sorted(rows, key=lambda r: r["Appointment Time"])


def corrected(rows: list[dict]) -> list[dict]:
    """The installer's correction: one 'Kept' was really a no-show, and the
    last row had been entered twice by mistake, so it's removed."""
    fixed = [dict(r) for r in rows[:-1]]
    for r in fixed:
        if r["Outcome"] == "Kept":
            r["Outcome"] = "No-show"
            break
    return fixed


REPORT_SUBJECT = "Kestrel Energy daily report"


def subject_for(day: date, is_corrected: bool) -> str:
    """The same subject every day except the date, as a person's routine
    email would be. A correction is the same subject with CORRECTED: first."""
    subject = f"{REPORT_SUBJECT} – {day:%d/%m/%Y}"
    return f"CORRECTED: {subject}" if is_corrected else subject


def _csv(rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def _xlsx(rows, day) -> bytes:
    """An Excel workbook like an office would send: a title row, the
    header on row 3, real date-time cells and numbers."""
    from openpyxl import Workbook  # only needed when building Excel reports
    wb = Workbook()
    ws = wb.active
    ws.title = "Appointments"
    ws.append([f"Kestrel Energy appointments, {day:%d %B %Y}"])
    ws.append([])
    ws.append(COLUMNS)
    for r in rows:
        ws.append([r["Appointment ID"],
                   datetime.strptime(r["Appointment Time"], "%Y-%m-%d %H:%M"),
                   r["Click Ref"], r["Outcome"], int(r["System Size (kW)"])])
    for col, width in zip("ABCDE", (16, 18, 20, 12, 16)):
        ws.column_dimensions[col].width = width
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _plain_text(rows, intro):
    """The report typed straight into the email, one block per appointment."""
    blocks = ["\n".join(f"{c}: {r[c]}" for c in COLUMNS) for r in rows]
    body = "\n\n".join(blocks) if blocks else "No appointments."
    return f"Hi team,\n\n{intro}:\n\n{body}\n\nThanks,\nKestrel Energy"


def _html_table(rows, intro):
    head = "".join(f"<th>{escape(c)}</th>" for c in COLUMNS)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(r[c])}</td>" for c in COLUMNS) + "</tr>"
        for r in rows)
    return (f"<p>Hi team, {escape(intro.lower())} are below.</p>"
            f"<table border='1'><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table><p>Thanks, Kestrel Energy</p>")


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def build_report(day: date, rows: list[dict], is_corrected=False, as_html=False,
                 fmt: str = "xlsx", sent_at: datetime | None = None) -> EmailMessage:
    """One report email. Kestrel usually attaches an Excel file; sometimes
    a CSV export, sometimes the report typed into the email itself.
    `sent_at` defaults to when Kestrel normally sends it: 06:00 the next
    morning, or 15:00 for a correction."""
    fmt = "html" if as_html else fmt
    msg = EmailMessage()
    msg["From"] = f"Kestrel Energy <{SENDER}>"
    msg["To"] = RECIPIENT
    msg["Subject"] = subject_for(day, is_corrected)
    sent = sent_at or datetime.combine(day + timedelta(days=1),
                                       time(15 if is_corrected else 6, 0), tzinfo=TZ)
    msg["Date"] = format_datetime(sent)
    msg["Message-ID"] = make_msgid(domain="kestrel-energy.example")
    intro = f"Appointments for {day:%d/%m/%Y}"
    sign = "Hi team,\n\n{} are attached.\n\nThanks,\nKestrel Energy"
    if fmt == "text":
        msg.set_content(_plain_text(rows, intro))
    elif fmt == "html":
        msg.set_content(f"{intro} are in the HTML version.")
        msg.add_alternative(_html_table(rows, intro), subtype="html")
    elif fmt == "csv":
        msg.set_content(sign.format(intro))
        msg.add_attachment(_csv(rows).encode("utf-8"), maintype="text",
                           subtype="csv", filename=f"appointments_{day.isoformat()}.csv")
    else:
        msg.set_content(sign.format(intro))
        maintype, subtype = XLSX.split("/")
        msg.add_attachment(_xlsx(rows, day), maintype=maintype, subtype=subtype,
                           filename=f"Kestrel appointments {day:%d-%m-%Y}.xlsx")
    return msg


def unrelated_messages(today: date) -> list[EmailMessage]:
    """Mail that lands in the same inbox and must be left alone, including
    one from Kestrel's own reports address that isn't a report."""
    out = []
    for sender, subject in [
        ("news@kestrel-energy.example", "Kestrel Energy: winter installation offers"),
        ("news@partnerhive.example", "Partnerhive: what's new this month"),
        (SENDER, f"{REPORT_SUBJECT} – no report on 25/12, office closed"),
    ]:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = sender, RECIPIENT, subject
        when = today - timedelta(days=2 + len(out))
        msg["Date"] = format_datetime(datetime.combine(when, time(9, 30), tzinfo=TZ))
        msg["Message-ID"] = make_msgid(domain=sender.split("@")[1])
        msg.set_content("This is not a report.")
        out.append(msg)
    return out


def format_for(day: date) -> str:
    """Excel most days. Now and then the report comes as a CSV export, or
    typed straight into the email (sent from a phone, say)."""
    return {3: "csv", 5: "text"}.get(day.toordinal() % 9, "xlsx")


def backfill_messages(today: date, days_back: int = 7) -> list[EmailMessage]:
    """What's already in the inbox: the report for each of the last
    `days_back` days in its usual format, one day followed by a corrected
    resend, and some mail that isn't a report."""
    corrected_day = today - timedelta(days=4)
    messages = []
    for n in range(days_back, 0, -1):
        day = today - timedelta(days=n)
        rows = appointments_for(day)
        messages.append(build_report(day, rows, fmt=format_for(day)))
        if day == corrected_day:
            messages.append(build_report(day, corrected(rows), is_corrected=True,
                                         fmt=format_for(day)))
    return messages + unrelated_messages(today)
