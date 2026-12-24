"""The posting service. Only this file knows Zernio's addresses and field names, so changing service means replacing this file.
Written from https://zernio.com/openapi-v2.json as it stood on 23 Dec 2026."""
from __future__ import annotations
import json, mimetypes, socket, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
from . import config

BASE = "https://api.zernio.com/v2"
TRIES, LONGEST_WAIT = 4, 60
ON_HOLD = "pending_approval"        # the service never publishes a post in this state until a person approves it
TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".mp4": "video/mp4"}


class PostingError(RuntimeError):
    def __init__(self, text, code=None, status=None):
        super().__init__(text)
        self.code, self.status = code, status


class _Stay(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the key to another address, so none is followed."""
    def redirect_request(self, *a, **k):
        return None


def find_key(root: Path) -> str:
    return config.secret("ZERNIO_API_KEY", root / ".env")


class Zernio:
    def __init__(self, key, base=BASE, sleep=time.sleep):
        if not key:
            raise PostingError("no ZERNIO_API_KEY: put it in the .env file of this folder", "no_key")
        self._key, self.base, self._sleep = key, base, sleep
        self._open = urllib.request.build_opener(_Stay).open

    def call(self, method, path, body=None, query=None, same=None):
        """same: a name for this request. Sending it again within 24 hours returns the first answer instead of doing it twice."""
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        head = {"Authorization": f"Bearer {self._key}", "Accept": "application/json", "User-Agent": "nightdesk"}
        if body is not None:
            head["Content-Type"] = "application/json"
        if same:
            head["Idempotency-Key"] = same
        safe = method == "GET" or bool(same)        # only these may be repeated after a lost answer
        for n in range(1, TRIES + 1):
            wait = min(2 ** n, LONGEST_WAIT)
            try:
                with self._open(urllib.request.Request(url, None if body is None else json.dumps(body).encode(), head, method=method), timeout=90) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                try:
                    said = json.loads(e.read() or b"{}").get("error") or {}
                except (ValueError, AttributeError):
                    said = {}
                said = said if isinstance(said, dict) else dict(message=str(said))
                code = said.get("code")
                busy = e.code == 429 or (e.code == 409 and e.headers.get("Retry-After") and same) or (e.code in (500, 502, 503, 504) and safe)
                asked = e.headers.get("Retry-After") or ""
                wait = int(asked) if asked.isdigit() else wait
                if busy and n < TRIES and wait <= LONGEST_WAIT:
                    self._sleep(wait)
                    continue
                more = "; ".join(f"{i.get('path')}: {i.get('message')}" for i in said.get("issues") or [])
                raise PostingError(f"{method} {path}: {e.code} {said.get('message') or e.reason}" + (f" ({more})" if more else ""), code, e.code) from None
            except (urllib.error.URLError, socket.timeout, ConnectionError, TimeoutError) as e:
                if safe and n < TRIES:
                    self._sleep(wait)
                    continue
                raise PostingError(f"{method} {path}: no answer ({getattr(e, 'reason', e)})", "no_answer") from None

    def pages(self, path, query=None) -> list:
        rows, query = [], dict(query or {}, limit=100)
        while True:
            r = self.call("GET", path, query=query)
            rows += r.get("data") or []
            nxt = (r.get("pagination") or {}).get("nextCursor")
            if not nxt or not (r.get("pagination") or {}).get("hasMore"):
                return rows
            query["cursor"] = nxt

    # Accounts and Pinterest boards
    def accounts(self) -> list:
        """Each: id, platform, username, and whether it can post now."""
        return [dict(id=a["id"], platform=a["platform"], username=a.get("username") or "", url=a.get("profileUrl"),
                     ok=a.get("status") == "connected" and a.get("isEnabled", True) and a.get("isActive", True) and not a.get("needsReconnection"),
                     why="needs connecting again" if a.get("needsReconnection") else a.get("status")) for a in self.pages("/accounts")]

    def boards(self, account_id) -> dict:
        return {b["name"]: b["id"] for b in self.pages(f"/accounts/{account_id}/destinations")}

    def make_board(self, account_id, name) -> str:
        r = self.call("POST", f"/accounts/{account_id}/destinations", dict(kind="board", name=name, privacy="PUBLIC"))
        return (r.get("data") or r).get("id")

    # Posts
    def upload(self, path: Path, same) -> str:
        """Sends one file and returns the public address a post uses."""
        kind = TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
        size = path.stat().st_size
        r = self.call("POST", "/media/uploads", dict(filename=path.name, contentType=kind, size=size), same=same)
        if r.get("status") == "completed":
            return r["url"]
        if not r["uploadUrl"].startswith(("https://", "http://127.0.0.1")):
            raise PostingError("the upload address is not https")
        for n in range(1, TRIES + 1):
            try:
                with path.open("rb") as f:          # no key is sent: the address itself is the permission
                    req = urllib.request.Request(r["uploadUrl"], f, {"Content-Type": kind, "Content-Length": str(size)}, method="PUT")
                    self._open(req, timeout=600).close()
                break
            except (urllib.error.URLError, socket.timeout, ConnectionError, TimeoutError) as e:
                if n == TRIES or (isinstance(e, urllib.error.HTTPError) and e.code < 500):
                    raise PostingError(f"{path.name} did not upload ({getattr(e, 'reason', e)})", "upload_failed") from None
                self._sleep(2 ** n)
        return self.call("POST", f"/media/uploads/{r['id']}/complete", same=f"{same}-done")["url"]

    def problems(self, body) -> tuple:
        """Checks a post against each platform's rules without creating it. Returns (errors, warnings)."""
        r = self.call("POST", "/posts/validations", {k: body[k] for k in ("content", "mediaItems", "platforms") if k in body}, same=None)
        said = [(i["severity"], f"{i['platform']}: {i['message']}") for i in r.get("issues") or []]
        errors = [t for s, t in said if s == "error"]
        return errors or ([] if r.get("valid", True) else ["the service says the post is not valid"]), [t for s, t in said if s != "error"]

    def find(self, external) -> dict | None:
        rows = self.call("GET", "/posts", query=dict(externalId=external, limit=5)).get("data") or []
        return self._post(rows[0]) if rows else None

    def create(self, body, same) -> dict:
        return self._post(self.call("POST", "/posts", body, same=same))

    def read(self, post_id) -> dict:
        return self._post(self.call("GET", f"/posts/{post_id}"))

    def decide(self, post_id, yes: bool, comment=""):
        """Passes on a person's yes or no for a post on hold. Only a command a person typed may lead here."""
        self.call("POST", f"/posts/{post_id}/reviews", dict(decision="approve" if yes else "reject", **(dict(comment=comment[:2000]) if comment else {})))

    def remove(self, post_id):
        """Takes a post off the schedule. The service refuses once it is live."""
        self.call("DELETE", f"/posts/{post_id}")

    @staticmethod
    def _post(r) -> dict:
        leg, review = (r.get("platforms") or [{}])[0], (r.get("metadata") or {}).get("review")
        return dict(id=r["id"], status=leg.get("status") if r.get("status") not in ("draft", "scheduled", ON_HOLD) else r["status"],
                    url=leg.get("platformPostUrl"), published_at=leg.get("publishedAt"), scheduled_for=r.get("scheduledFor"),
                    error=(leg.get("error") or {}).get("message"), comment=(review.get("comment") or "") if isinstance(review, dict) else "")

    def numbers(self, post_ids) -> dict:
        """The latest stored numbers for posts already live: id -> (when they were read, numbers). A number the platform does not give is None."""
        out = {}
        for i in range(0, len(post_ids), 100):
            r = self.call("GET", "/metrics/posts", query=dict(postId=",".join(post_ids[i:i + 100]), limit=100))
            for row in r.get("data") or []:
                if row.get("syncStatus") == "synced" and row.get("lastSyncedAt"):
                    out[row["postId"]] = (row["lastSyncedAt"], row["metrics"])
        return out
