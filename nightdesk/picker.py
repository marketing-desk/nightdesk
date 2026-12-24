"""Chooses between two posts head to head. The same instructions are scored on pairs of real videos whose results are known
(`desk eval judge`), so how often the picker is right is a measured number, not a hope."""
from __future__ import annotations
import hashlib, re
from . import llm

PICK = {"type": "object", "additionalProperties": False, "required": ["hit", "sure", "why"], "properties": {
    "hit": {"type": "string", "enum": ["A", "B"]}, "sure": {"type": "integer", "minimum": 50, "maximum": 100}, "why": {"type": "string"}}}


def opening(platform: str, words_on_screen: str, shot: str, first_words: str = "") -> dict:
    """The first three seconds of a post, which is all an idea on paper has. Real videos are cut down to the same shape for the test."""
    return dict(platform=platform, words_on_screen_at_start=words_on_screen or "", opening_shot=shot or "", first_words_said=" ".join((first_words or "").split()[:20]))


def whole(platform: str, draft: dict) -> dict:
    """A finished draft in the shape the real videos are described in, so the picker reads both the same way."""
    clips, slides, pin = draft.get("clips") or [], draft.get("slides") or [], draft.get("pin") or {}
    shot = f'{clips[0].get("doing", "")} {clips[0].get("setting", "")}'.strip() if clips else slides[0].get("image", "") if slides else pin.get("image", "")
    happens = [c.get("doing", "") for c in clips] or [f'{s.get("text", "")} ({s.get("image", "")})' for s in slides] or [pin.get("title", "")]
    return dict(platform=platform, seconds=sum(c.get("seconds") or 0 for c in clips), words_on_screen_at_start=draft.get("hook", ""), opening_shot=shot,
                sound="talking" if clips else "none", said=" ".join(c.get("say", "") for c in clips), what_happens=happens,
                ends_with=(clips[-1].get("say", "") if clips else slides[-1].get("text", "") if slides else pin.get("overlay", "")),
                asks_viewer_to=draft.get("comment_prompt", ""), caption=draft.get("caption") or pin.get("description", ""))


def points(system: str) -> tuple:
    """(names, schema) of the points a grader's instructions ask for: every line that starts "- `name`:"."""
    names = re.findall(r"^- `(\w+)`:", system, flags=re.M)
    return names, {"type": "object", "additionalProperties": False, "required": [*names, "note"], "properties": {
        **{n: {"type": "integer", "minimum": 1, "maximum": 5} for n in names}, "note": {"type": "string"}}}


def grade(desk, card: dict, ask=llm.ask, version=None) -> dict:
    """One post graded alone on the grader's points: {'total', each point, 'note'}. The same grader is scored on real videos by `desk eval judge`."""
    system, _ = llm.prompt("judge", version)
    names, schema = points(system)
    a = ask(system, card, desk.models["judge"], schema)
    return dict(a, total=sum(a[n] for n in names))


def pick(desk, a: dict, b: dict, ask=llm.ask, version=None) -> dict:
    """{'hit': 'A' or 'B', 'sure': 50-100, 'why'} for two descriptions of the same shape."""
    system, used = llm.prompt("picker", version)
    out = ask(system, dict(A=a, B=b), desk.models.get("picker", desk.models["judge"]), PICK)
    return dict(out, by=f"picker {used}")


def best(desk, cards: list, ask=llm.ask, version=None) -> tuple:
    """(order, log): every card's place after a knockout, best first, and each comparison made.
    Which card is shown as A is fixed by the cards' own text, so a rerun asks the same question the same way."""
    alive, out, log = list(range(len(cards))), [], []
    while len(alive) > 1:
        nxt = []
        for i in range(0, len(alive) - 1, 2):
            x, y = alive[i], alive[i + 1]
            if int(hashlib.sha256(repr((cards[x], cards[y])).encode()).hexdigest()[:2], 16) % 2:
                x, y = y, x
            try:
                p = pick(desk, cards[x], cards[y], ask, version)
            except llm.ModelError as e:
                p = dict(hit="A", sure=50, why=f"no answer: {e}")
            won, lost = (x, y) if p["hit"] == "A" else (y, x)
            log.append(dict(won=won, lost=lost, sure=p["sure"], why=p["why"]))
            nxt.append(won)
            out.insert(0, lost)         # later losers are better than earlier ones
        if len(alive) % 2:
            nxt.append(alive[-1])
        alive = nxt
    return alive + out, log
