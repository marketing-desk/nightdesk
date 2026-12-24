"""Writes a week of posts for each show: code decides pillar, slot and time; the model writes; the critic decides what is kept."""
from __future__ import annotations
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from zoneinfo import ZoneInfo
from . import checks, critic, db, facts, llm, picker, schedule, signals

TEXT = {"type": "string"}
ITEM = {"type": "object", "additionalProperties": False,
        "required": ["slot", "hook", "premise", "clips", "slides", "pin", "caption", "hashtags", "comment_prompt", "source_theme"],
        "properties": {
            "slot": {"type": "integer"}, "hook": TEXT, "premise": TEXT,
            "clips": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["seconds", "say", "doing", "setting"],
                                                 "properties": {"seconds": {"type": "integer"}, "say": TEXT, "doing": TEXT, "setting": TEXT}}},
            "slides": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["image", "text"],
                                                  "properties": {"image": TEXT, "text": TEXT}}},
            "pin": {"type": "object", "additionalProperties": False, "required": ["title", "description", "image", "overlay", "board", "link_path"],
                    "properties": {k: TEXT for k in ("title", "description", "image", "overlay", "board", "link_path")}},
            "caption": TEXT, "hashtags": {"type": "array", "items": TEXT}, "comment_prompt": TEXT, "source_theme": {"type": "integer"}}}
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {"items": {"type": "array", "items": ITEM}}}
IDEA = {"type": "object", "additionalProperties": False, "required": ["hook", "opening_shot", "first_words", "premise"], "properties": {
    k: TEXT for k in ("hook", "opening_shot", "first_words", "premise")}}
IDEAS = {"type": "object", "additionalProperties": False, "required": ["slots"], "properties": {"slots": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["slot", "ideas"], "properties": {"slot": {"type": "integer"}, "ideas": {"type": "array", "items": IDEA}}}}}}
CANDIDATES = 4      # ideas per slot before one is chosen; 1 turns choosing off
CHUNK = 7           # slots per model call
REVISIONS = 2       # rewrites allowed before a slot is left empty
RECENT = 80


def slot_brief(slot, pillar, themes) -> dict:
    out = dict(slot=slot["slot"], posts_on=slot["at"].strftime("%A %d %B %Y"), format=slot["format"], platform=slot["platform"], brand=slot["brand"],
               pillar=dict(title=pillar["title"], about=pillar["about"]),
               working_now=[dict(id=t["id"], theme=t["theme"], what_it_is=t["definition"], examples=t["examples"]) for t in themes])
    out.update({k: pillar["extra"][k] for k in ("board", "link_path") if k in pillar.get("extra", {})})
    return out


def request(desk, show_key, briefs, recent, notes, fix=None) -> dict:
    show = desk.shows[show_key]
    out = dict(brand=desk.brand, brand_facts=desk.brand_facts, audience=desk.audience,
               show=dict(title=show["title"], about=show["about"], voice=show["voice"]), slots=briefs, recent_hooks=recent, manager_notes=notes)
    if fix:
        out["fix"] = fix
    return out


def write(desk, show_key, briefs, recent, notes, ask, version=None, fix=None, mend=True) -> dict:
    """slot number -> draft. Clip lengths are set from the words, and a draft that still breaks a code rule goes back to the writer once with the
    exact counts: most are a word or two over a limit, and on their own they made the same instructions score anywhere from 0.65 to 0.81."""
    system, _ = llm.prompt("planner", version)
    a = ask(system, request(desk, show_key, briefs, recent, notes, fix), desk.models["planner"], SCHEMA)
    wanted = {b["slot"]: b for b in briefs}
    drafts = {i["slot"]: checks.fit(i) for i in a.get("items", []) if isinstance(i, dict) and i.get("slot") in wanted}
    if not mend:
        return drafts
    found = lambda n: checks.check(drafts[n], wanted[n], desk.brand_word, [wanted[n]["board"]] if wanted[n].get("board") else [])
    broken = {n: p for n in drafts if (p := found(n))}
    if broken:
        attempt = {f["slot"]: f.get("attempt", 0) for f in fix or []}
        try:
            again = write(desk, show_key, [wanted[n] for n in broken], recent, notes, ask, version, mend=False,
                          fix=[dict(slot=n, attempt=attempt.get(n, 0), failed_draft=critic.clean(drafts[n]), problems=p) for n, p in broken.items()])
        except llm.ModelError:
            again = {}
        for n, d in again.items():
            drafts[n], old = d, drafts[n]
            if len(found(n)) >= len(broken[n]):
                drafts[n] = old
    return drafts


def ideate(desk, show_key, briefs, recent, notes, ask, k=CANDIDATES, version=None) -> dict:
    """slot number -> up to k short ideas. An idea with no hook is dropped."""
    system, _ = llm.prompt("ideator", version)
    a = ask(system, dict(request(desk, show_key, briefs, recent, notes), ideas_per_slot=k), desk.models.get("ideator", desk.models["planner"]), IDEAS)
    wanted = {b["slot"] for b in briefs}
    return {s["slot"]: [i for i in s.get("ideas", []) if isinstance(i, dict) and (i.get("hook") or "").strip()][:k]
            for s in a.get("slots", []) if isinstance(s, dict) and s.get("slot") in wanted}


def choose(desk, show_key, briefs: list, recent, notes, ask, k=CANDIDATES, workers=4, by=None) -> dict:
    """slot number -> {'idea', 'runner_up', 'log', 'of'}: several ideas for each slot and the one chosen. Both ways of choosing are measured on
    real videos. by 'grader': each idea is graded alone and the highest total wins, the picker settling a tie for first. by 'picker': head to head
    all the way. A slot the ideator skipped is simply left to the writer."""
    by = by or desk.plan.get("choose_by", "grader")
    try:
        ideas = ideate(desk, show_key, briefs, recent, notes, ask, k)
    except llm.ModelError:
        return {}
    by_slot = {b["slot"]: b for b in briefs}

    def one(item):
        n, mine = item
        if len(mine) < 2:
            return n, dict(idea=mine[0], runner_up=None, log=[], of=len(mine)) if mine else None
        cards = [picker.opening(by_slot[n]["platform"], i["hook"], i["opening_shot"], i["first_words"]) for i in mine]
        marks, log = [0] * len(mine), []
        if by == "grader":
            for j, (card, i) in enumerate(zip(cards, mine)):
                try:
                    marks[j] = picker.grade(desk, dict(card, idea=i["premise"]), ask)["total"]
                except llm.ModelError:
                    pass
            log = [dict(idea=i["hook"], marks=m) for i, m in zip(mine, marks)]
        tied = [j for j in range(len(mine)) if marks[j] == max(marks)]
        order, duels = picker.best(desk, [cards[j] for j in tied], ask) if len(tied) > 1 else ([0], [])
        order = [tied[j] for j in order] + sorted((j for j in range(len(mine)) if j not in tied), key=lambda j: -marks[j])
        log += [dict(x, won=mine[tied[x["won"]]]["hook"], lost=mine[tied[x["lost"]]]["hook"]) for x in duels]
        return n, dict(idea=mine[order[0]], runner_up=mine[order[1]], log=log, of=len(mine))

    with ThreadPoolExecutor(workers) as pool:
        return {n: c for n, c in pool.map(one, sorted(ideas.items())) if c}


def draft_slots(desk, show_key, briefs: list, recent, notes, ask, version=None, k=None, by=None) -> tuple:
    """(drafts, chosen) for a set of slots: ideas, a choice, then the full write-up of each chosen idea. With k of 1 the writer works alone, as before."""
    k = int(desk.plan.get("candidates", CANDIDATES) if k is None else k)
    chosen = choose(desk, show_key, briefs, recent, notes, ask, k, by=by) if k > 1 else {}
    briefs = [dict(b, idea=chosen[b["slot"]]["idea"]) if b["slot"] in chosen else b for b in briefs]
    return write(desk, show_key, briefs, recent, notes, ask, version), chosen


def recent_hooks(con) -> list:
    return [f'{r["hook"]}: {r["premise"]}' for r in con.execute("SELECT hook, premise FROM ideas WHERE status<>'rejected' ORDER BY id DESC LIMIT ?", (RECENT,))]


def manager_notes(con) -> list:
    return [r["text"] for r in con.execute("SELECT text FROM notes WHERE lane='manager' ORDER BY id DESC LIMIT 10")]


def look_up(desk, draft, posts_on, verdict) -> dict:
    """The critic's verdict, with the draft's facts checked. A look-up that breaks off leaves them unchecked: the post is kept, but it is not made or sent until they are."""
    try:
        f = facts.check(desk, draft, posts_on)
    except llm.ModelError:
        return verdict
    return dict(verdict, facts=f) if f["passed"] else dict(passed=False, by=f["by"], problems=f["problems"], scores=verdict["scores"])


def mend(con, desk, post, problems, ask=llm.ask) -> bool:
    """Has the writer correct a kept draft that nothing has been made for yet, then checks it from the start. The post and its copies change only if it passes."""
    row = con.execute("SELECT * FROM posts WHERE id=?", (post["id"],)).fetchone()
    pillar = next(p for p in db.pillars(con, row["show"], ("active", "trial", "retired")) if p["key"] == row["pillar"])
    slot = dict(slot=1, at=db.when(row["scheduled_at"]).astimezone(ZoneInfo(desk.timezone)), format=row["format"], platform=row["platform"], brand=bool(row["brand"]))
    themes = signals.for_pillar(signals.latest(con) or dict(themes=[]), pillar)
    b, draft = slot_brief(slot, pillar, themes), json.loads(row["draft"])
    others = [h for h in recent_hooks(con) if not h.startswith(draft["hook"])]
    for attempt in range(1, REVISIONS + 1):
        new = write(desk, row["show"], [b], others, manager_notes(con), ask, fix=[dict(slot=1, attempt=attempt, failed_draft=critic.clean(draft), problems=problems)]).get(1)
        if not new:
            continue
        v = critic.judge(desk, row["show"], slot, pillar, themes, new, ask)
        v = look_up(desk, new, b["posts_on"], v) if v["passed"] else v
        if v["passed"] and "facts" not in v:
            raise llm.ModelError("the look-up of the corrected draft broke off")
        if v["passed"]:
            f = v.pop("facts")
            with con:
                con.execute("UPDATE posts SET draft=?, critic=?, facts=NULL, revisions=revisions+1 WHERE (id=? OR lead_post=?) AND status='ready'",
                            (json.dumps(new, ensure_ascii=False), json.dumps(v), post["id"], post["id"]))
                con.execute("UPDATE posts SET facts=? WHERE id=?", (json.dumps(f, ensure_ascii=False), post["id"]))
                con.execute("UPDATE ideas SET hook=?, premise=?, tokens=? WHERE id=?",
                            (new["hook"], new["premise"], json.dumps(sorted(db.words(new["hook"], new["premise"]))), row["idea_id"]))
            return True
        draft, problems = new, v["problems"]
    return False


def plan_show(con, desk, show_key, week: date, data, now, ask=llm.ask, version=None, critic_version=None, workers=4) -> dict:
    """Plans one show's week. Does nothing if that week is already planned, so a second run cannot double it."""
    wk = week.isoformat()
    if con.execute("SELECT 1 FROM posts WHERE show=? AND week=? LIMIT 1", (show_key, wk)).fetchone():
        return dict(show=show_key, week=wk, skipped="already planned")
    slots, state = schedule.week_slots(con, desk, show_key, week)
    pillars = {p["key"]: p for p in db.pillars(con, show_key)}
    themes = {s["slot"]: signals.for_pillar(data, pillars[s["pillar"]]) for s in slots}
    briefs = {s["slot"]: slot_brief(s, pillars[s["pillar"]], themes[s["slot"]]) for s in slots}
    by_slot = {s["slot"]: s for s in slots}
    recent, notes = recent_hooks(con), manager_notes(con)
    kept, failed, tries = {}, {}, {s["slot"]: 0 for s in slots}
    k = int(desk.plan.get("candidates", CANDIDATES))
    chosen = {}

    def check(n, draft):
        s = by_slot[n]
        v = critic.judge(desk, show_key, s, pillars[s["pillar"]], themes[n], draft, ask, critic_version)
        return n, draft, look_up(desk, draft, briefs[n]["posts_on"], v) if v["passed"] else v

    todo = [list(briefs)[i:i + CHUNK] for i in range(0, len(briefs), CHUNK)]
    fixes = {}
    for round_no in range(REVISIONS + 1):
        drafts = {}
        for chunk in todo:
            fix = [dict(slot=n, attempt=round_no, failed_draft=fixes[n][0], problems=fixes[n][1]) for n in chunk if n in fixes] or None
            this_week = [f'{d["hook"]}: {d["premise"]}' for d in list(kept.values()) + list(drafts.values())]     # later chunks see earlier ones
            if round_no == 0 and k > 1:         # several ideas per slot, and the one the picker puts first
                chosen.update(choose(desk, show_key, [briefs[n] for n in chunk], recent + this_week, notes, ask, k, workers))
            for n in chunk:                     # the chosen idea, with one rewrite to mend it; after that the runner-up
                idea = (chosen.get(n) or {}).get("idea" if round_no < 2 else "runner_up")
                briefs[n] = dict({x: y for x, y in briefs[n].items() if x != "idea"}, **({"idea": idea} if idea else {}))
            drafts.update(write(desk, show_key, [briefs[n] for n in chunk], recent + this_week, notes, ask, version, fix))
        again = []
        with ThreadPoolExecutor(workers) as pool:
            verdicts = list(pool.map(lambda x: check(*x), sorted(drafts.items())))
        for n, draft, v in verdicts:
            tries[n] = round_no
            if v["passed"]:
                idea_id, earlier = db.add_idea(con, show_key, by_slot[n]["pillar"], draft["hook"], draft["premise"], draft.get("source_theme") or None, now)
                if idea_id:
                    kept[n] = dict(draft, _idea=idea_id, _facts=v.pop("facts", None), _critic=v)
                    failed.pop(n, None)
                    continue
                v = dict(passed=False, by="code", scores=v["scores"],
                         problems=[dict(rule="repeat", detail=f'the same idea as "{earlier["hook"]}" on {earlier["show"]}', fix="choose a different situation")])
            failed[n] = (draft, v)
            fixes[n] = (critic.clean(draft), v["problems"])
            again.append(n)
        for n in set(briefs) - set(drafts) - set(kept):
            again.append(n)
            failed.setdefault(n, ({}, dict(passed=False, by="code", scores={}, problems=[dict(rule="missing", detail="the writer returned no draft for this slot")])))
        again = sorted(set(again) - set(kept))
        if not again:
            break
        todo = [again[i:i + CHUNK] for i in range(0, len(again), CHUNK)]

    with con:
        for s in slots:
            n = s["slot"]
            draft, verdict = (kept[n], kept[n]["_critic"]) if n in kept else failed[n]
            if n in chosen:         # kept with the post: which ideas it beat, and why
                verdict = dict(verdict, chosen_from=chosen[n]["of"], comparisons=chosen[n]["log"])
            status = "ready" if n in kept else "rejected"
            body = json.dumps({k: v for k, v in draft.items() if not k.startswith("_")}, ensure_ascii=False)
            cur = con.execute("INSERT INTO posts(idea_id,show,platform,account,format,pillar,week,scheduled_at,local_time,brand,status,draft,critic,revisions,created_at) "
                              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (draft.get("_idea"), show_key, s["platform"], s["account"], s["format"], s["pillar"], wk, db.iso(s["at"]),
                               s["at"].strftime("%a %d %b %H:%M"), int(s["brand"]), status, body, json.dumps(verdict), tries[n], db.iso(now)))
            if status == "ready":
                if draft["_facts"]:
                    con.execute("UPDATE posts SET facts=? WHERE id=?", (json.dumps(draft["_facts"], ensure_ascii=False), cur.lastrowid))
                for f in s["follows"]:
                    con.execute("INSERT INTO posts(idea_id,show,platform,account,format,pillar,week,scheduled_at,local_time,brand,lead_post,status,draft,critic,revisions,created_at) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (draft["_idea"], show_key, f["platform"], f["account"], s["format"], s["pillar"], wk, db.iso(f["at"]),
                                 f["at"].strftime("%a %d %b %H:%M"), int(s["brand"]), cur.lastrowid, status, body, json.dumps(verdict), tries[n], db.iso(now)))
        for key, credit in state["credit"].items():
            con.execute("UPDATE pillars SET credit=? WHERE show=? AND key=?", (credit, show_key, key))
        db.set_state(con, f"since_brand:{show_key}", state["since_brand"])
    for n, (draft, v) in failed.items():
        if n not in kept:
            db.note(con, "planner", "ESCALATE", f"{show_key} {wk} slot {n} left empty after {REVISIONS} rewrites: "
                    + "; ".join(f'{p["rule"]} ({p["detail"]})' for p in v["problems"])[:400], now)
    return dict(show=show_key, week=wk, slots=len(slots), ready=len(kept), rejected=len(slots) - len(kept),
                rewrites=sum(1 for n in kept if tries[n]), pillars={k: sum(s["pillar"] == k for s in slots) for k in pillars})
