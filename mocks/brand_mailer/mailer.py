"""Plays Kestrel Energy, a brand with no portal: someone there emails
yesterday's appointments to our reports inbox every morning.

This is the brand's side only. Our pipeline never sends these: it reads
the inbox once a day (see pipeline/collectors/email_imap.py).

On start-up it puts the past week's emails in the inbox, as a real inbox
would already have them. Then it sends yesterday's report every morning
after 06:00 Chicago time, as an Excel file most days.
"""

import logging
import os
import signal
import smtplib
import sys
import time
from datetime import datetime, timedelta

from mocks.datagen.kestrel import (TZ, appointments_for, backfill_messages, build_report,
                                   format_for)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s mailer: %(message)s")
log = logging.getLogger()

SMTP_HOST = os.environ.get("SMTP_HOST", "mailserver")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "3025"))
CHECK_EVERY_SECONDS = 600


def send(messages):
    for attempt in range(1, 31):
        try:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as smtp:
                for msg in messages:
                    smtp.send_message(msg)
                    log.info("Sent: %s", msg["Subject"])
            return
        except OSError as exc:
            # The mail server may still be starting up.
            log.info("Mail server not ready (%s), retrying in 5s [%d/30]", exc, attempt)
            time.sleep(5)
    raise RuntimeError("Mail server never became reachable")


def main():
    # Docker stops a container by sending SIGTERM. A Python program that is
    # the container's main process ignores it unless told otherwise, so
    # Docker would wait 10 seconds and then force it. Exit promptly instead.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    today = datetime.now(TZ).date()
    send(backfill_messages(today))
    last_sent = today - timedelta(days=1)

    while True:
        now = datetime.now(TZ)
        yesterday = now.date() - timedelta(days=1)
        if yesterday > last_sent and now.hour >= 6:
            send([build_report(yesterday, appointments_for(yesterday),
                               fmt=format_for(yesterday))])
            last_sent = yesterday
        time.sleep(CHECK_EVERY_SECONDS)


if __name__ == "__main__":
    main()
