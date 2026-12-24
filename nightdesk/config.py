"""Account sets: everything that differs between accounts lives in one YAML file. A brand, a site and trend data are all optional."""
from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent.parent
FORMATS = ("talking_clip", "photo_set", "pin")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MIX = dict(max_share=0.40, min_share=0.10, trial_share=0.20, max_step=0.10, min_posts=6, window_days=28, max_trials=2)
RULES = dict(brand_every=5, minutes_apart=60, repost_after_days=7)
DAILY = dict(plan_from="thu", make_days=7, video_credits_per_week=0)
MODELS = dict(planner="claude-fable-5-2", critic="claude-fable-5-2", judge="claude-fable-5-2", climber="claude-fable-5-2")


class ConfigError(ValueError):
    pass


def secret(name: str, *files) -> str:
    """A setting from the environment, or from the first of these files that has it. Never printed."""
    if os.environ.get(name):
        return os.environ[name].strip()
    for f in files:
        for line in Path(f).read_text().splitlines() if Path(f).is_file() else []:
            key, _, value = line.strip().removeprefix("export ").partition("=")
            if key.strip() == name and value.strip().strip("\"'"):
                return value.strip().strip("\"'")
    return ""


@dataclass
class Desk:
    name: str
    path: Path
    site: str
    timezone: str
    brand: str
    brand_facts: list
    audience: str
    shows: dict
    mix: dict
    rules: dict
    models: dict
    trend: dict = field(default_factory=dict)
    produce: dict = field(default_factory=dict)
    plan: dict = field(default_factory=dict)
    daily: dict = field(default_factory=dict)
    never_themes: list = field(default_factory=list)
    alerts: dict = field(default_factory=dict)

    @property
    def brand_word(self) -> str:
        """The name a brand post must say and no other post may. Empty for an account with no brand."""
        return self.name if self.brand else ""

    @property
    def data(self) -> Path:
        return self.path.parent.parent / "data"

    @property
    def db_path(self) -> Path:
        return self.data / f"{self.name}.db"

    @property
    def media(self) -> Path:
        return self.path.parent.parent / "media" / self.name

    @property
    def outbox(self) -> Path:
        return self.path.parent.parent / "outbox" / self.name


def slots(show: dict) -> list:
    """The week's posting slots in order, with 'daily' written out."""
    out = []
    for s in show["week"]:
        for day in (DAYS if s["day"] == "daily" else (s["day"],)):
            out.append(dict(day=day, time=s["time"], format=s["format"]))
    return sorted(out, key=lambda s: (DAYS.index(s["day"]), s["time"]))


def load(path) -> Desk:
    path = Path(path).expanduser().resolve()
    raw = yaml.safe_load(path.read_text())
    trend = dict(raw.get("trend") or {})
    niche = {}
    if trend.get("repo"):
        trend["repo"] = str(Path(trend["repo"]).expanduser())
        f = Path(trend["repo"]) / trend.get("niche", "")
        if f.is_file():
            niche = yaml.safe_load(f.read_text()) or {}
    brand = raw.get("brand", niche.get("brand")) or ""
    facts = (raw.get("brand_facts") or niche.get("brand_facts") or []) if brand else []
    if brand and not facts:
        raise ConfigError("a brand needs brand_facts, here or in the trend-engine niche file")
    people = (niche.get("audience") or {})
    ideal = [people.get("segments", {}).get(k, k) for k in people.get("ideal", [])]
    audience = raw.get("audience") or ("; ".join(ideal) + (f" ({', '.join(people.get('countries', []))})" if people.get("countries") else ""))
    if not audience:
        raise ConfigError("audience is needed: who the posts are for, in a sentence")
    shows = raw.get("shows") or {}
    if not shows:
        raise ConfigError("no shows")
    for key, show in shows.items():
        show.setdefault("title", key)
        show.setdefault("follow", {})
        if show.get("lead") not in show.get("accounts", {}):
            raise ConfigError(f"{key}: lead must be one of its accounts")
        for s in show.get("week") or []:
            if s.get("format") not in FORMATS or s.get("day") not in DAYS + ("daily",):
                raise ConfigError(f"{key}: bad slot {s}")
            if show["lead"] == "youtube" and s["format"] != "talking_clip":
                raise ConfigError(f"{key}: YouTube takes only video, so every slot must be a talking_clip")
        if not show.get("week"):
            raise ConfigError(f"{key}: no week")
        total = sum(p.get("share", 0) for p in show.get("pillars", {}).values())
        if abs(total - 1) > 0.001:
            raise ConfigError(f"{key}: pillar shares add up to {total:.2f}, not 1")
        for p in show["pillars"].values():
            p.setdefault("themes", [])
            p.setdefault("brand", "no")
            if p["brand"] != "no" and not brand:
                raise ConfigError(f"{key}: a pillar names the brand, but the account has none")
        if show.get("brand_account") and not brand:
            raise ConfigError(f"{key}: it is a brand account, but there is no brand")
    daily = {**DAILY, **(raw.get("daily") or {})}
    if daily["plan_from"] not in DAYS or not float(daily["video_credits_per_week"]) >= 0:
        raise ConfigError(f"daily: plan_from must be one of {', '.join(DAYS)}, and video_credits_per_week 0 or more")
    return Desk(name=raw["name"], path=path, site=raw.get("site", ""), timezone=raw.get("timezone", "UTC"), brand=brand,
                brand_facts=list(facts), audience=audience, shows=shows, mix={**MIX, **(raw.get("mix") or {})},
                rules={**RULES, **(raw.get("rules") or {})}, models={**MODELS, **(raw.get("models") or {})}, trend=trend,
                never_themes=list(raw.get("never_themes") or []), produce=dict(raw.get("produce") or {}), plan=dict(raw.get("plan") or {}), daily=daily,
                alerts=dict(raw.get("alerts") or {}))
