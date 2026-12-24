"""Moves pillar shares up and down. Pure arithmetic: no model, no network, so every move can be tested and explained."""
from __future__ import annotations
import math
from datetime import timedelta
from statistics import median
from .db import iso, when

TREND = dict(rising=1.0, steady=0.0, cooling=-1.0)
PHASE_DOWN_WEEKS, RETIRE_WEEKS = 4, 8
TRIAL_WINS = 3


def fit_bounds(shares: dict, total: float, low: float, high: float) -> dict:
    """Scales shares to add up to total while keeping each between low and high."""
    if not shares:
        return {}
    low, high = min(low, total / len(shares)), max(high, total / len(shares))
    out, free = dict(shares), set(shares)
    for _ in range(len(shares) + 1):
        fixed = sum(out[k] for k in out if k not in free)
        loose = sum(out[k] for k in free)
        if not free or loose <= 0:
            break
        scale = (total - fixed) / loose
        hit = False
        for k in list(free):
            v = out[k] * scale
            if v < low - 1e-9 or v > high + 1e-9:
                out[k] = low if v < low else high
                free.discard(k)
                hit = True
        if not hit:
            for k in free:
                out[k] *= scale
            break
    if not free:        # everything is pinned at a bound; spread what is left evenly
        gap = (total - sum(out.values())) / len(out)
        out = {k: v + gap for k, v in out.items()}
    return {k: round(v, 4) for k, v in out.items()}


def review(pillars: list, stats: dict, direction: dict, mix: dict, today) -> tuple:
    """pillars: rows from the database. stats: key -> ratios against the account's normal, oldest first.
    direction: key -> rising, steady or cooling. Returns (new rows, changes with reasons)."""
    rows = {p["key"]: dict(p) for p in pillars}
    why = {}
    for key, p in rows.items():
        ratios = stats.get(key, [])
        if p["status"] == "trial":
            if len(ratios) >= mix["min_posts"]:
                wins = sum(r > 1 for r in ratios[:mix["min_posts"]])
                if wins >= TRIAL_WINS:
                    p.update(status="active", share=mix["min_share"], below_since=None)
                    why[key] = f"trial passed: {wins} of its first {mix['min_posts']} posts beat the account's normal"
                else:
                    p.update(status="retired", share=0.0)
                    why[key] = f"trial failed: {wins} of its first {mix['min_posts']} posts beat the account's normal"
            continue
        if p["status"] != "active" or p["locked"]:
            continue
        trend = TREND.get(direction.get(key, "steady"), 0.0)
        own = None
        if len(ratios) >= mix["min_posts"]:
            mid = median(ratios)
            own = max(-1.0, min(1.0, math.log2(max(mid, 0.01))))
            p["below_since"] = (p.get("below_since") or iso(today)) if mid < 1 else None
        weeks = (today - when(p["below_since"])).days / 7 if p.get("below_since") else 0
        if weeks >= RETIRE_WEEKS or (weeks >= PHASE_DOWN_WEEKS and trend < 0):
            p.update(status="retired", share=0.0)
            why[key] = f"retired: below the account's normal for {weeks:.0f} weeks" + (" and cooling outside" if trend < 0 else "")
            continue
        if weeks >= PHASE_DOWN_WEEKS:
            p["share"] = max(mix["min_share"], p["share"] - mix["max_step"])
            why[key] = f"cut: below the account's normal for {weeks:.0f} weeks"
            continue
        weight = 0.0 if own is None else min(0.8, len(ratios) / (4 * mix["min_posts"]) + 0.4)
        score = weight * (own or 0) + (1 - weight) * trend
        if abs(score) >= 0.05:
            p["share"] = p["share"] + mix["max_step"] * score
            parts = ([f"own posts typically {median(ratios):.1f} times normal over {len(ratios)} posts"] if own is not None else []) + \
                    ([f"{direction[key]} outside"] if trend else [])
            why[key] = ("raised: " if score > 0 else "lowered: ") + ", ".join(parts)
    active = {k: p for k, p in rows.items() if p["status"] == "active"}
    locked = sum(p["share"] for p in active.values() if p["locked"])
    fitted = fit_bounds({k: p["share"] for k, p in active.items() if not p["locked"]}, 1 - locked, mix["min_share"], mix["max_share"])
    changes = []
    for key, p in rows.items():
        old = next(x for x in pillars if x["key"] == key)
        if key in fitted:
            p["share"] = fitted[key]
        if abs(p["share"] - old["share"]) >= 0.005 or p["status"] != old["status"]:
            changes.append(dict(key=key, old_share=old["share"], new_share=p["share"], old_status=old["status"], new_status=p["status"],
                                reason=why.get(key, "rebalanced to make room for the other changes")))
    return list(rows.values()), changes


def stats(con, show, platform, today, window_days=28, mature_days=3) -> dict:
    """Each pillar's posts as a multiple of the show's normal views on its lead platform, oldest first."""
    rows = con.execute(
        """SELECT p.id, p.pillar, p.scheduled_at,
                  (SELECT views FROM results r WHERE r.post_id=p.id AND views IS NOT NULL ORDER BY observed_at DESC LIMIT 1) views
           FROM posts p WHERE p.show=? AND p.platform=? AND p.status='published' AND p.scheduled_at>=? AND p.scheduled_at<=?
           ORDER BY p.scheduled_at""",
        (show, platform, iso(today - timedelta(days=window_days)), iso(today - timedelta(days=mature_days)))).fetchall()
    seen = [r for r in rows if r["views"] is not None]
    if len(seen) < 3:
        return {}
    normal = max(1, median(r["views"] for r in seen))
    out = {}
    for r in seen:
        out.setdefault(r["pillar"], []).append(r["views"] / normal)
    return out


def apply(con, show, new_rows, changes, today):
    with con:
        for p in new_rows:
            con.execute("UPDATE pillars SET share=?, status=?, below_since=? WHERE show=? AND key=?",
                        (p["share"], p["status"], p.get("below_since"), show, p["key"]))
        for c in changes:
            con.execute("INSERT INTO pillar_history(at,show,key,old_share,new_share,old_status,new_status,reason) VALUES(?,?,?,?,?,?,?,?)",
                        (iso(today), show, c["key"], c["old_share"], c["new_share"], c["old_status"], c["new_status"], c["reason"]))


def may_repost(con, post_id, today, after_days=7) -> bool:
    """The brand account may repost a themed post once it is old enough and has beaten its show's normal."""
    p = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if not p or p["status"] != "published" or when(p["scheduled_at"]) > today - timedelta(days=after_days):
        return False
    ratios = stats(con, p["show"], p["platform"], today, window_days=90)
    views = con.execute("SELECT views FROM results WHERE post_id=? AND views IS NOT NULL ORDER BY observed_at DESC LIMIT 1", (post_id,)).fetchone()
    if not ratios or not views:
        return False
    normal = median([r["views"] for r in con.execute(
        """SELECT (SELECT views FROM results r WHERE r.post_id=p.id AND views IS NOT NULL ORDER BY observed_at DESC LIMIT 1) views
           FROM posts p WHERE p.show=? AND p.platform=? AND p.status='published'""", (p["show"], p["platform"])) if r["views"] is not None])
    return views["views"] > normal
