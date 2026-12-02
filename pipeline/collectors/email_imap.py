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
            sender: str, use_ssl: bool = False) -> bytes:
    """Return every message from `sender` received in the last LOOKBACK_DAYS.

    The mailbox is opened read-only, so nothing is marked as read or moved.
    Reprocessing the same mail is safe, because ingestion is idempotent.
    """
    since = (datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)).strftime("%d-%b-%Y")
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

            messages = []
            for uid in uids:
                status, parts = imap.uid("FETCH", uid, "(RFC822)")
                if status != "OK" or not parts or not isinstance(parts[0], tuple):
                    raise TemporaryError(f"Could not fetch message {uid!r}")
                raw = parts[0][1]
                # Filter on the exact sender address, not a text search:
                # news@kestrel-energy.example must not count as a report.
                headers = BytesHeaderParser().parsebytes(raw)
                if parseaddr(headers.get("From", ""))[1].lower() != sender.lower():
                    continue
                messages.append({"uid": int(uid),
                                 "raw": base64.b64encode(raw).decode("ascii")})
    except imaplib.IMAP4.error as exc:
        raise TemporaryError(f"IMAP error: {exc}") from exc
    except OSError as exc:  # refused, reset, timed out
        raise TemporaryError(f"Mail server unreachable: {exc}") from exc

    log.info("%d message(s) in mailbox, %d from %s", len(uids), len(messages), sender)
    return json.dumps({"sender": sender, "since": since,
                       "messages": messages}).encode("utf-8")
