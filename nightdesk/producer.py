"""Makes a post's media. A director writes the shots, the remote machine generates the stills, a checker inspects each one, and the real words are laid over.
Talking clips are made by the video model through its connector, then joined, captioned and checked: the words said, and frames from each clip."""
from __future__ import annotations
import base64, difflib, json, math, os, re, shlex, socket, statistics, subprocess
from datetime import datetime, timezone
from pathlib import Path
from . import db, facts, llm, schedule

TEXT = {"type": "string"}
SPEC = {"type": "object", "additionalProperties": False, "required": ["shots", "swatches", "clips", "cutaways"], "properties": {
    "cutaways": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "prompt"], "properties": {"name": TEXT, "prompt": TEXT}}},
    "shots": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "prompt", "calm"],
                                         "properties": {"name": TEXT, "prompt": TEXT, "calm": {"type": "string", "enum": ["top", "bottom"]}}}},
    "swatches": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "hex"], "properties": {"name": TEXT, "hex": TEXT}}},
    "clips": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["seconds", "prompt"],
                                         "properties": {"seconds": {"type": "integer"}, "prompt": TEXT}}}}}
CHECK = {"type": "object", "additionalProperties": False, "required": ["tells", "readable_text", "matches", "calm_ok", "looks_real", "fix"], "properties": {
    "tells": {"type": "array", "items": TEXT}, "readable_text": {"type": "boolean"}, "matches": {"type": "boolean"}, "calm_ok": {"type": "boolean"},
    "looks_real": {"type": "boolean"}, "fix": TEXT}}
# Added to every still.
TAIL = (" Visible real texture: creased fabric, dust, fingerprints, scuffs, light phone-sensor grain. Honest and unposed. No retouching, no colour grading, "
        "no cinematic lighting, no background blur, no people's faces, and no text, letters, numbers, logos, labels, screens or codes anywhere in the picture.")
SIZES = dict(photo_set=((1080, 1350), "jpg"), pin=((1000, 1500), "png"))      # TikTok refuses PNG; a JPEG cannot carry the origin data block
TRIES = 3
OPENER = "A real, candid iPhone photo of"
STYLE = re.compile(r"\b(cinematic|8k|ultra-detailed|masterpiece|bokeh|85mm|f/1\.4|editorial|flawless|glowing|radiant|beautiful|golden hour|aesthetic|dreamy|elegant|stunning|perfect)\b", re.I)
BLUR = re.compile(r"\b(blurred|blurry|unreadable|illegible|smudged)\s+(hand)?(writing|text|lettering|print|words|names?)\b", re.I)
PERSON = re.compile(r"\b(woman|man|bride|groom|person|child|kid|girl|boy)\b", re.I)
BEAT = re.compile(r"\[(\d+)-(\d+)s\]")
SAID = re.compile(r'says: "([^"]+)"')
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
# width: the finished video is scaled to this. pitch_semitones: how far a clip's voice may sit from the show's usual pitch.
VIDEO = dict(model="seedance_2_6", resolution="720p", credits_per_post=300, retries=1, operator="claude-fable-5-2", width=1080, pitch_semitones=2.0)
GENERATE, WAIT, QUOTE, UPLOAD, CONFIRM = (f"mcp__claude_ai_Higgsfield__{t}" for t in ("generate_video", "jobs_wait", "estimate_video_cost", "media_upload", "media_confirm"))
UPLOADED = {"type": "object", "additionalProperties": False, "required": ["media_id", "upload_url", "error"], "properties": {"media_id": TEXT, "upload_url": TEXT, "error": TEXT}}
CONFIRMED = {"type": "object", "additionalProperties": False, "required": ["media_id", "ok"], "properties": {"media_id": TEXT, "ok": {"type": "boolean"}}}
COVER = {"type": "object", "additionalProperties": False, "required": ["frame", "words", "why"], "properties": {
    "frame": {"type": "integer"}, "words": {"type": "string", "enum": ["low", "high"]}, "why": TEXT}}
# The presenter in her room, as one still. Every clip of every video is made from it, so the face and the room stay the same.
SCENE = ("A real, candid iPhone selfie photo of the woman in the attached picture, taken at arm's length with the front camera, upright. {looks} "
         "She is caught mid-sentence, looking into the lens, mouth slightly open, expression dry. She stands a little off-centre and fills about half the frame, "
         "seen from the chest up; the arm holding the phone runs out of the bottom corner and the phone itself is not in the picture. "
         "Behind her and fully in view: {room} Flat light from the ceiling panels, neutral white balance, deep focus with the whole room sharp.")
SCENE_WHO = ("The attached picture shows the woman. Draw exactly this woman: the same face, freckles, hair, glasses, clothing and build. "
             "Take only her from it. Her surroundings are the ones described below, not the ones in the attached picture.")
SCENE_TAIL = (" Visible real texture: honest unretouched skin, fine pores, flyaway hair, creased fabric, light phone-sensor grain. Unposed. No retouching, no colour grading, "
              "no cinematic lighting, no background blur, and no text, letters, numbers, logos, labels, screens or codes anywhere in the picture.")
SUBMITTED = {"type": "object", "additionalProperties": False, "required": ["job_id", "error"], "properties": {"job_id": TEXT, "error": TEXT}}
QUOTED = {"type": "object", "additionalProperties": False, "required": ["credits"], "properties": {"credits": {"type": "number"}}}
WAITED = {"type": "object", "additionalProperties": False, "required": ["jobs"], "properties": {"jobs": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["job_id", "status", "url"], "properties": {"job_id": TEXT, "status": TEXT, "url": TEXT}}}}}
NUMBERS = set("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand".split())
SAME_WORDS = 0.9        # how closely the words heard in a clip must match the script


class ProduceError(RuntimeError):
    pass


def spec_problems(fmt: str, draft: dict, spec: dict, room: str = "") -> list:
    """What is wrong with a director's instructions, by fixed rules. Empty means usable.
    `room` is the presenter's room as the account file words it; every clip must describe the room in exactly those words."""
    bad = []
    shots, clips, cuts = spec.get("shots") or [], spec.get("clips") or [], spec.get("cutaways") or []
    want = len(draft.get("slides") or []) if fmt == "photo_set" else 1 if fmt == "pin" else 0
    if len(shots) != want:
        bad.append(f"{len(shots)} shots, expected {want}")
    if len(clips) != (len(draft.get("clips") or []) if fmt == "talking_clip" else 0):
        bad.append(f"{len(clips)} clips for a {fmt}")
    joins = max(0, len(draft.get("clips") or []) - 1) if fmt == "talking_clip" else 0
    if len(cuts) != joins:
        bad.append(f"{len(cuts)} cutaways, expected {joins}: one for each join between clips")
    for kind, letter, stills in (("shot", "s", shots), ("cutaway", "k", cuts)):
        for i, s in enumerate(stills):
            p = s["prompt"]
            if s["name"] != f"{letter}{i + 1}":
                bad.append(f"{kind} {i + 1} is named {s['name']}")
            if not p.startswith(OPENER):
                bad.append(f"{s['name']} does not start with the phone photo opener")
            if STYLE.search(p):
                bad.append(f"{s['name']} uses a banned style word: {STYLE.search(p).group(0)}")
            if BLUR.search(p):
                bad.append(f"{s['name']} asks for blurred writing")
            if PERSON.search(re.sub(r"\bno (people|person)\b", "", p, flags=re.I)):
                bad.append(f"{s['name']} puts a person in the picture")
    for w in spec.get("swatches") or []:
        if not HEX.match(w["hex"]):
            bad.append(f"swatch {w['name']} has no usable colour value")
    if fmt != "pin" and spec.get("swatches"):
        bad.append("swatches on something that is not a pin")
    for i, (c, d) in enumerate(zip(clips, draft.get("clips") or [])):
        p = c["prompt"]
        if " ".join(" ".join(SAID.findall(p)).split()) != " ".join(d["say"].split()):
            bad.append(f"clip {i + 1} changes the words")
        beats = [(int(a), int(b)) for a, b in BEAT.findall(p)]
        if not beats or beats[0][0] != 0 or beats[-1][1] != d["seconds"] or any(a[1] != b[0] for a, b in zip(beats, beats[1:])):
            bad.append(f"clip {i + 1} beats do not run from 0 to {d['seconds']} seconds")
        if "Image 1 is the presenter" not in p or "No captions" not in p:
            bad.append(f"clip {i + 1} drops part of the fixed wording")
        if room and " ".join(room.split()) not in " ".join(p.split()):
            bad.append(f"clip {i + 1} does not describe the room in the presenter's own words, unchanged")
        if STYLE.search(p):
            bad.append(f"clip {i + 1} uses a banned style word: {STYLE.search(p).group(0)}")
    return bad


def direct(desk, post, draft, ask=llm.ask, version=None) -> dict:
    show = desk.shows[post["show"]]
    system, _ = llm.prompt("director", version)
    message = dict(format=post["format"], platform=post["platform"], presenter=show.get("presenter"), draft=draft)
    bad = []
    for _ in range(2):
        spec = ask(system, dict(message, problems_with_your_last_answer=bad) if bad else message, desk.models.get("director", desk.models["planner"]), SPEC)
        for clip, d in zip(spec["clips"], draft.get("clips") or []):
            clip["seconds"] = d["seconds"]
        spec.setdefault("cutaways", [])
        bad = spec_problems(post["format"], draft, spec, (show.get("presenter") or {}).get("room", ""))
        if not bad:
            return spec
    raise ProduceError("the director's instructions broke the rules twice: " + "; ".join(bad))


def look(desk, picture: Path, meant: str, calm: str, platform: str, ask=llm.ask, version=None) -> dict:
    system, used = llm.prompt("checker", version)
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(Path(picture).read_bytes()).decode()}},
               {"type": "text", "text": json.dumps(dict(meant_to_show=meant, calm=calm, platform=platform))}]
    a = ask(system, content, desk.models.get("checker", desk.models["critic"]), CHECK)
    a["passed"] = bool(a["looks_real"] and not a["readable_text"] and a["matches"])
    a["by"] = f"checker {used}"
    return a


def remote(desk) -> tuple:
    """(host, folder) of the machine that makes media. The host is empty when this is that machine."""
    p = desk.produce
    if not p.get("host"):
        raise ProduceError("the account file has no produce.host; media is made on another machine, never this one")
    return "" if p.get("hostname") == socket.gethostname() else p["host"], p.get("folder", "nightdesk-media")


def ssh(host, command, timeout=3600) -> str:
    if host:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, command], capture_output=True, text=True, timeout=timeout)
    else:       # here: from the home folder and without this project's own Python, exactly as it is over ssh
        env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if ".venv" not in p)
        r = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout, cwd=Path.home(), env=env)
    if r.returncode:
        raise ProduceError(f"the remote command failed: {(r.stderr or r.stdout)[-300:]}")
    return r.stdout


def copy(src, dst):
    paths = [*([src] if isinstance(src, str) else src), dst]
    if any(p.startswith(":") for p in paths):           # an empty host: both ends are on this machine
        command = ["cp", *(str(Path.home() / p[1:]) if p.startswith(":") else p for p in paths)]
    else:
        command = ["scp", "-q", "-o", "BatchMode=yes", *paths]
    r = subprocess.run(command, capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise ProduceError(f"copying failed: {r.stderr[-300:]}")


def push_scripts(host, base):
    here = Path(__file__).parent / "remote"
    ssh(host, f"mkdir -p {shlex.quote(base)}")
    copy([str(p) for p in sorted(here.glob("*.py"))], f"{host}:{base}/")


def record(con, post_id, out: Path, names, now):
    with con:
        con.execute("DELETE FROM media WHERE post_id=?", (post_id,))
        for name in names:
            con.execute("INSERT INTO media(post_id,name,path,made_at) VALUES(?,?,?,?)", (post_id, name, str(out / name), db.iso(now)))


def shoot(desk, host, folder, out: Path, shots: list, platform: str, ask=llm.ask, tail=TAIL, extra=None, kept=None) -> dict:
    """Generates each still on the remote machine and has the checker look at it; a refused one is made again with the checker's fix.
    `shots` are dicts with name and prompt (and calm). `extra` is added to every generation job. `kept` is an earlier report: stills that passed in it are not made again.
    Returns {name: {tries, passed, checks}}. The full pictures stay on the remote machine in <folder>/raw."""
    ssh(host, f"mkdir -p {shlex.quote(folder)}/raw/small")
    (out / "raw").mkdir(parents=True, exist_ok=True)
    prompts = {s["name"]: s["prompt"] for s in shots}
    report = {s["name"]: dict(tries=0, passed=False, checks=[]) for s in shots}
    for n, old in (kept or {}).items():
        if n in report and old.get("passed") and old.get("prompt") == prompts[n]:
            report[n] = old
    todo = [n for n in prompts if not report[n]["passed"]]
    for attempt in range(1, TRIES + 1):
        if not todo:
            break
        jobs = {n: dict(prompt=prompts[n] + tail, shape="portrait 2:3", **(extra or {})) for n in todo}
        (out / "jobs.json").write_text(json.dumps(jobs, indent=1))
        copy(str(out / "jobs.json"), f"{host}:{folder}/jobs.json")
        ssh(host, f"cd {shlex.quote(folder)} && rm -f " + " ".join(f"raw/{n}.png raw/{n}.orig.png" for n in todo) +
            f" && N={int(desk.produce.get('at_once', 2))} python3 ../../gen.py . {' '.join(todo)} > gen.log 2>&1; "
            "python3 -c \"import sys;from PIL import Image\nfor n in sys.argv[1:]:\n  try:\n    im=Image.open(f'raw/{n}.png');im.thumbnail((896,896));im.save(f'raw/small/{n}.jpg',quality=82)\n  except Exception as e: print(n,e)\" "
            + " ".join(todo))
        again = []
        for s in shots:
            n = s["name"]
            if n not in todo:
                continue
            report[n]["tries"] = attempt
            try:
                copy(f"{host}:{folder}/raw/small/{n}.jpg", str(out / "raw" / f"{n}.try{attempt}.jpg"))
            except ProduceError:
                report[n]["checks"].append(dict(passed=False, tells=["no picture was made"]))
                again.append(n)
                continue
            # judged against the director's shot, which is what was actually asked for
            c = look(desk, out / "raw" / f"{n}.try{attempt}.jpg", s["prompt"], s.get("calm", "top"), platform, ask)
            report[n]["checks"].append(c)
            report[n]["passed"] = c["passed"]
            report[n]["prompt"] = s["prompt"]
            if not c["passed"]:
                again.append(n)
                if c.get("fix"):
                    prompts[n] = prompts[n] + " " + c["fix"]
        todo = again
    return report


def stills(con, desk, post, draft, spec, out: Path, now, ask=llm.ask) -> dict:
    """Generates, checks and finishes every still of one post. Returns what happened to each."""
    host, base = remote(desk)
    folder = f"{base}/{desk.name}/{post['id']}"
    push_scripts(host, base)
    report = shoot(desk, host, folder, out, spec["shots"], post["platform"], ask)
    (w, h), ext = SIZES[post["format"]]
    render = []
    for i, s in enumerate(spec["shots"]):
        n = s["name"]
        if not report[n]["passed"]:
            continue
        last = report[n]["checks"][-1]
        place = s["calm"] if last.get("calm_ok", True) else ("bottom" if s["calm"] == "top" else "top")
        if post["format"] == "photo_set":
            render.append(dict(src=f"raw/{n}.png", out=f"final/{i + 1:02d}.{ext}", size=[w, h], text=draft["slides"][i]["text"], place=place))
        else:
            render.append(dict(src=f"raw/{n}.png", out=f"final/pin.{ext}", size=[w, h], text=draft["pin"]["overlay"], place="top" if spec["swatches"] else place,
                               swatches=spec["swatches"], footer=desk.site.split("//")[-1] if spec["swatches"] else ""))
    (out / "render.json").write_text(json.dumps(render, indent=1))
    made = []
    if render:
        copy(str(out / "render.json"), f"{host}:{folder}/render.json")
        ssh(host, f"cd {shlex.quote(folder)} && rm -rf final && python3 ../../render.py .")
        copy([f"{host}:{folder}/final/{Path(r['out']).name}" for r in render], str(out) + "/")
        made = [Path(r["out"]).name for r in render]
    missing = [n for n in report if not report[n]["passed"]]
    record(con, post["id"], out, [] if missing else made, now)        # a set with a picture missing is not a finished post
    return dict(made=made, missing=missing, shots=report)


def scene(con, desk, show_key, out: Path, ask=llm.ask, operate=llm.operate, upload=True) -> dict:
    """One checked still of a show's presenter in her room, made from her approved portrait, and its id at the video service.
    The id goes in the account file as presenter.scene; every clip is then made from this one picture, so the room cannot change between clips."""
    who = (desk.shows[show_key].get("presenter") or {})
    if not who.get("portrait") or not who.get("looks") or not who.get("room"):
        raise ProduceError("the show's presenter needs a portrait, looks and a room")
    host, base = remote(desk)
    folder = f"{base}/{desk.name}/scene-{show_key}"
    push_scripts(host, base)
    ssh(host, f"mkdir -p {shlex.quote(folder)}/ref")
    copy(str(Path(who["portrait"]).expanduser()), f"{host}:{folder}/ref/portrait.png")
    out.mkdir(parents=True, exist_ok=True)
    shot = dict(name="scene", prompt=SCENE.format(looks=who["looks"], room=who["room"]), calm="top")
    report = shoot(desk, host, folder, out, [shot], desk.shows[show_key]["lead"], ask, tail=SCENE_TAIL, extra=dict(ref="portrait.png", who=SCENE_WHO))["scene"]
    result = dict(show=show_key, passed=report["passed"], tries=report["tries"], checks=report["checks"], picture="", media_id="")
    if not report["passed"]:
        return result
    copy(f"{host}:{folder}/raw/scene.png", str(out / "scene.png"))
    result["picture"] = str(out / "scene.png")
    if upload:
        result["media_id"] = send_scene(con, desk, show_key, out, operate)
    return result


def send_scene(con, desk, show_key, out: Path, operate=llm.operate) -> str:
    """Sends the finished still to the video service and returns its id there. Uploads cost nothing."""
    picture = out / "scene.png"
    if not picture.exists():
        raise ProduceError("there is no finished still to send; make it first")
    v = {**VIDEO, **(desk.produce.get("video") or {})}
    a = operate(UPLOAD, dict(filename=f"{desk.name}-{show_key}-scene.png", content_type="image/png"), v["operator"], UPLOADED,
                note="Answer with the media id and the upload_url of the one file, each copied exactly, character for character.")
    if not a.get("media_id") or not a.get("upload_url", "").startswith("https://"):
        raise ProduceError(f"the video service gave no upload address: {a.get('error')}")
    r = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "-X", "PUT", "-H", "Content-Type: image/png", "--upload-file", str(picture), a["upload_url"]],
                       capture_output=True, text=True, timeout=300)
    if r.stdout.strip() != "200":
        raise ProduceError(f"uploading the still failed: {r.stdout.strip()} {r.stderr[-200:]}")
    c = operate(CONFIRM, dict(media_id=a["media_id"], type="image"), v["operator"], CONFIRMED, note="ok is true if the upload was confirmed without an error.")
    if not c.get("ok"):
        raise ProduceError("the video service did not confirm the upload")
    with con:
        db.set_state(con, f"scene:{show_key}", dict(media_id=a["media_id"], picture=str(picture)))
    return a["media_id"]


def week_key(now) -> str:
    """Where the credits spent on video this week (from Monday, UTC) are kept."""
    return f"video_week:{schedule.monday(now.date()).isoformat()}"


def heard(words: list, say: str) -> float:
    """How closely the words heard in a clip match the script, 0 to 1."""
    def norm(t):
        out = []
        for w in re.sub(r"[^a-z0-9' ]", " ", t.lower().replace("’", "'")).split():
            w = "#" if w.isdigit() or w in NUMBERS else w       # "150" and "one-fifty" are the same thing said aloud
            if not (w == "#" and out and out[-1] == "#"):
                out.append(w)
        return out
    def join(mine, other):          # "un-invite" and "uninvite" sound the same; only the spelling differs
        out, whole = [], set(other)
        for w in mine:
            if out and w not in whole and out[-1] + w in whole:
                out[-1] += w
            else:
                out.append(w)
        return out
    a, b = norm(" ".join(w[2] for w in words)), norm(say)
    return round(difflib.SequenceMatcher(None, join(a, b), join(b, a)).ratio(), 3)


def watch(desk, strip: Path, meant: str, platform: str, ask=llm.ask, version=None) -> dict:
    """The checker's verdict on a clip's frames, by majority. It looks twice; a third look settles a disagreement.
    One look flips on borderline frames, and a wrong refusal costs a whole new clip."""
    votes = []
    for _ in range(3):
        v = look(desk, strip, meant, "top", platform, ask, version)
        votes.append(dict(ok=bool(v["looks_real"] and v["matches"]), lettering=v["readable_text"], tells=v["tells"], fix=v.get("fix", "")))
        yes = sum(x["ok"] for x in votes)
        if yes == 2 or len(votes) - yes == 2:
            break
    ok = sum(x["ok"] for x in votes) * 2 > len(votes)
    said = [x for x in votes if x["ok"] == ok]
    return dict(ok=ok, votes=[x["ok"] for x in votes], lettering=any(x["lettering"] for x in votes), tells=said[0]["tells"],
                fix="" if ok else next((x["fix"] for x in said if x["fix"]), ""))


def semitones(hz: float, usual: float) -> float:
    return round(12 * math.log2(hz / usual), 2) if hz > 0 and usual > 0 else 0.0


def usual_pitch(con, show: str, post_id, mine: list) -> float:
    """The show's usual voice pitch: the middle of its other finished videos, or of this video's own clips when it is the first."""
    saved = db.get_state(con, f"voice_pitch:{show}", {}) or {}
    others = [hz for pid, hz in saved.items() if pid != str(post_id) and hz > 0]
    mine = [hz for hz in mine if hz > 0]
    return round(statistics.median(others or mine), 1) if others or mine else 0.0


def choose_cover(desk, sheet: Path, hook: str, frames: int, ask=llm.ask) -> dict:
    """Which candidate frame makes the cover, and whether the hook goes below or above her face."""
    system, used = llm.prompt("cover")
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(Path(sheet).read_bytes()).decode()}},
               {"type": "text", "text": json.dumps(dict(frames=frames, hook=hook))}]
    a = ask(system, content, desk.models.get("checker", desk.models["critic"]), COVER)
    if not 1 <= a["frame"] <= frames:
        raise llm.ModelError(f"frame {a['frame']} is not one of the {frames}")
    return dict(a, by=f"cover {used}")


def video(con, desk, post, draft, spec, out: Path, now, ask=llm.ask, operate=llm.operate, reuse=False, remake=(), cap=None) -> dict:
    """Makes each clip with the video model, joins and captions them, and checks what was said, how the frames look and how the voice sounds.
    Spending is capped per post; a clip that fails its checks is made again while the cap allows.
    `reuse` starts from the clips already on the remote machine instead of paying for them again; `remake` names the clips (1, 2…) to pay for anyway.
    `cap` replaces the account's cap for this run."""
    show = desk.shows[post["show"]]
    who = show.get("presenter") or {}
    ref = who.get("scene") or who.get("reference")       # her in her room when that still exists, else the bare portrait
    if not ref:
        raise ProduceError("the show has no presenter.scene or presenter.reference: the approved picture's id at the video service")
    v = {**VIDEO, **(desk.produce.get("video") or {})}
    host, base = remote(desk)
    folder = f"{base}/{desk.name}/{post['id']}"
    q = shlex.quote

    def params(c, prompt=None):
        return dict(model=v["model"], mode="omni_reference", aspect_ratio="9:16", resolution=v["resolution"], duration=c["seconds"], generate_audio=True,
                    medias=[dict(value=ref, role="image")], prompt=prompt or c["prompt"])

    total = sum(c["seconds"] for c in spec["clips"])
    quote = operate(QUOTE, dict(params=dict(params(spec["clips"][0], "price check"), duration=max(4, min(30, total)))), v["operator"], QUOTED)["credits"]
    rate = quote / max(4, min(30, total))
    key = f"video_spent:{post['id']}"
    before = float(db.get_state(con, key, 0))      # the cap is for the post, across every run
    spent, cap = before, float(cap or v["credits_per_post"])
    if not reuse and spent + rate * total > cap:
        raise ProduceError(f"the clips would cost about {rate * total:.0f} credits, {spent:.0f} are already spent on this post, and the cap for one post is {cap:.0f}")

    def make(todo: dict) -> dict:
        """{clip number: prompt} -> {clip number: url}. Submits each once, then waits for all of them."""
        nonlocal spent
        jobs = {}
        for i, prompt in todo.items():
            c = spec["clips"][i]
            if spent + rate * c["seconds"] > cap:           # checked again at the moment of spending, whatever asked for the clip
                raise ProduceError(f"clip {i + 1} would take this post past its cap of {cap:.0f} credits ({spent:.0f} spent)")
            a = operate(GENERATE, dict(params=params(c, prompt), context="One clip of a short vertical talking video for a social account."), v["operator"], SUBMITTED)
            if not a.get("job_id"):
                raise ProduceError(f"clip {i + 1} was not accepted: {a.get('error')}")
            spent += rate * c["seconds"]
            with con:                   # saved at once: a crash after this must not forget the spend
                db.set_state(con, key, round(spent, 2))
                this_week = week_key(datetime.now(timezone.utc))
                db.set_state(con, this_week, round(float(db.get_state(con, this_week, 0)) + rate * c["seconds"], 2))
            jobs[a["job_id"]] = i
        w = operate(WAIT, dict(jobs=[dict(index=n, job_id=j) for n, j in enumerate(jobs)], timeout_seconds=15), v["operator"], WAITED, timeout=2400,
                    note="Repeat this same call, up to 80 times, until all_terminal is true. Then answer with every job's status and result_url (empty if it has none).")
        urls = {jobs[j["job_id"]]: j["url"] for j in w["jobs"] if j["job_id"] in jobs and j["status"] == "completed" and j["url"].startswith("https://")}
        lost = sorted(set(todo) - set(urls))
        if lost:
            raise ProduceError(f"clips {[i + 1 for i in lost]} did not finish")
        return urls

    def fetch(urls: dict):
        ssh(host, f"mkdir -p {q(folder)}/clips && cd {q(folder)}/clips && " + " && ".join(
            f"rm -f c{i + 1}.words.json c{i + 1}.wav && curl -sfL -o c{i + 1}.mp4 {q(u)}" for i, u in urls.items()))

    push_scripts(host, base)
    ssh(host, f"cd {q(base)} && (test -x tools/venv/bin/python || (mkdir -p tools && python3 -m venv tools/venv && tools/venv/bin/pip -q install imageio-ffmpeg faster-whisper pillow numpy))", timeout=1800)
    prompts = {i: c["prompt"] for i, c in enumerate(spec["clips"])}
    names = [f"c{i + 1}" for i in prompts]

    # Cutaways are stills, so they cost nothing. One that the checker refuses is left out: that join is then a plain cut.
    cuts = spec.get("cutaways") or []
    saved = out / "cutaways.json"
    cut_report = shoot(desk, host, folder, out, cuts, post["platform"], ask, kept=json.loads(saved.read_text()) if reuse and saved.exists() else None) if cuts else {}
    saved.write_text(json.dumps(cut_report, indent=1, ensure_ascii=False))
    (out / "edit.json").write_text(json.dumps(dict(hook=draft["hook"], hook_seconds=3.2, clips=names, say=[c["say"] for c in draft["clips"]], width=int(v["width"]),
                                                   cutaways=[c["name"] if cut_report[c["name"]]["passed"] else None for c in cuts])))
    (out / "frames").mkdir(parents=True, exist_ok=True)
    todo, report = dict(prompts), {n: dict(tries=0, passed=False, checks=[]) for n in names}
    sound = {}
    for attempt in range(1, int(v["retries"]) + 2):
        now_make = {i - 1: prompts[i - 1] for i in remake if i - 1 in prompts} if reuse and attempt == 1 else todo
        if now_make:
            fetch(make(now_make))
        ssh(host, f"mkdir -p {q(folder)}")
        copy(str(out / "edit.json"), f"{host}:{folder}/edit.json")
        ssh(host, f"cd {q(folder)} && nice ../../tools/venv/bin/python ../../edit.py . > edit.log 2>&1 || (tail -c 400 edit.log; false)")
        copy([f"{host}:{folder}/words.json", f"{host}:{folder}/sound.json"] + [f"{host}:{folder}/frames/c{i + 1}.jpg" for i in todo], str(out / "frames") + "/")
        words = json.loads((out / "frames" / "words.json").read_text())
        try:
            sound = json.loads((out / "frames" / "sound.json").read_text())
        except ValueError:
            sound = {}
        usual = usual_pitch(con, post["show"], post["id"], [x.get("pitch", 0) for x in sound.values()])
        again = {}
        for i in todo:
            n, c = names[i], spec["clips"][i]
            match = heard(words[n], draft["clips"][i]["say"])
            seen = watch(desk, out / "frames" / f"{n}.jpg", "Three frames from one self-filmed vertical phone video made from these instructions: " + c["prompt"], post["platform"], ask)
            off = semitones((sound.get(n) or {}).get("pitch", 0), usual)
            voice_ok = abs(off) <= float(v["pitch_semitones"])
            ok = match >= SAME_WORDS and seen["ok"] and voice_ok
            report[n].update(tries=attempt, passed=bool(ok))
            report[n]["checks"].append(dict(words_match=match, looks_right=seen["ok"], votes=seen["votes"], lettering=seen["lettering"], tells=seen["tells"],
                                            voice=dict(sound.get(n) or {}, semitones_from_usual=off, ok=voice_ok)))
            if not ok:          # a voice that is off has no wording fix: the same instructions are simply run again
                fix = "Say the quoted lines exactly, word for word." if match < SAME_WORDS else seen["fix"]
                again[i] = (prompts[i] + " " + fix).strip()
        todo, room = {}, cap - spent
        for i, p in again.items():          # the cap covers the whole post: each retry takes its cost out of what is left
            cost = rate * spec["clips"][i]["seconds"]
            if cost <= room:
                todo[i], room = p, room - cost
        if not todo:
            break
        prompts.update(todo)
    failed = [n for n in names if not report[n]["passed"]]
    made, cover = [], {}
    if not failed:
        try:        # a cover nobody chose is still a cover: the editor's own pick stands if the model gives no answer
            copy(f"{host}:{folder}/frames/covers.jpg", str(out / "frames") + "/")
            cover = choose_cover(desk, out / "frames" / "covers.jpg", draft["hook"], 6, ask)
            ssh(host, f"cd {q(folder)} && ../../tools/venv/bin/python ../../edit.py . cover {int(cover['frame'])} {cover['words']}")
        except (llm.ModelError, ProduceError) as e:
            cover = dict(kept="the editor's own frame", because=str(e)[:200])
        copy([f"{host}:{folder}/final/reel.mp4", f"{host}:{folder}/final/cover.jpg"], str(out) + "/")
        made = ["reel.mp4", "cover.jpg"]
        pitches = [x.get("pitch", 0) for x in sound.values() if x.get("pitch", 0) > 0]
        if pitches:
            with con:
                db.set_state(con, f"voice_pitch:{post['show']}", {**(db.get_state(con, f"voice_pitch:{post['show']}", {}) or {}), str(post["id"]): round(statistics.median(pitches), 1)})
    record(con, post["id"], out, made, now)
    return dict(made=made, missing=failed, clips=report, cutaways={n: dict(passed=r["passed"], tries=r["tries"]) for n, r in cut_report.items()}, cover=cover,
                credits=round(spent - before), credits_on_this_post=round(spent), credit_cap=round(cap))


def produce(con, desk, post_id, now, ask=llm.ask, operate=llm.operate, only=None, reuse=False, remake=(), cap=None) -> dict:
    con.execute("CREATE TABLE IF NOT EXISTS media(post_id INTEGER, name TEXT, path TEXT, made_at TEXT, PRIMARY KEY(post_id, name))")
    post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if post and post["lead_post"]:          # a next-day copy on another platform uses the first post's media
        post = con.execute("SELECT * FROM posts WHERE id=?", (post["lead_post"],)).fetchone()
    if not post or post["status"] != "ready":         # once it is at the posting service, what the person sees there must not change
        raise ProduceError(f"post {post_id} is not a kept draft that still needs making")
    if why := facts.why_not(con, post):         # nothing is made, or paid for, from words that may have to change
        raise ProduceError(f"post {post_id}: {why}")
    draft = json.loads(post["draft"])
    out = desk.media / post["week"] / str(post["id"])
    out.mkdir(parents=True, exist_ok=True)
    if reuse and (out / "spec.json").exists():      # the clips were made from these instructions
        spec = json.loads((out / "spec.json").read_text())
        if post["format"] == "talking_clip" and "cutaways" not in spec:       # instructions written before cutaways existed gain them; the clips stay as made
            spec["cutaways"] = direct(desk, post, draft, ask)["cutaways"]
            (out / "spec.json").write_text(json.dumps(spec, indent=1, ensure_ascii=False))
    else:
        spec = direct(desk, post, draft, ask)
        (out / "spec.json").write_text(json.dumps(spec, indent=1, ensure_ascii=False))
    if post["format"] == "talking_clip" and only == "stills":
        return dict(post=post["id"], format=post["format"], skipped="video is not made in a stills-only run")
    r = (video if post["format"] == "talking_clip" else stills)(con, desk, post, draft, spec, out, now, *([ask, operate, reuse, remake, cap] if post["format"] == "talking_clip" else [ask]))
    (out / "production.json").write_text(json.dumps(r, indent=1, ensure_ascii=False))
    return dict(post=post["id"], format=post["format"], folder=str(out), made=r["made"], missing=r["missing"],
                tries={n: s["tries"] for n, s in (r.get("shots") or r.get("clips")).items()}, **({"credits": r["credits"]} if "credits" in r else {}))
