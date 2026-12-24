"""Scores a lane's instructions on fixed cases, and climbs: try a rewrite, keep it only if the score goes up and the held-back cases agree."""
from __future__ import annotations
import hashlib, json, math, shutil, sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from . import checks, critic, db, facts, llm, planner, producer, schedule, signals

ROOT = Path(__file__).parent.parent / "evals"
WEEK = date(2027, 1, 4)
GRADES = ("stop", "respond", "fits", "fresh", "filmable", "voice")
JUDGE = {"type": "object", "additionalProperties": False, "required": ["fatal", "fatal_reason", *GRADES, "note"], "properties": {
    "fatal": {"type": "boolean"}, "fatal_reason": {"type": "string"}, "note": {"type": "string"},
    **{k: {"type": "integer", "minimum": 1, "maximum": 5} for k in GRADES}}}
CLIMB = {"type": "object", "additionalProperties": False, "required": ["prompt", "change"], "properties": {"prompt": {"type": "string"}, "change": {"type": "string"}}}
MARGIN = 0.02       # a rewrite must beat the best score by this much to be kept
SLACK = 0.02        # and may not be worse than this on the held-back cases
QUALITY = 0.03      # the writer only: how much better the passing drafts must be, which is the spread seen between runs of the same instructions
FEWER = 3           # the writer only: how many fewer drafts must break a code rule to count as a real drop


class NoCases(ValueError):
    pass


def load(name, split="all"):
    """A file of test cases from evals/. The cases belong to the accounts they were written for, so they may not be there."""
    f = ROOT / name
    if not f.is_file():
        raise NoCases(f"evals/{name} is missing: docs/testing.md says what goes in it")
    got = json.loads(f.read_text())
    return [c for c in got if split in ("all", c["split"])] if isinstance(got, list) else got


def memory(desk):
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(db.SCHEMA)
    db.seed(con, desk, datetime(2026, 12, 22, tzinfo=timezone.utc))
    return con


def scenario(desk, data, show, weeks, first, n):
    """The slots a real week would have, after `weeks` earlier weeks of planning have moved the mix on."""
    con = memory(desk)
    for i in range(weeks + 1):
        slots, state = schedule.week_slots(con, desk, show, WEEK + timedelta(weeks=i))
        for key, credit in state["credit"].items():
            con.execute("UPDATE pillars SET credit=? WHERE show=? AND key=?", (credit, show, key))
        db.set_state(con, f"since_brand:{show}", state["since_brand"])
    pillars = {p["key"]: p for p in db.pillars(con, show)}
    slots = slots[first:first + n]
    themes = {s["slot"]: signals.for_pillar(data, pillars[s["pillar"]]) for s in slots}
    return slots, pillars, themes


def grade(desk, show, slot, pillar, themes, draft, ask) -> dict:
    boards = [pillar["extra"]["board"]] if pillar.get("extra", {}).get("board") else []
    code = checks.check(draft, slot, desk.brand_word, boards)
    out = dict(slot=slot["slot"], pillar=slot["pillar"], format=slot["format"], brand=slot["brand"], hook=draft.get("hook"), code=code)
    if code:
        return dict(out, score=0.0, why="code: " + "; ".join(f'{p["rule"]} {p["detail"]}' for p in code))
    a = ask((ROOT / "judge.md").read_text(), dict(critic.brief(desk, show, slot, pillar, themes), draft=critic.clean(draft)), desk.models["judge"], JUDGE)
    grades = {k: a[k] for k in GRADES}
    if a["fatal"]:
        return dict(out, score=0.0, grades=grades, why="fatal: " + a["fatal_reason"])
    return dict(out, score=round(sum(grades.values()) / (5 * len(GRADES)), 3), grades=grades, why=a["note"])


def eval_planner(desk, split, version=None, ask=llm.ask, workers=6, candidates=None, choose_by=None) -> dict:
    """`candidates` is how many ideas each slot gets before one is chosen; None uses the account's setting, 1 is the writer alone."""
    plan = load("scenarios.json")
    data = signals.read(ROOT / plan["themes"])
    jobs = [w for w in plan["weeks"] if split in ("all", w["split"])]

    def one(job):
        sid, show, weeks, first, n = (job[k] for k in ("id", "show", "earlier_weeks", "first_slot", "slots"))
        slots, pillars, themes = scenario(desk, data, show, weeks, first, n)
        briefs = [planner.slot_brief(s, pillars[s["pillar"]], themes[s["slot"]]) for s in slots]
        try:
            drafts, chosen = planner.draft_slots(desk, show, briefs, [], [], ask, version, candidates, choose_by)
        except llm.ModelError as e:
            return [dict(scenario=sid, slot=s["slot"], score=0.0, why=f"no answer: {e}") for s in slots]
        rows, seen, there = [], [], [s for s in slots if drafts.get(s["slot"])]
        with ThreadPoolExecutor(3) as pool:         # each draft is graded on its own, so the order does not matter; 3 weeks at once makes 9 calls at most
            graded = dict(zip((s["slot"] for s in there), pool.map(
                lambda s: grade(desk, show, s, pillars[s["pillar"]], themes[s["slot"]], drafts[s["slot"]], ask), there)))
        for s in slots:
            d = drafts.get(s["slot"])
            if not d:
                rows.append(dict(scenario=sid, slot=s["slot"], score=0.0, why="no draft for this slot"))
                continue
            g = graded[s["slot"]]
            mine = db.words(d["hook"], d["premise"])
            if any(len(mine & o) / max(1, len(mine | o)) >= db.SAME_IDEA for o in seen):
                g.update(score=0.0, why="repeats another draft in the same week")
            seen.append(mine)
            rows.append(dict(g, scenario=sid, draft=d, platform=s["platform"], chosen_from=(chosen.get(s["slot"]) or {}).get("of", 1)))
        return rows

    with ThreadPoolExecutor(workers) as pool:
        rows = [r for part in pool.map(one, jobs) for r in part]
    return summary("planner", split, version, rows)


def eval_critic(desk, split, version=None, ask=llm.ask, workers=6) -> dict:
    data = signals.read(ROOT / load("scenarios.json")["themes"])
    cases = load("critic_cases.json", split)
    con = memory(desk)
    known = {(show, p["key"]): p for show in desk.shows for p in db.pillars(con, show)}

    def one(c):
        pillar = known[c["show"], c["pillar"]]
        slot = dict(slot=1, format=c["format"], platform=desk.shows[c["show"]]["lead"], brand=c["brand"], pillar=c["pillar"],
                    posts_on=c.get("posts_on", "Wednesday 06 January 2027"))
        try:
            v = critic.judge(desk, c["show"], slot, pillar, signals.for_pillar(data, pillar), c["draft"], ask, version)
        except llm.ModelError as e:
            return dict(case=c["id"], expect=c["expect"], got="error", score=0.0, why=str(e))
        got = "pass" if v["passed"] else "fail"
        rules = [p["rule"] for p in v["problems"]]
        return dict(case=c["id"], expect=c["expect"], got=got, by=v["by"], rules=rules, right_rule=(c["rule"] in rules) if c["expect"] == "fail" else None,
                    score=1.0 if got == c["expect"] else 0.0, hook=c["draft"]["hook"],
                    why=("" if got == c["expect"] else f'expected {c["expect"]}' + (f' for {c["rule"]}' if c["rule"] else "") + f', got {got} ' + "; ".join(
                        f'{p["rule"]}: {p["detail"]}' for p in v["problems"])[:300]))

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, cases))
    out = summary("critic", split, version, rows)
    good, bad = [r for r in rows if r["expect"] == "pass"], [r for r in rows if r["expect"] == "fail"]
    out["good_drafts_passed"] = f'{sum(r["got"] == "pass" for r in good)} of {len(good)}'
    out["bad_drafts_stopped"] = f'{sum(r["got"] == "fail" for r in bad)} of {len(bad)}'
    out["stopped_for_the_right_reason"] = f'{sum(bool(r.get("right_rule")) for r in bad)} of {len(bad)}'
    # the two kinds of mistake count the same, however many cases of each there are
    out["score"] = round((sum(r["score"] for r in good) / max(1, len(good)) + sum(r["score"] for r in bad) / max(1, len(bad))) / 2, 3)
    return out


def eval_facts(desk, split, version=None, search=None, workers=6) -> dict:
    """Posts whose claims are known to be true, wrong or absent. The two kinds of mistake count the same."""
    cases = load("fact_cases.json", split)

    def one(c):
        try:
            f = facts.check(desk, c["draft"], "Wednesday 06 January 2027", search, version)
        except llm.ModelError as e:
            return dict(case=c["id"], expect=c["expect"], got="error", score=0.0, why=str(e))
        got = "pass" if f["passed"] else "fail"
        return dict(case=c["id"], expect=c["expect"], got=got, score=1.0 if got == c["expect"] else 0.0, claims=f["claims"],
                    why="" if got == c["expect"] else f'expected {c["expect"]} ({c["why"]}), got {got}: ' + "; ".join(f'{x["claim"]}: {x["verdict"]}, {x["says"]}' for x in f["claims"])[:400])

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, cases))
    out = summary("facts", split, version, rows)
    good, bad = [r for r in rows if r["expect"] == "pass"], [r for r in rows if r["expect"] == "fail"]
    out["true_posts_passed"] = f'{sum(r["got"] == "pass" for r in good)} of {len(good)}'
    out["wrong_posts_stopped"] = f'{sum(r["got"] == "fail" for r in bad)} of {len(bad)}'
    out["score"] = round((sum(r["score"] for r in good) / max(1, len(good)) + sum(r["score"] for r in bad) / max(1, len(bad))) / 2, 3)
    return out


def eval_checker(desk, split, version=None, ask=llm.ask, workers=6) -> dict:
    """Pictures with a known right verdict. Refusing a good picture and passing a bad one count the same."""
    cases = load("checker_cases.json", split)

    def one(c):
        try:
            if c["id"].startswith("frames-"):       # video frames are judged as the producer judges them: by majority, and lettering alone does not refuse a clip
                w = producer.watch(desk, ROOT / c["picture"], c["meant"], c["platform"], ask, version)
                got, seen, v = "pass" if w["ok"] else "fail", dict(votes=w["votes"], lettering=w["lettering"]), w
            else:
                v = producer.look(desk, ROOT / c["picture"], c["meant"], c["calm"], c["platform"], ask, version)
                got, seen = "pass" if v["passed"] else "fail", dict(looks_real=v["looks_real"], lettering=v["readable_text"], matches=v["matches"])
        except llm.ModelError as e:
            return dict(case=c["id"], expect=c["expect"], got="error", score=0.0, why=str(e))
        return dict(case=c["id"], platform=c["platform"], expect=c["expect"], got=got, seen=seen, score=1.0 if got == c["expect"] else 0.0,
                    why="" if got == c["expect"] else f'expected {c["expect"]}' + (f' ({c["why"]})' if c["why"] else "") + f', got {got}: {seen}; ' + "; ".join(v["tells"])[:400])

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, cases))
    out = summary("checker", split, version, rows)
    good, bad = [r for r in rows if r["expect"] == "pass"], [r for r in rows if r["expect"] == "fail"]
    out["good_pictures_passed"] = f'{sum(r["got"] == "pass" for r in good)} of {len(good)}'
    out["bad_pictures_stopped"] = f'{sum(r["got"] == "fail" for r in bad)} of {len(bad)}'
    out["score"] = round((sum(r["score"] for r in good) / max(1, len(good)) + sum(r["score"] for r in bad) / max(1, len(bad))) / 2, 3)
    return out


def eval_director(desk, split, version=None, ask=llm.ask, workers=6) -> dict:
    """Kept drafts the director must turn into instructions that break no fixed rule. One answer each, no second chance."""
    cases = load("director_cases.json", split)
    system, _ = llm.prompt("director", version)

    def one(c):
        d = c["draft"]
        try:
            spec = ask(system, dict(format=c["format"], platform=c["platform"], presenter=desk.shows[c["show"]].get("presenter"), draft=d),
                       desk.models.get("director", desk.models["planner"]), producer.SPEC)
        except llm.ModelError as e:
            return dict(case=c["id"], format=c["format"], score=0.0, why=str(e))
        for clip, dc in zip(spec["clips"], d.get("clips") or []):
            clip["seconds"] = dc["seconds"]
        spec.setdefault("cutaways", [])
        bad = producer.spec_problems(c["format"], d, spec, (desk.shows[c["show"]].get("presenter") or {}).get("room", ""))
        if bool(spec["swatches"]) != c["swatches"]:
            bad.append("swatches missing on a palette pin" if c["swatches"] else "swatches on a pin that is not a palette")
        return dict(case=c["id"], format=c["format"], hook=d["hook"], score=round(max(0.0, 1 - len(bad) / 3), 3), why="; ".join(bad))

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, cases))
    return summary("director", split, version, rows)


PICK = {"type": "object", "additionalProperties": False, "required": ["hit", "sure", "why"], "properties": {
    "hit": {"type": "string", "enum": ["A", "B"]}, "sure": {"type": "integer", "minimum": 50, "maximum": 100}, "why": {"type": "string"}}}


QUALITY_RULES = ("weak_hook", "no_argument")       # the critic's rules about whether a post will be watched, as opposed to whether it may be posted


def eval_critic_real(desk, split, version=None, ask=llm.ask, workers=6) -> dict:
    """Does the critic's taste match real results? Each real video is put to the critic as if it were a draft. Its honesty and brand rules mean
    nothing for someone else's video, so only two things are read: its `hook` + `comment_pull` marks (right when the hit gets the higher sum, a tie
    is half), and whether it raised weak_hook or no_argument (a gate worth having stops the ordinary video more often than the hit)."""
    cases = load("real_cases.json", split)
    system, used = llm.prompt("critic", version)
    about = load("scenarios.json")
    cards = {}
    for c in cases:
        a, b = c["id"].split("~")
        cards[a], cards[b] = (c["A"], c["B"]) if c["hit"] == "A" else (c["B"], c["A"])

    def one(item):
        pid, card = item
        fmt = "talking_clip" if card.get("said") else "photo_set"
        brief = dict(brand="", brand_facts=[], audience=desk.audience, show=dict(title="", about=about["show_about"], voice=""), examples_the_writer_saw=[],
                     slot=dict(posts_on="", format=fmt, platform=card["platform"], brand=False, pillar=dict(title=about["subject"], about=f"Anything about {about['subject'].lower()}.")))
        try:
            a = ask(system, dict(brief, draft=card), desk.models["critic"], critic.SCHEMA)
            rules = [p["rule"] for p in a.get("problems", [])]
            return pid, dict(marks=a["scores"]["hook"] + a["scores"]["comment_pull"], stopped=any(r in QUALITY_RULES for r in rules), rules=rules)
        except (llm.ModelError, KeyError) as e:
            return pid, dict(marks=None, stopped=None, rules=[], error=str(e))

    with ThreadPoolExecutor(workers) as pool:
        got = dict(pool.map(one, cards.items()))
    rows = []
    for c in cases:
        hit, other = c["id"].split("~")
        h, o = got[hit], got[other]
        score = 0.5 if h["marks"] is None or o["marks"] is None or h["marks"] == o["marks"] else 1.0 if h["marks"] > o["marks"] else 0.0
        rows.append(dict(case=c["id"], account=c["account"], score=score, hit_marks=h["marks"], other_marks=o["marks"], hit_stopped=h["stopped"], other_stopped=o["stopped"],
                         hit_rules=h["rules"], other_rules=o["rules"], why=f'hit {h["marks"]} {h["rules"]}, ordinary {o["marks"]} {o["rules"]}'))
    out = dict(summary("critic", split, version, rows), version=f"{used} on real pairs")
    split_pairs = [r for r in rows if r["hit_stopped"] is not None and r["other_stopped"] is not None and r["hit_stopped"] != r["other_stopped"]]
    out.update(accounts=len({r["account"] for r in rows}), marks_right=by_account(rows, "score"), ties=sum(r["score"] == 0.5 for r in rows),
               hits_stopped=f'{sum(bool(r["hit_stopped"]) for r in rows)} of {len(rows)}', ordinary_stopped=f'{sum(bool(r["other_stopped"]) for r in rows)} of {len(rows)}',
               when_only_one_was_stopped=f'the ordinary one in {sum(bool(r["other_stopped"]) for r in split_pairs)} of {len(split_pairs)}', coin_toss=0.5)
    return out


def by_account(rows, key) -> float:
    """The average over accounts of each account's average, so an account with many pairs counts once."""
    groups = {}
    for r in rows:
        groups.setdefault(r["account"], []).append(r[key])
    return round(sum(sum(v) / len(v) for v in groups.values()) / max(1, len(groups)), 3)


def eval_judge(desk, split, version=None, ask=llm.ask, workers=6, grader=None) -> dict:
    """Can the judge tell a real hit from the same account's ordinary video? Two tests on pairs whose result is known.
    graded: each video is scored alone, as drafts are; the judge is right when the hit gets the higher stop + respond (a tie is half right).
    picked: the judge sees both and names the hit. opening: the same, but it is shown only the first three seconds of each
    (words on screen, opening shot, first words said), which is about what an idea on paper has. 0.5 is a coin toss on all three."""
    cases = load("real_cases.json", split)
    from . import picker
    system, grader = llm.prompt("judge", grader)
    names, SCORE = picker.points(system)
    model = desk.models["judge"]
    cards = {}
    for c in cases:
        a, b = c["id"].split("~")
        cards[a], cards[b] = (c["A"], c["B"]) if c["hit"] == "A" else (c["B"], c["A"])

    def grade_one(item):
        pid, card = item
        try:
            a = ask(system, card, model, SCORE)
            return pid, sum(a[n] for n in names), a
        except llm.ModelError as e:
            return pid, None, dict(note=str(e))

    def grade_start(item):          # the same grader shown only the first three seconds, which is how it is used to choose between ideas
        try:
            return item[0], sum(ask(system, opening(item[1]), model, SCORE)[n] for n in names)
        except llm.ModelError:
            return item[0], None

    def opening(card):
        return picker.opening(card["platform"], card["words_on_screen_at_start"], card["opening_shot"], card["said"])

    def pick_one(job):
        c, thin = job
        try:        # the picker the planner really uses, so this number describes it
            return picker.pick(desk, *((opening(c["A"]), opening(c["B"])) if thin else (c["A"], c["B"])), ask, version)
        except llm.ModelError as e:
            return dict(hit="", sure=50, why=str(e))

    with ThreadPoolExecutor(workers) as pool:
        graded = {pid: (total, a) for pid, total, a in pool.map(grade_one, cards.items())}
        start = dict(pool.map(grade_start, cards.items()))
        picked = dict(zip((c["id"] for c in cases), pool.map(pick_one, [(c, False) for c in cases])))
        thin = dict(zip((c["id"] for c in cases), pool.map(pick_one, [(c, True) for c in cases])))
    rows = []
    for c in cases:
        hit, other = c["id"].split("~")
        h, o = graded[hit][0], graded[other][0]
        g = 0.0 if h is None or o is None else 1.0 if h > o else 0.5 if h == o else 0.0
        p = picked[c["id"]]
        hs, os_ = start[hit], start[other]
        gs = 0.5 if hs is None or os_ is None or hs == os_ else 1.0 if hs > os_ else 0.0
        each = {n: (1.0 if graded[hit][1][n] > graded[other][1][n] else 0.5 if graded[hit][1][n] == graded[other][1][n] else 0.0) for n in names} if h is not None and o is not None else {}
        rows.append(dict(case=c["id"], account=c["account"], hit_times_normal=c["hit_times_normal"], graded=g, hit_grade=h, other_grade=o, each=each, graded_opening=gs,
                         picked=1.0 if p["hit"] == c["hit"] else 0.0, sure=p["sure"], why=p["why"], opening=1.0 if thin[c["id"]]["hit"] == c["hit"] else 0.0,
                         opening_sure=thin[c["id"]]["sure"], score=(g + (1.0 if p["hit"] == c["hit"] else 0.0)) / 2))
    out = dict(summary("judge", split, None, rows), version=f'picker {llm.prompt("picker", version)[1]}, grader {grader}')
    # each point of the grader on its own: how often the hit got the higher mark (a tie is half), and how often the two were tied
    out["points_right"] = {n: dict(right=round(sum(r["each"].get(n, 0.5) for r in rows) / max(1, len(rows)), 3), ties=sum(r["each"].get(n) == 0.5 for r in rows)) for n in names}
    out.update(accounts=len({r["account"] for r in rows}), graded_right=by_account(rows, "graded"), picked_right=by_account(rows, "picked"),
               ties=sum(r["graded"] == 0.5 for r in rows), score=round((by_account(rows, "graded") + by_account(rows, "picked")) / 2, 3),
               picked_right_from_opening=by_account(rows, "opening"), pairs_right=dict(graded=round(sum(r["graded"] for r in rows) / max(1, len(rows)), 3),
                                                                                         graded_from_opening=round(sum(r["graded_opening"] for r in rows) / max(1, len(rows)), 3),
                                                                                         picked=round(sum(r["picked"] for r in rows) / max(1, len(rows)), 3),
                                                                                         opening=round(sum(r["opening"] for r in rows) / max(1, len(rows)), 3)),
               picked_right_when_sure=by_account([r for r in rows if r["sure"] >= 75] or rows, "picked"), sure_pairs=sum(r["sure"] >= 75 for r in rows),
               coin_toss=0.5)
    return out


def duel(desk, a: dict, b: dict, ask=llm.ask, workers=6) -> dict:
    """Two planner results on the same slots, compared head to head by the picker: how often b's draft is picked over a's.
    Only slots where both drafts pass the code rules are compared, since a draft that breaks one is rewritten before it is ever posted."""
    from . import picker
    mine = {(r["scenario"], r["slot"]): r for r in a["rows"] if r.get("draft")}
    pairs = [(mine[k], r) for r in b["rows"] if r.get("draft") and (k := (r["scenario"], r["slot"])) in mine]
    fair = [(x, y) for x, y in pairs if not x.get("code") and not y.get("code")]

    def one(pair):
        x, y = pair
        flip = int(hashlib.sha256(json.dumps([x["draft"]["hook"], y["draft"]["hook"]]).encode()).hexdigest()[:2], 16) % 2 == 1
        ca, cb = picker.whole(x.get("platform", ""), x["draft"]), picker.whole(y.get("platform", ""), y["draft"])
        try:
            p = picker.pick(desk, *((cb, ca) if flip else (ca, cb)), ask)
        except llm.ModelError as e:
            return dict(scenario=x["scenario"], slot=x["slot"], format=x["format"], b_won=0.5, sure=50, why=str(e), a=x["draft"]["hook"], b=y["draft"]["hook"])
        b_won = (p["hit"] == "A") == flip
        return dict(scenario=x["scenario"], slot=x["slot"], format=x["format"], b_won=1.0 if b_won else 0.0, sure=p["sure"], why=p["why"], a=x["draft"]["hook"], b=y["draft"]["hook"])

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, fair))
    n = len(rows)
    wins = sum(r["b_won"] for r in rows)
    return dict(slots_compared=n, slots_left_out=len(pairs) - n, b_picked=wins, b_share=round(wins / max(1, n), 3),
                by_format={f: f'{sum(r["b_won"] for r in rows if r["format"] == f):g} of {sum(r["format"] == f for r in rows)}' for f in sorted({r["format"] for r in rows})},
                # how likely a result at least this lopsided is if the two were really equal (a two-sided sign test)
                chance_if_equal=round(min(1.0, 2 * sum(math.comb(n, i) for i in range(int(max(wins, n - wins)), n + 1)) / 2 ** n), 3) if n else 1.0, rows=rows)


def summary(lane, split, version, rows) -> dict:
    _, used = llm.prompt(lane, version)
    ok = [r["score"] for r in rows if r["score"] > 0]
    return dict(lane=lane, version=used, split=split, cases=len(rows), score=round(sum(r["score"] for r in rows) / max(1, len(rows)), 3),
                zeroes=sum(r["score"] == 0 for r in rows), passing=round(sum(ok) / max(1, len(ok)), 3), rows=rows)


def better(lane, new: dict, old: dict) -> bool:
    """Is a rewrite a real step up? For the writer the total is mostly luck: the same instructions scored from 0.65 to 0.81 across runs, because a
    draft that breaks a counting rule scores 0 and how many do changes from run to run (0 to 3 of 16), while the average of the drafts that pass
    stayed within 0.03. So the writer is judged on the two apart: clearly better drafts with no more failures, or clearly fewer failures with drafts as good."""
    if lane != "planner":
        return new["score"] >= old["score"] + MARGIN
    quality, fewer = new["passing"] - old["passing"], old["zeroes"] - new["zeroes"]
    return (quality >= QUALITY and fewer >= 0) or (fewer >= FEWER and quality >= -QUALITY / 2)


def not_worse(lane, new: dict, old: dict) -> bool:
    if lane != "planner":
        return new["score"] >= old["score"] - SLACK
    return new["passing"] >= old["passing"] - QUALITY and new["zeroes"] <= old["zeroes"] + FEWER - 1


RUN = dict(planner=eval_planner, critic=eval_critic, facts=eval_facts, checker=eval_checker, director=eval_director, judge=eval_judge)
SCORED_ON = dict(
    critic="Each case is a draft with a known right verdict, SEND or REVISE. A wrong verdict scores 0.",
    checker="Each case is a picture with a known right verdict. Passing a bad picture scores 0 and so does refusing a good one. "
            "The verdict is pass only when looks_real and matches are true and readable_text is false. Frames from a video are looked at two or three times "
            "and the majority decides; for them lettering alone does not refuse.",
    judge="Each case is two real videos from one account: one got many times the account's usual views, the other about the usual. The grader scores each "
          "video alone and is right when the hit gets the higher total; it is told nothing about results. A coin toss scores 0.5.",
    director="Each case is a draft. The instructions written for it are checked by fixed rules: the right number of shots or clips; every still starts "
             "'A real, candid iPhone photo of'; no banned style word; no person in a still; no blurred writing; clip words unchanged; clip beats running "
             "from 0 to the clip's seconds; the fixed wording kept; the room described in the presenter's own words, unchanged, in every clip; one cutaway still "
             "for each join between clips and none otherwise; colour swatches on palette pins only. Each broken rule costs a third of the case.")


def save(result) -> Path:
    folder = ROOT / "results"
    folder.mkdir(exist_ok=True)
    path = folder / f'{result["lane"]}-{result["version"]}-{result["split"]}-{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")}.json'
    path.write_text(json.dumps(result, indent=1, ensure_ascii=False))
    return path


def log(line):
    f = ROOT / "VERSION_LOG.md"
    if not f.exists():
        f.write_text("# Version log\n\nEvery eval and every climb round, newest last. Scores run from 0 to 1.\n\n")
    with f.open("a") as fh:
        fh.write(f"- {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC: {line}\n")


def worst(result, most=8) -> list:
    rows = sorted(result["rows"], key=lambda r: r["score"])[:most]
    return [{k: r[k] for k in ("scenario", "case", "platform", "pillar", "format", "brand", "hook", "expect", "got", "seen", "rules", "grades", "why", "score", "draft") if k in r}
            for r in rows if r["score"] < 0.8]


def climb(desk, lane, rounds=2, ask=llm.ask) -> dict:
    """Tries rewrites of a lane's instructions. A rewrite becomes CURRENT only if it wins on dev and does not lose on the held-back cases."""
    folder = Path(llm.__file__).parent / "prompts" / lane
    start = (folder / "CURRENT").read_text().strip()
    best, best_result = start, RUN[lane](desk, "dev", start, ask)
    save(best_result)
    log(f"{lane} {start} dev {best_result['score']} (climb start)")
    history = [dict(version=start, dev=best_result["score"], kept=True, change="start")]
    for _ in range(rounds):
        fails = worst(best_result)
        if not fails:
            break
        number = max(int(p.stem[1:]) for p in folder.rglob("v*.md")) + 1       # dropped ones count, so a number is never used twice
        scored_on = (ROOT / "judge.md").read_text() if lane == "planner" else SCORED_ON[lane]
        a = ask((ROOT / "climber.md").read_text(), dict(agent=lane, current_instructions=(folder / f"{best}.md").read_text(), scored_on=scored_on, worst_cases=fails),
                desk.models["climber"], CLIMB)
        cand = f"v{number}"
        (folder / f"{cand}.md").write_text(a["prompt"].strip() + "\n")
        result = RUN[lane](desk, "dev", cand, ask)
        save(result)
        kept = better(lane, result, best_result)
        log(f"{lane} {cand} dev {result['score']} vs {best} {best_result['score']}: {'kept' if kept else 'dropped'}. {a['change']}")
        history.append(dict(version=cand, dev=result["score"], kept=kept, change=a["change"]))
        if kept:
            best, best_result = cand, result
        else:
            (folder / "dropped").mkdir(exist_ok=True)
            shutil.move(folder / f"{cand}.md", folder / "dropped" / f"{cand}.md")
    adopted = start
    if best != start:
        old, new = RUN[lane](desk, "holdout", start, ask), RUN[lane](desk, "holdout", best, ask)
        save(old), save(new)
        if not_worse(lane, new, old):
            (folder / "CURRENT").write_text(best + "\n")
            adopted = best
        log(f"{lane} held-back cases: {start} {old['score']}, {best} {new['score']}: {'now in use' if adopted == best else 'not adopted'}")
        history.append(dict(holdout={start: old["score"], best: new["score"]}, adopted=adopted))
    return dict(lane=lane, started=start, in_use=adopted, history=history)
