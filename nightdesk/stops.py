"""Stops an account by itself when something is wrong, and keeps one open alert per problem until it is over. No model runs here.

A stopped account gets nothing new: nothing is sent to it, and if it is its show's first account nothing is written or made for the show.
Only `desk resume`, typed by a person, starts it again. Posts already approved at the posting service are left alone: a person said yes to them."""
from __future__ import annotations
import hashlib, json, re
from datetime import timedelta
from statistics import median
from . import db
from .mail import MailError

FAILS = 2               # posts in a row that did not go live
LAST, FLOOR = 3, 0.30   # each of the last 3 posts under 30% of the account's normal. On 130 real accounts this stopped one about once per 100 posts;
                        # comparing averages instead, as other tools do, did it 6 times per 100, because one hit lifts the average for weeks
BEFORE = (8, 20)        # the normal is the median of this many posts before those (at least, at most)
SETTLED = (3, 6)        # days live at which posts are compared, so a new post is never held against one that had a month to grow
SMALLEST = 20           # below this many views as a normal, a drop means nothing


def stopped(con, show, platform) -> str | None:
    s = db.get_state(con, f"stop:{show}:{platform}")
    return s and s["why"]


def reason(con, show, platform, now) -> str | None:
    """Why this account should stop now, from its own posts since a person last started it again."""
    since = db.get_state(con, f"resumed:{show}:{platform}", "")
    ended = con.execute("SELECT status FROM posts WHERE show=? AND platform=? AND status IN ('published','failed') AND scheduled_at>? ORDER BY scheduled_at DESC, id DESC LIMIT ?",
                        (show, platform, since, FAILS)).fetchall()
    if len(ended) == FAILS and all(r["status"] == "failed" for r in ended):
        return f"its last {FAILS} posts did not go live"
    rows = con.execute("""SELECT p.scheduled_at, (SELECT views FROM results r WHERE r.post_id=p.id AND views IS NOT NULL
                            AND julianday(r.observed_at)-julianday(p.scheduled_at) BETWEEN ? AND ? ORDER BY observed_at LIMIT 1) views
                          FROM posts p WHERE show=? AND platform=? AND status='published' AND scheduled_at>=? ORDER BY scheduled_at, id""",
                       (*SETTLED, show, platform, db.iso(now - timedelta(days=120)))).fetchall()
    seen = [r for r in rows if r["views"] is not None]
    last, before = seen[-LAST:], [r["views"] for r in seen[-LAST - BEFORE[1]:-LAST]]
    if len(before) < BEFORE[0] or any(r["scheduled_at"] <= since for r in last):
        return None
    normal = median(before)
    if normal >= SMALLEST and max(r["views"] for r in last) < FLOOR * normal:
        return f"its last {LAST} posts had {', '.join(str(r['views']) for r in last)} views after {SETTLED[0]} days, and {normal:.0f} is normal for it"
    return None


def check(con, desk, now) -> list:
    """Stops every account that has a reason to. Returns the accounts that are stopped."""
    rows = []
    for show, s in desk.shows.items():
        for platform, handle in s["accounts"].items():
            why = stopped(con, show, platform)
            if not why and (why := reason(con, show, platform, now)):
                with con:
                    db.set_state(con, f"stop:{show}:{platform}", dict(at=db.iso(now), why=why))
                alert(con, f"stop:{show}:{platform}", f"@{handle} on {platform} is paused: {why}. Look at the account, then start it again with: "
                      f"desk resume accounts/{desk.path.name} --show {show} --platform {platform}", now)
            if why:
                rows.append(dict(show=show, platform=platform, account=handle, paused=why))
    return rows


def resume(con, desk, show, platform, now) -> dict:
    """Starts an account again. What happened before now is not held against it a second time."""
    if platform not in desk.shows.get(show, {}).get("accounts", {}):
        return dict(failed=f"there is no {platform} account for {show}")
    was = stopped(con, show, platform)
    if not was:
        return dict(show=show, platform=platform, failed="it is not paused")
    with con:
        con.execute("DELETE FROM state WHERE key=?", (f"stop:{show}:{platform}",))
        db.set_state(con, f"resumed:{show}:{platform}", db.iso(now))
    clear(con, f"stop:{show}:{platform}")
    db.note(con, "stops", "INFO", f"{show} on {platform} was started again by a person; it was paused because {was}", now)
    return dict(show=show, platform=platform, resumed=True, was_paused_because=was)


def connections(con, rows, now):
    """An alert for an account that was connected and no longer is. One that was never connected is only not set up yet."""
    for r in rows:
        key = f"connection:{r['show']}:{r['platform']}"
        if r["connected"]:
            with con:
                db.set_state(con, f"seen:{key}", True)
            clear(con, key)
        elif db.get_state(con, f"seen:{key}"):
            alert(con, key, f"@{r['account']} on {r['platform']} has lost its connection, so nothing is sent to it. Connect it again at Zernio. ({r.get('why')})", now)


def alert(con, key, text, now):
    """Opens an alert unless the same problem already has one."""
    if not db.get_state(con, f"alert:{key}"):
        with con:
            db.set_state(con, f"alert:{key}", dict(at=db.iso(now), text=text, told=False))
        db.note(con, "stops", "ALERT", text, now)


def clear(con, key):
    with con:
        con.execute("DELETE FROM state WHERE key=?", (f"alert:{key}",))


def alerts(con) -> list:
    """Every problem that is still open, oldest first."""
    rows = [dict(json.loads(r["value"]), key=r["key"][6:]) for r in con.execute("SELECT key, value FROM state WHERE key LIKE 'alert:%'")]
    return sorted(rows, key=lambda a: (a["at"], a["key"]))


def tell(con, send=None) -> dict:
    """Emails the alerts nobody has been told about, all in one. send is None when email is not set up, and in every trial run: they then wait in `desk status`."""
    new = [a for a in alerts(con) if not a["told"]]
    if not new or not send:
        return dict(open=len(alerts(con)), told=0)
    first = re.split(r"[:,.] ", new[0]["text"])[0]
    subject = f"Nightdesk: {first}" + (f", and {len(new) - 1} more" if len(new) > 1 else "")
    same = hashlib.sha256(json.dumps([[a["key"], a["at"]] for a in new]).encode()).hexdigest()
    try:
        send(subject[:150], "\n\n".join(a["text"] for a in new), same)
    except MailError as e:          # tried again on the next run
        return dict(open=len(alerts(con)), told=0, failed=str(e))
    with con:
        for a in new:
            db.set_state(con, f"alert:{a['key']}", dict(at=a["at"], text=a["text"], told=True))
    return dict(open=len(alerts(con)), told=len(new))
