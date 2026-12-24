"""The last check before a draft may be made and posted: code rules first, then a model that has not seen the writer's reasoning."""
from __future__ import annotations
from . import checks, llm

SCORES = ("hook", "comment_pull", "honest", "on_pillar", "original", "voice")
RULES = ("own_story", "invented", "brand_claim", "brand_rule", "ai_disclosure", "copy", "off_pillar", "weak_hook", "no_argument", "voice",
         "not_filmable", "wrong_audience", "harm", "timing")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["verdict", "problems", "scores"], "properties": {
    "verdict": {"type": "string", "enum": ["SEND", "REVISE"]},
    "problems": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["rule", "detail", "fix"], "properties": {
        "rule": {"type": "string", "enum": list(RULES)}, "detail": {"type": "string"}, "fix": {"type": "string"}}}},
    "scores": {"type": "object", "additionalProperties": False, "required": list(SCORES),
               "properties": {k: {"type": "integer", "minimum": 1, "maximum": 5} for k in SCORES}}}}


def brief(desk, show_key, slot, pillar, themes) -> dict:
    """What the critic is told about the slot. Never the writer's reasons."""
    show = desk.shows[show_key]
    return dict(brand=desk.brand, brand_facts=desk.brand_facts, audience=desk.audience, show=dict(title=show["title"], about=show["about"], voice=show["voice"]),
                slot=dict(posts_on=slot["at"].strftime("%A %d %B %Y") if slot.get("at") else slot.get("posts_on", ""),
                          format=slot["format"], platform=slot["platform"], brand=slot["brand"],
                          pillar=dict(title=pillar["title"], about=pillar["about"])),
                examples_the_writer_saw=[e for t in themes for e in t.get("examples", [])])


def clean(draft: dict) -> dict:
    return {k: v for k, v in draft.items() if k not in ("slot", "source_theme", "premise")}


def judge(desk, show_key, slot, pillar, themes, draft, ask=llm.ask, version=None) -> dict:
    """{'passed', 'by', 'problems', 'scores'}. Code rules fail fast and cost nothing."""
    boards = [p["extra"]["board"] for p in [pillar] if p.get("extra", {}).get("board")]
    found = checks.check(draft, slot, desk.brand_word, boards)
    if found:
        return dict(passed=False, by="code", problems=found, scores={})
    system, used = llm.prompt("critic", version)
    a = ask(system, dict(brief(desk, show_key, slot, pillar, themes), draft=clean(draft)), desk.models["critic"], SCHEMA)
    problems = [p for p in a.get("problems", []) if p.get("rule") in RULES]
    passed = a.get("verdict") == "SEND" and not problems
    if a.get("verdict") == "REVISE" and not problems:
        problems = [dict(rule="voice", detail="the critic asked for a revision without naming a rule", fix="tighten the draft")]
    return dict(passed=passed, by=f"critic {used}", problems=problems, scores=a.get("scores", {}))
