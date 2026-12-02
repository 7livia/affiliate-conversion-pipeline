"""Kestrel Energy: a small solar installer with no portal.

Every morning it emails yesterday's appointments as a report. Reports are
deterministic per day, so a resend of the same day has the same content.
"""

import csv
import io
import random
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from html import escape
from zoneinfo import ZoneInfo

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
        else:
            prefix = OUR_CLICK_PREFIX if roll < 0.85 else rng.choice(OTHER_PREFIXES)
            click = prefix + "".join(rng.choices("0123456789abcdef", k=14))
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


def subject_for(day: date, is_corrected: bool) -> str:
    """Kestrel's subject lines aren't consistent, as is common with
    reports a person sends by hand."""
    styles = [
        f"Daily Report {day.day:02d}/{day.month:02d}",
        f"Daily report – {day:%b} {day.day}",
        f"Kestrel appointments {day.isoformat()}",
    ]
    subject = styles[day.toordinal() % len(styles)]
    return f"CORRECTED: {subject}" if is_corrected else subject


def _csv(rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def _html_table(rows):
    head = "".join(f"<th>{escape(c)}</th>" for c in COLUMNS)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(r[c])}</td>" for c in COLUMNS) + "</tr>"
        for r in rows)
    return (f"<p>Hi team, yesterday's appointments are below.</p>"
            f"<table border='1'><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table><p>Thanks, Kestrel Energy</p>")


def build_report(day: date, rows: list[dict], is_corrected=False,
                 as_html=False) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"Kestrel Energy <{SENDER}>"
    msg["To"] = RECIPIENT
    msg["Subject"] = subject_for(day, is_corrected)
    sent = datetime.combine(day + timedelta(days=1),
                            time(15 if is_corrected else 6, 0), tzinfo=TZ)
    msg["Date"] = format_datetime(sent)
    msg["Message-ID"] = make_msgid(domain="kestrel-energy.example")
    if as_html:
        msg.set_content("Yesterday's appointments are in the HTML version.")
        msg.add_alternative(_html_table(rows), subtype="html")
    else:
        msg.set_content("Hi team,\n\nYesterday's appointments are attached.\n\n"
                        "Thanks,\nKestrel Energy")
        msg.add_attachment(_csv(rows).encode("utf-8"), maintype="text",
                           subtype="csv", filename=f"appointments_{day.isoformat()}.csv")
    return msg


def unrelated_messages(today: date) -> list[EmailMessage]:
    """Mail that lands in the same inbox and must be left alone."""
    out = []
    for sender, subject in [
        ("news@kestrel-energy.example", "Kestrel Energy: winter installation offers"),
        ("billing@partnerhive.example", "Your Partnerhive invoice is ready"),
    ]:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = sender, RECIPIENT, subject
        msg["Date"] = format_datetime(datetime.combine(today, time(9, 0), tzinfo=TZ))
        msg["Message-ID"] = make_msgid(domain=sender.split("@")[1])
        msg.set_content("This is not a report.")
        out.append(msg)
    return out


def backfill_messages(today: date, days_back: int = 7) -> list[EmailMessage]:
    """Every report for the last `days_back` days, with the planted cases:
    one day sent as an HTML table, one day followed by a corrected resend."""
    html_day = today - timedelta(days=5)
    corrected_day = today - timedelta(days=4)
    messages = []
    for n in range(days_back, 0, -1):
        day = today - timedelta(days=n)
        rows = appointments_for(day)
        messages.append(build_report(day, rows, as_html=(day == html_day)))
        if day == corrected_day:
            messages.append(build_report(day, corrected(rows), is_corrected=True))
    return messages + unrelated_messages(today)
