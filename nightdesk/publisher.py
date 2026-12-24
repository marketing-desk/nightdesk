"""Puts finished posts on hold at the posting service, reads back the person's yes or no, and brings the numbers home. No model runs here.

Every post is created on hold, and nothing in this file can take the hold off except `answer`, which only a typed command reaches.
A post is sent only if every file is there, its facts were checked, its account is not paused, its slot is still ahead, and the connected account has the exact name in the account file."""
from __future__ import annotations
import hashlib, json, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from . import checks, db, facts, outbox, schedule, stops
from .zernio import ON_HOLD, PostingError

LEAD_MINUTES = 120      # a slot closer than this leaves the person no time to look at the post
AHEAD_DAYS = 6          # uploaded files are kept 7 days
FOLLOW_DAYS = 30        # how long a post's numbers are collected
MOVE_DAYS = (2, 14)     # a missed post is offered again on the first free day in this range
GOING = ("scheduled", "pending", "processing", "uploading", "publishing")       # states a post can only reach once it is approved


def files(con, desk, post) -> tuple:
    """The finished files of a post in order, and the reason it has none. A copy on another platform uses its first post's files."""
    lead = con.execute("SELECT * FROM posts WHERE id=?", (post["lead_post"],)).fetchone() if post["lead_post"] else post
    folder = desk.media / lead["week"] / str(lead["id"])
    record = folder / "production.json"
    if not record.exists():
        return [], "its pictures or video are not made yet"
    r = json.loads(record.read_text())
    if r.get("missing") or not r.get("made"):
        return [], f"not finished: {len(r.get('missing') or [])} pictures or clips did not pass their checks"
    made = [folder / n for n in r["made"]]
    gone = [f.name for f in made if not f.is_file()]
    return (made, None) if not gone else ([], f"missing files: {', '.join(gone)}")


def link(desk, post, path) -> str:
    """A pin's link, tagged so a visit can be traced to the post."""
    base = desk.site.rstrip("/") + "/" + path.lstrip("/")
    return base + ("&" if "?" in base else "?") + urlencode(dict(utm_source=post["platform"], utm_medium="social", utm_campaign=post["show"],
                                                                utm_content=f"post-{post['id']}"))


def name_of(desk, post) -> str:
    return f"{desk.name}-{post['week']}-{post['id']}"


def request(desk, post, draft, account_id, urls, board=None) -> dict:
    """The whole request for one post. urls: file name -> public address.
    No label is ever asked for, in the words or through a platform's own AI or promotion switch. The person who approves the post decides."""
    tags = " ".join("#" + h.lstrip("#") for h in draft.get("hashtags") or [])
    caption = "\n\n".join(t for t in (draft.get("caption", ""), tags) if t)
    video = [u for n, u in urls.items() if n.endswith(".mp4")]
    media = [dict(type="video", url=video[0])] if video else [dict(type="image", url=u) for u in urls.values()]
    text = caption
    if post["platform"] == "tiktok":
        options = dict(privacyLevel="PUBLIC_TO_EVERYONE", allowComment=True, contentPreviewConfirmed=True, expressConsentGiven=True)
        if video:
            options.update(allowDuet=True, allowStitch=True, videoCoverTimestampMs=1000)       # the hook is on screen by then
        else:
            text = draft["hook"][:90]                    # a photo post has a short title and a separate caption
            options.update(description=caption, photoCoverIndex=0)
    elif post["platform"] == "instagram":
        options = {}
        if video:
            options.update(shareToFeed=True, thumbnailUrl=urls["cover.jpg"])
    elif post["platform"] == "youtube":                 # an upright video under 3 minutes becomes a Short by itself
        if not video:
            raise PostingError("YouTube takes only video")
        options = dict(title=draft["hook"][:100], thumbnailUrl=urls["cover.jpg"], tags=[h.lstrip("#") for h in draft.get("hashtags") or []])
    elif post["platform"] == "pinterest":
        pin = draft["pin"]
        text = pin["description"]
        options = dict(title=pin["title"][:100], boardId=board, **(dict(link=link(desk, post, pin["link_path"])) if desk.site else {}))
    else:
        raise PostingError(f"no way to post to {post['platform']} yet")
    return dict(content=text, mediaItems=media, scheduledFor=post["scheduled_at"], requiresApproval=True, timezone=desk.timezone, externalId=name_of(desk, post),
                platforms=[dict(platform=post["platform"], accountId=account_id, platformOptions=options)])


def held(con, desk, post, now) -> str | None:
    """Why a post cannot be sent, without asking the service anything."""
    if post["status"] != "ready":
        return outbox.STATUS.get(post["status"], post["status"])
    why = files(con, desk, post)[1]
    if why:
        return why
    if said := checks.disclaimer(checks.shown(json.loads(post["draft"]))):
        return f"it carries a disclaimer: \"{said}\""
    if why := facts.why_not(con, post):
        return why
    if why := stops.stopped(con, post["show"], post["platform"]):
        return f"the account is paused: {why}"
    if db.when(post["scheduled_at"]) < now + timedelta(minutes=LEAD_MINUTES):
        return "its time has passed, or is too close for anyone to look at it first"
    return None


def match(accounts, post) -> tuple:
    """The connected account with the exact platform and name in the account file, or the reason there is none."""
    same = [a for a in accounts if a["platform"] == post["platform"]]
    mine = [a for a in same if a["username"].lstrip("@").lower() == post["account"].lstrip("@").lower()]
    if not mine:
        return None, f"@{post['account']} on {post['platform']} is not connected" + (f" (connected: {', '.join('@' + a['username'].lstrip('@') for a in same)})" if same else "")
    return (mine[0], None) if mine[0]["ok"] else (None, f"@{post['account']} on {post['platform']} cannot post: {mine[0]['why']}")


def key_for(con, desk, post, extra="") -> str:
    turn = db.get_state(con, f"send_turn:{post['id']}", 0)      # goes up when a sent post is pulled back, so it can be sent again
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{name_of(desk, post)}:{turn}:{extra}"))


def due(con, now, days=AHEAD_DAYS, only=None) -> list:
    if only:
        return con.execute(f"SELECT * FROM posts WHERE id IN ({','.join('?' * len(only))}) ORDER BY scheduled_at, id", tuple(only)).fetchall()
    return con.execute("SELECT * FROM posts WHERE status='ready' AND scheduled_at>=? AND scheduled_at<=? ORDER BY scheduled_at, id",
                       (db.iso(now), db.iso(now + timedelta(days=days)))).fetchall()


def send(con, desk, service, now, days=AHEAD_DAYS, only=None, really=False) -> dict:
    """Puts finished posts on hold at the service. Without really, says what it would do and sends nothing."""
    report, accounts, boards = [], service.accounts() if service else None, {}
    for post in due(con, now, days, only):
        draft = json.loads(post["draft"])
        row = dict(post=post["id"], platform=post["platform"], account=post["account"], at=post["scheduled_at"], hook=draft.get("hook"))
        report.append(row)
        why, account, board = held(con, desk, post, now), None, None
        try:
            if not why and service:
                account, why = match(accounts, post)
            if not why and service and post["platform"] == "pinterest":
                if account["id"] not in boards:
                    boards[account["id"]] = service.boards(account["id"])
                board = boards[account["id"]].get(draft["pin"]["board"])
                why = None if board else f"the board \"{draft['pin']['board']}\" does not exist yet; run desk accounts --make-boards"
            if why:
                row["held"] = why
                continue
            if not (really and service):
                row["ready"] = True
                continue
            there = service.find(name_of(desk, post))       # sent before, but the answer never reached us
            if not there:
                urls = {f.name: service.upload(f, key_for(con, desk, post, f.name + hashlib.sha256(f.read_bytes()).hexdigest()))
                        for f in files(con, desk, post)[0] if not (f.name == "cover.jpg" and post["platform"] not in ("instagram", "youtube"))}
                body = request(desk, post, draft, account["id"], urls, board)
                errors, warnings = service.problems(body)
                if warnings:
                    row["warnings"] = warnings
                if errors:
                    row["held"] = "; ".join(errors)
                    db.note(con, "publisher", "ESCALATE", f"post {post['id']} was refused before sending: {row['held']}", now)
                    continue
                there = service.create(body, key_for(con, desk, post, "post"))
                if there["status"] != ON_HOLD:          # the hold is the only thing between a post and the public, so it is checked, not assumed
                    service.remove(there["id"])
                    raise PostingError(f"the service answered \"{there['status']}\" instead of putting it on hold, so it was taken off again")
            with con:
                con.execute("UPDATE posts SET status='waiting', external_id=? WHERE id=?", (there["id"], post["id"]))
                if not db.get_state(con, f"offered:{post['id']}"):
                    db.set_state(con, f"offered:{post['id']}", db.iso(now))
            row["sent"] = there["id"]
        except PostingError as e:
            row["failed"] = str(e)
            db.note(con, "publisher", "ESCALATE", f"post {post['id']} was not sent: {e}", now)
    return dict(sent=sum("sent" in r for r in report), ready=sum("ready" in r for r in report),
                held=sum("held" in r for r in report), failed=sum("failed" in r for r in report), posts=report)


def take_off(con, service, post):
    """Removes a post from the service and makes it an unsent draft again."""
    try:
        service.remove(post["external_id"])
    except PostingError as e:
        if e.status != 404:
            raise
    with con:
        con.execute("UPDATE posts SET status='ready', external_id=NULL WHERE id=?", (post["id"],))
        con.execute("DELETE FROM approvals WHERE post_id=?", (post["id"],))
        db.set_state(con, f"send_turn:{post['id']}", db.get_state(con, f"send_turn:{post['id']}", 0) + 1)


def pull_back(con, desk, service, post_id, now) -> dict:
    """Takes a sent post off the service. If it is sent again it is on hold again."""
    post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if not post or not post["external_id"] or post["status"] not in ("waiting", "scheduled", "failed"):
        return dict(post=post_id, failed="it is not at the posting service")
    try:
        take_off(con, service, post)
    except PostingError as e:
        return dict(post=post_id, failed=str(e))
    db.note(con, "publisher", "INFO", f"post {post_id} was taken off the schedule", now)
    return dict(post=post_id, pulled_back=True)


def answer(con, service, post_id, yes, by, note, now) -> dict:
    """A typed yes or no, for when the posting service's own page is not at hand."""
    post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if post and post["status"] == "ready" and not yes:
        return dict(post=post_id, turned_down=outbox.reject(con, [post_id], by, now, note))
    if not post or post["status"] != "waiting":
        return dict(post=post_id, failed=f"it is not on hold: {outbox.STATUS.get(post['status'], post['status']) if post else 'there is no such post'}")
    if not service:
        return dict(post=post_id, failed="no ZERNIO_API_KEY: put it in the .env file of this folder")
    try:
        service.decide(post["external_id"], yes, note)
    except PostingError as e:
        return dict(post=post_id, failed=str(e))
    return dict(post=post_id, approved=True) if yes else dict(post=post_id, turned_down=1)


def turned_down(con, service, post, note, now) -> list:
    """Records a no. A copy on another platform that nobody has answered yet goes with it."""
    with con:
        outbox.decided(con, post["id"], "rejected", "zernio", note, now)
        con.execute("UPDATE posts SET status='rejected' WHERE id=?", (post["id"],))
    rows = [dict(post=post["id"], turned_down=note or "no reason given")]
    for c in con.execute("SELECT * FROM posts WHERE lead_post=? AND status IN ('ready','waiting')", (post["id"],)).fetchall():
        try:
            if c["external_id"]:
                take_off(con, service, c)
            outbox.reject(con, [c["id"]], "zernio", now, f"copy of post {post['id']}")
            rows.append(dict(post=c["id"], turned_down=f"copy of post {post['id']}"))
        except PostingError as e:
            rows.append(dict(post=c["id"], failed=str(e)))
    return rows


def follow(con, desk, service, now) -> list:
    """Reads back every post at the service: the person's yes or no, a new time, what went live and what failed."""
    changed = []
    # A post turned down at the service stays there as a draft; the person may correct it there and schedule it after all.
    for pid in [r["id"] for r in con.execute("SELECT id FROM posts WHERE external_id IS NOT NULL AND (status IN ('waiting','scheduled') OR (status='rejected' AND scheduled_at>=?)) ORDER BY scheduled_at, id",
                                             (db.iso(now - timedelta(days=MOVE_DAYS[1])),))]:
        post = con.execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
        if not post["external_id"]:         # turned down a moment ago with the post it copies
            continue
        before = post["status"]
        try:
            r = service.read(post["external_id"])
        except PostingError as e:
            if e.status != 404:
                changed.append(dict(post=pid, failed=str(e)))
                continue
            early = before != "scheduled" or db.when(post["scheduled_at"]) > now
            r = dict(status="draft", comment="deleted at the posting service") if early else dict(status="failed", error="it is no longer at the posting service")
        s = r["status"]
        if before == "rejected" and s not in GOING + ("published",):
            continue
        if r.get("scheduled_for") and db.when(r["scheduled_for"]) != db.when(post["scheduled_at"]):
            set_time(con, desk, pid, db.when(r["scheduled_for"]))
            changed.append(dict(post=pid, moved_to=r["scheduled_for"]))
        if s == "draft":
            changed += turned_down(con, service, post, r.get("comment") or "", now)
        elif s == "published" or s in GOING:
            with con:
                if before != "scheduled":
                    outbox.decided(con, pid, "approved", "zernio", r.get("comment") or "", now)
                con.execute("UPDATE posts SET status=?, url=? WHERE id=?", ("published" if s == "published" else "scheduled", r.get("url"), pid))
            if s == "published":
                changed.append(dict(post=pid, live=r["url"]))
            elif before != "scheduled":
                changed.append(dict(post=pid, approved=True))
        elif s in ("failed", "cancelled"):
            with con:
                con.execute("UPDATE posts SET status='failed' WHERE id=?", (pid,))
            why = r.get("error") or s
            db.note(con, "publisher", "ESCALATE", f"post {pid} did not go live on {post['platform']}: {why}", now)
            changed.append(dict(post=pid, did_not_go_live=why))
        elif s != ON_HOLD:
            changed.append(dict(post=pid, failed=f"the service gave a state this program does not know: {s}"))
    return changed


def set_time(con, desk, post_id, at):
    with con:
        con.execute("UPDATE posts SET scheduled_at=?, local_time=? WHERE id=?",
                    (db.iso(at), at.astimezone(ZoneInfo(desk.timezone)).strftime("%a %d %b %H:%M"), post_id))


def move_missed(con, desk, service, now) -> list:
    """A finished post whose time went by unanswered gets a new time: the same hour on the first day its account has nothing. It is then sent on hold again."""
    rows = []
    for post in con.execute("SELECT * FROM posts WHERE status IN ('ready','waiting') AND scheduled_at<? ORDER BY scheduled_at, id",
                            (db.iso(now + timedelta(minutes=LEAD_MINUTES)),)).fetchall():
        if files(con, desk, post)[1] or (post["status"] == "waiting" and db.when(post["scheduled_at"]) >= now):
            continue
        try:
            if post["status"] == "waiting":
                if service.read(post["external_id"])["status"] != ON_HOLD:       # answered a moment ago
                    continue
                take_off(con, service, post)
        except PostingError as e:
            rows.append(dict(post=post["id"], failed=str(e)))
            continue
        tz = ZoneInfo(desk.timezone)
        clock, today = db.when(post["scheduled_at"]).astimezone(tz).time(), now.astimezone(tz).date()
        busy = {db.when(r["scheduled_at"]).astimezone(tz).date() for r in con.execute(
            "SELECT scheduled_at FROM posts WHERE platform=? AND account=? AND id<>? AND status<>'rejected' AND scheduled_at>=?", (post["platform"], post["account"], post["id"], db.iso(now)))}
        days = [today + timedelta(days=n) for n in range(MOVE_DAYS[0], MOVE_DAYS[1] + 1)]
        day = next((d for d in days if d not in busy), days[0])
        at = schedule.clear(datetime.combine(day, clock, tz), schedule.taken(con, day, desk.timezone), desk.rules["minutes_apart"])
        set_time(con, desk, post["id"], at)
        rows.append(dict(post=post["id"], moved_to=db.iso(at)))
    return rows


def views(numbers) -> int | None:
    """Pinterest counts how often a pin was shown, not views."""
    return numbers.get("views") if numbers.get("views") is not None else numbers.get("impressions")


def collect(con, service, now) -> list:
    """Stores today's numbers for every post of the last 30 days."""
    live = con.execute("SELECT * FROM posts WHERE status='published' AND external_id IS NOT NULL AND scheduled_at>=? ORDER BY scheduled_at",
                       (db.iso(now - timedelta(days=FOLLOW_DAYS)),)).fetchall()
    found, table = service.numbers([p["external_id"] for p in live]) if live else {}, []
    for post in live:
        read_at, n = found.get(post["external_id"], (None, {}))
        if not any(v is not None for v in n.values()):
            table.append(dict(post=post["id"], platform=post["platform"], waiting="no numbers yet"))
            continue
        with con:
            con.execute("INSERT OR REPLACE INTO results(post_id,observed_at,views,likes,comments,shares,saves,raw) VALUES(?,?,?,?,?,?,?,?)",
                        (post["id"], db.iso(db.when(read_at)), views(n), n.get("likes"), n.get("comments"), n.get("shares"), n.get("saves"), json.dumps(n)))
        table.append(dict(post=post["id"], platform=post["platform"], days_live=(now - db.when(post["scheduled_at"])).days, views=views(n),
                          **{k: n.get(k) for k in ("likes", "comments", "shares", "saves")}, hook=json.loads(post["draft"]).get("hook"), url=post["url"]))
    return table


def connections(desk, service, make_boards=False) -> dict:
    """Which accounts in the account file are connected, and which Pinterest boards are missing."""
    have, rows = service.accounts(), []
    for key, show in desk.shows.items():
        for platform, handle in show["accounts"].items():
            account, why = match(have, dict(platform=platform, account=handle))
            row = dict(show=key, platform=platform, account=handle, connected=bool(account))
            rows.append(row)
            if why:
                row["why"] = why
            elif platform == "pinterest":
                wanted = list(dict.fromkeys(p["board"] for p in show["pillars"].values() if p.get("board")))
                missing = [b for b in wanted if b not in service.boards(account["id"])]
                if make_boards:
                    row["boards_made"] = [b for b in missing if service.make_board(account["id"], b)]
                    missing = [b for b in missing if b not in row["boards_made"]]
                row["boards_missing"] = missing
    return dict(accounts=rows)
