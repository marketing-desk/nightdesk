"""Which pillar and which time each post of the week gets. Code only, so the mix and the spacing rules cannot drift."""
from __future__ import annotations
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from . import config, db

OVERDUE = 2     # posts past the brand interval before an "ok" pillar carries the brand post


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def weights(pillars: list, mix: dict) -> dict:
    active = [p for p in pillars if p["status"] == "active"]
    trials = [p for p in pillars if p["status"] == "trial"]
    part = mix["trial_share"] if trials else 0.0
    out = {p["key"]: p["share"] * (1 - part) for p in active}
    out.update({p["key"]: part / len(trials) for p in trials})
    return out


def allocate(pillars: list, n: int, mix: dict, brand_every: int, since_brand: int, brand_account=False) -> tuple:
    """Picks a pillar for each of n posts. Each pillar earns its share per post and spends 1 when picked, so over the
    weeks every pillar gets its share exactly, small ones included. Returns (picks, credits, since_brand)."""
    w = weights(pillars, mix)
    by_key = {p["key"]: p for p in pillars}
    credit = {k: by_key[k]["credit"] for k in w}
    picks, last = [], None
    for _ in range(n):
        for k in w:
            credit[k] += w[k]
        allowed = [k for k in w if brand_account or by_key[k]["brand"] != "always" or since_brand >= brand_every - 1] or list(w)
        fresh = [k for k in allowed if k != last] or allowed        # avoid the same pillar twice running when there is a choice
        best = max(fresh, key=lambda k: (round(credit[k], 6), w[k], k))
        if credit[best] < max(credit[k] for k in allowed) - 1:      # but never let a pillar fall a whole post behind
            best = max(allowed, key=lambda k: (round(credit[k], 6), w[k], k))
        credit[best] -= 1
        kind = by_key[best]["brand"]
        brand = brand_account or (kind == "always" and since_brand >= brand_every - 1) or (kind == "ok" and since_brand >= brand_every - 1 + OVERDUE)
        since_brand = 0 if brand else since_brand + 1
        picks.append(dict(pillar=best, brand=bool(brand)))
        last = best
    return picks, credit, since_brand


def at(week: date, day: str, clock: str, tz: str) -> datetime:
    h, m = map(int, clock.split(":"))
    d = week + timedelta(days=config.DAYS.index(day))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ZoneInfo(tz))


def clear(t: datetime, taken: list, minutes: int) -> datetime:
    """Moves a post later until it is at least `minutes` from every other post of ours."""
    gap = timedelta(minutes=minutes)
    while any(abs(t - o) < gap for o in taken):
        t += gap
    return t


def taken(con, around: date, tz: str) -> list:
    lo = datetime(around.year, around.month, around.day, tzinfo=ZoneInfo(tz)) - timedelta(days=2)
    rows = con.execute("SELECT scheduled_at FROM posts WHERE status NOT IN ('rejected') AND scheduled_at>=? AND scheduled_at<=?",
                       (db.iso(lo), db.iso(lo + timedelta(days=12))))
    return [db.when(r["scheduled_at"]) for r in rows]


def week_slots(con, desk, show_key: str, week: date) -> tuple:
    """The show's posts for the week: pillar, brand flag, platform and time for each, and the state to save if they are kept."""
    show = desk.shows[show_key]
    pillars = db.pillars(con, show_key)
    slots = config.slots(show)
    since = db.get_state(con, f"since_brand:{show_key}", desk.rules["brand_every"] - 1)
    picks, credit, since = allocate(pillars, len(slots), desk.mix, desk.rules["brand_every"], since, bool(show.get("brand_account")))
    busy = taken(con, week, desk.timezone)
    out = []
    for i, (s, pick) in enumerate(zip(slots, picks), 1):
        t = clear(at(week, s["day"], s["time"], desk.timezone), busy, desk.rules["minutes_apart"])
        busy.append(t)
        follows = []
        for platform, f in show["follow"].items():
            if platform == "youtube" and s["format"] != "talking_clip":     # it takes only video
                continue
            ft = clear(at(week, s["day"], f["time"], desk.timezone) + timedelta(days=f.get("days", 1)), busy, desk.rules["minutes_apart"])
            busy.append(ft)
            follows.append(dict(platform=platform, account=show["accounts"][platform], at=ft))
        out.append(dict(slot=i, format=s["format"], platform=show["lead"], account=show["accounts"][show["lead"]], at=t, follows=follows, **pick))
    return out, dict(credit=credit, since_brand=since)
