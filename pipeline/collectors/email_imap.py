"""Reads report emails from a mailbox over IMAP.

Only the protocol matters: pointing this at a real inbox (Gmail, Outlook)
is a configuration change, not a code change.
"""

import base64
import imaplib
import json
import logging
from datetime import datetime, timedelta, timezone
from email.parser import BytesHeaderParser
from email.utils import parseaddr

from pipeline.errors import PermanentError, TemporaryError

log = logging.getLogger(__name__)

LOOKBACK_DAYS = 14


def collect(host: str, port: int, username: str, password: str,
            sender: str | tuple[str, ...], use_ssl: bool = False,
            lookback_days: int = LOOKBACK_DAYS) -> bytes:
    """Return every message from `sender` (one address, or several) received in the last `lookback_days`,
    plus the sender, subject and date of the other messages (so it's visible
    what was in the inbox and left alone).

    The mailbox is opened read-only, so nothing is marked as read or moved.
    Reprocessing the same mail is safe, because ingestion is idempotent.
    """
    wanted = {s.lower() for s in ([sender] if isinstance(sender, str) else sender)}
    since = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
    client_class = imaplib.IMAP4_SSL if use_ssl else imaplib.IMAP4
    try:
        with client_class(host, port, timeout=30) as imap:
            try:
                imap.login(username, password)
            except imaplib.IMAP4.error as exc:
                raise PermanentError(f"Mailbox login rejected: {exc}") from exc
            status, _ = imap.select("INBOX", readonly=True)
            if status != "OK":
                raise TemporaryError("Could not open INBOX")
            status, data = imap.uid("SEARCH", None, "SINCE", since)
            if status != "OK":
                raise TemporaryError(f"IMAP search failed: {data}")
            uids = data[0].split()

            messages, skipped = [], []
            for uid in uids:
                status, parts = imap.uid("FETCH", uid, "(RFC822)")
                if status != "OK" or not parts or not isinstance(parts[0], tuple):
                    raise TemporaryError(f"Could not fetch message {uid!r}")
                raw = parts[0][1]
                # Filter on the exact sender address, not a text search:
                # news@kestrel-energy.example must not count as a report.
                headers = BytesHeaderParser().parsebytes(raw)
                if parseaddr(headers.get("From", ""))[1].lower() not in wanted:
                    skipped.append({"from": str(headers.get("From", "")),
                                    "subject": str(headers.get("Subject", "")),
                                    "date": str(headers.get("Date", ""))})
                    continue
                messages.append({"uid": int(uid),
                                 "raw": base64.b64encode(raw).decode("ascii")})
    except imaplib.IMAP4.error as exc:
        raise TemporaryError(f"IMAP error: {exc}") from exc
    except OSError as exc:  # refused, reset, timed out
        raise TemporaryError(f"Mail server unreachable: {exc}") from exc

    log.info("%d message(s) in mailbox, %d from %s", len(uids), len(messages), sender)
    return json.dumps({"sender": sender, "since": since,
                       "messages": messages, "skipped": skipped}).encode("utf-8")
