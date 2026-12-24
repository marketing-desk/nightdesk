"""Looks up what a draft states as fact. The critic judges the writing; this checks whether the advice is true.

The model searches the web and gives each claim a verdict, but its word is not enough: a claim counts as supported only if the page it names
was really among the search results, and code works out days of the week itself."""
from __future__ import annotations
import json
from datetime import date
from urllib.parse import urlsplit
from . import checks, llm

TEXT = {"type": "string"}
VERDICTS = ("supported", "wrong", "disputed", "not_found")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["claims"], "properties": {"claims": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["claim", "verdict", "source", "says", "fix", "date", "weekday"],
    "properties": {"claim": TEXT, "verdict": {"type": "string", "enum": list(VERDICTS)}, "source": TEXT, "says": TEXT, "fix": TEXT, "date": TEXT, "weekday": TEXT}}}}}


def page(url: str) -> str:
    """A web address without what may differ between two mentions of the same page."""
    u = urlsplit((url or "").strip())
    return f"{u.netloc.lower().removeprefix('www.')}{u.path.rstrip('/')}" if u.scheme in ("http", "https") and u.netloc else ""


def settle(claim: dict, found: set) -> dict:
    """The claim with the verdict code can stand behind."""
    c = dict(claim)
    if c.get("date") and c.get("weekday"):
        try:
            real = date.fromisoformat(c["date"]).strftime("%A")
            right = real.lower() == c["weekday"].strip().lower()
            return dict(c, verdict="supported" if right else "wrong", source="calendar", says=f"{c['date']} is a {real}", fix="" if right else f"it is a {real}")
        except ValueError:
            pass
    if c["verdict"] == "supported" and page(c["source"]) not in found:
        c.update(verdict="not_found", says="the page named was not among the search results", fix=c["fix"] or "say it as an opinion, or leave it out")
    return c


def check(desk, draft: dict, posts_on: str, search=None, version=None) -> dict:
    """{'passed', 'by', 'claims', 'problems'}. Problems have the same shape as the critic's, so the writer can mend them."""
    system, used = llm.prompt("facts", version)
    words = checks.shown(dict(draft, hashtags=[]))
    a, urls = (search or llm.search)(system, dict(post=words, posts_on=posts_on, brand=desk.brand_word, viewers=desk.audience), desk.models.get("facts", desk.models["critic"]), SCHEMA)
    found = {p for u in urls if (p := page(u))}
    claims = [settle(c, found) for c in a["claims"]]
    problems = [dict(rule="fact", detail=f'"{c["claim"]}" is {c["verdict"].replace("_", " ")}: {c["says"]}', fix=c["fix"] or "say it as an opinion, or leave it out")
                for c in claims if c["verdict"] != "supported"]
    return dict(passed=not problems, by=f"facts {used}", claims=claims, problems=problems)


def of(con, post) -> dict | None:
    """The saved check of a post. A copy on another platform says the same words, so it shares its first post's check."""
    row = con.execute("SELECT facts FROM posts WHERE id=?", (post["lead_post"] or post["id"],)).fetchone()
    return json.loads(row["facts"]) if row and row["facts"] else None


def save(con, post_id, result):
    with con:
        con.execute("UPDATE posts SET facts=? WHERE id=?", (json.dumps(result, ensure_ascii=False), post_id))


def why_not(con, post) -> str | None:
    """Why a post may not be made or sent on account of its facts."""
    f = of(con, post)
    if not f:
        return "its facts have not been checked"
    return None if f["passed"] else "a fact in it did not check out: " + "; ".join(p["detail"] for p in f["problems"])[:300]
