"""The morning digest: yesterday in one email, for the account managers.

Sent once a day (DIGEST_TIME in DIGEST_TIMEZONE), or on request from the
dashboard. Plain HTML tables with inline styles, because email clients
ignore most CSS, plus a plain-text version for clients that want it.
"""

import logging
import os
import smtplib
from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape

import pandas as pd
from sqlalchemy import select

from dashboard import wording as w
from pipeline import insights
from pipeline.alerts import company_today, network_problems
from pipeline.db import Alert, Digest

log = logging.getLogger("digest")

BLUE, GREY, RED, GREEN = "#2563eb", "#6b7280", "#b42318", "#067647"


def settings() -> dict:
    return {
        "host": os.environ.get("DIGEST_SMTP_HOST", ""),
        "port": int(os.environ.get("DIGEST_SMTP_PORT", "1025")),
        "to": os.environ.get("DIGEST_TO", "account-managers@affiliates.local"),
        "from": os.environ.get("DIGEST_FROM", "Conversion reports <reports@affiliates.local>"),
        "dashboard": os.environ.get("DASHBOARD_URL", "http://localhost:8501"),
        "time": os.environ.get("DIGEST_TIME", "07:30"),
        "timezone": os.environ.get("DIGEST_TIMEZONE", "Europe/London"),
    }


def _totals(days: pd.DataFrame, day: date) -> dict:
    d = days[days["day"] == day]
    return {"paid": int(d["paid"].sum()), "revenue": float(d["revenue"].sum()),
            "reversed": int(d["reversed"].sum())}


def _change(now: float, before: float, money: bool = False, good_when_down: bool = False) -> str:
    d = now - before
    if abs(d) < 0.005:
        return "same as the day before"
    up_is_good = not good_when_down
    arrow = "▲" if d > 0 else "▼"
    color = GREEN if (d > 0) == up_is_good else RED
    amount = f"${abs(d):,.0f}" if money else f"{abs(int(d))}"
    return f'<span style="color:{color}">{arrow} {amount}</span> vs the day before'


def build(session_factory, rules: dict, day: date | None = None) -> dict:
    """Everything in the digest for `day` (default: yesterday)."""
    day = day or company_today() - timedelta(days=1)
    engine = session_factory.kw["bind"]
    with engine.connect() as conn:
        conversions = insights.load_conversions(
            conn, day - timedelta(days=insights.HISTORY_DAYS + 31), day + timedelta(days=1))
    days = insights.daily(conversions, day - timedelta(days=insights.HISTORY_DAYS + 31),
                          day + timedelta(days=1))
    today = day + timedelta(days=1)
    now, before = _totals(days, day), _totals(days, day - timedelta(days=1))
    _, forecast = insights.month_forecast(days, today)

    yesterday = conversions[conversions["local_date"] == day]
    brands = []
    for r in sorted(rules.values(), key=lambda r: (r.vertical, r.brand)):
        brand = r.brand
        g = yesterday[yesterday["brand"] == brand]
        paid = g[g["type"].isin(insights.PAID)]
        brands.append({"brand": brand, "vertical": w.vertical(r.vertical),
                       "leads": int((g["type"] == "lead").sum()),
                       "sales": int((g["type"] == "sale").sum()),
                       "reversed": int((g["type"] == "reversed").sum()),
                       "revenue": float(paid["revenue_usd"].sum())})

    with session_factory() as session:
        alerts = [{"severity": a.severity, "message": a.message} for a in session.scalars(
            select(Alert).where(Alert.day == day, Alert.kind != "network")
            .order_by(Alert.severity.desc(), Alert.subject))]
        alerts = [{"severity": p["severity"], "message": p["message"]}
                  for p in network_problems(session)] + alerts

    cfg = settings()
    subject = (f"Conversions for {w.day(day)}: {now['paid']} paid, "
               f"{w.money(now['revenue'])}")
    return {"day": day, "subject": subject, "totals": now, "before": before,
            "brands": brands, "alerts": alerts, "forecast": forecast,
            "html": _html(day, now, before, brands, alerts, forecast, cfg["dashboard"]),
            "text": _text(day, now, before, brands, alerts, forecast, cfg["dashboard"])}


def _html(day, now, before, brands, alerts, forecast, link) -> str:
    td = 'style="padding:8px 10px;border-bottom:1px solid #eef0f3;font-size:14px"'
    tdr = 'style="padding:8px 10px;border-bottom:1px solid #eef0f3;font-size:14px;text-align:right"'
    th = ('style="padding:8px 10px;border-bottom:2px solid #e5e7eb;font-size:12px;'
          'color:#6b7280;text-align:{}"')
    tiles = "".join(
        f'<td style="padding:14px 16px;background:#f4f6fa;border-radius:8px;width:33%">'
        f'<div style="font-size:12px;color:{GREY}">{label}</div>'
        f'<div style="font-size:26px;font-weight:600;color:#111827">{value}</div>'
        f'<div style="font-size:12px;color:{GREY}">{change}</div></td>'
        f'<td style="width:8px"></td>'
        for label, value, change in [
            ("Paid conversions", now["paid"], _change(now["paid"], before["paid"])),
            ("Revenue", w.money(now["revenue"]),
             _change(now["revenue"], before["revenue"], money=True)),
            ("Reversed", now["reversed"],
             _change(now["reversed"], before["reversed"], good_when_down=True))])
    colors = {"critical": RED, "warning": "#b54708", "info": BLUE}
    alert_html = ("".join(
        f'<tr><td style="padding:10px 12px;border-left:4px solid {colors[a["severity"]]};'
        f'background:#fafafa;font-size:14px">{escape(a["message"])}</td></tr>'
        f'<tr><td style="height:6px"></td></tr>' for a in alerts)
        or f'<tr><td style="font-size:14px;color:{GREEN}">Nothing unusual. '
           f'Every network is up to date.</td></tr>')
    rows = "".join(
        f"<tr><td {td}>{escape(b['brand'])}<br><span style='color:{GREY};font-size:12px'>"
        f"{escape(b['vertical'])}</span></td><td {tdr}>{b['leads']}</td><td {tdr}>{b['sales']}</td>"
        f"<td {tdr}>{b['reversed']}</td><td {tdr}>{w.money(b['revenue'])}</td></tr>"
        for b in brands)
    if "expected" in forecast:
        outlook = (f"<b>{w.money(forecast['so_far'])}</b> so far this month. At the current "
                   f"pace, the month ends at about <b>{w.money_short(forecast['expected'])}</b> "
                   f"(likely between {w.money_short(forecast['low'])} and "
                   f"{w.money_short(forecast['high'])}).")
    else:
        outlook = (f"<b>{w.money(forecast['so_far'])}</b> so far this month. A forecast "
                   f"appears once there are two weeks of history.")
    return f"""<!doctype html><html><body style="margin:0;background:#ffffff;font-family:Segoe UI,Helvetica,Arial,sans-serif;color:#1f2937">
<table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:24px 12px">
<table width="640" cellpadding="0" cellspacing="0" style="max-width:640px;width:100%">
<tr><td style="font-size:13px;color:{BLUE};font-weight:600">Conversion reports · morning digest</td></tr>
<tr><td style="font-size:24px;font-weight:600;padding:6px 0 16px">{escape(w.day(day, with_year=True))}</td></tr>
<tr><td><table width="100%" cellpadding="0" cellspacing="0"><tr>{tiles}</tr></table></td></tr>
<tr><td style="font-size:16px;font-weight:600;padding:24px 0 8px">Needs attention</td></tr>
<tr><td><table width="100%" cellpadding="0" cellspacing="0">{alert_html}</table></td></tr>
<tr><td style="font-size:16px;font-weight:600;padding:24px 0 8px">By brand</td></tr>
<tr><td><table width="100%" cellpadding="0" cellspacing="0">
<tr><th {th.format('left')}>Brand</th><th {th.format('right')}>Paid leads</th><th {th.format('right')}>Paid sales</th>
<th {th.format('right')}>Reversed</th><th {th.format('right')}>Revenue</th></tr>{rows}</table></td></tr>
<tr><td style="font-size:16px;font-weight:600;padding:24px 0 8px">The month so far</td></tr>
<tr><td style="font-size:14px;line-height:1.5">{outlook}</td></tr>
<tr><td style="padding:28px 0 8px"><a href="{escape(link)}" style="background:{BLUE};color:#ffffff;text-decoration:none;padding:10px 18px;border-radius:6px;font-size:14px">Open the dashboard</a></td></tr>
<tr><td style="font-size:12px;color:{GREY};padding-top:16px">Each brand's day follows its own timezone. Revenue in US dollars.</td></tr>
</table></td></tr></table></body></html>"""


def _text(day, now, before, brands, alerts, forecast, link) -> str:
    lines = [f"Conversions for {w.day(day, with_year=True)}", "",
             f"Paid conversions: {now['paid']} (day before: {before['paid']})",
             f"Revenue: {w.money(now['revenue'])} (day before: {w.money(before['revenue'])})",
             f"Reversed: {now['reversed']} (day before: {before['reversed']})", "",
             "Needs attention:"]
    lines += [f"- {a['message']}" for a in alerts] or ["- Nothing unusual."]
    lines += ["", "By brand:"]
    lines += [f"- {b['brand']}: {b['leads']} leads, {b['sales']} sales, {b['reversed']} reversed, "
              f"{w.money(b['revenue'])}" for b in brands]
    if "expected" in forecast:
        lines += ["", f"Month so far: {w.money(forecast['so_far'])}. Likely month-end: "
                      f"{w.money_short(forecast['expected'])} ({w.money_short(forecast['low'])} "
                      f"to {w.money_short(forecast['high'])})."]
    lines += ["", f"Dashboard: {link}"]
    return "\n".join(lines)


def send(session_factory, rules: dict, day: date | None = None, smtp=smtplib.SMTP) -> Digest:
    """Build and send the digest, and record the attempt."""
    cfg = settings()
    digest = build(session_factory, rules, day)
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["from"], cfg["to"], digest["subject"]
    msg["Date"], msg["Message-ID"] = formatdate(localtime=False), make_msgid(domain="affiliates.local")
    msg.set_content(digest["text"])
    msg.add_alternative(digest["html"], subtype="html")
    status, error = "sent", None
    try:
        with smtp(cfg["host"], cfg["port"], timeout=20) as server:
            server.send_message(msg)
        log.info("[digest] Sent '%s' to %s.", digest["subject"], cfg["to"])
    except Exception as exc:
        status, error = "failed", f"{type(exc).__name__}: {exc}"
        log.error("[digest] Couldn't send: %s", error)
    with session_factory() as session:
        record = Digest(day=digest["day"], recipients=cfg["to"], subject=digest["subject"],
                        status=status, error=error)
        session.add(record)
        session.commit()
        session.refresh(record)
        session.expunge(record)
    return record
