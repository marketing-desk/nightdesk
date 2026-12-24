"""Reads trend-engine. This repo never collects trend data itself."""
from __future__ import annotations
import json, subprocess
from pathlib import Path
from .db import iso

KEEP = ("id", "theme", "definition", "strength", "market", "accounts", "breakout_accounts", "median_times_normal", "platforms", "direction")
WEAK_FIT = ("weak",)


class SignalError(RuntimeError):
    pass


def trim(theme: dict) -> dict:
    out = {k: theme[k] for k in KEEP if k in theme}
    out["fit"] = theme["fit"] if "fit" in theme else (theme.get("brand_fit") or {}).get("grade", "unclear")
    out["examples"] = [e["premise"] if isinstance(e, dict) else e for e in theme.get("examples", [])][:4]
    out.setdefault("direction", "steady")       # trend-engine names rising and cooling only after two full refreshes
    return out


def fetch(desk, limit=60) -> dict:
    """Free: reads what trend-engine has already stored. An account with no `trend` in its file is written without it."""
    if not desk.trend:
        return dict(niche=None, as_of=None, themes=[])
    repo = desk.trend.get("repo")
    if not repo or not Path(repo).is_dir():
        raise SignalError("the trend-engine repo was not found")
    try:
        r = subprocess.run(["uv", "run", "trend", "themes", desk.trend["niche"], "--limit", str(limit)], cwd=repo,
                           capture_output=True, text=True, timeout=300)
        data = json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        raise SignalError(f"trend-engine gave no themes: {type(e).__name__}") from e
    return dict(niche=data.get("niche"), as_of=data.get("as_of"), themes=[trim(t) for t in data.get("themes", [])])


def read(path) -> dict:
    data = json.loads(Path(path).read_text())
    return dict(niche=data.get("niche"), as_of=data.get("as_of"), themes=[trim(t) for t in data.get("themes", [])])


def save(con, data, source, now):
    con.execute("INSERT INTO signals(at,source,data) VALUES(?,?,?)", (iso(now), source, json.dumps(data)))
    con.commit()


def latest(con):
    r = con.execute("SELECT data FROM signals ORDER BY id DESC LIMIT 1").fetchone()
    return json.loads(r["data"]) if r else None


def for_pillar(data, pillar) -> list:
    by_id = {t["id"]: t for t in (data or {}).get("themes", [])}
    return [by_id[i] for i in pillar["themes"] if i in by_id]


def direction(data, pillar) -> str:
    seen = [t["direction"] for t in for_pillar(data, pillar)]
    up, down = seen.count("rising"), seen.count("cooling")
    return "rising" if up > down else "cooling" if down > up else "steady"


def trial_candidates(data, used_themes: set, never: set, most=2) -> list:
    """Themes no pillar covers yet that several accounts have had hits with, strongest first."""
    out = [t for t in (data or {}).get("themes", [])
           if t["id"] not in used_themes and t["id"] not in never and t.get("market", "target") == "target"
           and t.get("strength") in ("strong", "some") and t["fit"] not in WEAK_FIT and t["direction"] != "cooling"]
    out.sort(key=lambda t: (t["direction"] != "rising", t["strength"] != "strong", -t.get("breakout_accounts", 0)))
    return out[:most]
