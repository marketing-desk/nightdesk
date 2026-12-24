"""Emails the desk's alerts to one person through Resend. This is the only code here that can send an email.

It can reach one address, ALERT_EMAIL_TO, and only `desk daily` hands it out: tests and trial runs get no sender, so they cannot send."""
from __future__ import annotations
import json, urllib.error, urllib.request
from pathlib import Path
from . import config
from .zernio import _Stay

BASE = "https://api.resend.com"


class MailError(RuntimeError):
    pass


def settings(desk) -> tuple:
    """(key, sender, address), and what is missing. The key is read where it already lives and never printed."""
    files = [config.ROOT / ".env"] + ([Path(desk.alerts["key_file"]).expanduser()] if desk.alerts.get("key_file") else [])
    found = dict(RESEND_API_KEY=config.secret("RESEND_API_KEY", *files), sender=desk.alerts.get("from", ""), ALERT_EMAIL_TO=config.secret("ALERT_EMAIL_TO", files[0]))
    return tuple(found.values()), [k for k, v in found.items() if not v]


def sender(desk, base=BASE):
    """A function that sends one plain email to the one address, or None when something is not set up."""
    (key, from_, to), missing = settings(desk)
    if missing:
        return None

    def send(subject: str, text: str, same: str) -> str:
        """same: a name for this email. Sending it again within 24 hours does not deliver it twice."""
        body = json.dumps({"from": from_, "to": [to], "subject": subject, "text": text}).encode()
        head = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "nightdesk/1.0", "Idempotency-Key": same}
        try:
            with urllib.request.build_opener(_Stay).open(urllib.request.Request(f"{base}/emails", body, head, method="POST"), timeout=30) as r:
                return json.loads(r.read())["id"]
        except urllib.error.HTTPError as e:
            try:
                why = json.loads(e.read()).get("message")
            except (ValueError, AttributeError):
                why = None
            raise MailError(f"Resend said {e.code}: {why or e.reason}") from None
        except (OSError, ValueError, KeyError) as e:
            raise MailError(f"Resend gave no usable answer ({type(e).__name__})") from None
    return send
