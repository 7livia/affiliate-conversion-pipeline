"""Everything the dashboard says, in plain language.

The pipeline records decisions in a compact, technical form
("click_ids: belongs to another affiliate"). Account managers shouldn't
have to decode that, so this module turns it into sentences, and turns
each brand's rules file into a short "how we count" summary.
"""

import re
from datetime import date, datetime

TYPE_LABELS = {"lead": "Paid lead", "sale": "Paid sale",
               "reversed": "Reversed", "ignored": "Not counted"}
NETWORK_LABELS = {"partnerhive": "Partnerhive", "referra": "Referra",
                  "clickwell": "Clickwell", "email": "Email reports",
                  "tracker": "Trackline clicks"}
VERTICAL_LABELS = {"solar": "Solar", "language": "Language apps", "meal-kits": "Meal kits"}
SYMBOLS = {"USD": "$", "GBP": "£", "EUR": "€"}
DEDUPE_WORDS = {"customer": "customer", "sub2": "phone number"}
FIELD_WORDS = {"sub1": "homeowner", "plan": "plan"}
REPORTED_FIELDS = {
    "event_time": "Time reported", "event": "Event", "status": "Status",
    "click_id": "Click ID", "payout": "Payout", "currency": "Currency",
    "sale_amount": "Order value", "extra.customer": "Customer",
    "extra.sub1": "Sub 1", "extra.sub2": "Sub 2", "extra.plan": "Plan",
    "extra.system_kw": "System size (kW)", "extra.report_date": "Report date",
}


def network(source: str) -> str:
    return NETWORK_LABELS.get(source, source.capitalize())


def vertical(value: str) -> str:
    return VERTICAL_LABELS.get(value, value.replace("-", " ").capitalize())


def result(type_: str) -> str:
    return TYPE_LABELS.get(type_, type_)


def money(amount, currency: str = "USD") -> str:
    if amount is None:
        return "—"
    return f"{SYMBOLS.get(currency, currency + ' ')}{float(amount):,.2f}"


def money_short(amount, currency: str = "USD", whole: bool = False) -> str:
    """'$80.0k' for big numbers in tight spaces; exact below $1,000.
    `whole` drops the decimal from $10k up ('$92k'), for ranges."""
    if amount is None:
        return "—"
    value = float(amount)
    if abs(value) < 1000:
        return money(value, currency)
    places = 0 if whole and abs(value) >= 10_000 else 1
    return f"{SYMBOLS.get(currency, currency + ' ')}{value / 1000:,.{places}f}k"


def day(d: date, with_year: bool = False) -> str:
    """'Mon 30 Nov' (or 'Mon 30 Nov 2026')."""
    text = f"{d:%a} {d.day} {d:%b}"
    return f"{text} {d.year}" if with_year else text


def moment(dt: datetime) -> str:
    """'Mon 30 Nov, 14:05'."""
    return f"{day(dt)}, {dt:%H:%M}"


def city(timezone: str) -> str:
    """'America/Los_Angeles' -> 'Los Angeles'."""
    return "UTC" if timezone == "UTC" else timezone.split("/")[-1].replace("_", " ")


def ago(dt: datetime | None, now: datetime) -> str:
    if dt is None:
        return "never"
    minutes = int((now - dt).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 90:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} hours ago"
    return f"{minutes // 1440} days ago"


def joined(items: list[str]) -> str:
    """['a', 'b', 'c'] -> 'a, b and c'."""
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _sentence(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


# ---------- the rules, in words ----------

def _currency(brand_rules) -> str:
    for rule in brand_rules.rules if brand_rules else []:
        if rule.revenue and not rule.revenue.from_payout:
            return rule.revenue.currency
    return "USD"


def pays(rule) -> str:
    """'$150 per lead', '30% of the order value'."""
    rev = rule.revenue
    unit = "lead" if rule.then == "lead" else "sale"
    if rev.fixed is not None:
        return f"{money(rev.fixed, rev.currency)} per {unit}"
    if rev.percent_of_sale is not None:
        return f"{rev.percent_of_sale:g}% of the order value"
    return "the payout the network reports"


def _condition(rule, currency: str) -> str:
    w = rule.when
    parts = []
    if w.event:
        events = [w.event] if isinstance(w.event, str) else w.event
        parts.append(" or ".join(f"“{e}”" for e in events) + " events")
    else:
        parts.append("Any conversion")
    if w.status:
        statuses = [w.status] if isinstance(w.status, str) else w.status
        parts.append("with status " + " or ".join(f"“{s}”" for s in statuses))
    for key, value in w.fields.items():
        parts.append(f"where {FIELD_WORDS.get(key, key)} is “{value}”")
    if w.sale_amount_below is not None:
        parts.append(f"for orders under {money(w.sale_amount_below, currency)}")
    return " ".join(parts)


def how_we_count(brand_rules) -> list[str]:
    """The brand's rules file as a short list of sentences."""
    r = brand_rules
    lines = [f"Days are counted in {city(r.timezone)} time.",
             f"Only clicks starting with “{r.click_ids.ours_prefix}” are ours; "
             f"other affiliates' conversions are not counted."]
    if r.click_ids.missing == "count_and_flag":
        lines.append("A paid conversion with no click ID still counts, but is flagged.")
    else:
        lines.append("Conversions with no click ID are not counted.")
    currency = _currency(r)
    for rule in r.rules:
        outcome = result(rule.then)
        if rule.then in ("lead", "sale") and rule.revenue:
            outcome += f", {pays(rule)}"
        elif rule.reason:
            outcome += f" ({rule.reason})"
        line = f"{_condition(rule, currency)} → {outcome}."
        if rule.dedupe:
            line += (f" Only the first per {DEDUPE_WORDS.get(rule.dedupe.field, rule.dedupe.field)}"
                     f" is paid.")
        lines.append(line)
    lines.append("Rules are checked from top to bottom; the first one that fits decides.")
    return lines


def explain(rule_applied: str, type_: str, brand_rules=None) -> str:
    """Turn the pipeline's recorded decision into a sentence."""
    text = rule_applied or ""
    flagged = "[flag: no click ID]" in text
    text = text.replace(" [flag: no click ID]", "").replace("[flag: no click ID]", "").strip()
    brand = brand_rules.brand if brand_rules else "this brand"

    if text.startswith("click_ids: belongs to another affiliate"):
        sentence = "Not ours: the click came from another affiliate."
    elif text.startswith("click_ids: no click ID"):
        sentence = "No click ID was reported, so it can't be attributed to us."
    elif text.startswith("removed:"):
        sentence = ("Removed: it was in an earlier version of the advertiser's report "
                    "for that day, but not in the corrected one.")
    elif m := re.match(r"no rule matched event '(.*)' / status '(.*)'", text):
        sentence = (f"A “{m[1]}” with status “{m[2]}” isn't something {brand} pays for.")
    elif m := re.match(r"\w+: duplicate of (\S+) \(same (\w+)\)", text):
        thing = DEDUPE_WORDS.get(m[2], m[2])
        sentence = (f"Repeat from the same {thing} (the first one was {m[1]}). "
                    f"Only the first one is paid.")
    else:
        name, _, reason = text.partition(": ")
        rule = next((r for r in (brand_rules.rules if brand_rules else [])
                     if r.name == name), None)
        if reason:
            sentence = _sentence(reason)
        elif rule and rule.revenue and type_ in ("lead", "sale"):
            sentence = f"{result(type_)} at {pays(rule)}."
        else:
            sentence = f"{result(type_)}."
    if flagged:
        sentence += " It had no click ID, so it's worth checking with the advertiser."
    return sentence


# ---------- system status, in words ----------

def problem(error_kind: str | None, error: str | None) -> str:
    error = error or ""
    if "Rules files are invalid" in error:
        return ("A rules file has a mistake, so this network's data wasn't processed. "
                "The technical details below say which file.")
    if error_kind == "permanent":
        if re.search(r"login|password|API key|rejected", error, re.I):
            return ("The login was refused. The password or API key may have changed: "
                    "update it in the .env file, then restart the worker.")
        if re.search(r"missing columns|layout|shape|pager", error, re.I):
            return ("The network changed its website or report format, so the collector "
                    "needs updating. Nothing was saved, so no numbers are wrong.")
        return "The network returned something the system can't use. Details below."
    if error_kind == "temporary":
        return ("The network was slow or unavailable. The system keeps trying "
                "automatically; no action is needed unless this keeps happening.")
    return "Something went wrong inside the system itself. Details below for whoever maintains it."


def status(summary: dict) -> tuple[str, str, str]:
    """(level, headline, detail) for one network's status card."""
    if summary["status"] is None:
        return "info", "No data yet", "This network hasn't been checked yet."
    if summary["failures_in_a_row"] >= 3:
        return ("error", "Needs attention",
                f"The last {summary['failures_in_a_row']} checks failed. "
                + problem(summary["error_kind"], summary["error"]))
    if summary["status"] == "failed":
        return ("warning", "Last check failed",
                problem(summary["error_kind"], summary["error"])
                + " It will try again at the next check.")
    if summary["attempts"] and summary["attempts"] > 1:
        return "success", "Working", f"Needed {summary['attempts']} tries last time, then worked."
    if summary["status"] == "unchanged":
        return "success", "Working", "No new data since the previous check."
    return "success", "Working", ""


RUN_WORDS = {"succeeded": "New data saved", "unchanged": "No changes",
             "failed": "Failed", "running": "Checking now…", "reprocessed": "Recalculated"}


def reported(original: dict) -> list[tuple[str, str]]:
    """The network's own fields for one conversion, as label/value pairs
    a person can read: times without ISO noise, amounts with currency."""
    currency = original.get("currency") or "USD"
    rows = []
    for field, label in REPORTED_FIELDS.items():
        value = original.get(field)
        if not value:
            continue
        if field == "event_time":
            dt = datetime.fromisoformat(value)
            offset = dt.strftime("%z")
            value = f"{moment(dt)} (UTC{offset[:3]}:{offset[3:]})" if offset else moment(dt)
        elif field in ("payout", "sale_amount"):
            value = money(value, currency)
        elif field == "currency":
            continue  # already shown with each amount
        elif field == "status":
            value = value.capitalize()
        rows.append((label, value))
    return rows


DEFAULT_DAYS = 7
RANGES = {1: "Last day", 7: "Last 7 days", 31: "Last 31 days", 90: "Last 90 days"}


def request_what(source: str, action: str, days: int | None = None) -> str:
    if action == "digest":
        return "Send the morning digest"
    target = "all networks" if source == "all" else network(source)
    if action == "run":
        days = days or DEFAULT_DAYS
        span = RANGES.get(days, f"last {days} days").lower()
        return f"Collect {target}, {span}"
    return f"Recalculate {target}"


def request_outcome(status: str, run_status: str | None = None, note: str | None = None,
                    error_kind: str | None = None) -> str:
    if status == "pending":
        return "Waiting for the worker…"
    if status == "queued":
        return "Starting…"
    if status == "started":
        return "Running…"
    if status == "merged":
        return "Already requested"
    if status == "failed":
        return "Failed: " + problem(error_kind or "unexpected", note)
    if run_status == "unchanged":
        return "Done: nothing new since the last check"
    if run_status:
        return "Done: " + RUN_WORDS.get(run_status, run_status).lower()
    return "Done" + (f": {note}" if note else "")


EVENT_WORDS = {"lead": "lead", "sale": "sale", "reversal": "reversal"}


def postback_line(pb: dict) -> str:
    """One postback's story, e.g. 'Lead sent to the tracker on Wed 2 Dec, 10:01.'"""
    what = f"{EVENT_WORDS.get(pb['event'], pb['event']).capitalize()}"
    if pb["status"] == "sent":
        dup = " (the tracker already had it)" if pb.get("response") == "duplicate" else ""
        return f"{what} sent to the tracker on {moment(pb['sent_at'])} UTC{dup}."
    if pb["status"] == "pending":
        return f"{what} waiting to be sent. {pb.get('note') or ''}".strip()
    if pb["status"] == "skipped":
        return f"{what} not sent: {(pb.get('note') or '').rstrip('.').lower()}."
    return f"{what} not sent: {(pb.get('note') or 'it failed').rstrip('.').lower()}."


REQUESTERS = {"dashboard": "Someone on the dashboard",
              "rules change": "Automatic: a rules file changed"}
